// SPDX-License-Identifier: Apache-2.0
//! A robustness sweep as one Slurm job array, from the app (ADR 0030). For a sweep over
//! several models (a grid of experiments) only the command differs (`crate::sweep_grid`).
//!
//! The app renders the command `coperceive robustness sweep <definition> ... --slurm
//! --slurm-array`; the cluster's own coperceive writes the script, the task map and the
//! record from it, so the app's job is the command line's job byte for byte. The app never
//! writes a cell's run id (coperceive's digest) or its fault spec text (one producer).
//! [`write_array`] runs the command without `--submit` (files only) and [`submit_array`]
//! with it; each runs only the command the user confirmed. The tasks' states are read by
//! the job watcher (`crate::job_watch::watch_array_tasks`), as `coperceive robustness
//! status` reads them; [`cell_paths`] says where a finished cell's run is, for the viewer.
//!
//! A request can also vary the faults of single agents (`agents`, the block of that name in
//! the definition), and have every cell's poses corrected first (`repair`, passed as
//! `--repair` and `--repair-option`).

use std::collections::BTreeMap;
use std::time::Duration;

use regex::Regex;
use serde::{Deserialize, Serialize};

use crate::hpc::{
    coperceive_argv, normalise_path, validate_constraint_override, validate_gres_override,
    ServerProfile,
};
use crate::job_spec::sha256_hex;
use crate::run_plan::{
    repair_words, requested_repair, validate_path_in_roots, validate_plugin_python, RepairChoice,
    PLUGIN_PYTHON_FLAG,
};
use crate::slurm_adapter::RemoteRunner;
use crate::ssh::{quote_remote_argv, shell_quote, CommandResult};

/// The fault fields a sweep can vary, in coperceive's own order (`AXES` in
/// coperceive/robustness/sweep.py): the definition the app writes lists them so.
pub const AXES: [&str; 7] = [
    "latency_frames",
    "latency_ms",
    "packet_loss",
    "pose_noise_xy",
    "pose_noise_yaw",
    "max_agents",
    "agent_dropout",
];
/// The faults of one agent that are one number, in coperceive's own order (`AGENT_FIELDS`
/// there). After them come `sensor_dropout`, by sensor, and `lidar_calibration`, by sensor,
/// part and axis.
pub const AGENT_FIELDS: [&str; 5] = [
    "pose_offset_x",
    "pose_offset_y",
    "pose_offset_z",
    "pose_offset_yaw",
    "time_offset_ms",
];
const SENSOR_DROPOUT: &str = "sensor_dropout";
pub(crate) const LIDAR_CALIBRATION: &str = "lidar_calibration";
const CALIBRATION_PARTS: [&str; 2] = ["offset", "drift_per_s"];
const CALIBRATION_AXES: [&str; 6] = ["x", "y", "z", "roll", "pitch", "yaw"];
/// At most this many tasks run at once (`ARRAY_LIMIT_MAX` in coperceive/models/slurm.py).
pub const ARRAY_LIMIT_MAX: u32 = 8;
/// Where the app puts a sweep: `<results_root>/sweeps/<run id>` is its `--out`.
pub const SWEEPS_FOLDER: &str = "sweeps";
/// The first line of a task map (`ARRAY_TASKS_HEADER` in coperceive/models/slurm.py).
pub const TASKS_HEADER: &str = "coperceive-array-tasks 1";
/// The first line when each task also has a line for the checkpoint file it stages, as in a
/// sweep over models that take one (`ARRAY_TASKS_HEADER_2`).
pub const TASKS_HEADER_2: &str = "coperceive-array-tasks 2";

/// Planning reads every selected scene to list the files a task stages.
const COMMAND_TIMEOUT: Duration = Duration::from_secs(300);
const READ_TIMEOUT: Duration = Duration::from_secs(20);
/// The largest script or task map the app reads back (1 MiB); a larger one is refused.
const MAX_READ_BYTES: usize = 1024 * 1024;

const TOO_OLD: &str = "The cluster's coperceive cannot write a sweep as one job array: it has \
     no `robustness sweep --slurm-array`. Update coperceive on the cluster (the profile's \
     coperceive command) to 0.2.0 or later, then try again.";
const CHANGED: &str = "The command changed after it was shown (the sweep or the server profile \
     was edited). Nothing was run. Open the dialog again to see the new command.";

/// What the user chose for one sweep. Every value is checked before it reaches the command.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SweepArrayRequest {
    /// The sweep's run id, `sweep-<digits>`; each cell's run id is `<run id>-<10 hex>`. A
    /// sweep over models has `grid-<digits>` and `<run id>-<12 hex>`.
    pub run_id: String,
    /// The plugin's manifest, as the cluster's `coperceive model list --json` names it.
    pub manifest: String,
    pub model: String,
    /// The prepared scenes folder on the cluster.
    pub scenes: String,
    #[serde(default)]
    pub scene_ids: Vec<String>,
    /// The raw data folder, for a model that reads raw files; empty for none.
    #[serde(default)]
    pub raw_root: String,
    /// `key=value` model options (`--option`), each passed as one word.
    #[serde(default)]
    pub options: Vec<String>,
    /// The plugin's own interpreter (`--plugin-python`), passed exactly as given; empty: the
    /// manifest's environment.
    #[serde(default)]
    pub plugin_python: String,
    /// Fault field name to its values, each the number as typed (`0.5`).
    pub axes: BTreeMap<String, Vec<String>>,
    /// The fault seeds; not used by a sweep over models without a fault field.
    pub seeds: Vec<String>,
    /// How many tasks run at once, 1 to 8.
    pub limit: u32,
    /// The array's own GPU request and node features; empty for the manifest's.
    #[serde(default)]
    pub gres: String,
    #[serde(default)]
    pub constraint: String,
    /// The models a sweep compares, all of the plugin of `manifest`. Empty: a robustness sweep
    /// of `model`. With models the run id is `grid-<digits>`, `model` is the first of them, and
    /// `axes` and `seeds` may be empty; the command is `crate::sweep_grid`'s.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub models: Vec<GridModel>,
    /// The plugin's name in the cluster's list; empty without `models`.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub plugin: String,
    /// Only in the submission of a grid: `files_sha256` of the written plan.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub files_sha256: String,
    /// The varied faults of single agents; empty for none.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub agents: Vec<AgentAxis>,
    /// The method that corrects the faulted poses of every cell; None: no repair. A sweep over
    /// models cannot have one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub repair: Option<RepairChoice>,
}

impl SweepArrayRequest {
    /// Whether this sweep compares models, as a grid of experiments.
    pub fn is_grid(&self) -> bool {
        !self.models.is_empty()
    }
}

/// One varied fault of one agent.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AgentAxis {
    /// The agent's id, as the scenes have it.
    pub agent: String,
    /// The keys inside the agent's block: a field of [`AGENT_FIELDS`]; `sensor_dropout` and a
    /// sensor id; or `lidar_calibration`, a sensor id, a part and an axis.
    pub path: Vec<String>,
    /// Its values, each the number as typed.
    pub values: Vec<String>,
}

/// One model of a sweep over models.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GridModel {
    /// The model's key in the manifest.
    pub key: String,
    /// Its checkpoint file on the cluster; empty for a model that takes none.
    #[serde(default)]
    pub checkpoint: String,
}

/// The three lines coperceive prints before it writes an array, kept as printed, with the
/// numbers in them.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ArrayLimits {
    pub lines: Vec<String>,
    pub job_name: String,
    pub tasks: u32,
    pub at_once: u32,
    pub time_limit: String,
    /// `<hours> <GPU|CPU> hours`, as in the third line.
    pub bound: String,
}

/// One task of the task map: its index, its cell's run id and the arguments only it takes.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ArrayCell {
    pub index: u32,
    pub run_id: String,
    pub argv: Vec<String>,
}

/// A written (or submitted) job array, as the cluster's coperceive wrote it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SweepArrayPlan {
    /// The command that ran, as the dialog showed it.
    pub command: String,
    /// The sweep's `--out` on the cluster.
    pub out: String,
    pub limits: ArrayLimits,
    /// `<out>/.slurm/<run id>.array.sbatch`, byte for byte.
    pub script: String,
    /// `<out>/.slurm/<run id>.array.tasks.txt`, byte for byte.
    pub task_map: String,
    pub cells: Vec<ArrayCell>,
    /// The array's job id: set by a submission, or when the same sweep was already
    /// submitted (its files are then kept as they were submitted).
    pub job_id: Option<String>,
    /// The `warning: ...` lines coperceive printed on standard error, as printed (the
    /// command line shows them too).
    pub warnings: Vec<String>,
    /// For a grid: SHA-256 of `script` followed by `task_map`, for its submission.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub files_sha256: String,
}

pub(crate) fn pattern(text: &str) -> Regex {
    Regex::new(text).expect("a fixed pattern")
}

pub(crate) fn no_control(text: &str) -> bool {
    !text.chars().any(char::is_control)
}

