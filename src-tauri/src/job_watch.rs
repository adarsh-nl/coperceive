// SPDX-License-Identifier: Apache-2.0
//! Remote HPC 5/6: watch a submitted run (state, bounded logs, cancel).
//!
//! Everything here is read-only except `cancel`, which requires the command the
//! user confirmed and only acts on a job whose name this app generated from the
//! saved plan (`coperceive-run-<plan-id>`). Job ids and log paths are validated
//! before they reach a shell; log paths must stay under their folder: the CLI's log
//! folder for a built-in model's run (`RunPlan::logs_dir`), the profile's `results_root`
//! for a custom pipeline (the same lexical containment rule the plan checks use).

use std::time::Duration;

use serde::{Deserialize, Serialize};

use crate::hpc::{is_under, normalise_path, JobState, ServerProfile};
use crate::job_submit::{load_saved_plan, safe_job_name};
use crate::run_plan::{checked_logs_dir, validate_plan_id, RunPlan};
use crate::slurm_adapter::{map_slurm_state, RemoteRunner};
use crate::ssh::shell_quote;

const STATUS_TIMEOUT: Duration = Duration::from_secs(15);
const LOG_TIMEOUT: Duration = Duration::from_secs(15);
const CANCEL_TIMEOUT: Duration = Duration::from_secs(15);
/// The confirmation dialog waits for this answer, so it is short.
const SAME_RUN_TIMEOUT: Duration = Duration::from_secs(10);
/// Default and hard bounds for a log tail; a caller can ask for 10..=200 lines.
pub const DEFAULT_LOG_LINES: u32 = 50;
pub const MIN_LOG_LINES: u32 = 10;
pub const MAX_LOG_LINES: u32 = 200;
const MAX_LOG_BYTES: usize = 64 * 1024;

/// A live view of one submitted run.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct JobWatchStatus {
    pub job_id: String,
    pub plan_id: String,
    pub job_name: String,
    pub state: JobState,
    /// Slurm's queue reason while PENDING (e.g. "Resources").
    #[serde(default)]
    pub queue_reason: Option<String>,
    /// Elapsed wall time from Slurm (e.g. "00:12:00").
    #[serde(default)]
    pub elapsed: Option<String>,
    /// Wall time left from Slurm (e.g. "03:48:00").
    #[serde(default)]
    pub time_left: Option<String>,
    #[serde(default)]
    pub node: Option<String>,
    /// The job's exit code from accounting once it ended (sacct `ExitCode`, e.g. `5:0`
    /// → 5); None while live or when accounting did not say. A scored run's job exits
    /// 5 when the model completed but scoring failed (docs/spec/model-plugin.md).
    #[serde(default)]
    pub exit_code: Option<i32>,
}

/// A bounded tail of one of the run's log files.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct JobLogTail {
    pub job_id: String,
    pub stream: String,
    pub lines: u32,
    pub text: String,
    /// True when the requested line count was reached (there may be more).
    pub truncated: bool,
}

/// The scheduler's answer to an explicit cancel request.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct JobCancelResult {
    pub job_id: String,
    pub state: JobState,
    pub queue_reason: Option<String>,
}

fn validate_job_id(job_id: &str) -> Result<(), String> {
    let valid = !job_id.is_empty()
        && job_id.len() <= 20
        && job_id.chars().all(|ch| ch.is_ascii_digit());
    if !valid {
        return Err(format!(
            "{job_id:?} is not a Slurm job id; refusing to query or act on it."
        ));
    }
    Ok(())
}

fn expected_job_name(plan_id: &str) -> Result<String, String> {
    validate_plan_id(plan_id)?;
    Ok(safe_job_name(plan_id))
}

/// Job states that are still being watched (live polling is useful).
pub fn is_active(state: JobState) -> bool {
    matches!(state, JobState::Pending | JobState::Running)
}

fn expected_user(profile: &ServerProfile) -> Option<String> {
    profile.user.clone().or_else(|| {
        profile
            .ssh_target()
            .ok()
            .and_then(|target| target.rsplit_once('@').map(|(user, _)| user.to_string()))
    })
}

fn check_owner(
    raw_name: &str,
    raw_user: &str,
    job_id: &str,
    expected_name: &str,
    expected_user: Option<&str>,
) -> Result<(), String> {
    // Slurm truncates fixed-width fields with a trailing '+'. Even if the
    // prefix happens to match, a marked name is not proof of ownership.
    if raw_name.contains('+') || raw_name != expected_name {
        return Err(format!(
            "Job {job_id} is {raw_name:?}, not this app's job ({expected_name:?}); refusing to watch it."
        ));
    }
    if let (Some(expected), false) = (expected_user, raw_user.trim().is_empty()) {
        if raw_user.trim() != expected {
            return Err(format!(
                "Job {job_id} belongs to user {:?}, not {expected:?}; refusing to watch it.",
                raw_user.trim()
            ));
        }
    }
    Ok(())
}

fn parse_status_line(
    line: &str,
    plan_id: &str,
    job_id: &str,
    expected_name: &str,
    expected_user: Option<&str>,
) -> Result<JobWatchStatus, String> {
    let fields: Vec<&str> = line.split('|').collect();
    let raw_name = fields.first().copied().unwrap_or("").trim();
    let raw_user = fields.get(6).copied().unwrap_or("").trim();
    check_owner(raw_name, raw_user, job_id, expected_name, expected_user)?;
    let raw_state = fields.get(1).copied().unwrap_or("").trim();
    if raw_state.is_empty() {
        return Err("Slurm returned no state for the job.".to_string());
    }
    let state = map_slurm_state(raw_state.split_whitespace().next().unwrap_or(raw_state));
    let reason = fields.get(2).copied().unwrap_or("").trim();
    let elapsed = fields.get(3).copied().unwrap_or("").trim();
    let time_left = fields.get(4).copied().unwrap_or("").trim();
    let node = fields.get(5).copied().unwrap_or("").trim();
    Ok(JobWatchStatus {
        job_id: job_id.to_string(),
        plan_id: plan_id.to_string(),
        job_name: expected_name.to_string(),
        state,
        queue_reason: if reason.is_empty() || reason == "None" || reason == "(null)" {
            None
        } else {
            Some(reason.to_string())
        },
        elapsed: if elapsed.is_empty() || elapsed == "0:00" {
            None
        } else {
            Some(elapsed.to_string())
        },
        time_left: if time_left.is_empty() || time_left == "N/A" || time_left == "UNLIMITED" {
            None
        } else {
            Some(time_left.to_string())
        },
        node: if node.is_empty() || node == "(null)" {
            None
        } else {
            Some(node.to_string())
        },
        exit_code: None,
    })
}

