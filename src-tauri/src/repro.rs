// SPDX-License-Identifier: Apache-2.0
//! Build a repro card by asking the bundled Python exporter.
//!
//! The desktop copies the small run files it can read (plan, environment,
//! pipeline report, perturbation, registration) into a local mirror of
//! `results_root`, then runs `coperceive repro export` as an argv list. The
//! predictions file is hashed on the server with one bounded `sha256sum`; the
//! bytes are not pulled to the laptop. A test launch can point
//! `COPERCEIVE_TEST_REPRO_DIR` at a local fixture instead of SSH.
//!
//! A built-in model run gets a capsule (repro card version 2) instead, and the capsule is
//! not built here: its exporter hashes the run's box files and the checkpoint and reads the
//! match files, which stay on the cluster. The app runs the cluster's own
//! `coperceive repro export --capsule ... --stdout` there, once, after the user confirmed the
//! exact command, and keeps the text it printed. There is no second capsule writer.

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde::Serialize;

use crate::hpc::{coperceive_argv, ServerProfile};
use crate::job_submit::load_saved_plan;
use crate::run_plan::RunPlan;
use crate::slurm_adapter::RemoteRunner;
use crate::ssh::{quote_remote_argv, shell_quote};
use crate::test_seams::test_env_active;

/// How long the cluster may take to build a capsule. The exporter reads the checkpoint once
/// to hash it, which for a file of several GB on a shared file system takes tens of seconds.
pub const CAPSULE_TIMEOUT: Duration = Duration::from_secs(120);
const READ_TIMEOUT: Duration = Duration::from_secs(15);
const HASH_TIMEOUT: Duration = Duration::from_secs(20);
const MAX_FILE_BYTES: usize = 256 * 1024;
/// Plan id the real-app e2e uses. Only honoured while the test seam is on.
pub const TEST_PLAN_ID: &str = "plan-1790000000-aabbccddeeff";

/// `COPERCEIVE_TEST_REPRO_DIR` when the app was launched by the e2e harness.
pub fn test_repro_dir() -> Option<PathBuf> {
    if !test_env_active() {
        return None;
    }
    let value = std::env::var("COPERCEIVE_TEST_REPRO_DIR").ok()?;
    let trimmed = value.trim();
    if trimmed.is_empty() {
        return None;
    }
    Some(PathBuf::from(trimmed))
}

/// Run `coperceive repro export` and parse the card from stdout.
pub fn card_from_profile(
    python: &Path,
    run_id: &str,
    profile: &Path,
    time_limit: Option<&str>,
    gpus: Option<&str>,
    memory: Option<&str>,
) -> Result<serde_json::Value, String> {
    let args = card_args(run_id, profile, time_limit, gpus, memory)?;
    let output = crate::platform::python_command(python)
        .args(&args)
        .output()
        .map_err(|error| format!("Could not start Python to build the repro card: {error}"))?;
    if !output.status.success() {
        let detail = String::from_utf8_lossy(&output.stderr);
        let line = detail
            .lines()
            .find(|line| !line.trim().is_empty())
            .unwrap_or("The repro card could not be built.");
        return Err(line.trim().to_string());
    }
    serde_json::from_slice(&output.stdout)
        .map_err(|error| format!("The repro card was not valid JSON: {error}"))
}

/// The arguments of the bundled `python -m coperceive repro export` for a version 1 card.
/// The time limit comes from the page as it does for a capsule (sacct's limit in Run history,
/// the walltime as typed in Job watch), so it is written the same way, by `card_time_limit`:
/// one run gets one card from either place.
fn card_args(
    run_id: &str,
    profile: &Path,
    time_limit: Option<&str>,
    gpus: Option<&str>,
    memory: Option<&str>,
) -> Result<Vec<String>, String> {
    if run_id.contains('/') || run_id.contains('\\') || run_id.contains('\0') || run_id.is_empty() {
        return Err("That run id is not a file name.".to_string());
    }
    let mut args = vec![
        "-m".to_string(),
        "coperceive".to_string(),
        "repro".to_string(),
        "export".to_string(),
        run_id.to_string(),
        "--profile".to_string(),
        profile.display().to_string(),
        "--stdout".to_string(),
    ];
    let time_limit = time_limit.and_then(card_time_limit);
    push_plain(&mut args, "--time-limit", time_limit.as_deref());
    push_plain(&mut args, "--gpus", gpus);
    push_plain(&mut args, "--memory", memory);
    Ok(args)
}

/// Copy the plan and the small run files into `dest` and return a profile whose
/// `results_root` is that local copy.
pub fn stage_remote_run(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    plan_id: &str,
    dest: &Path,
) -> Result<PathBuf, String> {
    let plan = load_saved_plan(runner, profile, plan_id)?;
    let results = dest.join("results");
    let plans = results.join("plans");
    let run = results.join("runs").join(plan_id);
    std::fs::create_dir_all(&plans)
        .map_err(|error| format!("Could not prepare the card: {error}"))?;
    std::fs::create_dir_all(&run)
        .map_err(|error| format!("Could not prepare the card: {error}"))?;
    let stored = plan.clone();
    // A built-in run's environment.json is beside its run.json, in <output_dir>/<plan id>/,
    // where coperceive model run (and the app's job) writes it; a custom pipeline's is in
    // <output_dir>/. The plan id was validated by load_saved_plan.
    let environment_dir = if stored.pipeline.source == "builtin" {
        format!("{}/{}", stored.output_dir.trim_end_matches('/'), stored.id)
    } else {
        stored.output_dir.clone()
    };
    if let Some(text) = read_capped(runner, &environment_dir, "environment.json") {
        write_child(&run, "environment.json", &text)?;
    }
    if let Some(text) = read_capped(runner, &stored.output_dir, "perturbation.json") {
        write_child(&run, "perturbation.json", &text)?;
    }
    if let Some(text) = read_capped(runner, &stored.output_dir, "metrics.json") {
        write_child(&run, "metrics.json", &text)?;
    }
    if let Some(hash) = remote_sha256(runner, &stored.output_dir, "predictions.jsonl") {
        write_child(&run, "predictions.sha256", &format!("{hash}\n"))?;
    }
    if let Some(text) = registration_text(runner, &stored) {
        write_child(&run, "coperceive-pipeline.json", &text)?;
    }
    let plan_path = plans.join(format!("{plan_id}.json"));
    let plan_bytes = serde_json::to_vec_pretty(&stored)
        .map_err(|error| format!("Could not store the plan for the card: {error}"))?;
    std::fs::write(&plan_path, plan_bytes)
        .map_err(|error| format!("Could not store the plan for the card: {error}"))?;
    let mut local = profile.clone();
    local.results_root = results.display().to_string();
    let profile_path = dest.join("profile.json");
    let profile_bytes = serde_json::to_vec_pretty(&local)
        .map_err(|error| format!("Could not store the profile for the card: {error}"))?;
    std::fs::write(&profile_path, profile_bytes)
        .map_err(|error| format!("Could not store the profile for the card: {error}"))?;
    Ok(profile_path)
}

