// SPDX-License-Identifier: Apache-2.0
//! "Bring your own model" in the app: the codebases registered per server, and the clone
//! command of one of them sent to the server's login node.
//!
//! The command is [`crate::model_code::plan_clone`]'s, the same text as the CLI's
//! `coperceive model clone`. It is built again from the saved registration when the user
//! confirms, and nothing is sent unless it is byte for byte the text the dialog showed. Cloning
//! runs no code of the repository.
//!
//! What is known of a clone is what its last command from this app reported, never a guess:
//! before a command is sent the state is saved as unknown, so an app that is closed meanwhile
//! still says so. Nothing here looks at the cluster on its own.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Deserializer, Serialize};
use serde_json::Value;

use crate::model_code::{plan_clone, problems, register, ClonePlan, CodeRegistration};
use crate::slurm_adapter::RemoteRunner;
use crate::ssh::{classify_ssh_error, seconds_text, Pipe, StreamError, StreamLimits};
use crate::state::AppPersistentState;

/// The longest output line passed on; the rest is cut.
const LINE_CHARS: usize = 2000;
/// How the script starts every line of its own.
const OWN_LINE: &str = "coperceive: ";

/// The CLI's own limit (`CLONE_LIMIT`), in seconds. It counts from the start only: git can be
/// quiet for minutes.
const CLONE_LIMIT: u64 = 2460;

/// What the last command from this app reported about the clone folder.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CodeState {
    NotCloned,
    Cloned,
    /// The command refused the folder; its message says what to do.
    Attention,
    /// A command was sent and its end was not seen.
    Unknown,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Report {
    pub state: CodeState,
    /// The clone folder the command was for: a report about another folder (the server's
    /// results folder was changed since) says nothing about this one.
    pub folder: String,
    pub at_ms: u64,
    pub message: String,
}

/// One registration as saved in `state.json`: the fields the CLI takes, no more.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SavedCode {
    pub url: String,
    pub commit: String,
    pub package: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub python: Option<String>,
    #[serde(
        default,
        deserialize_with = "report_or_none",
        skip_serializing_if = "Option::is_none"
    )]
    pub report: Option<Report>,
}

/// A report this version cannot read (a state a later one added) costs only itself.
fn report_or_none<'de, D: Deserializer<'de>>(from: D) -> Result<Option<Report>, D::Error> {
    Ok(serde_json::from_value(Value::deserialize(from)?).unwrap_or_default())
}

/// A refused field of the registration form.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Problem {
    pub field: &'static str,
    pub message: String,
}

impl SavedCode {
    fn registration(&self) -> Result<CodeRegistration, String> {
        register(
            &self.url,
            &self.commit,
            &self.package,
            self.python.as_deref(),
        )
    }

    /// `<host>/<owner>/<name>/<commit>`, as in the clone folder.
    pub fn key(&self) -> String {
        let host = self.url.trim_start_matches("https://");
        format!("{}/{}", host.trim_end_matches(".git"), self.commit)
    }
}

/// The clone folder and the exact command of one registration on a server.
fn commands(code: &SavedCode, results_root: &str) -> Result<ClonePlan, String> {
    let python = code.python.as_deref();
    plan_clone(&code.url, &code.commit, &code.package, python, results_root)
}

/// One row of the list, with everything its dialog shows.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CodeView {
    pub key: String,
    pub url: String,
    pub commit: String,
    pub package: String,
    pub python: Option<String>,
    pub state: CodeState,
    pub report: Option<Report>,
    /// The clone folder ("" when `problem` says why there is none).
    pub folder: String,
    pub clone_command: Option<String>,
    pub problem: Option<String>,
    pub running: Option<Running>,
}

pub fn view(code: &SavedCode, results_root: &str, running: Option<Running>) -> CodeView {
    let planned = commands(code, results_root);
    let problem = planned.as_ref().err().cloned();
    let planned = planned.ok();
    let folder = planned
        .as_ref()
        .map(|p| p.target.clone())
        .unwrap_or_default();
    let report = code.report.clone().filter(|report| report.folder == folder);
    CodeView {
        key: code.key(),
        url: code.url.clone(),
        commit: code.commit.clone(),
        package: code.package.clone(),
        python: code.python.clone(),
        state: report
            .as_ref()
            .map_or(CodeState::NotCloned, |report| report.state),
        report,
        folder,
        clone_command: planned.map(|p| p.command),
        problem,
        running,
    }
}

