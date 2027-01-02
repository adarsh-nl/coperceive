// SPDX-License-Identifier: Apache-2.0
//! The job spec of a run the app submits (docs/spec/repro-card.md, "Version 2").
//!
//! `coperceive model run --slurm` writes `<run id>.job.json` beside its job script, and
//! `repro export --capsule` puts it into a capsule as the `job` block. This module makes the
//! same block for a job script of the app, with renderer `app`: every value is read from the
//! saved plan and from the script rendered from it, never from the form. The parity cases hold
//! it to the CLI's spec of the same request (tests/fixtures/plan_parity/app_job_specs.json).
//!
//! The run line and the `#SBATCH` header are read word by word against closed lists. A flag, an
//! option or a value that the format, or this module, does not know gives no job spec and one
//! line that says which, so a flag added to the app's run line later is never dropped silently.
//! The script and the submission are the same either way.
//!
//! The files reach the cluster in the step that makes the log folder before the job is
//! submitted ([`files_script`]): no other connection is opened, and the job script stays the
//! text it hashes.

use std::collections::BTreeMap;

use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::hpc::{EnvironmentKind, ServerProfile};
use crate::job_submit::{SubmissionPreview, SubmitOptions};
use crate::model_code_plan::NO_RECORDED_PYTHON_FLAG;
use crate::run_plan::{
    quoted_command_with, strip_output_dir, RunPlan, CAPTURE_FLAG, CAPTURE_MAX_BYTES_FLAG,
};
use crate::ssh::shell_quote;

/// Written on the cluster by the run's own python (tests/test_app_job_spec.py runs it).
const FILES_CODE: &str = include_str!("job_spec_files.py");
/// `JOB_SPEC_LIMIT` in coperceive/repro/capsule_export.py: a larger one is never read.
const SPEC_LIMIT: usize = 1 << 20;
/// The flags of the app's run line that take a value and that the format has a place for.
/// `--option` is read apart, because it is given once for each option, and so are the two
/// flags of the feature capture, because the budget goes with the flag before it.
const RUN_FLAGS: [&str; 12] = [
    "--manifest",
    "--scenes",
    "--out",
    "--run-id",
    "--work",
    "--model",
    "--raw-root",
    "--media-root",
    "--protocol",
    "--scene-ids",
    "--perturb",
    "--plugin-python",
];
/// The header lines of the app's script: recorded, the same for every app job, or made from
/// the recorded time limit (`signal`).
const HEADER_KEYS: [&str; 13] = [
    "job-name",
    "partition",
    "gres",
    "cpus-per-task",
    "mem",
    "time",
    "signal",
    "constraint",
    "account",
    "qos",
    "output",
    "error",
    "mail-type",
];

/// What the save step read on the cluster for the job spec: the commit of the coperceive the
/// run imports (None when it is no git checkout) and what the time estimate was made of.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct JobFacts {
    #[serde(default)]
    pub coperceive_commit: Option<String>,
    #[serde(default)]
    pub samples: Option<u64>,
    /// Every model the job runs, dependencies first; empty when the cluster's listing does
    /// not report the seconds of one of them.
    #[serde(default)]
    pub models: Vec<ModelSeconds>,
    /// Every option value that is spelled as a path (`/...` or `~...`), and what it is on the
    /// cluster: `dir`, `file` or `missing`.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub option_paths: Vec<(String, String)>,
    /// What the run will record of its repair; None without one, or when the cluster's
    /// coperceive did not say.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub repair: Option<RepairRecord>,
}

/// `provenance.repair` of a run: the method, its version and all its options as it checked them.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct RepairRecord {
    pub name: String,
    pub version: String,
    pub options: BTreeMap<String, String>,
}

/// The seconds one model's manifest states (`resources`).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct ModelSeconds {
    pub model: String,
    pub staging_s: f64,
    pub conversion_s: f64,
    pub per_sample_s: f64,
}

/// Why there is no job spec, and what gives one.
struct NoSpec(String, &'static str);

const REBUILD: &str = "plan the run again in New evaluation or New experiment without it";
const CHANGE: &str = "change that value and plan the run again";

/// The one line of a run without a job spec, in the words of `_note` in
/// coperceive/models/jobspec.py. Without its spec a run with a repair gets no capsule at all.
fn no_spec_note(plan: &RunPlan, reason: &str, remedy: &str) -> String {
    let name = format!("{}.job.json", plan.id);
    let loss = if plan.repair.is_some() {
        format!("no capsule of this run can be written: a capsule takes the repair from {name}")
    } else {
        "only a capsule of this run cannot be used to run it again".to_string()
    };
    format!(
        "no {name} written: {reason}. The script is complete and is not affected; {loss}. To \
         get one, {remedy}."
    )
}

/// The job spec of `preview`'s script and a line to show with it (empty when there is nothing
/// to say), or the one line that says why there is none.
pub(crate) fn job_spec(
    profile: &ServerProfile,
    plan: &RunPlan,
    options: &SubmitOptions,
    preview: &SubmissionPreview,
) -> Result<(String, String), String> {
    build(profile, plan, options, preview)
        .map_err(|NoSpec(reason, remedy)| no_spec_note(plan, &reason, remedy))
}

fn no<T>(reason: impl Into<String>, remedy: &'static str) -> Result<T, NoSpec> {
    Err(NoSpec(reason.into(), remedy))
}

/// The values of the run line: one for each flag, and the model options in their order.
struct RunLine<'a> {
    flags: BTreeMap<&'a str, &'a str>,
    options: Vec<(&'a str, &'a str)>,
    /// The run saves feature maps, within this budget in bytes (None is the default one).
    capture: Option<Option<u64>>,
    /// The repair method and its options in their order.
    repair: Option<(&'a str, Vec<(&'a str, &'a str)>)>,
}

impl<'a> RunLine<'a> {
    fn get(&self, flag: &str) -> &'a str {
        self.flags.get(flag).copied().unwrap_or("")
    }

    /// Takes one word of `repair_words`: the method once, then each option once, as a rerun
    /// writes them again.
    fn push_repair(&mut self, word: &'a str) -> bool {
        if let Some(name) = word.strip_prefix("--repair=") {
            return self.repair.replace((name, Vec::new())).is_none();
        }
        let option = word.strip_prefix("--repair-option=").and_then(|text| text.split_once('='));
        match (&mut self.repair, option) {
            (Some((_, given)), Some((name, value))) if given.iter().all(|(known, _)| *known != name) => {
                given.push((name, value));
                true
            }
            _ => false,
        }
    }
}