/// What "Show capsule" does for one saved plan. Nothing has run on the cluster yet.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct CapsuleCommand {
    /// A built-in model run (`coperceive model run`): its capsule is built on the cluster.
    pub builtin: bool,
    /// The exact line sent over SSH, for the confirmation dialog. `None` for a custom
    /// pipeline: it writes no `run.json`, so it gets the version 1 card built on this computer.
    pub command: Option<String>,
}

/// A capsule as the cluster's exporter printed it. `text` is kept byte for byte, so a saved
/// capsule is the file `repro export --capsule --out` writes and its ids still match.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct CapsulePreview {
    pub text: String,
    pub schema_version: u64,
}

const CAPSULE_TOO_OLD: &str = "The cluster's coperceive cannot build a capsule for a run \
     submitted from the app: it has no `repro export --capsule --allow-no-job-spec`. Update \
     coperceive on the cluster (the profile's coperceive command) to 0.2.0 or later, then choose \
     Show capsule again.";

/// The argv of `coperceive repro export --capsule` for a built-in plan, run with the
/// profile's coperceive command as `model list --json` is. The scenes, the predictions root
/// and the checkpoint are the ones the run was given (`--scenes`, the plan's output folder and
/// its `--option checkpoint=`). This is the command for a run without a job spec (an earlier
/// app submitted it, or its plan could have none): `--allow-no-job-spec` lets the exporter
/// describe the run with `job` null ([`run_capsule_argv`] is the other case). `time_limit` comes from the page (sacct's limit in
/// Run history, the submitted walltime in Job watch); it is passed only when it is a Slurm
/// duration, and always in sacct's form (`card_time_limit`), so one run gets one capsule
/// from either place.
pub fn capsule_argv(
    profile: &ServerProfile,
    plan: &RunPlan,
    time_limit: Option<&str>,
) -> Result<Vec<String>, String> {
    if plan.pipeline.source != "builtin" {
        return Err(
            "Only a built-in model run has a capsule. A custom pipeline's run has a version 1 \
             repro card."
                .to_string(),
        );
    }
    let start = plan
        .argv
        .windows(2)
        .position(|pair| pair[0] == "model" && pair[1] == "run")
        .ok_or_else(|| "This saved built-in plan does not run coperceive model run.".to_string())?;
    let rest = &plan.argv[start + 2..];
    let scenes = rest
        .windows(2)
        .find(|pair| pair[0] == "--scenes")
        .map(|pair| pair[1].clone())
        .ok_or_else(|| {
            "This saved built-in plan names no --scenes, so its capsule has no scenes to read. \
             Rebuild the plan in New evaluation."
                .to_string()
        })?;
    let checkpoint = rest
        .windows(2)
        .find_map(|pair| match pair[0].as_str() {
            "--option" => pair[1].strip_prefix("checkpoint="),
            _ => None,
        })
        .map(str::to_string);
    let mut args: Vec<String> = ["repro", "export", plan.id.as_str(), "--capsule"]
        .map(str::to_string)
        .to_vec();
    let mut valued = vec![
        ("--root", scenes),
        ("--predictions", plan.output_dir.clone()),
    ];
    if let Some(path) = checkpoint {
        valued.push(("--checkpoint", path));
    }
    if let Some(limit) = time_limit.and_then(card_time_limit) {
        valued.push(("--time-limit", limit));
    }
    for (flag, value) in valued {
        if value.is_empty() || value.starts_with('-') || value.contains(['\n', '\r', '\0']) {
            return Err(format!(
                "The saved plan's value for {flag} ({value:?}) cannot be passed to the \
                 exporter. Rebuild the plan in New evaluation."
            ));
        }
        args.push(flag.to_string());
        args.push(value);
    }
    args.extend(["--allow-no-job-spec", "--stdout"].map(str::to_string));
    Ok(coperceive_argv(profile, &args))
}

/// `[D-]HH:MM:SS` and the shorter forms Slurm accepts; never `UNLIMITED` or a word. At most
/// 12 characters, so no number in it is large enough to overflow when counted in seconds.
fn is_slurm_duration(text: &str) -> bool {
    !text.is_empty()
        && text.len() <= 12
        && text
            .chars()
            .all(|ch| ch.is_ascii_digit() || ch == ':' || ch == '-')
        && text.starts_with(|ch: char| ch.is_ascii_digit())
}

/// The time limit as a repro card records it, a capsule or a version 1 card: `HH:MM:SS`, or
/// `D-HH:MM:SS` from one day on, the form sacct prints. The walltime typed in New evaluation
/// (`240`, `4:00:00`) and sacct's `04:00:00` are the same limit, so they give the same card
/// and the same id. `None` for anything that is not a Slurm duration, and for zero, which Slurm
/// reads as no limit.
pub(crate) fn card_time_limit(text: &str) -> Option<String> {
    let text = text.trim();
    if !is_slurm_duration(text) {
        return None;
    }
    let seconds = crate::run_plan::slurm_seconds(text).filter(|seconds| *seconds > 0)?;
    let (days, rest) = (seconds / 86_400, seconds % 86_400);
    let clock = format!(
        "{:02}:{:02}:{:02}",
        rest / 3600,
        rest % 3600 / 60,
        rest % 60
    );
    Some(if days > 0 {
        format!("{days}-{clock}")
    } else {
        clock
    })
}

/// [`capsule_argv`] for the run as it is on the cluster: a run whose job spec is there gets a
/// capsule that records its job, so neither `--allow-no-job-spec` nor a time limit is passed
/// (the exporter takes the limit from the spec). When the check cannot be made the flag
/// stays: it changes nothing for a run that has a job spec. A run with a repair never gets the
/// flag, because the exporter refuses it: without a job spec there is no command to show.
fn run_capsule_argv(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    plan: &RunPlan,
    time_limit: Option<&str>,
) -> Result<Vec<String>, String> {
    let found = runner.run(&crate::job_spec::has_spec_script(plan), READ_TIMEOUT, None);
    let says = |answer: &str| {
        found.as_ref().is_ok_and(|found| {
            found.success && found.stdout.lines().any(|line| line.trim() == answer)
        })
    };
    if plan.repair.is_some() && says("JOB_SPEC=0") {
        return Err(
            "This run has no capsule and none can be written: it was made with a repair, a \
             capsule takes the repair from the run's job spec, and the cluster has none for this \
             run. Keep the run's run.json and repair.json files as its record. For a capsule, \
             plan the run again in New experiment: the page says beside the job script when a \
             run has no job spec, and why."
                .to_string(),
        );
    }
    if plan.repair.is_none() && !says("JOB_SPEC=1") {
        return capsule_argv(profile, plan, time_limit);
    }
    let mut argv = capsule_argv(profile, plan, None)?;
    argv.retain(|word| word != "--allow-no-job-spec");
    Ok(argv)
}