/// One entry of a server's list, unless this version cannot read it or the checks refuse its
/// values (an edited file).
fn read(entry: &Value) -> Option<SavedCode> {
    let code: SavedCode = serde_json::from_value(entry.as_object()?.clone().into()).ok()?;
    let python = code.python.as_deref();
    problems(&code.url, &code.commit, &code.package, python)
        .is_empty()
        .then_some(code)
}

/// The registrations of a server. An entry that cannot be read is not shown; it stays in the
/// file, because every change below edits the saved list in place.
pub fn saved(state: &AppPersistentState, profile_id: &str) -> Vec<SavedCode> {
    let entries = state
        .model_code_by_profile
        .get(profile_id)
        .and_then(Value::as_array);
    entries.into_iter().flatten().filter_map(read).collect()
}

/// Adds a registration, or returns the problems of its fields and changes nothing. The address
/// is saved as the checks rebuilt it, so a user name, a token or a query never reaches the file.
pub fn add(
    state: &mut AppPersistentState,
    profile_id: &str,
    form: SavedCode,
) -> Result<Vec<Problem>, String> {
    let mut code = SavedCode {
        python: form.python.filter(|value| !value.is_empty()),
        report: None,
        ..form
    };
    let python = code.python.as_deref();
    let mut found: Vec<Problem> = problems(&code.url, &code.commit, &code.package, python)
        .into_iter()
        .map(|(field, message)| Problem { field, message })
        .collect();
    if let Ok(registration) = code.registration() {
        code.url = registration.clone_url();
    }
    let listed = saved(state, profile_id);
    if found.is_empty() && listed.iter().any(|other| other.key() == code.key()) {
        found.push(Problem {
            field: "commit",
            message: "This commit of this repository is in the list already. To change its other \
                      fields, remove it from the list first; its folder on the cluster stays."
                .to_string(),
        });
    }
    if found.is_empty() {
        let lists = &mut state.model_code_by_profile;
        let list = lists.entry(profile_id.to_string()).or_default();
        if list.is_null() {
            *list = Value::Array(Vec::new());
        }
        let entries = list.as_array_mut().ok_or(
            "This version of the app cannot read this server's list of model code, so nothing was \
             saved. Update the app, then register again.",
        )?;
        entries.push(serde_json::json!(code));
    }
    Ok(found)
}

/// Takes a registration off the list. Nothing on the cluster is touched.
pub fn remove(state: &mut AppPersistentState, profile_id: &str, key: &str) {
    let list = state.model_code_by_profile.get_mut(profile_id);
    if let Some(entries) = list.and_then(Value::as_array_mut) {
        entries.retain(|entry| !is(entry, key));
    }
}

fn is(entry: &Value, key: &str) -> bool {
    read(entry).is_some_and(|code| code.key() == key)
}

pub fn set_report(
    state: &mut AppPersistentState,
    profile_id: &str,
    key: &str,
    report: Option<Report>,
) -> Result<(), String> {
    let list = state.model_code_by_profile.get_mut(profile_id);
    let entry = list
        .and_then(Value::as_array_mut)
        .and_then(|entries| entries.iter_mut().find(|entry| is(entry, key)))
        .ok_or_else(not_listed)?;
    entry["report"] = serde_json::json!(report);
    Ok(())
}

pub fn not_listed() -> String {
    "This model code is no longer in the server's list. Register it again, then retry.".to_string()
}

/// A command of a registration that runs now, and the request id that stops it, also from a
/// screen that did not start it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Running {
    pub request_id: String,
}

/// The registration whose clone runs from this app, per server. One at a time: a second click,
/// also after the screen was left and opened again, is refused until it ends.
#[derive(Debug, Default)]
pub struct RunningSteps(Mutex<HashMap<String, (String, Running)>>);

/// One running command ([`RunningSteps::start`]); dropping it ends it.
#[derive(Debug)]
pub struct RunningStep<'a> {
    steps: &'a RunningSteps,
    profile_id: String,
}

