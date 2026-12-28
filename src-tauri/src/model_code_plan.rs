// SPDX-License-Identifier: Apache-2.0
//! A model run whose code is a clone folder of "Bring your own model": what the run line gets,
//! and what the plan records of it.
//!
//! `coperceive model run --option code_dir=…` reads the interpreter recorded beside the clone
//! where the run is planned, and its job line then carries `--plugin-python` or
//! `--no-recorded-python`, so that no job reads the record. The app plans on another machine,
//! so it asks the login node once, with [`RECORD_SCRIPT`] (bounded, and it writes nothing),
//! when the user checks a plan and again when they save it. It applies the CLI's own rules to
//! the record (`registered_python` in `coperceive/models/codebase.py`) and refuses a plan it
//! cannot answer for: it never guesses an interpreter.
//!
//! The check of an experiment's config overrides (`crate::overrides_check`) runs with the same
//! code options and the same interpreter, read the same way ([`chosen_run`]), and the plan is
//! held to what was checked ([`CheckedCode`]).

use std::collections::BTreeMap;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::model_code::{clone_folder, clone_target, interpreter, record_refused, register};
use crate::model_code_run::SavedCode;
use crate::run_plan::{push_plugin_python, RunPlan, RunPlanRequest, PLUGIN_PYTHON_FLAG};
use crate::slurm_adapter::RemoteRunner;
use crate::ssh::quote_remote_argv;

/// The job line's word for "the plan found no recorded interpreter".
pub const NO_RECORDED_PYTHON_FLAG: &str = "--no-recorded-python";
const RECORD_TIMEOUT: Duration = Duration::from_secs(10);
const OPTIONS: [&str; 3] = ["code_dir", "code_package", "code_build"];

/// Reads the state of the clone folder `$1` and the interpreter record beside it. It follows
/// no symbolic link, checks what `registered_python` checks in the same order, and prints the
/// record only when it passed, with whether the path it holds is an executable file (what
/// `check_plugin_python` checks; the file is not run). No single quote and no `!`, so any login
/// shell passes it on.
pub const RECORD_SCRIPT: &str = concat!(
    r#": coperceive-check:model-code; t=$1; r=$t.python; n=$(id -u); "#,
    r#"d=${t%/*}; c=${d%/*}; b=${c%/*}; a=${b%/*}; echo; echo coperceive-model-code; "#,
    r#"if [ -d "$t/.git" ]; then echo CLONE=1; else echo CLONE=0; fi; "#,
    r#"if [ -d "$t.build/src" ]; then echo BUILT=1; else echo BUILT=0; fi; "#,
    r#"k() { if [ -z "$(find "$2" -prune -type "$1" 2>/dev/null)" ]; then echo "WHY=$1 $2"; "#,
    r#"elif [ -z "$(find "$2" -prune -user "$n" 2>/dev/null)" ]; then echo "WHY=owner $2"; "#,
    r#"elif [ -n "$(find "$2" -prune -perm -020; find "$2" -prune -perm -002)" ]; "#,
    r#"then echo "WHY=mode $2"; else return 0; fi; return 1; }; "#,
    r#"if [ -e "$r" ] || [ -L "$r" ]; then "#,
    r#"if k d "$a" && k d "$b" && k d "$c" && k d "$d" && k f "$r"; "#,
    r#"then p=$(head -c 4097 < "$r"); if [ -f "$p" ] && [ -x "$p" ]; then echo RECORD=1; "#,
    r#"elif [ -f "$p" ]; then echo RECORD=not-executable; else echo RECORD=missing; fi; "#,
    r#"head -c 4097 < "$r"; echo; fi; else echo RECORD=0; fi; "#,
    r#"echo coperceive-model-code-end"#,
);
const START: &str = "\ncoperceive-model-code\n";
const END: &str = "\ncoperceive-model-code-end\n";

/// A registered codebase as a plan request names it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CodeChoice {
    pub url: String,
    pub commit: String,
    pub package: String,
    /// The interpreter it is registered with; the run takes the one recorded on the cluster.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub python: Option<String>,
    /// Use the compiled modules of its build folder. Only when the user asks.
    #[serde(default)]
    pub build: bool,
}

/// Where a run's interpreter comes from.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InterpreterFrom {
    /// The plan request names it.
    Given,
    /// The record beside the clone names it.
    Recorded,
    /// Neither: the plugin manifest's own interpreter runs the model.
    Manifest,
}

/// The code a planned run imports, as the plan records it and the confirmation shows it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PlanCode {
    pub url: String,
    pub commit: String,
    /// Empty: the model manifest's default package.
    pub package: String,
    pub folder: String,
    pub build: bool,
    pub interpreter: InterpreterFrom,
    /// Chosen from the server's list, so [`still_registered`] holds the plan to that list.
    #[serde(default)]
    pub listed: bool,
    /// The interpreter of that registration.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub registered_python: Option<String>,
}

impl PlanCode {
    /// The code as the options of a run line, in their order there.
    pub fn options(&self) -> Vec<String> {
        code_options(&self.folder, &self.package, self.build)
    }
}

/// The clone folder and the interpreter (empty: none is recorded) that a passed check of
/// config overrides ran with. A plan request that carries them is planned only with the same.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CheckedCode {
    pub folder: String,
    pub plugin_python: String,
}