/// Reads the saved plan and says what "Show capsule" will do, without running it.
pub fn capsule_command(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    plan_id: &str,
    time_limit: Option<&str>,
) -> Result<CapsuleCommand, String> {
    let plan = load_saved_plan(runner, profile, plan_id)?;
    if plan.pipeline.source != "builtin" {
        return Ok(CapsuleCommand {
            builtin: false,
            command: None,
        });
    }
    let argv = run_capsule_argv(runner, profile, &plan, time_limit)?;
    Ok(CapsuleCommand {
        builtin: true,
        command: Some(quote_remote_argv(&argv)),
    })
}

/// Runs the confirmed command on the cluster and returns the capsule it printed. The
/// command is built again from the saved plan and must be the one the user confirmed.
pub fn capsule_from_cluster(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    plan_id: &str,
    time_limit: Option<&str>,
    confirmed: &str,
) -> Result<CapsulePreview, String> {
    let plan = load_saved_plan(runner, profile, plan_id)?;
    let command = quote_remote_argv(&run_capsule_argv(runner, profile, &plan, time_limit)?);
    if command != confirmed {
        return Err(
            "The command that builds the capsule changed after it was shown (the saved plan or \
             the server profile was edited, or the run's job spec came or went). Nothing was run. Choose Show capsule again to see \
             the new command."
                .to_string(),
        );
    }
    let result = runner
        .run(&command, CAPSULE_TIMEOUT, None)
        .map_err(|error| capsule_run_failed(&error))?;
    if !result.success {
        if result.stderr.contains("unrecognized arguments")
            || result.stderr.contains("invalid choice: 'repro'")
        {
            return Err(CAPSULE_TOO_OLD.to_string());
        }
        // The last line: argparse and the exporter print their refusal last, after any text
        // the login shell printed on start.
        let line = result
            .stderr
            .lines()
            .map(str::trim)
            .rev()
            .find(|line| !line.is_empty())
            .unwrap_or("it stopped without a message");
        return Err(format!(
            "The cluster's coperceive did not build the capsule: {line}"
        ));
    }
    parse_capsule(&result.stdout)
}

/// Why the capsule command could not run. Only its time limit gets the advice for a large
/// checkpoint; any other failure (ssh could not start, for example) keeps its own words and
/// points to Test connection.
fn capsule_run_failed(error: &str) -> String {
    if error == crate::ssh::no_answer_within(CAPSULE_TIMEOUT) {
        return format!(
            "The cluster did not finish building the capsule within {} seconds. Hashing a large \
             checkpoint can take longer than that: run the same command in a short batch job \
             with --out capsule.json instead of --stdout; that file is the capsule.",
            CAPSULE_TIMEOUT.as_secs()
        );
    }
    format!(
        "Could not build the capsule on the cluster: {}. Run Test connection for this server, \
         then choose Show capsule again.",
        error.trim_end_matches('.')
    )
}

/// The capsule in `stdout`, which must be one repro card of version 2 and nothing else.
pub fn parse_capsule(stdout: &str) -> Result<CapsulePreview, String> {
    let not_a_capsule = |why: &str| {
        format!(
            "The cluster's command printed something that is not a capsule ({why}). If your \
             login shell prints text when it starts, remove that from its start-up files; \
             otherwise update coperceive on the cluster to the app's version. Then choose Show \
             capsule again."
        )
    };
    let value: serde_json::Value =
        serde_json::from_str(stdout).map_err(|error| not_a_capsule(&error.to_string()))?;
    if value.get("schema").and_then(|schema| schema.as_str()) != Some("coperceive-repro-card") {
        return Err(not_a_capsule("it is not a repro card"));
    }
    match value
        .get("schema_version")
        .and_then(|version| version.as_u64())
    {
        Some(2) => Ok(CapsulePreview {
            text: stdout.to_string(),
            schema_version: 2,
        }),
        Some(version) => Err(not_a_capsule(&format!("it is a card of version {version}"))),
        None => Err(not_a_capsule("it has no version")),
    }
}

/// A capsule file on this computer that the app's own coperceive checked, and what a rerun
/// of its job in the app needs (`experiment_plan::rerun_capsule`).
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct CapsuleImport {
    pub path: String,
    /// The file's text, for the plain-language summary.
    pub text: String,
    pub rerun: crate::experiment_plan::RerunCapsule,
}

/// Reads the capsule at `path` (an absolute path, at most
/// `experiment_plan::CAPSULE_FILE_LIMIT` bytes of UTF-8 JSON of a repro card version 2) and
/// runs the app's bundled `python -m coperceive repro check <path>` on it, the card check
/// `coperceive repro rerun` runs first: schema, cross-field rules, ids and the leak scan.
/// Refused with the checker's problem (the last line it prints), and when the file changed
/// while it was checked. Runs nothing on a server.
pub fn read_checked_capsule(
    python: &Path,
    path: &Path,
) -> Result<(String, serde_json::Value), String> {
    let text = read_capsule_text(path)?;
    let card = capsule_document(&text)?;
    let output = crate::platform::python_command(python)
        .args(["-m", "coperceive", "repro", "check"])
        .arg(path)
        .output()
        .map_err(|error| {
            format!("Could not start the app's coperceive to check the capsule: {error}")
        })?;
    if !output.status.success() {
        let detail = String::from_utf8_lossy(&output.stderr);
        let line = detail
            .lines()
            .map(str::trim)
            .rev()
            .find(|line| !line.is_empty())
            .unwrap_or("the check stopped without a message");
        return Err(format!(
            "The capsule does not pass its check: {}. Export it again with coperceive repro \
             export --capsule instead of editing it.",
            line.trim_end_matches('.')
        ));
    }
    // The checker read the file by its path: the text the app uses must be the one checked.
    if read_capsule_text(path)? != text {
        return Err(
            "The capsule file changed while it was being checked. Choose it again once \
             nothing writes to it."
                .to_string(),
        );
    }
    Ok((text, card))
}