/// A folder on the cluster that the command names: absolute, inside the profile's data or
/// code folders, one line. `~` is refused: the command quotes every word, so it would not
/// be expanded.
pub(crate) fn cluster_folder(
    profile: &ServerProfile,
    path: &str,
    what: &str,
) -> Result<String, String> {
    if path.starts_with('~') {
        return Err(format!(
            "Give the {what} as an absolute path that starts with /: the sweep's command \
             quotes every path, so ~ would not be expanded."
        ));
    }
    validate_path_in_roots(profile, path, what)?;
    Ok(path.to_string())
}

/// The prepared scenes folder, as typed. The results folder is allowed here too, because the
/// app itself prepares scenes there and the viewer streams them from there.
pub(crate) fn scenes_folder(profile: &ServerProfile, path: &str) -> Result<String, String> {
    if crate::run_predictions::check_stream_root(profile, path, "scenes").is_ok() {
        return Ok(path.to_string());
    }
    // The narrower rule names what is wrong with the path. Only its list of folders would be
    // too short.
    cluster_folder(profile, path, "scenes folder").map_err(|error| {
        if !error.contains("is outside this server's data and code folders.") {
            return error;
        }
        let mut roots = profile.data_roots.clone();
        roots.extend(profile.code_roots.iter().cloned());
        roots.push(profile.results_root.clone());
        format!(
            "The scenes folder path {path:?} is outside this server's data, code and results \
             folders. Pick a path under {roots:?}."
        )
    })
}

/// A number of the definition as typed: digits with at most one point and an optional
/// leading minus, which YAML and JSON read as the same number.
fn number_text(axis: &str, text: &str) -> Result<String, String> {
    let text = text.trim();
    if !pattern(r"^-?(0|[1-9][0-9]{0,8})(\.[0-9]{1,9})?$").is_match(text) {
        return Err(format!(
            "The value {text:?} of {axis} is not a plain number. Write it with digits and at \
             most one point, for example 0.5."
        ));
    }
    Ok(text.to_string())
}

/// A field's values as a JSON list, the numbers as typed.
fn value_list(name: &str, values: &[String]) -> Result<String, String> {
    let mut seen: Vec<String> = Vec::new();
    for value in values {
        let number = number_text(name, value)?;
        if seen.contains(&number) {
            return Err(format!(
                "{name} lists {number} twice. Give each value once."
            ));
        }
        seen.push(number);
    }
    Ok(format!("[{}]", seen.join(",")))
}

/// The varied fault fields in coperceive's order, each with its values as a JSON list. The
/// numbers are passed as typed.
pub(crate) fn axis_lists(
    request: &SweepArrayRequest,
) -> Result<Vec<(&'static str, String)>, String> {
    if let Some(unknown) = request
        .axes
        .keys()
        .find(|name| !AXES.contains(&name.as_str()))
    {
        return Err(format!(
            "{unknown:?} is not a field a sweep can vary. Use one of {}.",
            AXES.join(", ")
        ));
    }
    let mut lists: Vec<(&'static str, String)> = Vec::new();
    for axis in AXES {
        let Some(values) = request.axes.get(axis) else {
            continue;
        };
        if !values.is_empty() {
            lists.push((axis, value_list(axis, values)?));
        }
    }
    Ok(lists)
}

/// `text` as a JSON string.
pub(crate) fn json_text(text: &str) -> String {
    serde_json::Value::from(text).to_string()
}

/// The place of a fault in coperceive's order of one agent's faults: its field, its sensor,
/// its part and its axis.
type FaultRank<'a> = (usize, &'a str, usize, usize);

/// The place of the fault at `path`; None for a path that is no fault of one agent.
fn path_rank(path: &[String]) -> Option<FaultRank<'_>> {
    let at = |list: &[&str], word: &str| list.iter().position(|known| *known == word);
    let words: Vec<&str> = path.iter().map(String::as_str).collect();
    Some(match words[..] {
        [SENSOR_DROPOUT, sensor] => (AGENT_FIELDS.len(), sensor, 0, 0),
        [LIDAR_CALIBRATION, sensor, part, axis] => (
            AGENT_FIELDS.len() + 1,
            sensor,
            at(&CALIBRATION_PARTS, part)?,
            at(&CALIBRATION_AXES, axis)?,
        ),
        [name] => (at(&AGENT_FIELDS, name)?, "", 0, 0),
        _ => return None,
    })
}

/// Refuses an agent or sensor id that would not arrive as it is. The definition is read as
/// YAML, where U+2028 and U+2029 are line breaks, also inside quotes, and U+FEFF, U+FFFE and
/// U+FFFF are not allowed.
fn check_id(what: &str, id: &str) -> Result<(), String> {
    let changed = "\u{2028}\u{2029}\u{feff}\u{fffe}\u{ffff}";
    let arrives = no_control(id) && !id.chars().any(|letter| changed.contains(letter));
    if id.is_empty() || id.len() > 255 || !arrives {
        return Err(format!(
            "The {what} id {id:?} cannot be passed: it is empty, longer than 255 bytes, or holds a \
             control character or line separator. Remove this field; run it with a sweep file on \
             the cluster if the scene really has such an id."
        ));
    }
    Ok(())
}