fn run_line(argv: &[String]) -> Result<RunLine<'_>, NoSpec> {
    let start = argv
        .windows(2)
        .position(|pair| pair[0] == "model" && pair[1] == "run");
    let mut words = argv[start.map_or(argv.len(), |at| at + 2)..]
        .iter()
        .map(String::as_str);
    let mut line =
        RunLine { flags: BTreeMap::new(), options: Vec::new(), capture: None, repair: None };
    let mut no_record = 0;
    while let Some(word) = words.next() {
        if word == NO_RECORDED_PYTHON_FLAG {
            no_record += 1;
            continue;
        }
        // The repair follows the fault spec, and the capture is where `push_capture` puts it:
        // once, its budget right behind it, and only the interpreter's words after it. A rerun
        // writes both there again.
        let ended = no_record > 0 || line.flags.contains_key("--plugin-python");
        let repair = word.starts_with("--repair");
        let faulted = line.flags.contains_key("--perturb");
        if repair && faulted && line.capture.is_none() && !ended && line.push_repair(word) {
            continue;
        }
        let placed = match word {
            _ if repair => false,
            CAPTURE_FLAG => line.capture.is_none() && !ended,
            CAPTURE_MAX_BYTES_FLAG => line.capture == Some(None) && !ended,
            "--plugin-python" => true,
            _ => line.capture.is_none() && line.repair.is_none(),
        };
        let known =
            matches!(word, "--option" | CAPTURE_MAX_BYTES_FLAG) || RUN_FLAGS.contains(&word);
        let value = if known { words.next() } else { None };
        let kept = match value {
            _ if !placed => false,
            Some(value) if word == CAPTURE_MAX_BYTES_FLAG => {
                line.capture = capture_budget(value).map(Some);
                line.capture.is_some()
            }
            Some(value) if word == "--option" => match value.split_once('=') {
                Some((name, text)) if line.options.iter().all(|(given, _)| *given != name) => {
                    line.options.push((name, text));
                    true
                }
                _ => false,
            },
            Some(value) => line.flags.insert(word, value).is_none(),
            None if word == CAPTURE_FLAG => {
                line.capture = Some(None);
                true
            }
            None => false,
        };
        if !kept {
            return no(
                format!(
                    "the run line passes {word:?} in a way this app has no place for in the \
                     capsule format"
                ),
                REBUILD,
            );
        }
    }
    // The format has no field for this word, and needs none: as in the CLI's spec, a clone
    // folder (`option-code_dir`) without a `plugin_python` binding says the same, and a rerun
    // writes the word again. Any other use of it would be lost, so it gives no spec.
    let code_dir = line.options.iter().any(|(name, folder)| *name == "code_dir" && !folder.is_empty());
    let said = code_dir && line.get("--plugin-python").is_empty();
    if no_record > usize::from(said) {
        return no(
            format!(
                "the run line passes {NO_RECORDED_PYTHON_FLAG:?} in a way this app has no place \
                 for in the capsule format"
            ),
            REBUILD,
        );
    }
    Ok(line)
}

/// The bytes of `--capture-max-bytes`: a whole number above 0, spelled as the app and the CLI
/// write it, because a rerun writes it that way again.
fn capture_budget(text: &str) -> Option<u64> {
    text.parse().ok().filter(|bytes: &u64| *bytes > 0 && bytes.to_string() == text)
}

/// The `#SBATCH --key=value` lines of `script`; one that is not in [`HEADER_KEYS`], or is
/// there twice, asks the scheduler for something the format cannot say.
fn header(script: &str) -> Result<BTreeMap<&str, &str>, NoSpec> {
    let mut found = BTreeMap::new();
    for line in script.lines().filter(|line| line.starts_with("#SBATCH")) {
        let pair = line
            .strip_prefix("#SBATCH --")
            .and_then(|rest| rest.split_once('='))
            .filter(|(key, _)| HEADER_KEYS.contains(key));
        if !pair.is_some_and(|(key, value)| found.insert(key, value).is_none()) {
            return no(
                format!("the job script's header has the line {line:?}, which the capsule format has no field for"),
                REBUILD,
            );
        }
    }
    Ok(found)
}

/// `value` when `fits`, else the reason in the CLI's words (`_unfit`).
fn fitting<'a>(what: &str, value: &'a str, fits: fn(&str) -> bool) -> Result<&'a str, NoSpec> {
    if fits(value) {
        return Ok(value);
    }
    no(
        format!("{what} is {value:?}, which the capsule format cannot hold (it looks like a path or an address, is too long or empty, or has a character the format refuses)"),
        CHANGE,
    )
}