fn code_options(folder: &str, package: &str, build: bool) -> Vec<String> {
    let mut words = vec![format!("code_dir={folder}"), format!("code_package={package}")];
    if build {
        words.push("code_build=true".to_string());
    }
    words
}

/// The clone folder of a registered codebase; what the page sent is checked again.
fn chosen_folder(code: &CodeChoice, results_root: &str) -> Result<String, String> {
    let registration = register(&code.url, &code.commit, &code.package, code.python.as_deref())?;
    clone_target(&registration, results_root)
}

/// The request with its registered codebase written as the options the plugin takes, before
/// the user's own, as `coperceive experiment plan` orders them. Checked again here: the
/// request comes from the page.
pub fn with_code(request: &RunPlanRequest, results_root: &str) -> Result<RunPlanRequest, String> {
    let Some(code) = &request.code else {
        return Ok(request.clone());
    };
    if request.pipeline_source != "builtin" {
        return Err(
            "Registered model code runs with a model of the OpenCOOD plugin; a custom pipeline \
             takes none. Choose a built-in model, or take the code out of this run."
                .to_string(),
        );
    }
    let folder = chosen_folder(code, results_root)?;
    let typed = match request.values.get("extras") {
        Some(Value::Array(typed)) => typed.clone(),
        _ => Vec::new(),
    };
    for name in OPTIONS {
        if options(typed.iter().filter_map(Value::as_str)).contains_key(name) {
            return Err(format!(
                "The run names registered model code and also gives the option {name}. Remove \
                 the option: the registration sets it."
            ));
        }
    }
    let words = code_options(&folder, &code.package, code.build);
    let mut extras: Vec<Value> = words.into_iter().map(Value::from).collect();
    extras.extend(typed);
    let mut planned = request.clone();
    planned.values.insert("extras".to_string(), Value::from(extras));
    Ok(planned)
}

/// `K=V` words by name; the last of a name wins, as in the CLI.
fn options<'a>(words: impl Iterator<Item = &'a str>) -> BTreeMap<&'a str, &'a str> {
    words
        .filter_map(|word| word.split_once('='))
        .map(|(name, value)| (name.trim(), value))
        .collect()
}

/// The options of a run line (`--option K=V`).
fn line_options(argv: &[String]) -> BTreeMap<&str, &str> {
    let given = argv.windows(2).filter(|pair| pair[0] == "--option");
    options(given.map(|pair| pair[1].as_str()))
}

/// Whether options turn a true/false option on, in the words the CLI takes for true.
fn on(options: &BTreeMap<&str, &str>, name: &str) -> bool {
    options.get(name).is_some_and(|value| {
        ["true", "1", "yes", "on"].contains(&value.trim().to_ascii_lowercase().as_str())
    })
}

/// The clone folder, package and build choice that options name, or `None` without a folder.
fn named<'a>(options: &BTreeMap<&'a str, &'a str>) -> Option<(&'a str, &'a str, bool)> {
    let folder = options.get("code_dir").copied().filter(|folder| !folder.is_empty())?;
    let package = options.get("code_package").copied().unwrap_or_default();
    Some((folder, package, on(options, "code_build")))
}

/// The address in a clone folder's parts, as a registration's `clone_url`.
fn address([host, owner, name, _]: &[String; 4]) -> String {
    format!("https://{host}/{owner}/{name}.git")
}

/// Whether a model takes its code from a clone folder. The cluster's model list gives option
/// names, not the manifest's `code` key; the plugin that has the key names all three.
fn takes_code(declared: &[String]) -> bool {
    OPTIONS.iter().all(|name| declared.iter().any(|option| option == name))
}

/// The code of a run and the interpreter its line passes (empty: `--no-recorded-python`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CodeRun {
    pub code: PlanCode,
    pub plugin_python: String,
}

impl CodeRun {
    /// The plan's check row.
    pub fn summary(&self) -> String {
        let code = &self.code;
        let modules = match code.build {
            true => ", with the compiled modules of its build folder",
            false => "",
        };
        let python = match code.interpreter {
            InterpreterFrom::Given => format!("interpreter {}, given", self.plugin_python),
            InterpreterFrom::Recorded => {
                format!("interpreter {}, recorded with the clone", self.plugin_python)
            }
            InterpreterFrom::Manifest => {
                "no recorded interpreter is taken, so the plugin manifest's own runs it".to_string()
            }
        };
        format!("{} is there{modules}; {python}.", code.folder)
    }
}

/// The code a run of a built-in model imports (`declared` are the model's options), or `None`
/// for a run without a clone folder. Asks the login node about the folder and its record.
/// `request` is [`with_code`]'s; `given` is its interpreter, checked, which wins over the record.
pub fn code_run(
    runner: &dyn RemoteRunner,
    request: &RunPlanRequest,
    declared: &[String],
    given: &str,
) -> Result<Option<CodeRun>, String> {
    let extras = match request.values.get("extras") {
        Some(Value::Array(extras)) => extras.as_slice(),
        _ => &[],
    };
    let options = options(extras.iter().filter_map(Value::as_str));
    let Some(code) = named(&options).filter(|_| takes_code(declared)) else {
        return Ok(None);
    };
    let recorded = !request.no_recorded_python;
    let run = read_run(runner, code, request.code.as_ref(), given, recorded)?;
    let same = |checked: &CheckedCode| {
        checked.folder == run.code.folder && checked.plugin_python == run.plugin_python
    };
    if request.checked_code.as_ref().is_some_and(|checked| !same(checked)) {
        return Err(
            "The config overrides were checked with another interpreter or another folder of the \
             model code than this run would use now: the record beside the clone or the server \
             profile changed since. Check the overrides again, then check the plan again."
                .to_string(),
        );
    }
    Ok(Some(run))
}

