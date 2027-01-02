// SPDX-License-Identifier: Apache-2.0
//! Plan parity, the app's side (ADR 0018, ported to release/v0.1.1).
//!
//! For each case of `tests/fixtures/plan_parity/cases.json` this renders the job script
//! the app would submit for Griffin vehicle-side, through the calls the New evaluation
//! screen makes: `list_builtin_pipelines`, `build_run_plan`, `save_run_plan`,
//! `load_saved_plan`, `render_run_script`. A fake cluster answers the read-only checks
//! (its `coperceive model list --json` is `model_list.json`, which
//! `tests/test_plan_parity.py` holds to the real CLI's output). It panics on `sbatch`,
//! `scancel` or `squeue`; nothing here opens an SSH connection.
//!
//! The render must equal the committed `tests/fixtures/plan_parity/app/<case>.sbatch`
//! byte for byte, which `tests/test_plan_parity.py` compares with `coperceive model run
//! --slurm`. Python cannot run this renderer, so this test owns staleness: any change to
//! what the app renders fails here until the files are rewritten. Run with
//! `COPERCEIVE_UPDATE_PARITY=1` to rewrite them after a deliberate change, then review the
//! diff.
//!
//! A case with an `experiment` is an experiment-derived plan: its request comes from the
//! experiment builder's mapping (`experiment_plan_request`) of the case's experiment and
//! bindings instead of New evaluation's fields; tests/test_plan_parity.py plans the same
//! experiment with `coperceive experiment plan`.
//!
//! The `refusals` of cases.json are inputs the app refuses: each must be refused with
//! exactly its `refused` message (`<stage>: <message>`), and has no render.
//!
//! A case whose profile has a `proxy_jump` is reached through that jump host: ProxyJump
//! is transport, so it must reach the SSH arguments and leave the script byte-identical.
//!
//! The rerun column (`rerun_cases.json`, `app`): the app runs a capsule of each case again
//! from the job spec the CLI wrote for it (`rerun_app_jobs.json`, which
//! tests/test_repro_rerun_parity.py holds to the CLI's), through `plan_capsule_rerun`, and the
//! render must be the case's committed script byte for byte, under a new plan id. A capsule of
//! one task of a job array (`array_cell_cases.json`) runs again as such a single job.

use std::collections::BTreeMap;
use std::fs;
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::Duration;

use coperceive_desktop::experiment_plan::{
    experiment_plan_request, plan_capsule_rerun, ExperimentInput, ExperimentPlan,
};
use coperceive_desktop::hpc::{
    DiscoveredPartition, EnvironmentKind, EnvironmentSetup, JobDefaults,
};
use coperceive_desktop::job_spec::sha256_hex;
use coperceive_desktop::job_submit::{
    load_saved_plan, render_run_script, SubmissionPreview, SubmitOptions,
};
use coperceive_desktop::model_code_plan::CodeChoice;
use coperceive_desktop::overrides_check::{check_command, read_code, run_check};
use coperceive_desktop::run_plan::{
    build_run_plan, check_repair_reads, list_builtin_pipelines, requested_repair, save_run_plan,
    EvalPresetChoice, PipelineEntry, RepairChoice, RunPlanRequest, BUILTIN_REPAIR,
};
use coperceive_desktop::server_profiles::{DiscoveredServer, ServerEntry, SshHostSettings};
use coperceive_desktop::slurm_adapter::RemoteRunner;
use coperceive_desktop::ssh::{shell_quote, standard_ssh_args, CommandResult};
use serde_json::{json, Value};

const CLUSTER_B: &str = include_str!("fixtures/hpc/cluster-b.json");

fn parity_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../tests/fixtures/plan_parity")
}

/// A cluster that answers the plan's read-only checks and refuses to run a job.
struct FakeCluster {
    model_list: String,
    scenes: String,
    /// The case's `pyvenv.cfg`: every interpreter here is a venv on /software/python.
    pyvenv_cfg: String,
    /// What the run's python reports (`coperceive-check:plan-python`): the case's
    /// coperceive root and its scenes' samples.
    python_facts: String,
    /// The selection each `plan-python` probe was asked about: its last word, quoted.
    facts_asked: Mutex<Vec<String>>,
    /// What each path that a model option names is there (`dir` or `file`); the clone folder of
    /// the case's `code` is one of them.
    option_paths: BTreeMap<String, String>,
    /// `coperceive eval presets list --json`: the presets of cases.json.
    eval_presets: String,
    /// The clone folder of the case's `code`, with the interpreter recorded beside it.
    model_code: String,
    /// The check of config overrides the app ran, when the case has some.
    overrides_checked: Mutex<Option<String>>,
    written: Mutex<Option<String>>,
}

/// The path argument of a `sh -c '<script>' sh '<path>'` check, unquoted.
fn last_argument(command: &str) -> String {
    let rest = command.rsplit_once(" sh ").map(|(_, rest)| rest).unwrap_or("").trim();
    match rest.strip_prefix('\'').and_then(|inner| inner.strip_suffix('\'')) {
        Some(inner) => inner.replace("'\\''", "'"),
        None => rest.to_string(),
    }
}

fn answered(stdout: impl Into<String>) -> Result<CommandResult, String> {
    Ok(CommandResult { success: true, stdout: stdout.into(), stderr: String::new() })
}