fn build(
    profile: &ServerProfile,
    plan: &RunPlan,
    options: &SubmitOptions,
    preview: &SubmissionPreview,
) -> Result<(String, String), NoSpec> {
    let line = run_line(&plan.argv)?;
    if plan.environment.kind == EnvironmentKind::Container {
        return no(
            "the job runs in a container, and the capsule format has no field for its image",
            "plan it with a server profile that runs without a container",
        );
    }
    if plan.environment_from_override {
        return no(
            "the run has its own environment instead of the server profile's, and the capsule \
             format records only the modules of one",
            "plan it with the server profile's environment",
        );
    }
    // The run line of the script is the plan's, so what was read above is what runs.
    let mut command = plan.argv.clone();
    strip_output_dir(&mut command);
    let expected = quoted_command_with(&command, &[("--work", "\"$SCRATCH_DIR/work\"")]);
    if !preview.script.lines().any(|text| text == expected) {
        return no("the job script does not pass the plan's run line as it is", REBUILD);
    }

    let header = header(&preview.script)?;
    let mut left_out = Vec::new();
    for (key, own, usual) in [
        ("account", &options.account, &profile.defaults.account),
        ("qos", &options.qos, &profile.defaults.qos),
    ] {
        if !header.contains_key(key) {
            continue;
        }
        if own.as_deref().is_some_and(|own| !own.trim().is_empty() && Some(own) != usual.as_deref()) {
            return no(
                format!("the run has its own --{key}, and the capsule format has no field for it"),
                "submit it with the server profile's",
            );
        }
        left_out.push(format!("--{key}"));
    }
    if plan.environment.wheelhouse.as_deref().is_some_and(|folder| !folder.is_empty()) {
        left_out.push("the wheelhouse".to_string());
    }
    let number = |key: &str, unit: &str| -> Result<u32, NoSpec> {
        let text = header.get(key).copied().unwrap_or("nothing");
        match text.strip_suffix(unit).and_then(|digits| digits.parse::<u32>().ok()) {
            Some(count) if count > 0 => Ok(count),
            _ => no(
                format!("--{key} is {text}, and the capsule format needs a whole number there ({key}=8{unit}, for example)"),
                "set it in the server profile and plan the run again",
            ),
        }
    };
    let Some(time) = crate::repro::card_time_limit(&preview.walltime) else {
        return no(format!("the time limit {:?} is not a Slurm duration", preview.walltime), CHANGE);
    };
    let interpreter = plan.run_interpreter.clone().unwrap_or_default();
    let loaded: Vec<&str> = preview
        .script
        .lines()
        .filter_map(|text| text.strip_prefix("module load "))
        .flat_map(str::split_whitespace)
        .collect();
    let planned = &plan.environment.modules;
    if let Some(other) = loaded.iter().find(|name| !planned.iter().any(|known| known == *name)) {
        return no(format!("the job loads the module {other:?}, which the plan does not name"), REBUILD);
    }
    let modules: Vec<&str> = loaded
        .iter()
        .copied()
        .filter(|name| Some(*name) != interpreter.module.as_deref())
        .collect();
    let segments: Vec<&str> = match profile.scratch_template.trim_end_matches('/').strip_prefix('/') {
        Some(rest) => rest.split('/').collect(),
        None => Vec::new(),
    };
    if segments.is_empty() || segments.len() > 16 || !segments.iter().all(|part| is_segment(part)) {
        return no(
            format!(
                "the server profile's scratch folder {:?} cannot be stored as path segments",
                profile.scratch_template
            ),
            "set one that starts with '/' and has no empty or '.' part, and plan the run again",
        );
    }
    let facts = plan.job_facts.clone().unwrap_or_default();
    let seconds_fit = facts.models.iter().all(|part| {
        [part.staging_s, part.conversion_s, part.per_sample_s]
            .iter()
            .all(|seconds| seconds.is_finite() && *seconds >= 0.0)
    });
    let samples = match facts.samples {
        Some(samples) if !facts.models.is_empty() && seconds_fit => samples,
        _ => {
            return no(
                "the plan does not record the samples of the scenes and the model's seconds \
                 that its time estimate comes from (an earlier version of the app saved it, or \
                 the cluster could not count them)",
                "plan the run again in New evaluation or New experiment",
            )
        }
    };

    // One binding for every path, in the CLI's order; no path is kept, only its kind and the
    // last part of a file's.
    let folder = |name: &str| binding(name, "dir", "");
    let mut bindings = vec![
        binding("manifest", "file", line.get("--manifest")),
        folder("scenes"),
        folder("out"),
        binding("python", "interpreter", interpreter.python.as_deref().unwrap_or("")),
        folder("logs"),
        folder("results"),
        folder("coperceive"),
    ];
    for (flag, name, kind) in [
        ("--raw-root", "raw", "dir"),
        ("--media-root", "media-1", "dir"),
        ("--plugin-python", "plugin_python", "interpreter"),
    ] {
        if !line.get(flag).is_empty() {
            bindings.push(binding(name, kind, line.get(flag)));
        }
    }
    let mut rows = Vec::new();
    for (name, value) in &line.options {
        fitting("the name of a model option", name, is_option_name)?;
        let kind = if *name == "checkpoint" && *value == plan.checkpoint.path {
            if plan.checkpoint.kind == "folder" { "dir" } else { "file" }
        } else if value.starts_with(['/', '~']) {
            let found = facts.option_paths.iter().find(|(path, _)| path.as_str() == *value);
            match found.map(|(_, kind)| kind.as_str()) {
                Some(kind @ ("dir" | "file")) => kind,
                _ => {
                    return no(
                        format!(
                            "option {name} is {value:?}, a path that does not exist on the \
                             cluster, so it cannot be recorded as a file or as a folder"
                        ),
                        "give a path that exists there, or a value that is not spelled as an \
                         absolute or '~' path, and plan the run again",
                    )
                }
            }
        } else {
            rows.push(json!({"name": name, "value": fitting(&format!("option {name}"), value, is_option_text)?}));
            continue;
        };
        let key = format!("option-{name}");
        rows.push(json!({"name": name, "value": {"binding": key}}));
        bindings.push(binding(&key, kind, value));
    }

    let repair = match &line.repair {
        None => None,
        Some((name, given)) => {
            let Some(found) = facts.repair.as_ref().filter(|found| found.name == *name) else {
                return no(
                    format!(
                        "this run uses --repair, and the plan does not record the version and the \
                         checked options of {name:?} (an earlier version of the app saved it, or \
                         the cluster's coperceive did not say)"
                    ),
                    "update coperceive on the cluster if it is older, and plan the run again",
                );
            };
            let row = |name: &str, value: &str| -> Result<Value, NoSpec> {
                fitting("the name of a repair option", name, is_name)?;
                let value = fitting(&format!("repair option {name}"), value, is_option_text)?;
                Ok(json!({"name": name, "value": value}))
            };
            let options: Result<Vec<Value>, NoSpec> =
                found.options.iter().map(|(name, value)| row(name, value)).collect();
            let given: Result<Vec<Value>, NoSpec> =
                given.iter().map(|(name, value)| row(name, value)).collect();
            Some(json!({
                "name": fitting("the repair method", name, is_name)?,
                "version": fitting("the repair method's version", &found.version, is_label)?,
                "options": options?,
                "given": given?,
            }))
        }
    };
    let mut flags = json!({
        "evaluate": plan.evaluate,
        "eval_protocol": line.flags.get("--protocol"),
        "cache": true,
        "hash_inputs": false,
        "auto_dependencies": true,
        "force": false,
        "frame_timeout_s": null,
        "run_timeout_s": null,
    });
    if !plan.eval_preset.is_empty() {
        flags["eval_preset"] = json!(fitting("the evaluation preset", &plan.eval_preset, is_name)?);
    }
    // Absent without the capture, as in the CLI's spec.
    if let Some(max_bytes) = line.capture {
        flags["capture"] = json!({"max_bytes": max_bytes});
    }
    for scene in &plan.scene_ids {
        fitting("a selected scene id", scene, is_name)?;
    }
    for name in modules.iter().chain(&interpreter.module.as_deref()) {
        fitting("a module", name, is_label)?;
    }
    let label = |what: &str, value: &Option<String>| -> Result<Value, NoSpec> {
        value.as_deref().map_or(Ok(Value::Null), |text| fitting(what, text, is_label).map(Value::from))
    };
    let usual_gres = plan.gres.as_deref().filter(|text| !text.trim().is_empty());
    let given = |text: &Option<String>| text.as_deref().is_some_and(|text| !text.trim().is_empty());
    let perturbation = match line.flags.get("--perturb") {
        None => Value::Null,
        Some(text) => {
            let canonical = is_fault_text(text) && crate::experiment_plan::canonical_fault_text(text);
            if !canonical {
                return no(
                    "the fault spec (perturbation) is not a text the capsule format can hold: it \
                     is not laid out as coperceive writes one, or an id in it looks like a path, \
                     an account or an address",
                    CHANGE,
                );
            }
            Value::from(*text)
        }
    };
    let commit = facts.coperceive_commit.filter(|text| is_commit(text));
    let estimate: Vec<Value> = facts
        .models
        .iter()
        .map(|part| {
            json!({"model": part.model, "source": "manifest", "staging_s": part.staging_s,
                   "conversion_s": part.conversion_s, "per_sample_s": part.per_sample_s})
        })
        .collect();
    let mut job = json!({
        "kind": "model-run",
        "renderer": {"name": "app", "coperceive_commit": commit},
        "run_id": plan.id,
        "model": fitting("the model", line.get("--model"), is_name)?,
        "scene_ids": if plan.scene_ids.is_empty() { Value::Null } else { json!(plan.scene_ids) },
        "agents": null,
        "source": null,
        "options": rows,
        "flags": flags,
        "perturbation": perturbation,
        "slurm": {
            "job_name": preview.job_name,
            "partition": fitting("the partition", &preview.partition, is_name)?,
            "gres": label("the GPU request", &preview.gres)?,
            // The run's own request is one that is not the plan's default.
            "own_gres": preview.gres.as_deref() != usual_gres,
            "constraint": label("the node features", &preview.constraint)?,
            "own_constraint": given(&options.constraint),
            "cpus": number("cpus-per-task", "")?,
            "mem_gb": number("mem", "G")?,
            "time": time,
            "modules": modules,
            "interpreter_module": interpreter.module,
            "scratch_template": segments,
            "estimate": {"samples": samples, "models": estimate},
        },
        "bindings": bindings,
        "script_sha256": sha256_hex(preview.script.as_bytes()),
    });
    // Absent without a repair, as in the CLI's spec.
    if let Some(repair) = repair {
        job["repair"] = repair;
    }
    let text = match serde_json::to_string_pretty(&job) {
        Ok(text) if text.len() < SPEC_LIMIT => format!("{text}\n"),
        _ => return no("it would be over 1 MiB, which no capsule reads", "select fewer scenes"),
    };
    let note = if left_out.is_empty() {
        String::new()
    } else {
        format!(
            "The job spec leaves out {}, because the capsule format has no field for that. \
             Running the job again takes it from the server profile.",
            left_out.join(" and ")
        )
    };
    Ok((text, note))
}