/// sacct's `ExitCode` (`<code>:<signal>`) as the job's exit code; None for anything
/// else (an empty column, an older fixture without it).
fn parse_exit_code(raw: &str) -> Option<i32> {
    let (code, signal) = raw.trim().split_once(':')?;
    signal.parse::<i32>().ok()?;
    code.parse::<i32>().ok()
}

fn status_from_accounting(
    line: &str,
    plan_id: &str,
    job_id: &str,
    expected_name: &str,
    expected_user: Option<&str>,
) -> Result<Option<JobWatchStatus>, String> {
    let trimmed = line.trim();
    if trimmed.is_empty() {
        return Ok(None);
    }
    let fields: Vec<&str> = trimmed.split_whitespace().collect();
    let raw_name = fields.first().copied().unwrap_or("");
    let raw_user = fields.get(4).copied().unwrap_or("");
    check_owner(raw_name, raw_user, job_id, expected_name, expected_user)?;
    let raw_state = fields.get(1).copied().unwrap_or("");
    let state = map_slurm_state(raw_state.split_whitespace().next().unwrap_or(raw_state));
    let elapsed = fields.get(2).copied().unwrap_or("");
    Ok(Some(JobWatchStatus {
        job_id: job_id.to_string(),
        plan_id: plan_id.to_string(),
        job_name: expected_name.to_string(),
        state,
        queue_reason: None,
        elapsed: if elapsed.is_empty() || elapsed == "00:00:00" {
            None
        } else {
            Some(elapsed.to_string())
        },
        time_left: None,
        node: None,
        exit_code: fields.get(5).and_then(|raw| parse_exit_code(raw)),
    }))
}

/// Reads the current state, elapsed time and remaining wall time of a run.
pub fn watch_status(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    plan_id: &str,
    job_id: &str,
) -> Result<JobWatchStatus, String> {
    let expected_name = expected_job_name(plan_id)?;
    watch_named(runner, profile, plan_id, job_id, &expected_name)
}

/// The same, for a job whose Slurm name the app chose itself (a dataset
/// prepare job is `coperceive-dataset-<split>`): it must still carry that name
/// and belong to the profile's user.
pub fn watch_named(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    plan_id: &str,
    job_id: &str,
    expected_name: &str,
) -> Result<JobWatchStatus, String> {
    validate_job_id(job_id)?;
    let expected_name = expected_name.to_string();
    let expected_user = expected_user(profile);
    let squeue = format!(
        "squeue -h -j {job_id} -o '%.256j|%T|%r|%M|%L|%N|%u' 2>/dev/null"
    );
    if let Ok(result) = runner.run(&squeue, STATUS_TIMEOUT, None) {
        if result.success {
            if let Some(line) = array_line(&result.stdout, '|', LIVE_FIRST) {
                return parse_status_line(
                    line,
                    plan_id,
                    job_id,
                    &expected_name,
                    expected_user.as_deref(),
                );
            }
        }
    }
    let sacct = format!(
        "sacct -j {job_id} -n -X -o JobName%256,State%20,Elapsed%20,TimeLimit%20,User%32,ExitCode%12 2>/dev/null"
    );
    if let Ok(result) = runner.run(&sacct, STATUS_TIMEOUT, None) {
        if result.success {
            if let Some(line) = array_line(&result.stdout, ' ', UNSUCCESSFUL_FIRST) {
                if let Some(status) =
                    status_from_accounting(
                        line,
                        plan_id,
                        job_id,
                        &expected_name,
                        expected_user.as_deref(),
                    )?
                {
                    return Ok(status);
                }
            }
        }
    }
    Err(format!(
        "Slurm has no record of job {job_id} for plan {plan_id}. It may have been purged from the \
         accounting database; the run is not running any more."
    ))
}

const LIVE_FIRST: &[&str] = &["RUNNING", "COMPLETING", "CONFIGURING", "PENDING"];
const UNSUCCESSFUL_FIRST: &[&str] = &[
    "RUNNING", "PENDING", "FAILED", "TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL", "CANCELLED",
];

/// One line for a job that may be an array (a dataset prepare submits one task
/// per scene): squeue and sacct then print a line per task. The first line
/// whose state is earliest in `priority` stands for the array (any task still
/// running or pending keeps it live; when all ended, one that did not complete
/// makes it failed); otherwise the first line.
fn array_line<'a>(output: &'a str, separator: char, priority: &[&str]) -> Option<&'a str> {
    let lines: Vec<&str> = output.lines().filter(|line| !line.trim().is_empty()).collect();
    let state = |line: &str| -> String {
        let fields: Vec<&str> = if separator == ' ' {
            line.split_whitespace().collect()
        } else {
            line.split(separator).collect()
        };
        fields.get(1).map(|field| field.trim().to_string()).unwrap_or_default()
    };
    priority
        .iter()
        .find_map(|wanted| lines.iter().find(|line| state(line).starts_with(wanted)))
        .or_else(|| lines.first())
        .copied()
}

/// A job of the user that is still queued or running, as [`live_jobs_named`] finds it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct LiveJob {
    pub job_id: String,
    pub job_name: String,
    pub state: JobState,
}

/// The user's jobs with exactly this name that the queue holds and that have not ended. The
/// confirmation of a submission asks it, because a second job of a run writes into the same
/// run folder. Read-only. A scheduler that fails or does not answer is an error, never an
/// empty list.
pub fn live_jobs_named(
    runner: &dyn RemoteRunner,
    job_name: &str,
) -> Result<Vec<LiveJob>, String> {
    let plain = |ch: char| ch.is_ascii_alphanumeric() || matches!(ch, '.' | '_' | '-');
    if job_name.is_empty() || job_name.len() > 256 || !job_name.chars().all(plain) {
        return Err(format!("{job_name:?} is not a job name this app writes; refusing to query it."));
    }
    let command = format!(
        "squeue -h -u \"$USER\" --name={} -o '%i|%.256j|%T'",
        shell_quote(job_name)
    );
    let result = runner.run(&command, SAME_RUN_TIMEOUT, None)?;
    if !result.success {
        return Err(format!("The scheduler did not list your jobs: {}", result.stderr.trim()));
    }
    let mut jobs: Vec<LiveJob> = Vec::new();
    for line in result.stdout.lines() {
        let fields: Vec<&str> = line.split('|').map(str::trim).collect();
        // Anything else is no job line (a login banner).
        let [id, name, state] = fields[..] else {
            continue;
        };
        // Every line of an array (`77_1`, `77_[2-9%2]`) carries the array's one job id.
        let id = id.split('_').next().unwrap_or(id);
        let state = match map_slurm_state(state) {
            JobState::Completed | JobState::Failed | JobState::Cancelled => continue,
            // The queue still holds it in a state this app has no word for (`REQUEUE_HOLD`),
            // so it can still write into the run folder.
            JobState::Unknown => JobState::Pending,
            live => live,
        };
        if name != job_name || validate_job_id(id).is_err() {
            continue;
        }
        match jobs.iter_mut().find(|job| job.job_id == id) {
            Some(job) if state == JobState::Running => job.state = state,
            Some(_) => {}
            None => jobs.push(LiveJob {
                job_id: id.to_string(),
                job_name: name.to_string(),
                state,
            }),
        }
    }
    Ok(jobs)
}

