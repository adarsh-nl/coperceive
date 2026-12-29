// SPDX-License-Identifier: Apache-2.0
//! An experiment's config overrides, checked against the checkpoint's own config on the
//! cluster (v0.2 experiment builder, part a3f2).
//!
//! The app holds no copy of the check: it runs `coperceive model overrides --json`, which
//! `coperceive experiment plan` runs too, with the manifest, model, options and interpreter
//! of the planned job. The command starts the model plugin's own Python on the login node,
//! where it reads the one config file inside the checkpoint's archive; it loads no weights
//! and writes nothing. It therefore runs only after the user confirmed its exact text, with
//! a time limit and an answer limit.
//!
//! A run of registered code ("Bring your own model") is checked with what its job gets: the
//! clone folder, the package and the compiled modules as options, and the interpreter
//! recorded beside the clone, which the app reads on the login node ([`read_code`]). The CLI
//! checks such an experiment with the same words when it plans it.
//!
//! A passed check is kept in the app, not in the page, and [`Passed::covers`] only the very
//! same words: another text, model, manifest, checkpoint, option, registered code, interpreter
//! or coperceive command needs a new check before the experiment is planned. The plan request
//! then carries the folder and the interpreter of the check, so a record that changes before
//! the plan is built or saved stops the plan (`crate::model_code_plan::CheckedCode`).

use std::collections::HashMap;
use std::sync::atomic::AtomicBool;
use std::sync::Mutex;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::experiment_plan::ExperimentInput;
use crate::hpc::{coperceive_argv, ServerProfile};
use crate::model_code_plan::chosen_run;
use crate::run_plan::{validate_plugin_python, PLUGIN_PYTHON_FLAG};
use crate::slurm_adapter::RemoteRunner;
use crate::ssh::{classify_ssh_error, quote_remote_argv, seconds_text, StreamError, StreamLimits};

/// The model option that carries the overrides (`OPTION` in coperceive/models/overrides.py).
pub const OPTION: &str = "config_overrides";
/// How long the app waits: as long as for the capsule command of a finished run, the other
/// confirmed command that reads a checkpoint. Then only the app's own ssh is stopped; on the
/// cluster coperceive ends the plugin's check after the same time (`CHECK_TIMEOUT_S`).
pub const CHECK_TIMEOUT: Duration = Duration::from_secs(120);
/// The largest answer the app reads (`_ANSWER_MAX` in coperceive/models/overrides.py).
const MAX_ANSWER_BYTES: usize = 1 << 20;
const FORMAT: &str = "coperceive-config-overrides";

const CHANGED: &str = "The command changed after it was shown (the overrides, the checkpoint, the \
     registered code or its recorded interpreter, or the server profile was edited). Nothing was \
     run. Check the overrides again to see the new command.";
const TOO_OLD: &str = "The cluster's coperceive cannot check config overrides: it has no `model \
     overrides` command. Update coperceive on the cluster (the profile's coperceive command) to \
     0.2.0 or later, then try again.";
/// How coperceive starts the plugin's own refusal (`run_check` in coperceive/models/overrides.py).
const REFUSED: &str = "The plugin refused the config overrides: ";

/// A check that passed: the exact words it ran, and the cluster's answer as printed.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Passed {
    /// The words after the profile's coperceive command ([`check_args`]).
    #[serde(skip)]
    args: Vec<String>,
    #[serde(skip)]
    coperceive: Vec<String>,
    /// The command's whole output: each value of the base config beside its override. The
    /// page shows it from this text, so that `1.0` stays `1.0`.
    pub answer: String,
    /// The sha256 of the config file inside the checkpoint, when the plugin states it.
    pub base_sha256: Option<String>,
}

impl Passed {
    /// Whether this check ran for the job `input` describes, on the plugin of `manifest`.
    pub fn covers(&self, input: &ExperimentInput, manifest: &str) -> bool {
        check_args(input, manifest).is_ok_and(|args| args == self.args)
    }
}

/// The last passed check of each server, for this app session.
#[derive(Debug, Default)]
pub struct PassedChecks(Mutex<HashMap<String, Passed>>);