/// A binding without its path, as `_binding` in coperceive/models/jobspec.py writes it: a
/// folder keeps no name, a file or an interpreter the last part of its path when it fits.
fn binding(name: &str, kind: &str, path: &str) -> Value {
    let last = path.rsplit('/').next().unwrap_or("");
    let hint = Some(last).filter(|last| kind != "dir" && is_name(last));
    json!({"name": name, "kind": kind, "role": null, "relative": null, "file_name": hint,
           "sha256": null})
}

// ---------------------------------------------------------------------------
// The files on the cluster
// ---------------------------------------------------------------------------

/// Where the job spec of `plan` lies: where the exporter looks for it when the run's output
/// folder is its predictions root (`capsule_argv`).
pub(crate) fn spec_path(plan: &RunPlan) -> String {
    format!("{}/.slurm/{}.job.json", plan.output_dir.trim_end_matches('/'), plan.id)
}

/// The login-node command that puts the job spec and its listing in place, for the start of the
/// step that makes the log folder. An earlier spec of the same plan is moved aside first, to
/// `<spec>.before`, because it describes another script; without a new spec that is all it does.
/// `<spec>.step` then holds `step`, the id of this one submission, for [`undo_files_script`].
/// Its exit status is never the step's, and `timeout` ends it before the step's own limit.
pub(crate) fn files_script(plan: &RunPlan, has_spec: bool, step: &str) -> String {
    let interpreter = plan.run_interpreter.clone().unwrap_or_default();
    let python = interpreter.python.filter(|_| has_spec).unwrap_or_default();
    let args = [
        spec_path(plan),
        python,
        interpreter.module.unwrap_or_default(),
        if has_spec { FILES_CODE.to_string() } else { String::new() },
        plan.output_dir.trim_end_matches('/').to_string(),
        step.to_string(),
    ];
    crate::ssh::bash_or_sh_module_script(
        "# coperceive-submit:job-spec",
        "mkdir -p -m 0700 -- \"$5\" && mkdir -p -m 0700 -- \"$5/.slurm\"\n\
         if [ -e \"$1\" ]; then mv -f -- \"$1\" \"$1.before\"; else rm -f -- \"$1.before\"; fi\n\
         printf \"%s\" \"$6\" >\"$1.step\"\n\
         if [ -n \"$2\" ]; then\n\
           if [ -n \"$3\" ] && [ -n \"$MOD\" ]; then \"$MOD\" load \"$3\" >/dev/null 2>&1 </dev/null || true; fi\n\
           printf \"\\n\"\n\
           if command -v timeout >/dev/null 2>&1; then\n\
             timeout -k 5 90 \"$2\" -B -c \"$4\" 2>/dev/null || echo \"JOB_SPEC_NOTE=the python that writes it failed or took over 90 seconds\"\n\
           else echo \"JOB_SPEC_NOTE=the login node has no timeout command to bound it with\"; fi\n\
         fi",
        &args.map(|arg| shell_quote(&arg)).join(" "),
        true,
    )
}