impl RemoteRunner for FakeCluster {
    fn run(&self, command: &str, _timeout: Duration, stdin: Option<&str>) -> Result<CommandResult, String> {
        for forbidden in ["sbatch", "scancel", "squeue"] {
            assert!(!command.contains(forbidden), "plan parity must never run {forbidden}: {command}");
        }
        if command.contains("coperceive-check:model-list") {
            return answered(self.model_list.clone());
        }
        if command.contains("coperceive-check:eval-presets") {
            return answered(self.eval_presets.clone());
        }
        if command.contains("coperceive-check:model-code") {
            return answered(self.model_code.clone());
        }
        if command.contains("coperceive-check:plan-python") {
            let asked = command.trim_end_matches("; fi").rsplit(' ').next().unwrap_or("");
            self.facts_asked.lock().unwrap().push(asked.to_string());
            // The probe's JSON list of paths is answered in its order. A plan with a repair
            // asks about the method too: this cluster has it, at version 0, and it takes any
            // option as it is, like the method tests/test_plan_parity.py installs.
            let asked: Value = stdin.map(|text| serde_json::from_str(text).unwrap()).unwrap_or_default();
            let repair = &asked["repair"];
            let paths = strings(if repair.is_null() { &asked } else { &asked["paths"] });
            let answer = repair["options"].as_array().map_or(String::new(), |pairs| {
                let options: serde_json::Map<String, Value> = pairs
                    .iter()
                    .map(|pair| (pair[0].as_str().unwrap().to_string(), pair[1].clone()))
                    .collect();
                let record = json!({"name": repair["name"], "version": "0", "options": options});
                format!("REPAIR={record}\n")
            });
            let kinds: Vec<&str> = paths
                .iter()
                .map(|path| self.option_paths.get(path).map_or("missing", String::as_str))
                .collect();
            return answered(format!("{}KINDS={}\n{answer}", self.python_facts, kinds.join(",")));
        }
        if command.contains("coperceive-check:plan-path") {
            let path = last_argument(command);
            return answered(if path == self.scenes {
                // A scenes folder: no sha256, a listing fingerprint instead.
                format!(
                    "EXISTS=1\nREADABLE=1\nEXEC=1\nISDIR=1\nREALPATH={path}\nSHA256=\nFILES=10\nLISTING_SHA256={}\n",
                    "1f".repeat(32)
                )
            } else {
                // An interpreter is executable; any other path is a plain file.
                let exec = if path.ends_with("/bin/python") { 1 } else { 0 };
                format!("EXISTS=1\nREADABLE=1\nEXEC={exec}\nISDIR=0\nREALPATH={path}\nSHA256={}\n", "ab".repeat(32))
            });
        }
        if command.contains("coperceive-check:plan-interpreter") {
            // `sh -c '<script>' sh '<program>' '<mode>'`: a console script has its python
            // beside it; that python is a venv whose pyvenv.cfg the case gives.
            let words: Vec<&str> = command.rsplit_once("' sh ").map(|(_, rest)| rest).unwrap_or("").split(' ').collect();
            let program = words.first().map(|word| word.trim_matches('\'')).unwrap_or("").to_string();
            let mode = words.get(1).map(|word| word.trim_matches('\'')).unwrap_or("");
            let python = if mode == "script" {
                format!("{}python", program.trim_end_matches("coperceive"))
            } else {
                program.clone()
            };
            let venv = python.trim_end_matches("/bin/python");
            let mut out = String::new();
            if mode == "script" {
                out.push_str(&format!("BESIDE={python}\n"));
            }
            out.push_str(&format!("PYTHON={python}\nPYVENV_CFG={venv}/pyvenv.cfg\n"));
            for line in self.pyvenv_cfg.lines().filter(|line| line.starts_with("home") || line.starts_with("version")) {
                out.push_str(&format!("PYVENV_LINE={line}\n"));
            }
            return answered(out);
        }
        if command.contains("coperceive-check:plan-env") {
            return answered(
                "MODULE=/usr/share/lmod/lmod/libexec/lmod\nLMOD=/usr/share/lmod/lmod/libexec/lmod\n\
                 APPTAINER=\nSINGULARITY=\nPYTHON3=/usr/bin/python3\nCOPERCEIVE=\nHOME=/home/tester\n",
            );
        }
        if command.contains(" model overrides ") {
            // The check of config overrides: every one accepted, over a base value of 0.
            *self.overrides_checked.lock().unwrap() = Some(command.to_string());
            let (_, rest) = command
                .split_once("'config_overrides=")
                .expect("the overrides");
            let (text, _) = rest.split_once("' --json").expect("one quoted word");
            let mut rows: Vec<Value> = serde_json::from_str(&text.replace("'\\''", "'")).unwrap();
            for row in &mut rows {
                row["base"] = 0.into();
            }
            let answer = serde_json::json!({
                "format": "coperceive-config-overrides", "format_version": 1,
                "config": "cobevt.zip: config.yaml", "base_sha256": "ab".repeat(32),
                "overrides": rows,
            });
            return answered(answer.to_string());
        }
        if command.contains("coperceive-check:coperceive-version") {
            return answered("\nCOPERCEIVE_RUNS\ncoperceive 0.1.1\n\nCOPERCEIVE_ANSWER=0\n");
        }
        if command.contains("coperceive-check:plan-folders") {
            return answered("SCRATCH_OK=1\nRESULTS_OK=1\n");
        }
        if command.contains("coperceive-check:plan-write") {
            *self.written.lock().unwrap() = stdin.map(str::to_string);
            return answered("");
        }
        if command.contains("cat -- \"$1\"") {
            return answered(self.written.lock().unwrap().clone().unwrap_or_default());
        }
        Ok(CommandResult {
            success: false,
            stdout: String::new(),
            stderr: format!("plan parity fake cluster: unsupported command {command}"),
        })
    }
}

fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().unwrap_or_else(|| panic!("cases.json: {key} must be a string"))
}

fn strings(value: &Value) -> Vec<String> {
    value
        .as_array()
        .map(|items| items.iter().map(|item| item.as_str().unwrap().to_string()).collect())
        .unwrap_or_default()
}

/// The case's code root: where the manifest lives and what PYTHONPATH names.
fn code_root<'a>(cases: &'a Value, case: &'a Value) -> &'a str {
    case["code_root"].as_str().unwrap_or_else(|| text(cases, "code_root"))
}

/// The case's profile, on top of the cluster-b fixture: its `kind` (modules or venv),
/// modules, interpreter and coperceive command. With `with_proxy`, a `proxy_jump` (and
/// `port`) on the case's profile become the entry's SSH settings, as the app reads them
/// from `~/.ssh/config`.
fn entry_for(cases: &Value, case: &Value, with_proxy: bool) -> ServerEntry {
    let profile = &case["profile"];
    let mut entry: ServerEntry = serde_json::from_str(CLUSTER_B).unwrap();
    entry.id = format!("fixture-plan-parity-{}", text(case, "name"));
    let p = &mut entry.profile;
    p.name = format!("plan parity {}", text(case, "name"));
    p.data_roots = vec![text(case, "root").to_string()];
    p.code_roots = vec![code_root(cases, case).to_string()];
    p.code_roots.extend(strings(&profile["extra_code_roots"]));
    p.results_root = text(profile, "results_root").to_string();
    p.scratch_template = text(profile, "scratch_template").to_string();
    p.defaults = JobDefaults { partition: Some(text(profile, "partition").to_string()), ..JobDefaults::default() };
    p.environment = EnvironmentSetup {
        kind: match text(profile, "kind") {
            "modules" => EnvironmentKind::Modules,
            "venv" => EnvironmentKind::Venv,
            other => panic!("cases.json: profile kind {other:?} is not modules or venv"),
        },
        modules: strings(&profile["modules"]),
        interpreter: profile["interpreter"].as_str().map(str::to_string),
        coperceive_command: strings(&profile["coperceive_command"]),
        ..EnvironmentSetup::default()
    };
    entry.discovered = profile["discovered_gpu_types"].as_array().map(|_| {
        let gpu_types = strings(&profile["discovered_gpu_types"]);
        DiscoveredServer {
            partitions: vec![DiscoveredPartition {
                name: text(profile, "partition").to_string(),
                nodes: Some(4),
                state: Some("up".to_string()),
                max_time: None,
                gres: gpu_types.first().map(|gpu| format!("gpu:{gpu}:4")),
                gpu_types: gpu_types.clone(),
            }],
            gpu_types,
            ..Default::default()
        }
    });
    entry.ssh = match (with_proxy, profile["proxy_jump"].as_str()) {
        (true, Some(jump)) => Some(SshHostSettings {
            alias: "cluster-b".to_string(),
            hostname: Some("cluster-b.example.org".to_string()),
            user: Some("bob".to_string()),
            port: profile["port"].as_u64().map(|port| u16::try_from(port).expect("cases.json: port")),
            proxy_jump: Some(jump.to_string()),
            proxy_command: None,
        }),
        _ => None,
    };
    entry
}