/// The varied faults of single agents in coperceive's order (agents by id), each with its
/// values as a JSON list.
pub(crate) fn agent_axes(request: &SweepArrayRequest) -> Result<Vec<(&AgentAxis, String)>, String> {
    let mut axes: Vec<((&str, FaultRank<'_>), &AgentAxis, String)> = Vec::new();
    for axis in &request.agents {
        let label = format!("{} of agent {:?}", axis.path.join("."), axis.agent);
        check_id("agent", &axis.agent)?;
        let Some(rank) = path_rank(&axis.path) else {
            return Err(format!(
                "{label} is not a fault of one agent that a sweep can vary. Set it in the Fault \
                 studio again and choose Make this a sweep\u{2026}."
            ));
        };
        if let Some(sensor) = axis.path.get(1) {
            check_id("sensor", sensor)?;
        }
        if axis.values.is_empty() {
            return Err(format!(
                "{label} has no value. Give at least one, or remove the field."
            ));
        }
        let place = (axis.agent.as_str(), rank);
        if axes.iter().any(|(known, _, _)| *known == place) {
            return Err(format!("{label} is given twice. Give each field once."));
        }
        axes.push((place, axis, value_list(&label, &axis.values)?));
    }
    axes.sort_by(|a, b| a.0.cmp(&b.0));
    Ok(axes
        .into_iter()
        .map(|(_, axis, values)| (axis, values))
        .collect())
}

/// Lists under their keys as nested JSON, for example `{"uav":{"pose_offset_x":[0,1]}}`. Rows
/// with the same first key must follow one another.
fn nested_json(rows: &[(Vec<&str>, &str)]) -> String {
    if let [(keys, values)] = rows {
        if keys.is_empty() {
            return values.to_string();
        }
    }
    let blocks: Vec<String> = rows
        .chunk_by(|a, b| a.0[0] == b.0[0])
        .map(|block| {
            let inner: Vec<(Vec<&str>, &str)> = block
                .iter()
                .map(|(keys, values)| (keys[1..].to_vec(), *values))
                .collect();
            format!("{}:{}", json_text(block[0].0[0]), nested_json(&inner))
        })
        .collect();
    format!("{{{}}}", blocks.join(","))
}

/// The fault seeds as a JSON list.
pub(crate) fn seed_list(request: &SweepArrayRequest) -> Result<String, String> {
    if request.seeds.is_empty() {
        return Err("The sweep needs at least one seed, for example 0.".to_string());
    }
    let mut seeds: Vec<String> = Vec::new();
    for seed in &request.seeds {
        let seed = seed.trim();
        if !pattern(r"^(0|[1-9][0-9]{0,8})$").is_match(seed) {
            return Err(format!(
                "The seed {seed:?} is not a whole number of at least 0. Write it with digits only."
            ));
        }
        if seeds.iter().any(|known| known == seed) {
            return Err(format!(
                "The seed {seed} is given twice. Give each seed once."
            ));
        }
        seeds.push(seed.to_string());
    }
    Ok(format!("[{}]", seeds.join(",")))
}

/// The sweep definition the command takes in place of a file: a JSON mapping of each
/// varied field to its values, then `agents` when faults of single agents are varied, then
/// `seeds`, all in coperceive's order. coperceive parses the numbers and writes each cell's
/// fault spec itself.
pub fn definition_text(request: &SweepArrayRequest) -> Result<String, String> {
    let lists = axis_lists(request)?;
    let agents = agent_axes(request)?;
    if lists.is_empty() && agents.is_empty() {
        return Err(format!(
            "The sweep varies no field. Give values for at least one of {}.",
            AXES.join(", ")
        ));
    }
    let seeds = seed_list(request)?;
    let field = |(name, values): &(&str, String)| format!("\"{name}\":{values},");
    let mut fields: String = lists.iter().map(field).collect();
    if !agents.is_empty() {
        let rows: Vec<(Vec<&str>, &str)> = agents
            .iter()
            .map(|(axis, values)| {
                let path = axis.path.iter().map(String::as_str);
                let keys = std::iter::once(axis.agent.as_str()).chain(path).collect();
                (keys, values.as_str())
            })
            .collect();
        fields.push_str(&format!("\"agents\":{},", nested_json(&rows)));
    }
    Ok(format!("{{{fields}\"seeds\":{seeds}}}"))
}

/// The sweep's `--out`: `<results_root>/sweeps/<run id>`, inside the results folder.
pub fn sweep_out(profile: &ServerProfile, run_id: &str) -> Result<String, String> {
    check_run_id(run_id)?;
    if !profile.results_root.starts_with('/') {
        return Err(format!(
            "The server's results folder {:?} is not an absolute path. Give it as a path that \
             starts with / in the server's settings, then try again.",
            profile.results_root
        ));
    }
    let root = normalise_path(&profile.results_root, "results_root")?;
    let out = format!("{}/{SWEEPS_FOLDER}/{run_id}", root.trim_end_matches('/'));
    profile.validate_output_dir(&out)?;
    Ok(out)
}

/// Where one cell of a sweep is, for the viewer: its run folder's parent (the sweep's
/// `--out`, where each cell's run comes home), the prepared scenes and the raw data folder
/// the sweep ran on (empty for none), each checked as the viewer's stream checks a path.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CellPaths {
    pub store: String,
    pub scenes: String,
    pub raw_root: String,
}

/// The paths of the cell `cell_run_id` of the sweep `request`: the cell must be one of this
/// sweep's (`<sweep run id>-<10 hex>`, or 12 hex for a sweep over models); any other name is
/// refused before anything runs. Reads nothing on the cluster.
pub fn cell_paths(
    profile: &ServerProfile,
    request: &SweepArrayRequest,
    cell_run_id: &str,
) -> Result<CellPaths, String> {
    let store = sweep_out(profile, &request.run_id)?;
    let own = cell_run_id
        .strip_prefix(&format!("{}-", request.run_id))
        .is_some_and(|digest| digest.len() == digest_len(&request.run_id));
    if !own || !crate::run_predictions::is_sweep_cell(cell_run_id) {
        return Err(format!(
            "{cell_run_id:?} is not a cell of sweep {}. Refresh the sweep's task states and \
             open the cell from its matrix again.",
            request.run_id
        ));
    }
    let check = crate::run_predictions::check_stream_root;
    let scenes = check(profile, request.scenes.trim(), "scenes")?;
    let raw_root = match request.raw_root.trim() {
        "" => String::new(),
        raw => check(profile, raw, "raw root")?,
    };
    Ok(CellPaths {
        store,
        scenes,
        raw_root,
    })
}

/// Whether a run id is that of a sweep over models: a grid of experiments.
pub(crate) fn is_grid_id(run_id: &str) -> bool {
    run_id.starts_with("grid-")
}

/// How many hex digits coperceive adds to the run id for a cell's.
fn digest_len(run_id: &str) -> usize {
    10 + 2 * usize::from(is_grid_id(run_id))
}

fn check_run_id(run_id: &str) -> Result<(), String> {
    if !pattern(r"^(sweep|grid)-[0-9]{1,20}$").is_match(run_id) {
        return Err(format!(
            "{run_id:?} is not a sweep run id the app makes (sweep-<digits>, or grid-<digits> for \
             a sweep over models). Start the sweep again from the Sweeps page."
        ));
    }
    Ok(())
}

/// The plugin's manifest as the cluster listed it.
pub(crate) fn manifest_file(request: &SweepArrayRequest) -> Result<&str, String> {
    let manifest = request.manifest.trim();
    if !manifest.starts_with('/')
        || !no_control(manifest)
        || !(manifest.ends_with(".yaml") || manifest.ends_with(".yml"))
    {
        return Err(format!(
            "The manifest {manifest:?} is not a manifest file the cluster listed. Choose the \
             model again from the cluster's list."
        ));
    }
    Ok(manifest)
}

pub(crate) fn check_model(model: &str) -> Result<(), String> {
    if !pattern(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$").is_match(model) {
        return Err(format!(
            "The model name {model:?} is not one a manifest declares. Choose the model again from \
             the cluster's list."
        ));
    }
    Ok(())
}

pub(crate) fn check_scene_ids(request: &SweepArrayRequest) -> Result<(), String> {
    for id in &request.scene_ids {
        if id.is_empty() || id.starts_with('-') || id.contains(',') || !no_control(id) {
            return Err(format!(
                "The scene id {id:?} cannot be passed: a scene id is not empty, does not start \
                 with -, and has no comma or control character. Correct the scene ids."
            ));
        }
    }
    Ok(())
}

/// The key of a `key=value` model option.
pub(crate) fn option_key(option: &str) -> Result<&str, String> {
    let (key, _) = option.split_once('=').unwrap_or((option, ""));
    if !option.contains('=')
        || !pattern(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$").is_match(key)
        || !no_control(option)
    {
        return Err(format!(
            "The model option {option:?} is not key=value with a key of letters, digits, _, . \
             and - and no control character. Correct the model options."
        ));
    }
    Ok(key)
}

/// The plugin's own interpreter; None when the request names none.
pub(crate) fn interpreter(request: &SweepArrayRequest) -> Result<Option<&str>, String> {
    if request.plugin_python.trim().is_empty() {
        return Ok(None);
    }
    validate_plugin_python(&request.plugin_python).map_err(|_| {
        format!(
            "The plugin interpreter {:?} is not a full path on one line. Give the full path of \
             the plugin's python on the cluster.",
            request.plugin_python
        )
    })?;
    Ok(Some(&request.plugin_python))
}

/// The Slurm words a sweep and a grid share: the partition, the scratch template and the
/// array's own GPU request and node features.
pub(crate) fn slurm_words(
    profile: &ServerProfile,
    request: &SweepArrayRequest,
) -> Result<Vec<(&'static str, String)>, String> {
    if !(1..=ARRAY_LIMIT_MAX).contains(&request.limit) {
        return Err(format!(
            "{} tasks at once is outside 1 to {ARRAY_LIMIT_MAX}. Choose a number in that range.",
            request.limit
        ));
    }
    let partition = profile.defaults.partition.as_deref().map(str::trim);
    let partition = partition.filter(|text| !text.is_empty()).ok_or_else(|| {
        "The server has no default partition, and coperceive never guesses one. Set the \
         partition in the server's settings, then try again."
            .to_string()
    })?;
    let scratch = profile.scratch_template.to_string();
    let mut words = vec![
        ("--slurm-partition", partition.to_string()),
        ("--slurm-scratch-template", scratch),
    ];
    let gres = request.gres.trim();
    if !gres.is_empty() {
        words.push(("--slurm-gres", validate_gres_override(gres)?.to_string()));
    }
    let constraint = request.constraint.trim();
    if !constraint.is_empty() {
        let constraint = validate_constraint_override(constraint)?;
        words.push(("--slurm-constraint", constraint.to_string()));
    }
    Ok(words)
}

/// The argv of the sweep's command, with the profile's coperceive command first. With
/// `submit` it is the same command with `--submit` at the end. Runs nothing.
pub fn sweep_argv(
    profile: &ServerProfile,
    request: &SweepArrayRequest,
    submit: bool,
) -> Result<Vec<String>, String> {
    if request.is_grid() {
        return crate::sweep_grid::grid_argv(profile, request, submit);
    }
    if is_grid_id(&request.run_id) {
        return Err(format!(
            "{} is the run id of a sweep over models, and this one names none. Start the sweep \
             again from the Sweeps page.",
            request.run_id
        ));
    }
    let out = sweep_out(profile, &request.run_id)?;
    let definition = definition_text(request)?;
    let manifest = manifest_file(request)?;
    check_model(&request.model)?;
    let scenes = scenes_folder(profile, request.scenes.trim())?;
    // The definition names at least one fault, which is all the second argument says.
    let repair = requested_repair(request.repair.as_ref(), &definition)?;
    let mut args: Vec<String> = vec![
        "robustness".into(),
        "sweep".into(),
        definition,
        "--manifest".into(),
        manifest.to_string(),
        "--model".into(),
        request.model.clone(),
        "--scenes".into(),
        scenes,
    ];
    check_scene_ids(request)?;
    if !request.scene_ids.is_empty() {
        args.push("--scene-ids".into());
        args.push(request.scene_ids.join(","));
    }
    if !request.raw_root.trim().is_empty() {
        args.push("--raw-root".into());
        args.push(cluster_folder(
            profile,
            request.raw_root.trim(),
            "raw data folder",
        )?);
    }
    for option in &request.options {
        option_key(option)?;
        args.push("--option".into());
        args.push(option.clone());
    }
    if let Some(python) = interpreter(request)? {
        args.push(PLUGIN_PYTHON_FLAG.into());
        args.push(python.to_string());
    }
    args.extend(repair_words(repair.as_ref()));
    let slurm = slurm_words(profile, request)?;
    let results = normalise_path(&profile.results_root, "results_root")?;
    args.extend(
        [
            "--out",
            out.as_str(),
            "--run-id",
            request.run_id.as_str(),
            "--slurm",
            "--slurm-array",
            "--slurm-array-limit",
        ]
        .map(str::to_string),
    );
    args.push(request.limit.to_string());
    for (flag, value) in slurm {
        args.extend([flag.to_string(), value]);
        if flag == "--slurm-partition" {
            args.extend(["--slurm-results".to_string(), results.clone()]);
        }
    }
    if submit {
        args.push("--submit".into());
    }
    Ok(coperceive_argv(profile, &args))
}

/// The command line the dialog shows and the app runs over SSH, every word quoted.
pub fn sweep_command(
    profile: &ServerProfile,
    request: &SweepArrayRequest,
    submit: bool,
) -> Result<String, String> {
    Ok(quote_remote_argv(&sweep_argv(profile, request, submit)?))
}

/// A count of the limits' first line; a cell count that is not written is one cell.
fn count(found: Option<regex::Match<'_>>) -> Option<u32> {
    found.map_or(Some(1), |text| text.as_str().parse().ok())
}

/// The limits coperceive printed first. Text a login shell printed before them is skipped;
/// the three lines must follow one another in coperceive's words.
pub fn parse_limits(stdout: &str, run_id: &str) -> Result<ArrayLimits, String> {
    let lines: Vec<&str> = stdout.lines().collect();
    let first = pattern(
        r"^array job (model-[A-Za-z0-9._-]+): (?:1 cell|([0-9]{1,6}) cells), at most ([0-9]{1,2}) running at once$",
    );
    let second = pattern(r"^time limit per task: ([0-9:-]{5,16})$");
    let third = pattern(
        r"^upper bound: ([0-9]{1,9}\.[0-9]{2} (?:GPU|CPU) hours) \(.*\); a task that ends earlier uses less$",
    );
    let missing = || {
        "The cluster's coperceive did not print the job array's limits, so nothing can be \
         shown to confirm. Check that the cluster runs coperceive 0.2.0 or later."
            .to_string()
    };
    let at = lines
        .iter()
        .position(|line| first.is_match(line))
        .ok_or_else(missing)?;
    let (Some(head), Some(time), Some(bound)) = (
        first.captures(lines[at]),
        lines.get(at + 1).and_then(|line| second.captures(line)),
        lines.get(at + 2).and_then(|line| third.captures(line)),
    ) else {
        return Err(missing());
    };
    let job_name = head[1].to_string();
    if !job_name.ends_with(&format!("-{run_id}")) {
        return Err(format!(
            "The cluster's coperceive named the job array {job_name:?}, which is not the job of \
             sweep {run_id}. Nothing more was run. Check that the server's coperceive command \
             runs coperceive 0.2.0 or later, then write the job array again."
        ));
    }
    Ok(ArrayLimits {
        lines: lines[at..at + 3]
            .iter()
            .map(|line| line.to_string())
            .collect(),
        job_name,
        tasks: count(head.get(2)).ok_or_else(missing)?,
        at_once: count(head.get(3)).ok_or_else(missing)?,
        time_limit: time[1].to_string(),
        bound: bound[1].to_string(),
    })
}

/// The tasks of a task map, in task order: the reader of the format coperceive writes
/// (`read_array_task_map` in coperceive/models/slurm.py). It writes nothing; anything that
/// is not that format is refused.
pub fn parse_task_map(text: &str, run_id: &str) -> Result<Vec<ArrayCell>, String> {
    let damaged = |why: &str| {
        format!(
            "The task map coperceive wrote cannot be read ({why}). Nothing more was run. Write \
             the job array again; if this comes back, check that the cluster's coperceive is \
             0.2.0 or later."
        )
    };
    // Every line ends with a line break, and only "\n" ends a line (an argument may hold
    // other separators), as the writer and the job's shell have it.
    let body = text
        .strip_suffix('\n')
        .ok_or_else(|| damaged("its last line has no line break"))?;
    let mut lines = body.split('\n');
    let header = lines.next();
    // Only the tasks of a grid can stage a checkpoint each.
    let staged = is_grid_id(run_id) && header == Some(TASKS_HEADER_2);
    if !staged && header != Some(TASKS_HEADER) {
        return Err(damaged("its first line is not the task map header"));
    }
    let task_line = pattern(r"^task\t(0|[1-9][0-9]{0,5})\t([^\t]+)\t([1-9][0-9]{0,3})$");
    let digits = digest_len(run_id);
    let cell_id = pattern(&format!(r"^{}-[0-9a-f]{{{digits}}}$", regex::escape(run_id)));
    let mut cells: Vec<ArrayCell> = Vec::new();
    while let Some(line) = lines.next() {
        let found = task_line
            .captures(line)
            .ok_or_else(|| damaged("a task line is damaged"))?;
        let index: u32 = found[1]
            .parse()
            .map_err(|_| damaged("a task number is damaged"))?;
        if index as usize != cells.len() {
            return Err(damaged("the tasks are not numbered 0, 1, 2, ..."));
        }
        let cell = found[2].to_string();
        if !cell_id.is_match(&cell) || cells.iter().any(|known| known.run_id == cell) {
            return Err(damaged("a run id is not one of this sweep's cells"));
        }
        let count: usize = found[3]
            .parse()
            .map_err(|_| damaged("an argument count is damaged"))?;
        let mut argv: Vec<String> = Vec::new();
        for _ in 0..count {
            let argument = lines
                .next()
                .ok_or_else(|| damaged("an argument is missing"))?;
            if !no_control(argument) {
                return Err(damaged("an argument has a control character"));
            }
            argv.push(argument.to_string());
        }
        if staged {
            // Shown with the rest of the task map; the page keeps no copy of its own.
            let file = lines.next().unwrap_or_default();
            if !file.starts_with('/') || file.ends_with('/') || !no_control(file) {
                return Err(damaged("a task's checkpoint file is missing or damaged"));
            }
        }
        cells.push(ArrayCell {
            index,
            run_id: cell,
            argv,
        });
    }
    if cells.is_empty() {
        return Err(damaged("it lists no task"));
    }
    Ok(cells)
}

/// The last line coperceive printed on standard error: its refusal comes last, after any
/// text the login shell printed on start.
pub(crate) fn last_error_line(result: &CommandResult) -> String {
    result
        .stderr
        .lines()
        .map(str::trim)
        .rev()
        .find(|line| !line.is_empty())
        .unwrap_or(
            "it stopped without a message (run the command from the dialog in a terminal on the \
             server to see why)",
        )
        .to_string()
}

/// `line` as a sentence: a full stop is added unless it already ends one.
pub(crate) fn sentence(line: &str) -> String {
    if line.ends_with(['.', '!', '?']) {
        line.to_string()
    } else {
        format!("{line}.")
    }
}

/// The message for a coperceive that does not know the command; None for any other failure.
fn too_old(request: &SweepArrayRequest, result: &CommandResult) -> Option<String> {
    let says = |text: &str| result.stderr.contains(text);
    if request.is_grid() {
        return crate::sweep_grid::too_old(result);
    }
    let old = says("unrecognized arguments") || says("invalid choice: 'robustness'");
    old.then(|| TOO_OLD.to_string())
}

/// `<out>/.slurm/<run id>.array.<suffix>`, read back unchanged and at most 1 MiB.
fn read_back(
    runner: &dyn RemoteRunner,
    out: &str,
    run_id: &str,
    suffix: &str,
) -> Result<String, String> {
    let path = format!("{out}/.slurm/{run_id}.array.{suffix}");
    let command = format!("head -c {} -- {}", MAX_READ_BYTES + 1, shell_quote(&path));
    let result = runner.run(&command, READ_TIMEOUT, None).map_err(|error| {
        format!(
            "Could not read {path} on the cluster: {error}. Check the connection to the \
                 server, then write the job array again."
        )
    })?;
    if !result.success {
        return Err(format!(
            "Could not read {path} on the cluster: {} Write the job array again.",
            sentence(&last_error_line(&result))
        ));
    }
    if result.stdout.len() > MAX_READ_BYTES {
        return Err(format!(
            "{path} is larger than 1 MiB, so the app does not show it. Use fewer cells."
        ));
    }
    Ok(result.stdout)
}

fn run_confirmed(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &SweepArrayRequest,
    submit: bool,
    confirmed: &str,
) -> Result<(String, CommandResult), String> {
    let command = sweep_command(profile, request, submit)?;
    if command != confirmed {
        return Err(CHANGED.to_string());
    }
    let result = runner
        .run(&command, COMMAND_TIMEOUT, None)
        .map_err(|error| {
            format!(
                "Could not run coperceive on the cluster: {error}. Check the connection to the \
                 server and try again (coperceive never submits the same sweep twice)."
            )
        })?;
    Ok((command, result))
}

/// What coperceive wrote, read back: its limits, the script and the task map.
fn written(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &SweepArrayRequest,
    command: String,
    result: &CommandResult,
    job_id: Option<String>,
) -> Result<SweepArrayPlan, String> {
    let out = sweep_out(profile, &request.run_id)?;
    let limits = parse_limits(&result.stdout, &request.run_id)?;
    let script = read_back(runner, &out, &request.run_id, "sbatch")?;
    let task_map = read_back(runner, &out, &request.run_id, "tasks.txt")?;
    let cells = parse_task_map(&task_map, &request.run_id)?;
    if cells.len() != limits.tasks as usize {
        return Err(format!(
            "The task map lists {} tasks and the limits {}; the files do not belong together. \
             Write the job array again.",
            cells.len(),
            limits.tasks
        ));
    }
    let shown = format!("{script}{task_map}");
    let grid = request.is_grid();
    Ok(SweepArrayPlan {
        files_sha256: if grid { sha256_hex(shown.as_bytes()) } else { String::new() },
        command,
        out,
        limits,
        script,
        task_map,
        cells,
        job_id,
        warnings: result
            .stderr
            .lines()
            .map(str::trim)
            .filter(|line| line.starts_with("warning: "))
            .map(str::to_string)
            .collect(),
    })
}

/// The job id in `already submitted as job array <id>;` or `job <id>`.
pub(crate) fn job_id_in(stdout: &str, prefix: &str) -> Option<String> {
    stdout.lines().find_map(|line| {
        let rest = line.strip_prefix(prefix)?;
        let id: String = rest.chars().take_while(char::is_ascii_digit).collect();
        let tail = &rest[id.len()..];
        (!id.is_empty() && id.len() <= 20 && (tail.is_empty() || tail.starts_with(';')))
            .then_some(id)
    })
}

/// Step 1: runs the confirmed command without `--submit` on the login node and reads back
/// what it wrote. Nothing is submitted. When the same sweep was already submitted,
/// coperceive keeps its files and the plan carries that array's job id.
pub fn write_array(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &SweepArrayRequest,
    confirmed: &str,
) -> Result<SweepArrayPlan, String> {
    let (command, result) = run_confirmed(runner, profile, request, false, confirmed)?;
    if !result.success {
        if let Some(old) = too_old(request, &result) {
            return Err(old);
        }
        return Err(format!(
            "The cluster's coperceive did not write the job array: {} When the cause is fixed, \
             write the job array again.",
            sentence(&last_error_line(&result))
        ));
    }
    let kept = job_id_in(&result.stdout, "already submitted as job array ");
    written(runner, profile, request, command, &result, kept)
}

/// Step 2: runs the confirmed command with `--submit`. coperceive plans the sweep again,
/// prints the limits, submits the array once and records its job id; the app reads the
/// files back, so what it shows is what was submitted.
pub fn submit_array(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &SweepArrayRequest,
    confirmed: &str,
) -> Result<SweepArrayPlan, String> {
    let (command, result) = run_confirmed(runner, profile, request, true, confirmed)?;
    let job_id = job_id_in(&result.stdout, "job ");
    if !result.success {
        if let Some(old) = too_old(request, &result) {
            return Err(old);
        }
        let last = last_error_line(&result);
        // The answer to an earlier submission was lost: the array is there to be followed.
        let sent = pattern("already submitted as job array ([0-9]{1,20});");
        if let Some(known) = sent.captures(&last) {
            return Err(format!(
                "Job array {} was already submitted for this sweep, and nothing was submitted \
                 again. Choose Write job array… once more: the page then follows that array.",
                &known[1]
            ));
        }
        return Err(match job_id {
            Some(id) => format!(
                "Job array {id} was submitted, but coperceive stopped after that: {} Do what it \
                 says before you submit this sweep again.",
                sentence(&last)
            ),
            None => format!(
                "The cluster's coperceive did not submit the job array: {} When the cause is \
                 fixed, submit the job array again.",
                sentence(&last)
            ),
        });
    }
    let job_id = job_id.ok_or_else(|| {
        "The cluster's coperceive finished without printing a job id, so the app cannot follow \
         the array. Look for it with squeue on the cluster before you submit again."
            .to_string()
    })?;
    written(runner, profile, request, command, &result, Some(job_id))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    const CASES: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../tests/fixtures/plan_parity/sweep_array_cases.json"
    ));

    fn cases() -> serde_json::Value {
        serde_json::from_str(CASES).expect("sweep_array_cases.json")
    }

    fn profile() -> ServerProfile {
        serde_json::from_value(cases()["profile"].clone()).expect("the fixture's profile")
    }

    fn request(name: &str) -> SweepArrayRequest {
        let all = cases();
        let case = all["cases"]
            .as_array()
            .unwrap()
            .iter()
            .find(|case| case["name"] == name)
            .unwrap_or_else(|| panic!("no case {name}"))
            .clone();
        serde_json::from_value(case["request"].clone()).expect("the case's request")
    }

    #[test]
    fn a_cell_opens_only_from_its_own_sweep_with_checked_paths() {
        let profile = profile();
        let mut request = request("two_axes_one_seed");
        let paths = cell_paths(&profile, &request, "sweep-1790000000-0a1b2c3d4e").expect("a cell");
        assert_eq!(
            paths,
            CellPaths {
                store: "/data/results/sweeps/sweep-1790000000".to_string(),
                scenes: "/data/scenes/prepared".to_string(),
                raw_root: String::new(),
            }
        );
        for name in [
            "sweep-1790000001-0a1b2c3d4e",
            "sweep-1790000000",
            "sweep-1790000000-0A1B2C3D4E",
            "sweep-1790000000-0a1b2c3d4e/x",
            "plan-1790000000-0a1b2c3d4e",
            "sweep-17900000000-a1b2c3d4e",
        ] {
            let error = cell_paths(&profile, &request, name).unwrap_err();
            assert!(
                error.contains("is not a cell of sweep sweep-1790000000"),
                "{name}: {error}"
            );
        }
        request.raw_root = "/data/raw/v2x".to_string();
        let cell = "sweep-1790000000-0a1b2c3d4e";
        assert_eq!(
            cell_paths(&profile, &request, cell).unwrap().raw_root,
            "/data/raw/v2x"
        );
        request.scenes = "/home/other/scenes".to_string();
        assert!(cell_paths(&profile, &request, cell)
            .unwrap_err()
            .contains("outside"));
        request.scenes = "/data/scenes/prepared".to_string();
        request.run_id = "../sweep-1".to_string();
        assert!(cell_paths(&profile, &request, "../sweep-1-0a1b2c3d4e").is_err());
    }

    const TASK_MAP: &str = "coperceive-array-tasks 1\n\
        task\t0\tsweep-1790000000-0123456789\t1\n\
        --perturb=latency_frames=0,pose_noise_xy=0,seed=0\n\
        task\t1\tsweep-1790000000-abcdef0123\t1\n\
        --perturb=latency_frames=0,pose_noise_xy=0.5,seed=0\n";

    fn limits_text(tasks: u32) -> String {
        format!(
            "array job model-fake-sweep-1790000000: {tasks} cells, at most 1 running at once\n\
             time limit per task: 00:20:00\n\
             upper bound: 0.67 CPU hours ({tasks} tasks x 00:20:00 x 1 CPU); a task that ends \
             earlier uses less\n"
        )
    }

    #[derive(Default)]
    struct Fake {
        calls: Mutex<Vec<String>>,
        answers: Mutex<Vec<(String, CommandResult)>>,
    }

    impl Fake {
        fn answer(self, needle: &str, success: bool, stdout: &str, stderr: &str) -> Self {
            self.answers.lock().unwrap().push((
                needle.to_string(),
                CommandResult {
                    success,
                    stdout: stdout.to_string(),
                    stderr: stderr.to_string(),
                },
            ));
            self
        }

        fn calls(&self) -> Vec<String> {
            self.calls.lock().unwrap().clone()
        }
    }

    impl RemoteRunner for Fake {
        fn run(
            &self,
            command: &str,
            _: Duration,
            _: Option<&str>,
        ) -> Result<CommandResult, String> {
            self.calls.lock().unwrap().push(command.to_string());
            for word in ["sbatch ", "squeue", "sacct", "scancel"] {
                assert!(
                    !command.starts_with(word),
                    "the app ran {word} itself: {command}"
                );
            }
            let answers = self.answers.lock().unwrap();
            for (needle, answer) in answers.iter().rev() {
                if command.contains(needle.as_str()) {
                    return Ok(answer.clone());
                }
            }
            Ok(CommandResult {
                success: false,
                stdout: String::new(),
                stderr: "no fake answer".to_string(),
            })
        }
    }

    #[test]
    fn every_parity_case_renders_the_committed_command() {
        let all = cases();
        let profile = profile();
        for case in all["cases"].as_array().unwrap() {
            let name = case["name"].as_str().unwrap();
            let request: SweepArrayRequest =
                serde_json::from_value(case["request"].clone()).unwrap();
            let committed: Vec<String> = serde_json::from_value(case["app_argv"].clone()).unwrap();
            assert_eq!(
                sweep_argv(&profile, &request, false).unwrap(),
                committed,
                "{name}"
            );
            let mut submit = committed.clone();
            submit.push("--submit".to_string());
            assert_eq!(
                sweep_argv(&profile, &request, true).unwrap(),
                submit,
                "{name}"
            );
            assert_eq!(
                sweep_command(&profile, &request, false).unwrap(),
                quote_remote_argv(&committed),
                "{name}"
            );
        }
    }

    #[test]
    fn hostile_values_stay_one_quoted_word_each() {
        let profile = profile();
        let request = request("hostile_values");
        let argv = sweep_argv(&profile, &request, false).unwrap();
        let command = quote_remote_argv(&argv);
        for word in &argv {
            // Each word is one quoted word of the command, and nothing in it is left for the
            // shell to expand.
            assert!(command.contains(&shell_quote(word)), "{word}");
        }
        let scenes = &argv[argv.iter().position(|word| word == "--scenes").unwrap() + 1];
        assert!(scenes.contains(' ') && scenes.contains('\'') && scenes.contains('$'));
        let option = argv
            .iter()
            .find(|word| word.starts_with("misbehave="))
            .unwrap();
        assert!(
            option.contains('`') && option.contains("=-") && !option.is_ascii(),
            "{option}"
        );
        assert!(
            command.contains("'misbehave=-x it'\\''s \"q\" $HOME `id` \u{fc}'"),
            "{command}"
        );
    }

    #[test]
    fn the_definition_lists_the_fields_in_coperceives_order_with_the_numbers_as_typed() {
        let mut request = request("two_axes_one_seed");
        request.axes = BTreeMap::from([
            (
                "pose_noise_xy".to_string(),
                vec!["0".to_string(), " 0.5".to_string()],
            ),
            (
                "latency_frames".to_string(),
                vec!["1".to_string(), "0".to_string()],
            ),
            ("max_agents".to_string(), Vec::new()),
        ]);
        request.seeds = vec!["2".to_string(), "0".to_string()];
        assert_eq!(
            definition_text(&request).unwrap(),
            r#"{"latency_frames":[1,0],"pose_noise_xy":[0,0.5],"seeds":[2,0]}"#
        );
    }

    fn agent_axis(agent: &str, path: &[&str], values: &[&str]) -> AgentAxis {
        let text = |words: &[&str]| words.iter().map(|word| word.to_string()).collect();
        AgentAxis {
            agent: agent.to_string(),
            path: text(path),
            values: text(values),
        }
    }

    #[test]
    fn faults_of_single_agents_are_nested_in_coperceives_order_whatever_the_requests() {
        let mut request = request("two_axes_one_seed");
        request.axes = BTreeMap::new();
        let calibration = |sensor, part, axis| ["lidar_calibration", sensor, part, axis];
        request.agents = vec![
            agent_axis("car-2", &["time_offset_ms"], &["100", " 0"]),
            agent_axis("-1", &calibration("top", "drift_per_s", "x"), &["0.10"]),
            agent_axis("-1", &calibration("top", "offset", "yaw"), &["-1"]),
            agent_axis("-1", &calibration("top", "offset", "roll"), &["2"]),
            agent_axis("-1", &calibration("rear", "offset", "yaw"), &["3"]),
            agent_axis("-1", &["sensor_dropout", "top"], &["0.5"]),
            agent_axis("-1", &["pose_offset_yaw"], &["5"]),
            agent_axis("-1", &["pose_offset_x"], &["1.0"]),
        ];
        assert_eq!(
            definition_text(&request).unwrap(),
            concat!(
                r#"{"agents":{"-1":{"pose_offset_x":[1.0],"pose_offset_yaw":[5],"#,
                r#""sensor_dropout":{"top":[0.5]},"#,
                r#""lidar_calibration":{"rear":{"offset":{"yaw":[3]}},"#,
                r#""top":{"offset":{"roll":[2],"yaw":[-1]},"drift_per_s":{"x":[0.10]}}}},"#,
                r#""car-2":{"time_offset_ms":[100,0]}},"seeds":[0]}"#,
            )
        );
    }

    #[test]
    fn a_fault_of_one_agent_or_a_repair_the_command_cannot_carry_is_refused() {
        let profile = profile();
        let base = request("agents_and_a_repair");
        let refused = |change: &dyn Fn(&mut SweepArrayRequest), needle: &str| {
            let mut request = base.clone();
            change(&mut request);
            let error = sweep_argv(&profile, &request, false).unwrap_err();
            assert!(error.contains(needle), "{needle:?} not in {error:?}");
            assert!(error.ends_with('.'), "{error}");
        };
        for path in [
            &["drop"][..],
            &[],
            &["pose_noise_xy"],
            &["pose_offset_x", "lidar"],
            &["sensor_dropout"],
            &["lidar_calibration", "lidar", "offset"],
            &["lidar_calibration", "lidar", "offset", "w"],
            &["lidar_calibration", "lidar", "drift", "yaw"],
        ] {
            refused(
                &|r| r.agents = vec![agent_axis("uav", path, &["1"])],
                "is not a fault of one agent that a sweep can vary",
            );
        }
        let long = "\u{e9}".repeat(128);
        for id in [
            "",
            "a\nb",
            "a\u{85}b",
            "a\u{2028}b",
            "\u{feff}a",
            long.as_str(),
        ] {
            refused(&|r| r.agents[0].agent = id.to_string(), "The agent id");
            refused(
                &|r| r.agents = vec![agent_axis("uav", &["sensor_dropout", id], &["1"])],
                "The sensor id",
            );
        }
        let offset = |values: &[&str]| agent_axis("uav", &["pose_offset_x"], values);
        refused(
            &|r| r.agents = vec![offset(&[])],
            "pose_offset_x of agent \"uav\" has no value",
        );
        refused(
            &|r| r.agents = vec![offset(&["1e-3"])],
            "of pose_offset_x of agent \"uav\" is not a plain number",
        );
        refused(
            &|r| r.agents = vec![offset(&["1", "1"])],
            "pose_offset_x of agent \"uav\" lists 1 twice",
        );
        refused(
            &|r| r.agents = vec![offset(&["1"]), offset(&["2"])],
            "is given twice",
        );
        refused(
            &|r| (r.axes, r.agents) = (BTreeMap::new(), Vec::new()),
            "varies no field",
        );
        let repair = |name: &str, options: &[&str]| {
            Some(RepairChoice {
                name: name.to_string(),
                options: options.iter().map(|option| option.to_string()).collect(),
            })
        };
        refused(&|r| r.repair = repair(" ", &["k=1"]), "names no method");
        refused(&|r| r.repair = repair("x", &["cell_m"]), "Write it as K=V");
        refused(&|r| r.repair = repair("x", &["k=\n"]), "control character");
        refused(&|r| r.repair = repair("x", &["k=1", "k=2"]), "given twice");
        // An id of 255 bytes, and one that starts with a dash, are passed.
        let mut odd = base.clone();
        odd.agents[0].agent = format!("-{}", "\u{e9}".repeat(127));
        assert!(sweep_argv(&profile, &odd, false).is_ok());
    }

    #[test]
    fn a_request_without_the_new_fields_is_saved_as_it_was() {
        for case in cases()["cases"].as_array().unwrap() {
            let request: SweepArrayRequest =
                serde_json::from_value(case["request"].clone()).unwrap();
            let saved = serde_json::to_value(&request).unwrap();
            for key in ["agents", "repair"] {
                assert_eq!(saved.get(key), case["request"].get(key), "{key}");
            }
        }
    }

    #[test]
    fn the_scenes_may_be_in_the_results_folder_and_the_raw_data_may_not() {
        let profile = profile();
        let prepared = "/data/results/coperceive-cache/v2xset/0123456789ab/test";
        let mut request = request("two_axes_one_seed");
        request.scenes = format!(" {prepared}/ ");
        let argv = sweep_argv(&profile, &request, false).unwrap();
        let at = argv.iter().position(|word| word == "--scenes").unwrap();
        assert_eq!(argv[at + 1], format!("{prepared}/"));
        request.raw_root = prepared.to_string();
        let error = sweep_argv(&profile, &request, false).unwrap_err();
        assert!(
            error.contains("outside this server's data and code folders"),
            "{error}"
        );
    }

    #[test]
    fn requests_the_command_cannot_carry_are_refused_with_what_to_do() {
        let profile = profile();
        let base = request("two_axes_one_seed");
        let refused = |change: &dyn Fn(&mut SweepArrayRequest), needle: &str| {
            let mut request = base.clone();
            change(&mut request);
            let error = sweep_argv(&profile, &request, false).unwrap_err();
            assert!(error.contains(needle), "{needle:?} not in {error:?}");
            assert!(error.ends_with('.'), "{error}");
        };
        refused(
            &|r| r.run_id = "sweep-1; rm -rf ~".into(),
            "not a sweep run id",
        );
        refused(&|r| r.run_id = "../sweep-1".into(), "not a sweep run id");
        refused(&|r| r.axes = BTreeMap::new(), "varies no field");
        refused(
            &|r| r.axes = BTreeMap::from([("comm_range".to_string(), vec!["1".to_string()])]),
            "not a field a sweep can vary",
        );
        for bad in ["1e-3", "0x10", ".5", "1,5", "nan", "", "00", "--1"] {
            refused(
                &|r| {
                    r.axes = BTreeMap::from([("pose_noise_xy".to_string(), vec![bad.to_string()])])
                },
                "not a plain number",
            );
        }
        refused(
            &|r| {
                r.axes = BTreeMap::from([(
                    "pose_noise_xy".to_string(),
                    vec!["0.5".into(), "0.5".into()],
                )])
            },
            "twice",
        );
        refused(&|r| r.seeds = Vec::new(), "at least one seed");
        refused(&|r| r.seeds = vec!["-1".into()], "not a whole number");
        refused(&|r| r.seeds = vec!["1".into(), "1".into()], "given twice");
        refused(&|r| r.scenes = "~/scenes".into(), "absolute path");
        refused(
            &|r| r.scenes = "/etc/scenes".into(),
            "outside this server's data, code and results folders. Pick a path under \
             [\"/data/scenes\", \"/data/raw\", \"/data/code\", \"/data/results\"].",
        );
        refused(&|r| r.scenes = "/data/scenes/../../etc".into(), "'..'");
        refused(&|r| r.raw_root = "relative/raw".into(), "absolute path");
        refused(
            &|r| r.scene_ids = vec!["-x".into()],
            "does not start with -",
        );
        refused(&|r| r.scene_ids = vec!["a,b".into()], "no comma");
        refused(&|r| r.scene_ids = vec!["a\nb".into()], "control character");
        refused(&|r| r.options = vec!["no-equals".into()], "key=value");
        refused(&|r| r.options = vec!["-k=v".into()], "key=value");
        refused(
            &|r| r.options = vec!["k=line\nbreak".into()],
            "control character",
        );
        refused(&|r| r.manifest = "relative/model.yaml".into(), "manifest");
        refused(&|r| r.manifest = "/data/code/model.txt".into(), "manifest");
        refused(&|r| r.model = "-m".into(), "model name");
        refused(
            &|r| r.plugin_python = "bin/python".into(),
            "not a full path",
        );
        refused(&|r| r.limit = 0, "outside 1 to 8");
        refused(&|r| r.limit = 9, "outside 1 to 8");
        refused(&|r| r.gres = "gpu:1 --x".into(), "GPU request");
        refused(
            &|r| r.constraint = "a&b|c".into(),
            "node feature constraint",
        );
        let mut no_partition = profile.clone();
        no_partition.defaults.partition = None;
        let error = sweep_argv(&no_partition, &base, false).unwrap_err();
        assert!(error.contains("no default partition"), "{error}");
    }

    #[test]
    fn the_limits_are_read_as_coperceive_prints_them() {
        let printed = format!("Welcome to the cluster\n{}wrote /x\n", limits_text(4));
        let limits = parse_limits(&printed, "sweep-1790000000").unwrap();
        assert_eq!(limits.lines.len(), 3);
        assert_eq!(
            limits.lines[0],
            "array job model-fake-sweep-1790000000: 4 cells, at most 1 running at once"
        );
        assert_eq!(limits.job_name, "model-fake-sweep-1790000000");
        assert_eq!((limits.tasks, limits.at_once), (4, 1));
        assert_eq!(limits.time_limit, "00:20:00");
        assert_eq!(limits.bound, "0.67 CPU hours");
        let one = "array job model-fake-sweep-1: 1 cell, at most 1 running at once\n\
                   time limit per task: 1-00:00:00\n\
                   upper bound: 24.00 GPU hours (1 task x 1-00:00:00 x 1 GPU); a task that ends earlier uses less\n";
        let limits = parse_limits(one, "sweep-1").unwrap();
        assert_eq!(
            (
                limits.tasks,
                limits.time_limit.as_str(),
                limits.bound.as_str()
            ),
            (1, "1-00:00:00", "24.00 GPU hours")
        );
        // Another sweep's job, a missing line or lines out of order are refused.
        assert!(parse_limits(&limits_text(4), "sweep-2")
            .unwrap_err()
            .contains("not the job of sweep"));
        let cut: String = limits_text(4)
            .lines()
            .take(2)
            .map(|line| format!("{line}\n"))
            .collect();
        assert!(parse_limits(&cut, "sweep-1790000000").is_err());
        assert!(parse_limits("", "sweep-1790000000").is_err());
    }

    #[test]
    fn the_limits_the_command_line_prints_for_each_case_are_read() {
        // limits_lines are the CLI's own output for the case (tests/test_sweep_array_app_parity.py
        // holds them to it).
        for case in cases()["cases"].as_array().unwrap() {
            let request: SweepArrayRequest =
                serde_json::from_value(case["request"].clone()).unwrap();
            let lines: Vec<String> = serde_json::from_value(case["limits_lines"].clone()).unwrap();
            let limits = parse_limits(&format!("{}\n", lines.join("\n")), &request.run_id).unwrap();
            assert_eq!(limits.lines, lines);
            assert_eq!(limits.at_once, request.limit);
            let combinations: usize = request.axes.values().map(Vec::len).product();
            let of_agents: usize = request.agents.iter().map(|a| a.values.len()).product();
            let cells = combinations * of_agents * request.seeds.len();
            assert_eq!(limits.tasks as usize, cells);
            assert_eq!(limits.time_limit, "00:20:00");
        }
    }

    #[test]
    fn the_task_map_is_read_strictly_and_never_rewritten() {
        let cells = parse_task_map(TASK_MAP, "sweep-1790000000").unwrap();
        assert_eq!(cells.len(), 2);
        assert_eq!(cells[1].run_id, "sweep-1790000000-abcdef0123");
        assert_eq!(
            cells[1].argv,
            vec!["--perturb=latency_frames=0,pose_noise_xy=0.5,seed=0"]
        );
        for (from, to) in [
            ("coperceive-array-tasks 1", "coperceive-array-tasks 2"),
            ("task\t1\t", "task\t2\t"),
            ("sweep-1790000000-abcdef0123", "sweep-1790000000-0123456789"),
            ("sweep-1790000000-abcdef0123", "other-1-abcdef0123"),
            (
                "\t1\n--perturb=latency_frames=0,pose_noise_xy=0.5",
                "\t2\n--perturb=latency_frames=0,pose_noise_xy=0.5",
            ),
            ("pose_noise_xy=0.5", "pose_noise_xy=0.5\u{1b}"),
        ] {
            let damaged = TASK_MAP.replace(from, to);
            assert_ne!(damaged, TASK_MAP);
            assert!(
                parse_task_map(&damaged, "sweep-1790000000").is_err(),
                "{to:?}"
            );
        }
        assert!(parse_task_map("coperceive-array-tasks 1\n", "sweep-1790000000").is_err());
        assert!(parse_task_map(TASK_MAP.trim_end(), "sweep-1790000000").is_err());
        assert!(parse_task_map(&format!("{TASK_MAP}\n"), "sweep-1790000000").is_err());
    }

    fn written_files(fake: Fake, out: &str) -> Fake {
        fake.answer(
            &format!("{out}/.slurm/sweep-1790000000.array.sbatch"),
            true,
            "#!/bin/bash\necho script\n",
            "",
        )
        .answer(
            &format!("{out}/.slurm/sweep-1790000000.array.tasks.txt"),
            true,
            TASK_MAP,
            "",
        )
    }

    #[test]
    fn writing_runs_only_the_confirmed_command_and_reads_the_files_back_unchanged() {
        let profile = profile();
        let request = request("two_axes_one_seed");
        let out = sweep_out(&profile, &request.run_id).unwrap();
        let command = sweep_command(&profile, &request, false).unwrap();
        let mut two = request.clone();
        two.axes = BTreeMap::from([("pose_noise_xy".to_string(), vec!["0".into(), "0.5".into()])]);
        let command_two = sweep_command(&profile, &two, false).unwrap();
        let printed = format!(
            "{}wrote {out}/.slurm/sweep-1790000000.array.sbatch\n",
            limits_text(2)
        );
        let fake = written_files(
            Fake::default().answer("robustness", true, &printed, ""),
            &out,
        );
        // A command other than the one shown runs nothing.
        assert_eq!(
            write_array(&fake, &profile, &two, &command).unwrap_err(),
            CHANGED
        );
        assert!(fake.calls().is_empty());
        let plan = write_array(&fake, &profile, &two, &command_two).unwrap();
        assert_eq!(plan.command, command_two);
        assert_eq!(plan.script, "#!/bin/bash\necho script\n");
        assert_eq!(plan.task_map, TASK_MAP);
        assert_eq!(plan.cells.len(), 2);
        assert_eq!(plan.job_id, None);
        assert!(plan.warnings.is_empty());
        assert_eq!(plan.limits.tasks, 2);
        let calls = fake.calls();
        assert_eq!(calls[0], command_two);
        assert!(!calls[0].contains("--submit"));
        assert!(calls[1].starts_with("head -c 1048577 -- "), "{}", calls[1]);
        assert_eq!(calls.len(), 3);
    }

    #[test]
    fn coperceives_warnings_are_kept_beside_the_limits() {
        let profile = profile();
        let request = request("two_axes_one_seed");
        let out = sweep_out(&profile, &request.run_id).unwrap();
        let command = sweep_command(&profile, &request, false).unwrap();
        let fake = written_files(
            Fake::default().answer(
                "robustness",
                true,
                &limits_text(2),
                "Welcome to the cluster\nwarning: the manifest does not say whether the model reads its frames\n",
            ),
            &out,
        );
        let plan = write_array(&fake, &profile, &request, &command).unwrap();
        assert_eq!(
            plan.warnings,
            vec!["warning: the manifest does not say whether the model reads its frames"]
        );
    }

    struct Down;

    impl RemoteRunner for Down {
        fn run(&self, _: &str, _: Duration, _: Option<&str>) -> Result<CommandResult, String> {
            Err("the connection was closed".to_string())
        }
    }

    #[test]
    fn errors_after_the_command_say_what_to_do() {
        let profile = profile();
        let request = request("two_axes_one_seed");
        let command = sweep_command(&profile, &request, false).unwrap();
        let error = write_array(&Down, &profile, &request, &command).unwrap_err();
        assert!(
            error.contains("the connection was closed. Check the connection to the server"),
            "{error}"
        );
        let error =
            read_back(&Down, "/data/results/sweeps/sweep-1", "sweep-1", "sbatch").unwrap_err();
        assert!(
            error.ends_with("then write the job array again."),
            "{error}"
        );
        let damaged = TASK_MAP.replace("task\t1\t", "task\t2\t");
        let error = parse_task_map(&damaged, "sweep-1790000000").unwrap_err();
        assert!(
            error.contains("Write the job array again") && error.ends_with("0.2.0 or later."),
            "{error}"
        );
        let error = parse_limits(&limits_text(4), "sweep-2").unwrap_err();
        assert!(
            error.ends_with("then write the job array again."),
            "{error}"
        );
        let silent = Fake::default().answer("robustness", false, "", "");
        let error = write_array(&silent, &profile, &request, &command).unwrap_err();
        assert!(
            error.contains("in a terminal on the server to see why). When the cause is fixed")
                && error.ends_with("write the job array again."),
            "{error}"
        );
        let unread = Fake::default().answer("head -c", false, "", "head: cannot open it.\n");
        let error =
            read_back(&unread, "/data/results/sweeps/sweep-1", "sweep-1", "sbatch").unwrap_err();
        assert!(
            error.ends_with(": head: cannot open it. Write the job array again."),
            "{error}"
        );
        let refused = Fake::default().answer("--submit", false, "", "no partition\n");
        let submit = sweep_command(&profile, &request, true).unwrap();
        let error = submit_array(&refused, &profile, &request, &submit).unwrap_err();
        assert!(
            error.ends_with(": no partition. When the cause is fixed, submit the job array again."),
            "{error}"
        );
    }

    #[test]
    fn a_task_count_that_is_not_the_limits_one_is_refused() {
        let profile = profile();
        let request = request("two_axes_one_seed");
        let out = sweep_out(&profile, &request.run_id).unwrap();
        let command = sweep_command(&profile, &request, false).unwrap();
        let fake = written_files(
            Fake::default().answer("robustness", true, &limits_text(4), ""),
            &out,
        );
        let error = write_array(&fake, &profile, &request, &command).unwrap_err();
        assert!(error.contains("lists 2 tasks and the limits 4"), "{error}");
    }

    #[test]
    fn coperceives_refusal_and_an_older_coperceive_are_said_plainly() {
        let profile = profile();
        let request = request("two_axes_one_seed");
        let command = sweep_command(&profile, &request, false).unwrap();
        let fake = Fake::default().answer(
            "robustness",
            false,
            "",
            "banner\nthe sweep has 80 cells (80 perturbation combinations x 1 seed), over the limit of 64; reduce the grid or raise it with --max-cells\n",
        );
        let error = write_array(&fake, &profile, &request, &command).unwrap_err();
        assert!(
            error.ends_with(
                "raise it with --max-cells. When the cause is fixed, write the job array again."
            ),
            "{error}"
        );
        let fake = Fake::default().answer(
            "robustness",
            false,
            "",
            "error: unrecognized arguments: --slurm-array\n",
        );
        assert_eq!(
            write_array(&fake, &profile, &request, &command).unwrap_err(),
            TOO_OLD
        );
    }

    #[test]
    fn a_kept_array_carries_its_job_id() {
        let profile = profile();
        let request = request("two_axes_one_seed");
        let out = sweep_out(&profile, &request.run_id).unwrap();
        let command = sweep_command(&profile, &request, false).unwrap();
        let printed = format!(
            "{}kept {out}/.slurm/sweep-1790000000.array.sbatch\n#!/bin/bash\nalready submitted as job array 4242; see it with robustness status\n",
            limits_text(2)
        );
        let fake = written_files(
            Fake::default().answer("robustness", true, &printed, ""),
            &out,
        );
        assert_eq!(
            write_array(&fake, &profile, &request, &command)
                .unwrap()
                .job_id
                .as_deref(),
            Some("4242")
        );
    }

    #[test]
    fn submitting_runs_the_confirmed_submit_command_once_and_reports_the_job_id() {
        let profile = profile();
        let request = request("two_axes_one_seed");
        let out = sweep_out(&profile, &request.run_id).unwrap();
        let plan_command = sweep_command(&profile, &request, false).unwrap();
        let submit_command = sweep_command(&profile, &request, true).unwrap();
        let printed = format!(
            "{}wrote {out}/.slurm/sweep-1790000000.array.sbatch\n#!/bin/bash\njobs are fine\njob 4243\nsubmitted 1 job array for 2 cells; see it with robustness status\n",
            limits_text(2)
        );
        let fake = written_files(Fake::default().answer("--submit", true, &printed, ""), &out);
        // The plan's command is not the submit command: nothing runs.
        assert_eq!(
            submit_array(&fake, &profile, &request, &plan_command).unwrap_err(),
            CHANGED
        );
        assert!(fake.calls().is_empty());
        let plan = submit_array(&fake, &profile, &request, &submit_command).unwrap();
        assert_eq!(plan.job_id.as_deref(), Some("4243"));
        let calls = fake.calls();
        assert_eq!(
            calls
                .iter()
                .filter(|call| call.contains("robustness"))
                .count(),
            1
        );
        assert!(calls[0].ends_with(" --submit"));
        // A record that could not be written after sbatch answered: the id is said.
        let fake = Fake::default().answer(
            "--submit",
            false,
            &format!("{}job 4244\n", limits_text(2)),
            "Job array 4244 was submitted, but its record could not be completed; cancel it with scancel 4244.\n",
        );
        let error = submit_array(&fake, &profile, &request, &submit_command).unwrap_err();
        assert!(error.starts_with("Job array 4244 was submitted"), "{error}");
        // The answer to an earlier submission was lost, and the user submits again.
        let again = "This sweep was already submitted as job array 4243; a second submission \
             would run every cell again.\n";
        let fake = Fake::default().answer("--submit", false, "", again);
        let error = submit_array(&fake, &profile, &request, &submit_command).unwrap_err();
        assert!(
            error.starts_with("Job array 4243 was already submitted for this sweep")
                && error.ends_with("the page then follows that array."),
            "{error}"
        );
        let fake = Fake::default().answer("--submit", true, &limits_text(2), "");
        assert!(submit_array(&fake, &profile, &request, &submit_command)
            .unwrap_err()
            .contains("without printing a job id"));
    }

    #[test]
    fn the_axes_are_coperceives() {
        // The same names, in the same order, as in coperceive/robustness/sweep.py.
        let source = include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../coperceive/robustness/sweep.py"
        ))
        .replace("\r\n", "\n");
        let names = |list: &str| -> Vec<&str> {
            let start = source.find(list).unwrap() + list.len();
            let end = start + source[start..].find(')').unwrap();
            let parts = source[start..end].split(',').map(str::trim);
            let quoted = parts.map(|part| part.trim_matches('"'));
            quoted.filter(|part| !part.is_empty()).collect()
        };
        assert_eq!(names("\nAXES: tuple[str, ...] = ("), AXES.to_vec());
        let mut fields = AGENT_FIELDS.to_vec();
        fields.extend([SENSOR_DROPOUT, LIDAR_CALIBRATION]);
        assert_eq!(names("\nAGENT_FIELDS: tuple[str, ...] = ("), fields);
        let parts = names("\n_CALIBRATION_PARTS = (");
        assert_eq!(parts, CALIBRATION_PARTS.to_vec());
    }
}
