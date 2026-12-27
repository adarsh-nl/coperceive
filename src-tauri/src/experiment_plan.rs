// SPDX-License-Identifier: Apache-2.0
//! An experiment as the app's run plan request (v0.2 experiment builder, part a3e).
//!
//! An experiment is the `experiment` block of a reproducibility capsule (repro card version
//! 2): dataset, scenes, model, checkpoint, evaluation and fault spec, without paths.
//! `coperceive experiment plan` turns it and its `--bind NAME=PATH` values into the command
//! line of `coperceive model run --slurm --evaluate` and is the reference (ADR 0021).
//! [`experiment_plan_request`] maps the same experiment and the same bindings onto the
//! [`RunPlanRequest`] New evaluation sends, so the plan the app builds, saves and renders
//! runs the job the CLI writes. The plan parity cases named `experiment_*` hold the two
//! equal.
//!
//! What an app plan cannot honour is refused, never dropped. A fault spec travels only as
//! the text coperceive wrote for it (a capsule's `job.perturbation`): the app checks that
//! the text says what the experiment's `fault` object says and passes it unchanged. It never
//! writes or rewrites that text (ADR 0026). Config overrides travel as one text too, the
//! model option `config_overrides` that the experiment builder writes, and only with a
//! check of exactly this run that passed on the cluster (`crate::overrides_check`).

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::overrides_check::{Passed, OPTION as CONFIG_OVERRIDES};
use crate::run_plan::{
    EvalPresetChoice, PipelineEntry, RunPlanRequest, DEFAULT_EVAL_PROTOCOL, EVAL_PROTOCOLS,
};

/// The experiment, and everything besides its block that a plan of it needs.
#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize)]
pub struct ExperimentInput {
    /// The experiment block, with or without its `id`; null when `capsule` is given.
    #[serde(default)]
    pub experiment: Value,
    /// The `--perturb` text coperceive wrote for the experiment's fault spec (a capsule's
    /// `job.perturbation`); None for an experiment without one.
    #[serde(default)]
    pub perturbation: Option<String>,
    /// A capsule (repro card version 2) instead of `experiment` and `perturbation`: its
    /// experiment block and its job's recorded fault spec text are used.
    #[serde(default)]
    pub capsule: Option<Value>,
    /// Where each binding is on the cluster, by the job spec's names: `scenes` (required),
    /// `raw`, `media-1`, `plugin_python` and `option-<name>`.
    #[serde(default)]
    pub bindings: BTreeMap<String, String>,
    /// Model options that name no path, as `K=V` (the CLI's `--option`).
    #[serde(default)]
    pub options: Vec<String>,
    /// The run's own GPU request and node features (the CLI's `--slurm-gres` and
    /// `--slurm-constraint`); None keeps the plan's GPU and the manifest's constraint.
    #[serde(default)]
    pub gres: Option<String>,
    #[serde(default)]
    pub constraint: Option<String>,
    /// The `config_overrides` text of the experiment's `config.overrides`, as the experiment
    /// builder writes it; None for none, or for a capsule, whose job records the text.
    #[serde(default)]
    pub config_overrides: Option<String>,
    /// The last check of overrides that passed on this server. The app sets it; one that
    /// the page sends is ignored.
    #[serde(skip)]
    pub overrides_check: Option<Passed>,
}

/// The model of an experiment's run line, its `--option` values in order and its interpreter.
pub(crate) struct ModelOptions {
    pub model: String,
    pub options: Vec<String>,
    pub plugin_python: String,
}

/// The plan request of an experiment, the run's own resources for its submission, and one
/// note for each fact of the experiment that the app does not check.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ExperimentPlan {
    pub request: RunPlanRequest,
    pub gres: Option<String>,
    pub constraint: Option<String>,
    pub notes: Vec<String>,
    /// The check the plan's overrides passed, for the confirmation; None without overrides.
    pub overrides_check: Option<Passed>,
}

/// The keys of the experiment block that the app maps. Keys it does not read are left to
/// the format's own check (`coperceive experiment plan`, `coperceive repro validate`).
#[derive(Debug, Deserialize)]
struct Block {
    #[serde(default)]
    dataset: Option<Value>,
    split: Split,
    model: Model,
    checkpoint: Checkpoint,
    config: Config,
    eval: Eval,
    fault: Option<Value>,
    seeds: Seeds,
}

#[derive(Debug, Deserialize)]
struct Split {
    scene_count: Option<u64>,
    scene_ids: Option<Vec<String>>,
    scene_ids_sha256: Option<String>,
    listing_sha256: Option<String>,
}

#[derive(Debug, Deserialize)]
struct Model {
    plugin: String,
    key: String,
    plugin_version: Option<String>,
    manifest_sha256: Option<String>,
    code: Option<Value>,
}

#[derive(Debug, Deserialize)]
struct Checkpoint {
    file_name: Option<String>,
    sha256: Option<String>,
    md5: Option<String>,
    size_bytes: Option<u64>,
}

#[derive(Debug, Deserialize)]
struct Config {
    base_sha256: Option<String>,
    overrides: Vec<Value>,
}

#[derive(Debug, Deserialize)]
struct Eval {
    preset: Option<Preset>,
    protocol: Option<String>,
    config_sha256: Option<String>,
}

#[derive(Debug, Deserialize)]
struct Preset {
    id: String,
    sha256: String,
}

#[derive(Debug, Deserialize)]
struct Seeds {
    fault: Option<i64>,
}

/// What the app says while the experiment builder setting is off, as it is by default.
pub const EXPERIMENT_BUILDER_OFF: &str = "The experiment builder is turned off in this app, so \
     it plans no experiment and no plan with a scene selection, a fault spec or a recorded \
     protocol. Plan the experiment on the cluster with coperceive experiment plan instead.";

/// Refuses the plan request fields only an experiment sets (a scene selection, a fault spec,
/// a recorded protocol) while the experiment builder is off, so that no request reaches
/// them before the builder is turned on.
pub fn experiment_fields_allowed(request: &RunPlanRequest, builder_on: bool) -> Result<(), String> {
    let set =
        !request.scene_ids.is_empty() || !request.perturb.is_empty() || request.record_protocol;
    if set && !builder_on {
        return Err(EXPERIMENT_BUILDER_OFF.to_string());
    }
    Ok(())
}

impl ExperimentInput {
    /// The experiment block and its recorded fault spec text: from the capsule when one is
    /// given, otherwise as given.
    pub fn resolved(&self) -> Result<(Value, Option<String>), String> {
        match &self.capsule {
            None => Ok((self.experiment.clone(), self.perturbation.clone())),
            Some(card) if self.experiment.is_null() && self.perturbation.is_none() => {
                from_capsule(card)
            }
            Some(_) => Err(
                "Give either a capsule or an experiment with its fault spec text, not both."
                    .to_string(),
            ),
        }
    }

    /// The value of the option `config_overrides`: the builder's text or the one a capsule's
    /// job records, when it says what the experiment's `config.overrides` says; empty for
    /// none. Whether it is coperceive's canonical text is coperceive's own check.
    pub(crate) fn overrides(&self) -> Result<String, String> {
        let (experiment, _) = self.resolved()?;
        let recorded = || {
            let options = self.capsule.as_ref()?["job"]["options"].as_array()?;
            let row = options.iter().find(|row| row["name"] == CONFIG_OVERRIDES)?;
            row["value"].as_str().map(str::to_string)
        };
        let text = self.config_overrides.clone().or_else(recorded);
        let text = text.unwrap_or_default();
        let rows = experiment["config"]["overrides"].as_array();
        if !same_overrides(&text, rows.map(Vec::as_slice).unwrap_or_default()) {
            return Err(
                "The overrides text of the run does not say what the experiment's \
                 config.overrides says, so the app plans neither. Enter the overrides in the \
                 experiment builder, or plan this experiment with coperceive experiment plan."
                    .to_string(),
            );
        }
        Ok(text)
    }