/// The same facts for a codebase chosen from the server's list, before there is a plan request:
/// the check of config overrides runs with the options and the interpreter of the job.
pub fn chosen_run(
    runner: &dyn RemoteRunner,
    code: &CodeChoice,
    results_root: &str,
    given: &str,
) -> Result<CodeRun, String> {
    let folder = chosen_folder(code, results_root)?;
    let words = (folder.as_str(), code.package.as_str(), code.build);
    read_run(runner, words, Some(code), given, true)
}

/// A clone folder with its package and build choice, as the login node answers for it.
/// `recorded`: without a `given` interpreter the run takes the recorded one.
fn read_run(
    runner: &dyn RemoteRunner,
    (folder, package, build): (&str, &str, bool),
    chosen: Option<&CodeChoice>,
    given: &str,
    recorded: bool,
) -> Result<CodeRun, String> {
    let parts = clone_folder(folder)?;
    let state = read_record(runner, folder, given.is_empty() && recorded)?;
    if !state.cloned {
        return Err(format!(
            "The model code is not on the server: {folder} is not a git clone. Clone it first \
             (Clone… under \"Bring your own model\", or coperceive model clone --run), then check \
             the plan again."
        ));
    }
    if build && !state.built {
        return Err(format!(
            "The run asks for compiled modules, but {folder}.build holds no build. Build the code \
             first (Build… under \"Bring your own model\", or coperceive model build --run), or \
             leave the compiled modules out of this run."
        ));
    }
    let (plugin_python, interpreter) = match state.python {
        _ if !given.is_empty() => (given.to_string(), InterpreterFrom::Given),
        Some(python) => (python, InterpreterFrom::Recorded),
        None => (String::new(), InterpreterFrom::Manifest),
    };
    let code = PlanCode {
        url: address(&parts),
        commit: parts[3].clone(),
        package: package.to_string(),
        folder: folder.to_string(),
        build,
        interpreter,
        listed: chosen.is_some(),
        registered_python: chosen
            .and_then(|code| code.python.clone())
            .filter(|python| !python.is_empty()),
    };
    Ok(CodeRun { code, plugin_python })
}

struct RecordState {
    cloned: bool,
    built: bool,
    /// The recorded interpreter; `None` without a record, for a record of none, and when the
    /// run does not take it.
    python: Option<String>,
}

/// Asks the login node about a clone folder. A record that `registered_python` would refuse is
/// refused in its words, but only for a run that takes the record (`wanted`).
fn read_record(
    runner: &dyn RemoteRunner,
    folder: &str,
    wanted: bool,
) -> Result<RecordState, String> {
    let words = ["sh", "-c", RECORD_SCRIPT, "sh", folder].map(str::to_string);
    let unread = |why: &str| {
        format!(
            "The app could not read the state of the model code on the server, so the plan stops: \
             {why}. Check the connection, then check the plan again."
        )
    };
    let answer = runner
        .run(&quote_remote_argv(&words), RECORD_TIMEOUT, None)
        .map_err(|error| unread(error.trim().trim_end_matches('.')))?;
    // A login shell may print its own text first; the answer is what stands between the marks.
    let body = answer
        .stdout
        .split_once(START)
        .and_then(|(_, rest)| rest.rsplit_once(END))
        .map(|(body, _)| format!("{body}\n"))
        .filter(|_| answer.success);
    let Some(body) = body else {
        let said = answer.stderr.trim().trim_end_matches('.');
        return Err(unread(match said {
            "" => "its answer is not complete",
            said => said,
        }));
    };
    let mut lines = body.splitn(4, '\n');
    let mut next = || lines.next().unwrap_or_default();
    let (cloned, built, record) = (next() == "CLONE=1", next() == "BUILT=1", next());
    let text = next();
    let file = format!("{folder}.python");
    let python = match record {
        "RECORD=0" => Ok(None),
        // The script ends the record with a line break of its own. The text is judged first, as
        // the CLI does: a record of no interpreter is an empty line, whose path is "missing".
        "RECORD=1" | "RECORD=missing" | "RECORD=not-executable" => {
            recorded(&file, text.strip_suffix('\n').unwrap_or(text))
        }
        _ => Err(match record.strip_prefix("WHY=").and_then(|why| why.split_once(' ')) {
            Some(("d", path)) => format!("{path} is not a folder (or is a symbolic link)"),
            Some(("f", path)) => format!("{path} is not a plain file"),
            Some(("owner", path)) => format!("{path} is owned by another account"),
            Some(("mode", path)) => format!("{path} is writable by the group or by others"),
            _ => return Err(unread("its answer is not complete")),
        }),
    };
    let python = match python {
        Ok(python) => python.filter(|_| wanted),
        Err(why) if wanted => {
            return Err(format!(
                "{} In the app: remove the code from the list, register it again and use Clone…, \
                 or fill in the Plugin interpreter field.",
                record_refused(&why)
            ))
        }
        Err(_) => None,
    };
    if let Some(path) = &python {
        let why = match record {
            "RECORD=missing" => format!("no interpreter at {path}"),
            "RECORD=not-executable" => format!("{path} is not executable"),
            _ => String::new(),
        };
        if !why.is_empty() {
            return Err(format!(
                "{PLUGIN_PYTHON_FLAG}: {why}. It is the interpreter recorded with the clone. \
                 Restore it on the server; or remove the code from the list, register it again \
                 with another interpreter and use Clone…; or fill in the Plugin interpreter field."
            ));
        }
    }
    Ok(RecordState { cloned, built, python })
}