/// The folder a Griffin case gives as `ckpt_root`.
fn ckpt_root(case: &Value) -> String {
    case["ckpt_root"]
        .as_str()
        .map(str::to_string)
        .unwrap_or_else(|| format!("{}/ckpts", text(case, "root")))
}

/// The case's options that name a path (`path_options`): name, path and kind.
fn path_options(case: &Value) -> Vec<(&str, &str, &str)> {
    let rows = case["path_options"].as_array().map(Vec::as_slice).unwrap_or_default();
    rows.iter().map(|row| (text(row, "name"), text(row, "path"), text(row, "kind"))).collect()
}

/// The script the app renders for `entry` (from `entry_for(cases, case, _)`), or
/// `Err("<stage>: <message>")` when the app refuses the plan.
fn fake_cluster(cases: &Value, case: &Value) -> FakeCluster {
    let root = text(case, "root");
    // The cluster's `model list --json` names the manifest under the case's code root.
    let list_name = case["model_list"].as_str().unwrap_or_else(|| text(cases, "model_list"));
    let model_list = fs::read_to_string(parity_dir().join(list_name))
        .unwrap()
        .replace(text(cases, "code_root"), code_root(cases, case));
    let presets: Vec<Value> = cases["eval_presets"]
        .as_array()
        .expect("cases.json: eval_presets")
        .iter()
        .map(|preset| {
            json!({"id": preset["id"], "title": preset["id"], "summary": "",
                   "sha256": preset["sha256"], "approximates": null,
                   "config_sha256": preset["config_sha256"],
                   "config": {"ranking_scope": "per_frame", "gt_scope": "connected_union"}})
        })
        .collect();
    let record = match case["recorded_python"].as_str() {
        Some(python) => format!("RECORD=1\n{python}\n"),
        None => "RECORD=0".to_string(),
    };
    FakeCluster {
        model_list,
        model_code: format!(
            "\ncoperceive-model-code\nCLONE=1\nBUILT=1\n{record}\ncoperceive-model-code-end\n"
        ),
        scenes: format!("{root}/scenes"),
        pyvenv_cfg: text(case, "pyvenv_cfg").to_string(),
        python_facts: format!(
            "ROOT={}\nSAMPLES={}\n",
            text(case, "coperceive_root"),
            case["samples"].as_u64().expect("cases.json: samples must be a number")
        ),
        facts_asked: Mutex::new(Vec::new()),
        option_paths: path_options(case)
            .iter()
            .map(|(_, path, kind)| (path.to_string(), kind.to_string()))
            .chain([ckpt_root(case)].into_iter().chain(code_dir(case)).map(|path| (path, "dir".to_string())))
            .collect(),
        eval_presets: json!({"format": "coperceive-eval-preset-list", "format_version": 1,
                             "presets": presets})
        .to_string(),
        overrides_checked: Mutex::new(None),
        written: Mutex::new(None),
    }
}

/// The built-in plugin the case runs: the one it names, else the first listed.
fn case_pipeline(
    cluster: &FakeCluster,
    case: &Value,
    entry: &ServerEntry,
) -> Result<PipelineEntry, String> {
    let pipelines = list_builtin_pipelines(cluster, entry)?;
    match case["plugin"].as_str() {
        Some(name) => pipelines.into_iter().find(|item| item.name == name),
        None => pipelines.into_iter().next(),
    }
    .ok_or_else(|| "list_builtin_pipelines: no built-in model was listed".to_string())
}

fn render(cases: &Value, case: &Value, entry: &ServerEntry) -> Result<String, String> {
    let preview = render_preview(cases, case, entry)?;
    // The plan id is random (run_plan.rs, new_plan_id); the case fixes it.
    Ok(preview.script.replace(&preview.plan_id, text(cases, "run_id")))
}

/// The preview the app shows for the case, under the plan's own random id.
fn render_preview(cases: &Value, case: &Value, entry: &ServerEntry) -> Result<SubmissionPreview, String> {
    let root = text(case, "root");
    let scenes = format!("{root}/scenes");
    let cluster = fake_cluster(cases, case);
    let profile = &entry.profile;
    let pipeline = case_pipeline(&cluster, case, entry)?;
    // An experiment case: the experiment builder's request for the case's experiment and
    // bindings, and the run's own resources from the experiment's input.
    let own = |key: &str| case["slurm"][key].as_str().map(str::to_string);
    let (request, gres, constraint) = if case["experiment"].is_object() {
        let planned = experiment_request(cases, case, entry, &pipeline, &cluster)?;
        (planned.request, planned.gres, planned.constraint)
    } else {
        (
            form_request(case, entry, &pipeline, &scenes),
            own("gres"),
            own("constraint"),
        )
    };
    let plan =
        build_run_plan(&cluster, entry, &request).map_err(|e| format!("build_run_plan: {e}"))?;
    let saved = save_run_plan(&cluster, entry, &plan, &request)
        .map_err(|e| format!("save_run_plan: {e}"))?;
    // The plan's facts probe counts the samples of the selected scenes only (its --time
    // estimate): build and save asked it about exactly the request's selection. The fake
    // answers with the case's fixed samples whatever it is asked.
    let asked = cluster.facts_asked.lock().unwrap().clone();
    let selection = shell_quote(&request.scene_ids.join(","));
    if asked.iter().any(|ids| *ids != selection)
        || (case["experiment"].is_object() && asked.len() != 2)
    {
        return Err(format!(
            "plan-python: the probe was asked about {asked:?}, not {selection}"
        ));
    }
    let loaded = load_saved_plan(&cluster, profile, &saved.id)
        .map_err(|e| format!("load_saved_plan: {e}"))?;
    // NewEvaluation.tsx's defaults: the plan's time estimate, the plan's GRES. A case's
    // `slurm` holds the run's own GPU request and node features (Advanced; the CLI's
    // --slurm-gres and --slurm-constraint).
    let options = SubmitOptions {
        walltime: loaded.time_estimate.clone().unwrap_or_default(),
        cpus_per_task: None,
        account: None,
        qos: None,
        gres: Some(gres.unwrap_or_else(|| loaded.gres.clone().unwrap_or_default())),
        constraint,
    };
    let preview = render_run_script(profile, &loaded, &options)
        .map_err(|e| format!("render_run_script: {e}"))?;
    if let Some(check) = cluster.overrides_checked.lock().unwrap().as_deref() {
        same_words_as_the_check(check, &preview.script)?;
    }
    Ok(preview)
}