/// What [`files_script`]'s python reads on stdin: the spec's text, the submission's id and the
/// folders the listing is made from, as the run line names them.
pub(crate) fn files_request(plan: &RunPlan, text: &str, step: &str) -> Option<String> {
    let line = run_line(&plan.argv).ok()?;
    Some(
        json!({"text": text, "step": step, "out": plan.output_dir.trim_end_matches('/'),
               "manifest": line.get("--manifest"), "scenes": line.get("--scenes"),
               "raw": line.get("--raw-root")})
        .to_string(),
    )
}

/// The line to show when the cluster did not say that it wrote the files.
pub(crate) fn files_note(plan: &RunPlan, stdout: &str) -> Option<String> {
    if stdout.lines().any(|line| line.trim() == "JOB_SPEC=ok") {
        return None;
    }
    let reason = stdout
        .lines()
        .find_map(|line| line.trim().strip_prefix("JOB_SPEC_NOTE="))
        .unwrap_or("the cluster did not say that it was written");
    Some(no_spec_note(
        plan,
        &format!("the cluster refused or could not write it ({})", reason.trim_end_matches('.')),
        "correct that and submit the plan again",
    ))
}

/// Puts back what [`files_script`] moved aside, when the job was not submitted: the spec stays
/// that of the last script that was submitted. Without an earlier one, what was written for this
/// script is removed, and the folders when they are empty. When `<spec>.step` does not hold
/// `step`, that step never ran (the connection was lost before it) and nothing is touched. The
/// file goes first: a step that is still running writes no spec without it.
pub(crate) fn undo_files_script(plan: &RunPlan, step: &str) -> String {
    let spec = spec_path(plan);
    let stem = spec.trim_end_matches(".job.json");
    format!(
        "sh -c '# coperceive-submit:job-spec-undo\n\
         [ \"$(cat \"$1.job.json.step\" 2>/dev/null)\" = \"$3\" ] || exit 0\n\
         rm -f -- \"$1.job.json.step\" || exit 1\n\
         if [ -e \"$1.job.json.before\" ]; then mv -f -- \"$1.job.json.before\" \"$1.job.json\"\n\
         else rm -f -- \"$1.job.json\" \"$1.scenes.txt\" \"$1.raw.txt\" || exit 1\n\
           rmdir -- \"$2/.slurm\" \"$2\" 2>/dev/null || true; fi' sh {} {} {}",
        shell_quote(stem),
        shell_quote(plan.output_dir.trim_end_matches('/')),
        shell_quote(step)
    )
}

/// `sh` prints `JOB_SPEC=1` when the run at `plan` has its job spec: read before the capsule
/// command is shown, because a run with one needs no `--allow-no-job-spec`.
pub(crate) fn has_spec_script(plan: &RunPlan) -> String {
    format!(
        "sh -c '# coperceive-check:job-spec\nif [ -f \"$1\" ]; then echo JOB_SPEC=1; else echo JOB_SPEC=0; fi' sh {}",
        shell_quote(&spec_path(plan))
    )
}

// ---------------------------------------------------------------------------
// The rules of docs/spec/repro-card-v2.schema.json for the texts above
// (tests/fixtures/job_spec_rules/cases.json holds each to the schema)
// ---------------------------------------------------------------------------

fn plain(ch: char) -> bool {
    !(ch.is_control() || matches!(ch, '@' | '\\' | '\u{2028}' | '\u{2029}'))
}