fn read_capsule_text(path: &Path) -> Result<String, String> {
    if !path.is_absolute() {
        return Err("Choose the capsule file with Choose capsule.".to_string());
    }
    let shown = path.display();
    let size = std::fs::metadata(path)
        .map_err(|error| format!("Could not read the capsule {shown}: {error}."))?
        .len();
    if size > crate::experiment_plan::CAPSULE_FILE_LIMIT {
        return Err(format!(
            "{shown} is larger than {} MiB, which no capsule is. Choose the capsule file.",
            crate::experiment_plan::CAPSULE_FILE_LIMIT >> 20
        ));
    }
    std::fs::read_to_string(path).map_err(|error| {
        format!("Could not read the capsule {shown}: {error}. A capsule is UTF-8 text.")
    })
}

/// The document of a capsule file: JSON of one repro card of version 2.
pub fn capsule_document(text: &str) -> Result<serde_json::Value, String> {
    let value: serde_json::Value = serde_json::from_str(text).map_err(|error| {
        format!(
            "The file is not JSON ({error}), so it is not a capsule. Choose the file Show \
             capsule saved or coperceive repro export --capsule wrote."
        )
    })?;
    if value.get("schema").and_then(|schema| schema.as_str()) != Some("coperceive-repro-card") {
        return Err(
            "The file is not a repro card, so it is not a capsule. Choose the file Show capsule \
             saved or coperceive repro export --capsule wrote."
                .to_string(),
        );
    }
    match value
        .get("schema_version")
        .and_then(|version| version.as_u64())
    {
        Some(2) => Ok(value),
        Some(1) => Err(
            "The file is a repro card of version 1, which describes a run but records no job \
             to run again. Open a capsule (version 2) instead."
                .to_string(),
        ),
        _ => Err(
            "The file is a repro card of a version this app does not read. Update the app, \
             or export the capsule again with this app's coperceive."
                .to_string(),
        ),
    }
}

fn push_plain(args: &mut Vec<String>, flag: &str, value: Option<&str>) {
    let Some(text) = value.map(str::trim).filter(|text| !text.is_empty()) else {
        return;
    };
    if text.contains('\n') || text.contains('\0') {
        return;
    }
    args.push(flag.to_string());
    args.push(text.to_string());
}

fn write_child(dir: &Path, name: &str, text: &str) -> Result<(), String> {
    std::fs::write(dir.join(name), text)
        .map_err(|error| format!("Could not store {name} for the card: {error}"))
}

fn remote_file(output_dir: &str, name: &str) -> Option<String> {
    if name.contains('/')
        || name.contains('\0')
        || output_dir.contains('\n')
        || output_dir.contains('\0')
    {
        return None;
    }
    Some(format!("{}/{}", output_dir.trim_end_matches('/'), name))
}

fn read_capped(runner: &dyn RemoteRunner, output_dir: &str, name: &str) -> Option<String> {
    let path = remote_file(output_dir, name)?;
    let command = format!(
        "sh -c 'head -c {MAX_FILE_BYTES} -- \"$1\"' sh {}",
        shell_quote(&path)
    );
    let result = runner.run(&command, READ_TIMEOUT, None).ok()?;
    if !result.success || result.stdout.trim().is_empty() {
        return None;
    }
    Some(result.stdout)
}

fn remote_sha256(runner: &dyn RemoteRunner, output_dir: &str, name: &str) -> Option<String> {
    let path = remote_file(output_dir, name)?;
    let command = format!("sha256sum -- {}", shell_quote(&path));
    let result = runner.run(&command, HASH_TIMEOUT, None).ok()?;
    if !result.success {
        return None;
    }
    let hex = result.stdout.split_whitespace().next().unwrap_or("");
    if hex.len() == 64 && hex.chars().all(|ch| ch.is_ascii_hexdigit()) {
        Some(hex.to_ascii_lowercase())
    } else {
        None
    }
}