/// The check of config overrides ran with the job's own words: every model option of the run
/// line, in its order, and its interpreter (a registered codebase's are among them).
fn same_words_as_the_check(check: &str, script: &str) -> Result<(), String> {
    let line = script
        .lines()
        .find(|line| line.contains(" -m coperceive model run "))
        .ok_or("the script has no run line")?;
    let (options, python) = check
        .rsplit_once(" --json")
        .ok_or("the check has no --json")?;
    let mut rest = line;
    for option in options.split(" --option ").skip(1) {
        let words = format!(" --option {option}");
        let at = rest
            .find(&format!("{words} "))
            .ok_or_else(|| format!("the run line lacks {option}, or has it earlier: {line}"))?;
        rest = &rest[at + words.len()..];
    }
    if rest.contains(" --option ") {
        return Err(format!("the run line has an option the check had not: {rest}"));
    }
    if !line.ends_with(python) || line.contains("--plugin-python") == python.is_empty() {
        return Err(format!("the check ran with {python:?}, the job with: {line}"));
    }
    Ok(())
}

/// What NewEvaluation.tsx sends for a built-in model and the case's inputs.
fn form_request(
    case: &Value,
    entry: &ServerEntry,
    pipeline: &PipelineEntry,
    scenes: &str,
) -> RunPlanRequest {
    let root = text(case, "root");
    // The model's options, as the form's extras (the CLI's --option k=v).
    let mut values = BTreeMap::new();
    let mut extras = strings(&case["extras"]);
    extras.extend(path_options(case).iter().map(|(name, path, _)| format!("{name}={path}")));
    if !extras.is_empty() {
        values.insert("extras".to_string(), serde_json::json!(extras));
    }
    // Griffin takes no checkpoint.
    RunPlanRequest {
        profile_id: entry.id.clone(),
        pipeline: pipeline.spec.clone(),
        pipeline_source: pipeline.source.clone(),
        registration_path: pipeline.registration_path.clone(),
        plugin_manifest: pipeline.plugin_manifest.clone(),
        values,
        checkpoint: case["checkpoint"].as_str().unwrap_or("").to_string(),
        split: scenes.to_string(),
        model: text(case, "model").to_string(),
        // `"raw_root": false` leaves the field empty: a model with no inputs.raw.
        raw_root: if case["raw_root"].as_bool() == Some(false) { String::new() } else { format!("{root}/raw") },
        // `"media_root": false` leaves the field empty, as the form does when none is chosen.
        media_root: if case["media_root"].as_bool() == Some(false) { String::new() } else { format!("{root}/raw") },
        // Griffin declares ckpt_root without a default: every Griffin case gives one.
        // `"ckpt_root": false` is a model that does not declare the option.
        ckpt_root: if case["ckpt_root"].as_bool() == Some(false) {
            String::new()
        } else {
            ckpt_root(case)
        },
        // The AP protocol the plan records; a legacy case also puts it in the run line.
        eval_protocol: case["eval_protocol"].as_str().unwrap_or("default").to_string(),
        // The evaluation preset of the scoring step (the CLI's --eval-preset); none by default.
        eval_preset: case["eval_preset"].as_str().unwrap_or("").to_string(),
        // The plugin's interpreter as New evaluation sends it; none leaves the manifest's.
        plugin_python: case["plugin_python"].as_str().unwrap_or("").to_string(),
        environment_override: None,
        // New evaluation's "Score the run after it finishes".
        evaluate: case["evaluate"].as_bool().unwrap_or(false),
        // New evaluation's "Save feature maps" and its budget (the CLI's --capture-features
        // and --capture-max-bytes).
        capture_features: case["capture_features"].as_bool().unwrap_or(false),
        capture_max_bytes: case["capture_max_bytes"].as_u64(),
        // New evaluation selects no scenes, passes no fault spec and records the protocol
        // only when it is not the default.
        scene_ids: Vec::new(),
        perturb: String::new(),
        repair: None,
        record_protocol: false,
        option_order: Vec::new(),
        code: model_code(case),
        no_recorded_python: false,
        checked_code: None,
    }
}

/// The registered codebase of a case, as "Bring your own model" sends it.
fn model_code(case: &Value) -> Option<CodeChoice> {
    serde_json::from_value(case["code"].clone()).expect("cases.json: code")
}

/// The clone folder of a case's registered codebase, as `coperceive model clone --run` names it.
fn code_dir(case: &Value) -> Option<String> {
    let code = model_code(case)?;
    let source = code.url.trim_start_matches("https://");
    let results = text(&case["profile"], "results_root");
    Some(format!("{results}/coperceive-models/{source}/{}", code.commit))
}