    /// The model options of the experiment's run line, as New evaluation's plan writes them:
    /// the checkpoint and `ckpt_root`, then the others, the overrides last.
    pub(crate) fn model_options(&self) -> Result<ModelOptions, String> {
        let (experiment, _) = self.resolved()?;
        let paths = Paths::of(&self.bindings)?;
        let mut options: Vec<String> = ["checkpoint", "ckpt_root"]
            .iter()
            .filter_map(|name| Some(format!("{name}={}", paths.options.get(*name)?)))
            .collect();
        options.extend(extras(&paths.options, &self.options, &self.overrides()?)?);
        Ok(ModelOptions {
            model: experiment["model"]["key"]
                .as_str()
                .unwrap_or("")
                .to_string(),
            options,
            plugin_python: paths.plugin_python,
        })
    }
}

/// Whether the text of a `config_overrides` option holds `rows`, the overrides of an
/// experiment. The page's numbers arrive as JSON numbers, which lose how the text spells
/// them (`1.0` or `1`, `1e-05` or `0.00001`), so numbers are equal up to their last digits;
/// the text is what the check and the job get.
fn same_overrides(text: &str, rows: &[Value]) -> bool {
    fn same(one: &Value, other: &Value) -> bool {
        match (one, other) {
            (Value::Object(one), Value::Object(other)) => {
                one.len() == other.len()
                    && one
                        .iter()
                        .all(|(key, value)| other.get(key).is_some_and(|item| same(value, item)))
            }
            (Value::Array(one), Value::Array(other)) => {
                one.len() == other.len() && one.iter().zip(other).all(|(a, b)| same(a, b))
            }
            (Value::Number(one), Value::Number(other)) => {
                let (a, b) = (one.as_f64(), other.as_f64());
                a.zip(b)
                    .is_some_and(|(a, b)| (a - b).abs() <= a.abs() * 1e-15)
            }
            _ => one == other,
        }
    }
    if text.is_empty() {
        return rows.is_empty();
    }
    // An empty list is no canonical text: a run without overrides has no such option.
    !rows.is_empty()
        && serde_json::from_str::<Vec<Value>>(text)
            .is_ok_and(|read| same(&Value::from(read), &Value::from(rows.to_vec())))
}

/// The check that lets the experiment's overrides into a plan, when it needs one: like
/// `coperceive experiment plan`, for overrides or a `config.base_sha256` on a model that
/// takes overrides. The hash is then held against the checked config.
fn checked_overrides(
    input: &ExperimentInput,
    block: &Block,
    takes_overrides: bool,
    manifest: &str,
) -> Result<Option<Passed>, String> {
    let named = &block.config.base_sha256;
    if !takes_overrides && !block.config.overrides.is_empty() {
        return Err(format!(
            "The experiment overrides values of the model's config, but model {} of plugin {} \
             takes no config overrides (its manifest declares no config_overrides option). Set \
             config.overrides to [] to run the checkpoint's own config.",
            block.model.key, block.model.plugin
        ));
    }
    if !takes_overrides || (block.config.overrides.is_empty() && named.is_none()) {
        return Ok(None);
    }
    let passed = input
        .overrides_check
        .as_ref()
        .filter(|passed| passed.covers(input, manifest))
        .ok_or(
            "The config overrides are not checked against this checkpoint's own config, or the \
             overrides, the model, the checkpoint, an option or the interpreter changed since \
             the check. Check the overrides on the cluster, then check the plan again.",
        )?;
    if named.is_some() && passed.base_sha256 != *named {
        return Err(format!(
            "The checkpoint's own config has sha256 {}, the experiment names config.base_sha256 \
             {}: its overrides were written for another config. Bind the checkpoint the \
             experiment was written for.",
            passed.base_sha256.as_deref().unwrap_or("unknown"),
            named.as_deref().unwrap_or("")
        ));
    }
    Ok(Some(passed.clone()))
}

/// The experiment block and the recorded `--perturb` text of a capsule (repro card version
/// 2), for [`ExperimentInput::resolved`].
fn from_capsule(card: &Value) -> Result<(Value, Option<String>), String> {
    let experiment = card
        .get("experiment")
        .filter(|value| value.is_object())
        .ok_or_else(|| {
            "This file holds no experiment block. Open a capsule (repro card version 2) or an \
         experiment file."
                .to_string()
        })?;
    let perturbation = match card.get("job").and_then(|job| job.get("perturbation")) {
        None | Some(Value::Null) => None,
        Some(Value::String(text)) => Some(text.clone()),
        Some(_) => {
            return Err(
                "The capsule's job.perturbation is not text. Export the capsule again \
                        with coperceive."
                    .to_string(),
            )
        }
    };
    Ok((experiment.clone(), perturbation))
}

/// The plan request for `input` on the built-in plugin `pipeline` (from
/// `list_builtin_pipelines`), with the cluster's evaluation presets (`read_eval_presets`).
pub fn experiment_plan_request(
    profile_id: &str,
    pipeline: &PipelineEntry,
    presets: &[EvalPresetChoice],
    input: &ExperimentInput,
) -> Result<ExperimentPlan, String> {
    let (experiment, perturbation) = input.resolved()?;
    let block: Block = serde_json::from_value(experiment).map_err(|error| {
        format!(
            "The experiment is not the experiment block of a capsule ({error}). Write it with \
             coperceive, or check it with coperceive experiment plan."
        )
    })?;
    let plugin = match (&pipeline.builtin, pipeline.source.as_str()) {
        (Some(plugin), "builtin") if plugin.name == block.model.plugin => plugin,
        _ => {
            return Err(format!(
                "The experiment runs a model of the plugin {}, but the chosen plugin is {}. \
                 Choose the installed plugin the experiment names.",
                block.model.plugin, pipeline.name
            ))
        }
    };
    let model = plugin.models.get(&block.model.key).ok_or_else(|| {
        let keys: Vec<&str> = plugin.models.keys().map(String::as_str).collect();
        format!(
            "The cluster's plugin {} has no model {}; its models are {}. Update the cluster's \
             coperceive, or choose an experiment of one of these models.",
            plugin.name,
            block.model.key,
            keys.join(", ")
        )
    })?;
    refuse_unsupported(&block)?;
    let (eval_preset, config_checked) = checked_preset(&block.eval, presets)?;
    let protocol = match block.eval.protocol.as_deref() {
        Some(name) if !EVAL_PROTOCOLS.contains(&name) => {
            return Err(format!(
                "The experiment's eval.protocol is {name:?}; coperceive knows {}. Write the \
                 experiment again with one of them, or with null.",
                EVAL_PROTOCOLS.join(" and ")
            ))
        }
        other => other,
    };
    let perturb = checked_fault(&block, perturbation.as_deref())?;
    let paths = Paths::of(&input.bindings)?;
    let checkpoint = paths.options.get("checkpoint").cloned().unwrap_or_default();
    check_checkpoint(
        &block,
        model.options.iter().any(|name| name == "checkpoint"),
        &checkpoint,
    )?;
    let extras = extras(&paths.options, &input.options, &input.overrides()?)?;
    let overrides_check = checked_overrides(
        input,
        &block,
        model.options.iter().any(|name| name == CONFIG_OVERRIDES),
        pipeline.plugin_manifest.as_deref().unwrap_or(""),
    )?;
    let mut values = BTreeMap::new();
    if !extras.is_empty() {
        values.insert("extras".to_string(), Value::from(extras));
    }
    let request = RunPlanRequest {
        profile_id: profile_id.to_string(),
        pipeline: pipeline.spec.clone(),
        pipeline_source: pipeline.source.clone(),
        registration_path: pipeline.registration_path.clone(),
        plugin_manifest: pipeline.plugin_manifest.clone(),
        values,
        checkpoint,
        split: paths.scenes,
        model: block.model.key.clone(),
        raw_root: paths.raw,
        media_root: paths.media,
        ckpt_root: paths.options.get("ckpt_root").cloned().unwrap_or_default(),
        eval_protocol: protocol.unwrap_or(DEFAULT_EVAL_PROTOCOL).to_string(),
        eval_preset,
        plugin_python: paths.plugin_python,
        environment_override: None,
        // An experiment's job is always scored, as `coperceive experiment plan` writes it.
        evaluate: true,
        scene_ids: block.split.scene_ids.clone().unwrap_or_default(),
        perturb,
        record_protocol: protocol.is_some(),
    };
    Ok(ExperimentPlan {
        request,
        gres: input.gres.clone(),
        constraint: input.constraint.clone(),
        notes: unchecked_notes(&block, config_checked, overrides_check.is_some()),
        overrides_check,
    })
}