impl PassedChecks {
    pub fn keep(&self, profile_id: &str, passed: Passed) {
        self.lock().insert(profile_id.to_string(), passed);
    }

    /// The last passed check, unless the profile's coperceive command changed since.
    pub fn of(&self, profile_id: &str, profile: &ServerProfile) -> Option<Passed> {
        let passed = self.lock().get(profile_id).cloned()?;
        (passed.coperceive == coperceive_argv(profile, &[])).then_some(passed)
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, HashMap<String, Passed>> {
        self.0
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }
}

/// Reads what the registered code of `input` is on the server now: its clone folder, and the
/// interpreter its job runs with. One read-only question to the login node; none for a run of
/// the plugin's own code.
pub fn read_code(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    input: &mut ExperimentInput,
) -> Result<(), String> {
    let given = input.bindings.get("plugin_python").map_or("", String::as_str);
    input.code_run = match &input.code {
        Some(code) => Some(chosen_run(runner, code, &profile.results_root, given)?),
        None => None,
    };
    Ok(())
}

/// The words of the check after the profile's coperceive command: the options are the ones
/// the job's run line gets, the overrides last.
pub fn check_args(input: &ExperimentInput, manifest: &str) -> Result<Vec<String>, String> {
    let job = input.model_options()?;
    let yaml = manifest.ends_with(".yaml") || manifest.ends_with(".yml");
    if !manifest.starts_with('/') || !yaml {
        return Err(format!(
            "The manifest {manifest:?} is not a manifest file the cluster listed. Choose the \
             model again from the cluster's list."
        ));
    }
    let mut args: Vec<String> = [
        "model",
        "overrides",
        "--manifest",
        manifest,
        "--model",
        &job.model,
    ]
    .map(str::to_string)
    .to_vec();
    for option in &job.options {
        args.push("--option".to_string());
        args.push(option.clone());
    }
    args.push("--json".to_string());
    if !job.plugin_python.is_empty() {
        validate_plugin_python(&job.plugin_python)?;
        args.push(PLUGIN_PYTHON_FLAG.to_string());
        args.push(job.plugin_python);
    }
    if let Some(word) = args.iter().find(|word| word.chars().any(char::is_control)) {
        return Err(format!(
            "{word:?} holds a line break or another control character, so it cannot be one word \
             of a command. Correct it, then check the overrides again."
        ));
    }
    Ok(args)
}

/// The command line the dialog shows and the app runs over SSH, every word quoted.
pub fn check_command(
    profile: &ServerProfile,
    input: &ExperimentInput,
    manifest: &str,
) -> Result<String, String> {
    let args = check_args(input, manifest)?;
    Ok(quote_remote_argv(&coperceive_argv(profile, &args)))
}

/// Runs the check when `confirmed` is still its command, and reads the answer.
pub fn run_check(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    input: &ExperimentInput,
    manifest: &str,
    confirmed: &str,
) -> Result<Passed, String> {
    let command = check_command(profile, input, manifest)?;
    if command != confirmed {
        return Err(CHANGED.to_string());
    }
    let limits = StreamLimits {
        max_stdout: MAX_ANSWER_BYTES,
        ..StreamLimits::wall(CHECK_TIMEOUT)
    };
    let result = runner
        .run_streaming(&command, limits, &AtomicBool::new(false), &mut |_| true)
        .map_err(|error| match error {
            StreamError::Failed(reason) => format!(
                "Could not run coperceive on the cluster: {}. Check the connection to the \
                 server, then try again.",
                reason.trim_end_matches('.')
            ),
            StreamError::TooLarge(_) => format!(
                "The config overrides were not checked. {error} Run the command from the dialog \
                 in a terminal on the server to see what it prints."
            ),
            _ => format!(
                "The config overrides were not checked: the app waited {} for the answer. The \
                 checkpoint is read over the cluster's file system, which can be slow: try \
                 again, or run the command from the dialog in a terminal on the server.",
                seconds_text(CHECK_TIMEOUT)
            ),
        })?;
    if !result.success {
        return Err(failure(&result.stderr));
    }
    let base_sha256 = read_answer(&result.stdout, &input.overrides()?)?;
    Ok(Passed {
        args: check_args(input, manifest)?,
        coperceive: coperceive_argv(profile, &[]),
        answer: result.stdout,
        base_sha256,
    })
}

/// Why the command failed, from its error output: ssh's own failures end here too, so
/// "refused" is said only in the plugin's own words.
fn failure(stderr: &str) -> String {
    if stderr.contains("invalid choice: 'overrides'") {
        return TOO_OLD.to_string();
    }
    if let Some(at) = stderr.rfind(REFUSED) {
        return stderr[at..].trim().to_string();
    }
    // Only ssh's own lines: a file the plugin may not read is "Permission denied" as well.
    let from_ssh = |line: &&str| {
        line.starts_with("ssh: ")
            || line.starts_with("kex_exchange_identification: ")
            || line.starts_with("Host key verification failed")
            || line.contains(": Permission denied (")
    };
    if let Some(line) = stderr.lines().map(str::trim).find(from_ssh) {
        let why = classify_ssh_error(line);
        return format!("The config overrides were not checked. {why}");
    }
    // coperceive's reason is the last line, after any text the login shell printed.
    match stderr.lines().map(str::trim).rfind(|line| !line.is_empty()) {
        Some(line) => format!(
            "The config overrides were not checked: {}. Correct what this names, or check the \
             connection to the server and the profile's coperceive command, then try again.",
            line.trim_end_matches('.')
        ),
        None => "The config overrides were not checked: the command failed without a message. \
                 Run the command from the dialog in a terminal on the server to see why."
            .to_string(),
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Answer {
    format: String,
    format_version: u64,
    #[serde(rename = "config")]
    _config: String,
    base_sha256: Option<String>,
    overrides: Vec<Row>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Row {
    path: Vec<String>,
    // A value, not an Option: a row without its base value is refused.
    #[serde(rename = "base")]
    _base: Value,
    value: Value,
}

/// The config's sha256 of an answer that is exactly this format and holds exactly the
/// overrides asked for (`text`, the option's value), in order: `1` is not `1.0`. A whole
/// number of more than 64 bits is compared as the float nearest to it.
fn read_answer(stdout: &str, text: &str) -> Result<Option<String>, String> {
    let unread = |why: String| {
        format!(
            "The cluster's `coperceive model overrides --json` did not answer with the checked \
             overrides ({why}), so they do not count as checked. If your login shell prints text \
             when it starts, remove that from its start-up files; otherwise update coperceive on \
             the cluster to the app's version. Then check the overrides again."
        )
    };
    let answer: Answer = serde_json::from_str(stdout).map_err(|error| unread(error.to_string()))?;
    if answer.format != FORMAT || answer.format_version != 1 {
        return Err(unread(format!(
            "it has format {:?} {}",
            answer.format, answer.format_version
        )));
    }
    let hex = |text: &String| {
        text.len() == 64
            && text
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    };
    if answer.base_sha256.as_ref().is_some_and(|text| !hex(text)) {
        return Err(unread("its base_sha256 is not a sha256".to_string()));
    }
    let rows: Vec<Value> = answer
        .overrides
        .into_iter()
        .map(|row| serde_json::json!({"path": row.path, "value": row.value}))
        .collect();
    // Both texts are coperceive's spelling of the numbers, so equal means the same number
    // of the same kind; the experiment's copy from the page is compared more loosely.
    let asked: Vec<Value> = match text {
        "" => Vec::new(),
        text => serde_json::from_str(text).map_err(|error| error.to_string())?,
    };
    if rows != asked {
        return Err(unread("it is about other overrides".to_string()));
    }
    Ok(answer.base_sha256)
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use crate::ssh::CommandResult;
    use serde_json::json;

    pub(crate) const MANIFEST: &str = "/opt/coperceive/plugins/opencood/model.yaml";
    const TEXT: &str = "[{\"path\":[\"name\"],\"value\":\"-x it's $HOME `id` \u{e9}\"},\
                        {\"path\":[\"post\",\"score\"],\"value\":1.0}]";

    /// Answers every command with one result, and keeps the commands and their limits.
    struct Cluster {
        answer: Result<CommandResult, StreamError>,
        asked: Mutex<Vec<(String, StreamLimits)>>,
    }

    impl RemoteRunner for Cluster {
        fn run(&self, _: &str, _: Duration, _: Option<&str>) -> Result<CommandResult, String> {
            panic!("the check runs with an answer limit")
        }

        fn run_streaming(
            &self,
            command: &str,
            limits: StreamLimits,
            _: &AtomicBool,
            _: &mut dyn FnMut(&str) -> bool,
        ) -> Result<CommandResult, StreamError> {
            self.asked
                .lock()
                .unwrap()
                .push((command.to_string(), limits));
            self.answer.clone()
        }
    }

    fn cluster(answer: Result<CommandResult, StreamError>) -> Cluster {
        Cluster {
            answer,
            asked: Mutex::default(),
        }
    }

    fn result(success: bool, stdout: &str, stderr: &str) -> Result<CommandResult, StreamError> {
        Ok(CommandResult {
            success,
            stdout: stdout.to_string(),
            stderr: stderr.to_string(),
        })
    }

    pub(crate) fn profile() -> ServerProfile {
        let entry: crate::server_profiles::ServerEntry =
            serde_json::from_str(include_str!("../tests/fixtures/hpc/cluster-b.json")).unwrap();
        let mut profile = entry.profile;
        profile.environment.coperceive_command = vec!["/opt/venv/bin/coperceive".to_string()];
        profile
    }

    fn input() -> ExperimentInput {
        ExperimentInput {
            experiment: json!({
                "model": {"plugin": "opencood", "key": "cobevt-lidar-v2xset"},
                "config": {"base_sha256": null, "overrides":
                    serde_json::from_str::<Value>(TEXT).unwrap()}
            }),
            bindings: [
                ("scenes", "/data/scenes"),
                ("option-checkpoint", "/data/my checkpoints/cobevt.zip"),
                ("plugin_python", "/opt/envs/opencood/bin/python"),
            ]
            .map(|(name, path)| (name.to_string(), path.to_string()))
            .into(),
            options: vec!["trust_checkpoint_pickle=true".to_string()],
            config_overrides: Some(TEXT.to_string()),
            ..ExperimentInput::default()
        }
    }

    const COMMIT: &str = "0123456789abcdef0123456789abcdef01234567";

    /// The login node of the clone's server: `python` (empty: none) is recorded beside it.
    struct LoginNode(String);

    impl RemoteRunner for LoginNode {
        fn run(
            &self,
            command: &str,
            _: Duration,
            _: Option<&str>,
        ) -> Result<CommandResult, String> {
            assert!(command.contains("coperceive-check:model-code"), "{command}");
            let record = match self.0.as_str() {
                "" => "RECORD=0".to_string(),
                python => format!("RECORD=1\n{python}\n"),
            };
            Ok(CommandResult {
                success: true,
                stdout: format!(
                    "\ncoperceive-model-code\nCLONE=1\nBUILT=1\n{record}\n\
                     coperceive-model-code-end\n"
                ),
                stderr: String::new(),
            })
        }
    }

    /// Makes `input` a run of registered code, read on a server where the interpreter
    /// `recorded` (empty: none) stands beside the clone.
    pub(crate) fn own_code(input: &mut ExperimentInput, recorded: &str) {
        let choice = json!({"url": "https://github.com/example-lab/example-model",
                            "commit": COMMIT, "package": "example_pkg"});
        input.code = Some(serde_json::from_value(choice).unwrap());
        input.experiment["model"]["code"] = json!({
            "forge": "github", "owner": "example-lab", "name": "example-model",
            "commit": COMMIT, "package": "example_pkg"
        });
        read_code(&LoginNode(recorded.to_string()), &profile(), input).expect("read");
    }

    /// What the cluster's coperceive answers for the overrides of `input`.
    fn answer(input: &ExperimentInput, base_sha256: Option<&str>) -> Value {
        let text = input.overrides().unwrap();
        let rows: Vec<Value> = serde_json::from_str(&text).unwrap_or_default();
        let rows: Vec<Value> = rows
            .iter()
            .map(|row| json!({"path": row["path"], "base": null, "value": row["value"]}))
            .collect();
        json!({"format": FORMAT, "format_version": 1, "config": "cobevt.zip: config.yaml",
               "base_sha256": base_sha256, "overrides": rows})
    }

    /// A check of `input` on the plugin of `manifest` that passed.
    pub(crate) fn passed(input: &ExperimentInput, manifest: &str, base: Option<&str>) -> Passed {
        let command = check_command(&profile(), input, manifest).unwrap();
        let runner = cluster(result(true, &answer(input, base).to_string(), ""));
        run_check(&runner, &profile(), input, manifest, &command).expect("passes")
    }

    #[test]
    fn the_command_is_the_jobs_own_words_each_quoted_once() {
        let command = check_command(&profile(), &input(), MANIFEST).unwrap();
        let quoted = TEXT.replace('\'', "'\\''");
        assert_eq!(
            command,
            format!(
                "/opt/venv/bin/coperceive model overrides --manifest {MANIFEST} \
                 --model cobevt-lidar-v2xset \
                 --option 'checkpoint=/data/my checkpoints/cobevt.zip' \
                 --option trust_checkpoint_pickle=true \
                 --option 'config_overrides={quoted}' --json \
                 --plugin-python /opt/envs/opencood/bin/python"
            )
        );
        let runner = cluster(result(true, &answer(&input(), None).to_string(), ""));
        run_check(&runner, &profile(), &input(), MANIFEST, &command).unwrap();
        let asked = runner.asked.lock().unwrap();
        assert_eq!(asked.len(), 1, "one command");
        assert_eq!(asked[0].0, command);
        assert_eq!(asked[0].1.total, Duration::from_secs(120));
        assert_eq!(asked[0].1.max_stdout, 1024 * 1024);
    }

    /// The job of registered code takes the clone's options before the user's own and the
    /// interpreter recorded beside the clone; the check runs with those very words.
    #[test]
    fn the_check_of_registered_code_runs_with_the_jobs_options_and_interpreter() {
        let command = |given: Option<&str>, build: bool, recorded: &str| {
            let mut own = input();
            own.bindings.remove("plugin_python");
            if let Some(path) = given {
                own.bindings
                    .insert("plugin_python".to_string(), path.to_string());
            }
            own_code(&mut own, recorded);
            own.code.as_mut().unwrap().build = build;
            read_code(&LoginNode(recorded.to_string()), &profile(), &mut own).unwrap();
            check_command(&profile(), &own, MANIFEST).unwrap()
        };
        let folder = format!(
            "{}/coperceive-models/github.com/example-lab/example-model/{COMMIT}",
            profile().results_root
        );
        let quoted = TEXT.replace('\'', "'\\''");
        let expected = |build: &str, python: &str| {
            format!(
                "/opt/venv/bin/coperceive model overrides --manifest {MANIFEST} \
                 --model cobevt-lidar-v2xset \
                 --option 'checkpoint=/data/my checkpoints/cobevt.zip' \
                 --option code_dir={folder} --option code_package=example_pkg{build} \
                 --option trust_checkpoint_pickle=true \
                 --option 'config_overrides={quoted}' --json{python}"
            )
        };
        let recorded = "/opt/envs/own/bin/python";
        assert_eq!(
            command(None, true, recorded),
            expected(
                " --option code_build=true",
                " --plugin-python /opt/envs/own/bin/python"
            )
        );
        // No record: coperceive finds none either, and the manifest's interpreter runs both.
        assert_eq!(command(None, false, ""), expected("", ""));
        // The interpreter the run names wins over the record, as on the job's line.
        assert_eq!(
            command(Some("/opt/b/python"), false, recorded),
            expected("", " --plugin-python /opt/b/python")
        );
    }

    #[test]
    fn code_the_app_cannot_answer_for_is_not_checked() {
        let refused = |change: fn(&mut ExperimentInput)| {
            let mut changed = input();
            own_code(&mut changed, "");
            change(&mut changed);
            check_command(&profile(), &changed, MANIFEST).unwrap_err()
        };
        let error = refused(|g| g.code_run = None);
        assert!(
            error.contains("has not read the registered model code"),
            "{error}"
        );
        let error = refused(|g| {
            g.code = None;
            g.options.push("code_dir=/data/checkout".to_string());
        });
        assert!(error.contains("choose it there"), "{error}");
        let error = refused(|g| {
            g.code = None;
            g.bindings
                .insert("option-code_dir".to_string(), "/data/checkout".to_string());
        });
        assert!(error.contains("choose it there"), "{error}");
        // The page cannot say what stands on the server.
        let sent = json!({"code_run": {"code": {}, "plugin_python": "/opt/x"}});
        let read: ExperimentInput = serde_json::from_value(sent).unwrap();
        assert_eq!(read.code_run, None);
        // A clone that is not there is said when the command is asked for.
        struct NoClone;
        impl RemoteRunner for NoClone {
            fn run(&self, _: &str, _: Duration, _: Option<&str>) -> Result<CommandResult, String> {
                Ok(CommandResult {
                    success: true,
                    stdout: "\ncoperceive-model-code\nCLONE=0\nBUILT=0\nRECORD=0\n\
                             coperceive-model-code-end\n"
                        .to_string(),
                    stderr: String::new(),
                })
            }
        }
        let mut own = input();
        own_code(&mut own, "");
        own.bindings.remove("plugin_python");
        let error = read_code(&NoClone, &profile(), &mut own).unwrap_err();
        assert!(error.contains("is not a git clone"), "{error}");
    }

    #[test]
    fn a_passed_check_of_registered_code_is_stale_when_the_code_or_its_interpreter_changes() {
        let recorded = "/opt/envs/own/bin/python";
        let mut own = input();
        own.bindings.remove("plugin_python");
        own_code(&mut own, recorded);
        let kept = passed(&own, MANIFEST, None);
        assert!(kept.covers(&own, MANIFEST));
        let read = |change: fn(&mut ExperimentInput), recorded: &str, root: &str| {
            let mut changed = own.clone();
            change(&mut changed);
            let mut profile = profile();
            if !root.is_empty() {
                profile.results_root = root.to_string();
            }
            read_code(&LoginNode(recorded.to_string()), &profile, &mut changed).unwrap();
            kept.covers(&changed, MANIFEST)
        };
        assert!(read(|_| (), recorded, ""), "read again, nothing changed");
        assert!(!read(|_| (), "/opt/envs/other/bin/python", ""), "record");
        assert!(!read(|_| (), "", ""), "record gone");
        assert!(!read(|_| (), recorded, "/data/other/results"), "folder");
        let changes: [fn(&mut ExperimentInput); 5] = [
            |g| g.code.as_mut().unwrap().commit = "f".repeat(40),
            |g| g.code.as_mut().unwrap().package = "other_pkg".to_string(),
            |g| g.code.as_mut().unwrap().build = true,
            |g| {
                g.code.as_mut().unwrap().url =
                    "https://github.com/example-lab/another-model".to_string();
            },
            |g| g.code = None,
        ];
        for (at, change) in changes.iter().enumerate() {
            assert!(!read(*change, recorded, ""), "change {at}");
        }
        // The command that was shown is not run once the record names another interpreter.
        let shown = check_command(&profile(), &own, MANIFEST).unwrap();
        let mut moved = own.clone();
        let node = LoginNode("/opt/envs/other/bin/python".to_string());
        read_code(&node, &profile(), &mut moved).unwrap();
        let runner = cluster(result(true, "", ""));
        let error = run_check(&runner, &profile(), &moved, MANIFEST, &shown).unwrap_err();
        assert_eq!(error, CHANGED);
        assert!(runner.asked.lock().unwrap().is_empty(), "nothing was run");
    }

    #[test]
    fn only_the_command_that_was_shown_runs_and_only_with_whole_words() {
        let runner = cluster(result(true, "", ""));
        let shown = check_command(&profile(), &input(), MANIFEST).unwrap();
        let mut changed = input();
        changed.bindings.insert(
            "option-checkpoint".to_string(),
            "/data/other.zip".to_string(),
        );
        let error = run_check(&runner, &profile(), &changed, MANIFEST, &shown).unwrap_err();
        assert_eq!(error, CHANGED);
        assert!(runner.asked.lock().unwrap().is_empty(), "nothing was run");

        let refused = |change: fn(&mut ExperimentInput), manifest: &str| {
            let mut input = input();
            change(&mut input);
            check_command(&profile(), &input, manifest).unwrap_err()
        };
        assert!(refused(|_| (), "model.yaml").contains("not a manifest file"));
        assert!(refused(|_| (), "/opt/x; id").contains("not a manifest file"));
        let error = refused(|g| g.options.push("a=b\nc".to_string()), MANIFEST);
        assert!(error.contains("line break"), "{error}");
        let error = refused(
            |g| g.options.push("config_overrides=[]".to_string()),
            MANIFEST,
        );
        assert!(error.contains("comes from the experiment file"), "{error}");
        let error = refused(|g| g.config_overrides = None, MANIFEST);
        assert!(error.contains("does not say what"), "{error}");
        let python = |g: &mut ExperimentInput| {
            g.bindings
                .insert("plugin_python".to_string(), "python".to_string());
        };
        assert!(refused(python, MANIFEST).contains("give a full path"));
    }

    #[test]
    fn an_answer_that_is_not_exactly_the_asked_check_does_not_pass() {
        let good = answer(&input(), Some(&"ab".repeat(32)));
        let run = |stdout: &str| {
            let command = check_command(&profile(), &input(), MANIFEST).unwrap();
            let runner = cluster(result(true, stdout, ""));
            run_check(&runner, &profile(), &input(), MANIFEST, &command)
        };
        let printed = serde_json::to_string_pretty(&good).unwrap();
        let passed = run(&printed).unwrap();
        assert_eq!(
            (passed.answer, passed.base_sha256),
            (printed, Some("ab".repeat(32)))
        );

        let changes: [fn(&mut Value); 10] = [
            |a| a["overrides"][1]["value"] = json!(1),
            |a| a["format"] = json!("other"),
            |a| a["format_version"] = json!(2),
            |a| a["base_sha256"] = json!("AB"),
            |a| a["more"] = json!(1),
            |a| a["overrides"][0]["note"] = json!("x"),
            |a| a["overrides"][1]["value"] = json!(2.0),
            |a| a["overrides"][1]["path"] = json!(["post.score"]),
            |a| drop(a["overrides"].as_array_mut().unwrap().pop()),
            |a| drop(a["overrides"][0].as_object_mut().unwrap().remove("base")),
        ];
        for (at, change) in changes.iter().enumerate() {
            let mut wrong = good.clone();
            change(&mut wrong);
            let error = run(&wrong.to_string()).expect_err(&format!("change {at}"));
            assert!(error.contains("do not count as checked"), "{at}: {error}");
        }
        for text in ["", "[]", "Welcome\n{}"] {
            let error = run(text).unwrap_err();
            assert!(error.contains("did not answer with"), "{text:?}: {error}");
            assert!(
                error.contains("If your login shell prints text"),
                "{text:?}: {error}"
            );
        }
        // Whole numbers that one float stands for are still two numbers.
        let read = |value: &str| {
            let rows = format!("[{{\"path\":[\"a\"],\"value\":{value}}}]");
            let printed = rows.replace("\"value\"", "\"base\":0,\"value\"");
            let answer = format!(
                "{{\"format\":\"{FORMAT}\",\"format_version\":1,\"config\":\"c\",\
                 \"base_sha256\":null,\"overrides\":{printed}}}"
            );
            (rows, answer)
        };
        let ((asked, same), (_, other)) = (read("9007199254740993"), read("9007199254740992"));
        assert_eq!(read_answer(&same, &asked), Ok(None));
        assert!(read_answer(&other, &asked)
            .unwrap_err()
            .contains("about other overrides"));
    }

    #[test]
    fn a_check_that_fails_says_why_and_what_to_do() {
        let run = |answer| {
            let command = check_command(&profile(), &input(), MANIFEST).unwrap();
            run_check(&cluster(answer), &profile(), &input(), MANIFEST, &command).unwrap_err()
        };
        // The plugin's refusal in its own words, all of its lines and said once.
        let refusal = format!("{REFUSED}post.score is a whole number in the config; write 1.\n(b)");
        assert_eq!(
            run(result(false, "", &format!("Welcome\n{refusal}\n\n"))),
            refusal
        );
        let old = "usage: coperceive\ncoperceive model: error: invalid choice: 'overrides'";
        assert_eq!(run(result(false, "", old)), TOO_OLD);
        // ssh's own failures: nothing was checked and nothing refused, and what to do next.
        for (stderr, next) in [
            (
                "ssh: connect to host cluster.example.org port 22: Connection timed out",
                "connected to the campus VPN",
            ),
            (
                "kex_exchange_identification: Connection closed by remote host\n\
                 Connection closed by UNKNOWN port 65535",
                "check that SSH works in Terminal",
            ),
            (
                "tester@cluster.example.org: Permission denied (publickey).",
                "run `ssh-add`",
            ),
            (
                "@@@\nHost key verification failed.",
                "ask your cluster administrators",
            ),
        ] {
            let error = run(result(false, "", stderr));
            assert!(
                error.starts_with("The config overrides were not checked. "),
                "{error}"
            );
            assert!(
                error.contains(next) && !error.contains("refused"),
                "{error}"
            );
        }
        // Anything else keeps its last line, with the advice for both sides.
        for line in [
            "sh: 1: coperceive: not found",
            "[Errno 13] Permission denied: '/data/my checkpoints/cobevt.zip'",
            "ModuleNotFoundError: No module named 'coperceive'",
        ] {
            let error = run(result(false, "", &format!("Welcome\n{line}\n")));
            let told = format!("The config overrides were not checked: {line}. Correct what");
            assert!(error.starts_with(&told), "{error}");
            assert!(
                error.contains("the profile's coperceive command"),
                "{error}"
            );
        }
        assert!(run(result(false, "", "")).contains("in a terminal on the server"));
        let error = run(Err(StreamError::Total(CHECK_TIMEOUT)));
        assert!(
            error.contains("the app waited 120 s for the answer"),
            "{error}"
        );
        assert!(error.contains("which can be slow"), "{error}");
        let error = run(Err(StreamError::TooLarge(MAX_ANSWER_BYTES)));
        assert!(error.contains("sent more than 1 MiB"), "{error}");
        assert!(
            error.contains("to see what it prints") && !error.contains("slow"),
            "{error}"
        );
        let error = run(Err(StreamError::Failed(
            "the connection was closed.".to_string(),
        )));
        assert!(
            error.contains("the connection was closed. Check the connection"),
            "{error}"
        );
    }

    #[test]
    fn a_passed_check_counts_for_the_same_words_only() {
        let checks = PassedChecks::default();
        checks.keep("server-1", passed(&input(), MANIFEST, None));
        let kept = checks.of("server-1", &profile()).expect("kept");
        assert!(kept.covers(&input(), MANIFEST));
        assert!(
            checks.of("server-2", &profile()).is_none(),
            "another server"
        );
        let mut other = profile();
        other.environment.coperceive_command = vec!["coperceive".to_string()];
        assert!(
            checks.of("server-1", &other).is_none(),
            "another coperceive"
        );
        assert!(!kept.covers(&input(), "/opt/other/model.yaml"));
        let changes: [fn(&mut ExperimentInput); 5] = [
            |g| {
                // The same number, another text: the job's bytes differ.
                g.config_overrides = Some(TEXT.replace("1.0", "1"));
            },
            |g| g.experiment["model"]["key"] = json!("fcooper-lidar-v2xset"),
            |g| {
                g.bindings
                    .insert("option-checkpoint".to_string(), "/data/b.zip".to_string());
            },
            |g| g.options.clear(),
            |g| {
                g.bindings.remove("plugin_python");
            },
        ];
        for (at, change) in changes.iter().enumerate() {
            let mut changed = input();
            change(&mut changed);
            assert!(!kept.covers(&changed, MANIFEST), "change {at}");
        }
        // What the check does not read may change: the scenes, the GPU request.
        let mut same = input();
        same.bindings
            .insert("scenes".to_string(), "/data/others".to_string());
        same.gres = Some("gpu:typea:1".to_string());
        assert!(kept.covers(&same, MANIFEST));
    }
}