/// An experiment case's request: the case's experiment, with the bindings of its inputs
/// (its scenes, raw and media roots, checkpoint, ckpt_root and plugin interpreter) and its
/// own resources, mapped as the experiment builder maps them. The CLI side is `coperceive
/// experiment plan` with the same bindings (tests/test_plan_parity.py).
fn experiment_request(
    cases: &Value,
    case: &Value,
    entry: &ServerEntry,
    pipeline: &PipelineEntry,
    cluster: &FakeCluster,
) -> Result<ExperimentPlan, String> {
    let root = text(case, "root");
    let mut bindings = BTreeMap::new();
    bindings.insert("scenes".to_string(), format!("{root}/scenes"));
    if case["raw_root"].as_bool() != Some(false) {
        bindings.insert("raw".to_string(), format!("{root}/raw"));
    }
    if case["media_root"].as_bool() != Some(false) {
        bindings.insert("media-1".to_string(), format!("{root}/raw"));
    }
    if let Some(checkpoint) = case["checkpoint"].as_str() {
        bindings.insert("option-checkpoint".to_string(), checkpoint.to_string());
    }
    if case["ckpt_root"].as_bool() != Some(false) {
        bindings.insert("option-ckpt_root".to_string(), ckpt_root(case));
    }
    if let Some(python) = case["plugin_python"].as_str() {
        bindings.insert("plugin_python".to_string(), python.to_string());
    }
    // The presets the cluster lists (`eval presets list --json`): ids and hashes.
    let presets: Vec<EvalPresetChoice> = cases["eval_presets"]
        .as_array()
        .expect("cases.json: eval_presets")
        .iter()
        .map(|preset| EvalPresetChoice {
            id: text(preset, "id").to_string(),
            title: text(preset, "id").to_string(),
            summary: String::new(),
            sha256: text(preset, "sha256").to_string(),
            approximates: None,
            ranking_scope: String::new(),
            gt_scope: String::new(),
            config_sha256: preset["config_sha256"].as_str().map(str::to_string),
        })
        .collect();
    let own = |key: &str| case["slurm"][key].as_str().map(str::to_string);
    let mut input = ExperimentInput {
        experiment: case["experiment"].clone(),
        perturbation: case["perturbation"].as_str().map(str::to_string),
        capsule: None,
        bindings,
        options: strings(&case["extras"]),
        gres: own("gres"),
        constraint: own("constraint"),
        config_overrides: case["config_overrides"].as_str().map(str::to_string),
        overrides_check: None,
        // The repair the screen sends beside the experiment (the CLI's --repair).
        repair: serde_json::from_value(case["repair"].clone()).expect("cases.json: repair"),
        code: model_code(case),
        code_run: None,
    };
    if input.config_overrides.is_some() {
        // The check the user confirms first; the plan is refused without it.
        let unchecked = experiment_plan_request(&entry.id, pipeline, &presets, &input);
        assert!(unchecked.is_err_and(|error| error.contains("Check the overrides on the cluster")));
        let manifest = pipeline.plugin_manifest.as_deref().unwrap_or("");
        read_code(cluster, &entry.profile, &mut input)?;
        let command = check_command(&entry.profile, &input, manifest)?;
        input.overrides_check = Some(run_check(
            cluster,
            &entry.profile,
            &input,
            manifest,
            &command,
        )?);
    }
    experiment_plan_request(&entry.id, pipeline, &presets, &input)
        .map_err(|e| format!("experiment_plan_request: {e}"))
}

/// A capsule of the case's job as `coperceive repro export --capsule` would write one for
/// the case's run, in the fields a rerun reads: the job spec the CLI wrote, the plugin the
/// case runs, the checkpoint's sha256 as the fake cluster hashes every file, the config
/// overrides the job's `config_overrides` option carries, and the evaluation preset of
/// cases.json with its config hash when the job scores with one.
fn rerun_capsule(cases: &Value, job: &Value, plugin: &str, checkpoint: bool) -> Value {
    let preset = job["flags"]["eval_preset"].as_str().map(|id| {
        cases["eval_presets"]
            .as_array()
            .expect("cases.json: eval_presets")
            .iter()
            .find(|preset| preset["id"] == id)
            .unwrap_or_else(|| panic!("cases.json: no eval preset {id}"))
            .clone()
    });
    let sha256 = if checkpoint { json!("ab".repeat(32)) } else { Value::Null };
    let overrides: Value = job["options"]
        .as_array()
        .expect("rerun_app_jobs.json: options")
        .iter()
        .find(|row| row["name"] == "config_overrides")
        .map_or(json!([]), |row| serde_json::from_str(text(row, "value")).unwrap());
    let named = preset.as_ref().map(|p| json!({"id": p["id"], "sha256": p["sha256"]}));
    let config = preset.as_ref().map(|p| p["config_sha256"].clone());
    json!({
        "schema": "coperceive-repro-card",
        "schema_version": 2,
        "id": "card-0123456789ab",
        "experiment": {
            "id": "exp-0123456789ab",
            "dataset": {"id": null, "version": null, "manifest_sha256": null, "adapter": null},
            "split": {"name": null, "scene_count": null, "scene_ids": job["scene_ids"],
                      "scene_ids_sha256": null, "listing_sha256": null},
            "model": {"plugin": plugin, "plugin_version": null, "key": job["model"],
                      "manifest_sha256": null, "code": null},
            "checkpoint": {"file_name": null, "sha256": sha256, "md5": null, "size_bytes": null},
            "config": {"base_sha256": null, "overrides": overrides},
            "eval": {"preset": named, "protocol": job["flags"]["eval_protocol"],
                     "config_sha256": config},
            "fault": null,
            "seeds": {"fault": null, "model": null}
        },
        "job": job
    })
}

/// The path the case was planned with for each name of `job` that the user gives in the
/// app; the server profile gives the others.
fn rerun_paths(case: &Value, job: &Value) -> BTreeMap<String, String> {
    let root = text(case, "root");
    let mut paths = BTreeMap::new();
    for binding in job["bindings"].as_array().expect("rerun_app_jobs.json: bindings") {
        let name = text(binding, "name");
        let path = match name {
            "scenes" => format!("{root}/scenes"),
            "raw" | "media-1" => format!("{root}/raw"),
            "option-checkpoint" => text(case, "checkpoint").to_string(),
            "option-ckpt_root" => ckpt_root(case),
            "option-code_dir" => code_dir(case).expect("cases.json: code"),
            "plugin_python" => case["recorded_python"]
                .as_str()
                .unwrap_or_else(|| text(case, "plugin_python"))
                .to_string(),
            _ => match path_options(case).iter().find(|(option, _, _)| name == format!("option-{option}")) {
                Some((_, path, _)) => path.to_string(),
                None => continue,
            },
        };
        paths.insert(name.to_string(), path);
    }
    paths
}

/// The script the app renders when it runs a capsule of the case's `job` again, with the
/// case's run id in place of the new plan id; `Err` when the app refuses the rerun.
fn render_rerun(
    cases: &Value,
    case: &Value,
    entry: &ServerEntry,
    job: &Value,
) -> Result<String, String> {
    render_rerun_noted(cases, case, entry, job).map(|(script, _)| script)
}

/// [`render_rerun`], and what the app says of the script beside the recorded one.
fn render_rerun_noted(
    cases: &Value,
    case: &Value,
    entry: &ServerEntry,
    job: &Value,
) -> Result<(String, Option<String>), String> {
    let cluster = fake_cluster(cases, case);
    let pipeline = case_pipeline(&cluster, case, entry)?;
    let capsule = rerun_capsule(cases, job, &pipeline.name, case["checkpoint"].is_string());
    let rerun = plan_capsule_rerun(&cluster, entry, &capsule, &rerun_paths(case, job))?;
    if rerun.plan_id == text(job, "run_id") || rerun.rerun_of != text(job, "run_id") {
        return Err(format!("the rerun's plan id {} is not a new one", rerun.plan_id));
    }
    let selection = shell_quote(&strings(&job["scene_ids"]).join(","));
    let asked = cluster.facts_asked.lock().unwrap().clone();
    if asked.iter().any(|ids| *ids != selection) {
        return Err(format!("plan-python: the probe was asked about {asked:?}, not {selection}"));
    }
    let script = rerun.preview.script.replace(&rerun.plan_id, text(cases, "run_id"));
    Ok((script, rerun.script_note))
}