/// `name`: one name without a path separator.
pub fn is_name(text: &str) -> bool {
    (1..=255).contains(&text.chars().count())
        && text.chars().all(|ch| plain(ch) && ch != '/')
        && !text.starts_with('~')
        && !text.starts_with(char::is_whitespace)
        && !text.ends_with(char::is_whitespace)
        && !matches!(text, "." | "..")
}

/// An option's text: no path, address or URL, and no control character.
pub fn is_option_text(text: &str) -> bool {
    let mut before = None;
    for ch in text.chars() {
        if !plain(ch) || (matches!(ch, '/' | '~') && !before.is_some_and(|ch: char| ch.is_ascii_alphanumeric())) {
            return false;
        }
        before = Some(ch);
    }
    text.chars().count() <= 2048 && !matches_any(text, &[ADDRESS])
}

/// `label`: the same, and not empty.
pub fn is_label(text: &str) -> bool {
    !text.is_empty() && is_option_text(text)
}

pub fn is_option_name(text: &str) -> bool {
    (1..=64).contains(&text.len())
        && text.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
}

/// One segment of `scratch_template`.
pub fn is_segment(text: &str) -> bool {
    (1..=255).contains(&text.len())
        && !matches!(text, "." | "..")
        && text.bytes().all(|b| b.is_ascii_alphanumeric() || b"_.${}-".contains(&b))
}

