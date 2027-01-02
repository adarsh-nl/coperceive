// SPDX-License-Identifier: Apache-2.0
//! Remote HPC 4/6: submit a saved run plan to the scheduler.
//!
//! The user first previews the complete generated job script, then explicitly
//! confirms; nothing is ever submitted automatically. The submitted script is
//! rendered again on the server side from the saved plan, so the preview and the
//! submission describe the same run. No cluster value comes from a constant: the
//! partition, account, QoS, GRES, scratch folder and results folder all come
//! from the server profile (or the plan's validated environment).

use std::hash::{Hash, Hasher};
use std::time::Duration;

use serde::{Deserialize, Serialize};

use crate::hpc::{EnvironmentKind, JobState, ServerProfile};
use crate::job_spec;
use crate::model_code_plan::{check_code_words, code_facts, still_registered, CodeFacts};
use crate::model_code_run::SavedCode;
use crate::run_plan::{
    environment_lines, model_run_output_checks, quoted_command_with, repair_words,
    requested_capture, requested_eval_preset, requested_perturb, requested_repair,
    requested_scene_ids, strip_output_dir, validate_plan_id, validate_plugin_python,
    verify_plan_inputs, RunPlan, CAPTURE_FLAG, CAPTURE_MAX_BYTES_FLAG, EVAL_PROTOCOLS,
    PLUGIN_PYTHON_FLAG, WORK_IN_SCRATCH,
};
use crate::slurm_adapter::{RemoteRunner, map_slurm_state};
use crate::ssh::shell_quote;

const READ_TIMEOUT: Duration = Duration::from_secs(8);
const SUBMIT_TIMEOUT: Duration = Duration::from_secs(30);
const STATUS_TIMEOUT: Duration = Duration::from_secs(15);
/// The step before `sbatch` when it also lists the scenes for the job spec: that part ends
/// itself after 90 seconds (`job_spec::files_script`), so it never makes the step fail.
const JOB_SPEC_TIMEOUT: Duration = Duration::from_secs(150);

/// Wall time of a custom pipeline's run when the form leaves it empty. A built-in model's
/// run never uses it: its default is the CLI's own estimate (`RunPlan::time_estimate`).
pub const DEFAULT_WALLTIME: &str = "04:00:00";
/// Number of frames a contract check runs (the plan's stored script), for reference.
pub const SUBMIT_TIMEOUT_SECS: u64 = SUBMIT_TIMEOUT.as_secs();

/// A built-in run's job gets its signal a tenth of its time limit before the limit, but at
/// least STOP_NOTICE_MIN_S and at most STOP_NOTICE_MAX_S; a job below STOP_NOTICE_FLOOR_S gets
/// none. The CLI's job has the same numbers (coperceive/models/slurm.py).
const STOP_NOTICE_MIN_S: u64 = 60;
const STOP_NOTICE_MAX_S: u64 = 300;
const STOP_NOTICE_FLOOR_S: u64 = 300;

/// How many seconds before the time `limit` a built-in run's job is asked to stop; None for a
/// limit too short to give some of it away, and for one that is no duration (`UNLIMITED`).
fn stop_notice_s(limit: &str) -> Option<u64> {
    let seconds = crate::run_plan::slurm_seconds(limit)?;
    (seconds >= STOP_NOTICE_FLOOR_S)
        .then(|| (seconds / 10).clamp(STOP_NOTICE_MIN_S, STOP_NOTICE_MAX_S))
}

/// The stop of a built-in run's job, word for word `STOP_LINES` of coperceive/models/slurm.py
/// (tests/test_plan_parity.py compares them). A step (the run, then the scoring) runs in the
/// background: for a command in the foreground bash would run the trap only after that command
/// has ended. The trap passes the stop on and the loop waits again, because a signal ends
/// `wait` early. rsync sets its own handlers, also for a signal that its shell ignores, so
/// `trap ''` alone does not protect a copy.
const STOP_LINES: [&str; 32] = [
    "# Before its time limit or after a cancel the job gets a signal. It is passed on to the step",
    "# that runs, which then ends early. Every finished scene is kept.",
    "STOPPED=",
    "STEP=",
    "run_step() {",
    "  \"$@\" &",
    "  STEP=$!",
    "  [ -z \"$STOPPED\" ] || kill -TERM \"$STEP\" 2>/dev/null || true",
    "  WAITING=1",
    "  while [ -n \"$WAITING\" ]; do",
    "    WAITING=",
    "    wait \"$STEP\"",
    "    STEP_RC=$?",
    "  done",
    "  STEP=",
    "  return \"$STEP_RC\"",
    "}",
    "# A signal ends rsync with 20 even when this shell ignores it: that copy is started again.",
    "rsync() {",
    "  local rc=20",
    "  while [ \"$rc\" -eq 20 ]; do",
    "    rc=0",
    "    command rsync \"$@\" || rc=$?",
    "  done",
    "  return \"$rc\"",
    "}",
    "trap '",
    "  STOPPED=1",
    "  WAITING=1",
    "  [ -z \"$STEP\" ] || kill -TERM \"$STEP\" 2>/dev/null || true",
    "  echo \"stop requested: this job ends early, its finished scenes are kept\" >&2",
    "' TERM INT",
];

/// What the user can change in Advanced before submitting.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SubmitOptions {
    /// Slurm time limit. Empty: a built-in run takes the plan's `time_estimate` (as
    /// `coperceive model run --slurm` estimates it) and is refused without one; a custom
    /// pipeline takes DEFAULT_WALLTIME.
    #[serde(default)]
    pub walltime: String,
    #[serde(default)]
    pub cpus_per_task: Option<u32>,
    #[serde(default)]
    pub account: Option<String>,
    #[serde(default)]
    pub qos: Option<String>,
    /// `None` keeps the plan's GPU default; `Some("")` explicitly requests no
    /// GPU; `Some(gres)` requests that GRES string, which must be `gpu:<count>` or
    /// `gpu:<type>:<count>` (`crate::hpc::validate_gres_override`). The form drops outer
    /// whitespace before it sends the value (`submitOptionsFromForm`), as the command line
    /// does for `--slurm-gres`; a value that still has any is refused here, never trimmed.
    #[serde(default)]
    pub gres: Option<String>,
    /// The run's own node features for `#SBATCH --constraint`: feature names joined by `&`
    /// or by `|` (`crate::hpc::validate_constraint_override`). `None` or blank keeps the
    /// model manifest's `slurm_constraint` (a custom pipeline has none).
    #[serde(default)]
    pub constraint: Option<String>,
}

impl Default for SubmitOptions {
    fn default() -> Self {
        Self {
            walltime: String::new(),
            cpus_per_task: None,
            account: None,
            qos: None,
            gres: None,
            constraint: None,
        }
    }
}

/// The complete script shown before submission, plus a hash of exactly that text.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SubmissionPreview {
    pub plan_id: String,
    pub job_name: String,
    pub partition: String,
    pub walltime: String,
    pub cpus_per_task: Option<u32>,
    /// The GRES line in the preview, or None for a CPU-only job.
    pub gres: Option<String>,
    /// The node features in the preview's `--constraint` line (the run's own, else the
    /// model manifest's), or None when the job has no such line.
    #[serde(default)]
    pub constraint: Option<String>,
    pub script: String,
    /// The run's job spec, as it is written on the cluster just before the job is submitted
    /// (`crate::job_spec`), and where. None for a custom pipeline and when there is none.
    #[serde(default)]
    pub job_spec: Option<String>,
    #[serde(default)]
    pub job_spec_path: Option<String>,
    /// Why a built-in run has no job spec, or what the spec leaves out; else empty.
    #[serde(default)]
    pub job_spec_note: String,
    /// Hash of `script` and `job_spec`; the confirm call must send it back unchanged.
    pub preview_hash: String,
    /// The registered code the script runs, for the confirmation; None for the plugin's own.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub code: Option<CodeFacts>,
}

/// What happened when the user confirmed a submission.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct JobSubmitOutcome {
    pub job_id: String,
    pub state: JobState,
    /// Slurm's queue reason when the job is pending (e.g. "Resources").
    #[serde(default)]
    pub queue_reason: Option<String>,
    /// The plan the submitted job belongs to.
    pub plan_id: String,
    /// Why the submitted built-in run has no job spec on the cluster; None when it has one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub job_spec_note: Option<String>,
}

fn script_hash(script: &str) -> String {
    let mut hasher = std::collections::hash_map::DefaultHasher::new();
    script.hash(&mut hasher);
    format!("{:016x}", hasher.finish())
}

pub(crate) fn safe_job_name(plan_id: &str) -> String {
    let clean: String = plan_id
        .chars()
        .map(|ch| {
            if ch.is_ascii_alphanumeric() || ch == '-' || ch == '_' {
                ch
            } else {
                '-'
            }
        })
        .collect();
    format!("coperceive-run-{clean}")
}

/// Reads the plan the app saved under `results_root/plans/<id>.json` (0600).
///
/// Submission never trusts a client-supplied plan body: the server's saved copy
/// is the input, which the save step already revalidated against the profile.
pub fn load_saved_plan(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    plan_id: &str,
) -> Result<RunPlan, String> {
    validate_plan_id(plan_id)?;
    let path = format!(
        "{}/plans/{}.json",
        profile.results_root.trim_end_matches('/'),
        plan_id
    );
    profile.validate_output_dir(&path)?;
    let command = format!("sh -c 'cat -- \"$1\"' sh {}", shell_quote(&path));
    let result = runner
        .run(&command, READ_TIMEOUT, None)
        .map_err(|error| format!("Could not read the saved plan: {error}"))?;
    if !result.success {
        return Err(format!(
            "No readable saved plan at {path}. Save the plan first, then submit it."
        ));
    }
    let plan: RunPlan = serde_json::from_str(&result.stdout)
        .map_err(|error| format!("The saved plan is not valid JSON: {error}"))?;
    if plan.id != plan_id {
        return Err("The saved plan has a different id than the one requested.".to_string());
    }
    if !plan.nothing_submitted {
        return Err("This plan records a submission; it cannot be submitted again.".to_string());
    }
    Ok(plan)
}

/// Always give a job its own scratch subdirectory. The profile template may be a
/// per-user folder such as `/local/alice`; removing that on exit would delete the
/// user's whole scratch. A template that already ends in SLURM_JOB_ID is used
/// as-is because it is already job-owned.
pub(crate) fn job_scratch_dir(template: &str) -> String {
    let trimmed = template.trim_end_matches('/');
    if trimmed.ends_with("$SLURM_JOB_ID") || trimmed.ends_with("${SLURM_JOB_ID}") {
        trimmed.to_string()
    } else {
        format!("{trimmed}/coperceive-${{SLURM_JOB_ID}}")
    }
}

/// Renders the complete Slurm job for the full run described by `plan`.
///
/// Deterministic: the same plan and options render the same script, so the
/// confirm call can recompute it and require the user's preview hash to match.
pub fn render_run_script(
    profile: &ServerProfile,
    plan: &RunPlan,
    options: &SubmitOptions,
) -> Result<SubmissionPreview, String> {
    if !plan.nothing_submitted {
        return Err("This plan records a submission; it cannot be submitted again.".to_string());
    }
    // A genuinely old plan is one saved before model/raw_root/media_root/work_dir were
    // introduced (9b4d9a0): serde defaults leave all of them empty. work_dir is the marker
    // for that schema version: every built-in plan saved since then records the job's work
    // directory, so an empty one means the plan predates those fields. The media root is
    // not the marker: it is optional. The raw root is not the marker either: a model whose
    // manifest declares no inputs.raw (OpenCOOD CoBEVT) saves a valid plan with an empty
    // one. An empty model is still refused: a built-in plan without one cannot run.
    if plan.pipeline.source == "builtin"
        && (plan.model.trim().is_empty() || plan.work_dir.trim().is_empty())
    {
        return Err(
            "This saved plan predates the model/raw/work fields. Rebuild this plan before submitting."
                .to_string(),
        );
    }
    // A model option with no manifest default (Griffin's ckpt_root) cannot be guessed: a
    // saved plan that records the model's option keys but no value is refused here, before
    // anything is submitted. A plan saved before model_options existed has none recorded;
    // its argv then lacks the option and `coperceive model run` refuses it by name.
    if plan.pipeline.source == "builtin" && !EVAL_PROTOCOLS.contains(&plan.eval_protocol.trim())
    {
        return Err(
            "This saved plan records an unknown AP protocol. Rebuild this plan before submitting."
                .to_string(),
        );
    }
    // A saved plan's evaluation preset is checked again: the shape of a preset id, on a
    // plan that scores its run. A plan edited by hand cannot put another word in the job.
    if requested_eval_preset(&plan.eval_preset, plan.pipeline.source == "builtin" && plan.evaluate).is_err() {
        return Err(
            "This saved plan records an evaluation preset that is not a preset id, or records \
             one for a run that is not scored. Rebuild this plan before submitting."
                .to_string(),
        );
    }
    if plan.pipeline.source == "builtin"
        && plan.model_options.iter().any(|option| option == "ckpt_root")
        && plan.ckpt_root.path.trim().is_empty()
    {
        return Err(
            "This saved plan has no ckpt_root value, but its model declares the required ckpt_root parameter. Rebuild this plan before submitting."
                .to_string(),
        );
    }
    let builtin = plan.pipeline.source == "builtin";
    if builtin
        && plan
            .argv
            .iter()
            .any(|word| word == "--output-dir" || word.starts_with("--output-dir="))
    {
        // Saved before `coperceive model run` got its real flags: such a plan passes
        // --output-dir (and, for Griffin, a checkpoint its manifest refuses).
        return Err(
            "This saved plan was made before built-in runs used coperceive model run's own \
             output flags, and it would fail on the cluster. Rebuild this plan before submitting."
                .to_string(),
        );
    }
    validate_plan_id(&plan.id)?;
    if builtin {
        check_builtin_run_words(plan)?;
        check_plugin_python_words(plan)?;
    }
    check_selection_words(plan)?;
    check_capture_words(plan)?;
    check_code_words(plan)?;
    profile.validate()?;
    plan.environment.validate()?;
    validate_plan_destinations(profile)?;
    profile.validate_output_dir(&plan.output_dir)?;
    if plan.argv.is_empty()
        || plan.argv.iter().any(|element| element.is_empty() || element.contains('\n'))
    {
        return Err("The plan's command arguments are empty or contain a line break.".to_string());
    }

    let mut defaults = profile.defaults.clone();
    // The profile never supplies a GPU default. A model evaluation uses the
    // plan's default GPU (one of the partition's detected type); the user can
    // explicitly choose no GPU with an empty string.
    defaults.gres = match options.gres.as_deref() {
        None => plan.gres.clone().filter(|value| !value.trim().is_empty()),
        Some(value) if value.trim().is_empty() => None,
        Some(value) => Some(crate::hpc::validate_gres_override(value)?.to_string()),
    };
    // The run's own node features, held to the same small grammar as the CLI's
    // --slurm-constraint. Blank means the user set none.
    let own_constraint = match options.constraint.as_deref() {
        Some(value) if !value.trim().is_empty() => {
            Some(crate::hpc::validate_constraint_override(value)?)
        }
        _ => None,
    };
    let resources = plan.model_resources.as_ref().filter(|_| builtin);
    if defaults.gres.is_none() && resources.is_some_and(|resources| resources.gpu) {
        return Err(format!(
            "The model {} needs a GPU (gpu: true in its manifest), so it cannot be submitted \
             without one. Keep the plan's GPU request ({}) or choose another GPU. Nothing was \
             submitted.",
            plan.model,
            plan.gres.as_deref().unwrap_or("gpu:1")
        ));
    }
    defaults.time_limit = Some(run_walltime(plan, builtin, &options.walltime, partition_name(&defaults))?);
    if let Some(cpus) = options.cpus_per_task {
        defaults.cpus_per_task = Some(cpus);
    }
    // The manifest's CPUs and memory when neither the profile nor the user set them, as
    // plan_sbatch writes `--cpus-per-task` and `--mem` (coperceive/models/slurm.py).
    if let Some(resources) = resources {
        if defaults.cpus_per_task.is_none() {
            defaults.cpus_per_task = resources.cpus;
        }
        if defaults.memory.is_none() {
            defaults.memory = resources.memory_gb.map(|gb| format!("{gb}G"));
        }
    }
    if let Some(account) = options.account.as_deref().filter(|value| !value.trim().is_empty()) {
        defaults.account = Some(account.to_string());
    }
    if let Some(qos) = options.qos.as_deref().filter(|value| !value.trim().is_empty()) {
        defaults.qos = Some(qos.to_string());
    }
    defaults.validate()?;
    if builtin {
        // The limit in the form the job spec holds, so that a rerun of the job writes the same
        // line: `4:00:00` is written `04:00:00`. `UNLIMITED` stays as it is.
        let typed = defaults.time_limit.take().unwrap_or_default();
        defaults.time_limit = Some(crate::repro::card_time_limit(&typed).unwrap_or(typed));
    }
    let partition = defaults
        .partition
        .as_deref()
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .ok_or_else(|| {
            "Choose a partition on the server profile before submitting a job.".to_string()
        })?;
    let job_name = safe_job_name(&plan.id);
    let safe_output = plan.output_dir.trim_end_matches('/').to_string();
    // A built-in run logs where coperceive model run --slurm does: <logs>/%x-%j, with %x
    // the job name; a custom pipeline into results_root under its job name.
    let (log_out, log_err) = if builtin {
        let logs = plan
            .logs_dir
            .as_deref()
            .ok_or_else(|| "The saved plan does not record its log folder.".to_string())
            .and_then(|logs| crate::run_plan::checked_logs_dir(logs).map(str::to_string))
            .map_err(|error| format!("{error} Rebuild this plan before submitting."))?;
        let logs = logs.trim_end_matches('/').to_string();
        (format!("{logs}/%x-%j.out"), format!("{logs}/%x-%j.err"))
    } else {
        let root = profile.results_root.trim_end_matches('/');
        (format!("{root}/{job_name}-%j.out"), format!("{root}/{job_name}-%j.err"))
    };
    let mut lines: Vec<String> = vec![
        "#!/bin/bash".to_string(),
        format!("# Full evaluation run for plan {}.", plan.id),
        format!("# Pipeline: {}.", plan.pipeline.name),
        "# Rendered by Coperceive from the saved plan and the server profile.".to_string(),
        "# The user reviewed this exact script before confirming the submission.".to_string(),
    ];
    if own_constraint.is_some() {
        lines.push("# --constraint is this run's own request, set under Advanced.".to_string());
    }
    lines.push(format!("#SBATCH --job-name={job_name}"));
    lines.push(format!("#SBATCH --partition={partition}"));
    // The order plan_sbatch writes: GRES, CPUs, memory, time.
    match defaults.gres.as_deref() {
        Some(gres) => lines.push(format!("#SBATCH --gres={gres}")),
        None => lines.push("# No GPU requested (CPU-only job).".to_string()),
    }
    if let Some(cpus) = defaults.cpus_per_task {
        lines.push(format!("#SBATCH --cpus-per-task={cpus}"));
    }
    if let Some(memory) = defaults.memory.as_deref() {
        lines.push(format!("#SBATCH --mem={memory}"));
    }
    lines.push(format!(
        "#SBATCH --time={}",
        defaults.time_limit.clone().unwrap_or_default()
    ));
    if let Some(notice) = defaults.time_limit.as_deref().filter(|_| builtin).and_then(stop_notice_s) {
        // B: the job's shell alone, whose trap passes it on (STOP_LINES).
        lines.push(format!("#SBATCH --signal=B:TERM@{notice}"));
    }
    // The run's own node features first, as plan_sbatch takes --slurm-constraint: that pair
    // is the user's statement, and the scheduler judges it. Else the manifest's GPU pin,
    // written whatever type discovery found, with a typed GPU request checked against it.
    let constraint = match own_constraint {
        Some(constraint) => Some(constraint),
        None => match resources.and_then(|resources| resources.constraint.as_deref()) {
            Some(constraint) => {
                let constraint = checked_constraint(constraint)?;
                check_gres_type(defaults.gres.as_deref(), constraint)?;
                Some(constraint)
            }
            None => None,
        },
    };
    if let Some(constraint) = constraint {
        lines.push(format!("#SBATCH --constraint=\"{constraint}\""));
    }
    if let Some(account) = defaults.account.as_deref() {
        lines.push(format!("#SBATCH --account={account}"));
    }
    if let Some(qos) = defaults.qos.as_deref() {
        lines.push(format!("#SBATCH --qos={qos}"));
    }
    lines.push(format!("#SBATCH --output={log_out}"));
    lines.push(format!("#SBATCH --error={log_err}"));
    if builtin {
        // plan_sbatch always asks Slurm to mail the end or failure of the run.
        lines.push("#SBATCH --mail-type=END,FAIL".to_string());
    }
    lines.push(String::new());
    lines.push("set -euo pipefail".to_string());
    lines.push(format!(
        "SCRATCH_DIR=\"{}\"",
        job_scratch_dir(&profile.scratch_template)
    ));
    lines.push("mkdir -p -m 0700 -- \"$SCRATCH_DIR\"".to_string());
    lines.push("trap 'rm -rf -- \"$SCRATCH_DIR\"' EXIT".to_string());
    lines.push("export TMPDIR=\"$SCRATCH_DIR/tmp\"".to_string());
    lines.push("mkdir -p -m 0700 -- \"$TMPDIR\"".to_string());
    if builtin {
        // model run's --work: the job's scratch, as the CLI's `--work "$SCRATCH/work"`.
        lines.push(format!("mkdir -p -m 0700 -- \"{WORK_IN_SCRATCH}\""));
    }
    lines.push(format!("OUT_DIR=\"{}\"", safe_output));
    lines.push("mkdir -p -m 0700 -- \"$OUT_DIR\"".to_string());
    lines.push(String::new());
    lines.extend(environment_lines(&plan.environment, builtin));
    if let Some(comment) = dropped_python_comment(profile, plan, builtin) {
        lines.push(comment);
    }
    if builtin {
        lines.extend(pythonpath_line(plan)?);
    }
    // environment.json: a built-in run records it after `model run`, in the run directory
    // beside run.json (`<out>/<run_id>/environment.json`), as plan_sbatch does; a custom
    // pipeline before its run, in its output directory.
    let (capture_comment, capture_python) =
        if builtin && plan.environment.kind != EnvironmentKind::Container {
            let (python, comment) = capture_interpreter(plan)?;
            (comment, python)
        } else {
            (None, "python3".to_string())
        };
    if !builtin {
        lines.extend(crate::slurm_adapter::environment_capture_lines(
            &capture_python,
            "\"$OUT_DIR/environment.json\"",
        ));
    }
    lines.push(format!(
        "echo \"Starting run for plan {} on $(hostname)\"",
        plan.id
    ));

    let mut command = plan.argv.clone();
    // The app appends its own --output-dir; remove the plan's copy in either
    // form so the script cannot contain two different output directories.
    strip_output_dir(&mut command);
    // A built-in model runs `coperceive model run`, which writes under its own --out
    // and --run-id (the plan's output directory and id) and has no --output-dir.
    let run_command = if builtin {
        quoted_command_with(&command, &[("--work", "\"$SCRATCH_DIR/work\"")])
    } else {
        format!("{} --output-dir \"$OUT_DIR\"", quoted_command(&command))
    };
    let container_image = match plan.environment.kind {
        EnvironmentKind::Container => plan
            .environment
            .container_image
            .as_deref()
            .filter(|image| !image.is_empty()),
        _ => None,
    };
    let run_line = match plan.environment.kind {
        EnvironmentKind::Container => {
            let image = container_image.ok_or_else(|| {
                "This plan uses a container environment but has no image path.".to_string()
            })?;
            format!(
                "apptainer exec --cleanenv --bind \"$SCRATCH_DIR\" --bind \"$OUT_DIR\" {} {run_command}",
                shell_quote(image)
            )
        }
        _ => run_command,
    };
    if builtin {
        // As plan_sbatch: the run's status is kept so the work directory's logs and
        // artefacts come home whether or not it finished; then the job exits with it.
        lines.extend(STOP_LINES.map(str::to_string));
        lines.push(
            "# The run's exit status is kept: its logs and artefacts come home below either way."
                .to_string(),
        );
        lines.push("set +e".to_string());
        lines.push("run_step \\".to_string());
        lines.push(run_line);
        lines.push("RC=$?".to_string());
        lines.push("set -e".to_string());
        lines.push("echo \"model run exit $RC\"".to_string());
        lines.push("(  # A second signal ends no copy: only this job's shell notes it.".to_string());
        lines.push("trap '' TERM INT".to_string());
        // `model run` made the run directory unless it failed early; made here either way
        // so the record lands, as plan_sbatch's `mkdir -p "$SCRATCH/out/$RUN_ID"`.
        lines.push(format!("mkdir -p -m 0700 -- \"$OUT_DIR/{}\"", plan.id));
        lines.extend(capture_comment);
        lines.extend(crate::slurm_adapter::environment_capture_lines(
            &capture_python,
            &format!("\"$OUT_DIR/{}/environment.json\"", plan.id),
        ));
        lines.push(
            "# The work directory's logs and artefacts, not its inputs or any toolkit copy."
                .to_string(),
        );
        lines.push(format!(
            "rsync -a {} \"$SCRATCH_DIR/work/\" \"$OUT_DIR/work/\"",
            work_copy_filter(plan)?.join(" ")
        ));
        lines.push(")".to_string());
        if plan.evaluate {
            lines.extend(evaluate_lines(plan, &|command| match container_image {
                Some(image) => format!(
                    "apptainer exec --cleanenv --bind \"$SCRATCH_DIR\" --bind \"$OUT_DIR\" {} {command}",
                    shell_quote(image)
                ),
                None => command,
            })?);
        }
        lines.push("if [ \"$RC\" -ne 0 ]; then exit \"$RC\"; fi".to_string());
        lines.push(String::new());
        // What `model run` writes: <out>/<run_id>/run.json and one
        // <out>/<run_id>/<scene>/boxes.parquet per scene with boxes.
        lines.extend(model_run_output_checks("$OUT_DIR", &plan.id));
    } else {
        lines.push(run_line);
        lines.push(String::new());
        lines.push(
            "test -s \"$OUT_DIR/predictions.jsonl\" || { echo \"The run wrote no \
             predictions.jsonl; it does not meet the output contract.\" >&2; exit 1; }"
                .to_string(),
        );
        lines.push(
            "test -s \"$OUT_DIR/metrics.json\" || { echo \"The run wrote no metrics.json; it \
             does not meet the output contract.\" >&2; exit 1; }"
                .to_string(),
        );
    }
    lines.push(format!(
        "echo \"Run finished for plan {}: $OUT_DIR\"",
        plan.id
    ));
    lines.push(String::new());
    let script = lines.join("\n");
    let mut preview = SubmissionPreview {
        plan_id: plan.id.clone(),
        job_name,
        partition: partition.to_string(),
        walltime: defaults.time_limit.clone().unwrap_or_default(),
        cpus_per_task: defaults.cpus_per_task,
        gres: defaults.gres.clone(),
        constraint: constraint.map(str::to_string),
        preview_hash: script_hash(&script),
        script,
        job_spec: None,
        job_spec_path: None,
        job_spec_note: String::new(),
        code: code_facts(plan),
    };
    if builtin {
        match job_spec::job_spec(profile, plan, options, &preview) {
            Ok((text, note)) => {
                preview.preview_hash = script_hash(&format!("{}\0{text}", preview.script));
                preview.job_spec = Some(text);
                preview.job_spec_path = Some(job_spec::spec_path(plan));
                preview.job_spec_note = note;
            }
            Err(note) => preview.job_spec_note = note,
        }
    }
    Ok(preview)
}