/// What a `model run` job cannot honour, refused with the CLI's reason
/// (coperceive/models/experiment_commands.py `_check_supported`), and what an app plan
/// cannot score under: an evaluation config named only by its hash, with neither a preset
/// nor a protocol (the CLI then needs the `eval_config` binding). With a preset or a protocol
/// the job scores under it, and the hash is checked or noted (`checked_preset`).
fn refuse_unsupported(block: &Block) -> Result<(), String> {
    let eval = &block.eval;
    if eval.config_sha256.is_some() && eval.preset.is_none() && eval.protocol.is_none() {
        return Err(
            "The experiment names its evaluation config only by a hash (eval.config_sha256), \
             with no preset or protocol to score under, which an app plan can neither check \
             nor bind. Plan it with coperceive experiment plan and the eval_config binding."
                .to_string(),
        );
    }
    if let Some(ids) = &block.split.scene_ids {
        if ids.is_empty() {
            return Err(
                "split.scene_ids is an empty list; list the scenes, or use null.".to_string(),
            );
        }
        if ids.iter().any(|id| id.contains(',')) {
            return Err("A scene id with a ',' cannot be selected by model run.".to_string());
        }
        if let Some(count) = block.split.scene_count {
            if count != ids.len() as u64 {
                return Err(format!(
                    "The experiment has {count} scenes, the plan selects {}.",
                    ids.len()
                ));
            }
        }
    }
    let fault_seed = block
        .fault
        .as_ref()
        .map(|fault| fault.get("seed").and_then(Value::as_i64));
    let fault_seed = fault_seed.map(|seed| seed.unwrap_or(0));
    if block.seeds.fault != fault_seed {
        let text = |seed: Option<i64>| seed.map_or("null".to_string(), |seed| seed.to_string());
        return Err(format!(
            "seeds.fault is {}, but the fault spec's seed is {}. Make them the same (null when \
             there is no fault spec).",
            text(block.seeds.fault),
            text(fault_seed)
        ));
    }
    Ok(())
}

/// The evaluation preset's id, when the cluster lists a preset of that id and hash, and
/// whether `eval.config_sha256` was checked: a preset's job scores under the preset's own
/// config, whose hash the cluster's list states, so a different hash is refused, as
/// `coperceive experiment plan` refuses it. Without a preset, or from a list that states no
/// config hash, the hash is not checked (a note says so).
fn checked_preset(eval: &Eval, presets: &[EvalPresetChoice]) -> Result<(String, bool), String> {
    let Some(preset) = &eval.preset else {
        return Ok((String::new(), false));
    };
    let listed = presets
        .iter()
        .find(|choice| choice.id == preset.id)
        .ok_or_else(|| {
            format!(
            "The experiment names the evaluation preset {}, which the cluster's coperceive does \
             not list. Update the cluster's coperceive, or write the experiment again with one \
             of its presets.",
            preset.id
        )
        })?;
    if listed.sha256 != preset.sha256 {
        return Err(format!(
            "The experiment names evaluation preset {} with sha256 {}, but the cluster's {} has \
             sha256 {}: its rules are not the ones the experiment was written for. Plan it with \
             the coperceive it was written with, or write the experiment again with this preset.",
            preset.id, preset.sha256, preset.id, listed.sha256
        ));
    }
    let checked = match (&eval.config_sha256, &listed.config_sha256) {
        (Some(wanted), Some(config)) if wanted != config => {
            return Err(format!(
                "The experiment was scored with the evaluation config of sha256 {wanted} \
                 (eval.config_sha256), but the cluster's preset {} scores with the config of \
                 sha256 {config}. Plan it with coperceive experiment plan and the eval_config \
                 binding it was scored with, or write the experiment again with this preset.",
                preset.id
            ))
        }
        (Some(_), Some(_)) => true,
        _ => false,
    };
    Ok((preset.id.clone(), checked))
}

/// The `--perturb` text for the experiment's fault spec: the recorded text, unchanged, when
/// it says what the `fault` object says.
fn checked_fault(block: &Block, text: Option<&str>) -> Result<String, String> {
    match (&block.fault, text) {
        (None, None) => Ok(String::new()),
        (None, Some(_)) => Err(
            "A fault spec text was given, but the experiment has no fault \
                                spec (fault is null). Open the capsule the text belongs to."
                .to_string(),
        ),
        (Some(_), None) => Err(
            "The experiment has a fault spec, and the app passes one only as \
                                the text coperceive wrote for it (a capsule's \
                                job.perturbation). Open the capsule of a run of this \
                                experiment, or plan it with coperceive experiment plan."
                .to_string(),
        ),
        (Some(fault), Some(text)) if fault_matches(fault, text) => Ok(text.to_string()),
        (Some(_), Some(_)) => Err(
            "The fault spec text (job.perturbation) is not the text coperceive writes \
             for the experiment's fault object, or does not say what that object says. \
             Export the capsule again with coperceive instead of editing it."
                .to_string(),
        ),
    }
}

/// Whether `text` is coperceive's canonical `--perturb` text and says what `fault` says:
/// the version 2 JSON text, or the version 1 `key=value` pairs, read back and held against
/// the object with its null fields left out and numbers compared by value. A text that is
/// visibly not the canonical one (another key order, spaces, a key written twice, version 1
/// without its seed) is refused: the CLI's job carries the canonical text, so the app's
/// must too. The text is only read, never written.
pub fn fault_matches(fault: &Value, text: &str) -> bool {
    let read = if text.starts_with('{') {
        canonical_json_layout(text)
            .then(|| serde_json::from_str::<Value>(text).ok())
            .flatten()
    } else {
        canonical_pairs(text)
    };
    read.is_some_and(|read| same_value(fault, &read))
}

/// The keys of a version 1 text in the order coperceive writes them (`_KEYS` in
/// coperceive/robustness/spec.py); the last, `seed`, is always written.
const FAULT_V1_KEYS: [&str; 8] = [
    "latency_frames",
    "latency_ms",
    "packet_loss",
    "pose_noise_xy",
    "pose_noise_yaw",
    "max_agents",
    "agent_dropout",
    "seed",
];