pub fn is_commit(text: &str) -> bool {
    text.len() == 40 && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

const ADDRESS: &str = r"[0-9]{1,3}(?:\.[0-9]{1,3}){3}:[0-9]";

/// `fault_text`: the free text rule, with the escapes canonical JSON writes. The schema's look
/// ahead is written here as patterns the text must not hold.
pub fn is_fault_text(text: &str) -> bool {
    const PATH: &str = r"(?:^|[^A-Za-z0-9]|\\[bfnrt]|\\u[0-9a-f]{4})(?:[/~]|\\\\)";
    const DRIVE: &str = r"(?:^|[^A-Za-z0-9]|\\[bfnrt]|\\u[0-9a-f]{4})[A-Za-z]:\\\\";
    const WHOLE: &str = r#"^(?:[^@\\\x00-\x1f\x7f-\x9f\x{2028}\x{2029}]|\\(?:["\\bfnrt]|u(?:00[01][0-9a-f]|007f|[1-9a-f][0-9a-f]{3}|0[1-9a-f][0-9a-f]{2}|00[89a-f][0-9a-f])))*$"#;
    text.chars().count() <= 2048
        && matches_any(text, &[WHOLE])
        && !matches_any(text, &[PATH, DRIVE, r"\\\\\\\\", ADDRESS])
}

fn matches_any(text: &str, patterns: &[&str]) -> bool {
    patterns
        .iter()
        .any(|pattern| Regex::new(pattern).expect("a fixed pattern").is_match(text))
}

/// SHA-256 of `data` in lower-case hex (FIPS 180-4), for `script_sha256` and for the files of
/// a copied feature map. The app has no crate for it of its own and the script is hashed here,
/// before anything is sent.
pub fn sha256_hex(data: &[u8]) -> String {
    #[rustfmt::skip]
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ];
    let mut sums: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
    ];
    let mut message = data.to_vec();
    message.push(0x80);
    while message.len() % 64 != 56 {
        message.push(0);
    }
    message.extend((data.len() as u64 * 8).to_be_bytes());
    for block in message.chunks_exact(64) {
        let mut words: Vec<u32> = block
            .chunks_exact(4)
            .map(|bytes| u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]))
            .collect();
        for at in 16..64 {
            let (a, b) = (words[at - 15], words[at - 2]);
            let low = a.rotate_right(7) ^ a.rotate_right(18) ^ (a >> 3);
            let high = b.rotate_right(17) ^ b.rotate_right(19) ^ (b >> 10);
            let next = words[at - 16].wrapping_add(low).wrapping_add(words[at - 7]).wrapping_add(high);
            words.push(next);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = sums;
        for (constant, word) in K.iter().zip(&words) {
            let high = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let first = h
                .wrapping_add(high)
                .wrapping_add((e & f) ^ (!e & g))
                .wrapping_add(*constant)
                .wrapping_add(*word);
            let low = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let second = low.wrapping_add((a & b) ^ (a & c) ^ (b & c));
            (h, g, f, e) = (g, f, e, d.wrapping_add(first));
            (d, c, b, a) = (c, b, a, first.wrapping_add(second));
        }
        for (sum, part) in sums.iter_mut().zip([a, b, c, d, e, f, g, h]) {
            *sum = sum.wrapping_add(part);
        }
    }
    sums.iter().map(|sum| format!("{sum:08x}")).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_checks_decide_each_shared_text_as_the_schema_does() {
        let cases: Value = serde_json::from_str(include_str!(
            "../../tests/fixtures/job_spec_rules/cases.json"
        ))
        .unwrap();
        for row in cases["cases"].as_array().unwrap() {
            let fits: fn(&str) -> bool = match row["rule"].as_str().unwrap() {
                "name" => is_name,
                "label" => is_label,
                "option" => is_option_text,
                "option_name" => is_option_name,
                "fault" => is_fault_text,
                "segment" => is_segment,
                "commit" => is_commit,
                other => panic!("no rule {other}"),
            };
            let text = row["text"].as_str().unwrap();
            assert_eq!(Some(fits(text)), row["fits"].as_bool(), "{row}");
        }
    }

    /// The example messages of FIPS 180-4, and lengths around the padding's block edge.
    #[test]
    fn sha256_gives_the_published_digests() {
        let million = "a".repeat(1_000_000);
        for (text, digest) in [
            ("", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
            ("abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
            (
                "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
                "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
            ),
            (million.as_str(), "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0"),
        ] {
            assert_eq!(sha256_hex(text.as_bytes()), digest, "{} bytes", text.len());
        }
    }

    #[test]
    fn a_word_the_module_does_not_know_is_never_dropped() {
        let words = |more: &[&str]| -> Vec<String> {
            ["python", "-m", "coperceive", "model", "run", "--model", "m", "--option", "a=1=2"]
                .iter()
                .chain(more)
                .map(|word| word.to_string())
                .collect()
        };
        let argv = words(&[]);
        let line = run_line(&argv).ok().expect("known words");
        assert_eq!((line.get("--model"), line.options), ("m", vec![("a", "1=2")]));
        for (more, named) in [
            (vec!["--no-cache"], "--no-cache"),
            (vec!["--array", "x.txt"], "--array"),
            (vec!["--model", "n"], "--model"),
            (vec!["--option", "a=2"], "--option"),
            (vec!["--option"], "--option"),
            (vec!["--raw-root=/x"], "--raw-root=/x"),
            (vec!["--repair=grid"], "--repair"),
            (vec!["--no-recorded-python"], "--no-recorded-python"),
            (vec!["--option", "code_dir=", "--no-recorded-python"], "--no-recorded-python"),
            (
                vec!["--option", "code_dir=/c", "--plugin-python", "/p", "--no-recorded-python"],
                "--no-recorded-python",
            ),
            (
                vec!["--option", "code_dir=/c", "--no-recorded-python", "--no-recorded-python"],
                "--no-recorded-python",
            ),
        ] {
            let argv = words(&more);
            let Err(NoSpec(reason, _)) = run_line(&argv) else {
                panic!("{more:?} was dropped");
            };
            assert!(reason.contains(named), "{more:?}: {reason}");
        }
        // With a clone folder and no interpreter the word is what the spec says already.
        let argv = words(&["--option", "code_dir=/c", "--no-recorded-python"]);
        let line = run_line(&argv).ok().expect("the word of a run of registered code");
        assert_eq!(line.options, vec![("a", "1=2"), ("code_dir", "/c")]);
        assert_eq!(line.get("--plugin-python"), "");
        for line in ["#SBATCH --array=0-3%2", "#SBATCH --exclusive", "#SBATCH -w node"] {
            let script = format!("#!/bin/bash\n#SBATCH --time=01:00:00\n{line}\n");
            let Err(NoSpec(reason, _)) = header(&script) else {
                panic!("{line} was dropped");
            };
            assert!(reason.contains(line), "{reason}");
        }
    }

    /// The two flags of a feature capture are read only in the form and the place the run line
    /// has them in, so a rerun writes the same words. Everything else gives no job spec.
    #[test]
    fn a_feature_capture_is_read_only_as_the_run_line_writes_it() {
        let words = |more: &[&str]| -> Vec<String> {
            ["python", "-m", "coperceive", "model", "run", "--option", "code_dir=/c"]
                .iter()
                .chain(more)
                .map(|word| word.to_string())
                .collect()
        };
        let read = |more: &[&str]| -> Result<Option<Option<u64>>, String> {
            run_line(&words(more)).map(|line| line.capture).map_err(|NoSpec(reason, _)| reason)
        };
        assert_eq!(read(&[]), Ok(None));
        let befores: [&[&str]; 2] = [&[], &["--perturb", "{}"]];
        let afters: [&[&str]; 3] = [&[], &["--plugin-python", "/p"], &["--no-recorded-python"]];
        for budget in [None, Some(1), Some(67_108_864), Some(u64::MAX)] {
            for before in befores {
                for after in afters {
                    let mut argv = words(before);
                    crate::run_plan::push_capture(&mut argv, true, budget);
                    argv.extend(after.iter().map(|word| word.to_string()));
                    let line = run_line(&argv).ok().expect("the app's own words");
                    assert_eq!(line.capture, Some(budget), "{argv:?}");
                }
            }
        }
        let (on, bytes) = (CAPTURE_FLAG, CAPTURE_MAX_BYTES_FLAG);
        for (more, named) in [
            // A budget without the capture, or before it.
            (vec![bytes, "5"], bytes),
            (vec![bytes, "5", on], bytes),
            // Twice.
            (vec![on, on], on),
            (vec![on, bytes, "5", on], on),
            (vec![on, bytes, "5", bytes, "5"], bytes),
            // Not a whole number above 0 as the run line spells it.
            (vec![on, bytes], bytes),
            (vec![on, bytes, "0"], bytes),
            (vec![on, bytes, "-5"], bytes),
            (vec![on, bytes, "+5"], bytes),
            (vec![on, bytes, "05"], bytes),
            (vec![on, bytes, "5.0"], bytes),
            (vec![on, bytes, "5 "], bytes),
            (vec![on, bytes, ""], bytes),
            (vec![on, bytes, "18446744073709551616"], bytes),
            (vec![on, "--capture-max-bytes=5"], "--capture-max-bytes=5"),
            (vec!["--capture-features=1"], "--capture-features=1"),
            // Not in its place.
            (vec!["--plugin-python", "/p", on], on),
            (vec!["--no-recorded-python", on], on),
            (vec![on, "--plugin-python", "/p", bytes, "5"], bytes),
            (vec![on, "--perturb", "{}"], "--perturb"),
            (vec![on, bytes, "5", "--option", "a=1"], "--option"),
            (vec![on, "--repair=grid"], "--repair"),
        ] {
            let reason = read(&more).expect_err("a capture that is not the app's own");
            assert!(reason.contains(named), "{more:?}: {reason}");
        }
    }

    /// The repair is read only in the form and the place the run line has it in: behind the
    /// fault spec, the method once, each option once, before the capture and the interpreter.
    #[test]
    fn a_repair_is_read_only_as_the_run_line_writes_it() {
        let words = |more: &[&str]| -> Vec<String> {
            ["python", "-m", "coperceive", "model", "run", "--option", "code_dir=/c"]
                .iter()
                .chain(more)
                .map(|word| word.to_string())
                .collect()
        };
        let (on, method) = (CAPTURE_FLAG, "--repair=grid");
        let (option, fault) = ("--repair-option=a=x=1 y", ["--perturb", "{}"]);
        let afters: [&[&str]; 4] =
            [&[], &[on], &["--plugin-python", "/p"], &["--no-recorded-python"]];
        for after in afters {
            let argv = words(&[&fault[..], &[method, option, "--repair-option=b="], after].concat());
            let line = run_line(&argv).ok().expect("the app's own words");
            assert_eq!(line.repair, Some(("grid", vec![("a", "x=1 y"), ("b", "")])), "{argv:?}");
            let argv = words(&[&fault[..], &[method], after].concat());
            assert_eq!(run_line(&argv).ok().expect("no options").repair, Some(("grid", vec![])));
        }
        assert_eq!(run_line(&words(&fault)).ok().expect("no repair").repair, None);
        for more in [
            vec![option, method],
            vec![method, method],
            vec![method, option, "--repair-option=a=2"],
            vec![method, "--repair-option=a"],
            vec!["--repair", "grid"],
            vec![method, "--repair-option", "a=1"],
            vec![method, "--repairs=x"],
            vec![on, method],
            vec!["--plugin-python", "/p", method],
            vec!["--no-recorded-python", method],
        ] {
            let argv = words(&[&fault[..], more.as_slice()].concat());
            let Err(NoSpec(reason, _)) = run_line(&argv) else {
                panic!("{more:?} was dropped");
            };
            assert!(reason.contains("--repair"), "{more:?}: {reason}");
        }
        // Another selection word behind the repair, which the app never writes.
        let argv = words(&[&fault[..], &[method, "--scene-ids", "a"]].concat());
        assert!(run_line(&argv).is_err());
    }

    /// Run by the machine's own `sh`, with no coperceive to import: an earlier spec is moved
    /// aside, a failure is one line, and the undo puts the earlier one back, or removes what
    /// was written when there was none. The folder's name has a space, both quotes, `$` and a
    /// backtick.
    #[cfg(unix)]
    #[test]
    fn the_earlier_spec_is_moved_aside_and_put_back() {
        use std::io::Write;
        let root = std::env::temp_dir().join(format!("cp-job-spec-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let out = root.join("it's \"q\" $HOME `id` -x");
        let folder = out.join(".slurm");
        std::fs::create_dir_all(&folder).unwrap();
        let plan = RunPlan {
            id: "plan-1".to_string(),
            output_dir: out.display().to_string(),
            run_interpreter: Some(crate::run_plan::RunInterpreter {
                python: Some("python3".to_string()),
                ..Default::default()
            }),
            ..RunPlan::default()
        };
        let sh = |command: &str| -> String {
            // spawn-guard: allowed (test-only: the system `sh` runs the login-node command)
            let mut child = std::process::Command::new("sh")
                .args(["-c", command])
                .stdin(std::process::Stdio::piped())
                .stdout(std::process::Stdio::piped())
                .spawn()
                .expect("sh");
            // The command may end without reading its input.
            let _ = child.stdin.take().unwrap().write_all(b"{}");
            String::from_utf8(child.wait_with_output().unwrap().stdout).unwrap()
        };
        let spec = folder.join("plan-1.job.json");
        let before = folder.join("plan-1.job.json.before");
        std::fs::write(&spec, "old").unwrap();

        // A step that never reached the cluster is not undone: the spec there is the right one,
        // also when an older one lies beside it.
        std::fs::write(&before, "older").unwrap();
        sh(&undo_files_script(&plan, "step-0"));
        assert_eq!(std::fs::read_to_string(&spec).unwrap(), "old");
        assert_eq!(std::fs::read_to_string(&before).unwrap(), "older");

        let answer = sh(&files_script(&plan, true, "step-1"));
        assert!(answer.contains("JOB_SPEC_NOTE="), "{answer}");
        let note = files_note(&plan, &answer).expect("a note");
        assert!(note.starts_with("no plan-1.job.json written: "), "{note}");
        assert!(!spec.exists(), "the old spec describes another script");
        assert_eq!(std::fs::read_to_string(&before).unwrap(), "old");
        sh(&undo_files_script(&plan, "step-0"));
        assert!(!spec.exists(), "another submission's undo");
        sh(&undo_files_script(&plan, "step-1"));
        assert_eq!(std::fs::read_to_string(&spec).unwrap(), "old");
        assert!(!before.exists());
        assert!(sh(&has_spec_script(&plan)).contains("JOB_SPEC=1"));

        // Without a new spec the old one is still moved aside, and no python runs.
        assert_eq!(sh(&files_script(&plan, false, "step-2")).trim(), "");
        assert!(!spec.exists() && before.exists());
        assert_eq!(sh(&files_script(&plan, false, "step-3")).trim(), "");
        assert!(!before.exists(), "there was no spec to move aside this time");
        for suffix in ["job.json", "scenes.txt", "raw.txt"] {
            std::fs::write(folder.join(format!("plan-1.{suffix}")), "new").unwrap();
        }
        sh(&undo_files_script(&plan, "step-3"));
        assert!(!out.exists(), "nothing is left of a job that was not submitted");
        assert!(sh(&has_spec_script(&plan)).contains("JOB_SPEC=0"));
        assert_eq!(files_note(&plan, "Welcome\nJOB_SPEC=ok\n"), None);
        let _ = std::fs::remove_dir_all(&root);
    }
}
