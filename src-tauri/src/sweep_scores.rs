// SPDX-License-Identifier: Apache-2.0
//! The scores of a sweep the app submitted: read from the sweep's `sweep.json` for the results
//! matrix, and made by one scoring job when a finished sweep has none.
//!
//! [`read_sweep_scores`] reads two files with closed names over SSH, each up to a limit. They
//! are files on a shared cluster, so nothing in them is trusted: the format, the version, every
//! name and number and the list of cells are checked, and scores of any other cells than the
//! ones on the page are refused as a whole. [`submit_scoring`] runs only the command the user
//! confirmed: `coperceive robustness sweep ... --slurm --score-only --submit`, whose job runs
//! no model and asks for no GPU. The cluster's coperceive writes the job, as for the array.
//!
//! The tasks of a sweep over models score their own runs, so there `coperceive experiment
//! grid-scores` collects the finished cells' scores in `<run id>.scores.json`, without a job:
//! a file of the form of `sweep.json`, with the reason for each cell that is not scored.

use std::collections::BTreeMap;
use std::time::Duration;

use serde::{Deserialize, Serialize};

use crate::hpc::{JobState, ServerProfile};
use crate::job_watch::watch_named;
use crate::slurm_adapter::RemoteRunner;
use crate::ssh::{quote_remote_argv, CommandResult};
use crate::sweep_array::{
    is_grid_id, job_id_in, last_error_line, no_control, pattern, sentence, sweep_argv, sweep_out,
    SweepArrayRequest,
};
use crate::sweep_grid::{grid_scores_argv, too_old};

/// The most bytes of `sweep.json` the app reads: a sweep of 64 cells is far below it.
pub const MAX_SCORES_BYTES: usize = 4 * 1024 * 1024;
const MAX_RECORD_BYTES: usize = 64 * 1024;
/// The most metrics the page lists, over all evaluation configs of a file.
const MAX_METRICS: usize = 64;
/// The most characters of a cell's reason the page shows.
const MAX_REASON: usize = 400;
const READ_TIMEOUT: Duration = Duration::from_secs(20);
const COMMAND_TIMEOUT: Duration = Duration::from_secs(300);
/// The scoring job's time limit when the server's settings have none, as on the command line
/// (`DEFAULT_SCORE_TIME` in coperceive/robustness/score_job.py).
pub const DEFAULT_SCORE_TIME: &str = "04:00:00";

