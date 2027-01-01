// SPDX-License-Identifier: Apache-2.0
//! A training as one Slurm job, from the app.
//!
//! As for a sweep's job array (ADR 0030), the app renders the command, `coperceive
//! experiment train <experiment> ...`, and the cluster's own coperceive checks the training
//! and writes the job script, so the app's job is the command line's job byte for byte.
//! [`write_training`] runs it without `--submit`; [`submit_training`] runs it with `--submit`
//! and the sha256 of the script the user read, so no other script is submitted. Each runs
//! only the command the user confirmed. The app never opens a checkpoint file.

use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::hpc::{
    coperceive_argv, is_under, normalise_path, validate_constraint_override,
    validate_gres_override, ServerProfile,
};
use crate::job_watch::{watch_named, JobWatchStatus};
use crate::run_plan::{validate_path_in_roots, validate_plugin_python};
use crate::slurm_adapter::RemoteRunner;
use crate::ssh::{quote_remote_argv, shell_quote, CommandResult};
use crate::sweep_array::{job_id_in, last_error_line, no_control, pattern, sentence};

/// The largest experiment the command carries: a command line holds it whole.
const MAX_EXPERIMENT_BYTES: usize = 64 * 1024;
/// The largest answer or file the app reads back (1 MiB); a larger one is refused.
const MAX_READ_BYTES: usize = 1024 * 1024;
pub(crate) const COMMAND_TIMEOUT: Duration = Duration::from_secs(300);
const READ_TIMEOUT: Duration = Duration::from_secs(60);

const TOO_OLD: &str = "The cluster's coperceive cannot start a training from the app: it does \
     not know this `experiment train` command. Update coperceive on the cluster (the profile's \
     coperceive command) to 0.2.0 or later, then try again.";
pub(crate) const CHANGED: &str = "The command changed after it was shown (the training or the \
     server profile was edited). Nothing was run. Open the dialog again to see the new command.";

/// What the user chose for one training. Every value is checked before it reaches the
/// command, and again by the cluster's coperceive.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TrainingRequest {
    /// `train-<digits>`; every start and every resume is a run of its own.
    pub run_id: String,
    /// The plugin's manifest, as the cluster's `coperceive model list --json` names it.
    pub manifest: String,
    /// The experiment as JSON text, as the file or the form holds it.
    pub experiment: String,
    /// The training config and the two data folders on the cluster; empty for none.
    #[serde(default)]
    pub config: String,
    #[serde(default)]
    pub train_root: String,
    #[serde(default)]
    pub validate_root: String,
    /// The checkpoint to continue from; empty for a new training.
    #[serde(default)]
    pub resume_from: String,
    /// `key=value` plugin options.
    #[serde(default)]
    pub options: Vec<String>,
    #[serde(default)]
    pub plugin_python: String,
    /// The job's time limit: a training has no estimate.
    pub time_limit: String,
    #[serde(default)]
    pub stage_data: bool,
    /// This run's own GPU request and node features; empty for the manifest's.
    #[serde(default)]
    pub gres: String,
    #[serde(default)]
    pub constraint: String,
}

/// A written training job, as the cluster's coperceive wrote it. Nothing is submitted.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TrainingPlan {
    /// The folder of the server's trainings; the run is `<out>/<run id>`.
    pub out: String,
    pub job_name: String,
    /// `<out>/.slurm/<run id>.train.sbatch`, byte for byte, and its sha256.
    pub script: String,
    pub script_sha256: String,
    /// What was printed before the script: the experiment's id, notes, the values' sources.
    pub lines: Vec<String>,
}

/// One checkpoint file of a run folder, as `coperceive model checkpoints --json` lists it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TrainingCheckpoint {
    pub epoch: u64,
    pub name: String,
    pub size_bytes: u64,
    pub modified_utc: String,
    /// The validation value of its epoch, when the curve file has one.
    #[serde(default)]
    pub validation: Option<f64>,
}

/// The checkpoints of one training and which is best by the plugin's own rule.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CheckpointListing {
    pub format: String,
    pub format_version: u32,
    pub run_id: String,
    pub metric: String,
    pub better: String,
    pub checkpoints: Vec<TrainingCheckpoint>,
    pub best: Option<String>,
    pub reason: String,
}

fn check_run_id(run_id: &str) -> Result<(), String> {
    if !pattern(r"^train-[0-9]{1,20}$").is_match(run_id) {
        return Err(format!(
            "{run_id:?} is not a training run id the app makes (train-<digits>). Start the \
             training again from the Training page."
        ));
    }
    Ok(())
}

/// The plugin's manifest as the command names it: a file the cluster listed.
fn check_manifest(manifest: &str) -> Result<&str, String> {
    let manifest = manifest.trim();
    if !manifest.starts_with('/')
        || !no_control(manifest)
        || !(manifest.ends_with(".yaml") || manifest.ends_with(".yml"))
    {
        return Err(format!(
            "The manifest {manifest:?} is not a manifest file the cluster listed. Choose the \
             plugin again from the cluster's list."
        ));
    }
    Ok(manifest)
}

/// The server's folder of trainings, `<results_root>/training`: every run's `--bind out=`.
pub fn training_out(profile: &ServerProfile) -> Result<String, String> {
    if !profile.results_root.starts_with('/') {
        return Err(format!(
            "The server's results folder {:?} is not an absolute path. Give it as a path that \
             starts with / in the server's settings, then try again.",
            profile.results_root
        ));
    }
    let root = normalise_path(&profile.results_root, "results_root")?;
    let out = format!("{}/training", root.trim_end_matches('/'));
    profile.validate_output_dir(&out)?;
    Ok(out)
}

/// The experiment of `text` (an experiment block, or a capsule that holds one) after the
/// first rules of a training: a train block, and a resume and its checkpoint that agree. The
/// cluster's coperceive applies all of its rules before it writes anything. The numbers
/// stay the ones that were written (serde_json's `float_roundtrip`).
fn trained_experiment(text: &str, resume_from: &str) -> Result<Value, String> {
    let mut value: Value = serde_json::from_str(text).map_err(|error| {
        format!("The experiment is not JSON ({error}). Choose an experiment file, or use the form.")
    })?;
    if value["schema"] == "coperceive-repro-card" {
        value = value["experiment"].take();
    }
    let train = &value["train"];
    if !train.is_object() {
        return Err(
            "The file holds no experiment with a train block, so there is nothing to train. \
             Choose an experiment (JSON) with a train block (epochs, seed, resume)."
                .to_string(),
        );
    }
    let file_name = value["checkpoint"]["file_name"].as_str().unwrap_or("");
    let bound_name = resume_from.rsplit('/').next().unwrap_or("");
    if train["resume"].as_bool() != Some(!resume_from.is_empty()) || file_name != bound_name {
        return Err(format!(
            "The experiment and the checkpoint to continue from do not agree: the experiment \
             has resume {} and checkpoint {file_name:?}, and the file to continue from is \
             {resume_from:?}. A new training has neither; a resume names the same file in both.",
            train["resume"]
        ));
    }
    Ok(value)
}