/// The interpreter in a record's text, or why the text is none.
fn recorded(file: &str, text: &str) -> Result<Option<String>, String> {
    if text.contains('\u{fffd}') {
        return Err(format!("{file} is not UTF-8 text"));
    }
    match text.strip_suffix('\n') {
        Some(line) if text.len() <= 4096 && !line.contains('\n') => interpreter(Some(line))
            .map(|python| python.as_deref().map(as_path))
            .map_err(|_| format!("{file} does not hold a full interpreter path")),
        _ => Err(format!("{file} is not one line")),
    }
}

/// A full path as the CLI's job line writes it: its `Path` leaves out empty and `.` segments,
/// and keeps two slashes at the start when there are exactly two.
fn as_path(path: &str) -> String {
    let kept = |part: &&str| !matches!(*part, "" | ".");
    let parts: Vec<&str> = path.split('/').filter(kept).collect();
    let start = if path.starts_with("//") && !path.starts_with("///") {
        "//"
    } else {
        "/"
    };
    format!("{start}{}", parts.join("/"))
}

/// Ends the run line as the CLI's: the interpreter, or for a run from a clone folder without
/// one the word that keeps the job from reading the record.
pub fn push_interpreter(argv: &mut Vec<String>, python: &str, own: bool) -> Result<(), String> {
    push_plugin_python(argv, python)?;
    if own && python.is_empty() {
        argv.push(NO_RECORDED_PYTHON_FLAG.to_string());
    }
    Ok(())
}

/// Refuses a plan from the server's list when that registration is gone or has changed since.
pub fn still_registered(list: &[SavedCode], plan: Option<&PlanCode>) -> Result<(), String> {
    let Some(code) = plan.filter(|code| code.listed) else {
        return Ok(());
    };
    let why = match list.iter().find(|saved| code.folder.ends_with(&format!("/{}", saved.key()))) {
        None => "is no longer in this server's list. Register it again",
        Some(saved) if saved.package != code.package || saved.python != code.registered_python => {
            "has another package or interpreter in this server's list now. Choose it again"
        }
        Some(_) => return Ok(()),
    };
    Err(format!(
        "The model code {} at commit {} {why} under \"Bring your own model\", then check the plan \
         again. Nothing was submitted.",
        code.url, code.commit
    ))
}

/// What a confirmation says of a job that runs a clone folder. It comes back with the script,
/// from the same read of the plan, so the two cannot be of different plans.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CodeFacts {
    #[serde(flatten)]
    pub code: PlanCode,
    pub plugin_python: String,
    pub allow_partial_weights: bool,
    pub trust_checkpoint_pickle: bool,
}

/// The facts of a plan that passed [`check_code_words`]; `None` for a run of the plugin's code.
pub fn code_facts(plan: &RunPlan) -> Option<CodeFacts> {
    let options = line_options(&plan.argv);
    plan.code.clone().map(|code| CodeFacts {
        code,
        plugin_python: plan.plugin_python.clone(),
        allow_partial_weights: on(&options, "allow_partial_weights"),
        trust_checkpoint_pickle: on(&options, "trust_checkpoint_pickle"),
    })
}