fn partition_name(defaults: &crate::hpc::JobDefaults) -> &str {
    defaults.partition.as_deref().map(str::trim).unwrap_or("")
}

/// The job's `--time`: the form's walltime; when it is empty, a built-in run's
/// `time_estimate` (`plan_sbatch`'s estimate, never a fixed default) and a custom
/// pipeline's DEFAULT_WALLTIME. A walltime longer than the partition's discovered limit
/// is refused here, before the preview; with no discovered limit nothing is refused.
fn run_walltime(plan: &RunPlan, builtin: bool, given: &str, partition: &str) -> Result<String, String> {
    let walltime = match given.trim() {
        "" if builtin => plan.time_estimate.clone().ok_or_else(|| {
            "Enter the walltime for this run: the plan has no time estimate (the cluster could \
             not count the scenes or does not report the model's timing). Nothing was submitted."
                .to_string()
        })?,
        "" => DEFAULT_WALLTIME.to_string(),
        text => text.to_string(),
    };
    if let Some(limit) = plan.partition_max_time.as_deref() {
        if let (Some(wanted), Some(max)) = (
            crate::run_plan::slurm_seconds(&walltime),
            crate::run_plan::slurm_seconds(limit),
        ) {
            if wanted > max {
                return Err(format!(
                    "The walltime {walltime} is longer than partition {partition}'s time limit \
                     {limit}, so Slurm would refuse the job. Enter {limit} or less. Nothing was \
                     submitted."
                ));
            }
        }
    }
    Ok(walltime)
}

/// A typed GPU request (`gpu:<type>:<n>`) must be a type the manifest's constraint names:
/// `gpu:a100:1` beside `--constraint="a40"` fits no node. An untyped `gpu:<n>` leaves the
/// type to the constraint, as `plan_sbatch` writes it. Only the manifest's constraint is
/// checked: when the run sets its own node features the pair is the user's statement (a
/// site may name GPU types and node features differently), as `check_gres_type` in
/// coperceive/models/slurm.py.
fn check_gres_type(gres: Option<&str>, constraint: &str) -> Result<(), String> {
    let Some(gres) = gres else {
        return Ok(());
    };
    for request in gres.split(',') {
        let parts: Vec<&str> = request.trim().split(':').collect();
        let gpu_type = match parts.as_slice() {
            ["gpu", kind, _] => Some(*kind),
            ["gpu", kind] if !kind.chars().all(|ch| ch.is_ascii_digit()) => Some(*kind),
            _ => None,
        };
        let Some(gpu_type) = gpu_type else {
            continue;
        };
        let named = constraint
            .split(|ch: char| !(ch.is_ascii_alphanumeric() || matches!(ch, '_' | '-' | '.')))
            .any(|feature| feature.eq_ignore_ascii_case(gpu_type));
        if !named {
            return Err(format!(
                "The GPU request {gres} asks for {gpu_type}, but the model's manifest pins the \
                 GPU with --constraint=\"{constraint}\", which does not name it, so no node may \
                 fit. Choose gpu:1 (the constraint picks the type) or a type it names; if this \
                 site names GPU types and node features differently, set the node features for \
                 this run as well (Advanced). Nothing was submitted."
            ));
        }
    }
    Ok(())
}

/// `export PYTHONPATH=<root>`, quoted as `plan_sbatch` quotes its own (`shlex.quote`):
/// the root of the coperceive the run's python imports, read on the cluster. Nothing
/// when the interpreter could not be known (said in a comment).
fn pythonpath_line(plan: &RunPlan) -> Result<Vec<String>, String> {
    if plan.environment.kind == EnvironmentKind::Container {
        return Ok(Vec::new());
    }
    let root = plan.run_interpreter.as_ref().and_then(|found| found.package_root.as_deref());
    let Some(root) = root else {
        return Ok(vec![
            "# No PYTHONPATH: the interpreter of this run could not be read when the plan was \
             checked."
                .to_string(),
        ]);
    };
    if !root.starts_with('/') || root.chars().any(char::is_control) {
        return Err(format!(
            "The saved plan's coperceive root {root:?} is not an absolute path without control \
             characters. Rebuild this plan before submitting."
        ));
    }
    Ok(vec![format!(
        "export PYTHONPATH={}  # the coperceive the run's python imports, as plan_sbatch exports its own",
        shell_quote(root)
    )])
}

/// For a built-in plan on a modules profile: a comment naming the profile's python
/// modules the job does not load, because the interpreter's own python module (loaded
/// first) would be swapped by them (`with_interpreter_module`, run_plan.rs).
fn dropped_python_comment(profile: &ServerProfile, plan: &RunPlan, builtin: bool) -> Option<String> {
    if !builtin || plan.environment.kind != EnvironmentKind::Modules {
        return None;
    }
    let module = plan.run_interpreter.as_ref()?.module.as_deref()?;
    let dropped = crate::run_plan::dropped_python_modules(
        &profile.environment.modules,
        &plan.environment.modules,
        module,
    );
    if dropped.is_empty() {
        return None;
    }
    // Escaped: a module name is free text in the profile, and this is a comment line.
    let named: Vec<String> = dropped.iter().map(|name| name.escape_default().to_string()).collect();
    Some(format!(
        "# Not loaded: the profile's {}. Loaded after the interpreter's {} it would swap it; \
         plan_sbatch loads only the interpreter's python module.",
        named.join(", "),
        module.escape_default()
    ))
}

/// The rsync filter for the work directory, as `work_copy_filter` in
/// coperceive/models/slurm.py: the closure's transient artefacts excluded first, then
/// every `*.log` and the artefacts (rsync takes the first rule that matches).
fn work_copy_filter(plan: &RunPlan) -> Result<Vec<String>, String> {
    let mut filter = Vec::new();
    for item in plan
        .model_resources
        .as_ref()
        .map(|resources| resources.transient_artifacts.as_slice())
        .unwrap_or_default()
    {
        let safe = item.split('/').count() == 2
            && item.split('/').all(|part| {
                !part.is_empty()
                    && part != ".."
                    && part
                        .chars()
                        .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '-' | '_' | '.'))
            });
        if !safe {
            return Err(format!(
                "The saved plan names a transient artefact {item:?} that is not <model>/<name>. \
                 Rebuild this plan before submitting."
            ));
        }
        filter.push(format!("--exclude='artifacts/{item}/***'"));
    }
    filter.extend(
        [
            "--include='*/'",
            "--include='*.log'",
            "--include='artifacts/***'",
            "--exclude='*'",
            "--prune-empty-dirs",
        ]
        .map(str::to_string),
    );
    Ok(filter)
}

/// The manifest's `slurm_constraint`, checked before it goes into a `#SBATCH` line: a
/// Slurm feature expression (`a40`, `a40|a100`, `[a40*2&ib]`) and nothing that could end
/// the quoted value or the line.
fn checked_constraint(constraint: &str) -> Result<&str, String> {
    let ok = !constraint.is_empty()
        && constraint.chars().all(|ch| {
            ch.is_ascii_alphanumeric() || matches!(ch, '_' | '-' | '.' | '&' | '|' | ',' | ':' | '[' | ']' | '*' | '!' | '(' | ')')
        });
    if ok {
        Ok(constraint)
    } else {
        Err(format!(
            "The saved plan's GPU constraint {constraint:?} is not a Slurm feature expression \
             coperceive can write. Check slurm_constraint in the model's manifest, then rebuild \
             this plan."
        ))
    }
}

/// The interpreter `environment.json` records for a built-in run: the one that runs
/// `coperceive model run`, never whatever `python3` the node finds first. It was read on
/// the cluster when the plan was checked and saved (`RunInterpreter`, run_plan.rs):
///
/// - `<python> -m coperceive`: that python.
/// - `<dir>/coperceive` (a console script): the `python` beside it, else the interpreter
///   its shebang names (pipx and `/usr/local/bin` have no `python` beside the script).
/// - a bare `coperceive` on a conda or venv profile: the profile's interpreter, whose bin
///   directory the job puts first on PATH.
/// - otherwise (`#!/usr/bin/env python3`, a bare `coperceive` on a modules profile) the
///   interpreter cannot be known before the job runs: `python3`, and the comment says so.
///
/// Returns the quoted interpreter and a comment line naming the choice. A value with a
/// line break or another control character is refused: it would end the comment line.
fn capture_interpreter(plan: &RunPlan) -> Result<(String, Option<String>), String> {
    let found = plan.run_interpreter.as_ref().ok_or_else(|| {
        "This saved plan does not record the interpreter that runs coperceive or its python \
         module, so the job could not load it. Rebuild this plan before submitting."
            .to_string()
    })?;
    for value in [found.python.as_deref().unwrap_or(""), found.program.as_str()] {
        if value.chars().any(char::is_control) {
            return Err(format!(
                "The saved plan's interpreter {value:?} contains a line break or another \
                 control character, which cannot go into the job script. Fix the server \
                 profile, then rebuild this plan."
            ));
        }
    }
    // The source is read back from the saved plan with the rest, and is named in the
    // comment below: only the values save_run_plan writes (RunInterpreter) are accepted.
    if !matches!(found.source.as_str(), "command" | "beside" | "shebang" | "profile" | "unknown") {
        return Err(format!(
            "The saved plan records the interpreter as found by {:?}, which this app does not \
             write. Rebuild this plan before submitting.",
            found.source
        ));
    }
    let program = &found.program;
    let Some(python) = found.python.as_deref() else {
        return Ok((
            "python3".to_string(),
            Some(format!(
                "# environment.json: the interpreter of {program} cannot be known before the \
                 job runs (no python beside it and no shebang naming one), so python3 is \
                 recorded instead."
            )),
        ));
    };
    let comment = match found.source.as_str() {
        "command" => None,
        "beside" => Some(format!(
            "# environment.json: {python}, the interpreter beside {program} in its bin \
             directory."
        )),
        "shebang" => Some(format!(
            "# environment.json: {python}, the interpreter the shebang of {program} names \
             (read when the plan was checked)."
        )),
        "profile" => Some(format!(
            "# environment.json: {python}, the profile's interpreter; its bin directory is \
             first on PATH, where coperceive resolves."
        )),
        other => Some(format!("# environment.json: {python} ({other}).")),
    };
    Ok((shell_quote(python), comment))
}

/// A built-in plan's `model run` must write where the plan says: `--out` is the plan's
/// output directory, `--run-id` its id and `--work` the job's scratch. The post-run
/// checks and the results views rely on it, so a saved plan that says otherwise (stale
/// or edited) is refused, as `--output-dir` is.
/// "Score the run after it finishes": the job's scoring step, as the CLI's
/// `model run --evaluate --slurm` job writes it (`coperceive/models/slurm.py`
/// `evaluate_lines`): `eval run` on the run's scenes and predictions, guarded by its
/// `run.json` (none = a failure, never a silent skip), and `RC=5` only when the model
/// exited 0 and scoring did not. The model's own non-zero code always wins. A job that was
/// asked to stop starts no scoring (`STOPPED` and `run_step` are those of [`STOP_LINES`]).
/// Unlike the CLI's job, the app's run writes straight to `$OUT_DIR` and reads its scenes in
/// place, so there is nothing to stage or copy home. `wrap` puts a container's
/// `apptainer exec` in front, as on the run line.
fn evaluate_lines(plan: &RunPlan, wrap: &dyn Fn(String) -> String) -> Result<Vec<String>, String> {
    let start = plan
        .argv
        .windows(2)
        .position(|pair| pair[0] == "model" && pair[1] == "run")
        .ok_or_else(|| "This saved built-in plan does not run coperceive model run.".to_string())?;
    let scenes = plan.argv[start + 2..]
        .windows(2)
        .find(|pair| pair[0] == "--scenes")
        .map(|pair| pair[1].clone())
        .ok_or_else(|| {
            "This saved built-in plan's run line names no --scenes to score. Rebuild this plan \
             before submitting."
                .to_string()
        })?;
    let mut words: Vec<String> = plan.argv[..start].to_vec();
    words.extend(
        ["eval", "run", plan.id.as_str(), "--root", scenes.as_str(), "--predictions", "$OUT_DIR"]
            .map(str::to_string),
    );
    // The scenes the run selected: the app scores the scenes folder in place, so it names
    // them, where the CLI scores the copy that holds only them (ADR 0029).
    if !plan.scene_ids.is_empty() {
        words.extend(["--scenes".to_string(), plan.scene_ids.join(",")]);
    }
    // The run's AP protocol, passed only when not the default, as on the run line, or
    // whenever the run line records it.
    if plan.eval_protocol.trim() == "legacy" || plan.record_protocol {
        words.extend([
            "--protocol".to_string(),
            plan.eval_protocol.trim().to_string(),
        ]);
    }
    // The evaluation preset, last, as the CLI's scoring line ends with `--preset <id>`
    // (`coperceive/models/slurm.py` `evaluate_lines`). render_run_script checked the id.
    if !plan.eval_preset.trim().is_empty() {
        words.extend(["--preset".to_string(), plan.eval_preset.trim().to_string()]);
    }
    let score = wrap(quoted_command_with(&words, &[("--predictions", "\"$OUT_DIR\"")]));
    let run_json = format!("\"$OUT_DIR/{}/run.json\"", plan.id);
    Ok(vec![
        String::new(),
        "# Score the run after it finishes: as 'eval run' does, on the run's scenes.".to_string(),
        "EVAL_RC=0".to_string(),
        "if [ -n \"$STOPPED\" ]; then".to_string(),
        "  echo \"eval run skipped: the job was asked to stop; submit it again to go on\" >&2"
            .to_string(),
        "  EVAL_RC=1".to_string(),
        format!("elif [ -f {run_json} ]; then"),
        "  set +e".to_string(),
        "  run_step \\".to_string(),
        format!("  {score}"),
        "  EVAL_RC=$?".to_string(),
        "  set -e".to_string(),
        "  echo \"eval run exit $EVAL_RC\"".to_string(),
        "else".to_string(),
        "  # No run.json means nothing to score: a failure, never a silent skip.".to_string(),
        format!("  echo \"eval run skipped: no run.json for {}\" >&2", plan.id),
        "  EVAL_RC=1".to_string(),
        "fi".to_string(),
        "# The model's own failure wins; a complete run whose scoring failed exits 5.".to_string(),
        "if [ \"$RC\" -eq 0 ] && [ \"$EVAL_RC\" -ne 0 ]; then RC=5; fi".to_string(),
    ])
}

/// A saved plan's plugin interpreter, checked again before submitting: a full path with
/// no line break, and on the run line exactly once, last, as the plan records it (or not
/// at all without one). A plan edited by hand cannot slip another path into the job.
fn check_plugin_python_words(plan: &RunPlan) -> Result<(), String> {
    validate_plugin_python(&plan.plugin_python)
        .map_err(|error| format!("{error} Rebuild this plan before submitting."))?;
    let flags = plan.argv.iter().filter(|word| word.starts_with(PLUGIN_PYTHON_FLAG)).count();
    let tail = match plan.argv.as_slice() {
        [.., flag, value] if flag == PLUGIN_PYTHON_FLAG => Some(value.as_str()),
        _ => None,
    };
    let matches = if plan.plugin_python.is_empty() {
        flags == 0
    } else {
        flags == 1 && tail == Some(plan.plugin_python.as_str())
    };
    if matches {
        Ok(())
    } else {
        Err(format!(
            "This saved plan's run line does not pass {PLUGIN_PYTHON_FLAG} as the plan records \
             it ({:?}). Rebuild this plan before submitting.",
            plan.plugin_python
        ))
    }
}

/// A saved plan's feature capture, checked again before submitting: a budget only with the
/// capture, never 0, only on a built-in model run, and the run line passing exactly what the
/// plan records (`--capture-features`, then `--capture-max-bytes <bytes>` with a budget),
/// each once, or neither flag. A plan edited by hand cannot put another word in the job.
fn check_capture_words(plan: &RunPlan) -> Result<(), String> {
    let builtin = plan.pipeline.source == "builtin";
    requested_capture(plan.capture_features, plan.capture_max_bytes, builtin)
        .map_err(|error| format!("{error} Rebuild this plan before submitting."))?;
    if !builtin {
        return Ok(()); // a custom pipeline's own arguments are its own
    }
    let count = |flag: &str| {
        plan.argv
            .iter()
            .filter(|word| word.starts_with(flag))
            .count()
    };
    let budget = plan.capture_max_bytes.map(|bytes| bytes.to_string());
    let given = plan
        .argv
        .windows(2)
        .find(|pair| pair[0] == CAPTURE_MAX_BYTES_FLAG)
        .map(|pair| pair[1].clone());
    let matches = count(CAPTURE_FLAG) == usize::from(plan.capture_features)
        && count(CAPTURE_MAX_BYTES_FLAG) == usize::from(budget.is_some())
        && given == budget;
    if matches {
        Ok(())
    } else {
        Err(format!(
            "This saved plan's run line does not pass {CAPTURE_FLAG} and {CAPTURE_MAX_BYTES_FLAG} \
             as the plan records them (capture {}, budget {:?}). Rebuild this plan before \
             submitting.",
            if plan.capture_features { "on" } else { "off" },
            plan.capture_max_bytes
        ))
    }
}