impl RunningSteps {
    pub fn start(
        &self,
        profile_id: &str,
        key: &str,
        request_id: &str,
    ) -> Result<RunningStep<'_>, String> {
        let mut steps = self.lock();
        if steps.contains_key(profile_id) {
            return Err(busy());
        }
        let request_id = request_id.to_string();
        let running = Running { request_id };
        steps.insert(profile_id.to_string(), (key.to_string(), running));
        Ok(RunningStep {
            steps: self,
            profile_id: profile_id.to_string(),
        })
    }

    /// The command of this registration that runs now.
    pub fn of(&self, profile_id: &str, key: &str) -> Option<Running> {
        self.lock()
            .get(profile_id)
            .filter(|(running, _)| running == key)
            .map(|(_, running)| running.clone())
    }

    /// The refusal to remove a registration while its own command runs.
    pub fn refuse_while_running(&self, profile_id: &str, key: &str) -> Result<(), String> {
        self.of(profile_id, key).map_or(Ok(()), |_| Err(busy()))
    }

    fn lock(&self) -> MutexGuard<'_, HashMap<String, (String, Running)>> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl Drop for RunningStep<'_> {
    fn drop(&mut self) {
        self.steps.lock().remove(&self.profile_id);
    }
}

fn busy() -> String {
    format!(
        "A clone command is already running on this server from this app, so nothing was done. \
         Wait for it to end (up to {} minutes) or stop it, then try again.",
        CLONE_LIMIT / 60
    )
}

/// Sends the command the user confirmed (`shown` is the text of the dialog) and returns what
/// is known afterwards. `Err` means that nothing was sent, or that the end could not be saved.
/// `save` keeps the report: an unknown one before anything is sent, then the real one.
pub fn run_step(
    runner: &dyn RemoteRunner,
    results_root: &str,
    code: &SavedCode,
    shown: &str,
    cancel: &AtomicBool,
    on_line: &mut dyn FnMut(&str),
    save: &mut dyn FnMut(Option<Report>) -> Result<(), String>,
) -> Result<Report, String> {
    let planned = commands(code, results_root)?;
    let (folder, command) = (planned.target, planned.command);
    if command != shown {
        return Err(
            "The clone command changed since the dialog opened (the registration or the server's \
             results folder was edited meanwhile), so nothing was sent. Open the dialog again to \
             read the new command."
                .to_string(),
        );
    }
    if cancel.load(Ordering::SeqCst) {
        return Err("Stopped before anything was sent.".to_string());
    }
    let report = |state, message| Report {
        state,
        folder: folder.clone(),
        at_ms: now(),
        message,
    };
    let sent = "The clone command was sent, but the app closed before it saw the end.";
    save(Some(report(CodeState::Unknown, lost(sent, &folder)))).map_err(|error| {
        format!("The app could not save its list, so nothing was sent: {error}")
    })?;

    let done = format!(
        "{OWN_LINE}{folder} is at commit {} with no changes.",
        code.commit
    );
    let limits = StreamLimits::wall(Duration::from_secs(CLONE_LIMIT));
    let (mut finished, mut own, mut last) = (false, String::new(), String::new());
    let outcome = runner.run_streaming_code(&command, limits, cancel, &mut |pipe, line| {
        // Text without a line break of a login shell's start-up file stands before the line.
        finished |= pipe == Pipe::Stdout && line.ends_with(&done);
        let line = match line.char_indices().nth(LINE_CHARS) {
            Some((cut, _)) => format!("{}…", &line[..cut]),
            None => line.to_string(),
        };
        on_line(&line);
        match pipe {
            Pipe::Stderr if line.starts_with(OWN_LINE) => own = line,
            Pipe::Stderr if !line.trim().is_empty() => last = line,
            _ => {}
        }
        true
    });
    let why = own.strip_prefix(OWN_LINE).unwrap_or(&last).trim();
    let unseen = code
        .report
        .as_ref()
        .is_some_and(|old| old.state == CodeState::Unknown && old.folder == folder);
    let ended = match outcome {
        Ok((_, Some(0))) if finished => {
            report(CodeState::Cloned, done[OWN_LINE.len()..].to_string())
        }
        Ok((_, Some(255))) if own.is_empty() && never_connected(&last) => {
            // Best effort: when this save fails too, the list says "unknown", which is safe.
            let _ = save(code.report.clone());
            return Err(format!(
                "The server could not be reached, so nothing was sent. {}",
                classify_ssh_error(&last)
            ));
        }
        Ok((_, Some(0))) => {
            let what =
                "The clone command ended without its script's last line; a start-up file of \
                 your login shell may have stopped it.";
            report(CodeState::Unknown, unclear(what, &folder))
        }
        Ok((_, Some(exit))) if exit != 255 => {
            let state = after(exit);
            let what = stopped(exit, why);
            let message = match exit {
                _ if state == CodeState::Unknown => unclear(&what, &folder),
                3 | 5 | 6 if unseen => format!("{what} {WAIT}"),
                _ => what,
            };
            report(state, message)
        }
        Ok(_) => {
            let what = "The connection ended before the clone command reported its end.";
            report(CodeState::Unknown, lost(what, &folder))
        }
        Err(error) => {
            let what = match error {
                StreamError::Cancelled => "Stopped.".to_string(),
                StreamError::FirstLine(limit)
                | StreamError::Idle(limit)
                | StreamError::Total(limit) => {
                    let limit = seconds_text(limit);
                    format!(
                        "The clone command did not finish within {limit}, so the app closed its \
                         connection."
                    )
                }
                other => other.to_string(),
            };
            report(CodeState::Unknown, lost(&what, &folder))
        }
    };
    save(Some(ended.clone())).map_err(|error| {
        format!(
            "{} The app could not save this in its list: {error}",
            ended.message
        )
    })?;
    Ok(ended)
}