fn registration_text(runner: &dyn RemoteRunner, plan: &RunPlan) -> Option<String> {
    let script = plan
        .argv
        .iter()
        .find(|item| item.ends_with(".py") || item.ends_with(".sh"))?;
    let parent = script.rsplit_once('/').map(|(dir, _)| dir).unwrap_or("");
    if parent.is_empty() {
        return None;
    }
    let path = format!("{parent}/coperceive-pipeline.json");
    let command = format!(
        "sh -c 'head -c {MAX_FILE_BYTES} -- \"$1\"' sh {}",
        shell_quote(&path)
    );
    let result = runner.run(&command, READ_TIMEOUT, None).ok()?;
    if !result.success || result.stdout.trim().is_empty() {
        return None;
    }
    Some(result.stdout)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::hpc::{EnvironmentKind, EnvironmentSetup};
    use crate::ssh::CommandResult;
    use std::sync::Mutex;

    fn profile() -> ServerProfile {
        ServerProfile {
            name: "Fixture".into(),
            ssh_alias: Some("fixture".into()),
            host: None,
            user: None,
            data_roots: vec!["/data/scenes".into()],
            scratch_template: "/scratch/$USER/$SLURM_JOB_ID".into(),
            results_root: "/data/results".into(),
            code_roots: vec!["/data/code".into()],
            scheduler: crate::hpc::SchedulerKind::Slurm,
            defaults: crate::hpc::JobDefaults::default(),
            environment: EnvironmentSetup {
                kind: EnvironmentKind::None,
                ..EnvironmentSetup::default()
            },
            notes: None,
        }
    }

    struct FakeRunner {
        calls: Mutex<Vec<String>>,
        /// A built-in plan: `model run` writes environment.json beside run.json, in
        /// `<output_dir>/<plan id>/`, and only there.
        builtin: bool,
    }

    impl FakeRunner {
        fn new() -> Self {
            Self {
                calls: Mutex::new(Vec::new()),
                builtin: false,
            }
        }
    }

    impl RemoteRunner for FakeRunner {
        fn run(
            &self,
            remote_cmd: &str,
            _: Duration,
            _: Option<&str>,
        ) -> Result<CommandResult, String> {
            self.calls.lock().unwrap().push(remote_cmd.to_string());
            if remote_cmd.contains("plans/") {
                let mut plan = serde_json::json!({
                    "schema": "coperceive-run-plan-1",
                    "id": TEST_PLAN_ID,
                    "created_unix": 1,
                    "profile_id": "fixture",
                    "profile_name": "Fixture",
                    "pipeline": {"id": "synthetic", "name": "synthetic", "source": "custom"},
                    "argv": ["python3", "/data/code/pipelines/run.py", "--checkpoint", "/data/scenes/model.pt"],
                    "environment": {"kind": "none"},
                    "checkpoint": {"path": "/data/scenes/model.pt", "sha256": "ab".repeat(32), "kind": "file"},
                    "split": {"path": "", "kind": ""},
                    "output_dir": "/data/results/runs/plan-1790000000-aabbccddeeff",
                    "scratch_dir": "/scratch/$USER/$SLURM_JOB_ID",
                    "checks": [],
                    "contract_check_script": "",
                    "nothing_submitted": true
                });
                if self.builtin {
                    plan["pipeline"]["source"] = serde_json::json!("builtin");
                }
                return Ok(CommandResult {
                    success: true,
                    stdout: plan.to_string(),
                    stderr: String::new(),
                });
            }
            let run_dir_file = format!(
                "/data/results/runs/{TEST_PLAN_ID}/{TEST_PLAN_ID}/environment.json"
            );
            if remote_cmd.contains("environment.json")
                && remote_cmd.contains(&run_dir_file) == self.builtin
            {
                return Ok(CommandResult {
                    success: true,
                    stdout: "{\"schema\":\"coperceive-environment\",\"schema_version\":1}\n".into(),
                    stderr: String::new(),
                });
            }
            if remote_cmd.contains("sha256sum") {
                return Ok(CommandResult {
                    success: true,
                    stdout: format!("{}  predictions.jsonl\n", "cd".repeat(32)),
                    stderr: String::new(),
                });
            }
            Ok(CommandResult {
                success: false,
                stdout: String::new(),
                stderr: "missing".into(),
            })
        }
    }

    #[test]
    fn stage_remote_run_copies_small_files_and_not_the_prediction_bytes() {
        let runner = FakeRunner::new();
        let dest =
            std::env::temp_dir().join(format!("coperceive-repro-stage-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dest);
        let profile_path =
            stage_remote_run(&runner, &profile(), TEST_PLAN_ID, &dest).expect("stage");
        let environment = dest
            .join("results")
            .join("runs")
            .join(TEST_PLAN_ID)
            .join("environment.json");
        assert!(environment.is_file());
        let hash = std::fs::read_to_string(
            dest.join("results")
                .join("runs")
                .join(TEST_PLAN_ID)
                .join("predictions.sha256"),
        )
        .unwrap();
        assert_eq!(hash.trim(), "cd".repeat(32));
        assert!(!dest
            .join("results")
            .join("runs")
            .join(TEST_PLAN_ID)
            .join("predictions.jsonl")
            .exists());
        let stored: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(profile_path).unwrap()).unwrap();
        assert_eq!(
            stored["results_root"],
            dest.join("results").display().to_string()
        );
        let calls = runner.calls.lock().unwrap().clone();
        assert!(calls.iter().any(|call| call.contains("sha256sum")));
        assert!(calls
            .iter()
            .all(|call| !call.contains("predictions.jsonl\n{")));
        let _ = std::fs::remove_dir_all(&dest);
    }

    #[test]
    fn a_builtin_runs_environment_json_is_read_from_its_run_directory() {
        // coperceive model run (and the app's job) writes it beside run.json, in
        // <output_dir>/<plan id>/; a custom pipeline in <output_dir>/.
        let runner = FakeRunner { builtin: true, ..FakeRunner::new() };
        let dest = std::env::temp_dir()
            .join(format!("coperceive-repro-builtin-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dest);
        stage_remote_run(&runner, &profile(), TEST_PLAN_ID, &dest).expect("stage");
        let environment = dest.join("results").join("runs").join(TEST_PLAN_ID).join("environment.json");
        assert!(environment.is_file(), "{:?}", runner.calls.lock().unwrap());
        let _ = std::fs::remove_dir_all(&dest);
    }

    // -- the capsule of a built-in run ------------------------------------------------------

    fn vectors() -> Vec<serde_json::Value> {
        let path = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../tests/fixtures/capsule_command/cases.json");
        let text = std::fs::read_to_string(&path).expect("capsule command vectors");
        let parsed: serde_json::Value = serde_json::from_str(&text).expect("vectors JSON");
        parsed["cases"].as_array().expect("cases").clone()
    }

    fn strings(value: &serde_json::Value) -> Vec<String> {
        value
            .as_array()
            .expect("a list")
            .iter()
            .map(|item| item.as_str().expect("text").to_string())
            .collect()
    }

    /// The saved plan and the profile of one vector case.
    fn case_plan(case: &serde_json::Value) -> (ServerProfile, RunPlan) {
        let mut profile = profile();
        profile.environment.coperceive_command = strings(&case["coperceive_command"]);
        let mut argv = strings(&case["coperceive_command"]);
        argv.extend(strings(&case["run_line"]));
        let plan = serde_json::json!({
            "schema": "coperceive-run-plan-1",
            "id": case["plan_id"],
            "created_unix": 1,
            "profile_id": "fixture",
            "profile_name": "Fixture",
            "pipeline": {"id": "fake", "name": "fake", "source": "builtin"},
            "argv": argv,
            "environment": {"kind": "none"},
            "checkpoint": {"path": "", "kind": ""},
            "split": {"path": "", "kind": ""},
            "output_dir": case["output_dir"],
            "scratch_dir": "/scratch/$USER/$SLURM_JOB_ID",
            "checks": [],
            "contract_check_script": "",
            "nothing_submitted": true
        });
        (profile, serde_json::from_value(plan).expect("plan"))
    }

    #[test]
    fn the_capsule_command_is_the_one_in_the_shared_vectors() {
        let cases = vectors();
        assert_eq!(cases.len(), 3);
        for case in &cases {
            let (profile, plan) = case_plan(case);
            let argv = capsule_argv(&profile, &plan, case["time_limit"].as_str()).expect("argv");
            assert_eq!(argv, strings(&case["expect"]["argv"]), "{}", case["name"]);
            assert_eq!(
                quote_remote_argv(&argv),
                case["expect"]["line"].as_str().unwrap(),
                "{}",
                case["name"]
            );
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_shell_gets_back_every_word_of_the_capsule_command() {
        for case in &vectors() {
            let (mut profile, plan) = case_plan(case);
            profile.environment.coperceive_command = vec!["printf".into(), "%s\\n".into()];
            let argv = capsule_argv(&profile, &plan, case["time_limit"].as_str()).expect("argv");
            let output = std::process::Command::new("sh")
                .arg("-c")
                .arg(quote_remote_argv(&argv))
                .output()
                .expect("sh");
            let words: Vec<String> = String::from_utf8(output.stdout)
                .unwrap()
                .lines()
                .map(str::to_string)
                .collect();
            assert_eq!(words, argv[2..].to_vec(), "{}", case["name"]);
        }
    }

    #[test]
    fn a_value_a_flag_would_swallow_or_a_line_break_is_refused() {
        let case = &vectors()[0];
        for bad in ["-x", "/data/a\nb", ""] {
            let (profile, mut plan) = case_plan(case);
            let at = plan
                .argv
                .iter()
                .position(|item| item == "--scenes")
                .unwrap();
            plan.argv[at + 1] = bad.to_string();
            let error = capsule_argv(&profile, &plan, None).unwrap_err();
            assert!(
                error.contains("--root") && error.contains("Rebuild the plan"),
                "{error}"
            );
        }
        let (profile, mut plan) = case_plan(case);
        plan.pipeline.source = "custom".into();
        assert!(capsule_argv(&profile, &plan, None)
            .unwrap_err()
            .contains("version 1"));
    }

    /// Answers the plan read with a vector case's plan and the capsule command with `answer`,
    /// or with `error` when the command could not run (as the SSH runner reports it).
    struct CapsuleRunner {
        plan: String,
        answer: CommandResult,
        error: Option<String>,
        calls: Mutex<Vec<String>>,
    }

    impl CapsuleRunner {
        fn new(plan: &RunPlan, success: bool, stdout: &str, stderr: &str) -> Self {
            Self {
                plan: serde_json::to_string(plan).unwrap(),
                answer: CommandResult {
                    success,
                    stdout: stdout.to_string(),
                    stderr: stderr.to_string(),
                },
                error: None,
                calls: Mutex::new(Vec::new()),
            }
        }

        fn exports(&self) -> usize {
            let calls = self.calls.lock().unwrap();
            calls
                .iter()
                .filter(|call| call.contains(" repro export "))
                .count()
        }
    }

    impl RemoteRunner for CapsuleRunner {
        fn run(
            &self,
            command: &str,
            _: Duration,
            _: Option<&str>,
        ) -> Result<CommandResult, String> {
            self.calls.lock().unwrap().push(command.to_string());
            if command.contains("/plans/") {
                return Ok(CommandResult {
                    success: true,
                    stdout: self.plan.clone(),
                    stderr: String::new(),
                });
            }
            if let Some(error) = &self.error {
                return Err(error.clone());
            }
            Ok(self.answer.clone())
        }
    }

    /// A capsule as the exporter prints it: sorted keys, indented, one final line feed.
    const CAPSULE_TEXT: &str = "{\n  \"id\": \"card-0123456789ab\",\n  \"results\": {\n    \
        \"summary\": {\n      \"scenes_evaluated\": 2\n    }\n  },\n  \"run\": {\n    \"code\": \
        {\n      \"plugin_commit\": \"0123456789abcdef0123456789abcdef01234567\"\n    }\n  },\n  \
        \"schema\": \"coperceive-repro-card\",\n  \"schema_version\": 2\n}\n";

    #[test]
    fn a_builtin_run_gets_its_capsule_from_its_own_run_folder_once_confirmed() {
        // This checks the round trip only: the command shown, run once, its text kept. That
        // the exporter gives an app run its scores and commit is checked in Python, on the
        // folder an app job leaves (tests/test_repro_capsule_export.py).
        let case = &vectors()[0];
        let (profile, plan) = case_plan(case);
        let runner = CapsuleRunner::new(&plan, true, CAPSULE_TEXT, "");
        let id = plan.id.as_str();
        let shown = capsule_command(&runner, &profile, id, Some("01:00:00")).expect("command");
        assert!(shown.builtin);
        let command = shown.command.expect("a command for a built-in run");
        assert_eq!(command, case["expect"]["line"].as_str().unwrap());
        assert_eq!(runner.exports(), 0, "showing the command runs nothing");

        let preview =
            capsule_from_cluster(&runner, &profile, id, Some("01:00:00"), &command).expect("ok");
        assert_eq!(preview.text, CAPSULE_TEXT, "kept byte for byte");
        assert_eq!(preview.schema_version, 2);
        assert_eq!(runner.exports(), 1);
        let last = runner.calls.lock().unwrap().last().cloned().unwrap();
        assert!(
            last.contains(&format!("--predictions {}", plan.output_dir)),
            "{last}"
        );

        let edited = format!("{command} --force");
        let error =
            capsule_from_cluster(&runner, &profile, id, Some("01:00:00"), &edited).unwrap_err();
        assert!(error.contains("changed after it was shown") && error.contains("Nothing was run"));
        assert_eq!(
            runner.exports(),
            1,
            "a command that is not the one shown never runs"
        );
    }

    /// A run whose job spec is on the cluster gets the command without the flag that allows a
    /// missing one, and without a time limit (the job records it). A spec that appears between
    /// the two steps makes the confirmed command another one, and nothing runs.
    #[test]
    fn a_run_with_its_job_spec_gets_a_command_that_records_the_job() {
        let case = &vectors()[0];
        let (profile, plan) = case_plan(case);
        let (id, limit) = (plan.id.as_str(), Some("01:00:00"));
        let old_line = case["expect"]["line"].as_str().unwrap();
        let answer = format!("Welcome\nJOB_SPEC=1\n{CAPSULE_TEXT}");
        let runner = CapsuleRunner::new(&plan, true, &answer, "");
        let line = capsule_command(&runner, &profile, id, limit).unwrap().command.unwrap();
        let expected = quote_remote_argv(
            &capsule_argv(&profile, &plan, None)
                .unwrap()
                .into_iter()
                .filter(|word| word != "--allow-no-job-spec")
                .collect::<Vec<_>>(),
        );
        assert_eq!(line, expected);
        assert!(!line.contains("--allow-no-job-spec") && !line.contains("--time-limit"), "{line}");
        assert_eq!(runner.exports(), 0, "showing the command runs nothing");
        let asked = runner.calls.lock().unwrap().last().cloned().unwrap();
        assert!(
            asked.ends_with(&format!(" sh {}/.slurm/{id}.job.json", plan.output_dir)),
            "one read-only check, of the file the exporter reads: {asked}"
        );
        let error = capsule_from_cluster(&runner, &profile, id, limit, old_line).unwrap_err();
        assert!(error.contains("job spec came or went"), "{error}");
        assert_eq!(runner.exports(), 0);
        // It was the command shown: it runs once (this runner's answer is no capsule).
        assert!(capsule_from_cluster(&runner, &profile, id, limit, &line).is_err());
        assert_eq!(runner.exports(), 1);
    }

    /// The exporter refuses a repaired run without its job spec, so no command is shown and
    /// none runs; with the spec, or when the check gives no answer, the command asks for a
    /// capsule with its job.
    #[test]
    fn a_repaired_run_without_its_job_spec_is_refused_before_a_command_is_shown() {
        let (profile, mut plan) = case_plan(&vectors()[0]);
        let (id, limit) = (plan.id.clone(), Some("01:00:00"));
        let without = CapsuleRunner::new(&plan, true, "JOB_SPEC=0\n", "");
        let allowed = capsule_command(&without, &profile, &id, limit).unwrap().command.unwrap();
        assert!(allowed.contains("--allow-no-job-spec"), "no repair: as before: {allowed}");

        plan.repair = Some(crate::run_plan::RepairChoice {
            name: "grid".to_string(),
            options: Vec::new(),
        });
        let without = CapsuleRunner::new(&plan, true, "JOB_SPEC=0\n", "");
        for error in [
            capsule_command(&without, &profile, &id, limit).unwrap_err(),
            capsule_from_cluster(&without, &profile, &id, limit, &allowed).unwrap_err(),
        ] {
            assert!(error.contains("made with a repair") && !error.contains("--"), "{error}");
            assert!(error.contains("Keep the run's run.json and repair.json files"), "{error}");
        }
        assert_eq!(without.exports(), 0);

        for (success, stdout) in [(true, "JOB_SPEC=1\n"), (false, "")] {
            let runner = CapsuleRunner::new(&plan, success, stdout, "");
            let line = capsule_command(&runner, &profile, &id, limit).unwrap().command.unwrap();
            assert!(line.contains(" --capsule ") && line.ends_with(" --stdout"), "{line}");
            assert!(!line.contains("--allow-no-job-spec") && !line.contains("--time-limit"), "{line}");
        }
    }

    #[test]
    fn a_custom_pipeline_gets_no_cluster_command() {
        let case = &vectors()[0];
        let (profile, mut plan) = case_plan(case);
        plan.pipeline.source = "custom".into();
        let runner = CapsuleRunner::new(&plan, true, CAPSULE_TEXT, "");
        let shown = capsule_command(&runner, &profile, &plan.id, None).expect("command");
        assert_eq!(
            shown,
            CapsuleCommand {
                builtin: false,
                command: None
            }
        );
        assert_eq!(runner.exports(), 0);
    }

    #[test]
    fn a_refusal_an_old_cluster_and_a_version_1_answer_are_explained() {
        let case = &vectors()[0];
        let (profile, plan) = case_plan(case);
        let line = case["expect"]["line"].as_str().unwrap();
        let limit = Some("01:00:00");
        let old = "coperceive: error: unrecognized arguments: --allow-no-job-spec";
        let runner = CapsuleRunner::new(&plan, false, "", old);
        let error = capsule_from_cluster(&runner, &profile, &plan.id, limit, line).unwrap_err();
        assert!(error.contains("Update coperceive on the cluster") && error.contains("0.2.0"));

        // A line the login shell printed comes first; the exporter's refusal is the last line.
        let refused = "Welcome\n\nThe checkpoint the run loaded is not at /x. Pass --checkpoint.\n";
        let runner = CapsuleRunner::new(&plan, false, "", refused);
        let error = capsule_from_cluster(&runner, &profile, &plan.id, limit, line).unwrap_err();
        assert_eq!(
            error,
            "The cluster's coperceive did not build the capsule: The checkpoint the run loaded \
             is not at /x. Pass --checkpoint."
        );

        let version_1 = "{\"schema\": \"coperceive-repro-card\", \"schema_version\": 1}\n";
        let runner = CapsuleRunner::new(&plan, true, version_1, "");
        let error = capsule_from_cluster(&runner, &profile, &plan.id, limit, line).unwrap_err();
        assert!(error.contains("a card of version 1"), "{error}");
        let answers = [
            ("Welcome\n{}", "expected value"),
            ("{}", "not a repro card"),
        ];
        for (stdout, why) in answers {
            let error = parse_capsule(stdout).unwrap_err();
            assert!(error.contains(why), "{stdout}: {error}");
            // Text before the JSON may be the login shell's, not an old coperceive.
            assert!(error.contains("login shell prints text"), "{error}");
        }
    }

    #[test]
    fn run_history_and_job_watch_give_one_run_the_same_time_limit() {
        // Run history passes sacct's limit, Job watch the walltime as it was typed.
        let case = &vectors()[0];
        let (profile, plan) = case_plan(case);
        let from_sacct = capsule_argv(&profile, &plan, Some("04:00:00")).expect("argv");
        for typed in ["240", "4:00:00", " 04:00:00 ", "0-4", "240:00"] {
            let argv = capsule_argv(&profile, &plan, Some(typed)).expect("argv");
            assert_eq!(argv, from_sacct, "{typed}");
        }
        let at = from_sacct
            .iter()
            .position(|word| word == "--time-limit")
            .unwrap();
        assert_eq!(from_sacct[at + 1], "04:00:00");
        for (given, recorded) in [
            ("30:00", Some("00:30:00")),
            ("1-12", Some("1-12:00:00")),
            ("48:00:00", Some("2-00:00:00")),
            ("1-12:00:00", Some("1-12:00:00")),
            ("0", None),
            ("00:00:00", None),
            ("UNLIMITED", None),
        ] {
            assert_eq!(card_time_limit(given).as_deref(), recorded, "{given}");
        }
    }

    #[test]
    fn only_the_time_limit_gets_the_advice_for_a_large_checkpoint() {
        let case = &vectors()[0];
        let (profile, plan) = case_plan(case);
        let line = case["expect"]["line"].as_str().unwrap();
        let limit = Some("01:00:00");
        let failing = |error: String| CapsuleRunner {
            error: Some(error),
            ..CapsuleRunner::new(&plan, true, "", "")
        };

        let runner = failing(crate::ssh::no_answer_within(CAPSULE_TIMEOUT));
        let error = capsule_from_cluster(&runner, &profile, &plan.id, limit, line).unwrap_err();
        assert_eq!(
            error,
            "The cluster did not finish building the capsule within 120 seconds. Hashing a \
             large checkpoint can take longer than that: run the same command in a short batch \
             job with --out capsule.json instead of --stdout; that file is the capsule."
        );
        assert_eq!(runner.exports(), 1);

        // Any other failure keeps its own words and says what to do, without the advice.
        let other = "No such file or directory (os error 2)";
        let runner = failing(other.to_string());
        let error = capsule_from_cluster(&runner, &profile, &plan.id, limit, line).unwrap_err();
        assert_eq!(
            error,
            format!(
                "Could not build the capsule on the cluster: {other}. Run Test connection for \
                 this server, then choose Show capsule again."
            )
        );
        assert!(!error.contains("batch job"), "{error}");
    }

    #[cfg(unix)]
    #[test]
    fn the_ssh_runner_reports_its_time_limit_in_the_words_the_capsule_checks() {
        let limit = Duration::from_millis(150);
        let error = crate::ssh::run_local_command("sleep", &["30".to_string()], limit, None)
            .expect_err("must time out")
            .to_string();
        assert_eq!(error, crate::ssh::no_answer_within(limit));
    }

    #[test]
    fn job_watch_and_run_history_give_a_custom_run_the_same_card() {
        // A custom pipeline's version 1 card is built on this computer. Run history passes
        // sacct's limit, Job watch the walltime as it was typed: the exporter gets one value.
        fn args(limit: &str) -> Vec<String> {
            let profile = Path::new("/data/cards/profile.json");
            card_args(TEST_PLAN_ID, profile, Some(limit), None, None).expect("card args")
        }
        let from_sacct = args("04:00:00");
        for typed in ["240", "4:00:00", " 04:00:00 ", "0-4", "240:00"] {
            assert_eq!(args(typed), from_sacct, "{typed}");
        }
        let at = from_sacct
            .iter()
            .position(|word| word == "--time-limit")
            .unwrap();
        assert_eq!(from_sacct[at + 1], "04:00:00");
        // What the capsule leaves out, the card leaves out too.
        for dropped in ["0", "UNLIMITED", "Partition_Limit"] {
            let words = args(dropped);
            assert!(
                !words.iter().any(|word| word == "--time-limit"),
                "{dropped}: {words:?}"
            );
        }
    }

    #[test]
    fn only_a_slurm_duration_is_passed_as_the_time_limit() {
        for good in ["01:00:00", "1-12:00:00", "30:00"] {
            assert!(is_slurm_duration(good), "{good}");
        }
        for bad in [
            "",
            "UNLIMITED",
            "Partition_Limit",
            "-1",
            "01:00:00 --force",
            "1;id",
        ] {
            assert!(!is_slurm_duration(bad), "{bad}");
        }
    }

    // --- A capsule file on this computer (b6c) ---

    /// A fresh folder for one test's files.
    fn capsule_folder(tag: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "coperceive-capsule-import-{}-{tag}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[cfg(unix)]
    const CARD: &str =
        "{\"schema\": \"coperceive-repro-card\", \"schema_version\": 2, \"job\": null}\n";

    #[test]
    fn a_capsule_file_is_refused_before_any_check_with_what_to_do() {
        let dir = capsule_folder("refusals");
        let relative = read_capsule_text(Path::new("capsule.json")).unwrap_err();
        assert_eq!(relative, "Choose the capsule file with Choose capsule.");
        let missing = dir.join("missing.json");
        let error = read_capsule_text(&missing).unwrap_err();
        assert!(error.starts_with("Could not read the capsule "), "{error}");
        let large = dir.join("large.json");
        let file = std::fs::File::create(&large).unwrap();
        file.set_len(crate::experiment_plan::CAPSULE_FILE_LIMIT + 1)
            .unwrap();
        let error = read_capsule_text(&large).unwrap_err();
        assert!(
            error.ends_with("is larger than 64 MiB, which no capsule is. Choose the capsule file."),
            "{error}"
        );
        let latin = dir.join("latin.json");
        std::fs::write(&latin, b"{\"name\": \"caf\xe9\"}").unwrap();
        let error = read_capsule_text(&latin).unwrap_err();
        assert!(error.ends_with("A capsule is UTF-8 text."), "{error}");

        let pick = "Choose the file Show capsule saved or coperceive repro export --capsule wrote.";
        let error = capsule_document("not json").unwrap_err();
        assert!(error.starts_with("The file is not JSON ("), "{error}");
        assert!(error.ends_with(pick), "{error}");
        let error = capsule_document("{\"schema\": \"other\"}").unwrap_err();
        assert_eq!(
            error,
            format!("The file is not a repro card, so it is not a capsule. {pick}")
        );
        let card = |version: &str| {
            format!("{{\"schema\": \"coperceive-repro-card\", \"schema_version\": {version}}}")
        };
        assert!(capsule_document(&card("1"))
            .unwrap_err()
            .ends_with("records no job to run again. Open a capsule (version 2) instead."));
        for unknown in ["3", "\"2\"", "null"] {
            assert!(
                capsule_document(&card(unknown))
                    .unwrap_err()
                    .starts_with("The file is a repro card of a version this app does not read."),
                "{unknown}"
            );
        }
        assert_eq!(
            capsule_document(&card("2")).unwrap()["schema_version"],
            serde_json::json!(2)
        );
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// A stand-in for the bundled interpreter: a shell script that answers
    /// `-m coperceive repro check <path>` with `body`.
    #[cfg(unix)]
    fn fake_python(dir: &Path, body: &str) -> std::path::PathBuf {
        let python = dir.join("python");
        crate::test_seams::write_executable_atomically(&python, &format!("#!/bin/sh\n{body}\n"))
            .expect("write the fake python");
        python
    }

    #[cfg(unix)]
    #[test]
    fn the_checker_decides_and_its_last_line_is_the_reason() {
        let dir = capsule_folder("checker");
        let capsule = dir.join("capsule.json");
        std::fs::write(&capsule, CARD).unwrap();
        // The checker is asked about exactly this file, and its answer is kept.
        let asked = dir.join("asked");
        let python = fake_python(
            &dir,
            &format!("printf '%s\\n' \"$@\" > '{}'\nexit 0", asked.display()),
        );
        let (text, card) = read_checked_capsule(&python, &capsule).unwrap();
        assert_eq!(text, CARD);
        assert_eq!(card["job"], serde_json::Value::Null);
        let words = std::fs::read_to_string(&asked).unwrap();
        let shown = capsule.display().to_string();
        assert_eq!(
            words.lines().collect::<Vec<_>>(),
            ["-m", "coperceive", "repro", "check", shown.as_str()]
        );
        // A refusal: the last line the checker printed, then what to do.
        let python = fake_python(
            &dir,
            "printf 'reading the card\\n\\nexperiment.id is not the id of its content.\\n\\n' >&2\nexit 1",
        );
        assert_eq!(
            read_checked_capsule(&python, &capsule).unwrap_err(),
            "The capsule does not pass its check: experiment.id is not the id of its content. \
             Export it again with coperceive repro export --capsule instead of editing it."
        );
        let python = fake_python(&dir, "exit 1");
        assert!(read_checked_capsule(&python, &capsule)
            .unwrap_err()
            .contains("check: the check stopped without a message. Export it again"));
        // A file that changes while it is checked is refused: the app uses only checked text.
        let python = fake_python(&dir, "printf ' ' >> \"$5\"\nexit 0");
        assert_eq!(
            read_checked_capsule(&python, &capsule).unwrap_err(),
            "The capsule file changed while it was being checked. Choose it again once nothing \
             writes to it."
        );
        // A file that is not a capsule never reaches the checker.
        std::fs::write(&capsule, "{}").unwrap();
        let python = fake_python(&dir, &format!("touch '{}'\nexit 0", asked.display()));
        std::fs::remove_file(&asked).unwrap();
        assert!(read_checked_capsule(&python, &capsule)
            .unwrap_err()
            .starts_with("The file is not a repro card"));
        assert!(
            !asked.exists(),
            "the checker ran on a file that is not a capsule"
        );
        let _ = std::fs::remove_dir_all(&dir);
    }
}