/// A saved plan's scene selection, fault spec and recorded protocol are checked again, and
/// against its run line: the scoring step is built from the plan's fields, so a run line
/// that said otherwise would run other scenes than it scores. Each of `--scene-ids`,
/// `--perturb` and `--protocol` appears at most once among the `model run` words, with the
/// plan's value, and not at all when the plan records none (`--protocol` is recorded for
/// the legacy protocol, and for the default one when `record_protocol` is set). The words
/// that start with `--repair` are exactly the plan's repair, in its order. A custom
/// pipeline's plan records none of them.
fn check_selection_words(plan: &RunPlan) -> Result<(), String> {
    let rebuild = |error: String| format!("{error} Rebuild this plan before submitting.");
    requested_scene_ids(&plan.scene_ids).map_err(rebuild)?;
    requested_perturb(&plan.perturb).map_err(rebuild)?;
    requested_repair(plan.repair.as_ref(), &plan.perturb).map_err(rebuild)?;
    let protocol = plan.eval_protocol.trim();
    let recorded = protocol == "legacy" || plan.record_protocol;
    let builtin = plan.pipeline.source == "builtin";
    if !builtin {
        let faulted = !plan.perturb.is_empty() || plan.repair.is_some();
        if !plan.scene_ids.is_empty() || faulted || plan.record_protocol {
            return Err(rebuild(
                "This saved plan records a scene selection, a fault spec, a repair or a protocol \
                 for a custom pipeline, which takes none."
                    .to_string(),
            ));
        }
        return Ok(());
    }
    let start = plan
        .argv
        .windows(2)
        .position(|pair| pair[0] == "model" && pair[1] == "run");
    let words = &plan.argv[start.map_or(0, |start| start + 2)..];
    let scene_ids = plan.scene_ids.join(",");
    for (flag, expected) in [
        ("--scene-ids", scene_ids.as_str()),
        ("--perturb", plan.perturb.as_str()),
        ("--protocol", if recorded { protocol } else { "" }),
    ] {
        let given: Vec<usize> = words
            .iter()
            .enumerate()
            .filter(|(_, word)| *word == flag || word.starts_with(&format!("{flag}=")))
            .map(|(at, _)| at)
            .collect();
        let matches = match given.as_slice() {
            [] => expected.is_empty(),
            [at] => {
                !expected.is_empty()
                    && words[*at] == flag
                    && words.get(at + 1).map(String::as_str) == Some(expected)
            }
            _ => false,
        };
        if !matches {
            return Err(rebuild(format!(
                "This saved plan's run line does not pass {flag} as the plan records it \
                 ({expected:?})."
            )));
        }
    }
    let repair = repair_words(plan.repair.as_ref());
    if !words
        .iter()
        .filter(|word| word.starts_with("--repair"))
        .eq(&repair)
    {
        return Err(rebuild(format!(
            "This saved plan's run line does not pass --repair as the plan records it \
             ({repair:?})."
        )));
    }
    Ok(())
}

fn check_builtin_run_words(plan: &RunPlan) -> Result<(), String> {
    let Some(start) = plan
        .argv
        .windows(2)
        .position(|pair| pair[0] == "model" && pair[1] == "run")
    else {
        return Err(
            "This saved built-in plan does not run coperceive model run. Rebuild this plan \
             before submitting."
                .to_string(),
        );
    };
    let words = &plan.argv[start + 2..];
    let output_dir = plan.output_dir.trim_end_matches('/');
    for (flag, expected, what) in [
        ("--out", output_dir, "output directory"),
        ("--run-id", plan.id.as_str(), "id"),
        ("--work", WORK_IN_SCRATCH, "job scratch work directory"),
    ] {
        if words.iter().any(|word| word.starts_with(&format!("{flag}="))) {
            return Err(format!(
                "This saved plan passes {flag} in the {flag}=VALUE form, which coperceive does \
                 not write. Rebuild this plan before submitting."
            ));
        }
        let values: Vec<&String> = words
            .iter()
            .enumerate()
            .filter(|(_, word)| *word == flag)
            .filter_map(|(at, _)| words.get(at + 1))
            .collect();
        match values.as_slice() {
            [value] if value.as_str() == expected => {}
            [value] => {
                return Err(format!(
                    "This saved plan runs model run with {flag} {value:?}, but the plan's {what} \
                     is {expected:?}. Rebuild this plan before submitting."
                ))
            }
            [] => {
                return Err(format!(
                    "This saved plan runs model run without {flag}. Rebuild this plan before \
                     submitting."
                ))
            }
            _ => {
                return Err(format!(
                    "This saved plan passes {flag} more than once. Rebuild this plan before \
                     submitting."
                ))
            }
        }
    }
    Ok(())
}

fn quoted_command(argv: &[String]) -> String {
    argv.iter()
        .map(|element| shell_quote(element))
        .collect::<Vec<_>>()
        .join(" ")
}

fn validate_plan_destinations(profile: &ServerProfile) -> Result<(), String> {
    crate::run_plan::validate_plan_destinations(profile)
}

/// Parses `sbatch --parsable` output and requires a numeric job id.
pub(crate) fn parse_job_id(stdout: &str) -> Result<String, String> {
    let first = stdout
        .split_whitespace()
        .next()
        .unwrap_or("")
        .trim()
        .trim_end_matches(';');
    let id = first.split(';').next().unwrap_or("").trim();
    if id.is_empty() || !id.chars().all(|ch| ch.is_ascii_digit()) || id.len() > 20 {
        return Err(format!(
            "The scheduler returned {stdout:?}, which is not a job id. Nothing was submitted \
             by coperceive."
        ));
    }
    Ok(id.to_string())
}

/// Submits a saved plan after the user confirmed the previewed script.
///
/// `confirmed` must be true and `preview_hash` must match the script rendered
/// now; otherwise nothing is submitted. A plan of registered model code is refused here:
/// it needs the server's list ([`submit_listed_plan`]).
pub fn submit_saved_plan(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    plan_id: &str,
    options: &SubmitOptions,
    preview_hash: &str,
    confirmed: bool,
) -> Result<JobSubmitOutcome, String> {
    submit_listed_plan(runner, profile, &[], plan_id, options, preview_hash, confirmed)
}

/// [`submit_saved_plan`] for a server with `codes` in its "Bring your own model" list: a plan
/// made from one of them is refused when it is gone or changed since.
pub fn submit_listed_plan(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    codes: &[SavedCode],
    plan_id: &str,
    options: &SubmitOptions,
    preview_hash: &str,
    confirmed: bool,
) -> Result<JobSubmitOutcome, String> {
    if !confirmed {
        return Err(
            "Confirm the full job script in the confirmation dialog before submitting. Nothing was \
             submitted."
                .to_string(),
        );
    }
    let plan = load_saved_plan(runner, profile, plan_id)?;
    still_registered(codes, plan.code.as_ref())?;
    // The checkpoint and the test split must still be what the save recorded.
    verify_plan_inputs(runner, &plan)?;
    let preview = render_run_script(profile, &plan, options)?;
    if preview.preview_hash != preview_hash {
        return Err(
            "The rendered script changed since you reviewed it. Preview it again before \
             submitting. Nothing was submitted."
                .to_string(),
        );
    }
    // Slurm opens --output/--error before the script runs, so a built-in run's log folder
    // must exist first; the CLI's ~/logs is made here, never in the script. The run's job
    // spec and its scenes listing are written in the same step.
    let builtin = plan.pipeline.source == "builtin";
    let mut job_spec_note = None;
    // Names this submission on the cluster, so that only its own files are taken back.
    let step = crate::run_plan::new_plan_id();
    if builtin {
        let logs = plan.logs_dir.as_deref().unwrap_or_default();
        let request = preview
            .job_spec
            .as_deref()
            .and_then(|text| job_spec::files_request(&plan, text, &step));
        let command = format!(
            "{}; {}",
            job_spec::files_script(&plan, request.is_some(), &step),
            logs_dir_script(logs)
        );
        let limit = if request.is_some() { JOB_SPEC_TIMEOUT } else { SUBMIT_TIMEOUT };
        let made = match runner.run(&command, limit, request.as_deref()) {
            Ok(made) => made,
            // The connection dropped or the limit passed: the step may have run on the
            // cluster all the same, so what it did is taken back here too.
            Err(error) => {
                return Err(format!(
                    "Could not make the log folder {logs}: {}. Nothing was submitted.{}",
                    error.trim_end_matches('.'),
                    undo_job_spec(runner, &plan, &step)
                ))
            }
        };
        job_spec_note = match &request {
            Some(_) => job_spec::files_note(&plan, &made.stdout),
            None => Some(preview.job_spec_note.clone()),
        };
        if !made.success {
            return Err(format!(
                "Could not make the log folder {logs}: {}. Nothing was submitted.{}",
                made.stderr.trim(),
                undo_job_spec(runner, &plan, &step)
            ));
        }
    }
    let submitted = runner
        .run("sbatch --parsable", SUBMIT_TIMEOUT, Some(&preview.script))
        .map_err(|error| {
            if error != crate::ssh::no_answer_within(SUBMIT_TIMEOUT) {
                return format!("Could not submit the job: {error}");
            }
            // The scheduler may have taken the job, or still take it, so its job spec stays as
            // it was written. The words also stand on the page, after the dialog was closed.
            format!(
                "{}, so the job may or may not have been submitted. Choose Cancel if this \
                 confirmation is still open, wait a minute, then open it again: it names job {} \
                 if that job is queued or running.",
                error.trim_end_matches('.'),
                preview.job_name
            )
        })?;
    if !submitted.success {
        let left = if builtin { undo_job_spec(runner, &plan, &step) } else { "" };
        return Err(format!(
            "The scheduler rejected the submission: {}{}{left}",
            if submitted.stderr.trim().is_empty() {
                submitted.stdout.trim()
            } else {
                submitted.stderr.trim()
            },
            if left.is_empty() { "" } else { "." }
        ));
    }
    let job_id = parse_job_id(&submitted.stdout)?;
    let (state, queue_reason) = job_state(runner, &job_id);
    Ok(JobSubmitOutcome {
        job_id,
        state,
        queue_reason,
        plan_id: plan.id,
        job_spec_note,
    })
}

/// What the user has to know when [`undo_job_spec`] was not confirmed.
const JOB_SPEC_LEFT: &str = " The cluster did not confirm that the run's job spec was put back, \
     so it may be that of the script that was not submitted. If this plan was submitted before, \
     make no capsule of its run until you have submitted the plan again, which writes the job \
     spec anew.";

/// After a job that was not submitted: the job spec is again that of the plan's last submitted
/// script. Returns what to add to the error when the cluster does not confirm it, else nothing.
fn undo_job_spec(runner: &dyn RemoteRunner, plan: &RunPlan, step: &str) -> &'static str {
    match runner.run(&job_spec::undo_files_script(plan, step), SUBMIT_TIMEOUT, None) {
        Ok(undone) if undone.success => "",
        _ => JOB_SPEC_LEFT,
    }
}

/// `mkdir -p` of a built-in run's log folder (already refused by `checked_logs_dir` in the
/// render when it has a space or a control character), as a positional parameter.
fn logs_dir_script(logs: &str) -> String {
    format!(
        "sh -c '# coperceive-submit:logs-dir\nmkdir -p -- \"$1\"' sh {}",
        shell_quote(logs)
    )
}