/// The state of one task of a job array: the shared state and the scheduler's own word
/// (None when neither the queue nor the accounting lists the task).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ArrayTaskState {
    pub index: u32,
    pub state: JobState,
    pub reported: Option<String>,
}

/// Every task of a job array, in task order, and the programs that gave no answer.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ArrayTasksWatch {
    pub job_id: String,
    pub tasks: Vec<ArrayTaskState>,
    pub unanswered: Vec<String>,
}

/// The task indices below `tasks` that a grouped accounting line names (`0-3`, `1,3-7:2`,
/// `0-9%2`); none when any part is in another form. `_bracket_tasks` in
/// coperceive/hpc/scheduler.py.
fn bracket_tasks(spec: &str, tasks: usize) -> Vec<usize> {
    let item = regex::Regex::new(r"^([0-9]{1,9})(?:-([0-9]{1,9})(?::([1-9][0-9]{0,8}))?)?$")
        .expect("a fixed pattern");
    let mut found = Vec::new();
    if tasks == 0 {
        return found;
    }
    for part in spec.split('%').next().unwrap_or("").split(',') {
        let Some(parts) = item.captures(part) else {
            return Vec::new();
        };
        let first: usize = parts[1].parse().unwrap_or(0);
        let last: usize = parts
            .get(2)
            .map_or(first, |text| text.as_str().parse().unwrap_or(first));
        let step: usize = parts
            .get(3)
            .map_or(1, |text| text.as_str().parse().unwrap_or(1));
        let end = last.min(tasks.saturating_sub(1));
        if first <= end {
            found.extend((first..=end).step_by(step));
        }
    }
    found
}

/// `<job id>_<task>|<STATE>` lines (the form `squeue -r -o '%i|%T'` and `sacct -X -P -o
/// JobID,State` share; the app's watcher also asks for the job name and user after the
/// state, and this reader ignores those fields, while coperceive's reader asks for the two
/// fields only and so never receives more) as the state of each
/// task below `tasks`, mapped by the one Slurm state mapping (`map_slurm_state`). A
/// grouped accounting line (`<job id>_[1-3%1]`) gives its state to every task it names
/// that has no line of its own. Lines of other jobs and in other forms are skipped. The
/// rule of `parse_array_task_states` in coperceive/hpc/scheduler.py, held to it by a
/// vector file both test suites read.
pub fn parse_array_task_states(
    text: &str,
    job_id: &str,
    tasks: usize,
) -> std::collections::BTreeMap<usize, (JobState, String)> {
    let mut own = std::collections::BTreeMap::new();
    let mut grouped = std::collections::BTreeMap::new();
    for line in text.lines() {
        let mut fields = line.split('|');
        let identity = fields.next().unwrap_or("").trim();
        let Some(state_text) = fields.next() else {
            continue;
        };
        let Some((job, task)) = identity.split_once('_') else {
            continue;
        };
        let Some(word) = state_text.split_whitespace().next() else {
            continue;
        };
        if job != job_id {
            continue;
        }
        let word = word.trim_end_matches('+').to_string();
        let state = (map_slurm_state(&word), word);
        if !task.is_empty() && task.bytes().all(|byte| byte.is_ascii_digit()) {
            if let Ok(index) = task.parse::<usize>() {
                if index < tasks {
                    own.insert(index, state);
                }
            }
        } else if let Some(spec) = task
            .strip_prefix('[')
            .and_then(|rest| rest.strip_suffix(']'))
        {
            for index in bracket_tasks(spec, tasks) {
                grouped.insert(index, state.clone());
            }
        }
    }
    grouped.extend(own);
    grouped
}

/// Reads the state of every task of the job array `job_id`, which must be the array
/// `expected_name` of the profile's user. Read-only: the accounting (`sacct`), which keeps
/// a task after it ended, then the queue (`squeue -r`), whose answer wins for a task both
/// list, as `coperceive robustness status` asks. A task neither lists is unknown.
pub fn watch_array_tasks(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    job_id: &str,
    expected_name: &str,
    tasks: usize,
) -> Result<ArrayTasksWatch, String> {
    validate_job_id(job_id)?;
    if !(1..=100_000).contains(&tasks) {
        return Err(format!(
            "{tasks} is not a task count of a job array the app follows (1 to 100000). Write \
             the job array again from the Sweeps page, then refresh its task states."
        ));
    }
    let user = expected_user(profile);
    let questions = [
        (
            "sacct",
            format!("sacct -j {job_id} -n -X -P -o JobID,State,JobName,User 2>/dev/null"),
        ),
        (
            "squeue",
            format!("squeue -h -r -j {job_id} -o '%i|%T|%.256j|%u' 2>/dev/null"),
        ),
    ];
    let mut states = std::collections::BTreeMap::new();
    let mut unanswered: Vec<String> = Vec::new();
    for (program, command) in questions {
        let answer = match runner.run(&command, STATUS_TIMEOUT, None) {
            Ok(result) if result.success => result.stdout,
            _ => {
                unanswered.push(program.to_string());
                continue;
            }
        };
        for line in answer.lines() {
            let fields: Vec<&str> = line.split('|').collect();
            let identity = fields[0].trim();
            if identity.split_once('_').map(|(job, _)| job) != Some(job_id) {
                continue;
            }
            check_owner(
                fields.get(2).copied().unwrap_or("").trim(),
                fields.get(3).copied().unwrap_or(""),
                job_id,
                expected_name,
                user.as_deref(),
            )?;
        }
        states.extend(parse_array_task_states(&answer, job_id, tasks));
    }
    if unanswered.len() == 2 {
        return Err(format!(
            "Neither sacct nor squeue answered for job array {job_id}. Check the connection to \
             the server and try again."
        ));
    }
    let tasks = (0..tasks)
        .map(|index| {
            let (state, reported) = match states.get(&index) {
                Some((state, word)) => (*state, Some(word.clone())),
                None => (JobState::Unknown, None),
            };
            ArrayTaskState {
                index: index as u32,
                state,
                reported,
            }
        })
        .collect();
    Ok(ArrayTasksWatch {
        job_id: job_id.to_string(),
        tasks,
        unanswered,
    })
}