/// A path the command names: absolute, one line, inside the server's data or code folders,
/// or inside its results folder when `results` allows it (a checkpoint of an earlier run).
fn cluster_path(
    profile: &ServerProfile,
    path: &str,
    what: &str,
    results: bool,
) -> Result<String, String> {
    let mut absolute = format!(
        "Give the {what} as an absolute path that starts with /: the command quotes every path, \
         so ~ would not be expanded."
    );
    let mut folders = profile.data_roots.iter().chain(&profile.code_roots);
    let home_folder = folders.find(|folder| folder.starts_with('~'));
    if let Some(folder) = home_folder {
        absolute += &format!(
            " The server's folder {folder:?} must be an absolute path too: change it in the \
             server's settings first."
        );
    }
    if path.starts_with('~') {
        return Err(absolute);
    }
    if results && !path.is_empty() && !path.split('/').any(|part| part == "..") {
        let root = normalise_path(&profile.results_root, "results_root")?;
        if is_under(&normalise_path(path, what)?, &root) {
            return Ok(path.to_string());
        }
    }
    validate_path_in_roots(profile, path, what).map_err(|error| {
        // That message lists the folders to pick from; one that starts with ~ is no help.
        let no_help = home_folder.is_some() && error.contains("is outside this server's");
        if no_help {
            absolute
        } else {
            error
        }
    })?;
    Ok(path.to_string())
}