/// Where a render first differs from the committed one, for the failure message.
fn first_difference(committed: &str, rendered: &str) -> String {
    let (old, new): (Vec<&str>, Vec<&str>) = (committed.lines().collect(), rendered.lines().collect());
    match (0..old.len().max(new.len())).find(|&at| old.get(at) != new.get(at)) {
        Some(at) => format!(
            "line {}: committed {:?}, rendered {:?}",
            at + 1,
            old.get(at).copied().unwrap_or("<no line>"),
            new.get(at).copied().unwrap_or("<no line>")
        ),
        None => "the same lines; only the line endings or the last newline differ".to_string(),
    }
}

fn read_cases() -> Value {
    serde_json::from_str(&fs::read_to_string(parity_dir().join("cases.json")).unwrap()).unwrap()
}

#[test]
fn the_app_renders_each_griffin_parity_case_as_committed() {
    let cases = read_cases();
    let update = std::env::var("COPERCEIVE_UPDATE_PARITY").as_deref() == Ok("1");
    let mut failures = Vec::new();
    for case in cases["cases"].as_array().unwrap() {
        let name = text(case, "name");
        let rendered = match render(&cases, case, &entry_for(&cases, case, true)) {
            Ok(script) => script,
            Err(refusal) => {
                failures.push(format!("{name}: the app refused the plan: {refusal}"));
                continue;
            }
        };
        let path = parity_dir().join("app").join(format!("{name}.sbatch"));
        if update {
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(&path, &rendered).unwrap();
            continue;
        }
        match fs::read_to_string(&path) {
            Ok(committed) if committed == rendered => {}
            Ok(committed) => failures.push(format!(
                "{name}: the app's render changed ({}); rerun with COPERCEIVE_UPDATE_PARITY=1 and review the diff",
                first_difference(&committed, &rendered)
            )),
            Err(_) => failures.push(format!("{name}: no committed render; run with COPERCEIVE_UPDATE_PARITY=1")),
        }
    }
    assert!(failures.is_empty(), "{}", failures.join("\n"));
}

/// The app column of the rerun cases: the app's rerun of a capsule of each case gives the
/// case's committed app script byte for byte, under a new plan id.
#[test]
fn the_app_reruns_a_capsule_of_each_rerun_case_into_its_committed_render() {
    let cases = read_cases();
    let read = |name: &str| -> Value {
        serde_json::from_str(&fs::read_to_string(parity_dir().join(name)).unwrap()).unwrap()
    };
    let (reruns, jobs) = (read("rerun_cases.json"), read("rerun_app_jobs.json"));
    let mut failures = Vec::new();
    for item in reruns["cases"].as_array().expect("rerun_cases.json: cases") {
        let name = text(item, "case");
        let case = cases["cases"]
            .as_array()
            .unwrap()
            .iter()
            .find(|case| case["name"] == name)
            .unwrap_or_else(|| panic!("rerun_cases.json: no case {name} in cases.json"));
        let job = &jobs["jobs"][name];
        assert!(job.is_object(), "rerun_app_jobs.json: no job for {name}");
        let committed = fs::read_to_string(parity_dir().join(text(item, "app"))).unwrap();
        match render_rerun(&cases, case, &entry_for(&cases, case, true), job) {
            Ok(script) if script == committed => {}
            Ok(script) => failures.push(format!(
                "{name}: the app's rerun is not the committed app script ({})",
                first_difference(&committed, &script)
            )),
            Err(refusal) => failures.push(format!("{name}: the app refused the rerun: {refusal}")),
        }
    }
    assert!(failures.is_empty(), "{}", failures.join("\n"));
}

fn read_parity(name: &str) -> Value {
    serde_json::from_str(&fs::read_to_string(parity_dir().join(name)).unwrap()).unwrap()
}

fn find_case<'a>(cases: &'a Value, name: &str) -> &'a Value {
    cases["cases"]
        .as_array()
        .unwrap()
        .iter()
        .find(|case| case["name"] == name)
        .unwrap_or_else(|| panic!("cases.json: no case {name}"))
}

/// The job spec the app writes for each case is the committed one, which
/// tests/test_app_job_spec.py holds to the capsule format and to the CLI's spec of the case.
/// A capsule of the app's own job is run again by the app into
/// the script it records, and the app says that it is the same.
#[test]
fn the_app_writes_the_committed_job_spec_of_each_case_and_runs_it_again() {
    let cases = read_cases();
    let mut committed = read_parity("app_job_specs.json");
    let update = std::env::var("COPERCEIVE_UPDATE_PARITY").as_deref() == Ok("1");
    let run_id = text(&cases, "run_id");
    let (mut failures, mut specs) = (Vec::new(), serde_json::Map::new());
    for case in cases["cases"].as_array().unwrap() {
        let name = text(case, "name");
        let entry = entry_for(&cases, case, true);
        let preview = render_preview(&cases, case, &entry)
            .unwrap_or_else(|refusal| panic!("{name}: the app refused the plan: {refusal}"));
        assert_eq!(preview.job_spec_note, "", "{name}");
        let spec = preview.job_spec.as_ref().unwrap_or_else(|| panic!("{name}: no job spec"));
        let mut job: Value = serde_json::from_str(&spec.replace(&preview.plan_id, run_id)).unwrap();
        assert_eq!(job["script_sha256"], sha256_hex(preview.script.as_bytes()), "{name}: the script sent");
        let script = preview.script.replace(&preview.plan_id, run_id);
        job["script_sha256"] = json!(sha256_hex(script.as_bytes()));
        match render_rerun_noted(&cases, case, &entry, &job) {
            Ok((again, note)) => {
                assert!(again == script, "{name}: {}", first_difference(&script, &again));
                let note = note.expect("a note on the script");
                assert!(note.starts_with("The script is the recorded one"), "{name}: {note}");
            }
            Err(refusal) => failures.push(format!("{name}: the app refused its own job: {refusal}")),
        }
        if !update && committed["jobs"][name] != job {
            failures.push(format!(
                "{name}: the app's job spec changed; rerun with COPERCEIVE_UPDATE_PARITY=1 and \
                 review the diff. Now:\n{job:#}"
            ));
        }
        specs.insert(name.to_string(), job);
    }
    assert!(failures.is_empty(), "{}", failures.join("\n"));
    if update {
        committed["jobs"] = Value::Object(specs);
        let body = serde_json::to_string_pretty(&committed).unwrap() + "\n";
        fs::write(parity_dir().join("app_job_specs.json"), body).unwrap();
        return;
    }
    let listed = committed["jobs"].as_object().unwrap();
    assert!(listed.keys().eq(specs.keys()), "a job of app_job_specs.json has no case");
}