fn log_extension(stream: &str) -> Result<&'static str, String> {
    match stream {
        "stdout" | "out" => Ok("out"),
        "stderr" | "err" => Ok("err"),
        other => Err(format!("{other:?} is not a log stream; use stdout or stderr.")),
    }
}

/// Where the job's log is. A built-in model's job logs where `coperceive model run
/// --slurm` does, `<logs>/%x-%j.{out,err}` (the plan's `logs_dir`; `%x` is the job name,
/// `coperceive-run-<plan id>`); a custom pipeline's into results_root under that name.
/// Either path must stay under its folder.
fn log_path(
    profile: &ServerProfile,
    plan: &RunPlan,
    job_id: &str,
    stream: &str,
) -> Result<String, String> {
    let extension = log_extension(stream)?;
    let name = expected_job_name(&plan.id)?;
    let root = if plan.pipeline.source == "builtin" {
        let logs = plan
            .logs_dir
            .as_deref()
            .ok_or_else(|| "The saved plan does not record its log folder.".to_string())?;
        normalise_path(checked_logs_dir(logs)?, "log folder")?
    } else {
        normalise_path(&profile.results_root, "results_root")?
    };
    let path = format!(
        "{}/{}-{job_id}.{extension}",
        root.trim_end_matches('/'),
        name
    );
    let normalised = normalise_path(&path, "job log path")?;
    if !is_under(&normalised, &root) {
        return Err(format!(
            "The job log path {normalised:?} escapes its log folder {root:?}; refusing to read it."
        ));
    }
    Ok(normalised)
}

fn truncate_utf8(text: &str, limit: usize) -> String {
    if text.len() <= limit {
        return text.to_string();
    }
    let mut end = limit;
    while end > 0 && !text.is_char_boundary(end) {
        end -= 1;
    }
    format!("{}\n… (truncated)", &text[..end])
}

/// Tails the run's stdout or stderr log over SSH.
pub fn tail_log(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    plan_id: &str,
    job_id: &str,
    stream: &str,
    lines: u32,
) -> Result<JobLogTail, String> {
    validate_job_id(job_id)?;
    if !(MIN_LOG_LINES..=MAX_LOG_LINES).contains(&lines) {
        return Err(format!(
            "Ask for between {MIN_LOG_LINES} and {MAX_LOG_LINES} log lines, got {lines}."
        ));
    }
    log_extension(stream)?;
    expected_job_name(plan_id)?;
    // The saved plan says which kind of run it is, and where a built-in run logs.
    let plan = load_saved_plan(runner, profile, plan_id)?;
    let path = log_path(profile, &plan, job_id, stream)?;
    let command = format!(
        "tail -n {lines} -- {} 2>/dev/null",
        shell_quote(&path)
    );
    let result = runner
        .run(&command, LOG_TIMEOUT, None)
        .map_err(|error| format!("Could not read the job log: {error}"))?;
    if !result.success {
        return Err(
            "No log lines yet. The scheduler may not have created the file; try again once the \
             job starts."
                .to_string(),
        );
    }
    let text = truncate_utf8(&result.stdout, MAX_LOG_BYTES);
    Ok(JobLogTail {
        job_id: job_id.to_string(),
        stream: if path.ends_with(".err") { "stderr" } else { "stdout" }.to_string(),
        lines,
        truncated: result.stdout.lines().count() >= lines as usize,
        text,
    })
}

/// The command that cancels a job, as the confirmation dialog shows it and the app runs it.
/// Contacts nothing.
pub fn cancel_command(job_id: &str) -> Result<String, String> {
    validate_job_id(job_id)?;
    Ok(format!("scancel {job_id}"))
}