/// A version 1 text's pairs, when they come in coperceive's key order, each key once, with
/// `seed` and plain numbers.
fn canonical_pairs(text: &str) -> Option<Value> {
    let mut read = serde_json::Map::new();
    let mut last: Option<usize> = None;
    for pair in text.split(',') {
        let (key, value) = pair.split_once('=')?;
        let rank = FAULT_V1_KEYS.iter().position(|known| *known == key)?;
        let plain = !value.is_empty()
            && value
                .bytes()
                .all(|b| b.is_ascii_digit() || b"+-.e".contains(&b));
        if last.is_some_and(|last| rank <= last) || !plain {
            return None;
        }
        last = Some(rank);
        let number = serde_json::Number::from_f64(value.parse::<f64>().ok()?)?;
        read.insert(key.to_string(), Value::Number(number));
    }
    (last == Some(FAULT_V1_KEYS.len() - 1)).then_some(Value::Object(read))
}

/// Whether a JSON text is laid out as coperceive's canonical one, read without writing
/// anything: no whitespace outside strings, and the keys of every object in strictly
/// increasing order (sorted, so no key is written twice).
fn canonical_json_layout(text: &str) -> bool {
    let bytes = text.as_bytes();
    // One entry per open object (its last key so far) or array (None).
    let mut open: Vec<Option<Option<String>>> = Vec::new();
    let mut previous = b' ';
    let mut at = 0;
    while at < bytes.len() {
        match bytes[at] {
            b'"' => {
                let start = at;
                at += 1;
                while at < bytes.len() && bytes[at] != b'"' {
                    at += if bytes[at] == b'\\' { 2 } else { 1 };
                }
                if at >= bytes.len() {
                    return false;
                }
                if let (Some(Some(last)), b'{' | b',') = (open.last_mut(), previous) {
                    let Ok(key) = serde_json::from_str::<String>(&text[start..=at]) else {
                        return false;
                    };
                    if last.as_ref().is_some_and(|last| *last >= key) {
                        return false;
                    }
                    *last = Some(key);
                }
            }
            b'{' => open.push(Some(None)),
            b'[' => open.push(None),
            b'}' | b']' => {
                open.pop();
            }
            b' ' | b'\t' | b'\n' | b'\r' => return false,
            _ => {}
        }
        previous = bytes[at];
        at += 1;
    }
    true
}

fn same_value(one: &Value, other: &Value) -> bool {
    match (one, other) {
        (Value::Object(one), Value::Object(other)) => {
            let names = present_keys(one);
            names == present_keys(other)
                && names.iter().all(|key| same_value(&one[*key], &other[*key]))
        }
        (Value::Array(one), Value::Array(other)) => {
            one.len() == other.len() && one.iter().zip(other).all(|(a, b)| same_value(a, b))
        }
        (Value::Number(one), Value::Number(other)) => one.as_f64() == other.as_f64(),
        _ => one == other,
    }
}

/// The keys of `map` whose value is not null, sorted.
fn present_keys(map: &serde_json::Map<String, Value>) -> Vec<&String> {
    let mut keys: Vec<&String> = map
        .iter()
        .filter(|(_, value)| !value.is_null())
        .map(|(key, _)| key)
        .collect();
    keys.sort();
    keys
}

/// The bindings an app plan takes, by the job spec's names.
#[derive(Debug, Default)]
struct Paths {
    scenes: String,
    raw: String,
    media: String,
    plugin_python: String,
    /// `option-<name>` bindings by option name.
    options: BTreeMap<String, String>,
}

impl Paths {
    fn of(bindings: &BTreeMap<String, String>) -> Result<Paths, String> {
        let mut paths = Paths::default();
        for (name, path) in bindings {
            if path.is_empty() {
                return Err(format!(
                    "The binding {name} has no path; give one or leave it out."
                ));
            }
            let slot = match name.as_str() {
                "scenes" => &mut paths.scenes,
                "raw" => &mut paths.raw,
                "media-1" => &mut paths.media,
                "plugin_python" => &mut paths.plugin_python,
                "out" | "manifest" | "python" | "logs" | "results" | "coperceive" => {
                    return Err(format!(
                        "The binding {name} comes from the server profile in the app (the \
                         model list, the results folder and the coperceive command); leave it \
                         out."
                    ))
                }
                other => match other.strip_prefix("option-").filter(|key| !key.is_empty()) {
                    Some(key) => paths.options.entry(key.to_string()).or_default(),
                    None => {
                        return Err(format!(
                            "The binding {name} is not one an app plan takes. It takes scenes, \
                             raw, media-1, plugin_python and option-<name>; plan anything else \
                             with coperceive experiment plan."
                        ))
                    }
                },
            };
            *slot = path.clone();
        }
        if paths.scenes.is_empty() {
            return Err(
                "Bind the scenes folder (scenes): an experiment holds no paths.".to_string(),
            );
        }
        Ok(paths)
    }
}

/// The checkpoint the experiment names must be the bound one, by file name, as
/// `coperceive experiment plan` checks it; its size and hashes are notes. The app passes a
/// checkpoint only as the model option named `checkpoint` (the cluster's model listing
/// does not say which option a manifest's checkpoint is), so a model without that option
/// is a model that takes none here, and an experiment that names a checkpoint file or its
/// size for it is refused, as the CLI refuses it for a model that takes none.
fn check_checkpoint(block: &Block, takes_checkpoint: bool, bound: &str) -> Result<(), String> {
    let named = &block.checkpoint;
    if !takes_checkpoint {
        if named.file_name.is_some() || named.size_bytes.is_some() {
            return Err(format!(
                "The experiment names a checkpoint file, but model {} has no checkpoint \
                 option, which is how the app passes a checkpoint. If the model takes none, \
                 set checkpoint.file_name and checkpoint.size_bytes to null; otherwise plan \
                 it with coperceive experiment plan.",
                block.model.key
            ));
        }
        return Ok(());
    }
    let Some(wanted) = &named.file_name else {
        return Ok(());
    };
    let name = bound.trim_end_matches('/').rsplit('/').next().unwrap_or("");
    if !bound.is_empty() && name != wanted {
        return Err(format!(
            "The checkpoint is {name}, the experiment names {wanted}; bind option-checkpoint to \
             the checkpoint the experiment was written for."
        ));
    }
    Ok(())
}

/// The model options besides the checkpoint and `ckpt_root` (which are plan fields): the
/// other `option-<name>` bindings as `name=path` by name, then the options that name no
/// path, in order, then the experiment's `overrides` text when it has one, where the CLI
/// puts it. An option given twice is refused, as the CLI refuses it, and so are overrides
/// given beside the experiment.
fn extras(
    bound: &BTreeMap<String, String>,
    options: &[String],
    overrides: &str,
) -> Result<Vec<String>, String> {
    let by_hand = format!("{CONFIG_OVERRIDES}=");
    if bound.contains_key(CONFIG_OVERRIDES) || options.iter().any(|o| o.starts_with(&by_hand)) {
        return Err(
            "The config_overrides option of an experiment's job comes from the experiment \
             file's config.overrides, so that the experiment says what ran. Write the overrides \
             there and leave out this option."
                .to_string(),
        );
    }
    let mut extras: Vec<String> = bound
        .iter()
        .filter(|(name, _)| !matches!(name.as_str(), "checkpoint" | "ckpt_root"))
        .map(|(name, path)| format!("{name}={path}"))
        .collect();
    for option in options {
        let key = option.split_once('=').map(|(key, _)| key).unwrap_or("");
        if key.is_empty() {
            return Err(format!("The model option {option:?} must be KEY=VALUE."));
        }
        if key == "checkpoint" || key == "ckpt_root" {
            return Err(format!(
                "The model option {key} names a path; bind it as option-{key} instead."
            ));
        }
        if bound.contains_key(key)
            || options
                .iter()
                .filter(|o| o.starts_with(&format!("{key}=")))
                .count()
                > 1
        {
            return Err(format!(
                "Option {key} is given twice; give each option once."
            ));
        }
        extras.push(option.clone());
    }
    if !overrides.is_empty() {
        extras.push(format!("{by_hand}{overrides}"));
    }
    Ok(extras)
}