/// `coperceive model run --slurm` keeps its options in the order given, and so does its job
/// spec and the CLI's rerun (tests/test_repro_rerun_parity.py). The app's rerun of a job that
/// gave a plain option before the checkpoint passes them in that order too, and changes
/// nothing else in the case's committed script.
#[test]
fn the_app_reruns_a_job_that_gives_a_plain_option_first_in_the_jobs_order() {
    let cases = read_cases();
    let reruns = read_parity("rerun_cases.json");
    let variant = &reruns["plain_option_first"];
    let name = text(variant, "case");
    let case = find_case(&cases, name);
    let mut job = read_parity("rerun_app_jobs.json")["jobs"][name].clone();
    job["options"]
        .as_array_mut()
        .expect("rerun_app_jobs.json: options")
        .insert(0, variant["option"].clone());
    let committed = fs::read_to_string(parity_dir().join("app").join(format!("{name}.sbatch"))).unwrap();
    let line = &variant["app_run_line"];
    assert_eq!(committed.matches(text(line, "from")).count(), 1, "{name}: the committed run line");
    let expected = committed.replace(text(line, "from"), text(line, "to"));
    let script = render_rerun(&cases, case, &entry_for(&cases, case, true), &job)
        .unwrap_or_else(|refusal| panic!("{name}: the app refused the rerun: {refusal}"));
    assert!(script == expected, "{name}: {}", first_difference(&expected, &script));
}

/// A run that was one task of a job array runs again as a single job: the app's rerun of its
/// job spec, which says what array it came from, is the script of a run that had a job of its
/// own, with the cell's own fault, options and config overrides on the run line and nothing
/// else changed (tests/test_array_cell_parity.py holds the job specs to the CLI's array).
#[test]
fn the_app_reruns_a_task_of_a_job_array_as_a_single_job() {
    let cases = read_cases();
    let jobs = read_parity("rerun_app_jobs.json");
    let fixture = read_parity("array_cell_cases.json");
    let cells = fixture["cells"].as_array().expect("array_cell_cases.json: cells");
    assert!(!cells.is_empty());
    for cell in cells {
        let (name, case_name) = (text(cell, "name"), text(cell, "case"));
        let case = find_case(&cases, case_name);
        let planned = jobs["jobs"][case_name].to_string();
        let own = planned.replace(text(&cases, "run_id"), text(cell, "run_id"));
        let mut job: Value = serde_json::from_str(&own).unwrap();
        for (key, value) in cell["job"].as_object().expect("array_cell_cases.json: job") {
            job[key.as_str()] = value.clone();
        }
        job["array"] = cell["array"].clone();
        let committed =
            fs::read_to_string(parity_dir().join("app").join(format!("{case_name}.sbatch"))).unwrap();
        let line = &cell["app_run_line"];
        assert_eq!(committed.matches(text(line, "from")).count(), 1, "{name}: the run line");
        let expected = committed.replace(text(line, "from"), text(line, "to"));
        let script = render_rerun(&cases, case, &entry_for(&cases, case, true), &job)
            .unwrap_or_else(|refusal| panic!("{name}: the app refused the rerun: {refusal}"));
        assert!(script == expected, "{name}: {}", first_difference(&expected, &script));
    }
}

/// A capsule whose job selects scenes, applies a fault spec and names the default protocol is
/// planned again without any setting: `plan_capsule_rerun` takes the capsule and its paths
/// only, and all three stand on the run line, the protocol and the scenes on the scoring line.
#[test]
fn the_app_reruns_a_job_with_selected_scenes_a_fault_and_a_protocol_without_a_setting() {
    let cases = read_cases();
    let name = "experiment_fault_v2";
    let case = find_case(&cases, name);
    let mut job = read_parity("rerun_app_jobs.json")["jobs"][name].clone();
    job["flags"]["eval_protocol"] = json!("default");
    let script = render_rerun(&cases, case, &entry_for(&cases, case, true), &job)
        .unwrap_or_else(|refusal| panic!("the app refused the rerun: {refusal}"));
    let scenes = strings(&job["scene_ids"]).join(",");
    let line = |command: &str| {
        script
            .lines()
            .find(|line| line.contains(command))
            .unwrap_or_else(|| panic!("no {command} line in {script}"))
    };
    let selected = format!(
        " --protocol default --scene-ids {scenes} --perturb {}",
        shell_quote(text(&job, "perturbation"))
    );
    let run_line = line(" -m coperceive model run ");
    assert!(run_line.contains(&selected), "{run_line}");
    let scoring = line(" -m coperceive eval run ");
    assert!(scoring.contains(&format!(" --scenes {scenes} --protocol default")), "{scoring}");
}

/// A path you type reaches the job as one quoted word, whatever it holds (spaces, both
/// quotes, `$`, a backtick command, a `-x` inside and non-ASCII): nothing in it expands. A
/// path that starts with `-` (so not absolute) or lies outside the profile's folders is
/// refused before a plan is saved.
#[test]
fn a_typed_path_is_one_quoted_word_and_a_bad_one_is_refused_before_anything_is_saved() {
    let cases = read_cases();
    let case = find_case(&cases, "no_raw_root");
    let job = read_parity("rerun_app_jobs.json")["jobs"]["no_raw_root"].clone();
    let entry = entry_for(&cases, case, true);
    let cluster = fake_cluster(&cases, case);
    let pipeline = case_pipeline(&cluster, case, &entry).unwrap();
    let capsule = rerun_capsule(&cases, &job, &pipeline.name, true);
    let hostile = "/data/v2xset/te st/it's \"q\" $HOME `id` -x \u{e9}/cobevt.zip";
    let mut paths = rerun_paths(case, &job);
    paths.insert("option-checkpoint".to_string(), hostile.to_string());
    let rerun = plan_capsule_rerun(&cluster, &entry, &capsule, &paths)
        .unwrap_or_else(|refusal| panic!("the app refused the rerun: {refusal}"));
    let word = shell_quote(&format!("checkpoint={hostile}"));
    assert_eq!(word, "'checkpoint=/data/v2xset/te st/it'\\''s \"q\" $HOME `id` -x \u{e9}/cobevt.zip'");
    let run_line = rerun
        .preview
        .script
        .lines()
        .find(|line| line.contains(" -m coperceive model run "))
        .expect("the run line");
    assert!(run_line.contains(&format!(" --option {word} --model ")), "{run_line}");
    assert!(cluster.written.lock().unwrap().is_some(), "the plan was saved");
    for (path, refusal) in [
        ("-x/data/v2xset/cobevt.zip", "must be an absolute path on the cluster"),
        ("/elsewhere/cobevt.zip", "is outside this server's data and code folders"),
    ] {
        let cluster = fake_cluster(&cases, case);
        let mut paths = rerun_paths(case, &job);
        paths.insert("option-checkpoint".to_string(), path.to_string());
        let error = plan_capsule_rerun(&cluster, &entry, &capsule, &paths).unwrap_err();
        assert!(error.contains(refusal), "{path}: {error}");
        assert!(cluster.written.lock().unwrap().is_none(), "{path}: a plan was saved");
    }
}