/// Cancels a run this app submitted; `confirmed` is the command the user confirmed
/// ([`cancel_command`]), and any other text is refused before the server is asked anything.
/// A finished job is refused instead of being sent to `scancel`.
pub fn cancel_job(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    plan_id: &str,
    job_id: &str,
    confirmed: &str,
) -> Result<JobCancelResult, String> {
    let command = cancel_command(job_id)?;
    if confirmed != command {
        return Err(format!(
            "The command that cancels job {job_id} was not confirmed. Nothing was cancelled. \
             Open the confirmation dialog again and confirm the command it shows."
        ));
    }
    let status = watch_status(runner, profile, plan_id, job_id)?;
    if !is_active(status.state) {
        return Err(format!(
            "Job {job_id} is {:?}, so there is nothing to cancel.",
            status.state
        ));
    }
    let result = runner
        .run(&command, CANCEL_TIMEOUT, None)
        .map_err(|error| format!("Could not cancel the job: {error}"))?;
    if !result.success {
        let detail = if result.stderr.trim().is_empty() {
            result.stdout.trim()
        } else {
            result.stderr.trim()
        };
        return Err(format!("Slurm refused the cancellation: {detail}"));
    }
    Ok(JobCancelResult {
        job_id: job_id.to_string(),
        state: JobState::Cancelled,
        queue_reason: None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::hpc::{EnvironmentKind, EnvironmentSetup};
    use crate::ssh::CommandResult;
    use std::sync::Mutex;

    const CLUSTER_B: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/hpc/cluster-b.json"
    ));

    fn profile() -> ServerProfile {
        let entry: crate::server_profiles::ServerEntry =
            serde_json::from_str(CLUSTER_B).expect("cluster-b fixture");
        let mut profile = entry.profile;
        profile.defaults.partition = Some("ps".to_string());
        profile.environment = EnvironmentSetup {
            kind: EnvironmentKind::Modules,
            modules: vec!["python/3.12".to_string()],
            ..EnvironmentSetup::default()
        };
        profile
    }

    fn plan_id() -> &'static str {
        "plan-1793222864-c5af819dbd2b"
    }

    type Calls = std::sync::Arc<Mutex<Vec<(String, Option<String>)>>>;

    #[derive(Default)]
    struct FakeRunner {
        calls: Calls,
        responses: Mutex<Vec<(String, CommandResult)>>,
    }

    impl FakeRunner {
        fn calls(&self) -> Calls {
            std::sync::Arc::clone(&self.calls)
        }

        fn with(self, needle: &str, stdout: &str) -> Self {
            self.responses.lock().unwrap().push((
                needle.to_string(),
                CommandResult {
                    success: true,
                    stdout: stdout.to_string(),
                    stderr: String::new(),
                },
            ));
            self
        }

        fn without(self, needle: &str) -> Self {
            self.responses.lock().unwrap().push((
                needle.to_string(),
                CommandResult {
                    success: false,
                    stdout: String::new(),
                    stderr: "missing".to_string(),
                },
            ));
            self
        }
    }

    impl RemoteRunner for FakeRunner {
        fn run(
            &self,
            remote_cmd: &str,
            _timeout: Duration,
            stdin: Option<&str>,
        ) -> Result<CommandResult, String> {
            self.calls
                .lock()
                .unwrap()
                .push((remote_cmd.to_string(), stdin.map(str::to_string)));
            let responses = self.responses.lock().unwrap();
            for (needle, response) in responses.iter().rev() {
                if remote_cmd.contains(needle) {
                    return Ok(response.clone());
                }
            }
            Ok(CommandResult {
                success: false,
                stdout: String::new(),
                stderr: "no fake response".to_string(),
            })
        }
    }

    fn expected_name() -> String {
        safe_job_name(plan_id())
    }

    #[test]
    fn a_dataset_prepare_job_is_followed_by_its_own_name_only() {
        let runner = FakeRunner::default().with(
            "squeue -h -j 700001",
            "coperceive-dataset-test|PENDING|Priority|00:00:01|04:00:00|(null)\n",
        );
        let status = watch_named(&runner, &profile(), "dataset-x", "700001", "coperceive-dataset-test")
            .expect("its own job");
        assert_eq!(status.state, JobState::Pending);
        assert_eq!(status.queue_reason.as_deref(), Some("Priority"));
        let other = FakeRunner::default().with(
            "squeue -h -j 700001",
            "somebody-elses-job|RUNNING|None|00:01:00|03:59:00|node1\n",
        );
        assert!(watch_named(&other, &profile(), "dataset-x", "700001", "coperceive-dataset-test").is_err());
    }

    #[test]
    fn a_prepare_array_is_live_while_any_task_runs_and_failed_if_one_failed() {
        let name = "coperceive-dataset-test";
        let runner = FakeRunner::default().with(
            "squeue -h -j 700001",
            &format!(
                "{name}|PENDING|JobArrayTaskLimit|0:00|4:00:00|(null)\n\
                 {name}|RUNNING|None|0:42|3:59:18|node3\n\
                 {name}|RUNNING|None|0:40|3:59:20|node4\n"
            ),
        );
        let status = watch_named(&runner, &profile(), "dataset-x", "700001", name).expect("array");
        assert_eq!(status.state, JobState::Running);
        let ended = FakeRunner::default()
            .with("squeue -h -j 700001", "")
            .with(
                "sacct -j 700001",
                &format!(
                    "{name} COMPLETED 00:01:10 04:00:00 bob\n\
                     {name} FAILED 00:00:09 04:00:00 bob\n\
                     {name} COMPLETED 00:01:02 04:00:00 bob\n"
                ),
            );
        let status = watch_named(&ended, &profile(), "dataset-x", "700001", name).expect("ended");
        assert_eq!(status.state, JobState::Failed);
    }

    #[test]
    fn a_pending_job_reports_the_queue_reason_and_times() {
        let runner = FakeRunner::default().with(
            "squeue -h -j 424242",
            &format!(
                "{}|PENDING|Resources|00:00:10|03:59:50|(null)\n",
                expected_name()
            ),
        );
        let status = watch_status(&runner, &profile(), plan_id(), "424242").expect("status");
        assert_eq!(status.state, JobState::Pending);
        assert_eq!(status.queue_reason.as_deref(), Some("Resources"));
        assert_eq!(status.elapsed.as_deref(), Some("00:00:10"));
        assert_eq!(status.time_left.as_deref(), Some("03:59:50"));
    }

    #[test]
    fn a_running_job_reports_elapsed_time_left_and_node() {
        let runner = FakeRunner::default().with(
            "squeue -h -j 424242",
            &format!(
                "{}|RUNNING|None|00:12:00|03:48:00|node11\n",
                expected_name()
            ),
        );
        let status = watch_status(&runner, &profile(), plan_id(), "424242").expect("status");
        assert_eq!(status.state, JobState::Running);
        assert_eq!(status.queue_reason, None);
        assert_eq!(status.elapsed.as_deref(), Some("00:12:00"));
        assert_eq!(status.time_left.as_deref(), Some("03:48:00"));
        assert_eq!(status.node.as_deref(), Some("node11"));
    }

    #[test]
    fn completed_failed_and_cancelled_jobs_fall_back_to_accounting() {
        for (raw, expected) in [
            ("COMPLETED", JobState::Completed),
            ("FAILED", JobState::Failed),
            ("CANCELLED", JobState::Cancelled),
        ] {
            let runner = FakeRunner::default()
                .without("squeue -h -j 424242")
                .with(
                    "sacct -j 424242",
                    &format!(
                        "{} {} 04:00:00 04:00:00\n",
                        expected_name(),
                        raw
                    ),
                );
            let status = watch_status(&runner, &profile(), plan_id(), "424242").expect("status");
            assert_eq!(status.state, expected, "raw {raw}");
            assert_eq!(status.elapsed.as_deref(), Some("04:00:00"));
        }
    }

    #[test]
    fn full_name_formats_are_requested_and_a_plus_marker_never_matches() {
        let runner = FakeRunner::default().with(
            "squeue -h -j 424242",
            &format!("{}|RUNNING|None|00:01:00|03:00:00|node1|bob\n", expected_name()),
        );
        let status = watch_status(&runner, &profile(), plan_id(), "424242").expect("status");
        assert_eq!(status.state, JobState::Running);
        let squeue = runner.calls().lock().unwrap()[0].0.clone();
        assert!(squeue.contains("%.256j"), "{squeue}");
        assert!(squeue.contains("%u"), "{squeue}");

        let truncated = format!(
            "{}+|RUNNING|None|00:01:00|03:00:00|node1|bob\n",
            &expected_name()[..40]
        );
        let runner = FakeRunner::default().with("squeue -h -j 424242", &truncated);
        let error = watch_status(&runner, &profile(), plan_id(), "424242").expect_err("truncated");
        assert!(error.contains("not this app's job"), "{error}");

        let runner = FakeRunner::default().without("squeue -h -j 424242").with(
            "sacct -j 424242",
            &format!("{} COMPLETED 00:01:00 04:00:00 bob\n", expected_name()),
        );
        let status = watch_status(&runner, &profile(), plan_id(), "424242").expect("sacct");
        assert_eq!(status.state, JobState::Completed);
        let calls = runner.calls();
        let calls = calls.lock().unwrap();
        assert!(
            calls.iter().any(|(command, _)| command.contains("JobName%256")),
            "{calls:?}"
        );
    }

    #[test]
    fn an_ended_job_reports_its_exit_code_from_accounting() {
        // A scored run whose scoring failed: the model completed, the job exited 5.
        for (line, state, code) in [
            ("FAILED 00:10:00 04:00:00 bob 5:0", JobState::Failed, Some(5)),
            ("COMPLETED 00:10:00 04:00:00 bob 0:0", JobState::Completed, Some(0)),
            ("FAILED 00:10:00 04:00:00 bob 3:0", JobState::Failed, Some(3)),
            // The code part only (a signal kill reads 0:9); without the column, None.
            ("CANCELLED 00:10:00 04:00:00 bob 0:9", JobState::Cancelled, Some(0)),
            ("COMPLETED 00:10:00 04:00:00 bob", JobState::Completed, None),
        ] {
            let runner = FakeRunner::default()
                .without("squeue -h -j 424242")
                .with("sacct -j 424242", &format!("{} {line}\n", expected_name()));
            let status = watch_status(&runner, &profile(), plan_id(), "424242").expect(line);
            assert_eq!((status.state, status.exit_code), (state, code), "{line}");
            let calls = runner.calls();
            assert!(calls.lock().unwrap().iter().any(|(command, _)| command.contains("ExitCode%12")));
        }
        // A live job has no exit code.
        let runner = FakeRunner::default().with(
            "squeue -h -j 424242",
            &format!("{}|RUNNING|None|00:01:00|03:00:00|node1|bob\n", expected_name()),
        );
        let live = watch_status(&runner, &profile(), plan_id(), "424242").expect("squeue");
        assert_eq!(live.exit_code, None);
    }

    #[test]
    fn a_different_user_is_refused_when_the_profile_names_one() {
        let mut profile = profile();
        profile.user = Some("alice".to_string());
        let runner = FakeRunner::default().with(
            "squeue -h -j 424242",
            &format!("{}|RUNNING|None|00:01:00|03:00:00|node1|bob\n", expected_name()),
        );
        let error = watch_status(&runner, &profile, plan_id(), "424242").expect_err("user");
        assert!(error.contains("belongs to user"), "{error}");
    }

    #[test]
    fn a_foreign_or_missing_job_is_refused() {
        let runner = FakeRunner::default().with(
            "squeue -h -j 424242",
            "someone-elses-job|RUNNING|None|00:01:00|03:00:00|node1\n",
        );
        let error = watch_status(&runner, &profile(), plan_id(), "424242").expect_err("foreign");
        assert!(error.contains("not this app's job"), "{error}");

        let runner = FakeRunner::default();
        let error = watch_status(&runner, &profile(), plan_id(), "424242").expect_err("missing");
        assert!(error.contains("no record of job"), "{error}");
    }

    #[test]
    fn job_and_plan_ids_are_validated_before_any_command() {
        let runner = FakeRunner::default();
        for bad in ["", "abc", "424242; rm -rf /", "1 2"] {
            assert!(watch_status(&runner, &profile(), plan_id(), bad).is_err());
        }
        assert!(watch_status(&runner, &profile(), "bad/plan", "424242").is_err());
        assert!(runner.calls().lock().unwrap().is_empty());
    }

    /// The plan job_watch reads back: a custom pipeline, or a built-in model whose job
    /// logs to the CLI's ~/logs.
    fn saved_plan(builtin: bool) -> String {
        let plan = crate::run_plan::RunPlan {
            id: plan_id().to_string(),
            pipeline: crate::run_plan::PlanPipelineRef {
                source: if builtin { "builtin" } else { "custom" }.to_string(),
                ..Default::default()
            },
            logs_dir: builtin.then(|| "/home/bob/logs".to_string()),
            nothing_submitted: true,
            ..Default::default()
        };
        serde_json::to_string(&plan).unwrap()
    }

    #[test]
    fn a_builtin_runs_log_is_read_where_the_cli_writes_it() {
        let runner = FakeRunner::default()
            .with("/plans/", &saved_plan(true))
            .with("tail -n 50 --", "model run exit 0\n");
        let tail = tail_log(&runner, &profile(), plan_id(), "424242", "stderr", 50).expect("tail");
        assert_eq!(tail.stream, "stderr");
        let calls = runner.calls();
        let calls = calls.lock().unwrap();
        let command = &calls.iter().find(|(cmd, _)| cmd.starts_with("tail ")).unwrap().0;
        // %x-%j with %x = the job's name, coperceive-run-<plan id>.
        assert_eq!(
            command,
            &format!("tail -n 50 -- /home/bob/logs/{}-424242.err 2>/dev/null", expected_name())
        );
        assert_eq!(expected_name(), format!("coperceive-run-{}", plan_id()));
    }

    #[test]
    fn logs_are_bounded_on_the_expected_path() {
        let runner = FakeRunner::default()
            .with("/plans/", &saved_plan(false))
            .with(
            "tail -n 50 --",
            "starting run\nwrote predictions\n",
        );
        let tail = tail_log(&runner, &profile(), plan_id(), "424242", "stdout", 50).expect("tail");
        assert!(tail.text.contains("wrote predictions"));
        assert_eq!(tail.lines, 50);
        let calls = runner.calls();
        let calls = calls.lock().unwrap();
        let command = &calls.iter().find(|(cmd, _)| cmd.starts_with("tail ")).unwrap().0;
        assert!(command.starts_with("tail -n 50 -- "), "{command}");
        assert!(command.contains("-424242.out"), "{command}");
        assert!(command.contains(&profile().results_root), "{command}");
    }

    #[test]
    fn log_streams_and_line_counts_are_bounded() {
        let runner = FakeRunner::default();
        let error = tail_log(&runner, &profile(), plan_id(), "424242", "stdout", 1)
            .expect_err("too few lines");
        assert!(error.contains("between 10 and 200"), "{error}");
        let error = tail_log(&runner, &profile(), plan_id(), "424242", "stdout", 500)
            .expect_err("too many lines");
        assert!(error.contains("between 10 and 200"), "{error}");
        let error = tail_log(&runner, &profile(), plan_id(), "424242", "bogus", 50)
            .expect_err("bogus stream");
        assert!(error.contains("stdout or stderr"), "{error}");
    }

    #[test]
    fn a_finished_job_is_not_sent_to_scancel() {
        let runner = FakeRunner::default()
            .without("squeue -h -j 424242")
            .with(
                "sacct -j 424242",
                &format!("{} COMPLETED 04:00:00 04:00:00\n", expected_name()),
            );
        let error = cancel_job(&runner, &profile(), plan_id(), "424242", "scancel 424242")
            .expect_err("finished");
        assert!(error.contains("nothing to cancel"), "{error}");
        assert!(!runner
            .calls()
            .lock()
            .unwrap()
            .iter()
            .any(|(command, _)| command.contains("scancel")));
    }

    #[test]
    fn cancel_requires_confirmation_and_calls_scancel_once() {
        let runner = FakeRunner::default().with(
            "squeue -h -j 424242",
            &format!("{}|RUNNING|None|00:01:00|03:59:00|node1\n", expected_name()),
        );
        // Nothing confirmed, another job's command, or a text that only looks the same: the
        // server is not even asked for the job's state.
        for other in ["", "scancel 424243", "scancel 424242 ", "scancel -u me 424242"] {
            let error = cancel_job(&runner, &profile(), plan_id(), "424242", other)
                .expect_err("unconfirmed");
            assert!(error.contains("confirmation"), "{error}");
            assert!(error.contains("Nothing was cancelled"), "{error}");
        }
        assert!(runner.calls().lock().unwrap().is_empty());

        let runner = runner.with("scancel 424242", "");
        let shown = cancel_command("424242").expect("command");
        let result = cancel_job(&runner, &profile(), plan_id(), "424242", &shown).expect("cancel");
        assert_eq!(result.state, JobState::Cancelled);
        let calls = runner.calls();
        let calls = calls.lock().unwrap();
        assert_eq!(
            calls
                .iter()
                .filter(|(command, _)| command == "scancel 424242")
                .count(),
            1
        );
    }

    /// `coperceive experiment cancel` is held to the same texts and the same refused ids
    /// (tests/test_cluster_actions_parity.py).
    #[test]
    fn the_cancel_command_is_the_command_lines() {
        let fixture: serde_json::Value = serde_json::from_str(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/plan_parity/cluster_actions.json"
        )))
        .expect("cluster_actions.json");
        let commands = fixture["cancel"].as_object().expect("cancel");
        assert!(!commands.is_empty());
        for (job_id, command) in commands {
            assert_eq!(cancel_command(job_id).as_deref(), Ok(command.as_str().unwrap()));
        }
        let refused = fixture["refused_job_ids"].as_array().expect("refused_job_ids");
        assert!(refused.len() >= 6);
        let runner = FakeRunner::default();
        for job_id in refused {
            let job_id = job_id.as_str().unwrap();
            let error = cancel_command(job_id).expect_err(job_id);
            assert!(error.contains("not a Slurm job id"), "{error}");
            let confirmed = format!("scancel {job_id}");
            assert!(cancel_job(&runner, &profile(), plan_id(), job_id, &confirmed).is_err());
        }
        assert!(runner.calls().lock().unwrap().is_empty());
    }

    const ARRAY_VECTORS: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../tests/fixtures/slurm_array_task_states.json"
    ));
    const ARRAY_NAME: &str = "model-fake-sweep-1790000000";

    #[test]
    fn array_task_lines_are_read_as_the_command_line_reads_them() {
        let vectors: serde_json::Value = serde_json::from_str(ARRAY_VECTORS).expect("vector file");
        let vectors = vectors["vectors"].as_array().expect("vectors");
        assert!(vectors.len() >= 8);
        for vector in vectors {
            let name = vector["name"].as_str().unwrap();
            let found = parse_array_task_states(
                vector["text"].as_str().unwrap(),
                vector["job_id"].as_str().unwrap(),
                vector["tasks"].as_u64().unwrap() as usize,
            );
            let expected: std::collections::BTreeMap<usize, (JobState, String)> = vector["states"]
                .as_object()
                .unwrap()
                .iter()
                .map(|(index, pair)| {
                    let state: JobState = serde_json::from_value(pair[0].clone()).unwrap();
                    (
                        index.parse().unwrap(),
                        (state, pair[1].as_str().unwrap().to_string()),
                    )
                })
                .collect();
            assert_eq!(found, expected, "{name}");
        }
    }

    #[test]
    fn the_schedulers_answers_are_read_as_the_command_line_reads_them() {
        // The same answers file the command line's SlurmAdapter.array_task_states is held
        // to: an ended array's queue fails ("Invalid job id specified"), as it does there.
        let vectors: serde_json::Value = serde_json::from_str(ARRAY_VECTORS).expect("vector file");
        let answers = vectors["answers"].as_array().expect("answers");
        assert!(answers.len() >= 3);
        for answer in answers {
            let name = answer["name"].as_str().unwrap();
            let job_id = answer["job_id"].as_str().unwrap();
            let runner = FakeRunner::default();
            for (program, needle) in [
                ("sacct", format!("sacct -j {job_id} -n -X -P")),
                ("squeue", format!("squeue -h -r -j {job_id}")),
            ] {
                let given = &answer[program];
                // The app also asks for the job name and the user after the state.
                let stdout: String = given["stdout"]
                    .as_str()
                    .unwrap()
                    .lines()
                    .map(|line| format!("{line}|{ARRAY_NAME}|alice\n"))
                    .collect();
                runner.responses.lock().unwrap().push((
                    needle,
                    CommandResult {
                        success: given["exit"].as_i64() == Some(0),
                        stdout,
                        stderr: given["stderr"].as_str().unwrap().to_string(),
                    },
                ));
            }
            let tasks = answer["tasks"].as_u64().unwrap() as usize;
            let watch =
                watch_array_tasks(&runner, &profile(), job_id, ARRAY_NAME, tasks).expect(name);
            let found: std::collections::BTreeMap<String, (JobState, String)> = watch
                .tasks
                .iter()
                .filter_map(|task| {
                    let word = task.reported.clone()?;
                    Some((task.index.to_string(), (task.state, word)))
                })
                .collect();
            let states = answer["states"].as_object().unwrap();
            let expected: std::collections::BTreeMap<String, (JobState, String)> = states
                .iter()
                .map(|(index, pair)| {
                    let state: JobState = serde_json::from_value(pair[0].clone()).unwrap();
                    (
                        index.clone(),
                        (state, pair[1].as_str().unwrap().to_string()),
                    )
                })
                .collect();
            assert_eq!(found, expected, "{name}");
            let unanswered: Vec<String> =
                serde_json::from_value(answer["unanswered"].clone()).unwrap();
            assert_eq!(watch.unanswered, unanswered, "{name}");
        }
    }

    #[test]
    fn each_task_of_an_array_has_its_own_state_and_the_queue_wins() {
        let runner = FakeRunner::default()
            .with(
                "sacct -j 4242 -n -X -P",
                &format!(
                    "4242_0|COMPLETED|{ARRAY_NAME}|alice\n4242_1|RUNNING|{ARRAY_NAME}|alice\n\
                     4242_[2-3%1]|PENDING|{ARRAY_NAME}|alice\n"
                ),
            )
            .with(
                "squeue -h -r -j 4242",
                &format!(
                    "4242_1|COMPLETING|{:>256}|alice\n4242_2|RUNNING|{ARRAY_NAME}|alice\n",
                    ARRAY_NAME
                ),
            );
        let watch = watch_array_tasks(&runner, &profile(), "4242", ARRAY_NAME, 4).expect("array");
        let states: Vec<(JobState, Option<&str>)> = watch
            .tasks
            .iter()
            .map(|task| (task.state, task.reported.as_deref()))
            .collect();
        assert_eq!(
            states,
            vec![
                (JobState::Completed, Some("COMPLETED")),
                (JobState::Running, Some("COMPLETING")),
                (JobState::Running, Some("RUNNING")),
                (JobState::Pending, Some("PENDING")),
            ]
        );
        assert!(watch.unanswered.is_empty());
        let calls = runner.calls();
        let calls = calls.lock().unwrap();
        assert!(calls
            .iter()
            .all(|(command, _)| !command.contains("scancel") && !command.contains("sbatch")));
    }

    #[test]
    fn a_task_nobody_lists_is_unknown_and_a_silent_program_is_named() {
        let runner = FakeRunner::default().without("sacct -j 4242").with(
            "squeue -h -r -j 4242",
            &format!("4242_0|RUNNING|{ARRAY_NAME}|alice\n"),
        );
        let watch = watch_array_tasks(&runner, &profile(), "4242", ARRAY_NAME, 2).expect("array");
        assert_eq!(watch.tasks[1].state, JobState::Unknown);
        assert_eq!(watch.tasks[1].reported, None);
        assert_eq!(watch.unanswered, vec!["sacct".to_string()]);
        let silent = FakeRunner::default()
            .without("sacct -j 4242")
            .without("squeue -h -r -j 4242");
        let error = watch_array_tasks(&silent, &profile(), "4242", ARRAY_NAME, 2).unwrap_err();
        assert!(error.contains("Neither sacct nor squeue"), "{error}");
    }

    #[test]
    fn another_jobs_name_or_user_and_a_bad_job_id_are_refused() {
        let other = FakeRunner::default()
            .with("sacct -j 4242", "4242_0|RUNNING|someone-else|alice\n")
            .with("squeue -h -r -j 4242", "");
        assert!(watch_array_tasks(&other, &profile(), "4242", ARRAY_NAME, 1)
            .unwrap_err()
            .contains("not this app's job"));
        let mut named = profile();
        named.user = Some("alice".to_string());
        let foreign = FakeRunner::default()
            .with(
                "sacct -j 4242",
                &format!("4242_0|RUNNING|{ARRAY_NAME}|mallory\n"),
            )
            .with("squeue -h -r -j 4242", "");
        assert!(watch_array_tasks(&foreign, &named, "4242", ARRAY_NAME, 1)
            .unwrap_err()
            .contains("belongs to user"));
        let runner = FakeRunner::default();
        assert!(watch_array_tasks(&runner, &profile(), "42; id", ARRAY_NAME, 1).is_err());
        assert!(
            watch_array_tasks(&runner, &profile(), "4242", ARRAY_NAME, 0)
                .unwrap_err()
                .ends_with("then refresh its task states.")
        );
        assert!(runner.calls().lock().unwrap().is_empty());
    }

    #[test]
    fn live_jobs_named_finds_the_exact_name_and_its_state() {
        let runner = FakeRunner::default().with(
            "squeue -h -u \"$USER\" --name=model-x-run-1 -o",
            "Welcome | to the | cluster\n\
             811|  model-x-run-1|PENDING\n\
             812|model-x-a-run-1|RUNNING\n\
             813|model-x-run-1|COMPLETED\n\
             814|model-x-run-1|REQUEUE_HOLD\n",
        );
        let jobs = live_jobs_named(&runner, "model-x-run-1").expect("an answer");
        assert_eq!(
            jobs,
            ["811", "814"].map(|job_id| LiveJob {
                job_id: job_id.to_string(),
                job_name: "model-x-run-1".to_string(),
                state: JobState::Pending,
            })
        );
        let calls = runner.calls();
        assert_eq!(calls.lock().unwrap().len(), 1, "one question");
        // A name that could carry a command never reaches the shell.
        for bad in ["", "a b", "run;id", "run,other", "$(id)"] {
            assert!(live_jobs_named(&runner, bad).is_err(), "{bad:?}");
        }
        assert_eq!(calls.lock().unwrap().len(), 1);
    }

    #[test]
    fn an_array_is_named_once_by_its_base_id() {
        let runner = FakeRunner::default()
            .with("--name=score-1", "77_[2-9%2]|score-1|PENDING\n77_1|score-1|RUNNING\n");
        let jobs = live_jobs_named(&runner, "score-1").expect("an answer");
        assert_eq!(jobs.len(), 1, "{jobs:?}");
        assert_eq!((jobs[0].job_id.as_str(), jobs[0].state), ("77", JobState::Running));
    }

    #[test]
    fn a_scheduler_that_fails_or_times_out_is_an_error_not_no_job() {
        struct Silent;
        impl RemoteRunner for Silent {
            fn run(&self, _: &str, limit: Duration, _: Option<&str>) -> Result<CommandResult, String> {
                Err(crate::ssh::no_answer_within(limit))
            }
        }
        let error = live_jobs_named(&Silent, &expected_name()).unwrap_err();
        assert_eq!(error, "The cluster did not answer within 10 seconds.");
        let failing = FakeRunner::default().without("--name=");
        let error = live_jobs_named(&failing, &expected_name()).unwrap_err();
        assert!(error.contains("did not list your jobs: missing"), "{error}");
        let command = failing.calls().lock().unwrap()[0].0.clone();
        assert!(!command.contains("/dev/null"), "the reason is kept: {command}");
        // An answer with no line is the one that means no job.
        let none = FakeRunner::default().with("--name=", "");
        assert_eq!(live_jobs_named(&none, &expected_name()), Ok(Vec::new()));
    }
}