/// One note for each fact of the experiment the app does not check when it plans the run.
/// `coperceive experiment plan` checks the scenes, dataset, checkpoint and evaluation config
/// facts against the bound files and notes the others. `config_checked`: the evaluation
/// config's hash was held against the cluster's preset; `base_checked`: the model config's
/// hash was held against the checkpoint's own.
fn unchecked_notes(block: &Block, config_checked: bool, base_checked: bool) -> Vec<String> {
    let dataset = block
        .dataset
        .as_ref()
        .and_then(|dataset| dataset.get("manifest_sha256"));
    let facts = [
        (
            "dataset.manifest_sha256",
            dataset.is_some_and(|value| !value.is_null()),
        ),
        (
            "split.scene_count",
            block.split.scene_ids.is_none() && block.split.scene_count.is_some(),
        ),
        (
            "split.scene_ids_sha256",
            block.split.scene_ids_sha256.is_some(),
        ),
        ("split.listing_sha256", block.split.listing_sha256.is_some()),
        (
            "checkpoint.size_bytes",
            block.checkpoint.size_bytes.is_some(),
        ),
        ("checkpoint.sha256", block.checkpoint.sha256.is_some()),
        ("checkpoint.md5", block.checkpoint.md5.is_some()),
        (
            "config.base_sha256",
            block.config.base_sha256.is_some() && !base_checked,
        ),
        (
            "eval.config_sha256",
            block.eval.config_sha256.is_some() && !config_checked,
        ),
        ("model.plugin_version", block.model.plugin_version.is_some()),
        (
            "model.manifest_sha256",
            block.model.manifest_sha256.is_some(),
        ),
        (
            "model.code",
            block
                .model
                .code
                .as_ref()
                .is_some_and(|code| !code.is_null()),
        ),
    ];
    facts
        .iter()
        .filter(|(_, given)| *given)
        .map(|(field, _)| {
            format!(
                "{field} is not checked when the app plans the run; coperceive experiment plan \
                 on the cluster checks or notes it"
            )
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::hpc::{EnvironmentSetup, PipelineSpec};
    use crate::run_plan::BuiltinPlugin;
    use serde_json::json;

    const PRESET_SHA: &str = "fbba943623807aaf9649fbc96efe97eb1a871973fbfb5f66dcf85dbc8fb57dac";
    const CONFIG_SHA: &str = "18da13b42a31572f82eb9597c8b99e6888d909d5805b70a563e654bd95886302";
    // An agent id with quotes, `$`, a backtick, a leading `-` and non-ASCII, and the text
    // coperceive writes for a version 2 spec that faults it (ASCII escapes, sorted keys).
    const AGENT: &str = "-rsu 'a' \"b\" $HOME `id` \u{e9}";
    const FAULT_TEXT: &str = "{\"agents\":{\"-rsu 'a' \\\"b\\\" $HOME `id` \\u00e9\":\
                              {\"pose_offset_x\":0.5,\"pose_offset_yaw\":10.0}},\
                              \"format\":\"coperceive-fault-spec\",\"format_version\":2,\"seed\":7}";

    /// The OpenCOOD plugin as the cluster lists it (the parity fixture's listing).
    fn opencood() -> PipelineEntry {
        let listing: Value = serde_json::from_str(include_str!(
            "../../tests/fixtures/plan_parity/model_list_no_raw.json"
        ))
        .unwrap();
        let plugin: BuiltinPlugin = serde_json::from_value(listing["plugins"][0].clone()).unwrap();
        PipelineEntry {
            id: "opencood".to_string(),
            name: "opencood".to_string(),
            description: String::new(),
            source: "builtin".to_string(),
            spec: PipelineSpec {
                name: "opencood".to_string(),
                script: plugin.manifest.clone().unwrap(),
                interpreter: vec!["coperceive".to_string()],
                environment: EnvironmentSetup::default(),
                arguments: Vec::new(),
                output_contract: "coperceive-pipeline-1".to_string(),
                description: String::new(),
            },
            registration_path: None,
            plugin_manifest: plugin.manifest.clone(),
            builtin: Some(plugin),
        }
    }

    fn presets() -> Vec<EvalPresetChoice> {
        vec![EvalPresetChoice {
            id: "coperceive-default-v1".to_string(),
            title: "Coperceive default".to_string(),
            summary: String::new(),
            sha256: PRESET_SHA.to_string(),
            approximates: None,
            ranking_scope: "per_frame".to_string(),
            gt_scope: "connected_union".to_string(),
            config_sha256: Some(CONFIG_SHA.to_string()),
        }]
    }

    /// A version 2 fault spec as a run records it (every key, nulls included) that offsets
    /// the pose of [`AGENT`]; [`FAULT_TEXT`] is its canonical text.
    fn fault_v2() -> Value {
        let mut agents = serde_json::Map::new();
        agents.insert(
            AGENT.to_string(),
            json!({"pose_offset_x": 0.5, "pose_offset_yaw": 10.0}),
        );
        json!({
            "format": "coperceive-fault-spec", "format_version": 2, "seed": 7,
            "latency_frames": null, "latency_ms": null, "packet_loss": null,
            "pose_noise_xy": null, "pose_noise_yaw": null, "max_agents": null,
            "agent_dropout": null, "agents": Value::Object(agents)
        })
    }

    /// The experiment of the A3d verification in shape: two scenes of a folder, the
    /// registered V2XSet CoBEVT checkpoint, no preset, no fault.
    fn experiment() -> Value {
        json!({
            "dataset": {"id": null, "version": null, "manifest_sha256": null, "adapter": null},
            "split": {"name": "test", "scene_count": 2, "scene_ids": ["scene-b", "scene-a"],
                      "scene_ids_sha256": null, "listing_sha256": null},
            "model": {"plugin": "opencood", "plugin_version": null, "key": "cobevt-lidar-v2xset",
                      "manifest_sha256": null, "code": null},
            "checkpoint": {"file_name": "cobevt.zip", "sha256": null, "md5": null,
                           "size_bytes": 11},
            "config": {"base_sha256": null, "overrides": []},
            "eval": {"preset": null, "protocol": null, "config_sha256": null},
            "fault": null,
            "seeds": {"fault": null, "model": null}
        })
    }

    fn input(experiment: Value) -> ExperimentInput {
        let bindings = [
            ("scenes", "/data/v2xset/scenes"),
            ("option-checkpoint", "/data/v2xset/checkpoints/cobevt.zip"),
            ("plugin_python", "/opt/envs/opencood/bin/python"),
        ];
        ExperimentInput {
            experiment,
            bindings: bindings
                .iter()
                .map(|(k, v)| (k.to_string(), v.to_string()))
                .collect(),
            options: vec!["trust_checkpoint_pickle=true".to_string()],
            gres: Some("gpu:typea:1".to_string()),
            constraint: Some("feata|featb".to_string()),
            ..ExperimentInput::default()
        }
    }

    fn plan(input: &ExperimentInput) -> Result<ExperimentPlan, String> {
        experiment_plan_request("profile-1", &opencood(), &presets(), input)
    }

    fn refusal(change: impl Fn(&mut ExperimentInput)) -> String {
        let mut changed = input(experiment());
        change(&mut changed);
        plan(&changed).expect_err("refused")
    }

    #[test]
    fn an_experiment_becomes_the_request_new_evaluation_sends_for_the_same_job() {
        let planned = plan(&input(experiment())).unwrap();
        let request = &planned.request;
        assert_eq!(request.profile_id, "profile-1");
        assert_eq!(request.pipeline_source, "builtin");
        assert_eq!(request.model, "cobevt-lidar-v2xset");
        assert_eq!(request.split, "/data/v2xset/scenes");
        assert_eq!(request.scene_ids, ["scene-b", "scene-a"]);
        assert_eq!(request.checkpoint, "/data/v2xset/checkpoints/cobevt.zip");
        assert_eq!(request.plugin_python, "/opt/envs/opencood/bin/python");
        assert_eq!(
            request.values["extras"],
            json!(["trust_checkpoint_pickle=true"])
        );
        assert!(request.evaluate, "an experiment's job is always scored");
        assert_eq!(
            (request.eval_protocol.as_str(), request.record_protocol),
            ("default", false)
        );
        assert_eq!(
            (request.eval_preset.as_str(), request.perturb.as_str()),
            ("", "")
        );
        assert_eq!(
            (request.raw_root.as_str(), request.media_root.as_str()),
            ("", "")
        );
        assert_eq!(request.ckpt_root, "");
        assert_eq!(planned.gres.as_deref(), Some("gpu:typea:1"));
        assert_eq!(planned.constraint.as_deref(), Some("feata|featb"));
        assert_eq!(planned.notes.len(), 1, "{:?}", planned.notes);
        assert!(planned.notes[0].starts_with("checkpoint.size_bytes is not checked"));
    }

    #[test]
    fn a_preset_and_a_named_protocol_reach_the_request() {
        let mut block = experiment();
        block["eval"] = json!({"preset": {"id": "coperceive-default-v1", "sha256": PRESET_SHA},
                               "protocol": "default", "config_sha256": null});
        let request = plan(&input(block.clone())).unwrap().request;
        assert_eq!(request.eval_preset, "coperceive-default-v1");
        assert_eq!(
            (request.eval_protocol.as_str(), request.record_protocol),
            ("default", true)
        );
        block["eval"]["protocol"] = json!("legacy");
        let request = plan(&input(block)).unwrap().request;
        assert_eq!(
            (request.eval_protocol.as_str(), request.record_protocol),
            ("legacy", true)
        );
    }

    #[test]
    fn a_preset_the_cluster_does_not_list_or_lists_with_another_hash_is_refused() {
        let mut block = experiment();
        block["eval"]["preset"] = json!({"id": "other-v1", "sha256": PRESET_SHA});
        let error = plan(&input(block.clone())).unwrap_err();
        assert!(
            error.contains("other-v1, which the cluster's coperceive does not list"),
            "{error}"
        );
        block["eval"]["preset"] = json!({"id": "coperceive-default-v1", "sha256": "0".repeat(64)});
        let error = plan(&input(block)).unwrap_err();
        assert!(
            error.contains(&format!(
                "the cluster's coperceive-default-v1 has sha256 {PRESET_SHA}"
            )),
            "{error}"
        );
    }

    #[test]
    fn the_recorded_fault_text_is_passed_unchanged_when_it_says_what_the_fault_says() {
        let mut block = experiment();
        block["fault"] = fault_v2();
        block["seeds"]["fault"] = json!(7);
        let mut given = input(block.clone());
        given.perturbation = Some(FAULT_TEXT.to_string());
        assert_eq!(plan(&given).unwrap().request.perturb, FAULT_TEXT);
        // Another value, another agent, a text that is not the canonical one (a space, keys
        // out of order, a key written twice), or no text at all is refused, never rewritten.
        for text in [
            FAULT_TEXT.replace("0.5", "0.4"),
            FAULT_TEXT.replace("-rsu", "rsu"),
            FAULT_TEXT.replace(",\"seed\"", ", \"seed\""),
            FAULT_TEXT.replace(
                "\"pose_offset_x\":0.5,\"pose_offset_yaw\":10.0",
                "\"pose_offset_yaw\":10.0,\"pose_offset_x\":0.5",
            ),
            FAULT_TEXT.replace("\"seed\":7}", "\"seed\":7,\"seed\":7}"),
        ] {
            given.perturbation = Some(text);
            assert!(plan(&given).unwrap_err().contains("does not say what"));
        }
        given.perturbation = None;
        assert!(plan(&given).unwrap_err().contains("job.perturbation"));
        // A seed that is not the fault spec's.
        block["seeds"]["fault"] = json!(8);
        let mut given = input(block);
        given.perturbation = Some(FAULT_TEXT.to_string());
        assert!(plan(&given)
            .unwrap_err()
            .contains("seeds.fault is 8, but the fault spec's seed is 7"));
    }

    /// coperceive writes a version 1 text in its key order, `seed` last and always, null
    /// fields left out; only that text is taken.
    #[test]
    fn version_1_text_is_read_as_its_pairs_in_coperceives_order() {
        let fault = json!({"seed": 0, "latency_frames": 2, "latency_ms": null, "packet_loss": null,
                           "pose_noise_xy": 0.2, "pose_noise_yaw": null, "max_agents": null,
                           "agent_dropout": null});
        assert!(fault_matches(
            &fault,
            "latency_frames=2,pose_noise_xy=0.2,seed=0"
        ));
        for text in [
            "seed=0,latency_frames=2,pose_noise_xy=0.2",
            "pose_noise_xy=0.2,latency_frames=2,seed=0",
            "latency_frames=2,pose_noise_xy=0.2",
            "latency_frames=2,latency_frames=2,pose_noise_xy=0.2,seed=0",
            "latency_frames=2,pose_noise_xy= 0.2,seed=0",
            "latency_frames=2,seed=0",
            "latency_frames=2,pose_noise_xy=0.3,seed=0",
            "latency_frames=2,pose_noise_xy=x,seed=0",
            "latency_frames=2,pose_noise_xy=inf,seed=0",
        ] {
            assert!(!fault_matches(&fault, text), "{text}");
        }
    }

    #[test]
    fn a_fault_text_without_a_fault_is_refused() {
        let error = refusal(|given| given.perturbation = Some("seed=0".to_string()));
        assert!(error.contains("no fault spec (fault is null)"), "{error}");
    }

    #[test]
    fn what_an_app_plan_cannot_honour_is_refused_with_what_to_do() {
        type Change = fn(&mut ExperimentInput);
        let cases: [(&str, Change); 12] = [
            ("does not say what", |g| {
                g.experiment["config"]["overrides"] = json!([{"path": ["a"]}])
            }),
            ("eval.config_sha256", |g| {
                g.experiment["eval"]["config_sha256"] = json!("ab")
            }),
            ("empty list", |g| {
                g.experiment["split"]["scene_ids"] = json!([])
            }),
            ("with a ','", |g| {
                g.experiment["split"]["scene_ids"] = json!(["a,b", "c"])
            }),
            ("has 3 scenes", |g| {
                g.experiment["split"]["scene_count"] = json!(3)
            }),
            ("eval.protocol is", |g| {
                g.experiment["eval"]["protocol"] = json!("other")
            }),
            ("has no model", |g| {
                g.experiment["model"]["key"] = json!("missing")
            }),
            ("plugin griffin", |g| {
                g.experiment["model"]["plugin"] = json!("griffin")
            }),
            ("the experiment names cobevt.zip", |g| {
                g.bindings.insert(
                    "option-checkpoint".to_string(),
                    "/data/other.zip".to_string(),
                );
            }),
            ("from the server profile", |g| {
                g.bindings
                    .insert("out".to_string(), "/data/out".to_string());
            }),
            ("not one an app plan takes", |g| {
                g.bindings
                    .insert("media-2".to_string(), "/data/media".to_string());
            }),
            ("given twice", |g| {
                g.options.push("trust_checkpoint_pickle=false".to_string())
            }),
        ];
        for (expected, change) in cases {
            let error = refusal(change);
            assert!(error.contains(expected), "{expected:?} not in {error:?}");
            assert!(error.ends_with('.'), "{error}");
        }
    }

    const OVERRIDES: &str = "[{\"path\":[\"post\",\"score\"],\"value\":1.0}]";

    /// An experiment with one override, and the check of it that passed.
    fn overridden() -> ExperimentInput {
        let mut given = input(experiment());
        given.experiment["config"]["overrides"] = json!([{"path": ["post", "score"], "value": 1}]);
        given.config_overrides = Some(OVERRIDES.to_string());
        check(&mut given, None);
        given
    }

    fn check(given: &mut ExperimentInput, base: Option<&str>) {
        let manifest = opencood().plugin_manifest.unwrap();
        given.overrides_check = Some(crate::overrides_check::tests::passed(
            given, &manifest, base,
        ));
    }

    #[test]
    fn overrides_reach_the_request_last_and_only_with_a_passed_check_of_this_run() {
        let planned = plan(&overridden()).unwrap();
        assert_eq!(
            planned.request.values["extras"],
            json!([
                "trust_checkpoint_pickle=true",
                format!("config_overrides={OVERRIDES}")
            ])
        );
        assert_eq!(planned.overrides_check, overridden().overrides_check);
        assert_eq!(plan(&input(experiment())).unwrap().overrides_check, None);

        let changes: [fn(&mut ExperimentInput); 5] = [
            |g| g.overrides_check = None,
            |g| g.config_overrides = Some(OVERRIDES.replace("1.0", "1")),
            |g| {
                g.experiment["checkpoint"]["file_name"] = Value::Null;
                g.bindings
                    .insert("option-checkpoint".to_string(), "/data/b.zip".to_string());
            },
            |g| g.options.clear(),
            |g| g.experiment["model"]["key"] = json!("fcooper-lidar-opv2v"),
        ];
        for (at, change) in changes.iter().enumerate() {
            let mut changed = overridden();
            change(&mut changed);
            let error = plan(&changed).expect_err("stale");
            assert!(
                error.contains("Check the overrides on the cluster"),
                "{at}: {error}"
            );
        }
    }

    /// The check arrives from the app's own state: a page that sends one has none.
    #[test]
    fn a_check_the_page_sends_is_ignored() {
        let sent = json!({"config_overrides": OVERRIDES,
                          "overrides_check": {"args": [], "answer": "{}", "base_sha256": null}});
        let read: ExperimentInput = serde_json::from_value(sent).unwrap();
        assert_eq!(read.config_overrides.as_deref(), Some(OVERRIDES));
        assert_eq!(read.overrides_check, None);
    }

    #[test]
    fn the_text_must_say_what_the_experiment_says_and_comes_from_nowhere_else() {
        for text in [
            "",
            "[",
            "[{\"path\":[\"post\",\"score\"],\"value\":1.1}]",
            "[]",
        ] {
            let mut given = overridden();
            given.config_overrides = Some(text.to_string());
            assert!(
                plan(&given).unwrap_err().contains("does not say what"),
                "{text}"
            );
        }
        let error = refusal(|g| g.options.push("config_overrides=[]".to_string()));
        assert!(
            error.contains("comes from the experiment file's config.overrides"),
            "{error}"
        );
        let error = refusal(|g| {
            let name = "option-config_overrides".to_string();
            g.bindings.insert(name, "/data/x".to_string());
        });
        assert!(
            error.contains("comes from the experiment file's config.overrides"),
            "{error}"
        );
        // The page's numbers: another spelling of the same value.
        for (text, page) in [
            ("1e-05", "0.00001"),
            ("1e+20", "100000000000000000000"),
            ("-0.0", "0"),
            ("9007199254740993", "9007199254740992"),
        ] {
            let rows: Vec<Value> = serde_json::from_str(&format!("[{page}]")).unwrap();
            assert!(same_overrides(&format!("[{text}]"), &rows), "{text}");
        }
        assert!(!same_overrides("[1]", &[json!(true)]));
        assert!(!same_overrides("[]", &[]), "no overrides is no text");
        assert!(!same_overrides("[0.3]", &[json!(0.30001)]));
    }

    #[test]
    fn a_model_without_the_option_takes_no_overrides() {
        let mut without = opencood();
        for model in without.builtin.as_mut().unwrap().models.values_mut() {
            model.options.retain(|option| option != "config_overrides");
        }
        let error = experiment_plan_request("p", &without, &presets(), &overridden()).unwrap_err();
        assert!(error.contains("takes no config overrides"), "{error}");
        // A base_sha256 alone stays a note there, as the CLI notes it.
        let mut named = input(experiment());
        named.experiment["config"]["base_sha256"] = json!("ab".repeat(32));
        let planned = experiment_plan_request("p", &without, &presets(), &named).unwrap();
        assert!(planned
            .notes
            .iter()
            .any(|note| note.starts_with("config.base_sha256 is not")));
    }

    #[test]
    fn the_base_configs_sha256_is_held_against_the_check() {
        let (ours, other) = ("ab".repeat(32), "cd".repeat(32));
        let mut given = input(experiment());
        given.experiment["config"]["base_sha256"] = json!(ours);
        let error = plan(&given).unwrap_err();
        assert!(
            error.contains("Check the overrides on the cluster"),
            "{error}"
        );
        check(&mut given, Some(&ours));
        let planned = plan(&given).unwrap();
        assert!(
            !planned
                .notes
                .iter()
                .any(|note| note.contains("base_sha256")),
            "checked"
        );
        assert!(planned.overrides_check.is_some());
        check(&mut given, Some(&other));
        let error = plan(&given).unwrap_err();
        assert!(
            error.contains(&format!(
                "has sha256 {other}, the experiment names config.base_sha256 {ours}"
            )),
            "{error}"
        );
    }

    #[test]
    fn a_capsules_recorded_overrides_text_is_the_runs() {
        let mut given = overridden();
        let block = given.experiment.take();
        given.config_overrides = None;
        given.capsule = Some(json!({"experiment": block, "job": {"options": [
            {"name": "checkpoint", "value": {"binding": "option-checkpoint"}},
            {"name": "config_overrides", "value": OVERRIDES}]}}));
        let request = plan(&given).unwrap().request;
        assert_eq!(
            request.values["extras"][1],
            json!(format!("config_overrides={OVERRIDES}"))
        );
    }

    #[test]
    fn path_options_are_bindings_and_other_bindings_come_before_the_options() {
        let error = refusal(|g| g.options.push("checkpoint=/data/x.zip".to_string()));
        assert!(error.contains("bind it as option-checkpoint"), "{error}");
        let error = refusal(|g| {
            g.bindings.remove("scenes");
        });
        assert!(error.contains("Bind the scenes folder"), "{error}");
        let mut given = input(experiment());
        given
            .bindings
            .insert("option-ckpt_root".to_string(), "/data/ckpts".to_string());
        given
            .bindings
            .insert("option-score_map".to_string(), "/data/map.json".to_string());
        let request = plan(&given).unwrap().request;
        assert_eq!(request.ckpt_root, "/data/ckpts");
        assert_eq!(
            request.values["extras"],
            json!(["score_map=/data/map.json", "trust_checkpoint_pickle=true"])
        );
    }

    #[test]
    fn a_checkpoint_named_for_a_model_that_takes_none_is_refused() {
        let mut no_checkpoint = opencood();
        let plugin = no_checkpoint.builtin.as_mut().unwrap();
        for model in plugin.models.values_mut() {
            model.options.retain(|option| option != "checkpoint");
        }
        let error = experiment_plan_request("p", &no_checkpoint, &presets(), &input(experiment()))
            .unwrap_err();
        assert!(
            error.contains("has no checkpoint option, which is how the app passes a checkpoint"),
            "{error}"
        );
        // Its size alone is refused too, as the CLI refuses it; with neither, it plans.
        let mut sized = input(experiment());
        sized.experiment["checkpoint"]["file_name"] = Value::Null;
        sized.bindings.remove("option-checkpoint");
        let error = experiment_plan_request("p", &no_checkpoint, &presets(), &sized).unwrap_err();
        assert!(error.contains("has no checkpoint option"), "{error}");
        sized.experiment["checkpoint"]["size_bytes"] = Value::Null;
        experiment_plan_request("p", &no_checkpoint, &presets(), &sized).expect("no checkpoint");
    }

    #[test]
    fn a_custom_pipeline_or_a_block_that_is_not_an_experiment_is_refused() {
        let mut custom = opencood();
        custom.source = "custom".to_string();
        let error =
            experiment_plan_request("p", &custom, &presets(), &input(experiment())).unwrap_err();
        assert!(
            error.contains("Choose the installed plugin the experiment names"),
            "{error}"
        );
        let error = refusal(|g| g.experiment = json!({"model": {}}));
        assert!(
            error.contains("is not the experiment block of a capsule"),
            "{error}"
        );
    }

    #[test]
    fn every_fact_the_app_does_not_check_is_one_note() {
        let mut block = experiment();
        block["dataset"]["manifest_sha256"] = json!("ab".repeat(32));
        block["split"]["scene_ids"] = Value::Null;
        block["split"]["listing_sha256"] = json!("cd".repeat(32));
        block["model"]["code"] =
            json!({"forge": "github", "owner": "o", "name": "n", "commit": "c"});
        let notes = plan(&input(block)).unwrap().notes;
        let fields: Vec<&str> = notes
            .iter()
            .map(|note| note.split(' ').next().unwrap())
            .collect();
        assert_eq!(
            fields,
            [
                "dataset.manifest_sha256",
                "split.scene_count",
                "split.listing_sha256",
                "checkpoint.size_bytes",
                "model.code"
            ]
        );
    }

    #[test]
    fn a_capsule_gives_its_experiment_and_its_recorded_fault_text() {
        let card = json!({"experiment": experiment(), "job": {"perturbation": "seed=0"}});
        let (block, text) = from_capsule(&card).unwrap();
        assert_eq!((block, text.as_deref()), (experiment(), Some("seed=0")));
        let (_, text) = from_capsule(&json!({"experiment": experiment(), "job": null})).unwrap();
        assert_eq!(text, None);
        assert!(from_capsule(&json!({"job": {}}))
            .unwrap_err()
            .contains("no experiment block"));
        let wrong = json!({"experiment": experiment(), "job": {"perturbation": 3}});
        assert!(from_capsule(&wrong).unwrap_err().contains("is not text"));
    }

    /// The experiment block of a capsule as coperceive exports one for a scored run with a
    /// fault spec: every hash it can state, the protocol it was scored under and that
    /// config's hash (an exported capsule always names both).
    fn exported_block() -> Value {
        let mut block = experiment();
        block["id"] = json!("experiment-0123abcd");
        block["dataset"]["manifest_sha256"] = json!("11".repeat(32));
        block["split"]["scene_ids_sha256"] = json!("22".repeat(32));
        block["split"]["listing_sha256"] = json!("33".repeat(32));
        block["model"]["plugin_version"] = json!("0.2.0");
        block["model"]["manifest_sha256"] = json!("44".repeat(32));
        block["checkpoint"] = json!({"file_name": "cobevt.zip", "sha256": "55".repeat(32),
                                     "md5": "66".repeat(16), "size_bytes": 11});
        block["eval"] = json!({"preset": null, "protocol": "default",
                               "config_sha256": "77".repeat(32)});
        block["fault"] = fault_v2();
        block["seeds"]["fault"] = json!(7);
        block
    }

    #[test]
    fn an_exported_capsule_is_planned_with_its_fault_text_and_its_unchecked_hashes_noted() {
        let card = json!({"schema_version": 2, "experiment": exported_block(),
                          "job": {"perturbation": FAULT_TEXT}});
        let given = ExperimentInput {
            capsule: Some(card.clone()),
            ..input(Value::Null)
        };
        let planned = plan(&given).expect("an exported capsule plans");
        let request = &planned.request;
        assert_eq!(request.perturb, FAULT_TEXT);
        assert_eq!(request.scene_ids, ["scene-b", "scene-a"]);
        assert_eq!(
            (request.eval_protocol.as_str(), request.record_protocol),
            ("default", true)
        );
        let fields: Vec<&str> = planned
            .notes
            .iter()
            .map(|note| note.split(' ').next().unwrap())
            .collect();
        assert_eq!(
            fields,
            [
                "dataset.manifest_sha256",
                "split.scene_ids_sha256",
                "split.listing_sha256",
                "checkpoint.size_bytes",
                "checkpoint.sha256",
                "checkpoint.md5",
                "eval.config_sha256",
                "model.plugin_version",
                "model.manifest_sha256"
            ]
        );
        // A capsule and an experiment at once is refused, as is a hash with nothing to
        // score under.
        let both = ExperimentInput {
            experiment: experiment(),
            ..given.clone()
        };
        assert!(plan(&both).unwrap_err().contains("not both"));
        let mut bare = card;
        bare["experiment"]["eval"]["protocol"] = Value::Null;
        let error = plan(&ExperimentInput {
            capsule: Some(bare),
            ..given
        })
        .unwrap_err();
        assert!(
            error.contains("with no preset or protocol to score under"),
            "{error}"
        );
    }

    #[test]
    fn a_presets_config_hash_is_held_against_the_clusters_list() {
        let mut block = experiment();
        block["eval"] = json!({"preset": {"id": "coperceive-default-v1", "sha256": PRESET_SHA},
                               "protocol": "default", "config_sha256": CONFIG_SHA});
        let planned = plan(&input(block.clone())).expect("the listed config");
        assert!(
            !planned
                .notes
                .iter()
                .any(|note| note.starts_with("eval.config_sha256")),
            "{:?}",
            planned.notes
        );
        block["eval"]["config_sha256"] = json!("88".repeat(32));
        let error = plan(&input(block.clone())).unwrap_err();
        assert!(
            error.contains(&format!("scores with the config of sha256 {CONFIG_SHA}")),
            "{error}"
        );
        // A list that states no config hash: the hash is a note.
        let mut unstated = presets();
        unstated[0].config_sha256 = None;
        let planned =
            experiment_plan_request("p", &opencood(), &unstated, &input(block)).expect("noted");
        assert!(planned
            .notes
            .iter()
            .any(|note| note.starts_with("eval.config_sha256 is not checked")));
    }

    #[test]
    fn the_fields_only_an_experiment_sets_are_refused_while_the_builder_is_off() {
        let request = plan(&input(experiment())).unwrap().request;
        assert_eq!(
            experiment_fields_allowed(&request, false),
            Err(EXPERIMENT_BUILDER_OFF.to_string())
        );
        assert_eq!(experiment_fields_allowed(&request, true), Ok(()));
        let mut plain = request.clone();
        plain.scene_ids.clear();
        assert_eq!(
            experiment_fields_allowed(&plain, false),
            Ok(()),
            "New evaluation's"
        );
        let changes: [fn(&mut RunPlanRequest); 2] = [
            |r| r.perturb = "seed=0".to_string(),
            |r| r.record_protocol = true,
        ];
        for change in changes {
            let mut one = plain.clone();
            change(&mut one);
            assert!(experiment_fields_allowed(&one, false).is_err());
        }
    }
}