/// What an exit code other than 0 says about the clone folder (the script's own codes).
fn after(exit: i32) -> CodeState {
    match exit {
        // `git clone` failed, and git removes what it wrote.
        7 => CodeState::NotCloned,
        3..=6 | 8 | 9 => CodeState::Attention,
        _ => CodeState::Unknown,
    }
}

/// The CLI's sentence, with the line it points at in place.
fn stopped(exit: i32, why: &str) -> String {
    let why = match why.trim_end_matches('.') {
        "" => "It printed no reason",
        why => why,
    };
    format!(
        "The clone command stopped with exit code {exit}: {why}. Nothing from the repository was \
         run."
    )
}

/// What the script's advice to remove a folder leaves out when an earlier end was not seen.
const WAIT: &str = "The end of the command before this one was not seen: wait until no clone or \
    build of yours runs on the server before you remove anything.";

/// `what` happened, and the command may not have ended on the cluster.
fn lost(what: &str, folder: &str) -> String {
    let what = format!("{what} The command may still be running on the cluster.");
    unclear(&what, folder)
}

/// `what` happened, the state is not known, and why it is safe to run the command again.
fn unclear(what: &str, folder: &str) -> String {
    format!(
        "{what} The state on the cluster is not known. It is safe to run Clone again: it only \
         checks a folder that exists, and refuses one that is not exactly the commit. If it \
         refuses, wait until no git of yours runs on the server, remove {folder}, then clone \
         again."
    )
}

/// ssh's own words for a connection that never opened, so that no command was sent.
fn never_connected(line: &str) -> bool {
    line.starts_with("ssh: connect to host ")
        || line.starts_with("ssh: Could not resolve hostname ")
        || line.contains(": Permission denied (")
        || line == "Host key verification failed."
}