/// Queries the job state (and, while pending, Slurm's queue reason).
pub fn job_state(runner: &dyn RemoteRunner, job_id: &str) -> (JobState, Option<String>) {
    let command = format!(
        "squeue -h -j {} -o '%T|%r' 2>/dev/null",
        job_id
    );
    let mut state = JobState::Unknown;
    let mut reason: Option<String> = None;
    if let Ok(result) = runner.run(&command, STATUS_TIMEOUT, None) {
        if result.success {
            if let Some(line) = result.stdout.lines().find(|line| !line.trim().is_empty()) {
                let mut parts = line.splitn(2, '|');
                let raw_state = parts.next().unwrap_or("").trim();
                if !raw_state.is_empty() {
                    state = map_slurm_state(raw_state);
                }
                let raw_reason = parts.next().unwrap_or("").trim();
                if !raw_reason.is_empty() && raw_reason != "None" {
                    reason = Some(raw_reason.to_string());
                }
            }
        }
    }
    if state == JobState::Unknown {
        let fallback = format!("sacct -j {job_id} -n -X -o State%20 2>/dev/null");
        if let Ok(result) = runner.run(&fallback, STATUS_TIMEOUT, None) {
            if result.success {
                if let Some(line) = result.stdout.lines().find(|line| !line.trim().is_empty()) {
                    state = map_slurm_state(line.trim());
                }
            }
        }
    }
    (state, reason)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::hpc::{EnvironmentSetup, SchedulerKind};
    use crate::slurm_adapter::RemoteRunner;
    use crate::ssh::CommandResult;
    use std::sync::Mutex;
    use std::time::Duration;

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
            for (needle, response) in self.responses.lock().unwrap().iter() {
                if remote_cmd.contains(needle) {
                    return Ok(response.clone());
                }
            }
            Ok(CommandResult {
                success: true,
                stdout: String::new(),
                stderr: String::new(),
            })
        }
    }

    const CLUSTER_B: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/hpc/cluster-b.json"
    ));

    fn profile(partition: &str) -> ServerProfile {
        let entry: crate::server_profiles::ServerEntry =
            serde_json::from_str(CLUSTER_B).expect("cluster-b fixture");
        let mut profile = entry.profile;
        profile.defaults.partition = Some(partition.to_string());
        profile.environment = EnvironmentSetup {
            kind: EnvironmentKind::Modules,
            modules: vec!["python/3.12".to_string()],
            ..EnvironmentSetup::default()
        };
        profile
    }

    fn plan(profile: &ServerProfile) -> RunPlan {
        RunPlan {
            schema: crate::run_plan::RUN_PLAN_SCHEMA.to_string(),
            id: "plan-1793222864-c5af819dbd2b".to_string(),
            created_unix: 1_793_222_864,
            profile_id: profile.name.clone(),
            profile_name: profile.name.clone(),
            pipeline: crate::run_plan::PlanPipelineRef {
                id: "contract-check".to_string(),
                name: "contract-check".to_string(),
                version: String::new(),
                source: "custom".to_string(),
            },
            argv: vec![
                "/usr/bin/python3".to_string(),
                "/data/code/pipelines/contract_pipeline.py".to_string(),
                "--checkpoint".to_string(),
                "/data/code/checkpoints/model.pt".to_string(),
                "--split".to_string(),
                "/data/code/splits/test.txt".to_string(),
                "--extra".to_string(),
                "a b; touch /tmp/x".to_string(),
                "--output-dir".to_string(),
                format!("{}/runs/x", profile.results_root.trim_end_matches('/')),
            ],
            environment: profile.environment.clone(),
            environment_from_override: false,
            environment_note: "test".to_string(),
            model: String::new(),
            raw_root: crate::run_plan::PlanArtifact::default(),
            media_root: crate::run_plan::PlanArtifact::default(),
            ckpt_root: crate::run_plan::PlanArtifact::default(),
            model_options: Vec::new(),
            eval_protocol: "default".to_string(),
            eval_preset: String::new(),
            scene_ids: Vec::new(),
            perturb: String::new(),
            repair: None,
            record_protocol: false,
            plugin_python: String::new(),
            capture_features: false,
            capture_max_bytes: None,
            code: None,
            work_dir: String::new(),
            evaluate: false,
            staging_seconds: None,
            checkpoint: crate::run_plan::PlanArtifact {
                path: "/data/code/checkpoints/model.pt".to_string(),
                sha256: Some("a".repeat(64)),
                kind: "file".to_string(),
                real_path: Some("/data/code/checkpoints/model.pt".to_string()),
                ..crate::run_plan::PlanArtifact::default()
            },
            split: crate::run_plan::PlanArtifact {
                path: "/data/code/splits/test.txt".to_string(),
                sha256: Some("b".repeat(64)),
                kind: "file".to_string(),
                real_path: Some("/data/code/splits/test.txt".to_string()),
                ..crate::run_plan::PlanArtifact::default()
            },
            output_dir: format!(
                "{}/runs/plan-1793222864-c5af819dbd2b",
                profile.results_root.trim_end_matches('/')
            ),
            scratch_dir: profile.scratch_template.clone(),
            gres: None,
            model_resources: None,
            run_interpreter: None,
            time_estimate: None,
            job_facts: None,
            partition_max_time: None,
            logs_dir: None,
            checks: Vec::new(),
            contract_check_script: String::new(),
            nothing_submitted: true,
            saved_path: None,
        }
    }

    /// The cluster's path-check answer for an unchanged file: what the plan recorded.
    fn file_answer(artifact: &crate::run_plan::PlanArtifact) -> String {
        format!(
            "EXISTS=1\nREADABLE=1\nEXEC=0\nISDIR=0\nREALPATH={}\nSHA256={}\n",
            artifact.real_path.clone().unwrap_or_else(|| artifact.path.clone()),
            artifact.sha256.clone().unwrap_or_default()
        )
    }

    fn saved_runner(profile: &ServerProfile, plan: &RunPlan) -> FakeRunner {
        let _ = profile;
        let plan_name = format!("/plans/{}.json", plan.id);
        FakeRunner::default()
            .with(&plan_name, &serde_json::to_string(plan).expect("plan json"))
            .with(&plan.checkpoint.path, &file_answer(&plan.checkpoint))
            .with(&plan.split.path, &file_answer(&plan.split))
            .with("sbatch --parsable", "424242;cluster-b\n")
            .with("squeue -h -j 424242", "PENDING|Resources\n")
    }

    #[test]
    fn script_has_partition_cpu_and_four_hour_default_without_submitting() {
        let profile = profile("ps");
        let plan = plan(&profile);
        let preview =
            render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert!(preview.script.contains("#SBATCH --partition=ps"));
        assert!(preview.script.contains("#SBATCH --time=04:00:00"));
        assert!(preview.script.contains("#SBATCH --cpus-per-task="));
        assert!(preview.script.contains("module load python/3.12"));
        assert!(preview.script.contains("/data/code/pipelines/contract_pipeline.py"));
        // The full run keeps its own output dir and never runs the contract-check frame cap.
        assert!(preview.script.contains("--output-dir \"$OUT_DIR\""));
        assert!(!preview.script.contains("--max-frames"));
        assert!(!preview.script.contains("sbatch "));
    }

    #[test]
    fn the_exit_trap_only_removes_a_job_owned_scratch_directory() {
        let mut profile = profile("ps");
        profile.scratch_template = "/local/alice".to_string();
        let plan = plan(&profile);
        let preview =
            render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert!(
            preview
                .script
                .contains("SCRATCH_DIR=\"/local/alice/coperceive-${SLURM_JOB_ID}\""),
            "{}",
            preview.script
        );
        assert!(preview
            .script
            .contains("trap 'rm -rf -- \"$SCRATCH_DIR\"' EXIT"));
        assert!(!preview.script.contains("rm -rf -- \"/local/alice\""));
        assert!(!preview.script.contains("rm -rf -- /local/alice"));

        profile.scratch_template = "/local/alice/$SLURM_JOB_ID".to_string();
        let preview =
            render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert!(preview
            .script
            .contains("SCRATCH_DIR=\"/local/alice/$SLURM_JOB_ID\""));
        assert!(!preview.script.contains("coperceive-${SLURM_JOB_ID}"));
    }

    #[test]
    fn a_scratch_template_with_quotes_or_a_subshell_is_refused_before_rendering() {
        let mut profile = profile("ps");
        let plan = plan(&profile);
        for bad in ["/scratch/\"quoted\"", "/scratch/$(id)"] {
            profile.scratch_template = bad.to_string();
            let error = render_run_script(&profile, &plan, &SubmitOptions::default())
                .expect_err("unsafe scratch template");
            assert!(error.contains("scratch folder"), "{bad}: {error}");
        }
    }

    #[test]
    fn the_job_script_quotes_the_saved_coperceive_argv() {
        let profile = profile("ps");
        let mut plan = plan(&profile);
        plan.argv = vec![
            "/home/u/venv/bin/python".to_string(),
            "-m".to_string(),
            "coperceive".to_string(),
            "eval".to_string(),
            "--out".to_string(),
            "$OUT_DIR".to_string(),
        ];
        let preview =
            render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert!(
            preview
                .script
                .contains("/home/u/venv/bin/python -m coperceive eval"),
            "{}",
            preview.script
        );
    }

    #[test]
    fn an_equals_form_output_dir_is_not_duplicated() {
        let profile = profile("ps");
        let mut plan = plan(&profile);
        plan.argv = vec![
            "/usr/bin/python3".to_string(),
            "/data/code/pipelines/contract_pipeline.py".to_string(),
            "--output-dir=/tmp/elsewhere".to_string(),
        ];
        let preview =
            render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert!(preview.script.contains("--output-dir \"$OUT_DIR\""));
        assert!(!preview.script.contains("/tmp/elsewhere"));
        assert_eq!(preview.script.matches("--output-dir").count(), 1);
    }

    #[test]
    fn an_eval_plan_uses_one_gpu_from_its_partition_and_the_user_can_clear_it() {
        let profile = profile("gpu-h100");
        let mut plan = plan(&profile);
        plan.gres = Some("gpu:h100:1".to_string());
        let preview =
            render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert_eq!(preview.gres.as_deref(), Some("gpu:h100:1"));
        assert!(preview.script.contains("#SBATCH --gres=gpu:h100:1"));
        assert!(!preview.script.contains("No GPU requested"));

        let no_gpu = SubmitOptions {
            gres: Some(String::new()),
            ..SubmitOptions::default()
        };
        let preview = render_run_script(&profile, &plan, &no_gpu).expect("render");
        assert!(preview.gres.is_none());
        assert!(!preview.script.contains("--gres="));
        assert!(preview.script.contains("No GPU requested (CPU-only job)."));
    }

    #[test]
    fn a_cpu_only_plan_renders_no_gres() {
        let profile = profile("main-cpu");
        let plan = plan(&profile);
        assert!(plan.gres.is_none());
        let preview =
            render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert!(preview.gres.is_none());
        assert!(!preview.script.contains("--gres="));
        assert!(preview.script.contains("No GPU requested (CPU-only job)."));
    }

    #[test]
    fn advanced_options_edit_walltime_and_cpus() {
        let profile = profile("ps");
        let plan = plan(&profile);
        let options = SubmitOptions {
            walltime: "12:00:00".to_string(),
            cpus_per_task: Some(16),
            ..SubmitOptions::default()
        };
        let preview = render_run_script(&profile, &plan, &options).expect("render");
        assert!(preview.script.contains("#SBATCH --time=12:00:00"));
        assert!(preview.script.contains("#SBATCH --cpus-per-task=16"));
        assert_eq!(preview.walltime, "12:00:00");
        assert_eq!(preview.cpus_per_task, Some(16));
    }

    #[test]
    fn a_bad_walltime_is_refused() {
        let profile = profile("ps");
        let plan = plan(&profile);
        let options = SubmitOptions {
            walltime: "two hours".to_string(),
            ..SubmitOptions::default()
        };
        let error = render_run_script(&profile, &plan, &options).expect_err("bad time");
        assert!(error.contains("Walltime"), "{error}");
    }

    #[test]
    fn an_old_builtin_plan_asks_for_a_rebuild_instead_of_submitting() {
        // A plan saved before 9b4d9a0 has none of model/raw_root/media_root/work_dir; the
        // work_dir marker alone must still refuse it, with or without a media root.
        let profile = profile("ps");
        let mut plan = plan(&profile);
        plan.pipeline.source = "builtin".to_string();
        plan.model = String::new();
        plan.raw_root = crate::run_plan::PlanArtifact::default();
        plan.media_root = crate::run_plan::PlanArtifact::default();
        plan.work_dir = String::new();
        let error = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect_err("old plan");
        assert!(error.contains("Rebuild this plan"), "{error}");

        // model and raw root are present, but the plan predates work_dir: still old.
        let mut no_work = builtin_plan(&profile);
        no_work.work_dir = String::new();
        let error = render_run_script(&profile, &no_work, &SubmitOptions::default())
            .expect_err("plan without work_dir");
        assert!(error.contains("Rebuild this plan"), "{error}");
    }

    #[test]
    fn a_new_builtin_plan_without_a_media_root_is_accepted_and_omits_the_flag() {
        // The CLI's --media-root is optional; the app now accepts an empty one and the job
        // script must contain no --media-root word at all (not an empty one).
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        plan.media_root = crate::run_plan::PlanArtifact::default();
        let at = plan
            .argv
            .iter()
            .position(|word| word == "--media-root")
            .expect("fixture passes --media-root");
        plan.argv.drain(at..at + 2);
        let preview =
            render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert!(!preview.script.contains("--media-root"), "{}", preview.script);
        assert!(preview.script.contains("--raw-root /data/scenes/raw"), "{}", preview.script);
    }

    #[test]
    fn a_new_builtin_plan_without_a_raw_root_is_accepted_and_omits_the_flag() {
        // work_dir is the marker of a plan saved since 9b4d9a0. An empty raw root is a
        // valid new plan for a model whose manifest declares no raw inputs; the job
        // script must contain no --raw-root word at all (not an empty one).
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        plan.raw_root = crate::run_plan::PlanArtifact::default();
        let at = plan
            .argv
            .iter()
            .position(|word| word == "--raw-root")
            .expect("fixture passes --raw-root");
        plan.argv.drain(at..at + 2);
        let preview =
            render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert!(!preview.script.contains("--raw-root"), "{}", preview.script);
        assert!(preview.script.contains("--work"), "{}", preview.script);
        assert!(!plan.work_dir.trim().is_empty());
    }

    #[test]
    fn a_saved_plan_missing_its_required_ckpt_root_is_refused_before_submission() {
        // ckpt_root has no manifest default: a plan that records the model's options but
        // no value must be rebuilt, not submitted with a guessed path.
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        plan.ckpt_root = crate::run_plan::PlanArtifact::default();
        let at = plan
            .argv
            .iter()
            .position(|word| word == "ckpt_root=/data/scenes/ckpts")
            .expect("fixture passes ckpt_root");
        plan.argv.drain(at - 1..at + 1);
        let error = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect_err("missing ckpt_root");
        assert!(error.contains("ckpt_root"), "{error}");
        assert!(error.contains("Rebuild this plan"), "{error}");
    }

    const EXIT_LINE: &str = "if [ \"$RC\" -ne 0 ]; then exit \"$RC\"; fi";

    #[test]
    fn a_scored_plan_scores_after_the_work_copy_and_before_the_exit() {
        let profile = profile("ps");
        let plain = render_run_script(&profile, &builtin_plan(&profile), &SubmitOptions::default())
            .expect("unscored");
        assert!(!plain.script.contains("eval run") && !plain.script.contains("EVAL_RC"));
        let mut plan = builtin_plan(&profile);
        plan.evaluate = true;
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("scored")
            .script;
        let lines: Vec<&str> = script.lines().collect();
        let at = |needle: &str| {
            lines.iter().position(|line| line.contains(needle)).unwrap_or_else(|| panic!("{needle}\n{script}"))
        };
        let (run, work, score, rc5, exit) = (
            at(" model run --manifest "),
            at("\"$SCRATCH_DIR/work/\" \"$OUT_DIR/work/\""),
            at(" eval run "),
            at("then RC=5; fi"),
            lines.iter().position(|line| *line == EXIT_LINE).expect("exit line"),
        );
        assert!(run < work && work < score && score < rc5 && rc5 + 1 == exit, "{script}");
        // The run's own scenes and predictions, the default protocol left out as on the run line.
        assert_eq!(
            lines[score],
            format!(
                "  /opt/venv/bin/python -m coperceive eval run {id} --root /data/scenes/val \
                 --predictions \"$OUT_DIR\"",
                id = plan.id
            )
        );
        assert!(script.contains(&format!("\nelif [ -f \"$OUT_DIR/{}/run.json\" ]; then", plan.id)));
        assert!(script.contains(&format!("  echo \"eval run skipped: no run.json for {}\" >&2", plan.id)));
        // The run line itself is unchanged: scoring is a step of the job, not a flag.
        assert_eq!(lines[run], plain.script.lines().find(|l| l.contains(" model run --manifest ")).unwrap());
        // A legacy run is scored legacy.
        plan.eval_protocol = "legacy".to_string();
        plan.argv.extend(["--protocol".to_string(), "legacy".to_string()]);
        let legacy = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("legacy");
        let score = legacy.script.lines().find(|line| line.contains(" eval run ")).unwrap();
        assert!(score.ends_with("--predictions \"$OUT_DIR\" --protocol legacy"), "{score}");
    }

    #[test]
    fn a_plan_with_an_evaluation_preset_scores_under_it_and_changes_nothing_else() {
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        plan.evaluate = true;
        let scored = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("scored").script;
        plan.eval_preset = "griffin-25m-acceptance-iou-v1".to_string();
        let preset = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("preset").script;
        // One line differs, by exactly ` --preset <id>` at its end.
        let differing: Vec<(&str, &str)> =
            scored.lines().zip(preset.lines()).filter(|(before, after)| before != after).collect();
        assert_eq!(scored.lines().count(), preset.lines().count());
        assert_eq!(differing.len(), 1, "{differing:?}");
        let (before, after) = differing[0];
        assert!(before.contains(" eval run "), "{before}");
        assert_eq!(after, format!("{before} --preset griffin-25m-acceptance-iou-v1"));
        // With a legacy protocol the preset comes after it, as on the CLI's line.
        plan.eval_protocol = "legacy".to_string();
        plan.argv.extend(["--protocol".to_string(), "legacy".to_string()]);
        plan.eval_preset = "coperceive-legacy-v1".to_string();
        let legacy = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("legacy").script;
        let score = legacy.lines().find(|line| line.contains(" eval run ")).unwrap();
        assert!(
            score.ends_with("--predictions \"$OUT_DIR\" --protocol legacy --preset coperceive-legacy-v1"),
            "{score}"
        );
    }

    #[test]
    fn a_saved_plan_with_a_bad_evaluation_preset_is_refused_before_the_preview() {
        let profile = profile("ps");
        // Not the shape of an id (a hand-edited plan), and an id on a plan that is not scored.
        for (preset, evaluate) in [("x; touch /tmp/y", true), ("$(id)-v1", true), ("coperceive-default-v1", false)] {
            let mut plan = builtin_plan(&profile);
            plan.evaluate = evaluate;
            plan.eval_preset = preset.to_string();
            let error = render_run_script(&profile, &plan, &SubmitOptions::default()).expect_err(preset);
            assert!(error.contains("evaluation preset"), "{preset}: {error}");
            assert!(error.contains("Rebuild this plan"), "{preset}: {error}");
        }
    }

    #[test]
    fn a_container_plan_scores_inside_the_same_container() {
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        plan.evaluate = true;
        plan.environment.kind = EnvironmentKind::Container;
        plan.environment.container_image = Some("/data/images/coperceive.sif".to_string());
        let preview = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("container");
        let score = preview.script.lines().find(|line| line.contains(" eval run ")).expect("score");
        assert!(
            score.starts_with("  apptainer exec --cleanenv --bind \"$SCRATCH_DIR\" --bind \"$OUT_DIR\" /data/images/coperceive.sif "),
            "{score}"
        );
    }

    /// The stop lines, the scoring step and the exit after it, run in bash with a stand-in
    /// interpreter that exits `eval_rc`: the same combinations as the CLI's job test.
    #[cfg(unix)]
    #[test]
    fn the_scored_jobs_exit_code_combines_as_the_clis() {
        let profile = profile("ps");
        let root = std::env::temp_dir().join(format!("coperceive-app-evaluate-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).expect("root");
        let fake = root.join("python");
        for (model_rc, eval_rc, has_run_json, expected, skipped, stopped) in [
            (0, 0, true, 0, false, false),
            (0, 1, true, 5, false, false),
            (3, 0, true, 3, false, false),
            (3, 1, true, 3, false, false),
            (4, 1, true, 4, false, false),
            (1, 0, true, 1, false, false),
            // The model exited 0 without run.json: never scored silently.
            (0, 0, false, 5, true, false),
            (3, 0, false, 3, true, false),
            // The job was asked to stop: no scoring is started, and a finished run says so.
            (4, 0, true, 4, false, true),
            (0, 0, true, 5, false, true),
        ] {
            std::fs::write(&fake, format!("#!/bin/sh\nexit {eval_rc}\n")).expect("fake");
            std::fs::set_permissions(&fake, std::os::unix::fs::PermissionsExt::from_mode(0o755)).expect("chmod");
            let mut plan = builtin_plan(&profile);
            plan.evaluate = true;
            plan.argv[0] = fake.display().to_string();
            let script = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render").script;
            let lines: Vec<&str> = script.lines().collect();
            let start = lines.iter().position(|line| line.starts_with("# Score the run after")).expect("block");
            let exit = lines.iter().position(|line| *line == EXIT_LINE).expect("exit");
            let out = root.join("out");
            let _ = std::fs::remove_dir_all(&out);
            std::fs::create_dir_all(out.join(&plan.id)).expect("run dir");
            if has_run_json {
                std::fs::write(out.join(&plan.id).join("run.json"), "{}").expect("run.json");
            }
            let tail = [
                "set -euo pipefail".to_string(),
                format!("RC={model_rc}"),
                format!("OUT_DIR={}", shell_quote(&out.display().to_string())),
            ]
            .into_iter()
            .chain(STOP_LINES.map(str::to_string))
            .chain(stopped.then(|| "STOPPED=1".to_string()))
            .chain(lines[start..=exit].iter().map(|line| line.to_string()))
            .chain(["exit 0".to_string()])
            .collect::<Vec<_>>()
            .join("\n");
            let done = std::process::Command::new("/bin/bash").arg("-c").arg(&tail).output().expect("bash");
            let stderr = String::from_utf8_lossy(&done.stderr);
            assert_eq!(done.status.code(), Some(expected), "{model_rc}/{eval_rc}/{has_run_json}: {stderr}");
            assert_eq!(
                stderr.contains(&format!("eval run skipped: no run.json for {}", plan.id)),
                skipped,
                "{stderr}"
            );
            assert_eq!(
                stderr.contains("eval run skipped: the job was asked to stop"),
                stopped,
                "{stderr}"
            );
        }
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_legacy_plan_renders_the_protocol_and_a_default_plan_does_not() {
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        let plain = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("default");
        assert!(!plain.script.contains("--protocol"), "{}", plain.script);
        plan.eval_protocol = "legacy".to_string();
        plan.argv.push("--protocol".to_string());
        plan.argv.push("legacy".to_string());
        let legacy = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("legacy");
        assert!(legacy.script.contains("--protocol legacy"), "{}", legacy.script);
    }

    /// A built-in plan with `--plugin-python <path>` as save_run_plan writes it.
    fn with_plugin_python(mut plan: RunPlan, path: &str) -> RunPlan {
        plan.plugin_python = path.to_string();
        crate::run_plan::push_plugin_python(&mut plan.argv, path).expect("a valid path");
        plan
    }

    fn with_capture(mut plan: RunPlan, budget: Option<u64>) -> RunPlan {
        plan.capture_features = true;
        plan.capture_max_bytes = budget;
        crate::run_plan::push_capture(&mut plan.argv, true, budget);
        plan
    }

    #[test]
    fn feature_capture_reaches_the_run_line_as_the_plan_records_it_and_nothing_else() {
        let profile = profile("ps");
        let plain = render_run_script(&profile, &builtin_plan(&profile), &SubmitOptions::default())
            .expect("no capture");
        assert!(!plain.script.contains("--capture"), "{}", plain.script);
        for (budget, tail) in [
            (None, " --capture-features".to_string()),
            (
                Some(67_108_864),
                " --capture-features --capture-max-bytes 67108864".to_string(),
            ),
        ] {
            let plan = with_capture(builtin_plan(&profile), budget);
            let script = render_run_script(&profile, &plan, &SubmitOptions::default())
                .expect("capture")
                .script;
            let run_line = script
                .lines()
                .find(|line| line.contains(" model run --manifest "))
                .expect("run line");
            assert!(run_line.ends_with(&tail), "{run_line}");
            let others: Vec<&str> = script
                .lines()
                .filter(|line| !line.contains(" model run --manifest "))
                .collect();
            let plain_others: Vec<&str> = plain
                .script
                .lines()
                .filter(|line| !line.contains(" model run --manifest "))
                .collect();
            assert_eq!(others, plain_others, "only the run line changes");
        }
        // A plan edited by hand is refused before anything is submitted.
        let mut unrecorded = builtin_plan(&profile);
        unrecorded.argv.push("--capture-features".to_string());
        let mut orphan = builtin_plan(&profile);
        orphan.capture_max_bytes = Some(10);
        let zero = with_capture(builtin_plan(&profile), Some(0));
        let mut changed = with_capture(builtin_plan(&profile), Some(10));
        changed.capture_max_bytes = Some(11);
        let mut twice = with_capture(builtin_plan(&profile), None);
        twice.argv.push("--capture-features".to_string());
        let mut custom = plan(&profile);
        custom.capture_features = true;
        for (case, broken) in [
            ("a flag the plan does not record", unrecorded),
            ("a budget without capture", orphan),
            ("a budget of 0", zero),
            ("another budget on the line", changed),
            ("the flag twice", twice),
            ("a custom pipeline", custom),
        ] {
            let error =
                render_run_script(&profile, &broken, &SubmitOptions::default()).expect_err(case);
            assert!(
                error.ends_with("Rebuild this plan before submitting."),
                "{case}: {error}"
            );
        }
    }

    /// Interpreter paths a job script must carry as one inert word: a space, quotes,
    /// and command substitution.
    const AWKWARD_PLUGIN_PYTHONS: [&str; 4] = [
        "/opt/envs/opencood-official/bin/python",
        "/opt/envs/opencood official/bin/python",
        "/opt/envs/it's \"x\"/bin/python",
        "/opt/envs/$(touch pwned)/`touch pwned2`/$HOME/bin/python",
    ];

    #[test]
    fn the_plugin_interpreter_reaches_the_run_line_last_and_quoted() {
        let profile = profile("ps");
        let plain = render_run_script(&profile, &builtin_plan(&profile), &SubmitOptions::default())
            .expect("no override");
        assert!(!plain.script.contains("--plugin-python"), "{}", plain.script);
        for path in AWKWARD_PLUGIN_PYTHONS {
            let plan = with_plugin_python(builtin_plan(&profile), path);
            let script = render_run_script(&profile, &plan, &SubmitOptions::default())
                .expect(path)
                .script;
            let run_line = script
                .lines()
                .find(|line| line.contains(" model run --manifest "))
                .expect("run line");
            // Last on the line, quoted by the job script's one quoting helper.
            assert!(
                run_line.ends_with(&format!(" --plugin-python {}", shell_quote(path))),
                "{run_line}"
            );
        }
    }

    /// Bash reads each quoted word back as exactly the path and expands nothing (the
    /// job script runs under bash on the cluster; Windows CI has no /bin/bash).
    #[cfg(unix)]
    #[test]
    fn bash_reads_the_quoted_plugin_interpreter_back_unchanged() {
        let dir = std::env::temp_dir().join(format!("coperceive-plugin-python-{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("temp dir");
        for path in AWKWARD_PLUGIN_PYTHONS {
            let echoed = std::process::Command::new("/bin/bash")
                .arg("-c")
                .arg(format!("printf '%s' {}", shell_quote(path)))
                .current_dir(&dir)
                .output()
                .expect("bash");
            assert_eq!(String::from_utf8_lossy(&echoed.stdout), path);
            assert!(!dir.join("pwned").exists() && !dir.join("pwned2").exists());
        }
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_saved_plan_with_a_bad_or_mismatched_plugin_interpreter_is_refused() {
        let profile = profile("ps");
        let render = |plan: &RunPlan| {
            render_run_script(&profile, plan, &SubmitOptions::default()).expect_err("refused")
        };
        // A relative path, or one with a line break, recorded by hand in a saved plan.
        let mut relative = builtin_plan(&profile);
        relative.plugin_python = "envs/opencood/bin/python".to_string();
        relative.argv.extend(["--plugin-python".to_string(), relative.plugin_python.clone()]);
        assert!(render(&relative).contains("--plugin-python: give a full path"), "{}", render(&relative));
        let mut newline = builtin_plan(&profile);
        newline.plugin_python = "/opt/envs/x\n/bin/python".to_string();
        newline.argv.extend(["--plugin-python".to_string(), newline.plugin_python.clone()]);
        assert!(render(&newline).contains("line break"), "{}", render(&newline));
        // The plan records one interpreter and the run line passes another, or none.
        let mut other = with_plugin_python(builtin_plan(&profile), "/opt/envs/a/bin/python");
        other.plugin_python = "/opt/envs/b/bin/python".to_string();
        assert!(render(&other).contains("does not pass --plugin-python"), "{}", render(&other));
        let mut unrecorded = with_plugin_python(builtin_plan(&profile), "/opt/envs/a/bin/python");
        unrecorded.plugin_python = String::new();
        assert!(render(&unrecorded).contains("does not pass --plugin-python"));
        let mut missing = builtin_plan(&profile);
        missing.plugin_python = "/opt/envs/a/bin/python".to_string();
        assert!(render(&missing).contains("does not pass --plugin-python"));
    }

    /// A built-in plan with a scene selection, a fault spec and the default protocol
    /// recorded, as save_run_plan writes it for an experiment.
    fn with_selection(mut plan: RunPlan) -> RunPlan {
        plan.scene_ids = vec!["val 1".to_string(), "val2".to_string()];
        plan.perturb = "{\"agents\":{\"a'$`b\":{\"drop\":true}},\"seed\":3}".to_string();
        plan.record_protocol = true;
        let words = ["--protocol", "default", "--scene-ids", "val 1,val2", "--perturb"];
        plan.argv.extend(words.map(str::to_string));
        plan.argv.push(plan.perturb.clone());
        plan
    }

    #[test]
    fn a_saved_plans_selection_reaches_the_run_line_and_the_scoring_step_quoted() {
        let profile = profile("ps");
        let mut plan = with_selection(builtin_plan(&profile));
        plan.evaluate = true;
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("render")
            .script;
        let run_line =
            script.lines().find(|line| line.contains(" model run --manifest ")).expect("run line");
        assert!(
            run_line.ends_with(&format!(
                " --protocol default --scene-ids 'val 1,val2' --perturb {}",
                shell_quote(&plan.perturb)
            )),
            "{run_line}"
        );
        let score = script.lines().find(|line| line.contains(" eval run ")).expect("scoring");
        assert!(score.contains(" --scenes 'val 1,val2' --protocol default"), "{score}");
    }

    #[test]
    fn a_saved_plan_with_a_selection_a_capture_and_an_interpreter_is_submitted_as_saved() {
        let profile = profile("ps");
        let plan = with_plugin_python(
            with_capture(with_selection(builtin_plan(&profile)), Some(1024)),
            "/opt/envs/a/bin/python",
        );
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("every check takes the words in the order the plan was saved with")
            .script;
        let run_line = script
            .lines()
            .find(|line| line.contains(" model run --manifest "))
            .expect("run line");
        assert!(
            run_line.ends_with(&format!(
                " --scene-ids 'val 1,val2' --perturb {} --capture-features --capture-max-bytes \
                 1024 --plugin-python /opt/envs/a/bin/python",
                shell_quote(&plan.perturb)
            )),
            "{run_line}"
        );
    }

    #[test]
    fn a_saved_plans_repair_reaches_the_run_line_quoted_and_only_as_the_plan_records_it() {
        let profile = profile("ps");
        let mut good = with_selection(builtin_plan(&profile));
        let options = ["a=x y", "b=it's $HOME"].map(str::to_string).to_vec();
        good.repair = Some(crate::run_plan::RepairChoice {
            name: "echo".to_string(),
            options,
        });
        good.argv.extend(repair_words(good.repair.as_ref()));
        let render = |plan: &RunPlan| render_run_script(&profile, plan, &SubmitOptions::default());
        let script = render(&good).expect("render").script;
        let words = " --repair=echo '--repair-option=a=x y' '--repair-option=b=it'\\''s $HOME'";
        assert!(script.lines().any(|line| line.ends_with(words)), "{script}");
        let changes: [(fn(&mut RunPlan), &str); 6] = [
            // What the plan records is not what the run line passes.
            (|p| p.repair = None, "does not pass --repair as"),
            (
                |p| p.repair.as_mut().unwrap().name = "other".to_string(),
                "does not pass --repair as",
            ),
            (
                |p| p.repair.as_mut().unwrap().options.reverse(),
                "does not pass --repair as",
            ),
            (
                |p| p.argv.push("--repair=other".to_string()),
                "does not pass --repair as",
            ),
            (
                |p| p.argv.extend(["--repair", "other"].map(str::to_string)),
                "does not pass --repair as",
            ),
            // A field the app never writes.
            (
                |p| p.repair.as_mut().unwrap().options.push("x".to_string()),
                "Write it as K=V",
            ),
        ];
        for (change, expected) in changes {
            let mut plan = good.clone();
            change(&mut plan);
            let error = render(&plan).expect_err(expected);
            assert!(error.contains(expected), "{expected}: {error}");
            assert!(
                error.ends_with("Rebuild this plan before submitting."),
                "{error}"
            );
        }
        let mut custom = plan(&profile);
        custom.repair = good.repair.clone();
        custom.perturb = good.perturb.clone();
        assert!(render(&custom)
            .expect_err("custom")
            .contains("which takes none"));
    }

    /// A repair and a feature capture on one saved run line, in the words and the order
    /// `tests/test_repair.py` holds the CLI's job line to: the fault spec, the repair, then the
    /// capture. Each check takes its own words and still sees when they are not the plan's.
    #[test]
    fn a_saved_plan_with_a_repair_and_a_capture_is_submitted_as_saved_and_checked_for_both() {
        let profile = profile("ps");
        let mut repaired = with_selection(builtin_plan(&profile));
        repaired.repair = Some(crate::run_plan::RepairChoice {
            name: "echo-test".to_string(),
            options: vec!["window=2".to_string()],
        });
        repaired.argv.extend(repair_words(repaired.repair.as_ref()));
        let good = with_capture(repaired, Some(500_000));
        let render = |plan: &RunPlan| render_run_script(&profile, plan, &SubmitOptions::default());
        let script = render(&good)
            .expect("both, as the plan records them")
            .script;
        let words = format!(
            " --perturb {} --repair=echo-test --repair-option=window=2 --capture-features \
             --capture-max-bytes 500000",
            shell_quote(&good.perturb)
        );
        assert!(
            script.lines().any(|line| line.ends_with(&words)),
            "{script}"
        );
        let changes: [(fn(&mut RunPlan), &str); 4] = [
            (|p| p.repair = None, "does not pass --repair as"),
            (
                |p| p.argv.push("--repair-option=window=3".to_string()),
                "does not pass --repair as",
            ),
            (
                |p| {
                    p.capture_features = false;
                    p.capture_max_bytes = None;
                },
                "does not pass --capture-features and --capture-max-bytes",
            ),
            (
                |p| p.capture_max_bytes = Some(1),
                "does not pass --capture-features and --capture-max-bytes",
            ),
        ];
        for (change, expected) in changes {
            let mut plan = good.clone();
            change(&mut plan);
            let error = render(&plan).expect_err(expected);
            assert!(error.contains(expected), "{expected}: {error}");
        }
    }

    #[test]
    fn a_saved_plan_whose_selection_is_bad_or_not_its_run_line_is_refused() {
        let profile = profile("ps");
        let render = |plan: &RunPlan| {
            render_run_script(&profile, plan, &SubmitOptions::default()).expect_err("refused")
        };
        let good = with_selection(builtin_plan(&profile));
        render_run_script(&profile, &good, &SubmitOptions::default()).expect("as saved");
        let changes: [(fn(&mut RunPlan), &str); 8] = [
            // Fields a hand edit made that the app never writes.
            (|p| p.scene_ids.push("a,b".to_string()), "may not be empty or hold a comma"),
            (|p| p.perturb = "-x".to_string(), "one line of printable ASCII"),
            // Fields that are not what the run line passes.
            (|p| p.scene_ids.truncate(1), "does not pass --scene-ids"),
            (|p| p.perturb = "seed=1".to_string(), "does not pass --perturb"),
            (|p| p.record_protocol = false, "does not pass --protocol"),
            (|p| p.scene_ids.clear(), "does not pass --scene-ids"),
            // A run line that passes a flag twice.
            (
                |p| p.argv.extend(["--perturb".to_string(), p.perturb.clone()]),
                "does not pass --perturb",
            ),
            (
                |p| p.argv.push(format!("--scene-ids={}", p.scene_ids.join(","))),
                "does not pass --scene-ids",
            ),
        ];
        for (change, expected) in changes {
            let mut plan = good.clone();
            change(&mut plan);
            let error = render(&plan);
            assert!(error.contains(expected), "{expected}: {error}");
            assert!(error.ends_with("Rebuild this plan before submitting."), "{error}");
        }
        // A plan without the fields whose run line carries the words anyway.
        let mut plain = builtin_plan(&profile);
        plain.argv.extend(["--scene-ids".to_string(), "val2".to_string()]);
        assert!(render(&plain).contains("does not pass --scene-ids"));
        // A custom pipeline's plan records none of them.
        let mut custom = plan(&profile);
        custom.scene_ids = vec!["val2".to_string()];
        assert!(render(&custom).contains("for a custom pipeline, which takes none"));
    }

    #[test]
    fn submit_requires_an_explicit_confirmation_and_matching_preview() {
        let profile = profile("ps");
        let plan = plan(&profile);
        let runner = saved_runner(&profile, &plan);
        let preview = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        let error = submit_saved_plan(
            &runner,
            &profile,
            &plan.id,
            &SubmitOptions::default(),
            &preview.preview_hash,
            false,
        )
        .expect_err("unconfirmed");
        assert!(error.contains("confirmation"), "{error}");
        assert!(!runner
            .calls()
            .lock()
            .unwrap()
            .iter()
            .any(|(cmd, _)| cmd.contains("sbatch")));

        let error = submit_saved_plan(
            &runner,
            &profile,
            &plan.id,
            &SubmitOptions::default(),
            "deadbeef",
            true,
        )
        .expect_err("hash mismatch");
        assert!(error.contains("changed since you reviewed"), "{error}");
        assert!(!runner
            .calls()
            .lock()
            .unwrap()
            .iter()
            .any(|(cmd, _)| cmd.contains("sbatch")));
    }

    #[test]
    fn confirmed_submit_returns_job_id_and_pending_reason() {
        let profile = profile("ps");
        let plan = plan(&profile);
        let runner = saved_runner(&profile, &plan);
        let preview = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        let outcome = submit_saved_plan(
            &runner,
            &profile,
            &plan.id,
            &SubmitOptions::default(),
            &preview.preview_hash,
            true,
        )
        .expect("submit");
        assert_eq!(outcome.job_id, "424242");
        assert_eq!(outcome.state, JobState::Pending);
        assert_eq!(outcome.queue_reason.as_deref(), Some("Resources"));
        let calls = runner.calls();
        let calls = calls.lock().unwrap();
        let sbatch = calls
            .iter()
            .find(|(cmd, _)| cmd.contains("sbatch --parsable"))
            .expect("sbatch call");
        let submitted = sbatch.1.as_deref().expect("script on stdin");
        assert!(submitted.contains("#SBATCH --partition=ps"));
        assert!(submitted.contains("#SBATCH --time=04:00:00"));
        assert!(!submitted.contains("--max-frames"));
    }

    /// A built-in model plan as `save_run_plan` writes it: `coperceive model run` with
    /// its own `--out`/`--run-id`/`--work` and nothing a custom pipeline takes.
    fn builtin_plan(profile: &ServerProfile) -> RunPlan {
        let mut plan = plan(profile);
        let out = plan.output_dir.clone();
        plan.pipeline = crate::run_plan::PlanPipelineRef {
            id: "griffin".to_string(),
            name: "griffin".to_string(),
            version: String::new(),
            source: "builtin".to_string(),
        };
        plan.model = "vehicle-side".to_string();
        plan.raw_root = crate::run_plan::PlanArtifact {
            path: "/data/scenes/raw".to_string(),
            kind: "folder".to_string(),
            ..crate::run_plan::PlanArtifact::default()
        };
        plan.media_root = plan.raw_root.clone();
        plan.ckpt_root = crate::run_plan::PlanArtifact {
            path: "/data/scenes/ckpts".to_string(),
            kind: "folder".to_string(),
            ..crate::run_plan::PlanArtifact::default()
        };
        plan.model_options = [
            "ckpt_root", "det_json", "min_score", "nusc_root", "subset",
        ]
        .iter()
        .map(|option| option.to_string())
        .collect();
        plan.work_dir = "$SCRATCH_DIR/work".to_string();
        plan.checkpoint = crate::run_plan::PlanArtifact::default();
        plan.split = crate::run_plan::PlanArtifact {
            path: "/data/scenes/val".to_string(),
            kind: "folder".to_string(),
            real_path: Some("/data/scenes/val".to_string()),
            listing_sha256: Some("1f".repeat(32)),
            file_count: Some(12),
            ..crate::run_plan::PlanArtifact::default()
        };
        plan.argv = [
            "/opt/venv/bin/python", "-m", "coperceive", "model", "run",
            "--manifest", "/data/code/griffin/coperceive_griffin_model/model.yaml",
            "--scenes", "/data/scenes/val",
            "--out", out.as_str(),
            "--run-id", plan.id.as_str(),
            "--model", "vehicle-side",
            "--raw-root", "/data/scenes/raw",
            "--media-root", "/data/scenes/raw",
            "--option", "ckpt_root=/data/scenes/ckpts",
            "--work", "$SCRATCH_DIR/work",
        ]
        .iter()
        .map(|word| word.to_string())
        .collect();
        // What save_run_plan records for `/opt/venv/bin/python -m coperceive` outside a venv
        // with a pyvenv.cfg.
        plan.run_interpreter = Some(crate::run_plan::RunInterpreter {
            python: Some("/opt/venv/bin/python".to_string()),
            source: "command".to_string(),
            program: "/opt/venv/bin/python -m coperceive".to_string(),
            module: None,
            package_root: Some("/opt/coperceive".to_string()),
        });
        // As save_run_plan records it: plan_sbatch's estimate for Griffin over 1,490 samples.
        plan.time_estimate = Some("01:00:00".to_string());
        // The CLI's --slurm-logs default, ~/logs, with the cluster's HOME.
        plan.logs_dir = Some("/home/alice/logs".to_string());
        plan
    }

    #[test]
    fn a_builtin_job_logs_where_the_cli_logs_and_a_custom_one_is_unchanged() {
        let profile = profile("ps");
        let plan = builtin_plan(&profile);
        let script = render_run_script(&profile, &plan, &SubmitOptions::default()).unwrap().script;
        // plan_sbatch: <logs>/%x-%j.{out,err}; %x is the job name, coperceive-run-<plan id>,
        // which job_watch reads the log by.
        assert!(script.contains("\n#SBATCH --output=/home/alice/logs/%x-%j.out\n"), "{script}");
        assert!(script.contains("\n#SBATCH --error=/home/alice/logs/%x-%j.err\n"), "{script}");
        assert!(script.contains(&format!("\n#SBATCH --job-name={}\n", safe_job_name(&plan.id))));
        assert_eq!(safe_job_name(&plan.id), format!("coperceive-run-{}", plan.id));
        // A folder Slurm cannot take in an #SBATCH line (validate_logs_dir), or none.
        for bad in [Some("/home/my logs"), Some("logs"), Some("/home/a\nb"), None] {
            let mut edited = plan.clone();
            edited.logs_dir = bad.map(str::to_string);
            let error = render_run_script(&profile, &edited, &SubmitOptions::default())
                .expect_err("a bad log folder");
            assert!(error.contains("Rebuild this plan"), "{bad:?}: {error}");
        }
        let custom = render_run_script(&profile, &plan_for_custom(&profile), &SubmitOptions::default())
            .unwrap()
            .script;
        assert!(
            custom.contains(&format!(
                "#SBATCH --output={}/{}-%j.out",
                profile.results_root.trim_end_matches('/'),
                safe_job_name(&plan.id)
            )),
            "{custom}"
        );
    }

    #[test]
    fn a_builtin_submit_makes_the_log_folder_before_sbatch_and_a_custom_one_does_not() {
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        plan.logs_dir = Some("/home/alice/o'neil logs".replace(' ', "_"));
        let runner = builtin_saved_runner(&profile, &plan);
        let preview = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        submit_saved_plan(&runner, &profile, &plan.id, &SubmitOptions::default(), &preview.preview_hash, true)
            .expect("submit");
        let calls = runner.calls();
        let calls = calls.lock().unwrap();
        let mkdir = calls
            .iter()
            .position(|(cmd, _)| cmd.contains("coperceive-submit:logs-dir"))
            .unwrap_or_else(|| panic!("no log folder mkdir: {calls:?}"));
        let sbatch = calls.iter().position(|(cmd, _)| cmd.contains("sbatch --parsable")).unwrap();
        assert!(mkdir < sbatch, "{calls:?}");
        // The folder is a quoted positional parameter, never part of the script body.
        assert!(calls[mkdir].0.ends_with(&format!(" sh {}", shell_quote("/home/alice/o'neil_logs"))), "{}", calls[mkdir].0);
        drop(calls);
        let custom = plan_for_custom(&profile);
        let runner = saved_runner(&profile, &custom);
        let preview = render_run_script(&profile, &custom, &SubmitOptions::default()).expect("render");
        submit_saved_plan(&runner, &profile, &custom.id, &SubmitOptions::default(), &preview.preview_hash, true)
            .expect("submit");
        assert!(!runner.calls().lock().unwrap().iter().any(|(cmd, _)| cmd.contains("logs-dir")));
        // A failed mkdir submits nothing.
        let runner = builtin_saved_runner(&profile, &plan);
        runner.responses.lock().unwrap().insert(
            0,
            (
                "coperceive-submit:logs-dir".to_string(),
                CommandResult { success: false, stdout: String::new(), stderr: "Permission denied".into() },
            ),
        );
        let error = submit_saved_plan(&runner, &profile, &plan.id, &SubmitOptions::default(), &preview_for(&profile, &plan), true)
            .expect_err("mkdir failed");
        assert!(error.contains("Permission denied") && error.contains("Nothing was submitted"), "{error}");
        assert!(!runner.calls().lock().unwrap().iter().any(|(cmd, _)| cmd.contains("sbatch")));
    }

    /// `saved_runner` with the built-in plan's scenes folder answered as a folder.
    fn builtin_saved_runner(profile: &ServerProfile, plan: &RunPlan) -> FakeRunner {
        let runner = saved_runner(profile, plan);
        // A built-in plan has no checkpoint: an empty needle would answer every command.
        runner.responses.lock().unwrap().retain(|(needle, _)| !needle.is_empty());
        runner.responses.lock().unwrap().insert(
            0,
            (
                plan.split.path.clone(),
                CommandResult {
                    success: true,
                    stdout: format!(
                        "EXISTS=1\nREADABLE=1\nEXEC=1\nISDIR=1\nREALPATH={}\nSHA256=\nFILES=12\nLISTING_SHA256={}\n",
                        plan.split.path,
                        "1f".repeat(32)
                    ),
                    stderr: String::new(),
                },
            ),
        );
        runner
    }

    /// A plan made from the server's model code list is submitted only while that list still
    /// says the same, and only with the run line it records.
    #[test]
    fn a_plan_of_registered_code_is_refused_when_its_registration_is_gone_or_changed() {
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        let commit = "0123456789abcdef0123456789abcdef01234567";
        let folder =
            format!("/data/runs/coperceive-models/github.com/example-lab/example-model/{commit}");
        let url = "https://github.com/example-lab/example-model.git";
        plan.code = serde_json::from_value(serde_json::json!({
            "url": url, "commit": commit, "package": "example_pkg", "folder": folder,
            "build": false, "interpreter": "manifest", "listed": true,
        }))
        .expect("the plan's code");
        let options = [format!("code_dir={folder}"), "code_package=example_pkg".to_string()];
        plan.argv.extend(options.into_iter().flat_map(|word| ["--option".to_string(), word]));
        let refused = render_run_script(&profile, &plan, &SubmitOptions::default());
        let error = refused.expect_err("a line that does not say what the plan records");
        assert!(error.contains("do not agree. Rebuild this plan"), "{error}");
        plan.argv.push("--no-recorded-python".to_string());
        // The facts of the confirmation come with the script, from the plan as the server has
        // it: one that was changed there after the page read it shows its own trust setting.
        let read = |plan: &RunPlan| {
            let runner = builtin_saved_runner(&profile, plan);
            let loaded = load_saved_plan(&runner, &profile, &plan.id).expect("the saved plan");
            let options = SubmitOptions::default();
            let preview = render_run_script(&profile, &loaded, &options).expect("a script");
            (preview.code.expect("the code's facts"), preview.script)
        };
        let (facts, script) = read(&plan);
        assert_eq!((facts.code.commit.as_str(), facts.trust_checkpoint_pickle), (commit, false));
        assert!(!script.contains("trust_checkpoint_pickle"));
        let mut edited = plan.clone();
        let end = edited.argv.pop().expect("the word for no recorded interpreter");
        let trust = ["--option", "trust_checkpoint_pickle=true", end.as_str()].map(String::from);
        edited.argv.extend(trust);
        let (facts, script) = read(&edited);
        assert!(facts.trust_checkpoint_pickle && script.contains("trust_checkpoint_pickle=true"));

        let saved = |package: &str| SavedCode {
            url: url.to_string(),
            commit: commit.to_string(),
            package: package.to_string(),
            python: None,
            setup: None,
            report: None,
        };
        let hash = preview_for(&profile, &plan);
        for (codes, why) in [
            (vec![], "is no longer in this server's list"),
            (vec![saved("other_pkg")], "has another package or interpreter"),
            (vec![saved("example_pkg")], ""),
        ] {
            let runner = builtin_saved_runner(&profile, &plan);
            let options = SubmitOptions::default();
            let done =
                submit_listed_plan(&runner, &profile, &codes, &plan.id, &options, &hash, true);
            let calls = runner.calls();
            let sent = calls.lock().unwrap().iter().any(|(cmd, _)| cmd.contains("sbatch"));
            assert_eq!(sent, why.is_empty(), "{why}");
            match done {
                Ok(outcome) => assert_eq!(outcome.job_id, "424242"),
                Err(error) => assert!(!why.is_empty() && error.contains(why), "{error}"),
            }
        }
    }

    /// Registered code and a feature capture on one saved run line: the script has both, the
    /// confirmation has the code's facts, and each check still sees when its own words are not
    /// the plan's.
    #[test]
    fn a_saved_plan_of_registered_code_with_a_capture_is_submitted_as_saved_and_checked_for_both() {
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        let commit = "0123456789abcdef0123456789abcdef01234567";
        let folder =
            format!("/data/runs/coperceive-models/github.com/example-lab/example-model/{commit}");
        plan.code = serde_json::from_value(serde_json::json!({
            "url": "https://github.com/example-lab/example-model.git", "commit": commit,
            "package": "example_pkg", "folder": folder, "build": false, "interpreter": "manifest",
        }))
        .expect("the plan's code");
        let options = [format!("code_dir={folder}"), "code_package=example_pkg".to_string()];
        plan.argv.extend(options.into_iter().flat_map(|word| ["--option".to_string(), word]));
        let mut good = with_capture(plan, Some(1024));
        good.argv.push("--no-recorded-python".to_string());
        let render = |plan: &RunPlan| render_run_script(&profile, plan, &SubmitOptions::default());
        let preview = render(&good).expect("both, as the plan records them");
        let words = " --option code_package=example_pkg --capture-features \
                     --capture-max-bytes 1024 --no-recorded-python";
        assert!(preview.script.lines().any(|line| line.ends_with(words)), "{}", preview.script);
        assert_eq!(preview.code.expect("the code's facts").code.commit, commit);

        let mut uncaptured = good.clone();
        uncaptured.capture_features = false;
        uncaptured.capture_max_bytes = None;
        let error = render(&uncaptured).expect_err("a capture the plan does not record");
        assert!(error.contains("does not pass --capture-features and"), "{error}");
        let mut uncoded = good.clone();
        uncoded.code.as_mut().expect("the code").package = "other_pkg".to_string();
        let error = render(&uncoded).expect_err("another package than the run line's");
        assert!(error.contains("do not agree. Rebuild this plan"), "{error}");
    }

    fn preview_for(profile: &ServerProfile, plan: &RunPlan) -> String {
        render_run_script(profile, plan, &SubmitOptions::default()).unwrap().preview_hash
    }

    #[test]
    fn a_builtin_job_mails_and_exports_the_clusters_coperceive_as_the_cli_does() {
        let profile = profile("ps");
        let plan = builtin_plan(&profile);
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("render")
            .script;
        let lines: Vec<&str> = script.lines().collect();
        // plan_sbatch: --output, --error, then --mail-type=END,FAIL.
        let error_at = lines.iter().position(|line| line.starts_with("#SBATCH --error=")).unwrap();
        assert_eq!(lines[error_at + 1], "#SBATCH --mail-type=END,FAIL", "{script}");
        // plan_sbatch exports the root of its coperceive, quoted, after the module loads.
        let export_at = lines
            .iter()
            .position(|line| line.starts_with("export PYTHONPATH=/opt/coperceive  # "))
            .unwrap_or_else(|| panic!("no PYTHONPATH line:\n{script}"));
        let last_module = lines.iter().rposition(|line| line.starts_with("module load ")).unwrap();
        assert!(last_module < export_at, "{script}");
        // A root with a space is quoted; one the interpreter could not name is not exported.
        let mut spaced = plan.clone();
        spaced.run_interpreter.as_mut().unwrap().package_root = Some("/opt/my coperceive".into());
        let script = render_run_script(&profile, &spaced, &SubmitOptions::default()).unwrap().script;
        assert!(script.contains("\nexport PYTHONPATH='/opt/my coperceive'  # "), "{script}");
        let mut unknown = plan.clone();
        unknown.run_interpreter.as_mut().unwrap().package_root = None;
        let script = render_run_script(&profile, &unknown, &SubmitOptions::default()).unwrap().script;
        assert!(!script.contains("export PYTHONPATH"), "{script}");
        // A saved root with a line break is refused: it would end the export line.
        let mut hostile = plan.clone();
        hostile.run_interpreter.as_mut().unwrap().package_root = Some("/opt/x\nrm -rf /".into());
        let error = render_run_script(&profile, &hostile, &SubmitOptions::default())
            .expect_err("a line break in PYTHONPATH");
        assert!(error.contains("Rebuild this plan"), "{error}");
        // A custom pipeline is unchanged: no mail, no PYTHONPATH.
        let script = render_run_script(&profile, &plan_for_custom(&profile), &SubmitOptions::default())
            .unwrap()
            .script;
        assert!(!script.contains("--mail-type") && !script.contains("PYTHONPATH"), "{script}");
    }

    fn plan_for_custom(profile: &ServerProfile) -> RunPlan {
        plan(profile)
    }

    #[test]
    fn a_builtin_walltime_defaults_to_the_clis_estimate_never_to_four_hours() {
        let profile = profile("ps");
        let plan = builtin_plan(&profile);
        let blank = SubmitOptions { walltime: String::new(), ..SubmitOptions::default() };
        let preview = render_run_script(&profile, &plan, &blank).expect("render");
        assert_eq!(preview.walltime, "01:00:00");
        assert!(preview.script.contains("#SBATCH --time=01:00:00\n"), "{}", preview.script);
        // The form's value wins.
        let set = SubmitOptions { walltime: "02:00:00".into(), ..SubmitOptions::default() };
        assert_eq!(render_run_script(&profile, &plan, &set).unwrap().walltime, "02:00:00");
        // Without an estimate the walltime must be entered.
        let mut unknown = plan.clone();
        unknown.time_estimate = None;
        let error = render_run_script(&profile, &unknown, &blank).expect_err("no walltime");
        assert!(error.contains("walltime"), "{error}");
        assert_eq!(SubmitOptions::default().walltime, "", "no implicit 04:00:00");
    }

    /// tests/test_model_slurm.py holds the CLI's job to the same numbers.
    #[test]
    fn a_builtin_job_asks_for_a_signal_before_its_time_limit() {
        for (limit, notice) in [
            ("00:04:59", None),
            ("00:05:00", Some(60)),
            ("00:20:00", Some(120)),
            ("00:50:00", Some(300)),
            ("24:00:00", Some(300)),
            ("1-00:00:00", Some(300)),
            ("UNLIMITED", None),
        ] {
            assert_eq!(stop_notice_s(limit), notice, "{limit}");
        }
        let profile = profile("ps");
        let signals = |plan: &RunPlan, walltime: &str| -> Vec<String> {
            let options = SubmitOptions { walltime: walltime.into(), ..SubmitOptions::default() };
            let script = render_run_script(&profile, plan, &options).expect(walltime).script;
            let lines: Vec<&str> = script.lines().collect();
            (1..lines.len())
                .filter(|at| lines[*at].contains("--signal"))
                .map(|at| format!("{} {}", lines[at - 1], lines[at]))
                .collect()
        };
        let plan = builtin_plan(&profile);
        assert_eq!(
            signals(&plan, "0:20:00"),
            ["#SBATCH --time=00:20:00 #SBATCH --signal=B:TERM@120"]
        );
        for short in ["00:04:00", "UNLIMITED"] {
            assert!(signals(&plan, short).is_empty(), "{short}");
        }
        // A custom pipeline does not know the signal: its job is unchanged.
        assert!(signals(&plan_for_custom(&profile), "04:00:00").is_empty());
    }

    #[test]
    fn a_walltime_over_the_partitions_limit_is_refused_before_the_preview() {
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        plan.partition_max_time = Some("1-00:00:00".to_string());
        for (walltime, ok) in [("1-00:00:00", true), ("23:59:59", true), ("1-00:00:01", false), ("48:00:00", false)] {
            let options = SubmitOptions { walltime: walltime.into(), ..SubmitOptions::default() };
            match render_run_script(&profile, &plan, &options) {
                Ok(_) => assert!(ok, "{walltime} must be refused"),
                Err(error) => {
                    assert!(!ok, "{walltime}: {error}");
                    assert!(error.contains("1-00:00:00") && error.contains("ps"), "{error}");
                }
            }
        }
        // No discovered limit: nothing to refuse.
        plan.partition_max_time = None;
        let long = SubmitOptions { walltime: "7-00:00:00".into(), ..SubmitOptions::default() };
        render_run_script(&profile, &plan, &long).expect("no limit discovered");
    }

    #[test]
    fn a_gpu_type_that_contradicts_the_manifests_constraint_is_refused() {
        let profile = profile("gpu-mixed");
        let mut plan = with_resources(
            builtin_plan(&profile),
            serde_json::json!({"gpu": true, "cpus": 8, "memory_gb": 64,
                               "transient_artifacts": [], "constraint": "a40"}),
        );
        plan.gres = Some("gpu:1".to_string());
        let pick = |gres: &str| SubmitOptions { gres: Some(gres.into()), ..SubmitOptions::default() };
        let error = render_run_script(&profile, &plan, &pick("gpu:a100:1")).expect_err("a100 vs a40");
        assert!(error.contains("a100") && error.contains("a40"), "{error}");
        render_run_script(&profile, &plan, &pick("gpu:a40:1")).expect("the constraint's own type");
        render_run_script(&profile, &plan, &pick("gpu:2")).expect("an untyped request");
        // A constraint that allows either type.
        let either = with_resources(
            plan.clone(),
            serde_json::json!({"gpu": true, "cpus": 8, "memory_gb": 64,
                               "transient_artifacts": [], "constraint": "a40|a100"}),
        );
        render_run_script(&profile, &either, &pick("gpu:a100:1")).expect("a40|a100");
    }

    #[test]
    fn a_builtin_plan_without_its_interpreter_record_must_be_rebuilt() {
        // Without the interpreter read at plan time the job cannot load its python module
        // after module purge; such a plan is rebuilt, not run.
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        plan.run_interpreter = None;
        let error = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect_err("no interpreter record");
        assert!(error.contains("Rebuild this plan"), "{error}");
    }

    #[test]
    fn a_builtin_run_passes_model_run_no_output_dir() {
        // `coperceive model run` has no --output-dir (coperceive/models/commands.py,
        // the `run` parser): argparse exits 2 on it, so the job died at once.
        let profile = profile("ps");
        let plan = builtin_plan(&profile);
        let preview =
            render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert!(!preview.script.contains("--output-dir"), "{}", preview.script);
        let run_line = preview
            .script
            .lines()
            .find(|line| line.contains(" -m coperceive model run "))
            .expect("the model run line");
        assert!(run_line.contains(&format!("--out {}", plan.output_dir)), "{run_line}");
        assert!(run_line.contains(&format!("--run-id {}", plan.id)), "{run_line}");
    }

    #[test]
    fn a_builtin_plan_saved_before_the_fix_must_be_rebuilt() {
        // Every built-in plan saved before this fix carries --output-dir (and, for
        // Griffin, a checkpoint option its manifest refuses): rebuild, do not run it.
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        plan.argv.push("--output-dir".to_string());
        plan.argv.push(plan.output_dir.clone());
        let error = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect_err("an old built-in plan");
        assert!(error.contains("Rebuild this plan"), "{error}");
    }

    #[test]
    fn a_builtin_run_checks_the_files_model_run_writes() {
        // model run writes <out>/<run_id>/run.json and <out>/<run_id>/<scene>/boxes.parquet
        // (coperceive/evaluation/predictions.py write_run, called by models/batch.py).
        let profile = profile("ps");
        let plan = builtin_plan(&profile);
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("render")
            .script;
        assert!(!script.contains("predictions.jsonl"), "{script}");
        assert!(!script.contains("metrics.json"), "{script}");
        assert!(
            script.contains(&format!("test -s \"$OUT_DIR/{}/run.json\"", plan.id)),
            "{script}"
        );
        assert!(script.contains("boxes.parquet"), "{script}");
    }

    #[test]
    fn a_custom_pipeline_keeps_its_output_dir_and_output_contract_checks() {
        let profile = profile("ps");
        let script = render_run_script(&profile, &plan(&profile), &SubmitOptions::default())
            .expect("render")
            .script;
        assert_eq!(script.matches("--output-dir \"$OUT_DIR\"").count(), 1, "{script}");
        assert!(script.contains("test -s \"$OUT_DIR/predictions.jsonl\""), "{script}");
        assert!(script.contains("test -s \"$OUT_DIR/metrics.json\""), "{script}");
        assert!(!script.contains("run.json"), "{script}");
        assert!(script.contains("python3 - \"$OUT_DIR/environment.json\""), "{script}");
    }

    #[test]
    fn environment_json_is_recorded_with_the_runs_interpreter() {
        let profile = profile("ps");
        let plan = builtin_plan(&profile);
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("render")
            .script;
        let capture = format!(
            "/opt/venv/bin/python - \"$OUT_DIR/{}/environment.json\" <<'PY' || true",
            plan.id
        );
        assert!(script.contains(&capture), "{script}");
        assert!(!script.contains("python3 - "), "{script}");
        // As plan_sbatch: after model run, in the run directory beside run.json (made
        // first), before the work copy and the exit-status check.
        let lines: Vec<&str> = script.lines().collect();
        let at = |wanted: &str| {
            lines
                .iter()
                .position(|line| *line == wanted)
                .unwrap_or_else(|| panic!("no line {wanted:?}:\n{script}"))
        };
        let capture_at = at(&capture);
        let mkdir_at = at(&format!("mkdir -p -m 0700 -- \"$OUT_DIR/{}\"", plan.id));
        let echo_at = at("echo \"model run exit $RC\"");
        let rc_check_at = at("if [ \"$RC\" -ne 0 ]; then exit \"$RC\"; fi");
        assert!(echo_at < mkdir_at && mkdir_at < capture_at && capture_at < rc_check_at, "{script}");
        assert_eq!(script.matches("environment.json\" <<'PY'").count(), 1, "{script}");
    }

    /// `plan` with what its built-in model's manifest asks of the job, as
    /// `save_run_plan` records it from `coperceive model list --json`.
    fn with_resources(plan: RunPlan, resources: serde_json::Value) -> RunPlan {
        let mut value = serde_json::to_value(&plan).expect("plan json");
        value["model_resources"] = resources;
        serde_json::from_value(value).expect("plan with resources")
    }

    fn griffin_resources() -> serde_json::Value {
        serde_json::json!({"gpu": true, "cpus": 8, "memory_gb": 64, "transient_artifacts": []})
    }

    fn no_job_defaults(mut profile: ServerProfile) -> ServerProfile {
        profile.defaults = crate::hpc::JobDefaults {
            partition: profile.defaults.partition.clone(),
            ..crate::hpc::JobDefaults::default()
        };
        profile
    }

    #[test]
    fn a_builtin_run_works_in_scratch_and_copies_only_logs_and_artifacts_home() {
        let profile = profile("ps");
        let script = render_run_script(&profile, &builtin_plan(&profile), &SubmitOptions::default())
            .expect("render")
            .script;
        let run_line = script
            .lines()
            .find(|line| line.contains(" model run "))
            .expect("the model run line");
        assert!(run_line.ends_with("--work \"$SCRATCH_DIR/work\""), "{run_line}");
        assert!(script.contains("mkdir -p -m 0700 -- \"$SCRATCH_DIR/work\""), "{script}");
        assert!(
            script.contains(
                "rsync -a --include='*/' --include='*.log' --include='artifacts/***' \
                 --exclude='*' --prune-empty-dirs \"$SCRATCH_DIR/work/\" \"$OUT_DIR/work/\""
            ),
            "{script}"
        );
        // The copy runs whatever model run's status, then the job exits with it.
        let run_at = script.find(run_line).unwrap();
        let copy_at = script.find("rsync -a").unwrap();
        let exit_at = script.find("exit \"$RC\"").expect("exit with the run's status");
        assert!(run_at < copy_at && copy_at < exit_at, "{script}");
    }

    #[test]
    fn transient_artifacts_of_the_closure_stay_in_scratch() {
        let profile = profile("ps");
        let mut plan = with_resources(
            builtin_plan(&profile),
            serde_json::json!({"gpu": true, "cpus": 4, "memory_gb": 32,
                               "transient_artifacts": ["drone-side/track_query"]}),
        );
        plan.gres = Some("gpu:1".to_string());
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("render")
            .script;
        assert!(
            script.contains(
                "rsync -a --exclude='artifacts/drone-side/track_query/***' --include='*/' "
            ),
            "{script}"
        );
    }

    #[test]
    fn a_builtin_plan_whose_out_run_id_or_work_differ_is_refused() {
        let profile = profile("ps");
        let plan = builtin_plan(&profile);
        let out = plan.output_dir.clone();
        for (flag, wrong) in [
            ("--out", "/data/results/runs/elsewhere".to_string()),
            ("--run-id", "plan-1-ab".to_string()),
            ("--work", format!("{out}/work")),
        ] {
            let mut changed = plan.clone();
            let at = changed.argv.iter().position(|word| word == flag).expect(flag);
            changed.argv[at + 1] = wrong.clone();
            let error = render_run_script(&profile, &changed, &SubmitOptions::default())
                .expect_err(flag);
            assert!(error.contains("Rebuild this plan"), "{flag} {wrong}: {error}");
            assert!(error.contains(flag), "{flag}: {error}");
        }
        let mut missing = plan.clone();
        let at = missing.argv.iter().position(|word| word == "--work").unwrap();
        missing.argv.drain(at..at + 2);
        let error = render_run_script(&profile, &missing, &SubmitOptions::default())
            .expect_err("no --work");
        assert!(error.contains("--work"), "{error}");
    }

    #[test]
    fn a_builtin_run_requests_the_manifest_cpus_and_memory_unless_they_are_set() {
        let profile = no_job_defaults(profile("ps"));
        let mut plan = with_resources(builtin_plan(&profile), griffin_resources());
        plan.gres = Some("gpu:1".to_string());
        let preview = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert!(preview.script.contains("#SBATCH --cpus-per-task=8\n"), "{}", preview.script);
        assert!(preview.script.contains("#SBATCH --mem=64G\n"), "{}", preview.script);
        assert_eq!(preview.cpus_per_task, Some(8));
        // The profile's memory and the user's CPUs win.
        let mut set = profile.clone();
        set.defaults.memory = Some("8G".to_string());
        let options = SubmitOptions { cpus_per_task: Some(16), ..SubmitOptions::default() };
        let script = render_run_script(&set, &plan, &options).expect("render").script;
        assert!(script.contains("#SBATCH --cpus-per-task=16\n"), "{script}");
        assert!(script.contains("#SBATCH --mem=8G\n"), "{script}");
        assert!(!script.contains("--mem=64G"), "{script}");
    }

    #[test]
    fn a_gpu_model_cannot_be_submitted_without_a_gpu() {
        let profile = profile("gpu-a40");
        let mut plan = with_resources(builtin_plan(&profile), griffin_resources());
        plan.gres = Some("gpu:a40:1".to_string());
        let no_gpu = SubmitOptions { gres: Some(String::new()), ..SubmitOptions::default() };
        let error = render_run_script(&profile, &plan, &no_gpu).expect_err("a GPU model");
        assert!(error.contains("needs a GPU"), "{error}");
        // Another GPU request is still the user's choice.
        let other = SubmitOptions { gres: Some("gpu:1".to_string()), ..SubmitOptions::default() };
        let preview = render_run_script(&profile, &plan, &other).expect("render");
        assert_eq!(preview.gres.as_deref(), Some("gpu:1"));
        // A plan whose model needs no GPU may still clear it.
        let cpu = with_resources(
            builtin_plan(&profile),
            serde_json::json!({"gpu": false, "cpus": 1, "memory_gb": 2, "transient_artifacts": []}),
        );
        render_run_script(&profile, &cpu, &no_gpu).expect("a CPU model");
    }

    #[test]
    fn environment_json_uses_the_python_beside_a_coperceive_script() {
        // A discovered profile runs `<venv>/bin/coperceive`; pip writes that script with the
        // shebang of the environment's own interpreter, `<venv>/bin/python`.
        let profile = profile("ps");
        let mut plan = builtin_plan(&profile);
        plan.argv.splice(0..3, ["/opt/venv/bin/coperceive".to_string()]);
        plan.run_interpreter = Some(crate::run_plan::RunInterpreter {
            python: Some("/opt/venv/bin/python".to_string()),
            source: "beside".to_string(),
            program: "/opt/venv/bin/coperceive".to_string(),
            module: None,
            package_root: None,
        });
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("render")
            .script;
        assert!(
            script.contains(&format!(
                "/opt/venv/bin/python - \"$OUT_DIR/{}/environment.json\" <<'PY' || true",
                plan.id
            )),
            "{script}"
        );
        assert!(script.contains("/opt/venv/bin/coperceive model run "), "{script}");
    }

    #[test]
    fn environment_json_uses_the_venv_python_for_a_bare_coperceive_on_a_venv_profile() {
        let mut profile = profile("ps");
        profile.environment = EnvironmentSetup {
            kind: EnvironmentKind::Venv,
            interpreter: Some("/data/code/venv/bin/python".to_string()),
            ..EnvironmentSetup::default()
        };
        let mut plan = builtin_plan(&profile);
        plan.environment = profile.environment.clone();
        plan.argv.splice(0..3, ["coperceive".to_string()]);
        plan.run_interpreter = Some(crate::run_plan::RunInterpreter {
            python: Some("/data/code/venv/bin/python".to_string()),
            source: "profile".to_string(),
            program: "coperceive".to_string(),
            module: None,
            package_root: None,
        });
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("render")
            .script;
        assert!(
            script.contains(&format!(
                "/data/code/venv/bin/python - \"$OUT_DIR/{}/environment.json\"",
                plan.id
            )),
            "{script}"
        );
    }

    #[test]
    fn environment_json_says_so_when_the_interpreter_cannot_be_known() {
        let mut profile = profile("ps");
        profile.environment = EnvironmentSetup { kind: EnvironmentKind::None, ..EnvironmentSetup::default() };
        let mut plan = builtin_plan(&profile);
        plan.environment = profile.environment.clone();
        plan.argv.splice(0..3, ["coperceive".to_string()]);
        plan.run_interpreter = Some(crate::run_plan::RunInterpreter {
            python: None,
            source: "unknown".to_string(),
            program: "coperceive".to_string(),
            module: None,
            package_root: None,
        });
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("render")
            .script;
        let capture = script
            .lines()
            .position(|line| line.ends_with("/environment.json\" <<'PY' || true"))
            .expect("the capture line");
        let lines: Vec<&str> = script.lines().collect();
        assert!(lines[capture].starts_with("python3 - "), "{script}");
        assert!(
            lines[capture - 1].starts_with('#') && lines[capture - 1].contains("cannot be known"),
            "{script}"
        );
    }

    #[test]
    fn an_interpreter_with_a_line_break_never_reaches_the_job_script() {
        // The interpreter is named in a comment line of the job; a line break in it would
        // end the comment and run the rest as a command.
        let hostile = "/data/code/venv/bin/python\ntouch /tmp/owned";
        let mut profile = profile("ps");
        profile.environment = EnvironmentSetup {
            kind: EnvironmentKind::Venv,
            interpreter: Some(hostile.to_string()),
            ..EnvironmentSetup::default()
        };
        let mut plan = builtin_plan(&profile);
        plan.environment = profile.environment.clone();
        plan.argv.splice(0..3, ["coperceive".to_string()]);
        let mut value = serde_json::to_value(&plan).expect("plan json");
        value["run_interpreter"] =
            serde_json::json!({"python": hostile, "source": "profile", "program": "coperceive"});
        let plan: RunPlan = serde_json::from_value(value.clone()).expect("plan");
        let error = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect_err("a line break in the interpreter");
        assert!(error.contains("line break"), "{error}");
        // The source is read back from the saved plan too, and named in the same comment:
        // only the values save_run_plan writes are accepted.
        for source in ["x)\nrm -rf -- \"$OUT_DIR\"\n#", "elsewhere"] {
            let mut edited = value.clone();
            edited["run_interpreter"] = serde_json::json!({
                "python": "/data/code/venv/bin/python", "source": source, "program": "coperceive"
            });
            let plan: RunPlan = serde_json::from_value(edited).expect("plan");
            let error = render_run_script(&profile, &plan, &SubmitOptions::default())
                .expect_err("an unknown interpreter source");
            assert!(error.contains("Rebuild this plan"), "{source:?}: {error}");
        }
        for source in ["command", "beside", "shebang", "profile", "unknown"] {
            let mut edited = value.clone();
            edited["run_interpreter"] = serde_json::json!({
                "python": "/data/code/venv/bin/python", "source": source, "program": "coperceive"
            });
            let plan: RunPlan = serde_json::from_value(edited).expect("plan");
            render_run_script(&profile, &plan, &SubmitOptions::default()).expect(source);
        }
    }

    #[test]
    fn submit_refuses_a_plan_whose_inputs_changed_since_it_was_saved() {
        let profile = profile("ps");
        let plan = plan(&profile);
        let preview = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        // The checkpoint file was replaced after the save.
        let mut changed = plan.checkpoint.clone();
        changed.sha256 = Some("c".repeat(64));
        let runner = FakeRunner::default()
            .with(&format!("/plans/{}.json", plan.id), &serde_json::to_string(&plan).unwrap())
            .with(&plan.checkpoint.path, &file_answer(&changed))
            .with(&plan.split.path, &file_answer(&plan.split))
            .with("sbatch --parsable", "424242;cluster-b\n");
        let error = submit_saved_plan(
            &runner, &profile, &plan.id, &SubmitOptions::default(), &preview.preview_hash, true,
        )
        .expect_err("a changed checkpoint");
        assert!(error.contains("checkpoint"), "{error}");
        assert!(error.contains("changed since the plan was saved"), "{error}");
        assert!(!runner.calls().lock().unwrap().iter().any(|(cmd, _)| cmd.contains("sbatch")));

        // A scenes folder whose listing changed (a scene added, removed or resized).
        let builtin = builtin_plan(&profile);
        let preview =
            render_run_script(&profile, &builtin, &SubmitOptions::default()).expect("render");
        let runner = FakeRunner::default()
            .with(&format!("/plans/{}.json", builtin.id), &serde_json::to_string(&builtin).unwrap())
            .with(
                &builtin.split.path,
                &format!(
                    "EXISTS=1\nREADABLE=1\nEXEC=1\nISDIR=1\nREALPATH=/data/scenes/val\nSHA256=\nFILES=13\nLISTING_SHA256={}\n",
                    "2e".repeat(32)
                ),
            )
            .with("sbatch --parsable", "424242;cluster-b\n");
        let error = submit_saved_plan(
            &runner, &profile, &builtin.id, &SubmitOptions::default(), &preview.preview_hash, true,
        )
        .expect_err("changed scenes");
        assert!(error.contains("test split"), "{error}");
        assert!(error.contains("changed since the plan was saved"), "{error}");
        assert!(!runner.calls().lock().unwrap().iter().any(|(cmd, _)| cmd.contains("sbatch")));

        // Unchanged scenes submit.
        let runner = FakeRunner::default()
            .with(&format!("/plans/{}.json", builtin.id), &serde_json::to_string(&builtin).unwrap())
            .with(
                &builtin.split.path,
                &format!(
                    "EXISTS=1\nREADABLE=1\nEXEC=1\nISDIR=1\nREALPATH=/data/scenes/val\nSHA256=\nFILES=12\nLISTING_SHA256={}\n",
                    "1f".repeat(32)
                ),
            )
            .with("sbatch --parsable", "424242;cluster-b\n");
        submit_saved_plan(
            &runner, &profile, &builtin.id, &SubmitOptions::default(), &preview.preview_hash, true,
        )
        .expect("unchanged inputs submit");
    }

    /// A built-in plan whose folders are all under `root` and whose interpreter is `python`.
    #[cfg(unix)]
    fn plan_under(root: &std::path::Path, python: &std::path::Path) -> (ServerProfile, RunPlan) {
        let mut profile = profile("ps");
        profile.data_roots = vec![root.join("data").to_string_lossy().to_string()];
        profile.code_roots = Vec::new();
        profile.results_root = root.join("results").to_string_lossy().to_string();
        profile.scratch_template = format!("{}/scratch/$SLURM_JOB_ID", root.display());
        profile.environment = EnvironmentSetup {
            kind: EnvironmentKind::None,
            ..EnvironmentSetup::default()
        };
        let mut plan = builtin_plan(&profile);
        plan.environment = profile.environment.clone();
        plan.argv[0] = python.to_string_lossy().to_string();
        // As save_run_plan records it for this `<python> -m coperceive`.
        if let Some(found) = plan.run_interpreter.as_mut() {
            found.python = Some(plan.argv[0].clone());
        }
        (profile, plan)
    }

    /// Runs the rendered job with bash against a fake `python` that parses `model run`'s
    /// flags as strictly as argparse does and writes what `model run` writes.
    #[test]
    #[cfg(unix)]
    fn a_good_builtin_run_exits_zero_and_one_without_output_does_not() {
        if !std::path::Path::new("/bin/bash").exists() {
            return;
        }
        let root = std::env::temp_dir()
            .join(format!("cp-builtin-run-{}", std::process::id()))
            .canonicalize_or_create();
        let python = root.join("venv/bin/python");
        std::fs::create_dir_all(python.parent().unwrap()).unwrap();
        std::fs::create_dir_all(root.join("results")).unwrap();
        crate::test_seams::write_executable_atomically(
            &python,
            r#"#!/bin/bash
if [ "$1" = "-" ]; then cat >/dev/null; printf '{}\n' > "$2"; exit 0; fi
[ "$1 $2 $3 $4" = "-m coperceive model run" ] || { echo "not model run: $*" >&2; exit 2; }
shift 4
while [ $# -gt 0 ]; do
  case "$1" in
    --manifest|--scenes|--model|--raw-root|--media-root|--option) shift 2 ;;
    --work) WORK=$2; shift 2 ;;
    --out) OUT=$2; shift 2 ;;
    --run-id) RID=$2; shift 2 ;;
    *) echo "coperceive: error: unrecognized arguments: $1" >&2; exit 2 ;;
  esac
done
mkdir -p "$OUT/$RID/val00" "$WORK/vehicle-side/toolkit" "$WORK/artifacts/vehicle-side/det_json"
printf 'log\n' > "$WORK/vehicle-side/worker.log"
printf 'copy\n' > "$WORK/vehicle-side/toolkit/test.py"
printf '{}\n' > "$WORK/artifacts/vehicle-side/det_json/results_nusc_det.json"
# run.json as write_run indents it; provenance.boxes_written counts the rows written.
N=3; [ -z "${FAKE_ZERO_BOXES:-}" ] || N=0
printf '{\n  "provenance": {\n    "boxes_written": %s\n  }\n}\n' "$N" > "$OUT/$RID/run.json"
[ -n "${FAKE_NO_BOXES:-}${FAKE_ZERO_BOXES:-}" ] || printf 'PAR1' > "$OUT/$RID/val00/boxes.parquet"
exit "${FAKE_EXIT:-0}"
"#,
        )
        .expect("write fake python");
        let (profile, plan) = plan_under(&root, &python);
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("render")
            .script;
        let path = root.join("job.sbatch");
        crate::test_seams::write_executable_atomically(&path, &script)
            .expect("write job script");
        let run_full = |no_boxes: bool, zero_boxes: bool, exit: &str| {
            let mut command = std::process::Command::new("/bin/bash");
            command.arg(&path).env("SLURM_JOB_ID", "7").env("USER", "tester").env("FAKE_EXIT", exit);
            if no_boxes {
                command.env("FAKE_NO_BOXES", "1");
            }
            if zero_boxes {
                command.env("FAKE_ZERO_BOXES", "1");
            }
            command.output().expect("bash")
        };
        let run_with = |no_boxes: bool, exit: &str| run_full(no_boxes, false, exit);
        let run = |no_boxes: bool| run_with(no_boxes, "0");
        let good = run(false);
        assert!(
            good.status.success(),
            "a good run must exit 0: {}\n{script}",
            String::from_utf8_lossy(&good.stderr)
        );
        // environment.json goes beside run.json, in <out>/<run_id>/, as the CLI writes it.
        let run_dir = std::path::Path::new(&plan.output_dir).join(&plan.id);
        assert!(run_dir.join("environment.json").is_file(), "{script}");
        assert!(run_dir.join("run.json").is_file());
        assert!(!std::path::Path::new(&plan.output_dir).join("environment.json").exists());
        // The work directory ran in scratch; only its logs and artefacts came home, as the
        // CLI's work_copy_filter copies them (coperceive/models/slurm.py).
        let work = std::path::Path::new(&plan.output_dir).join("work");
        assert!(work.join("vehicle-side/worker.log").is_file(), "{script}");
        assert!(work.join("artifacts/vehicle-side/det_json/results_nusc_det.json").is_file());
        assert!(!work.join("vehicle-side/toolkit").exists(), "the toolkit copy stays in scratch");
        assert!(!root.join("scratch/7").exists(), "the trap removed the scratch");
        std::fs::remove_dir_all(&plan.output_dir).unwrap();
        // run.json says boxes were written but no scene has boxes.parquet: a failed run.
        let empty = run(true);
        assert_eq!(empty.status.code(), Some(1), "{}", String::from_utf8_lossy(&empty.stderr));
        assert!(String::from_utf8_lossy(&empty.stderr).contains("boxes.parquet"));
        // run.json says no boxes were written (scenes without detections): success, as the
        // CLI's job exits with model run's own 0.
        std::fs::remove_dir_all(&plan.output_dir).unwrap();
        let none = run_full(false, true, "0");
        assert!(none.status.success(), "{}\n{script}", String::from_utf8_lossy(&none.stderr));
        // A run.json from an older coperceive has no provenance.boxes_written: the box count
        // is unknown, so only model run's exit 0 and run.json count, never a missing
        // boxes.parquet.
        std::fs::remove_dir_all(&plan.output_dir).unwrap();
        let fake = std::fs::read_to_string(&python).unwrap();
        let older = fake.replace(
            r#"printf '{\n  "provenance": {\n    "boxes_written": %s\n  }\n}\n' "$N""#,
            r#"printf '{\n  "provenance": {\n    "seed": 0\n  }\n}\n'"#,
        );
        assert_ne!(older, fake, "the fake's run.json line moved");
        crate::test_seams::write_executable_atomically(&python, &older)
            .expect("write fake python");
        let unknown = run(true);
        assert!(
            unknown.status.success(),
            "a run.json without boxes_written must not fail the run: {}\n{script}",
            String::from_utf8_lossy(&unknown.stderr)
        );
        assert!(run_dir.join("run.json").is_file());
        assert!(!run_dir.join("val00/boxes.parquet").exists());
        crate::test_seams::write_executable_atomically(&python, &fake)
            .expect("write fake python");
        // No run.json at all: a failed run.
        std::fs::remove_dir_all(&plan.output_dir).unwrap();
        crate::test_seams::write_executable_atomically(
            &python,
            &fake.replace("> \"$OUT/$RID/run.json\"", "> /dev/null"),
        )
        .expect("write fake python");
        let missing = run(false);
        assert_eq!(missing.status.code(), Some(1), "{}", String::from_utf8_lossy(&missing.stderr));
        assert!(String::from_utf8_lossy(&missing.stderr).contains("run.json"));
        crate::test_seams::write_executable_atomically(&python, &fake)
            .expect("write fake python");
        // A partial run (exit 3) still records environment.json and brings its logs home,
        // then the job exits with the run's status.
        std::fs::remove_dir_all(&plan.output_dir).unwrap();
        let partial = run_with(false, "3");
        assert_eq!(partial.status.code(), Some(3), "{}", String::from_utf8_lossy(&partial.stderr));
        assert!(run_dir.join("environment.json").is_file(), "{script}");
        assert!(std::path::Path::new(&plan.output_dir).join("work/vehicle-side/worker.log").is_file());
        let _ = std::fs::remove_dir_all(&root);
    }

    /// The signal before the time limit reaches the job's shell alone. The shell passes it on
    /// to `model run`, brings the logs home and ends with that run's exit 4, without scoring.
    #[test]
    #[cfg(unix)]
    fn a_job_asked_to_stop_passes_it_on_and_keeps_the_finished_scenes() {
        if !std::path::Path::new("/bin/bash").exists() {
            return;
        }
        let root = std::env::temp_dir()
            .join(format!("cp-builtin-stop-{}", std::process::id()))
            .canonicalize_or_create();
        let python = root.join("venv/bin/python");
        std::fs::create_dir_all(python.parent().unwrap()).unwrap();
        std::fs::create_dir_all(root.join("results")).unwrap();
        // One scene is done; the next one runs until the signal comes.
        crate::test_seams::write_executable_atomically(
            &python,
            r#"#!/bin/bash
if [ "$1" = "-" ]; then cat >/dev/null; printf '{}\n' > "$2"; exit 0; fi
if [ "$3" = eval ]; then : > "$FAKE_ROOT/scored"; exit 0; fi
while [ $# -gt 0 ]; do
  case "$1" in --work) WORK=$2 ;; --out) OUT=$2 ;; --run-id) RID=$2 ;; esac
  shift
done
mkdir -p "$OUT/$RID/val00" "$WORK/vehicle-side"
printf 'log\n' > "$WORK/vehicle-side/worker.log"
printf 'PAR1' > "$OUT/$RID/val00/boxes.parquet"
sleep 60 &
trap 'kill $!; printf "partial\n" > "$OUT/$RID/run.json"; exit 4' TERM
: > "$FAKE_ROOT/running"
wait
"#,
        )
        .expect("write fake python");
        let (profile, mut plan) = plan_under(&root, &python);
        plan.evaluate = true;
        let script = render_run_script(&profile, &plan, &SubmitOptions::default())
            .expect("render")
            .script;
        let path = root.join("job.sbatch");
        crate::test_seams::write_executable_atomically(&path, &script).expect("write job script");
        // Files, not pipes: a step that outlives the job would keep a pipe open.
        let log = |name: &str| std::fs::File::create(root.join(name)).expect(name);
        let mut job = std::process::Command::new("/bin/bash")
            .arg(&path)
            .env("SLURM_JOB_ID", "7")
            .env("USER", "tester")
            .env("FAKE_ROOT", &root)
            .stdout(log("out"))
            .stderr(log("err"))
            .spawn()
            .expect("bash");
        let text = |name: &str| std::fs::read_to_string(root.join(name)).unwrap_or_default();
        let deadline = std::time::Instant::now() + Duration::from_secs(30);
        let mut asked = false;
        let status = loop {
            if let Some(status) = job.try_wait().expect("the job's status") {
                break status;
            }
            if !asked && root.join("running").exists() {
                // The shell alone, as `--signal=B:TERM@<n>` does.
                assert_eq!(unsafe { libc::kill(job.id() as i32, libc::SIGTERM) }, 0);
                asked = true;
            }
            if std::time::Instant::now() > deadline {
                let _ = job.kill();
                panic!("the job did not end after the signal ({asked}): {}", text("err"));
            }
            std::thread::sleep(Duration::from_millis(20));
        };
        let (out, err) = (text("out"), text("err"));
        assert_eq!(status.code(), Some(4), "{out}{err}");
        assert!(out.contains("model run exit 4"), "{out}{err}");
        assert!(err.contains("stop requested: this job ends early"), "{err}");
        assert!(err.contains("eval run skipped: the job was asked to stop"), "{err}");
        assert!(!root.join("scored").exists(), "a stopped run is not scored");
        let run_dir = std::path::Path::new(&plan.output_dir).join(&plan.id);
        assert!(run_dir.join("val00/boxes.parquet").is_file());
        assert_eq!(std::fs::read_to_string(run_dir.join("run.json")).unwrap(), "partial\n");
        assert!(run_dir.join("environment.json").is_file());
        let work = std::path::Path::new(&plan.output_dir).join("work");
        assert!(work.join("vehicle-side/worker.log").is_file(), "{out}{err}");
        assert!(!root.join("scratch/7").exists(), "the trap removed the scratch");
        let _ = std::fs::remove_dir_all(&root);
    }

    trait CanonicalOrCreate {
        fn canonicalize_or_create(self) -> std::path::PathBuf;
    }

    impl CanonicalOrCreate for std::path::PathBuf {
        /// macOS puts the temp dir behind /var -> /private/var; the job script must name
        /// the real path so results_root containment holds.
        fn canonicalize_or_create(self) -> std::path::PathBuf {
            let _ = std::fs::remove_dir_all(&self);
            std::fs::create_dir_all(&self).unwrap();
            self.canonicalize().unwrap()
        }
    }

    #[test]
    fn a_non_numeric_job_id_is_refused() {
        assert!(parse_job_id("not-a-job").is_err());
        assert_eq!(parse_job_id("12345;cluster-b").expect("id"), "12345");
    }

    #[test]
    fn unsaved_plan_or_bad_id_submits_nothing() {
        let profile = profile("ps");
        let runner = FakeRunner::default();
        let error = submit_saved_plan(
            &runner,
            &profile,
            "../../etc/passwd",
            &SubmitOptions::default(),
            "x",
            true,
        )
        .expect_err("bad id");
        assert!(error.contains("plan id"), "{error}");
        assert!(!runner
            .calls()
            .lock()
            .unwrap()
            .iter()
            .any(|(cmd, _)| cmd.contains("sbatch")));
    }

    #[test]
    fn job_state_maps_pending_reason_and_unknown_without_squeue() {
        let runner = FakeRunner::default().with("squeue -h -j 7", "RUNNING|None\n");
        let (state, reason) = job_state(&runner, "7");
        assert_eq!(state, JobState::Running);
        assert!(reason.is_none());
        let empty = FakeRunner::default();
        let (state, _) = job_state(&empty, "9");
        assert_eq!(state, JobState::Unknown);
    }

    #[test]
    fn scheduler_kind_is_not_hard_coded_into_the_plan() {
        // The plan itself carries no cluster value; the script takes the partition
        // from the profile, so a differently-configured server renders differently.
        let profile_a = profile("ps");
        let mut profile_b = profile("ps");
        profile_b.defaults.partition = Some("main-gpu".to_string());
        let plan_a = plan(&profile_a);
        let mut plan_b = plan(&profile_b);
        plan_b.profile_id = profile_b.name.clone();
        let a = render_run_script(&profile_a, &plan_a, &SubmitOptions::default()).expect("a");
        let b = render_run_script(&profile_b, &plan_b, &SubmitOptions::default()).expect("b");
        assert!(a.script.contains("--partition=ps"));
        assert!(b.script.contains("--partition=main-gpu"));
        assert_eq!(profile_a.scheduler, SchedulerKind::Slurm);
    }

    /// The cases tests/test_slurm_resources.py reads too (see hpc.rs for the two grammars).
    const SLURM_RESOURCE_VECTORS: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../tests/fixtures/slurm_resources/vectors.json"
    ));

    fn resource_vectors() -> serde_json::Value {
        serde_json::from_str(SLURM_RESOURCE_VECTORS).expect("vectors.json")
    }

    fn pinned_plan(profile: &ServerProfile, constraint: &str) -> RunPlan {
        let mut plan = with_resources(
            builtin_plan(profile),
            serde_json::json!({"gpu": true, "cpus": 8, "memory_gb": 64,
                               "transient_artifacts": [], "constraint": constraint}),
        );
        plan.gres = Some("gpu:1".to_string());
        plan
    }

    #[test]
    fn a_typed_gpu_request_is_checked_against_the_manifests_constraint_only() {
        // `pairs`: beside the manifest's own constraint a typed request must be a type it
        // names; a run that sets its own node features is not checked (the CLI's rule).
        let profile = profile("gpu-mixed");
        let vectors = resource_vectors();
        let pairs = vectors["pairs"].as_array().expect("pairs");
        assert!(!pairs.is_empty());
        for pair in pairs {
            let gres = pair["gres"].as_str().expect("gres");
            let constraint = pair["constraint"].as_str().expect("constraint");
            let from_manifest = pair["constraint_from"] == "manifest";
            // A run with its own features replaces a manifest that pins something else.
            let plan = pinned_plan(&profile, if from_manifest { constraint } else { "typea" });
            let options = SubmitOptions {
                gres: Some(gres.to_string()),
                constraint: if from_manifest { None } else { Some(constraint.to_string()) },
                ..SubmitOptions::default()
            };
            let rendered = render_run_script(&profile, &plan, &options);
            if pair["ok"] == true {
                let preview = rendered.unwrap_or_else(|error| panic!("{gres} {constraint}: {error}"));
                assert!(preview.script.contains(&format!("#SBATCH --gres={gres}\n")), "{}", preview.script);
                assert!(
                    preview.script.contains(&format!("#SBATCH --constraint=\"{constraint}\"\n")),
                    "{}",
                    preview.script
                );
                assert_eq!(preview.script.matches("--constraint=").count(), 1, "{}", preview.script);
            } else {
                let error = rendered.expect_err("a type the manifest's constraint does not name");
                assert!(error.contains("does not name it"), "{error}");
                assert!(error.contains(gres) && error.contains(constraint), "{error}");
                assert!(error.ends_with("Nothing was submitted."), "{error}");
            }
        }
    }

    #[test]
    fn the_runs_own_node_features_win_over_the_manifests_and_blank_keeps_them() {
        let profile = profile("gpu-mixed");
        let plan = pinned_plan(&profile, "typea");
        let with = |constraint: Option<&str>| SubmitOptions {
            constraint: constraint.map(str::to_string),
            ..SubmitOptions::default()
        };
        // None and blank: the manifest's pin, as before the option existed.
        let base = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        assert_eq!(base.constraint.as_deref(), Some("typea"));
        assert!(base.script.contains("#SBATCH --constraint=\"typea\"\n"), "{}", base.script);
        assert!(!base.script.contains("this run's own request"), "{}", base.script);
        for blank in ["", "   "] {
            let preview = render_run_script(&profile, &plan, &with(Some(blank))).expect("render");
            assert_eq!(preview.script, base.script, "{blank:?}");
            assert_eq!(preview.preview_hash, base.preview_hash, "{blank:?}");
        }
        // The run's own features replace it, in the same header place, and say so.
        let own = render_run_script(&profile, &plan, &with(Some("feata|featb"))).expect("render");
        assert_eq!(own.constraint.as_deref(), Some("feata|featb"));
        let own_lines: Vec<&str> = own.script.lines().collect();
        let base_lines: Vec<&str> = base.script.lines().collect();
        let added: Vec<&&str> = own_lines.iter().filter(|line| !base_lines.contains(line)).collect();
        let dropped: Vec<&&str> = base_lines.iter().filter(|line| !own_lines.contains(line)).collect();
        assert_eq!(
            added,
            [
                &"# --constraint is this run's own request, set under Advanced.",
                &"#SBATCH --constraint=\"feata|featb\"",
            ]
        );
        assert_eq!(dropped, [&"#SBATCH --constraint=\"typea\""]);
        let time = own_lines.iter().position(|line| line.starts_with("#SBATCH --time=")).unwrap();
        assert_eq!(own_lines[time + 1], "#SBATCH --signal=B:TERM@300", "{}", own.script);
        assert_eq!(own_lines[time + 2], "#SBATCH --constraint=\"feata|featb\"", "{}", own.script);
        // A model without a pin, and a custom pipeline, take the run's own features too.
        let mut unpinned = with_resources(builtin_plan(&profile), griffin_resources());
        unpinned.gres = Some("gpu:1".to_string());
        let none = render_run_script(&profile, &unpinned, &SubmitOptions::default()).expect("render");
        assert!(none.constraint.is_none() && !none.script.contains("--constraint"), "{}", none.script);
        let own = render_run_script(&profile, &unpinned, &with(Some("feata&featb"))).expect("render");
        assert!(own.script.contains("#SBATCH --constraint=\"feata&featb\"\n"), "{}", own.script);
        let custom = render_run_script(&profile, &plan_for_custom(&profile), &with(Some("feata")))
            .expect("render");
        assert!(custom.script.contains("#SBATCH --constraint=\"feata\"\n"), "{}", custom.script);
    }

    #[test]
    fn a_request_outside_the_grammar_is_refused_before_any_script_exists() {
        // Every refused vector through the renderer: spaces, quotes, `$`, backticks, a
        // leading `-`, newlines and non-ASCII among them. A blank value is "not set" for
        // the constraint and "no GPU" for the GRES, so it is not a refusal here.
        let profile = profile("gpu-mixed");
        let plan = pinned_plan(&profile, "typea");
        let vectors = resource_vectors();
        for (key, allowed) in [
            ("gres", crate::hpc::GRES_ALLOWED),
            ("constraint", crate::hpc::CONSTRAINT_ALLOWED),
        ] {
            let mut refused = 0;
            for case in vectors[key]["invalid"].as_array().expect("invalid cases") {
                let value = case["value"].as_str().expect("a string");
                if value.trim().is_empty() {
                    continue;
                }
                let options = if key == "gres" {
                    SubmitOptions { gres: Some(value.to_string()), ..SubmitOptions::default() }
                } else {
                    SubmitOptions { constraint: Some(value.to_string()), ..SubmitOptions::default() }
                };
                let error = match render_run_script(&profile, &plan, &options) {
                    Ok(preview) => panic!("{key}: {value:?} reached a script:\n{}", preview.script),
                    Err(error) => error,
                };
                assert!(error.contains(allowed), "{key}: {value:?}: {error}");
                refused += 1;
            }
            assert!(refused > 20, "{key}: only {refused} refusals were checked");
        }
        // Valid values of both grammars render, each on its own header line.
        for gres in vectors["gres"]["valid"].as_array().expect("valid cases") {
            let gres = gres.as_str().expect("a string");
            let options = SubmitOptions {
                gres: Some(gres.to_string()),
                constraint: Some("feata".to_string()),
                ..SubmitOptions::default()
            };
            let script = render_run_script(&profile, &plan, &options).expect(gres).script;
            assert!(script.contains(&format!("#SBATCH --gres={gres}\n")), "{script}");
        }
        for constraint in vectors["constraint"]["valid"].as_array().expect("valid cases") {
            let constraint = constraint.as_str().expect("a string");
            let options = SubmitOptions {
                constraint: Some(constraint.to_string()),
                ..SubmitOptions::default()
            };
            let script = render_run_script(&profile, &plan, &options).expect(constraint).script;
            assert!(script.contains(&format!("#SBATCH --constraint=\"{constraint}\"\n")), "{script}");
        }
    }

    // -- the job spec of an app job (crate::job_spec) ----------------------------------------

    /// A built-in plan and its profile with everything a job spec needs.
    fn plan_with_facts() -> (ServerProfile, RunPlan) {
        let mut profile = profile("ps");
        profile.defaults.cpus_per_task = Some(8);
        profile.defaults.memory = Some("64G".to_string());
        profile.defaults.account = None;
        profile.defaults.qos = None;
        profile.scratch_template = "/scratch/$USER/$SLURM_JOB_ID/".to_string();
        let mut plan = builtin_plan(&profile);
        plan.gres = Some("gpu:1".to_string());
        plan.job_facts = Some(job_spec::JobFacts {
            coperceive_commit: Some("0a".repeat(20)),
            samples: Some(1490),
            models: vec![job_spec::ModelSeconds {
                model: "vehicle-side".to_string(),
                staging_s: 700.0,
                conversion_s: 100.0,
                per_sample_s: 0.394,
            }],
            option_paths: vec![("/data/scenes/ckpts".to_string(), "dir".to_string())],
            repair: None,
        });
        (profile, plan)
    }

    #[test]
    fn the_job_spec_is_of_the_script_that_is_sent_and_holds_no_path() {
        let (profile, plan) = plan_with_facts();
        let options = SubmitOptions {
            walltime: "4:00:00".to_string(),
            gres: Some("gpu:typea:1".to_string()),
            constraint: Some("feata|featb".to_string()),
            ..SubmitOptions::default()
        };
        let preview = render_run_script(&profile, &plan, &options).expect("render");
        assert_eq!(preview.job_spec_note, "");
        let text = preview.job_spec.expect("a job spec");
        let job: serde_json::Value = serde_json::from_str(&text).unwrap();
        assert_eq!(job["script_sha256"], job_spec::sha256_hex(preview.script.as_bytes()));
        assert_eq!(job["renderer"], serde_json::json!({"name": "app", "coperceive_commit": "0a".repeat(20)}));
        let slurm = &job["slurm"];
        // One form of the limit in the script and in the spec, so a rerun writes this line.
        assert!(preview.script.contains("#SBATCH --time=04:00:00\n"), "{}", preview.script);
        assert_eq!(slurm["time"], "04:00:00");
        for (typed, written) in [("23:5:0", "23:05:00"), ("1-2:00:00", "1-02:00:00")] {
            let options = SubmitOptions { walltime: typed.to_string(), ..options.clone() };
            let preview = render_run_script(&profile, &plan, &options).expect("render");
            assert!(preview.script.contains(&format!("#SBATCH --time={written}\n")), "{typed}");
            let job: serde_json::Value = serde_json::from_str(&preview.job_spec.unwrap()).unwrap();
            assert_eq!(job["slurm"]["time"], written);
        }
        assert_eq!((&slurm["own_gres"], &slurm["own_constraint"]), (&true.into(), &true.into()));
        assert_eq!(slurm["scratch_template"], serde_json::json!(["scratch", "$USER", "$SLURM_JOB_ID"]));
        for path in ["/data", "/opt", "/home", "alice", profile.results_root.as_str()] {
            assert!(!text.contains(path), "{path} is in the job spec:\n{text}");
        }
        assert_eq!(
            preview.job_spec_path.as_deref(),
            Some(format!("{}/.slurm/{}.job.json", plan.output_dir, plan.id).as_str())
        );
        // The hash the user's confirmation sends back covers the spec too.
        let mut other = plan.clone();
        other.job_facts.as_mut().unwrap().samples = Some(1);
        let changed = render_run_script(&profile, &other, &options).expect("render");
        assert_eq!(changed.script, preview.script);
        assert_ne!(changed.preview_hash, preview.preview_hash);
    }

    #[test]
    fn a_value_the_format_has_no_place_for_gives_no_spec_one_line_and_the_same_submission() {
        type Change = fn(&mut RunPlan, &mut SubmitOptions);
        fn select(plan: &mut RunPlan, flag: &str, value: &str) {
            plan.argv.extend([flag.to_string(), value.to_string()]);
        }
        let cases: [(&str, Change); 11] = [
            ("--no-cache", |plan, _| plan.argv.push("--no-cache".into())),
            ("--config-override", |plan, _| select(plan, "--config-override", "a=1")),
            ("own --account", |_, options| options.account = Some("other".into())),
            ("own --qos", |_, options| options.qos = Some("other".into())),
            ("its own environment", |plan, _| plan.environment_from_override = true),
            ("does not record the samples", |plan, _| plan.job_facts = None),
            ("option det_json is \"/data/x.json\", a path that does not exist", |plan, _| {
                select(plan, "--option", "det_json=/data/x.json");
                let facts = plan.job_facts.as_mut().unwrap();
                facts.option_paths.push(("/data/x.json".into(), "missing".into()));
            }),
            ("option min_score is \"a@b\"", |plan, _| select(plan, "--option", "min_score=a@b")),
            ("a selected scene id is \"a@b\"", |plan, _| {
                plan.scene_ids = vec!["a@b".into()];
                select(plan, "--scene-ids", "a@b");
            }),
            ("the fault spec", |plan, _| {
                plan.perturb = "{\"agents\":{\"/a\":{\"drop\":true}},\"seed\":3}".into();
                let text = plan.perturb.clone();
                select(plan, "--perturb", &text);
            }),
            ("not a Slurm duration", |_, options| options.walltime = "UNLIMITED".into()),
        ];
        let (profile, base) = plan_with_facts();
        for (reason, change) in cases {
            let (mut plan, mut options) = (base.clone(), SubmitOptions::default());
            change(&mut plan, &mut options);
            let preview = render_run_script(&profile, &plan, &options)
                .unwrap_or_else(|error| panic!("{reason}: {error}"));
            assert_eq!((preview.job_spec, preview.job_spec_path), (None, None), "{reason}");
            let note = preview.job_spec_note;
            assert!(note.starts_with(&format!("no {}.job.json written: ", plan.id)), "{note}");
            assert!(note.contains(reason) && note.ends_with('.'), "{reason}: {note}");
            let loss = "; only a capsule of this run cannot be used to run it again. To get one, ";
            assert!(note.contains(loss), "{note}");

            let runner = builtin_saved_runner(&profile, &plan);
            let outcome =
                submit_saved_plan(&runner, &profile, &plan.id, &options, &preview.preview_hash, true)
                    .expect("submitted all the same");
            assert_eq!(outcome.job_id, "424242");
            assert_eq!(outcome.job_spec_note, Some(note));
        }
        // The profile's account and wheelhouse stay out of the spec, and the line says so.
        let mut accounted = profile.clone();
        accounted.defaults.account = Some("group-a".to_string());
        let mut plan = base.clone();
        plan.environment.wheelhouse = Some("/data/wheels".to_string());
        let preview = render_run_script(&accounted, &plan, &SubmitOptions::default()).unwrap();
        assert!(preview.script.contains("export PIP_FIND_LINKS=/data/wheels\n"));
        let text = preview.job_spec.expect("a spec");
        assert!(!text.contains("group-a") && !text.contains("wheels"), "{text}");
        let note = preview.job_spec_note;
        assert!(note.contains("leaves out --account and the wheelhouse"), "{note}");
    }

    /// Saved feature maps are in the job spec with their budget, `null` for the default one, as
    /// in the CLI's spec, and nothing else in it changes but the script's hash. Without them the
    /// spec does not name them.
    #[test]
    fn a_run_that_saves_feature_maps_has_them_and_their_budget_in_its_job_spec() {
        let (profile, base) = plan_with_facts();
        for python in ["", "/opt/envs/own/bin/python"] {
            let spec = |capture: Option<Option<u64>>| -> serde_json::Value {
                let mut plan = base.clone();
                if let Some(budget) = capture {
                    plan = with_capture(plan, budget);
                }
                if !python.is_empty() {
                    plan = with_plugin_python(plan, python);
                }
                let preview =
                    render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
                assert_eq!(preview.job_spec_note, "", "{capture:?}");
                let job: serde_json::Value =
                    serde_json::from_str(&preview.job_spec.expect("a job spec")).unwrap();
                assert_eq!(job["script_sha256"], job_spec::sha256_hex(preview.script.as_bytes()));
                job
            };
            let plain = spec(None);
            assert!(plain["flags"].get("capture").is_none(), "{plain}");
            for budget in [None, Some(67_108_864)] {
                let mut job = spec(Some(budget));
                let flags = job["flags"].as_object_mut().unwrap();
                assert_eq!(flags.remove("capture"), Some(serde_json::json!({"max_bytes": budget})));
                assert_ne!(job["script_sha256"], plain["script_sha256"]);
                job["script_sha256"] = plain["script_sha256"].clone();
                assert_eq!(job, plain);
            }
        }
    }

    /// The spec names the repair as the CLI's does: what the cluster said the method checked,
    /// sorted by name, and the options as given. Without that answer, or with a value the
    /// format cannot hold, there is no spec, and the line says which it is.
    #[test]
    fn a_run_with_a_repair_has_the_method_and_its_options_in_its_job_spec() {
        let (profile, mut base) = plan_with_facts();
        base.perturb = "{\"agents\":{\"a\":{\"drop\":true}},\"seed\":3}".into();
        base.argv.extend(["--perturb".to_string(), base.perturb.clone()]);
        let rendered = |plan: &RunPlan| {
            render_run_script(&profile, plan, &SubmitOptions::default()).expect("render")
        };
        let plain = rendered(&base).job_spec.expect("a job spec");
        assert!(!plain.contains("repair"), "{plain}");

        base.repair = Some(crate::run_plan::RepairChoice {
            name: "grid".to_string(),
            options: ["window_m=1.6", "cell_m=0.50"].map(str::to_string).to_vec(),
        });
        base.argv.extend(repair_words(base.repair.as_ref()));
        let record = |name: &str, cell: &str| {
            let options = [("window_m", "1.6"), ("cell_m", cell), ("step", "1")]
                .map(|(name, value)| (name.to_string(), value.to_string()));
            job_spec::RepairRecord {
                name: name.to_string(),
                version: "2".to_string(),
                options: options.into_iter().collect(),
            }
        };
        base.job_facts.as_mut().unwrap().repair = Some(record("grid", "0.5"));
        let preview = rendered(&base);
        assert_eq!(preview.job_spec_note, "");
        let mut job: serde_json::Value = serde_json::from_str(&preview.job_spec.unwrap()).unwrap();
        assert_eq!(
            job.as_object_mut().unwrap().remove("repair"),
            Some(serde_json::json!({
                "name": "grid", "version": "2",
                "options": [{"name": "cell_m", "value": "0.5"}, {"name": "step", "value": "1"},
                            {"name": "window_m", "value": "1.6"}],
                "given": [{"name": "window_m", "value": "1.6"}, {"name": "cell_m", "value": "0.50"}],
            }))
        );
        let mut before: serde_json::Value = serde_json::from_str(&plain).unwrap();
        before["script_sha256"] = job["script_sha256"].clone();
        assert_eq!(job, before, "nothing else in the spec changes");

        for (found, reason) in [
            (None, "the plan does not record the version and the checked options of \"grid\""),
            (Some(record("other", "0.5")), "does not record the version"),
            (Some(record("grid", "/data/cells")), "repair option cell_m is \"/data/cells\""),
        ] {
            let mut plan = base.clone();
            plan.job_facts.as_mut().unwrap().repair = found;
            let preview = rendered(&plan);
            assert_eq!(preview.job_spec, None, "{reason}");
            let note = preview.job_spec_note;
            assert!(note.contains(reason), "{note}");
            // The exporter refuses this run, so the line does not promise a capsule without a job.
            let loss = format!("; no capsule of this run can be written: a capsule takes the \
                                repair from {}.job.json. To get one, ", plan.id);
            assert!(note.contains(&loss) && !note.contains("only a capsule"), "{note}");
        }
    }

    /// A run of registered code: the clone folder is a binding, the package, the compiled
    /// modules and the config overrides are texts, and only an interpreter that is passed is a
    /// binding. Without one the run line ends with `--no-recorded-python`, which the spec says
    /// by the clone folder alone, as the CLI's does.
    #[test]
    fn a_run_of_registered_code_has_a_spec_with_or_without_its_own_interpreter() {
        let (profile, mut base) = plan_with_facts();
        let commit = "0123456789abcdef0123456789abcdef01234567";
        let folder =
            format!("/data/runs/coperceive-models/github.com/example-lab/example-model/{commit}");
        base.code = serde_json::from_value(serde_json::json!({
            "url": "https://github.com/example-lab/example-model.git", "commit": commit,
            "package": "example_pkg", "folder": folder, "build": true,
            "interpreter": "manifest", "listed": true,
        }))
        .expect("the plan's code");
        let overrides = r#"config_overrides=[{"path":["name"],"value":"-x it's $HOME"}]"#;
        let code_dir = format!("code_dir={folder}");
        for option in [code_dir.as_str(), "code_package=example_pkg", "code_build=true", overrides] {
            base.argv.extend(["--option".to_string(), option.to_string()]);
        }
        let facts = base.job_facts.as_mut().unwrap();
        facts.option_paths.push((folder, "dir".to_string()));
        for python in ["", "/opt/envs/own/bin/python3.9"] {
            let mut plan = base.clone();
            plan.plugin_python = python.to_string();
            if python.is_empty() {
                plan.argv.push("--no-recorded-python".to_string());
            } else {
                plan.argv.extend(["--plugin-python", python].map(String::from));
            }
            let preview =
                render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
            assert_eq!(preview.job_spec_note, "", "{python}");
            let text = preview.job_spec.expect("a spec");
            assert!(!text.contains("/data") && !text.contains("/opt"), "{text}");
            assert!(!text.contains("recorded-python") && !text.contains(commit), "{text}");
            let job: serde_json::Value = serde_json::from_str(&text).unwrap();
            assert_eq!(
                job["options"].as_array().unwrap()[1..],
                [
                    serde_json::json!({"name": "code_dir", "value": {"binding": "option-code_dir"}}),
                    serde_json::json!({"name": "code_package", "value": "example_pkg"}),
                    serde_json::json!({"name": "code_build", "value": "true"}),
                    serde_json::json!({
                        "name": "config_overrides", "value": overrides.split_once('=').unwrap().1
                    }),
                ]
            );
            let rows = job["bindings"].as_array().unwrap();
            let row = |name: &str| rows.iter().find(|row| row["name"] == name);
            assert_eq!(row("option-code_dir").expect("the clone folder")["kind"], "dir");
            let given = row("plugin_python").map(|row| row["file_name"].clone());
            assert_eq!(given, (!python.is_empty()).then(|| "python3.9".into()), "{python}");
        }
    }

    /// An option value that is spelled as a path is a binding of the kind the cluster reported
    /// for it when the plan was saved, and its path is not kept.
    #[test]
    fn an_option_that_names_a_path_is_a_binding_of_the_kind_the_cluster_gave() {
        let (profile, mut plan) = plan_with_facts();
        for (path, kind) in [("~/my \"model\" $x", "dir"), ("/data/b/boxes.json", "file")] {
            let name = if kind == "dir" { "nusc_root" } else { "det_json" };
            plan.argv.extend(["--option".to_string(), format!("{name}={path}")]);
            let facts = plan.job_facts.as_mut().unwrap();
            facts.option_paths.push((path.to_string(), kind.to_string()));
        }
        let preview = render_run_script(&profile, &plan, &SubmitOptions::default()).expect("render");
        let text = preview.job_spec.unwrap_or_else(|| panic!("{}", preview.job_spec_note));
        assert!(!text.contains("my ") && !text.contains("/data"), "{text}");
        let job: serde_json::Value = serde_json::from_str(&text).unwrap();
        assert_eq!(job["options"][1]["value"], serde_json::json!({"binding": "option-nusc_root"}));
        let rows = job["bindings"].as_array().unwrap();
        let row = |name: &str| rows.iter().find(|row| row["name"] == name).unwrap();
        assert_eq!((&row("option-nusc_root")["kind"], &row("option-nusc_root")["file_name"]),
                   (&"dir".into(), &serde_json::Value::Null));
        assert_eq!((&row("option-det_json")["kind"], &row("option-det_json")["file_name"]),
                   (&"file".into(), &"boxes.json".into()));
    }

    #[test]
    fn the_spec_is_written_in_the_log_folder_step_and_taken_back_when_the_job_is_refused() {
        let (profile, plan) = plan_with_facts();
        let options = SubmitOptions::default();
        let preview = render_run_script(&profile, &plan, &options).expect("render");
        let submit = |answer: &str, refused: bool| {
            let runner = builtin_saved_runner(&profile, &plan);
            let response = |needle: &str, success: bool, stdout: &str| {
                let result = CommandResult { success, stdout: stdout.into(), stderr: "no such partition".into() };
                runner.responses.lock().unwrap().insert(0, (needle.to_string(), result));
            };
            response("coperceive-submit:job-spec\n", true, answer);
            if refused {
                response("sbatch --parsable", false, "");
            }
            let calls = runner.calls();
            let outcome =
                submit_saved_plan(&runner, &profile, &plan.id, &options, &preview.preview_hash, true);
            let calls = calls.lock().unwrap().clone();
            (outcome, calls)
        };

        let (outcome, calls) = submit("Welcome\nJOB_SPEC=ok\n", false);
        assert_eq!(outcome.expect("submitted").job_spec_note, None);
        let steps: Vec<_> = calls.iter().filter(|(cmd, _)| cmd.contains("coperceive-submit:")).collect();
        assert_eq!(steps.len(), 1, "one step before the submission, as before: {calls:?}");
        assert!(steps[0].0.contains("coperceive-submit:logs-dir"));
        let sent: serde_json::Value = serde_json::from_str(steps[0].1.as_deref().unwrap()).unwrap();
        assert_eq!(sent["text"].as_str(), preview.job_spec.as_deref());
        assert_eq!(sent["scenes"], "/data/scenes/val");
        assert_eq!(sent["raw"], "/data/scenes/raw");
        assert_eq!(sent["out"].as_str(), Some(plan.output_dir.as_str()));
        let batch = calls.iter().find(|(cmd, _)| cmd.contains("sbatch")).unwrap();
        assert_eq!(batch.1.as_deref(), Some(preview.script.as_str()));

        let (outcome, _) = submit("JOB_SPEC_NOTE=OSError: disk full\n", false);
        let note = outcome.expect("submitted all the same").job_spec_note.expect("a note");
        assert!(note.contains("(OSError: disk full)"), "{note}");

        let (outcome, calls) = submit("JOB_SPEC=ok\n", true);
        assert!(outcome.unwrap_err().contains("no such partition"));
        let last = &calls.last().unwrap().0;
        assert!(last.contains("coperceive-submit:job-spec-undo"), "{last}");
        let step = calls.iter().find(|(cmd, _)| cmd.contains("coperceive-submit:job-spec\n")).unwrap();
        let sent: serde_json::Value = serde_json::from_str(step.1.as_deref().unwrap()).unwrap();
        let id = shell_quote(sent["step"].as_str().unwrap());
        assert!(step.0.contains(&id) && last.ends_with(&id), "one id in all three: {last}");
    }

    /// A runner that gives no answer for a command that holds one of `silent`, as when the
    /// connection drops: the command may have run on the cluster all the same.
    struct Dropped {
        inner: FakeRunner,
        silent: Vec<&'static str>,
    }

    impl RemoteRunner for Dropped {
        fn run(&self, cmd: &str, limit: Duration, stdin: Option<&str>) -> Result<CommandResult, String> {
            let answer = self.inner.run(cmd, limit, stdin);
            if self.silent.iter().any(|needle| cmd.contains(needle)) {
                return Err("The connection was closed.".to_string());
            }
            answer
        }
    }

    #[test]
    fn a_step_without_an_answer_takes_the_spec_back_and_says_when_it_could_not() {
        let (profile, plan) = plan_with_facts();
        let options = SubmitOptions::default();
        let hash = render_run_script(&profile, &plan, &options).expect("render").preview_hash;
        let (step, undo) = ("coperceive-submit:job-spec\n", "coperceive-submit:job-spec-undo\n");
        for silent in [vec![step], vec![step, undo]] {
            let confirmed = silent.len() == 1;
            let runner = Dropped { inner: builtin_saved_runner(&profile, &plan), silent };
            let error = submit_saved_plan(&runner, &profile, &plan.id, &options, &hash, true)
                .expect_err("nothing is submitted without the step's answer");
            assert!(error.contains("The connection was closed. Nothing was submitted."), "{error}");
            assert_eq!(error.contains("make no capsule of its run"), !confirmed, "{error}");
            let calls = runner.inner.calls.lock().unwrap();
            assert!(calls.last().unwrap().0.contains(undo), "the undo is sent: {calls:?}");
            assert!(!calls.iter().any(|(cmd, _)| cmd.contains("sbatch")), "{calls:?}");
        }
    }

    #[test]
    fn a_lost_sbatch_answer_says_the_job_may_be_submitted_and_names_it() {
        /// The time limit passes while sbatch runs.
        struct Late(FakeRunner);
        impl RemoteRunner for Late {
            fn run(&self, cmd: &str, limit: Duration, stdin: Option<&str>) -> Result<CommandResult, String> {
                let answer = self.0.run(cmd, limit, stdin);
                if cmd.contains("sbatch --parsable") {
                    return Err(crate::ssh::no_answer_within(limit));
                }
                answer
            }
        }
        let (profile, plan) = plan_with_facts();
        let options = SubmitOptions::default();
        let hash = render_run_script(&profile, &plan, &options).expect("render").preview_hash;
        let runner = Late(builtin_saved_runner(&profile, &plan));
        let error = submit_saved_plan(&runner, &profile, &plan.id, &options, &hash, true)
            .expect_err("no job id");
        assert_eq!(
            error,
            format!(
                "The cluster did not answer within 30 seconds, so the job may or may not have been \
                 submitted. Choose Cancel if this confirmation is still open, wait a minute, then \
                 open it again: it names job {} if that job is queued or running.",
                safe_job_name(&plan.id)
            )
        );
        let calls = runner.0.calls.lock().unwrap();
        assert!(calls.last().unwrap().0.contains("sbatch --parsable"), "nothing is undone: {calls:?}");

        // A failure that is no time limit keeps its own words.
        let runner = Dropped {
            inner: builtin_saved_runner(&profile, &plan),
            silent: vec!["sbatch --parsable"],
        };
        let error = submit_saved_plan(&runner, &profile, &plan.id, &options, &hash, true)
            .expect_err("not submitted");
        assert_eq!(error, "Could not submit the job: The connection was closed.");
    }
}