#[test]
fn the_app_refuses_each_refusal_case_with_its_message() {
    let cases = read_cases();
    let refusals = cases["refusals"].as_array().expect("cases.json: refusals");
    assert!(!refusals.is_empty(), "cases.json: no refusal case");
    let mut failures = Vec::new();
    for case in refusals {
        let name = text(case, "name");
        let render_path = parity_dir().join("app").join(format!("{name}.sbatch"));
        if render_path.exists() {
            failures.push(format!("{name}: a refusal case has a committed render {}", render_path.display()));
        }
        match render(&cases, case, &entry_for(&cases, case, true)) {
            Err(refusal) if refusal == text(case, "refused") => {}
            Err(refusal) => failures.push(format!("{name}: refused with\n  {refusal}\nnot\n  {}", text(case, "refused"))),
            Ok(_) => failures.push(format!("{name}: the app no longer refuses it; make it a case")),
        }
    }
    assert!(failures.is_empty(), "{}", failures.join("\n"));
}

/// `config_base_refusal` of cases.json: the experiment of `experiment_config_base_sha256`,
/// naming another config than the one the check read. `coperceive experiment plan` refuses it
/// with the same words (tests/test_plan_parity.py).
#[test]
fn the_app_refuses_an_experiment_for_another_config_as_the_cli_does() {
    let cases = read_cases();
    let refusal = &cases["config_base_refusal"];
    let mut case = find_case(&cases, text(refusal, "case")).clone();
    let entry = entry_for(&cases, &case, false);
    let named = &mut case["experiment"]["config"]["base_sha256"];
    let fits = std::mem::replace(named, refusal["base_sha256"].clone());
    assert_eq!(
        render(&cases, &case, &entry).unwrap_err(),
        format!(
            "experiment_plan_request: The checkpoint's own config has sha256 {}, the experiment \
             names config.base_sha256 {}: {}",
            fits.as_str().unwrap(),
            text(refusal, "base_sha256"),
            text(refusal, "error")
        )
    );
}

/// The app's rules for a repair, on the rows of `repair_rules` the CLI is held to as well
/// (tests/test_plan_parity.py): `refused` rows are refused by both, `taken` rows by neither,
/// `job` rows only by the CLI, because the app does not decide them itself: it asks the
/// cluster's coperceive for the method and its options when the plan is built and stops on its
/// answer (`repair_answer` in src-tauri/src/run_plan.rs), and what a model reads that is listed
/// without its modalities is checked when the job starts. `app` rows are refused only by the app.
#[test]
fn the_app_decides_each_repair_rule_as_the_cli_or_leaves_it_to_the_job() {
    let cases = read_cases();
    let listed = &cases["builtin_repair"];
    assert_eq!(
        (text(listed, "name"), text(listed, "reads")),
        BUILTIN_REPAIR
    );
    let rules = cases["repair_rules"]
        .as_array()
        .expect("cases.json: repair_rules");
    assert!(!rules.is_empty());
    for rule in rules {
        let why = text(rule, "why");
        let repair: RepairChoice = serde_json::from_value(rule["repair"].clone()).expect(why);
        let modalities = strings(&rule["modalities"]);
        let answer = requested_repair(Some(&repair), text(rule, "perturb"))
            .and_then(|repair| check_repair_reads(repair.as_ref(), Some(&modalities)));
        match text(rule, "decided") {
            "refused" | "app" => assert!(answer.expect_err(why).ends_with('.'), "{why}"),
            "taken" | "job" => assert_eq!(answer, Ok(()), "{why}"),
            other => panic!("cases.json: repair_rules decided {other:?}"),
        }
    }
}

/// ProxyJump is transport: with the jump host the SSH arguments carry `-J <jump>` (and the
/// profile's port), without it they carry no `-J`, and the job script is byte-identical
/// either way, and equal to the case's committed render.
#[test]
fn proxy_jump_changes_the_ssh_arguments_and_not_the_script() {
    let cases = read_cases();
    let proxied: Vec<&Value> =
        cases["cases"].as_array().unwrap().iter().filter(|case| case["profile"]["proxy_jump"].is_string()).collect();
    assert!(!proxied.is_empty(), "cases.json: no case has a proxy_jump");
    for case in proxied {
        let name = text(case, "name");
        let jump = text(&case["profile"], "proxy_jump");
        let with = entry_for(&cases, case, true);
        let without = entry_for(&cases, case, false);

        let with_args = standard_ssh_args(&with.ssh_target().unwrap());
        let without_args = standard_ssh_args(&without.ssh_target().unwrap());
        let jumps = |args: &[String]| -> Vec<String> {
            args.windows(2).filter(|pair| pair[0] == "-J").map(|pair| pair[1].clone()).collect()
        };
        assert_eq!(jumps(&with_args), vec![jump.to_string()], "{name}: ProxyJump missing from {with_args:?}");
        assert!(
            !with_args.iter().any(|arg| arg.starts_with("-oProxyJump") || arg.starts_with("ProxyJump")),
            "{name}: {with_args:?}"
        );
        assert!(jumps(&without_args).is_empty() && !without_args.contains(&"-J".to_string()), "{name}: {without_args:?}");
        if let Some(port) = case["profile"]["port"].as_u64() {
            assert!(with_args.windows(2).any(|pair| pair[0] == "-p" && pair[1] == port.to_string()), "{name}: {with_args:?}");
        }
        assert_ne!(with_args, without_args, "{name}: the jump host changed nothing in the SSH arguments");

        let script_with = render(&cases, case, &with).unwrap_or_else(|e| panic!("{name}: {e}"));
        let script_without = render(&cases, case, &without).unwrap_or_else(|e| panic!("{name}: {e}"));
        assert_eq!(script_with.as_bytes(), script_without.as_bytes(), "{name}: ProxyJump changed the script");
        assert!(!script_with.contains(jump), "{name}: the jump host reached the script");
        let committed = fs::read_to_string(parity_dir().join("app").join(format!("{name}.sbatch")))
            .unwrap_or_else(|_| panic!("{name}: no committed render"));
        assert_eq!(script_with, committed, "{name}: the render is not the committed one");
    }
}