fn now() -> u64 {
    let since = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default();
    since.as_millis() as u64
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model_code::CLONE_SCRIPT;
    use crate::ssh::CommandResult;
    use serde_json::json;

    const COMMIT: &str = "0123456789abcdef0123456789abcdef01234567";
    const KEY: &str =
        "github.com/example-lab/example-model/0123456789abcdef0123456789abcdef01234567";
    const ROOT: &str = "/data/lab/runs";

    fn code() -> SavedCode {
        SavedCode {
            url: "https://github.com/example-lab/example-model".to_string(),
            commit: COMMIT.to_string(),
            package: "example_pkg".to_string(),
            python: Some("/opt/envs/a/bin/python".to_string()),
            report: None,
        }
    }

    fn folder() -> String {
        format!("{ROOT}/coperceive-models/{KEY}")
    }

    fn shown(code: &SavedCode) -> String {
        view(code, ROOT, None).clone_command.expect("a command")
    }

    type Answer = Result<Option<i32>, StreamError>;

    /// Prints fixed lines and ends as told; remembers every command it was given.
    struct Fake {
        lines: Vec<(Pipe, String)>,
        end: Answer,
        sent: Mutex<Vec<(String, Duration)>>,
    }

    impl RemoteRunner for Fake {
        fn run(&self, _: &str, _: Duration, _: Option<&str>) -> Result<CommandResult, String> {
            unreachable!("only the streamed command is used")
        }

        fn run_streaming_code(
            &self,
            command: &str,
            limits: StreamLimits,
            _: &AtomicBool,
            on_line: &mut dyn FnMut(Pipe, &str) -> bool,
        ) -> Result<(CommandResult, Option<i32>), StreamError> {
            self.sent
                .lock()
                .unwrap()
                .push((command.to_string(), limits.total));
            for (pipe, line) in &self.lines {
                on_line(*pipe, line);
            }
            let (stdout, stderr) = (String::new(), String::new());
            let code = self.end.clone()?;
            Ok((
                CommandResult {
                    success: code == Some(0),
                    stdout,
                    stderr,
                },
                code,
            ))
        }
    }

    fn fake(lines: &[(Pipe, &str)], end: Answer) -> Fake {
        let lines = lines
            .iter()
            .map(|(pipe, line)| (*pipe, line.to_string()))
            .collect();
        Fake {
            lines,
            end,
            sent: Mutex::default(),
        }
    }

    struct Ran {
        ended: Result<Report, String>,
        saved: Vec<Option<Report>>,
        lines: Vec<String>,
    }

    fn run(runner: &dyn RemoteRunner, code: &SavedCode, shown: &str) -> Ran {
        let (mut saved, mut lines) = (Vec::new(), Vec::new());
        let ended = run_step(
            runner,
            ROOT,
            code,
            shown,
            &AtomicBool::new(false),
            &mut |line| lines.push(line.to_string()),
            &mut |report| {
                saved.push(report);
                Ok(())
            },
        );
        Ran {
            ended,
            saved,
            lines,
        }
    }

    fn vectors() -> Value {
        serde_json::from_str(include_str!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../tests/fixtures/model_code/vectors.json"
        )))
        .expect("vectors.json")
    }

    #[test]
    fn the_limit_and_the_last_line_are_the_scripts_own() {
        assert!(CLONE_SCRIPT.ends_with(r#"echo "coperceive: $t is at commit $c with no changes.""#));
        assert_eq!(vectors()["limits"], json!({ "clone": CLONE_LIMIT }));
    }

    #[test]
    fn every_exit_code_of_the_script_has_a_state_and_the_reason_in_the_message() {
        use CodeState::{Attention, NotCloned};
        let states = [
            (3, Attention),
            (4, Attention),
            (5, Attention),
            (6, Attention),
            (7, NotCloned),
            (8, Attention),
            (9, Attention),
        ];
        let vectors = vectors();
        assert_eq!(
            vectors["exit_codes"]["clone"],
            json!(states.map(|(exit, _)| exit))
        );
        let around = &vectors["stopped"]["clone"];
        let (start, end) = (around[0].as_str().unwrap(), around[1].as_str().unwrap());
        for (exit, state) in states {
            let runner = fake(
                &[
                    (Pipe::Stderr, "fatal: something of git"),
                    (Pipe::Stderr, "coperceive: the script says why."),
                    (Pipe::Stderr, "a later line of a wrapper"),
                ],
                Ok(Some(exit)),
            );
            let ran = run(&runner, &code(), &shown(&code()));
            let report = ran.ended.expect("it ran");
            assert_eq!(report.state, state, "{exit}");
            assert_eq!(
                report.message,
                format!("{start}{exit}: the script says why.{end}")
            );
            assert_eq!(ran.saved.last(), Some(&Some(report)));
        }
        // A code the script does not have: its last line, whoever wrote it, and no claim.
        let runner = fake(
            &[(Pipe::Stderr, "mkdir: cannot create directory")],
            Ok(Some(1)),
        );
        let ran = run(&runner, &code(), &shown(&code()));
        let report = ran.ended.expect("it ran");
        assert_eq!(report.state, CodeState::Unknown);
        for part in [
            "code 1: mkdir: cannot create directory. Nothing from the repository was run.",
            "The state on the cluster is not known. It is safe to run Clone again",
        ] {
            assert!(report.message.contains(part), "{part}: {}", report.message);
        }
    }

    #[test]
    fn a_step_sends_the_shown_command_once_and_reports_what_the_script_said() {
        let done = format!(
            "coperceive: {} is at commit {COMMIT} with no changes.",
            folder()
        );
        let runner = fake(
            &[(Pipe::Stdout, "a login banner"), (Pipe::Stdout, &done)],
            Ok(Some(0)),
        );
        let command = shown(&code());
        let ran = run(&runner, &code(), &command);
        let report = ran.ended.expect("cloned");
        assert_eq!(
            (report.state, report.folder.as_str()),
            (CodeState::Cloned, folder().as_str())
        );
        assert_eq!(report.message, done["coperceive: ".len()..]);
        assert!(report.at_ms > 1_600_000_000_000);
        assert_eq!(ran.lines, ["a login banner", done.as_str()]);
        assert_eq!(
            *runner.sent.lock().unwrap(),
            [(command, Duration::from_secs(2460))]
        );
        // Unknown was saved before anything was sent, then the answer.
        assert_eq!(ran.saved.len(), 2);
        let first = ran.saved[0].as_ref().expect("a report");
        assert_eq!(first.state, CodeState::Unknown);
        assert!(
            first
                .message
                .contains("the app closed before it saw the end"),
            "{}",
            first.message
        );
    }

    #[test]
    fn nothing_is_sent_for_another_text_a_failed_save_or_an_early_stop() {
        let runner = fake(&[], Ok(Some(0)));
        let clone = shown(&code());
        for other in ["", "true", &format!("{clone} ")] {
            let ran = run(&runner, &code(), other);
            assert!(ran
                .ended
                .unwrap_err()
                .contains("changed since the dialog opened"));
            assert!(ran.saved.is_empty());
        }
        let go = AtomicBool::new(false);
        let mut full = |_: Option<Report>| Err("the disk is full".to_string());
        let error = run_step(&runner, ROOT, &code(), &clone, &go, &mut |_| {}, &mut full);
        assert!(error
            .unwrap_err()
            .contains("nothing was sent: the disk is full"));
        let stop = AtomicBool::new(true);
        let mut never = |_: Option<Report>| -> Result<(), String> { panic!("nothing to save") };
        let error = run_step(
            &runner,
            ROOT,
            &code(),
            &clone,
            &stop,
            &mut |_| {},
            &mut never,
        );
        assert_eq!(error.unwrap_err(), "Stopped before anything was sent.");
        assert!(runner.sent.lock().unwrap().is_empty());
    }

    #[test]
    fn a_lost_connection_a_limit_and_a_stop_leave_the_state_unknown() {
        let limit = Duration::from_secs(2460);
        for (end, words) in [
            (Ok(Some(255)), "The connection ended before"),
            (Ok(None), "The connection ended before"),
            // Exit 0 without the script's last line is not taken for a success.
            (Ok(Some(0)), "command ended without its script's last line"),
            (Err(StreamError::Cancelled), "Stopped."),
            (
                Err(StreamError::Total(limit)),
                "did not finish within 2460 s",
            ),
            (
                Err(StreamError::FirstLine(limit)),
                "did not finish within 2460 s",
            ),
        ] {
            let runner = fake(
                &[(Pipe::Stderr, "client_loop: send disconnect")],
                end.clone(),
            );
            let report = run(&runner, &code(), &shown(&code())).ended.expect("sent");
            assert_eq!(report.state, CodeState::Unknown);
            for part in [
                words,
                "The state on the cluster is not known",
                "It is safe to run Clone again: it only checks a folder that exists",
            ] {
                assert!(report.message.contains(part), "{part}: {}", report.message);
            }
            let may_run = report.message.contains("may still be running");
            assert_eq!(may_run, end != Ok(Some(0)), "{}", report.message);
        }
    }

    #[test]
    fn a_refused_folder_after_an_unseen_end_says_to_wait_before_removing_it() {
        let mut unseen = code();
        let end = fake(&[], Ok(None));
        let first = run(&end, &unseen, &shown(&unseen));
        unseen.report = Some(first.ended.expect("sent"));
        for (exit, waits) in [(3, true), (5, true), (6, true), (7, false)] {
            let runner = fake(&[(Pipe::Stderr, "coperceive: x.")], Ok(Some(exit)));
            for (code, waits) in [(&unseen, waits), (&code(), false)] {
                let ran = run(&runner, code, &shown(code));
                let message = ran.ended.expect("it ran").message;
                let says = message.contains("wait until no clone or build of yours runs");
                assert_eq!(says, waits, "{exit}: {message}");
            }
        }
    }

    #[test]
    fn text_of_a_login_shell_before_the_last_line_does_not_hide_it() {
        let end = "is at commit 0123456789abcdef0123456789abcdef01234567 with no changes.";
        let done = format!("coperceive: {} {end}", folder());
        for (line, state) in [
            (format!("\u{1b}]0;login\u{7}{done}"), CodeState::Cloned),
            (format!("{}{done}", "x".repeat(3000)), CodeState::Cloned),
            (format!("{done} not"), CodeState::Unknown),
        ] {
            let runner = fake(&[(Pipe::Stdout, &line)], Ok(Some(0)));
            let ran = run(&runner, &code(), &shown(&code()));
            assert_eq!(ran.ended.expect("it ran").state, state);
        }
    }

    #[test]
    fn a_connection_that_never_opened_restores_what_was_known() {
        let mut known = code();
        known.report = Some(Report {
            state: CodeState::Cloned,
            folder: folder(),
            at_ms: 1,
            message: "cloned".to_string(),
        });
        for line in [
            "ssh: connect to host login.example.edu port 22: Connection refused",
            "ssh: Could not resolve hostname login.example.edu: Name or service not known",
            "user@login.example.edu: Permission denied (publickey).",
            "Host key verification failed.",
        ] {
            let runner = fake(&[(Pipe::Stderr, line)], Ok(Some(255)));
            let ran = run(&runner, &known, &shown(&known));
            let error = ran.ended.unwrap_err();
            assert!(
                error.contains("nothing was sent") && error.contains(line),
                "{error}"
            );
            assert_eq!(ran.saved.last(), Some(&known.report));
        }
        // The same words after the script spoke are not a connection that never opened.
        let runner = fake(
            &[
                (Pipe::Stderr, "coperceive: x"),
                (Pipe::Stderr, "Host key verification failed."),
            ],
            Ok(Some(255)),
        );
        let ran = run(&runner, &known, &shown(&known));
        assert_eq!(ran.ended.expect("sent").state, CodeState::Unknown);
    }

    #[test]
    fn one_command_runs_per_server_and_its_registration_stays() {
        let steps = RunningSteps::default();
        let running = steps.start("a", KEY, "r1").expect("free");
        let refused = steps.start("a", "another", "r2").unwrap_err();
        assert!(
            refused.contains("A clone command is already running"),
            "{refused}"
        );
        assert!(refused.contains("up to 41 minutes"), "{refused}");
        assert!(steps.start("b", KEY, "r3").is_ok());
        // The first command's id, so that any screen can stop it.
        let shown = serde_json::to_value(steps.of("a", KEY)).expect("serialize");
        assert_eq!(shown, json!({"requestId": "r1"}));
        assert!(steps.refuse_while_running("a", KEY).is_err());
        assert!(steps.refuse_while_running("a", "another").is_ok());
        drop(running);
        assert_eq!(steps.of("a", KEY), None);
        assert!(steps.start("a", KEY, "r4").is_ok());
    }

    #[test]
    fn a_registration_is_checked_kept_per_server_and_removed() {
        let mut state = AppPersistentState::default();
        let bad = SavedCode {
            url: "https://user:token@github.com/o/r".to_string(),
            commit: "main".to_string(),
            python: Some("python3".to_string()),
            ..code()
        };
        let fields: Vec<_> = add(&mut state, "a", bad)
            .expect("a list")
            .iter()
            .map(|p| p.field)
            .collect();
        assert_eq!(fields, ["url", "commit", "python"]);
        assert!(
            state.model_code_by_profile.is_empty(),
            "nothing of a refused form is kept"
        );

        let report = view(&code(), ROOT, None).report;
        assert_eq!(report, None);
        let typed = SavedCode {
            url: "https://github.com/example-lab/example-model.git".into(),
            python: Some(String::new()),
            ..code()
        };
        assert_eq!(add(&mut state, "a", typed), Ok(Vec::new()));
        let twice = add(&mut state, "a", code()).expect("a list");
        assert_eq!(twice[0].field, "commit");
        assert!(twice[0].message.contains("in the list already"));
        assert_eq!(add(&mut state, "b", code()), Ok(Vec::new()));

        let list = saved(&state, "a");
        assert_eq!((list.len(), list[0].key().as_str()), (1, KEY));
        assert_eq!(list[0].python, None);

        // It survives the file, and an entry that cannot be read costs only itself.
        let text = serde_json::to_string(&state).expect("serialize");
        let mut state: AppPersistentState = serde_json::from_str(&text).expect("deserialize");
        let entries = state
            .model_code_by_profile
            .get_mut("b")
            .and_then(Value::as_array_mut)
            .unwrap();
        entries.push(json!({"url": 3}));
        entries.push(json!({"url": "https://example.edu/o/r", "commit": COMMIT, "package": "p"}));
        assert_eq!(saved(&state, "b"), [code_as_saved()]);

        remove(&mut state, "a", KEY);
        assert!(saved(&state, "a").is_empty());
        assert_eq!(saved(&state, "b").len(), 1);
        assert_eq!(set_report(&mut state, "a", KEY, None), Err(not_listed()));
    }

    #[test]
    fn what_this_version_cannot_read_stays_in_the_file() {
        let (later, edited) = (json!({"form": 2}), json!({"url": 3}));
        let mut entry = json!(code_as_saved());
        entry["later"] = json!("kept");
        entry["report"] = json!({"state": "archived"});
        let mut state = AppPersistentState::default();
        let list = json!([later, entry, edited]);
        state.model_code_by_profile.insert("a".to_string(), list);
        // The unreadable report costs only itself.
        assert_eq!(saved(&state, "a"), [code_as_saved()]);

        let commit = "f".repeat(40);
        let other = SavedCode { commit, ..code() };
        let key = other.key();
        assert_eq!(add(&mut state, "a", other), Ok(Vec::new()));
        let report = Report {
            state: CodeState::Cloned,
            folder: folder(),
            at_ms: 1,
            message: "cloned".to_string(),
        };
        set_report(&mut state, "a", KEY, Some(report.clone())).expect("listed");
        entry["report"] = json!(report);
        remove(&mut state, "a", &key);
        assert_eq!(
            state.model_code_by_profile["a"],
            json!([later, entry, edited])
        );
        remove(&mut state, "a", KEY);
        assert_eq!(state.model_code_by_profile["a"], json!([later, edited]));

        // A list in another form altogether is not written over.
        let whole = json!({"version": 2});
        state
            .model_code_by_profile
            .insert("b".to_string(), whole.clone());
        let refused = add(&mut state, "b", code()).unwrap_err();
        assert!(refused.contains("nothing was saved"), "{refused}");
        assert_eq!(state.model_code_by_profile["b"], whole);
    }

    fn code_as_saved() -> SavedCode {
        let url = code().registration().expect("valid").clone_url();
        SavedCode { url, ..code() }
    }

    #[test]
    fn a_report_about_another_folder_says_nothing_about_this_one() {
        let mut state = AppPersistentState::default();
        assert_eq!(add(&mut state, "a", code()), Ok(Vec::new()));
        let report = Report {
            state: CodeState::Cloned,
            folder: folder(),
            at_ms: 1,
            message: "cloned".to_string(),
        };
        set_report(&mut state, "a", KEY, Some(report.clone())).expect("listed");
        let code = &saved(&state, "a")[0];
        assert_eq!(view(code, ROOT, None).report, Some(report));
        let moved = view(code, "/data/other", None);
        assert_eq!((moved.state, moved.report), (CodeState::NotCloned, None));
        let none = view(code, "", None);
        assert!(none.problem.is_some() && none.clone_command.is_none() && none.folder.is_empty());
    }

    /// The real script through the real SSH runner; the "ssh" is a small local shell script.
    #[test]
    #[cfg(unix)]
    fn the_exit_code_and_the_reason_come_back_over_ssh() {
        use crate::slurm_adapter::SshRunner;
        use crate::ssh::SshTarget;
        let ssh = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/tests/fixtures/model_code/fake_ssh.sh"
        );
        let root =
            std::env::temp_dir().join(format!("coperceive-model-code-{}", std::process::id()));
        let root = root.to_str().expect("a plain path").to_string();
        let view = view(&code(), &root, None);
        std::fs::create_dir_all(&view.folder).expect("a folder that is not a clone");
        let step = |host: &str| {
            let runner = SshRunner::new(ssh, SshTarget::alias(host));
            let command = view.clone_command.as_deref().expect("a command");
            let go = AtomicBool::new(false);
            run_step(
                &runner,
                &root,
                &code(),
                command,
                &go,
                &mut |_| {},
                &mut |_| Ok(()),
            )
        };
        let clone = step("cluster-a").expect("it ran");
        let dropped = step("drops").expect("it was sent");
        let refused = step("unreachable").unwrap_err();
        std::fs::remove_dir_all(&root).expect("clean up");
        assert_eq!(
            clone.message,
            format!(
                "The clone command stopped with exit code 3: {} exists and is not a git clone. Move it \
                 away, then run this command again. Nothing from the repository was run.",
                view.folder
            )
        );
        assert_eq!(clone.state, CodeState::Attention);
        assert_eq!(dropped.state, CodeState::Unknown);
        assert!(refused.contains("nothing was sent"), "{refused}");
    }
}