/// Checks that the code a saved plan records is the code its own run line names.
pub fn check_code_words(plan: &RunPlan) -> Result<(), String> {
    let options = line_options(&plan.argv);
    let line = named(&options).filter(|_| {
        plan.code.is_some()
            || (plan.pipeline.source == "builtin" && takes_code(&plan.model_options))
    });
    let shown = plan
        .code
        .as_ref()
        .map(|code| (code.folder.as_str(), code.package.as_str(), code.build));
    let shown_right = match &plan.code {
        Some(code) => clone_folder(&code.folder)
            .is_ok_and(|parts| address(&parts) == code.url && parts[3] == code.commit),
        None => true,
    };
    let flags = plan.argv.iter().filter(|word| *word == NO_RECORDED_PYTHON_FLAG).count();
    let none = plan.code.is_some() && plan.plugin_python.is_empty();
    let last = plan.argv.last().is_some_and(|word| word == NO_RECORDED_PYTHON_FLAG);
    if line == shown && shown_right && flags == usize::from(none) && last == none {
        return Ok(());
    }
    Err(
        "This saved plan's run line and the model code it records do not agree. Rebuild this plan \
         before submitting."
            .to_string(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ssh::CommandResult;
    use serde_json::json;
    use std::sync::Mutex;

    const COMMIT: &str = "0123456789abcdef0123456789abcdef01234567";
    const ROOT: &str = "/data/lab/runs";
    const PYTHON: &str = "/opt/envs/model-a/bin/python";

    fn folder() -> String {
        format!("{ROOT}/coperceive-models/github.com/example-lab/example-model/{COMMIT}")
    }

    fn choice(build: bool) -> CodeChoice {
        CodeChoice {
            url: "https://github.com/example-lab/example-model".to_string(),
            commit: COMMIT.to_string(),
            package: "example_pkg".to_string(),
            python: Some(PYTHON.to_string()),
            build,
        }
    }

    fn request(code: Option<CodeChoice>, extras: Value) -> RunPlanRequest {
        let mut request: RunPlanRequest = serde_json::from_value(json!({
            "profile_id": "a",
            "pipeline_source": "builtin",
            "pipeline": {
                "name": "opencood",
                "script": "/opt/run.py",
                "interpreter": ["python"],
                "environment": {"kind": "none"},
            },
            "values": {"extras": extras},
        }))
        .expect("a request");
        request.code = code;
        request
    }

    fn declared() -> Vec<String> {
        ["checkpoint", "code_dir", "code_package", "code_build"].map(String::from).to_vec()
    }

    struct Fake(Result<CommandResult, String>, Mutex<Vec<String>>);

    impl RemoteRunner for Fake {
        fn run(
            &self,
            cmd: &str,
            limit: Duration,
            _: Option<&str>,
        ) -> Result<CommandResult, String> {
            assert!(limit <= Duration::from_secs(10));
            self.1.lock().unwrap().push(cmd.to_string());
            self.0.clone()
        }
    }

    fn fake(stdout: &str) -> Fake {
        let answer = CommandResult {
            success: true,
            stdout: stdout.to_string(),
            stderr: String::new(),
        };
        Fake(Ok(answer), Mutex::default())
    }

    fn answer(cloned: u8, built: u8, record: &str) -> Fake {
        fake(&format!(
            "Welcome to the cluster\n\ncoperceive-model-code\nCLONE={cloned}\nBUILT={built}\n\
             {record}\ncoperceive-model-code-end\n"
        ))
    }

    fn planned(runner: &Fake, code: Option<CodeChoice>, given: &str) -> Result<CodeRun, String> {
        let request = with_code(&request(code, json!([])), ROOT)?;
        code_run(runner, &request, &declared(), given).map(|run| run.expect("a run with code"))
    }

    #[test]
    fn a_choice_becomes_the_plugins_options_before_the_users_own() {
        let typed = json!(["transmit_bits=8"]);
        let with = |build| with_code(&request(Some(choice(build)), typed.clone()), ROOT);
        let extras = |build| with(build).expect("valid").values["extras"].clone();
        let code_dir = format!("code_dir={}", folder());
        assert_eq!(extras(false), json!([code_dir, "code_package=example_pkg", "transmit_bits=8"]));
        assert_eq!(
            extras(true),
            json!([code_dir, "code_package=example_pkg", "code_build=true", "transmit_bits=8"])
        );
        let plain = request(None, typed);
        assert_eq!(with_code(&plain, ROOT), Ok(plain));
    }

    #[test]
    fn a_choice_the_checks_refuse_never_reaches_a_plan() {
        for name in OPTIONS {
            let twice = request(Some(choice(false)), json!([format!("{name}=x")]));
            let error = with_code(&twice, ROOT).unwrap_err();
            assert!(error.contains(name) && error.contains("Remove the option"), "{error}");
        }
        let mut custom = request(Some(choice(false)), json!([]));
        custom.pipeline_source = "custom".to_string();
        assert!(with_code(&custom, ROOT).unwrap_err().contains("custom pipeline"));
        // The shared hostile values, as if the page had sent them.
        let vectors: Value = serde_json::from_str(include_str!(
            "../../tests/fixtures/model_code/vectors.json"
        ))
        .expect("the shared cases");
        for case in vectors["refused"].as_array().expect("refused") {
            let text = |key: &str| case[key].as_str().unwrap_or_default().to_string();
            let code = CodeChoice {
                url: text("url"),
                commit: text("commit"),
                package: text("package"),
                python: Some(text("python")),
                build: false,
            };
            let refused = with_code(&request(Some(code), json!([])), &text("results_root"));
            let message = &vectors["messages"][text("message").as_str()];
            assert_eq!(refused.unwrap_err(), message.as_str().unwrap(), "{}", case["name"]);
        }
    }

    #[test]
    fn the_run_line_ends_as_the_record_says() {
        let record = format!("RECORD=1\n{PYTHON}\n");
        for (record, given, from, end) in [
            (record.as_str(), "", InterpreterFrom::Recorded, PYTHON),
            ("RECORD=missing\n\n", "", InterpreterFrom::Manifest, ""),
            ("RECORD=0", "", InterpreterFrom::Manifest, ""),
            (record.as_str(), "/opt/b/python", InterpreterFrom::Given, "/opt/b/python"),
            ("WHY=mode /data", "/opt/b/python", InterpreterFrom::Given, "/opt/b/python"),
            ("RECORD=missing\n/opt/a\n", "/opt/b/python", InterpreterFrom::Given, "/opt/b/python"),
        ] {
            let runner = answer(1, 0, record);
            let run = planned(&runner, Some(choice(false)), given).expect("a run");
            assert_eq!(run.code.interpreter, from, "{record}");
            assert_eq!(run.code.folder, folder());
            assert!(run.code.listed && !run.code.build);
            let mut argv = vec!["model".to_string()];
            push_interpreter(&mut argv, &run.plugin_python, true).expect("valid");
            let expected = match end {
                "" => vec!["model", NO_RECORDED_PYTHON_FLAG],
                python => vec!["model", "--plugin-python", python],
            };
            assert_eq!(argv, expected, "{record}");
            // One command, with the folder as a word of its own.
            let sent = runner.1.lock().unwrap().clone();
            assert_eq!(sent, [format!("sh -c '{RECORD_SCRIPT}' sh {}", folder())]);
        }
        let mut argv = Vec::new();
        push_interpreter(&mut argv, "", false).expect("valid");
        assert!(argv.is_empty(), "a run without a code folder says nothing");
    }

    #[test]
    fn a_recorded_path_is_written_as_the_clis_path_writes_it() {
        for (recorded, written) in [
            (PYTHON, PYTHON),
            ("/opt//envs/./a/python", "/opt/envs/a/python"),
            ("//opt/a/../python", "//opt/a/../python"),
            ("///opt/python", "/opt/python"),
        ] {
            assert_eq!(as_path(recorded), written, "{recorded}");
        }
    }

    #[test]
    fn a_rerun_takes_no_record() {
        let mut request = request(None, json!([format!("code_dir={}", folder())]));
        request.no_recorded_python = true;
        let runner = answer(1, 0, &format!("RECORD=1\n{PYTHON}\n"));
        let run = code_run(&runner, &request, &declared(), "").expect("planned").expect("code");
        assert_eq!((run.plugin_python.as_str(), run.code.listed), ("", false));
        assert_eq!(run.code.interpreter, InterpreterFrom::Manifest);
        assert_eq!(run.code.url, "https://github.com/example-lab/example-model.git");
        assert_eq!((run.code.commit.as_str(), run.code.package.as_str()), (COMMIT, ""));
    }

    #[test]
    fn a_plan_runs_only_the_code_its_overrides_were_checked_with() {
        let recorded = |path: &str| answer(1, 1, &format!("RECORD=1\n{path}\n"));
        // The check asks what the plan asks, and gets the same options and interpreter.
        let runner = recorded(PYTHON);
        let checked = chosen_run(&runner, &choice(true), ROOT, "").expect("a run");
        assert_eq!(planned(&runner, Some(choice(true)), ""), Ok(checked.clone()));
        let sent = runner.1.lock().unwrap().clone();
        assert!(sent.len() == 2 && sent[0] == sent[1], "{sent:?}");
        let mut request = request(Some(choice(true)), json!([]));
        let extras = with_code(&request, ROOT).expect("valid").values["extras"].clone();
        assert_eq!(json!(checked.code.options()), extras);

        request.checked_code = Some(CheckedCode {
            folder: checked.code.folder.clone(),
            plugin_python: checked.plugin_python.clone(),
        });
        let run = |runner: &Fake, request: &RunPlanRequest, root: &str, given: &str| {
            code_run(runner, &with_code(request, root)?, &declared(), given)
        };
        assert_eq!(run(&runner, &request, ROOT, ""), Ok(Some(checked)));
        let stale = |runner: &Fake, request: &RunPlanRequest, root: &str, given: &str| {
            let error = run(runner, request, root, given).unwrap_err();
            assert!(error.contains("Check the overrides again"), "{error}");
        };
        stale(&recorded("/opt/envs/model-b/bin/python"), &request, ROOT, "");
        stale(&answer(1, 1, "RECORD=0"), &request, ROOT, "");
        stale(&runner, &request, "/data/other/runs", "");
        stale(&runner, &request, ROOT, "/opt/b/python");
        // Checked while nothing was recorded, and a record is there now.
        request.checked_code.as_mut().expect("set").plugin_python = String::new();
        stale(&runner, &request, ROOT, "");
        assert!(run(&answer(1, 1, "RECORD=0"), &request, ROOT, "").is_ok());
    }

    #[test]
    fn a_state_the_app_cannot_vouch_for_stops_the_plan() {
        let build = Some(choice(true));
        let missing = planned(&answer(0, 0, "RECORD=0"), Some(choice(false)), "").unwrap_err();
        assert!(missing.contains("is not a git clone. Clone it first"), "{missing}");
        let unbuilt = planned(&answer(1, 0, "RECORD=0"), build.clone(), "").unwrap_err();
        assert!(unbuilt.contains("holds no build. Build the code first"), "{unbuilt}");
        assert!(planned(&answer(1, 1, "RECORD=0"), build, "").expect("built").code.build);
        let timeout = Fake(Err("The server did not answer in time.".into()), Mutex::default());
        let cut = fake("\ncoperceive-model-code\nCLONE=1\nBUILT=0\nRECORD=1\n/opt/a");
        let odd = answer(1, 0, "SOMETHING=else");
        for (runner, why) in [
            (timeout, "did not answer in time. Check the connection"),
            (cut, "not complete"),
            (odd, "not complete"),
            (fake(""), "not complete"),
        ] {
            let error = planned(&runner, Some(choice(false)), "").unwrap_err();
            assert!(error.contains(why) && error.contains("the plan stops"), "{error}");
        }
        let long = format!("RECORD=1\n/{}\n", "a".repeat(4096));
        for (record, why) in [
            ("WHY=owner /data/x", "/data/x is owned by another account"),
            ("RECORD=1\n/opt/\u{fffd}/python\n", ".python is not UTF-8 text"),
            (long.as_str(), ".python is not one line"),
        ] {
            let error = planned(&answer(1, 0, record), Some(choice(false)), "").unwrap_err();
            assert!(error.contains(why) && error.contains("Plugin interpreter field"), "{error}");
        }
        // The interpreter left the server after it was recorded: no job is planned for it.
        for (state, why) in [
            ("missing", format!("--plugin-python: no interpreter at {PYTHON}. ")),
            ("not-executable", format!("--plugin-python: {PYTHON} is not executable. ")),
        ] {
            let runner = answer(1, 0, &format!("RECORD={state}\n{PYTHON}\n"));
            let error = planned(&runner, Some(choice(false)), "").unwrap_err();
            assert!(error.starts_with(&why), "{error}");
            assert!(error.contains("Plugin interpreter field"), "{error}");
        }
    }

    #[test]
    fn the_confirmations_facts_are_those_of_the_run_line() {
        let run = planned(&answer(1, 0, "RECORD=0"), Some(choice(false)), "").expect("a run");
        let facts = |options: &[&str]| {
            let words = options.iter().flat_map(|word| ["--option", *word]).map(String::from);
            let plan = RunPlan {
                code: Some(run.code.clone()),
                argv: words.collect(),
                ..RunPlan::default()
            };
            let facts = code_facts(&plan).expect("a run of a clone folder");
            assert_eq!(facts.code, run.code);
            (facts.allow_partial_weights, facts.trust_checkpoint_pickle)
        };
        assert_eq!(facts(&["code_package=example_pkg"]), (false, false));
        assert_eq!(facts(&["allow_partial_weights=Yes"]), (true, false));
        assert_eq!(facts(&["trust_checkpoint_pickle= TRUE "]), (false, true));
        // The last value of an option is the one the run takes; other text is not an option.
        let twice = ["trust_checkpoint_pickle=1", "trust_checkpoint_pickle=false"];
        assert_eq!(facts(&twice), (false, false));
        let mut plan = RunPlan { code: Some(run.code.clone()), ..RunPlan::default() };
        plan.argv = vec!["trust_checkpoint_pickle=true".to_string()];
        assert!(!code_facts(&plan).expect("facts").trust_checkpoint_pickle);
        assert_eq!(code_facts(&RunPlan::default()), None);
        // The page reads one flat record.
        let sent = serde_json::to_value(code_facts(&plan)).expect("serialize");
        assert_eq!((&sent["commit"], &sent["plugin_python"]), (&json!(COMMIT), &json!("")));
    }

    #[test]
    fn a_run_without_a_code_folder_asks_the_server_nothing() {
        let runner = answer(1, 1, "RECORD=0");
        for (extras, options) in [
            (json!([]), declared()),
            (json!(["code_dir="]), declared()),
            // Another plugin's option of the same name is not a clone folder.
            (json!(["code_dir=/opt/x"]), vec!["code_dir".to_string()]),
        ] {
            assert_eq!(code_run(&runner, &request(None, extras), &options, ""), Ok(None));
        }
        assert!(runner.1.lock().unwrap().is_empty());
        let odd = request(None, json!(["code_dir=/opt/x"]));
        let error = code_run(&runner, &odd, &declared(), "").unwrap_err();
        assert!(error.contains("must be the clone folder"), "{error}");
    }

    #[test]
    fn a_plan_is_held_to_the_registration_it_was_made_from() {
        let run = planned(&answer(1, 0, "RECORD=0"), Some(choice(false)), "").expect("a run");
        let saved = |package: &str, python: Option<&str>| SavedCode {
            url: run.code.url.clone(),
            commit: COMMIT.to_string(),
            package: package.to_string(),
            python: python.map(String::from),
            setup: None,
            report: None,
        };
        let held = |list: &[SavedCode]| still_registered(list, Some(&run.code));
        assert_eq!(held(&[saved("example_pkg", Some(PYTHON))]), Ok(()));
        let gone = held(&[]).unwrap_err();
        assert!(gone.contains("is no longer in this server's list"), "{gone}");
        for changed in [saved("other", Some(PYTHON)), saved("example_pkg", None)] {
            let error = held(&[changed]).unwrap_err();
            assert!(error.contains("has another package or interpreter"), "{error}");
        }
        assert_eq!(still_registered(&[], None), Ok(()));
        let typed = PlanCode { listed: false, ..run.code.clone() };
        assert_eq!(still_registered(&[], Some(&typed)), Ok(()));
    }

    #[test]
    fn a_saved_plan_whose_line_and_code_disagree_is_refused() {
        let run = planned(&answer(1, 1, "RECORD=0"), Some(choice(true)), "").expect("a run");
        let mut plan = RunPlan {
            code: Some(run.code.clone()),
            model_options: declared(),
            ..RunPlan::default()
        };
        plan.pipeline.source = "builtin".to_string();
        let code_dir = format!("code_dir={}", folder());
        plan.argv = [
            "model", "run", "--option", &code_dir, "--option", "code_package=example_pkg",
            "--option", "code_build=true", NO_RECORDED_PYTHON_FLAG,
        ]
        .map(String::from)
        .to_vec();
        assert_eq!(check_code_words(&plan), Ok(()));
        let edits: [fn(&mut RunPlan); 8] = [
            |plan| plan.code = None,
            |plan| plan.code.as_mut().unwrap().build = false,
            |plan| plan.code.as_mut().unwrap().package = "other".into(),
            |plan| plan.code.as_mut().unwrap().url.push('x'),
            |plan| plan.code.as_mut().unwrap().commit = "f".repeat(40),
            |plan| plan.plugin_python = PYTHON.into(),
            |plan| drop(plan.argv.pop()),
            |plan| plan.argv.push("--no-cache".into()),
        ];
        for (at, edit) in edits.iter().enumerate() {
            let mut edited = plan.clone();
            edit(&mut edited);
            let error = check_code_words(&edited).expect_err(&format!("edit {at}"));
            assert!(error.contains("Rebuild this plan"), "{error}");
        }
        // A plan without a code folder, and an older one, stay as they are.
        assert_eq!(check_code_words(&RunPlan::default()), Ok(()));
    }

    /// The script itself, run by the local shell on the shared states of the record.
    #[test]
    #[cfg(unix)]
    fn each_shared_state_of_the_record_is_read_as_the_cli_reads_it() {
        use std::os::unix::fs::{symlink, PermissionsExt};
        struct Local;
        impl RemoteRunner for Local {
            fn run(
                &self,
                cmd: &str,
                _: Duration,
                _: Option<&str>,
            ) -> Result<CommandResult, String> {
                let done = std::process::Command::new("sh").arg("-c").arg(cmd).output();
                let done = done.map_err(|error| error.to_string())?;
                Ok(CommandResult {
                    success: done.status.success(),
                    stdout: String::from_utf8_lossy(&done.stdout).to_string(),
                    stderr: String::from_utf8_lossy(&done.stderr).to_string(),
                })
            }
        }
        for unwanted in ['\'', '!', '\n', '\\'] {
            assert!(!RECORD_SCRIPT.contains(unwanted), "{unwanted:?}");
        }
        let vectors: Value = serde_json::from_str(include_str!(
            "../../tests/fixtures/model_code/vectors.json"
        ))
        .expect("the shared cases");
        let base = std::env::temp_dir().join(format!("coperceive-record-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        let mode = |path: &std::path::Path, mode: u64| {
            let mode = std::fs::Permissions::from_mode(mode as u32);
            std::fs::set_permissions(path, mode).expect("a mode");
        };
        let mut read = Vec::new();
        for (at, case) in vectors["records"].as_array().expect("records").iter().enumerate() {
            let owner = base.join(format!("{at}/coperceive-models/github.com/example-lab"));
            let clone = owner.join("example-model").join(COMMIT);
            std::fs::create_dir_all(clone.join(".git")).expect("a clone");
            for above in clone.ancestors().skip(1).take(4) {
                mode(above, 0o755);
            }
            let record = std::path::PathBuf::from(format!("{}.python", clone.display()));
            // The interpreter a record of `{interpreter}` names, in the state the case gives.
            let python = base.join(format!("{at}/interpreter"));
            match case["interpreter"].as_str() {
                Some("folder") => std::fs::create_dir(&python).expect("a folder"),
                Some(state @ ("runs" | "not_executable")) => {
                    std::fs::write(&python, "").expect("an interpreter");
                    mode(&python, if state == "runs" { 0o755 } else { 0o644 });
                }
                Some("missing") | None => {}
                other => panic!("an interpreter state this test does not know: {other:?}"),
            }
            let python = python.to_str().expect("a plain path").to_string();
            let elsewhere = base.join(format!("{at}/elsewhere"));
            let link = case["kind"] == "link";
            if case["kind"] == "dir" {
                std::fs::create_dir(&record).expect("a folder");
            } else if let Some(text) = case["text"].as_str() {
                let written = if link { &elsewhere } else { &record };
                let text = text.replace("{interpreter}", &python);
                std::fs::write(written, text).expect("a record");
                mode(written, case["mode"].as_u64().expect("a mode"));
                if link {
                    symlink(&elsewhere, &record).expect("a link");
                }
            }
            mode(&owner, case["owner_mode"].as_u64().unwrap_or(0o755));
            let folder = clone.to_str().expect("a plain path").to_string();
            let answer = read_record(&Local, &folder, true);
            let ignored = read_record(&Local, &folder, false).map(|state| state.python);
            read.push((case.clone(), record, owner, python, answer, ignored));
        }
        std::fs::remove_dir_all(&base).expect("clean up");
        assert!(read.len() >= 16);
        for (case, record, owner, interpreter, answer, ignored) in read {
            let name = &case["name"];
            let filled = |key: &str| {
                case[key].as_str().map(|text| text.replace("{interpreter}", &interpreter))
            };
            assert_eq!(ignored, Ok(None), "{name}");
            if let Some(refused) = filled("refused") {
                let error = answer.err().unwrap_or_default();
                assert!(error.starts_with(&format!("{refused}. ")), "{name}: {error}");
                continue;
            }
            match case["why"].as_str() {
                Some(why) => {
                    let why = why
                        .replace("{record}", &record.display().to_string())
                        .replace("{owner}", &owner.display().to_string());
                    let error = answer.err().unwrap_or_default();
                    assert!(error.starts_with(&record_refused(&why)), "{name}: {error}");
                }
                None => {
                    let state = answer.unwrap_or_else(|error| panic!("{name}: {error}"));
                    assert!(state.cloned && !state.built, "{name}");
                    assert_eq!(state.python, filled("python"), "{name}");
                }
            }
        }
    }
}