/// Says what `$1` is, then prints at most `$2` bytes of it when it is a regular file. The path
/// is an argument, never part of the script.
const READ_SCRIPT: &str = "# coperceive-sweep-scores
if [ -L \"$1\" ]; then echo coperceive-file link
elif [ -f \"$1\" ]; then echo coperceive-file file && head -c \"$2\" -- \"$1\"
elif [ -e \"$1\" ]; then echo coperceive-file other
else echo coperceive-file missing; fi";
const READ_MARKER: &str = "coperceive-file ";

/// One number the file holds for every cell: an evaluation config and a threshold.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ScoreMetric {
    /// The evaluation config's name in the sweep (`default`, a preset's id, a config's name).
    pub eval: String,
    /// The config's file on the server; None for a preset or coperceive's default config.
    pub path: Option<String>,
    /// The column of `metrics.json`, for example `mAP@0.5 all`.
    pub field: String,
    pub threshold: f64,
    /// `iou_bev`, or `centre` (the threshold is then metres).
    pub criterion: String,
    /// The protocol line `coperceive eval report` prints for the config.
    pub protocol: String,
    /// Some classes have a threshold of their own in place of this one.
    pub class_thresholds: bool,
    /// Only boxes within this many metres of the agent count.
    pub max_range_m: Option<f64>,
    /// Objects with a visibility below this are left out.
    pub min_visibility: Option<f64>,
    /// Some object classes are renamed before matching.
    pub classes_renamed: bool,
    /// The config's headline threshold.
    pub headline: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ScorePreset {
    pub id: String,
    pub sha256: String,
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct SweepScores {
    pub metrics: Vec<ScoreMetric>,
    pub preset: Option<ScorePreset>,
    /// Per cell in task order, the exact number of each metric; none where no class had
    /// ground truth.
    pub cells: Vec<Vec<Option<f64>>>,
    /// For a sweep over models, per cell why it has no score yet, none for a scored one.
    /// Empty for every other sweep, whose cells are scored together.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub unscored: Vec<Option<String>>,
}

/// The scoring job last submitted for the sweep and what the scheduler says of it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ScoreJob {
    pub job_id: String,
    /// None when the scheduler does not know this job, or knows it under another name.
    pub state: Option<JobState>,
}

/// What a refresh found. Without `scores`, `problem` says why a file that is there is not
/// shown; both empty means that the sweep is not scored yet.
#[derive(Debug, Clone, Default, PartialEq, Serialize)]
pub struct SweepScoresAnswer {
    pub scores: Option<SweepScores>,
    pub problem: Option<String>,
    pub job: Option<ScoreJob>,
}

#[derive(Deserialize)]
struct FileSweep {
    eval: Vec<FileEval>,
    #[serde(default)]
    preset: Option<ScorePreset>,
    cells: Vec<FileCell>,
}

#[derive(Deserialize)]
struct FileEval {
    name: String,
    #[serde(default)]
    path: Option<String>,
    config: FileConfig,
}

#[derive(Deserialize)]
struct FileConfig {
    criterion: String,
    thresholds: Vec<f64>,
    display_threshold: f64,
    #[serde(default)]
    class_thresholds: BTreeMap<String, Vec<f64>>,
    #[serde(default)]
    max_range_m: Option<f64>,
    #[serde(default)]
    ignore_gt_visibility_below: Option<f64>,
    #[serde(default)]
    gt_class_map: BTreeMap<String, String>,
    #[serde(default)]
    ranking_scope: Option<String>,
    #[serde(default)]
    gt_scope: Option<String>,
    #[serde(default)]
    comm_range_m: Option<f64>,
}

#[derive(Deserialize)]
struct FileCell {
    index: usize,
    run_id: String,
    eval: BTreeMap<String, FileCellEval>,
    #[serde(default)]
    reason: Option<String>,
}

#[derive(Deserialize)]
struct FileCellEval {
    criterion: String,
    #[serde(rename = "mAP")]
    maps: BTreeMap<String, Option<f64>>,
}

/// No control character, and none that turns the direction of the text after it: the page
/// writes the file's names and the protocol in one sentence.
fn plain(text: &str) -> bool {
    let turns = |c: char| matches!(c, '\u{202A}'..='\u{202E}' | '\u{2066}'..='\u{2069}');
    no_control(text) && !text.contains(turns)
}

/// A name of the file that goes on the page: not empty, one short line.
fn shown_name(text: &str) -> bool {
    !text.is_empty() && text.chars().count() <= 200 && plain(text)
}

/// The protocol line of an evaluation config, in the words of `config_protocol_label`
/// (coperceive/evaluation/report.py); None for a scope coperceive does not write.
fn protocol_label(config: &FileConfig) -> Option<String> {
    let legacy = "legacy (pooled, ego-only)".to_string();
    let (Some(ranking), Some(truth)) = (&config.ranking_scope, &config.gt_scope) else {
        return Some(legacy);
    };
    let range = match config.comm_range_m {
        Some(metres) if !(0.0..=1e6).contains(&metres) => return None,
        Some(metres) => format!(" ({metres} m)"),
        None => String::new(),
    };
    match (ranking.as_str(), truth.as_str()) {
        ("pooled", "ego_only") => Some(legacy),
        ("per_frame" | "pooled", "connected_union") => {
            Some(format!("ranking {ranking}, ground truth {truth}{range}"))
        }
        ("per_frame", "ego_only") => Some(format!("ranking {ranking}, ground truth {truth}")),
        _ => None,
    }
}

/// Whether thresholds are ones coperceive's config loader takes (`_thresholds` in
/// coperceive/evaluation/config.py): IoU values rise and are at most 1, centre distances fall.
/// So no threshold is there twice.
fn thresholds_fit(criterion: &str, thresholds: &[f64]) -> bool {
    let mut steps = thresholds.windows(2);
    let ordered = match criterion {
        "iou_bev" => thresholds.iter().all(|at| *at <= 1.0) && steps.all(|two| two[0] < two[1]),
        "centre" => steps.all(|two| two[0] > two[1]),
        _ => false,
    };
    ordered && thresholds.iter().all(|at| *at > 0.0 && *at <= 1e6)
}

/// The metrics of one evaluation config, in its thresholds' order; None when the config is
/// not one coperceive writes.
fn metrics_of(eval: &FileEval) -> Option<Vec<ScoreMetric>> {
    let config = &eval.config;
    let protocol = protocol_label(config)?;
    let known = thresholds_fit(&config.criterion, &config.thresholds)
        && config.thresholds.contains(&config.display_threshold)
        && shown_name(&eval.name)
        && eval.path.iter().all(|path| path.len() <= 4096 && plain(path))
        && config.max_range_m.iter().all(|metres| *metres > 0.0 && *metres <= 1e6)
        && config.ignore_gt_visibility_below.iter().all(|least| least.abs() <= 1e6);
    let metric = |threshold: &f64| ScoreMetric {
        eval: eval.name.clone(),
        path: eval.path.clone(),
        // Rust's {:?} of a float is Python's repr here: 0.5, 2.0.
        field: format!("mAP@{threshold:?} all"),
        threshold: *threshold,
        criterion: config.criterion.clone(),
        protocol: protocol.clone(),
        class_thresholds: !config.class_thresholds.is_empty(),
        max_range_m: config.max_range_m,
        min_visibility: config.ignore_gt_visibility_below,
        classes_renamed: !config.gt_class_map.is_empty(),
        headline: *threshold == config.display_threshold,
    };
    known.then(|| config.thresholds.iter().map(metric).collect())
}

/// The file of a sweep's scores in its `--out`.
fn scores_file(run_id: &str) -> String {
    if is_grid_id(run_id) {
        format!("{run_id}.scores.json")
    } else {
        "sweep.json".to_string()
    }
}

/// Reads the text of the scores file of the sweep `run_id` for its cells `run_ids` (in task
/// order). Every refusal says why no score is shown and what to do.
pub fn parse_scores(text: &str, run_id: &str, run_ids: &[String]) -> Result<SweepScores, String> {
    let grid = is_grid_id(run_id);
    let name = scores_file(run_id);
    let anew = if grid {
        "Collect the scores"
    } else {
        "Score the sweep"
    };
    let damaged = |why: &str| {
        format!(
            "The sweep's scores ({name} on the server) are not shown: {why}. {anew} again to \
             write the file anew."
        )
    };
    let document: serde_json::Value = serde_json::from_str(text).map_err(|error| {
        if error.is_eof() && grid {
            damaged("the file ends in the middle")
        } else if error.is_eof() {
            format!(
                "The sweep's scores ({name} on the server) are not complete: the file ends in \
                 the middle. The scoring may still be writing it; refresh again in a moment."
            )
        } else {
            damaged("the file is not JSON")
        }
    })?;
    let (format, known, versions) = if grid {
        ("coperceive-experiment-grid-scores", 1..=1u64, "version 1")
    } else {
        ("coperceive-robustness-sweep", 1..=2u64, "versions 1 and 2")
    };
    if document["format"] != format {
        return Err(damaged("the file is not a coperceive sweep"));
    }
    let version = document["format_version"].as_u64();
    if !version.is_some_and(|version| known.contains(&version)) {
        return Err(format!(
            "The sweep's scores ({name} on the server) have format version {}, and this app \
             reads {versions}. Update the app to see them.",
            version.map_or("unknown".to_string(), |v| v.to_string())
        ));
    }
    let file: FileSweep = serde_json::from_value(document)
        .map_err(|_| damaged("a part of the file is missing or not in coperceive's form"))?;
    let found = file.cells.iter().map(|cell| (cell.index, &cell.run_id));
    if !found.eq(run_ids.iter().enumerate()) {
        return Err(damaged(
            "its cells are not the cells of this job array, so its numbers may belong to \
             another sweep",
        ));
    }
    if let Some(preset) = &file.preset {
        // A preset locks the whole config: it is the one entry, under the preset's id.
        let one = matches!(&file.eval[..], [e] if e.name == preset.id && e.path.is_none());
        if !one
            || !pattern(r"^[a-z0-9]+(-[a-z0-9]+)*-v[1-9][0-9]*$").is_match(&preset.id)
            || !shown_name(&preset.id)
            || !pattern(r"^[0-9a-f]{64}$").is_match(&preset.sha256)
        {
            return Err(damaged("its evaluation preset is not in coperceive's form"));
        }
    }
    let mut metrics: Vec<ScoreMetric> = Vec::new();
    for eval in &file.eval {
        if metrics.iter().any(|known| known.eval == eval.name) {
            return Err(damaged("an evaluation config is named twice"));
        }
        // Before any number is looked at: the page lists every metric for every cell.
        if metrics.len() + eval.config.thresholds.len() > MAX_METRICS {
            return Err(format!(
                "The sweep's scores ({name} on the server) are not shown: the file has more \
                 than {MAX_METRICS} metrics, the most this page lists. Use fewer \
                 evaluation configs or thresholds, or read the file on the server."
            ));
        }
        metrics.extend(
            metrics_of(eval)
                .ok_or_else(|| damaged("an evaluation config is not in coperceive's form"))?,
        );
    }
    if metrics.is_empty() {
        return Err(damaged("it names no evaluation config"));
    }
    let number = |cell: &FileCell, metric: &ScoreMetric| -> Option<Option<f64>> {
        let scored = cell.eval.get(&metric.eval)?;
        let value = scored.maps.get(&metric.field)?;
        let fits = match value {
            Some(value) => (0.0..=1.0).contains(value),
            None => true,
        };
        (fits && scored.criterion == metric.criterion).then_some(*value)
    };
    let mut cells = Vec::new();
    let mut unscored = Vec::new();
    for cell in &file.cells {
        // Only a grid's cell may have no scores, and it says why.
        if let Some(reason) = cell.reason.as_ref().filter(|_| grid) {
            if !cell.eval.is_empty() || reason.is_empty() || !plain(reason) {
                return Err(damaged("a cell without scores is not in coperceive's form"));
            }
            cells.push(vec![None; metrics.len()]);
            unscored.push(Some(reason.chars().take(MAX_REASON).collect()));
            continue;
        }
        unscored.extend(grid.then_some(None));
        let row: Option<Vec<Option<f64>>> =
            metrics.iter().map(|metric| number(cell, metric)).collect();
        cells.push(row.ok_or_else(|| {
            damaged("a cell has a number missing, outside 0 to 1, or of another evaluation")
        })?);
    }
    Ok(SweepScores {
        metrics,
        preset: file.preset,
        cells,
        unscored,
    })
}

/// At most `limit` bytes of `path`; None when there is no such file.
fn read_file(
    runner: &dyn RemoteRunner,
    path: &str,
    limit: usize,
) -> Result<Option<String>, String> {
    let bytes = (limit + 1).to_string();
    let words = ["sh", "-c", READ_SCRIPT, "sh", path, bytes.as_str()].map(str::to_string);
    let result = runner
        .run(&quote_remote_argv(&words), READ_TIMEOUT, None)
        .map_err(|error| {
            format!("Could not read {path}: {error}. Check the connection, then refresh again.")
        })?;
    if !result.success {
        return Err(format!(
            "Could not read {path}: {} Refresh again when the cause is fixed.",
            sentence(&last_error_line(&result))
        ));
    }
    // A login shell may print text first; the first marker line is the script's own, because
    // the file's text comes after it.
    let output = format!("\n{}", result.stdout);
    let answer = output.split_once(&format!("\n{READ_MARKER}"));
    match answer.and_then(|(_, rest)| rest.split_once('\n')) {
        Some(("missing", _)) => Ok(None),
        Some(("file", text)) if text.len() <= limit => Ok(Some(text.to_string())),
        Some(("file", _)) => Err(format!(
            "{path} is larger than {} KiB, the most the app reads, so it is not shown. Read it \
             on the server.",
            limit / 1024
        )),
        Some(("link" | "other", _)) => Err(format!(
            "{path} is a link or not a regular file, so the app does not read it. Put the file \
             itself there."
        )),
        _ => Err(format!(
            "The server gave no usable answer for {path}. Check that you can log in to it, \
             then refresh again."
        )),
    }
}

/// The job of the last `--score-only --submit` of the sweep; None without a record. A record
/// that is not coperceive's names no job.
fn recorded_job(text: &str) -> Option<String> {
    let record: serde_json::Value = serde_json::from_str(text).ok()?;
    let known = record["format"] == "coperceive-sweep-score-job" && record["format_version"] == 1;
    let job_id = record["job_id"].as_str().filter(|_| known)?;
    pattern(r"^[0-9]{1,20}$").is_match(job_id).then(|| job_id.to_string())
}

/// The scores of the sweep `run_id` for its cells, in task order; without scores, the scoring
/// job last submitted and its state. Read only. An error only for a sweep name the app does
/// not make; everything else is part of the answer, so the task states still show.
pub fn read_sweep_scores(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    run_id: &str,
    cells: &[String],
) -> Result<SweepScoresAnswer, String> {
    let out = sweep_out(profile, run_id)?;
    let read = || {
        let path = format!("{out}/{}", scores_file(run_id));
        let text = read_file(runner, &path, MAX_SCORES_BYTES)?;
        text.map(|text| parse_scores(&text, run_id, cells)).transpose()
    };
    let answered = |found: Result<Option<SweepScores>, String>, job| {
        let problem = found.as_ref().err().cloned();
        SweepScoresAnswer { scores: found.ok().flatten(), problem, job }
    };
    let found = read();
    // The scores of a grid are collected by a command, so there is no scoring job to look for.
    if matches!(found, Ok(Some(_))) || is_grid_id(run_id) {
        return Ok(answered(found, None));
    }
    let record = format!("{out}/.slurm/{run_id}.score.json");
    let job_id = match read_file(runner, &record, MAX_RECORD_BYTES) {
        Ok(text) => text.as_deref().and_then(recorded_job),
        Err(problem) => return Ok(answered(found.and(Err(problem)), None)),
    };
    let Some(job_id) = job_id else {
        return Ok(answered(found, None));
    };
    let name = format!("score-{run_id}");
    let watched = watch_named(runner, profile, run_id, &job_id, &name);
    let state = watched.ok().map(|status| status.state);
    // A job that ended after the first read may have written the scores since.
    let found = if state == Some(JobState::Completed) { read() } else { found };
    let job = (!matches!(found, Ok(Some(_)))).then_some(ScoreJob { job_id, state });
    Ok(answered(found, job))
}

/// The command that scores the sweep, and the job it asks for. Partition and time limit are
/// empty when it submits no job, as for a sweep over models.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ScoreCommand {
    pub command: String,
    pub partition: String,
    pub time_limit: String,
}

/// The argv of the scoring command: the sweep's own command up to `--slurm`, so that it names
/// the same cells, then the scoring job's flags. Runs nothing.
pub fn score_argv(
    profile: &ServerProfile,
    request: &SweepArrayRequest,
) -> Result<Vec<String>, String> {
    let mut argv = sweep_argv(profile, request, false)?;
    let at = |flag: &str| argv.iter().position(|word| word == flag);
    let (Some(slurm), Some(partition)) = (at("--slurm"), at("--slurm-partition")) else {
        return Err("The sweep's command has no Slurm part, so nothing can be scored.".to_string());
    };
    let partition = argv[partition + 1].clone();
    argv.truncate(slurm + 1);
    // The form the command line takes; the settings also take UNLIMITED.
    let form = pattern(r"^([0-9]{1,3}-)?[0-9]{1,3}:[0-5][0-9]:[0-5][0-9]$");
    let given = profile.defaults.time_limit.as_deref().map(str::trim);
    let limit = given.filter(|text| form.is_match(text)).unwrap_or(DEFAULT_SCORE_TIME);
    argv.extend(["--score-only", "--slurm-partition"].map(str::to_string));
    argv.extend([partition.as_str(), "--slurm-time", limit, "--submit"].map(str::to_string));
    Ok(argv)
}

/// The command line the dialog shows and the app runs over SSH, every word quoted.
pub fn score_command(
    profile: &ServerProfile,
    request: &SweepArrayRequest,
) -> Result<ScoreCommand, String> {
    if request.is_grid() {
        return Ok(ScoreCommand {
            command: quote_remote_argv(&grid_scores_argv(profile, request)?),
            partition: String::new(),
            time_limit: String::new(),
        });
    }
    let argv = score_argv(profile, request)?;
    Ok(ScoreCommand {
        command: quote_remote_argv(&argv),
        partition: argv[argv.len() - 4].clone(),
        time_limit: argv[argv.len() - 2].clone(),
    })
}

/// Runs the confirmed scoring command once; returns the id of the job it submitted, or an
/// empty text for a sweep over models, whose command has then written the scores itself.
pub fn submit_scoring(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &SweepArrayRequest,
    confirmed: &str,
) -> Result<String, String> {
    if score_command(profile, request)?.command != confirmed {
        return Err(
            "The command changed after it was shown (the server profile was edited). Nothing was \
             run. Open the dialog again to see the new command."
                .to_string(),
        );
    }
    let result = runner
        .run(confirmed, COMMAND_TIMEOUT, None)
        .map_err(|error| {
            let next = if request.is_grid() {
                "collect the scores again; the command changes no run and submits no job."
            } else {
                "refresh the task states: the page says so when a scoring job was submitted."
            };
            format!(
                "Could not run coperceive on the cluster: {error}. Check the connection, then \
                 {next}"
            )
        })?;
    if request.is_grid() {
        if result.success {
            return Ok(String::new());
        }
        let why = sentence(&last_error_line(&result));
        let failed = format!("The scores were not collected: {why}");
        return Err(too_old(&result).unwrap_or(failed));
    }
    let job_id = job_id_in(&result.stdout, "job ");
    if !result.success {
        if result.stderr.contains("unrecognized arguments") {
            return Err(
                "The cluster's coperceive cannot score a sweep as a job: it has no `robustness \
                 sweep --score-only`. Update coperceive on the cluster (the profile's coperceive \
                 command), then try again."
                    .to_string(),
            );
        }
        let why = sentence(&last_error_line(&result));
        return Err(match job_id {
            Some(id) => {
                format!("Scoring job {id} was submitted, but coperceive then stopped: {why}")
            }
            // It may also say that a job was queued whose id it could not read.
            None => format!("The scoring command failed on the cluster: {why}"),
        });
    }
    job_id.ok_or_else(|| {
        "The cluster's coperceive finished without printing a job id. Look for the scoring job \
         with squeue on the cluster before you submit again."
            .to_string()
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ssh::CommandResult;
    use serde_json::{json, Value};
    use std::sync::Mutex;

    const RUN: &str = "sweep-1790000000";
    const SCORES: &str = "/data/results/sweeps/sweep-1790000000/sweep.json";
    const RECORD: &str = "/data/results/sweeps/sweep-1790000000/.slurm/sweep-1790000000.score.json";

    fn vectors() -> Value {
        serde_json::from_str(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/sweep_scores/vectors.json"
        )))
        .expect("vectors.json")
    }

    fn cases() -> Value {
        serde_json::from_str(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/plan_parity/sweep_array_cases.json"
        )))
        .expect("sweep_array_cases.json")
    }

    fn profile() -> ServerProfile {
        serde_json::from_value(cases()["profile"].clone()).expect("the fixture's profile")
    }

    fn request(name: &str) -> SweepArrayRequest {
        let all = cases();
        let case = all["cases"].as_array().unwrap().iter().find(|case| case["name"] == name);
        serde_json::from_value(case.unwrap()["request"].clone()).expect("the case's request")
    }

    fn run_ids() -> Vec<String> {
        serde_json::from_value(vectors()["run_ids"].clone()).unwrap()
    }

    fn document() -> Value {
        vectors()["document"].clone()
    }

    fn file(text: &str) -> String {
        format!("coperceive-file file\n{text}")
    }

    /// Success, standard output, standard error.
    type Answer = (bool, String, &'static str);

    /// Answers a command by the words it contains, each list in turn; the last answer stays.
    struct Fake {
        calls: Mutex<Vec<String>>,
        answers: Mutex<Vec<(&'static str, Vec<CommandResult>)>>,
    }

    impl Fake {
        fn new(answers: Vec<(&'static str, Vec<Answer>)>) -> Self {
            let answers = answers.into_iter().map(|(needle, list)| {
                let results = list.into_iter().map(|(success, stdout, stderr)| CommandResult {
                    success,
                    stdout,
                    stderr: stderr.to_string(),
                });
                (needle, results.collect())
            });
            Fake {
                calls: Mutex::default(),
                answers: Mutex::new(answers.collect()),
            }
        }

        fn count(&self, needle: &str) -> usize {
            let calls = self.calls.lock().unwrap();
            calls.iter().filter(|call| call.contains(needle)).count()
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
            let mut answers = self.answers.lock().unwrap();
            let found = answers.iter_mut().find(|(needle, _)| command.contains(needle));
            let (_, list) = found.ok_or_else(|| format!("no fake answer for {command}"))?;
            Ok(if list.len() > 1 { list.remove(0) } else { list[0].clone() })
        }
    }

    fn ok(stdout: impl Into<String>) -> Answer {
        (true, stdout.into(), "")
    }

    fn missing() -> Answer {
        ok("coperceive-file missing\n")
    }

    fn record() -> Answer {
        let text = json!({
            "format": "coperceive-sweep-score-job", "format_version": 1,
            "script": ".slurm/sweep-1790000000.score.sbatch", "job_id": "4250"
        });
        ok(file(&text.to_string()))
    }

    fn squeue(state: &str) -> Answer {
        ok(format!("score-sweep-1790000000|{state}|None|1:00|3:59:00|node|\n"))
    }

    #[test]
    fn every_number_is_read_to_its_last_digit_with_what_it_is() {
        // The text as Python wrote it, so that this parses the digits themselves.
        let source = include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/sweep_scores/vectors.json"
        ));
        assert!(source.contains("0.7123456789012345") && source.contains("0.30000000000000004"));
        let scores = parse_scores(&document().to_string(), RUN, &run_ids()).expect("the document");
        assert_eq!(
            scores.cells,
            vec![
                vec![Some(0.7123456789012345), Some(0.1), Some(1.0)],
                vec![Some(0.7124), None, Some(0.30000000000000004)],
            ]
        );
        assert_eq!(scores.preset, None);
        assert_eq!(
            scores.metrics[1],
            ScoreMetric {
                eval: "default".into(),
                path: None,
                field: "mAP@0.7 all".into(),
                threshold: 0.7,
                criterion: "iou_bev".into(),
                protocol: "ranking per_frame, ground truth connected_union (70 m)".into(),
                class_thresholds: false,
                max_range_m: None,
                min_visibility: None,
                classes_renamed: false,
                headline: false,
            }
        );
        let metres = &scores.metrics[2];
        assert_eq!((metres.field.as_str(), metres.criterion.as_str()), ("mAP@2.0 all", "centre"));
        assert_eq!(metres.protocol, "legacy (pooled, ego-only)");
        assert!(metres.headline && scores.metrics[0].headline);
        // The settings that change the numbers, and the file they come from.
        assert_eq!(metres.path.as_deref(), Some("/data/code/metres.yaml"));
        assert_eq!((metres.max_range_m, metres.min_visibility), (Some(50.0), Some(0.4)));
        assert!(metres.classes_renamed);
        // The page gets the same digits.
        let sent = serde_json::to_string(&scores.cells).unwrap();
        assert_eq!(sent, "[[0.7123456789012345,0.1,1.0],[0.7124,null,0.30000000000000004]]");
    }

    #[test]
    fn the_protocol_line_is_the_reports() {
        for case in vectors()["protocols"].as_array().unwrap() {
            let mut config = document()["eval"][0]["config"].clone();
            for key in ["ranking_scope", "gt_scope", "comm_range_m"] {
                config.as_object_mut().unwrap().remove(key);
            }
            for (key, value) in case["config"].as_object().unwrap() {
                config[key] = value.clone();
            }
            let config: FileConfig = serde_json::from_value(config).unwrap();
            assert_eq!(protocol_label(&config).as_deref(), case["label"].as_str());
        }
    }

    #[test]
    fn a_file_that_is_not_this_sweeps_scores_shows_no_number_and_says_why() {
        let whole = document().to_string();
        let half = parse_scores(&whole[..whole.len() / 2], RUN, &run_ids()).unwrap_err();
        assert!(half.contains("ends in the middle") && half.contains("refresh again"), "{half}");
        assert!(parse_scores("", RUN, &run_ids()).unwrap_err().contains("not complete"));
        let refused = |change: &dyn Fn(&mut Value), needle: &str| {
            let mut changed = document();
            change(&mut changed);
            assert_ne!(changed, document(), "{needle}");
            let error = parse_scores(&changed.to_string(), RUN, &run_ids()).unwrap_err();
            assert!(error.contains(needle), "{needle:?} not in {error:?}");
            assert!(error.ends_with('.'), "{error}");
        };
        let form = "evaluation config is not in coperceive's form";
        let number = "a number missing, outside 0 to 1";
        refused(&|d| *d = json!([1]), "not a coperceive sweep");
        refused(&|d| d["format"] = json!("other"), "not a coperceive sweep");
        refused(&|d| d["format_version"] = json!(3), "format version 3");
        refused(&|d| d["format_version"] = json!("1"), "format version unknown");
        refused(&|d| d["cells"] = json!(7), "missing or not in coperceive's form");
        refused(&|d| d["eval"] = json!([]), "names no evaluation config");
        // The cells must be the task map's, in its order.
        let other = "not the cells of this job array";
        refused(&|d| d["cells"][1]["run_id"] = json!("sweep-1790000001-abcdef0123"), other);
        refused(&|d| d["cells"][1]["index"] = json!(2), other);
        refused(&|d| d["cells"].as_array_mut().unwrap().reverse(), other);
        refused(&|d| d["cells"].as_array_mut().unwrap().truncate(1), other);
        // Names and numbers coperceive never writes.
        refused(&|d| d["eval"][0]["name"] = json!("a\nb"), form);
        refused(&|d| d["eval"][0]["config"]["criterion"] = json!("iou_3d"), form);
        refused(&|d| d["eval"][0]["config"]["thresholds"] = json!([]), form);
        refused(&|d| d["eval"][0]["config"]["ranking_scope"] = json!("best"), form);
        refused(&|d| d["eval"][0]["config"]["max_range_m"] = json!(0.0), form);
        refused(&|d| d["eval"][1]["path"] = json!("a\nb.yaml"), form);
        // Thresholds coperceive's own config loader refuses: repeated, in another order, an
        // IoU above 1.
        for thresholds in [json!([0.5, 0.5]), json!([0.7, 0.5]), json!([0.5, 5.0])] {
            refused(&|d| d["eval"][0]["config"]["thresholds"] = thresholds.clone(), form);
        }
        for thresholds in [json!([2.0, 2.0]), json!([2.0, 4.0])] {
            refused(&|d| d["eval"][1]["config"]["thresholds"] = thresholds.clone(), form);
        }
        // 64 metrics of one config and one of the other. The cells have no number for most of
        // them, and the answer is still about the count: it comes before any cell.
        let many: Vec<f64> = (1..=64).map(|n| f64::from(n) / 100.0).collect();
        let too_many = "more than 64 metrics";
        refused(&|d| d["eval"][0]["config"]["thresholds"] = json!(many), too_many);
        let repeated = vec![0.5; 100_000];
        refused(&|d| d["eval"][0]["config"]["thresholds"] = json!(repeated), too_many);
        refused(&|d| d["eval"][1]["name"] = json!("default"), "named twice");
        refused(&|d| d["cells"][0]["eval"]["default"]["mAP"]["mAP@0.5 all"] = json!(1.5), number);
        refused(&|d| d["cells"][0]["eval"]["default"]["mAP"] = json!({}), number);
        refused(&|d| d["cells"][0]["eval"]["default"]["criterion"] = json!("centre"), number);
        refused(&|d| d["cells"][0]["eval"] = json!({}), number);
        refused(&|d| d["eval"][1]["path"] = json!("a\u{202E}b.yaml"), form);
        // Under a preset the file has one config, named as the preset.
        let under = |d: &mut Value, id: &str, sha256: &str| {
            d["eval"].as_array_mut().unwrap().truncate(1);
            d["eval"][0]["name"] = json!(id);
            for cell in d["cells"].as_array_mut().unwrap() {
                cell["eval"][id] = cell["eval"]["default"].clone();
            }
            d["preset"] = json!({"id": id, "sha256": sha256});
        };
        let (sha256, preset) = ("a".repeat(64), "evaluation preset is not in coperceive's form");
        refused(&|d| under(d, "x", &sha256), preset);
        refused(&|d| under(d, "opv2v-v1", "0"), preset);
        refused(&|d| d["preset"] = json!({"id": "opv2v-paper-v1", "sha256": sha256}), preset);
        let mut named = document();
        under(&mut named, "opv2v-paper-v1", &sha256);
        let read = parse_scores(&named.to_string(), RUN, &run_ids()).unwrap();
        assert_eq!((read.preset.unwrap().id.as_str(), read.metrics.len()), ("opv2v-paper-v1", 2));
    }

    #[test]
    fn a_refresh_reads_two_closed_names_and_nothing_else() {
        let fake = Fake::new(vec![(SCORES, vec![ok(file(&document().to_string()))])]);
        let answer = read_sweep_scores(&fake, &profile(), RUN, &run_ids()).unwrap();
        assert!(answer.scores.is_some() && answer.problem.is_none() && answer.job.is_none());
        let calls = fake.calls.lock().unwrap().clone();
        assert_eq!(calls.len(), 1, "{calls:?}");
        assert!(calls[0].ends_with(&format!(" {SCORES} 4194305")), "{}", calls[0]);
        // Not scored and never submitted: no number, no problem, no job, no scheduler question.
        let fake = Fake::new(vec![(SCORES, vec![missing()]), (RECORD, vec![missing()])]);
        let answer = read_sweep_scores(&fake, &profile(), RUN, &run_ids()).unwrap();
        assert_eq!(answer, SweepScoresAnswer::default());
        assert_eq!(fake.count("squeue") + fake.count("sacct"), 0);
        // A sweep name the app does not make reads nothing.
        let fake = Fake::new(vec![]);
        for name in ["../x", "sweep-1; id", "noise"] {
            assert!(read_sweep_scores(&fake, &profile(), name, &run_ids()).is_err(), "{name}");
        }
        assert!(fake.calls.lock().unwrap().is_empty());
    }

    #[test]
    fn a_file_the_app_does_not_read_is_named() {
        let said = |answer: Answer| {
            let fake = Fake::new(vec![(SCORES, vec![answer]), (RECORD, vec![missing()])]);
            let found = read_sweep_scores(&fake, &profile(), RUN, &run_ids()).unwrap();
            assert!(found.scores.is_none());
            found.problem.expect("a problem")
        };
        assert!(said(ok(file(&"x".repeat(MAX_SCORES_BYTES + 1)))).contains("larger than 4096 KiB"));
        assert!(said(ok("coperceive-file link\n")).contains("is a link"));
        assert!(said(ok("coperceive-file other\n")).contains("not a regular file"));
        assert!(said(ok("")).contains("no usable answer"));
        assert!(said((false, String::new(), "head: denied\n")).contains("head: denied."));
        // Text of a login shell before the marker is skipped; a marker inside the file is text.
        let greeted = format!("Welcome\n{}", file("coperceive-file missing\n"));
        assert!(said(ok(greeted)).contains("not JSON"));
    }

    // Runs the script with a real `sh` and makes a link, as on the cluster.
    #[cfg(unix)]
    #[test]
    fn the_read_script_says_what_the_path_is_and_stops_at_the_limit() {
        let folder = std::env::temp_dir().join(format!("sweep-scores-{}", std::process::id()));
        std::fs::create_dir_all(folder.join("a folder")).unwrap();
        let place = |name: &str| folder.join(name).to_string_lossy().into_owned();
        std::fs::write(place("it's $HOME.json"), "0123456789").unwrap();
        std::os::unix::fs::symlink(place("it's $HOME.json"), place("link")).unwrap();
        struct Local;
        impl RemoteRunner for Local {
            fn run(&self, c: &str, _: Duration, _: Option<&str>) -> Result<CommandResult, String> {
                let done = std::process::Command::new("sh").args(["-c", c]).output().unwrap();
                Ok(CommandResult {
                    success: done.status.success(),
                    stdout: String::from_utf8_lossy(&done.stdout).into_owned(),
                    stderr: String::from_utf8_lossy(&done.stderr).into_owned(),
                })
            }
        }
        let read = |name: &str, limit| read_file(&Local, &place(name), limit);
        assert_eq!(read("it's $HOME.json", 10).unwrap().as_deref(), Some("0123456789"));
        assert!(read("it's $HOME.json", 9).unwrap_err().contains("larger than"));
        assert_eq!(read("none", 10).unwrap(), None);
        assert!(read("link", 10).unwrap_err().contains("is a link"));
        assert!(read("a folder", 10).unwrap_err().contains("not a regular file"));
        std::fs::remove_dir_all(&folder).unwrap();
    }

    #[test]
    fn an_unscored_sweep_names_its_scoring_job_and_a_finished_one_is_read_again() {
        let fake = Fake::new(vec![
            (SCORES, vec![missing()]),
            (RECORD, vec![record()]),
            ("squeue", vec![squeue("RUNNING")]),
        ]);
        let answer = read_sweep_scores(&fake, &profile(), RUN, &run_ids()).unwrap();
        let job = answer.job.expect("the job");
        assert_eq!((job.job_id.as_str(), job.state), ("4250", Some(JobState::Running)));
        assert_eq!(answer.problem, None);
        // The job ended between the two reads: the scores are read once more and shown.
        let fake = Fake::new(vec![
            (SCORES, vec![missing(), ok(file(&document().to_string()))]),
            (RECORD, vec![record()]),
            ("squeue", vec![squeue("COMPLETED")]),
        ]);
        let answer = read_sweep_scores(&fake, &profile(), RUN, &run_ids()).unwrap();
        assert!(answer.scores.is_some() && answer.job.is_none());
        // A job of that number with another name is not this sweep's scoring job.
        let strange = ok("model-other|RUNNING|None|1:00|1:00|node|\n");
        let fake = Fake::new(vec![
            (SCORES, vec![missing()]),
            (RECORD, vec![record()]),
            ("squeue", vec![strange]),
        ]);
        let answer = read_sweep_scores(&fake, &profile(), RUN, &run_ids()).unwrap();
        assert_eq!(answer.job.unwrap().state, None);
        assert_eq!(answer.problem, None);
        // A record that is not coperceive's names no job, so no scheduler is asked.
        for text in ["{", "[]", r#"{"job_id":"4250"}"#] {
            assert_eq!(recorded_job(text), None, "{text}");
        }
        let hostile = record().1.replace("4250", "4250;id").replace("coperceive-file file\n", "");
        assert_eq!(recorded_job(&hostile), None);
    }

    #[test]
    fn the_scoring_command_is_the_committed_one_word_for_word() {
        let all = vectors();
        for (name, committed) in all["score_argv"].as_object().unwrap() {
            let committed: Vec<String> = serde_json::from_value(committed.clone()).unwrap();
            assert_eq!(score_argv(&profile(), &request(name)).unwrap(), committed, "{name}");
            let shown = score_command(&profile(), &request(name)).unwrap();
            assert_eq!(shown.command, quote_remote_argv(&committed), "{name}");
            assert_eq!(shown.partition, "gpu-a");
            assert_eq!(shown.time_limit, "04:00:00");
        }
        let mut bare = profile();
        for (given, passed) in [
            (Some("1-00:00:00"), "1-00:00:00"),
            (Some("UNLIMITED"), DEFAULT_SCORE_TIME),
            (Some("8:00:00"), "8:00:00"),
            (None, DEFAULT_SCORE_TIME),
        ] {
            bare.defaults.time_limit = given.map(str::to_string);
            let shown = score_command(&bare, &request("two_axes_one_seed")).unwrap();
            assert_eq!(shown.time_limit, passed);
        }
        let source = include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../coperceive/robustness/score_job.py"
        ));
        assert!(source.contains(&format!("DEFAULT_SCORE_TIME = \"{DEFAULT_SCORE_TIME}\"")));
    }

    #[test]
    fn scoring_runs_only_the_confirmed_command_once() {
        let (profile, request) = (profile(), request("two_axes_one_seed"));
        let command = score_command(&profile, &request).unwrap().command;
        let printed = "score job score-sweep-1790000000: 4 cells\n#!/bin/bash\njob 4250\nsubmitted";
        let fake = Fake::new(vec![("--score-only", vec![ok(printed)])]);
        let changed = submit_scoring(&fake, &profile, &request, "rm -rf x").unwrap_err();
        assert!(changed.contains("Nothing was run"), "{changed}");
        assert!(fake.calls.lock().unwrap().is_empty());
        assert_eq!(submit_scoring(&fake, &profile, &request, &command).unwrap(), "4250");
        assert_eq!(*fake.calls.lock().unwrap(), vec![command.clone()]);
        let failed = |stdout: &str, stderr: &'static str| {
            let answer = (false, stdout.to_string(), stderr);
            let fake = Fake::new(vec![("--score-only", vec![answer])]);
            submit_scoring(&fake, &profile, &request, &command).unwrap_err()
        };
        let refused = failed("", "banner\nNothing was scored. 1 of the 4 cells have no run\n");
        assert!(refused.ends_with("1 of the 4 cells have no run."), "{refused}");
        assert!(refused.starts_with("The scoring command failed on the cluster"), "{refused}");
        let old = failed("", "error: unrecognized arguments: --score-only\n");
        assert!(old.contains("Update coperceive on the cluster"), "{old}");
        let lost = failed("job 4251\n", "its record could not be written\n");
        assert!(lost.starts_with("Scoring job 4251 was submitted"), "{lost}");
        let silent = Fake::new(vec![("--score-only", vec![ok("done\n")])]);
        let error = submit_scoring(&silent, &profile, &request, &command).unwrap_err();
        assert!(error.contains("without printing a job id"), "{error}");
    }
}