/// The argv of the training's command, with the profile's coperceive command first. Every
/// value is `--flag=value`, so one that starts with `-` stays a value. With `submit`, the
/// sha256 of the script the user read, it is the same command with the three words that
/// submit that script and no other. Runs nothing.
pub fn training_argv(
    profile: &ServerProfile,
    request: &TrainingRequest,
    submit: Option<&str>,
) -> Result<Vec<String>, String> {
    check_run_id(&request.run_id)?;
    let out = training_out(profile)?;
    let resume_from = request.resume_from.trim();
    let experiment = trained_experiment(&request.experiment, resume_from)?.to_string();
    if experiment.len() > MAX_EXPERIMENT_BYTES {
        return Err(format!(
            "The experiment is {} bytes, more than the {MAX_EXPERIMENT_BYTES} a command can \
             carry. A training does not read split.scene_ids: leave the list out (null), or \
             run coperceive experiment train on the server.",
            experiment.len()
        ));
    }
    let manifest = check_manifest(&request.manifest)?;
    let mut args: Vec<String> = vec![
        "experiment".into(),
        "train".into(),
        experiment,
        format!("--bind=manifest={manifest}"),
        format!("--bind=out={out}"),
    ];
    for (name, path, what) in [
        ("config", &request.config, "training config"),
        ("train_root", &request.train_root, "training folder"),
        ("validate_root", &request.validate_root, "validation folder"),
        ("resume_from", &request.resume_from, "earlier checkpoint"),
    ] {
        if !path.trim().is_empty() {
            let path = cluster_path(profile, path.trim(), what, name == "resume_from")?;
            args.push(format!("--bind={name}={path}"));
        }
    }
    let python = request.plugin_python.trim();
    if !python.is_empty() {
        validate_plugin_python(python).map_err(|_| {
            format!(
                "The plugin interpreter {python:?} is not a full path on one line. Give the \
                 full path of the plugin's python on the cluster."
            )
        })?;
        args.push(format!("--bind=plugin_python={python}"));
    }
    args.push(format!("--run-id={}", request.run_id));
    let mut keys: Vec<&str> = Vec::new();
    for option in &request.options {
        let (key, _) = option.split_once('=').unwrap_or(("", ""));
        if !pattern(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$").is_match(key)
            || !no_control(option)
            || keys.contains(&key)
        {
            return Err(format!(
                "The plugin option {option:?} is not key=value with a key of letters, digits, \
                 _, . and - that is given once. Correct the plugin options."
            ));
        }
        if key == "config_overrides" {
            return Err(
                "The option config_overrides changes a checkpoint's config for an evaluation; a \
                 training does not apply it. Write the change as a config change instead."
                    .to_string(),
            );
        }
        keys.push(key);
        args.push(format!("--option={option}"));
    }
    let time = request.time_limit.trim();
    let limit = pattern(r"^(?:[0-9]{1,3}-)?[0-9]{1,3}:[0-5][0-9]:[0-5][0-9]$");
    if !limit.is_match(time) || time.trim_matches(['0', ':', '-']).is_empty() {
        return Err(format!(
            "The time limit {time:?} is not one a job takes. A training has no estimate, so give \
             the limit yourself as HH:MM:SS or D-HH:MM:SS, for example 02:00:00."
        ));
    }
    args.push(format!("--slurm-time={time}"));
    let partition = profile
        .defaults
        .partition
        .as_deref()
        .map(str::trim)
        .filter(|text| !text.is_empty())
        .ok_or_else(|| {
            "The server has no default partition, and coperceive never guesses one. Set the \
             partition in the server's settings, then try again."
                .to_string()
        })?;
    args.push(format!("--slurm-partition={partition}"));
    args.push(format!(
        "--slurm-scratch-template={}",
        profile.scratch_template
    ));
    let gres = request.gres.trim();
    if !gres.is_empty() {
        args.push(format!("--slurm-gres={}", validate_gres_override(gres)?));
    }
    let constraint = request.constraint.trim();
    if !constraint.is_empty() {
        args.push(format!(
            "--slurm-constraint={}",
            validate_constraint_override(constraint)?
        ));
    }
    if request.stage_data {
        args.push("--stage-data".into());
    }
    if let Some(sha256) = submit {
        if !pattern("^[0-9a-f]{64}$").is_match(sha256) {
            return Err(
                "The app has no job script you read for this training. Write the job script \
                 again, read it, then submit it."
                    .to_string(),
            );
        }
        args.push("--submit".into());
        args.push("--yes".into());
        args.push(format!("--script-sha256={sha256}"));
    }
    Ok(coperceive_argv(profile, &args))
}

/// The command line the dialog shows and the app runs over SSH, every word quoted.
pub fn training_command(
    profile: &ServerProfile,
    request: &TrainingRequest,
    submit: Option<&str>,
) -> Result<String, String> {
    Ok(quote_remote_argv(&training_argv(profile, request, submit)?))
}

/// coperceive's refusal: its last message with the indented lines that belong to it (one
/// for each problem), without what the login shell printed before.
pub(crate) fn refusal(result: &CommandResult) -> String {
    let stops = |line: &&str| !line.trim().is_empty();
    let lines: Vec<&str> = result.stderr.lines().filter(stops).collect();
    match lines.iter().rposition(|line| !line.starts_with(' ')) {
        Some(at) if at + 1 < lines.len() => sentence(
            &lines[at..]
                .iter()
                .map(|line| line.trim())
                .collect::<Vec<_>>()
                .join(" "),
        ),
        _ => sentence(&last_error_line(result)),
    }
}

fn run_confirmed(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &TrainingRequest,
    submit: Option<&str>,
    confirmed: &str,
) -> Result<CommandResult, String> {
    let command = training_command(profile, request, submit)?;
    if command != confirmed {
        return Err(CHANGED.to_string());
    }
    let result = runner
        .run(&command, COMMAND_TIMEOUT, None)
        .map_err(|error| {
            let next = match submit {
                None => "Nothing was submitted. Check the connection, then write the job script \
                         again."
                    .to_string(),
                Some(_) => format!(
                    "The training may be submitted. Note its run id, {}, check the connection, \
                     then submit it again: coperceive never submits the same run id twice, and \
                     the app then takes the job it finds, or says where to look for it.",
                    request.run_id
                ),
            };
            let error = sentence(&error);
            format!("The connection to the cluster was lost or gave no answer: {error} {next}")
        })?;
    let unknown = ["experiment", "train"]
        .iter()
        .any(|word| result.stderr.contains(&format!("invalid choice: '{word}'")));
    if !result.success && (unknown || result.stderr.contains("unrecognized arguments")) {
        return Err(TOO_OLD.to_string());
    }
    Ok(result)
}

/// Step 1: runs the confirmed command without `--submit` on the login node and reads back
/// the script it wrote. Nothing is submitted.
pub fn write_training(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &TrainingRequest,
    confirmed: &str,
) -> Result<TrainingPlan, String> {
    let result = run_confirmed(runner, profile, request, None, confirmed)?;
    if !result.success {
        return Err(format!(
            "The cluster's coperceive did not write the job script: {} When the cause is fixed, \
             write the job script again.",
            refusal(&result)
        ));
    }
    let out = training_out(profile)?;
    let path = format!("{out}/.slurm/{}.train.sbatch", request.run_id);
    let quoted = shell_quote(&path);
    let read = format!(
        "sha256sum -- {quoted} && head -c {} -- {quoted}",
        MAX_READ_BYTES + 1
    );
    let unread = |why: &str| {
        format!("Could not read {path} on the cluster: {why} Write the job script again.")
    };
    let file = runner
        .run(&read, READ_TIMEOUT, None)
        .map_err(|error| unread(&sentence(&error)))?;
    if !file.success {
        return Err(unread(&sentence(&last_error_line(&file))));
    }
    // A login shell may print text of its own first. sha256sum puts a backslash before the
    // digits when the path needs an escape.
    let checksum = pattern(r"(?m)^\\?([0-9a-f]{64})  .*\n");
    let Some(first) = checksum.captures(&file.stdout) else {
        return Err(unread("sha256sum gave no checksum for it."));
    };
    let script = &file.stdout[first.get(0).map_or(0, |line| line.end())..];
    let name = pattern(&format!(
        r"(?m)^#SBATCH --job-name=(train-[A-Za-z0-9._-]+-{})$",
        regex::escape(&request.run_id)
    ));
    let job_name = name.captures(script).map(|found| found[1].to_string());
    // What is shown must be what the command planned: it printed the same text last.
    let (Some(job_name), true) = (
        job_name,
        script.len() <= MAX_READ_BYTES && result.stdout.ends_with(script),
    ) else {
        return Err(unread(
            "it is not the job script the command printed (it may have been written again \
             meanwhile).",
        ));
    };
    Ok(TrainingPlan {
        out,
        job_name,
        script: script.to_string(),
        script_sha256: first[1].to_string(),
        lines: result.stdout[..result.stdout.len() - script.len()]
            .lines()
            .map(str::to_string)
            .collect(),
    })
}

/// The job id of a training that was submitted already with the script of this sha256: a
/// connection lost during a submission leaves the job running and the app without its id.
/// `None` too when that submission did not reach its record: coperceive then refuses the run
/// id (its marker file is there) and says where to look, which the page shows.
fn submitted_before(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &TrainingRequest,
    sha256: &str,
) -> Option<String> {
    let out = training_out(profile).ok()?;
    let path = format!("{out}/.slurm/{}.submission.json", request.run_id);
    let read = format!("head -c {MAX_READ_BYTES} -- {}", shell_quote(&path));
    let file = runner.run(&read, READ_TIMEOUT, None).ok()?;
    let start = file.stdout.find('{')?; // after what a login shell printed
    let record: Value = serde_json::from_str(&file.stdout[start..]).ok()?;
    let job_id = record["job_id"].as_str()?;
    (record["script_sha256"] == sha256 && pattern("^[0-9]{1,20}$").is_match(job_id))
        .then(|| job_id.to_string())
}

/// Step 2: runs the confirmed command that submits the script the user read, once, and
/// returns the job id. When this very script was submitted before, its job id is returned.
pub fn submit_training(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &TrainingRequest,
    script_sha256: &str,
    confirmed: &str,
) -> Result<String, String> {
    let result = run_confirmed(runner, profile, request, Some(script_sha256), confirmed)?;
    let job_id = job_id_in(&result.stdout, "job ");
    match (result.success, job_id) {
        (true, Some(id)) => Ok(id),
        (true, None) => Err(
            "The cluster's coperceive finished without printing a job id, so the app cannot \
             follow the training. Look for it with squeue on the cluster before you submit again."
                .to_string(),
        ),
        (false, Some(id)) => Err(format!(
            "Job {id} was submitted, but coperceive stopped after that: {} Do what it says \
             before you submit this training again.",
            refusal(&result)
        )),
        (false, None) => {
            submitted_before(runner, profile, request, script_sha256).ok_or_else(|| {
                format!(
                    "The cluster's coperceive gave no job id for the training: {} When the cause \
                     is fixed, write the job script again.",
                    refusal(&result)
                )
            })
        }
    }
}

/// A checkpoint's file name as the app accepts it from the cluster: one path segment.
pub(crate) fn plain_name(name: &str) -> bool {
    !matches!(name, "" | "." | "..") && name.len() <= 255 && !name.contains('/') && no_control(name)
}

/// The request that continues `earlier` from `checkpoint` up to `epochs` epochs in all, as a
/// run of its own: the same experiment with the resume and the checkpoint's file name and
/// size, and the file bound. It goes through the same command as a new training.
pub fn resume_request(
    profile: &ServerProfile,
    earlier: &TrainingRequest,
    checkpoint: &TrainingCheckpoint,
    epochs: u64,
    run_id: &str,
) -> Result<TrainingRequest, String> {
    check_run_id(run_id)?;
    check_run_id(&earlier.run_id)?;
    if !plain_name(&checkpoint.name) {
        return Err(format!(
            "The checkpoint name {:?} is not a file name the app accepts. Refresh the \
             checkpoints, then choose Resume again.",
            checkpoint.name
        ));
    }
    if epochs <= checkpoint.epoch {
        return Err(format!(
            "{epochs} epochs are not more than the {} this checkpoint has. Epochs count all \
             epochs, finished ones included: give a larger number.",
            checkpoint.epoch
        ));
    }
    let mut experiment = trained_experiment(&earlier.experiment, earlier.resume_from.trim())?;
    experiment["train"]["epochs"] = epochs.into();
    experiment["train"]["resume"] = true.into();
    experiment["checkpoint"] = json!({
        "file_name": checkpoint.name, "sha256": null, "md5": null,
        "size_bytes": checkpoint.size_bytes,
    });
    // The id is the experiment's content; coperceive gives the changed one its own.
    if let Some(block) = experiment.as_object_mut() {
        block.remove("id");
    }
    let out = training_out(profile)?;
    let request = TrainingRequest {
        run_id: run_id.to_string(),
        experiment: experiment.to_string(),
        resume_from: format!("{out}/{}/{}", earlier.run_id, checkpoint.name),
        ..earlier.clone()
    };
    training_argv(profile, &request, None)?;
    Ok(request)
}

/// The command `coperceive model <name>` on the run folder of a training submitted into
/// `out`, every word quoted. What it names is checked: it can come from this computer's saved
/// trainings. The rest of the request is not: the server's folders may have changed since the
/// submission.
pub(crate) fn run_folder_command(
    profile: &ServerProfile,
    request: &TrainingRequest,
    out: &str,
    name: &str,
    more: &[String],
) -> Result<String, String> {
    if training_out(profile)? != out {
        return Err(format!(
            "This training was submitted into {out}, and the server's results folder is another \
             one now. Set it back in the server's settings, then refresh again."
        ));
    }
    check_run_id(&request.run_id)?;
    let manifest = check_manifest(&request.manifest)?;
    let mut args = vec![
        "model".to_string(),
        name.to_string(),
        format!("--manifest={manifest}"),
        format!("--out={out}"),
        format!("--run-id={}", request.run_id),
    ];
    args.extend(more.iter().cloned());
    Ok(quote_remote_argv(&coperceive_argv(profile, &args)))
}

/// Whether a refusal says that the cluster's coperceive does not know the command or an option.
pub(crate) fn is_unknown_command(result: &CommandResult) -> bool {
    result.stderr.contains("invalid choice:") || result.stderr.contains("unrecognized arguments")
}

/// The answer of a cluster that cannot be used as `what`, with the reason.
pub(crate) fn unusable(what: &str, why: &str) -> String {
    format!(
        "The {what} from the cluster cannot be used ({why}). Check that the cluster runs \
         coperceive 0.2.0 or later, then refresh again."
    )
}

/// Runs one read-only [`run_folder_command`] with `--json` and returns the document it
/// printed, at most 1 MiB; `None` while the job has not made its run folder. `what` names the
/// document in the errors.
pub(crate) fn read_run_folder(
    runner: &dyn RemoteRunner,
    command: &str,
    what: &str,
) -> Result<Option<String>, String> {
    let result = runner.run(command, READ_TIMEOUT, None).map_err(|error| {
        format!(
            "Could not read the {what}: {} The training itself is not affected. Check the \
             connection, then refresh again.",
            sentence(&error)
        )
    })?;
    if !result.success {
        if result.stderr.contains(NO_RUN_FOLDER) {
            return Ok(None);
        }
        if is_unknown_command(&result) {
            return Err(format!(
                "The cluster's coperceive does not know the command that reads the {what}. \
                 Update coperceive on the cluster (the profile's coperceive command) to 0.2.0 or \
                 later, then refresh again."
            ));
        }
        return Err(format!(
            "The cluster's coperceive could not read the {what}: {} Refresh again when the \
             cause is fixed.",
            refusal(&result)
        ));
    }
    if result.stdout.len() > MAX_READ_BYTES {
        return Err(unusable(what, "it is larger than 1 MiB"));
    }
    // A login shell may print text of its own before the document.
    let start = result.stdout.find('{').unwrap_or(0);
    Ok(Some(result.stdout[start..].to_string()))
}

/// The checkpoints of a training submitted into `out`, read only, as `coperceive model
/// checkpoints --json` lists them; `None` while the job has not made its run folder. Names
/// from the cluster are data: a listing with one that is no plain file name is refused whole.
pub fn list_checkpoints(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    request: &TrainingRequest,
    out: &str,
) -> Result<Option<CheckpointListing>, String> {
    let more = ["--json".to_string()];
    let command = run_folder_command(profile, request, out, "checkpoints", &more)?;
    let unusable = |why: &str| unusable("checkpoint list", why);
    let Some(document) = read_run_folder(runner, &command, "checkpoint list")? else {
        return Ok(None);
    };
    let listing: CheckpointListing =
        serde_json::from_str(&document).map_err(|error| unusable(&error.to_string()))?;
    if listing.format != "coperceive-training-checkpoints" || listing.format_version != 1 {
        return Err(unusable("it has another format"));
    }
    let names: Vec<&str> = listing
        .checkpoints
        .iter()
        .map(|item| item.name.as_str())
        .collect();
    if listing.run_id != request.run_id
        || !names.iter().all(|name| plain_name(name))
        || listing
            .best
            .as_deref()
            .is_some_and(|best| !names.contains(&best))
    {
        return Err(unusable("it is not a list of this training's files"));
    }
    Ok(Some(listing))
}

/// The state of a training's job, read only. [`watch_named`] says that the scheduler has no
/// record of a job also when nothing answered, and the page stops asking after those words. So
/// the scheduler is then asked for the user's jobs: only when it answers that, the job is asked
/// for once more (the connection may be back) and what is said then stands.
pub fn job_state(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    run_id: &str,
    job_id: &str,
    job_name: &str,
) -> Result<JobWatchStatus, String> {
    let read = || watch_named(runner, profile, run_id, job_id, job_name);
    let first = read();
    if !matches!(&first, Err(error) if error.contains("no record of job")) {
        return first;
    }
    let why = match runner.run("squeue -h -u \"$USER\" -o %i", READ_TIMEOUT, None) {
        Ok(result) if result.success => return read(),
        Ok(result) => {
            let mut lines = result.stderr.lines().rev().map(str::trim);
            let last = lines.find(|line| !line.is_empty());
            last.unwrap_or("The scheduler gave no answer.").to_string()
        }
        Err(error) => error,
    };
    Err(format!(
        "Could not read the job's state: {} The training itself is not affected. Check the \
         connection, then refresh again.",
        sentence(&why)
    ))
}

/// The words of `model checkpoints` and `model curve` for a run folder that is not there
/// (`_training_run` in coperceive/models/commands.py); a test on each side holds them.
const NO_RUN_FOLDER: &str = "is not a folder, so it holds no training run";

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::sync::Mutex;

    pub(crate) fn cases() -> Value {
        serde_json::from_str(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/plan_parity/train_cases.json"
        )))
        .expect("train_cases.json")
    }

    pub(crate) fn profile() -> ServerProfile {
        serde_json::from_value(cases()["app"]["profile"].clone()).expect("the fixture's profile")
    }

    /// The request of a case: what the app is given for it, and its paths and job values. A
    /// path name the app has no field for would leave a part of the command unchecked.
    fn case_request(case: &Value) -> TrainingRequest {
        let known = "config train_root validate_root resume_from plugin_python out";
        for name in case["paths"].as_object().unwrap().keys() {
            assert!(known.split(' ').any(|item| item == name), "{name}");
        }
        let path = |name: &str| case["paths"][name].as_str().unwrap_or("").to_string();
        let job = |name: &str| case["slurm"][name].as_str().unwrap_or("").to_string();
        TrainingRequest {
            run_id: case["app"]["run_id"].as_str().unwrap().to_string(),
            manifest: cases()["app"]["manifest"].as_str().unwrap().to_string(),
            experiment: case["app"]["experiment"].as_str().unwrap().to_string(),
            config: path("config"),
            train_root: path("train_root"),
            validate_root: path("validate_root"),
            resume_from: path("resume_from"),
            options: serde_json::from_value(case["options"].clone()).unwrap(),
            plugin_python: path("plugin_python"),
            time_limit: job("slurm_time"),
            stage_data: case["stage_data"].as_bool().unwrap(),
            gres: job("slurm_gres"),
            constraint: job("slurm_constraint"),
        }
    }

    pub(crate) fn request(name: &str) -> TrainingRequest {
        let all = cases();
        let mut found = all["cases"].as_array().unwrap().iter();
        let case = found.find(|case| case["name"] == name).unwrap();
        case_request(case)
    }

    /// Answers a command by the last entry whose text is in it; an answer of None is a lost
    /// connection. It refuses to run the scheduler's programs: the app never runs them here.
    #[derive(Default)]
    pub(crate) struct Fake {
        calls: Mutex<Vec<String>>,
        answers: Vec<(String, Option<CommandResult>)>,
    }

    impl Fake {
        pub(crate) fn answer(
            mut self,
            needle: &str,
            success: bool,
            stdout: &str,
            stderr: &str,
        ) -> Self {
            let result = CommandResult {
                success,
                stdout: stdout.to_string(),
                stderr: stderr.to_string(),
            };
            self.answers.push((needle.to_string(), Some(result)));
            self
        }

        pub(crate) fn lost(mut self, needle: &str) -> Self {
            self.answers.push((needle.to_string(), None));
            self
        }

        pub(crate) fn calls(&self) -> Vec<String> {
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
            for word in ["sbatch", "squeue", "sacct", "scancel"] {
                assert!(!command.starts_with(word), "the app ran {command}");
            }
            let mut last_first = self.answers.iter().rev();
            match last_first.find(|(needle, _)| command.contains(needle.as_str())) {
                Some((_, Some(result))) => Ok(result.clone()),
                Some((_, None)) => Err("ssh timed out".to_string()),
                None => panic!("no fake answer for {command}"),
            }
        }
    }

    /// The words a real shell makes of a command line. It prints them and runs none of them.
    #[cfg(unix)]
    pub(crate) fn shell_words(command: &str) -> Vec<String> {
        let printed = std::process::Command::new("/bin/sh")
            .args(["-c", &format!("printf '%s\\n' {command}")])
            .output()
            .expect("a shell");
        assert!(printed.status.success(), "{command}");
        let printed = String::from_utf8(printed.stdout).expect("UTF-8");
        printed.lines().map(str::to_string).collect()
    }

    const SCRIPT: &str = "#!/bin/bash\n#SBATCH --job-name=train-faketrain-train-1790000001\n\
                          #SBATCH --time=02:00:00\ntrue\n";
    const SHA: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

    #[test]
    fn every_parity_case_renders_the_committed_command() {
        let all = cases();
        let profile = profile();
        for case in all["cases"].as_array().unwrap() {
            let name = case["name"].as_str().unwrap();
            let request = case_request(case);
            let mut argv: Vec<String> =
                serde_json::from_value(case["app"]["argv"].clone()).unwrap();
            assert_eq!(
                training_argv(&profile, &request, None).unwrap(),
                argv,
                "{name}"
            );
            let command = quote_remote_argv(&argv);
            assert_eq!(training_command(&profile, &request, None).unwrap(), command);
            for word in &argv {
                assert!(command.contains(&shell_quote(word)), "{name}: {word}");
            }
            argv.extend([
                "--submit".into(),
                "--yes".into(),
                format!("--script-sha256={SHA}"),
            ]);
            assert_eq!(
                training_argv(&profile, &request, Some(SHA)).unwrap(),
                argv,
                "{name}"
            );
        }
        // Every optional path of the form is in at least one case.
        for name in ["resume_from", "plugin_python"] {
            let cases = all["cases"].as_array().unwrap();
            assert!(
                cases.iter().any(|case| case["paths"][name].is_string()),
                "{name}"
            );
        }
        assert_eq!(training_out(&profile).unwrap(), all["app"]["out"]);
        assert_eq!(NO_RUN_FOLDER, all["app"]["no_run_folder"]);
    }

    #[test]
    fn the_numbers_of_an_experiment_stay_the_ones_that_were_written() {
        // Without serde_json's float_roundtrip some of these come back with another last digit.
        let mut number = 0.123_456_789_012_345_67_f64;
        for _ in 0..500 {
            number = (number * 1_103.515_245 + 0.012_345).fract();
            let text = format!(r#"{{"train":{{"resume":false}},"x":{number}}}"#);
            let value = trained_experiment(&text, "").unwrap();
            assert_eq!(value["x"].as_f64(), Some(number), "{text}");
        }
        let text = r#"{"train":{"resume":false},"x":[2.0,2,1e-05]}"#;
        let value = trained_experiment(text, "").unwrap();
        assert_eq!(value["x"], json!([2.0, 2, 1e-05]));
        assert!(value.to_string().contains("[2.0,2,"), "{value}");
    }

    #[test]
    fn requests_the_command_cannot_carry_are_refused_with_what_to_do() {
        let mut profile = profile();
        let base = request("plain");
        let refused = |change: &dyn Fn(&mut TrainingRequest), needle: &str| {
            let mut request = base.clone();
            change(&mut request);
            let error = training_argv(&profile, &request, None).unwrap_err();
            assert!(error.contains(needle), "{needle:?} not in {error:?}");
            assert!(error.ends_with('.'), "{error}");
        };
        refused(&|r| r.run_id = "../train-1".into(), "not a training run id");
        refused(
            &|r| r.run_id = "train-1; rm -rf ~".into(),
            "not a training run id",
        );
        refused(&|r| r.experiment = "{".into(), "is not JSON");
        refused(
            &|r| r.experiment = "{\"eval\":{}}".into(),
            "no experiment with a train block",
        );
        refused(
            &|r| r.experiment = "[1]".into(),
            "no experiment with a train block",
        );
        refused(
            &|r| r.resume_from = "/data/ckpt-1.bin".into(),
            "do not agree",
        );
        refused(
            &|r| {
                r.experiment = format!(
                    r#"{{"train":{{"resume":false}},"note":"{}"}}"#,
                    "x".repeat(MAX_EXPERIMENT_BYTES)
                )
            },
            "more than the 65536 a command can carry",
        );
        refused(&|r| r.manifest = "model.yaml".into(), "not a manifest file");
        refused(
            &|r| r.config = "~/train.cfg".into(),
            "would not be expanded",
        );
        refused(&|r| r.config = "/data/../etc/x".into(), "'..'");
        refused(
            &|r| r.config = "/results/x.cfg".into(),
            "outside this server's data",
        );
        refused(&|r| r.train_root = "/data/a\nb".into(), "control character");
        refused(&|r| r.plugin_python = "python".into(), "not a full path");
        refused(&|r| r.options = vec!["novalue".into()], "not key=value");
        refused(
            &|r| r.options = vec!["a=1".into(), "a=2".into()],
            "given once",
        );
        refused(
            &|r| r.options = vec!["a=1\n--submit".into()],
            "not key=value",
        );
        refused(
            &|r| r.options = vec!["config_overrides=[]".into()],
            "as a config change",
        );
        for time in [
            "",
            "2 hours",
            "00:00:00",
            "UNLIMITED",
            "01:00:00 --export=ALL",
        ] {
            refused(&|r| r.time_limit = time.into(), "The time limit");
        }
        refused(&|r| r.gres = "gpu:1,license:1".into(), "The GPU request");
        refused(
            &|r| r.constraint = "a&b|c".into(),
            "The node feature constraint",
        );
        let error = training_argv(&profile, &base, Some("abc")).unwrap_err();
        assert!(error.contains("no job script you read"), "{error}");
        profile.results_root = "~/results".into();
        assert!(training_out(&profile)
            .unwrap_err()
            .contains("not an absolute path"));
        profile.results_root = "/results".into();
        profile.defaults.partition = None;
        let error = training_argv(&profile, &base, None).unwrap_err();
        assert!(error.contains("no default partition"), "{error}");
    }

    #[test]
    fn a_server_whose_folders_start_with_a_tilde_is_told_to_name_them_absolutely() {
        let mut profile = profile();
        profile.data_roots = vec!["~/data".into()];
        profile.code_roots = vec!["/configs".into()];
        let mut request = request("plain");
        for root in ["/home/someone/data/train", "~/data/train"] {
            request.train_root = root.into();
            let error = training_argv(&profile, &request, None).unwrap_err();
            assert!(
                error.contains(r#"folder "~/data" must be an absolute path too"#)
                    && error.contains("change it in the server's settings")
                    && !error.contains("Pick a path under"),
                "{error}"
            );
        }
        // Another problem of the path is still said as such.
        request.train_root = "/home/../data".into();
        let error = training_argv(&profile, &request, None).unwrap_err();
        assert!(error.contains("'..'"), "{error}");
    }

    #[test]
    fn a_request_of_another_shape_is_refused() {
        let mut value = serde_json::to_value(request("plain")).unwrap();
        value["ssh_target"] = "elsewhere".into();
        assert!(serde_json::from_value::<TrainingRequest>(value).is_err());
    }

    #[test]
    fn writing_runs_the_confirmed_command_and_shows_the_script_it_printed() {
        let (profile, request) = (profile(), request("plain"));
        let command = training_command(&profile, &request, None).unwrap();
        let printed = format!("Welcome\nexperiment exp-1\nnote: n\nwrote /x\n{SCRIPT}");
        let read = format!("Welcome\n{SHA}  /results/training/.slurm/x\n{SCRIPT}");
        let runner = Fake::default()
            .answer("experiment train", true, &printed, "")
            .answer("sha256sum", true, &read, "");
        let plan = write_training(&runner, &profile, &request, &command).unwrap();
        assert_eq!(
            (plan.script.as_str(), plan.script_sha256.as_str()),
            (SCRIPT, SHA)
        );
        assert_eq!(plan.job_name, "train-faketrain-train-1790000001");
        assert_eq!(plan.out, "/results/training");
        assert_eq!(
            plan.lines,
            ["Welcome", "experiment exp-1", "note: n", "wrote /x"]
        );
        let path = "/results/training/.slurm/train-1790000001.train.sbatch";
        let expected = format!("sha256sum -- {path} && head -c 1048577 -- {path}");
        assert_eq!(runner.calls(), [command.clone(), expected]);

        // A command that is no longer the confirmed one runs nothing.
        let runner = Fake::default();
        let error = write_training(&runner, &profile, &request, "true").unwrap_err();
        assert!(error.contains("changed after it was shown") && runner.calls().is_empty());

        // The file is not the script the command printed, or has no checksum.
        let other = read.replace("true\n", "false\n");
        let unsigned = read.replace(SHA, "sha256sum:");
        for (file, needle) in [
            (other.as_str(), "not the job script the command printed"),
            (unsigned.as_str(), "no checksum"),
        ] {
            let runner = Fake::default()
                .answer("experiment train", true, &printed, "")
                .answer("sha256sum", true, file, "");
            let error = write_training(&runner, &profile, &request, &command).unwrap_err();
            assert!(error.contains(needle), "{error}");
        }
    }

    #[test]
    fn a_refusal_of_the_cluster_is_shown_whole_and_an_old_coperceive_is_named() {
        let (profile, request) = (profile(), request("plain"));
        let command = training_command(&profile, &request, None).unwrap();
        for (stderr, needle) in [
            (
                "Welcome\nThe experiment cannot be trained (2 problems):\n  eval is set\n  fault \
                 is set\n",
                "did not write the job script: The experiment cannot be trained (2 problems): \
                 eval is set fault is set. When",
            ),
            (
                "Training has no time estimate.\n",
                "job script: Training has no time estimate. When",
            ),
            (
                "x: error: argument command: invalid choice: 'experiment'\n",
                "0.2.0 or later",
            ),
            ("", "stopped without a message"),
        ] {
            let runner = Fake::default().answer("experiment train", false, "", stderr);
            let error = write_training(&runner, &profile, &request, &command).unwrap_err();
            assert!(error.contains(needle), "{needle:?} not in {error:?}");
        }
        let runner = Fake::default().lost("experiment train");
        let error = write_training(&runner, &profile, &request, &command).unwrap_err();
        assert!(
            error.contains("connection to the cluster was lost")
                && error.contains("Nothing was submitted."),
            "{error}"
        );
    }

    #[test]
    fn submitting_returns_the_job_id_also_after_a_connection_that_was_lost() {
        let (profile, request) = (profile(), request("plain"));
        let command = training_command(&profile, &request, Some(SHA)).unwrap();
        assert!(command.ends_with(&format!(" --submit --yes --script-sha256={SHA}")));
        let submit = |runner: &Fake| submit_training(runner, &profile, &request, SHA, &command);
        let done = format!("{SCRIPT}job 4242\nwrote /x\n");
        let runner = Fake::default().answer("experiment train", true, &done, "");
        assert_eq!(submit(&runner).unwrap(), "4242");
        assert_eq!(runner.calls(), [command.clone()]);

        let error = submit(&Fake::default().lost("experiment train")).unwrap_err();
        assert!(
            error.contains("The training may be submitted. Note its run id, train-1790000001,")
                && error.contains("never submits the same run id twice"),
            "{error}"
        );
        // Tried again: the run id was used, by this very script or by another one.
        let used = |sha: &str| {
            let record = format!("Welcome\n{{\"job_id\":\"4242\",\"script_sha256\":\"{sha}\"}}");
            Fake::default()
                .answer(
                    "experiment train",
                    false,
                    "",
                    "Run x was submitted already (/x).\n",
                )
                .answer("submission.json", true, &record, "")
        };
        assert_eq!(submit(&used(SHA)).unwrap(), "4242");
        let error = submit(&used("b")).unwrap_err();
        assert!(error.contains("was submitted already"), "{error}");

        // Tried again after a submission that never reached its record: the refusal is shown.
        let open = "A submission of run x was started and has not finished (/x is there). Look \
                    with squeue.\n";
        let runner = Fake::default()
            .answer("experiment train", false, "", open)
            .answer("submission.json", false, "", "head: cannot open\n");
        let error = submit(&runner).unwrap_err();
        assert!(error.contains(open.trim_end()), "{error}");

        let after = "Job 4242 is submitted and will run, but its record was not written.\n";
        let runner = Fake::default().answer("experiment train", false, "job 4242\n", after);
        assert!(submit(&runner)
            .unwrap_err()
            .starts_with("Job 4242 was submitted, but"));
    }

    /// Every question about the job fails; the user's queue answers with `queue`.
    struct Scheduler {
        queue: Result<bool, String>,
        calls: Mutex<usize>,
    }

    impl RemoteRunner for Scheduler {
        fn run(
            &self,
            command: &str,
            _: Duration,
            _: Option<&str>,
        ) -> Result<CommandResult, String> {
            *self.calls.lock().unwrap() += 1;
            Ok(CommandResult {
                success: self.queue.clone()? && command.starts_with("squeue -h -u"),
                stdout: String::new(),
                stderr: "ssh: connection refused\n".to_string(),
            })
        }
    }

    /// The page stops following a job the scheduler has forgotten, and no other.
    #[test]
    fn a_lost_connection_is_not_a_job_the_scheduler_has_forgotten() {
        let state = |queue: Result<bool, String>| {
            let calls = Mutex::new(0);
            let runner = Scheduler { queue, calls };
            let name = "train-faketrain-train-1";
            let error = job_state(&runner, &profile(), "train-1", "4242", name).unwrap_err();
            let calls = *runner.calls.lock().unwrap();
            (error, calls)
        };
        let (error, calls) = state(Ok(true));
        assert!(error.contains("no record of job 4242"), "{error}");
        assert_eq!(calls, 5);
        for (queue, why) in [
            (Ok(false), "ssh: connection refused."),
            (Err("ssh timed out".to_string()), "ssh timed out."),
        ] {
            let (error, calls) = state(queue);
            assert!(error.starts_with(&format!("Could not read the job's state: {why}")), "{error}");
            assert!(!error.contains("no record of job"), "{error}");
            assert_eq!(calls, 3);
        }
    }

    pub(crate) fn checkpoint(name: &str) -> TrainingCheckpoint {
        TrainingCheckpoint {
            epoch: 2,
            name: name.to_string(),
            size_bytes: 20,
            modified_utc: "2026-01-02T03:04:05Z".to_string(),
            validation: Some(0.9),
        }
    }

    #[test]
    fn a_resume_is_the_same_training_from_the_checkpoint_as_a_new_run() {
        let profile = profile();
        let mut earlier = request("overrides_seed_staged_own_resources");
        let mut experiment: Value = serde_json::from_str(&earlier.experiment).unwrap();
        experiment["id"] = "exp-000000000000".into();
        earlier.experiment = experiment.to_string();
        let name = "ckpt-2.bin";
        let resumed = resume_request(&profile, &earlier, &checkpoint(name), 5, "train-9").unwrap();
        assert_eq!(
            resumed.resume_from,
            "/results/training/train-1790000002/ckpt-2.bin"
        );
        assert_eq!(
            (resumed.run_id.as_str(), &resumed.config),
            ("train-9", &earlier.config)
        );
        assert_eq!(resumed.options, earlier.options);
        let after: Value = serde_json::from_str(&resumed.experiment).unwrap();
        assert_eq!(
            after["train"],
            json!({"epochs": 5, "seed": 7, "resume": true})
        );
        let bound = json!({"file_name": name, "sha256": null, "md5": null, "size_bytes": 20});
        assert_eq!(after["checkpoint"], bound);
        assert_eq!(after["config"], experiment["config"]);
        assert!(after.get("id").is_none());
        // A resume can be resumed again.
        let again = resume_request(&profile, &resumed, &checkpoint(name), 6, "train-10").unwrap();
        assert_eq!(again.resume_from, "/results/training/train-9/ckpt-2.bin");

        let few = resume_request(&profile, &earlier, &checkpoint(name), 2, "train-9").unwrap_err();
        assert!(few.contains("give a larger number"), "{few}");
        for hostile in ["../../x", "a/b", "", "..", "x\n--submit"] {
            let error = resume_request(&profile, &earlier, &checkpoint(hostile), 5, "train-9");
            assert!(
                error
                    .unwrap_err()
                    .contains("not a file name the app accepts"),
                "{hostile:?}"
            );
        }
        // A name the shell would read is one quoted word.
        let odd = checkpoint("$(id) 'x'.bin");
        let resumed = resume_request(&profile, &earlier, &odd, 5, "train-9").unwrap();
        let command = training_command(&profile, &resumed, None).unwrap();
        let word = r"'--bind=resume_from=/results/training/train-1790000002/$(id) '\''x'\''.bin'";
        assert!(command.contains(word), "{command}");
    }

    #[test]
    fn the_checkpoint_list_is_read_and_a_strange_one_is_refused() {
        let (profile, request) = (profile(), request("plain"));
        let listed = |name: &str, best: &str| {
            json!({
                "format": "coperceive-training-checkpoints", "format_version": 1,
                "run_id": "train-1790000001", "metric": "score", "better": "higher",
                "checkpoints": [{"epoch": 1, "name": name, "size_bytes": 20,
                                 "modified_utc": "2026-01-02T03:04:05Z", "validation": null}],
                "best": best, "reason": "r"
            })
            .to_string()
        };
        let read = |success: bool, stdout: &str, stderr: &str| {
            let runner = Fake::default().answer("model checkpoints", success, stdout, stderr);
            let result = list_checkpoints(&runner, &profile, &request, "/results/training");
            assert!(runner.calls()[0].ends_with(
                "model checkpoints --manifest=/plugins/faketrain/model.yaml \
                 --out=/results/training --run-id=train-1790000001 --json"
            ));
            result
        };
        let good = format!("Welcome\n{}", listed("ckpt-1.bin", "ckpt-1.bin"));
        let listing = read(true, &good, "").unwrap().unwrap();
        assert_eq!(listing.checkpoints[0].validation, None);
        assert_eq!(listing.best.as_deref(), Some("ckpt-1.bin"));

        let missing = format!("/results/training/train-1790000001 {NO_RUN_FOLDER}. Check --out.\n");
        assert_eq!(read(false, "", &missing).unwrap(), None);
        let error = read(false, "", "The manifest cannot be read.\n").unwrap_err();
        assert!(error.contains("The manifest cannot be read."), "{error}");
        for strange in [
            listed("../x", "../x"),
            listed("a\u{1b}[2J", "a\u{1b}[2J"),
            listed("ckpt-1.bin", "ckpt-9.bin"),
            listed("ckpt-1.bin", "ckpt-1.bin").replace("train-1790000001", "train-2"),
            listed("ckpt-1.bin", "ckpt-1.bin").replace("version\":1", "version\":2"),
            "x".repeat(MAX_READ_BYTES + 1),
            "not json".to_string(),
        ] {
            let error = read(true, &strange, "").unwrap_err();
            assert!(error.contains("cannot be used"), "{error}");
        }
        // The server's settings may have changed since: a listing needs none of these.
        let mut later = profile.clone();
        later.data_roots.clear();
        later.code_roots = vec!["/elsewhere".into()];
        later.defaults.partition = None;
        assert!(training_argv(&later, &request, None).is_err());
        let runner = Fake::default().answer("model checkpoints", true, &good, "");
        let listing = list_checkpoints(&runner, &later, &request, "/results/training").unwrap();
        assert_eq!(listing.unwrap().best.as_deref(), Some("ckpt-1.bin"));
        for (run_id, manifest) in [
            ("train-1; id", request.manifest.as_str()),
            ("train-1", "x.py"),
        ] {
            let mut damaged = request.clone();
            (damaged.run_id, damaged.manifest) = (run_id.into(), manifest.into());
            let runner = Fake::default();
            assert!(list_checkpoints(&runner, &later, &damaged, "/results/training").is_err());
            assert!(runner.calls().is_empty());
        }

        let runner = Fake::default().lost("model checkpoints");
        let list = |out: &str| list_checkpoints(&runner, &profile, &request, out).unwrap_err();
        let error = list("/results/training");
        assert!(
            error.contains("The training itself is not affected"),
            "{error}"
        );
        // The profile's results folder is not the one the training went to: nothing is asked.
        let asked = runner.calls().len();
        let error = list("/old/training");
        assert!(error.contains("submitted into /old/training"), "{error}");
        assert_eq!(runner.calls().len(), asked);
    }
}
