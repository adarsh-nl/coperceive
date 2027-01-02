// SPDX-License-Identifier: Apache-2.0
//! "New evaluation" run plan: build, check and save a run plan for one server
//! profile — **without submitting anything**.
//!
//! A plan is a pipeline (a script plus a typed argument schema) resolved against
//! a saved server profile: a typed argv (values are always separate argv
//! elements, never one shell string), the resolved environment, a checkpoint and
//! test split with their sha256 (read read-only over SSH), light login-node
//! checks, and a rendered Slurm contract-check script for a few frames. The plan
//! is saved under the profile's `results_root` as `plans/<id>.json` (atomic,
//! 0600). Nothing is submitted here: job submission is the next step, after the
//! user sees the script.

use std::collections::BTreeMap;
use std::time::Duration;

use serde::{Deserialize, Serialize};

use crate::detect::{
    coperceive_answer, coperceive_version_script, first_error_line, names_to_hide,
    says_no_coperceive, ssh_error_line, CoperceiveAnswer,
};
use crate::hpc::{
    ArgumentKind, ArgumentRole, EnvironmentKind, EnvironmentSetup, PipelineSpec, ServerProfile,
    coperceive_argv, is_under, normalise_path, validate_scratch_template,
};
use crate::job_spec::{is_commit, JobFacts, ModelSeconds, RepairRecord};
use crate::model_code_plan::{
    code_run, push_interpreter, with_code, CheckedCode, CodeChoice, CodeRun, PlanCode,
};
use crate::scratch_check::{plan_folders_script, scratch_plan_check};
use crate::server_profiles::ServerEntry;
use crate::slurm_adapter::RemoteRunner;
use crate::ssh::{no_answer_within, shell_quote};

pub const RUN_PLAN_SCHEMA: &str = "coperceive-run-plan-1";
/// The AP protocol used when a plan does not name one: the evaluator's default
/// (per-frame ranking, connected-union ground truth within 70 m).
pub const DEFAULT_EVAL_PROTOCOL: &str = "default";
pub const EVAL_PROTOCOLS: [&str; 2] = ["default", "legacy"];

fn default_eval_protocol() -> String {
    DEFAULT_EVAL_PROTOCOL.to_string()
}
pub const PIPELINE_SPEC_FILE: &str = "coperceive-pipeline.json";
pub const CONTRACT_CHECK_FRAMES: u32 = 3;

const READ_TIMEOUT: Duration = Duration::from_secs(8);
const ENVIRONMENT_TIMEOUT: Duration = Duration::from_secs(8);
const CHECK_TIMEOUT: Duration = Duration::from_secs(10);
/// The split's listing walks every file of a scenes tree (on NFS or Lustre for a real
/// dataset), so it gets its own, longer bound than a single-path check.
const LISTING_TIMEOUT: Duration = Duration::from_secs(120);
const WRITE_TIMEOUT: Duration = Duration::from_secs(10);

/// One pipeline offered in the "New evaluation" panel.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PipelineEntry {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub description: String,
    /// `builtin` (installed model plugin) or `custom` (user registration).
    pub source: String,
    pub spec: PipelineSpec,
    /// Absolute path of the `coperceive-pipeline.json` that was read (custom).
    #[serde(default)]
    pub registration_path: Option<String>,
    /// Manifest path of an installed plugin (builtin).
    #[serde(default)]
    pub plugin_manifest: Option<String>,
    /// What `coperceive model list --json` reported for an installed plugin.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub builtin: Option<BuiltinPlugin>,
}

/// One model of an installed plugin, as its manifest declares it.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct BuiltinModel {
    /// `resources.gpu` of the manifest.
    #[serde(default)]
    pub gpu: bool,
    /// The `--option` keys the model takes (`options:` of the manifest).
    #[serde(default)]
    pub options: Vec<String>,
    /// The option that names the model's checkpoint file: `Some(None)` when the manifest
    /// declares none, None from an older listing, which does not say.
    #[serde(default, skip_serializing_if = "Option::is_none", deserialize_with = "stated")]
    pub checkpoint_option: Option<Option<String>>,
    /// `resources.cpus` and `resources.memory_gb`: `plan_sbatch` writes them as
    /// `--cpus-per-task` and `--mem`. None from a listing that does not carry them.
    #[serde(default)]
    pub cpus: Option<u32>,
    #[serde(default)]
    pub memory_gb: Option<u32>,
    /// `outputs.transient_artifacts`: artefacts that stay in the job's scratch.
    #[serde(default)]
    pub transient_artifacts: Vec<String>,
    /// The models its `depends_on` entries name (run first, in the same job).
    #[serde(default)]
    pub depends_on: Vec<String>,
    /// `resources.slurm_constraint`: `plan_sbatch` writes it as `#SBATCH --constraint`
    /// (Griffin pins the A40). None from a listing that does not carry it.
    #[serde(default)]
    pub slurm_constraint: Option<String>,
    /// `resources.seconds_per_sample`, `staging_seconds` and `conversion_seconds`:
    /// `plan_sbatch`'s `--time` estimate (`time_limit`). None from an older listing.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub seconds_per_sample: Option<serde_json::Number>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub staging_seconds: Option<serde_json::Number>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub conversion_seconds: Option<serde_json::Number>,
    /// True when the manifest's `inputs.raw` is non-empty. None from a listing that does
    /// not carry it (older coperceive): the raw root stays required.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub raw_inputs: Option<bool>,
    /// The listing's `zoo` block: what the model is, for the experiment builder's model
    /// list (statements, not checks). None for a model without one, from an older listing,
    /// or with a block this app cannot read, so that such a block never stops the list.
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "zoo_or_none"
    )]
    pub zoo: Option<ZooFacts>,
}

/// A key that is in the listing, also when its value is null.
fn stated<'de, D: serde::Deserializer<'de>>(given: D) -> Result<Option<Option<String>>, D::Error> {
    Option::deserialize(given).map(Some)
}

/// A `zoo` block as [`ZooFacts`], or None when it is not one (a key of another type, a
/// value that is not an object): the rest of the model list is still read.
fn zoo_or_none<'de, D>(deserializer: D) -> Result<Option<ZooFacts>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let block = Option::<serde_json::Value>::deserialize(deserializer)?;
    Ok(block.and_then(|block| ZooFacts::deserialize(block).ok()))
}

/// The facts of a model's `zoo` block in `coperceive model list --json` that the
/// experiment builder lists models by; the block's other keys are not read here. A key
/// that is missing reads as empty; a block without a dataset or a title is not offered by
/// the builder.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct ZooFacts {
    #[serde(default)]
    pub title: String,
    /// The built-in dataset adapter the checkpoint was trained on, as scenes are indexed.
    #[serde(default)]
    pub dataset: String,
    #[serde(default)]
    pub fusion: String,
    #[serde(default)]
    pub method: String,
    #[serde(default)]
    pub modalities: Vec<String>,
}

/// What a built-in model's manifest asks of the job, recorded in the plan from the
/// cluster's `coperceive model list --json` so the submitted script can write it as
/// `plan_sbatch` does (coperceive/models/slurm.py).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct ModelResources {
    /// `resources.gpu`: the job must request a GPU.
    pub gpu: bool,
    /// `--cpus-per-task` when neither the profile nor the user sets it.
    #[serde(default)]
    pub cpus: Option<u32>,
    /// `--mem=<n>G` when neither the profile nor the user sets it.
    #[serde(default)]
    pub memory_gb: Option<u32>,
    /// `<model>/<artifact>` of the run's model closure whose artefacts are transient: the
    /// work copy home excludes them first, as `work_copy_filter` does.
    #[serde(default)]
    pub transient_artifacts: Vec<String>,
    /// The model's `resources.slurm_constraint`, written as `#SBATCH --constraint="..."`
    /// whatever GPU type discovery found, as `plan_sbatch` does.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub constraint: Option<String>,
}

/// The interpreter that runs a built-in plan's `coperceive model run`, read on the
/// cluster when the plan is checked and saved (a read-only check). The job loads its
/// `python/<version>` module right after `module purge` and records `environment.json`
/// with it, as `plan_sbatch` does for `--slurm-python` (coperceive/models/slurm.py).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct RunInterpreter {
    /// The interpreter, or None when it cannot be known before the job runs.
    #[serde(default)]
    pub python: Option<String>,
    /// How it was found: `command` (`<python> -m coperceive`), `beside` (the `python`
    /// beside a `<dir>/coperceive` console script), `shebang` (the interpreter that
    /// script's shebang names), `profile` (a bare `coperceive` on a conda or venv
    /// profile) or `unknown`.
    pub source: String,
    /// The program the profile runs (`<python>` or the console script).
    #[serde(default)]
    pub program: String,
    /// `python/<version>` from the interpreter's `pyvenv.cfg` (`interpreter_module`).
    #[serde(default)]
    pub module: Option<String>,
    /// The parent of the coperceive package this interpreter imports, read on the cluster
    /// with `python -c 'import coperceive'`: the job exports it as PYTHONPATH, as
    /// `plan_sbatch` exports the root of the coperceive that emitted the job.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub package_root: Option<String>,
}

/// The `--work` of a built-in run: the job's own scratch, as the CLI's
/// `--work "$SCRATCH/work"`. The job script expands it; only the work directory's logs
/// and artefacts are copied into `<output_dir>/work` afterwards.
pub const WORK_IN_SCRATCH: &str = "$SCRATCH_DIR/work";

/// One installed plugin of `coperceive model list --json` (coperceive/models/commands.py).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct BuiltinPlugin {
    pub name: String,
    /// The manifest file, resolved on the cluster; None when it could not be read.
    #[serde(default)]
    pub manifest: Option<String>,
    #[serde(default)]
    pub error: Option<String>,
    /// `environment.modules` of the manifest (the CUDA modules for Griffin).
    #[serde(default)]
    pub modules: Vec<String>,
    #[serde(default)]
    pub models: BTreeMap<String, BuiltinModel>,
}

/// The user's inputs for one plan. All values are the user's choices.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RunPlanRequest {
    pub profile_id: String,
    pub pipeline: PipelineSpec,
    #[serde(default)]
    pub pipeline_source: String,
    #[serde(default)]
    pub registration_path: Option<String>,
    #[serde(default)]
    pub plugin_manifest: Option<String>,
    #[serde(default)]
    pub values: BTreeMap<String, serde_json::Value>,
    #[serde(default)]
    pub checkpoint: String,
    #[serde(default)]
    pub split: String,
    /// Built-in model key from the plugin manifest (e.g. `vehicle-side`).
    #[serde(default)]
    pub model: String,
    /// Raw release/media roots for a model with raw inputs.
    #[serde(default)]
    pub raw_root: String,
    #[serde(default)]
    pub media_root: String,
    /// A built-in model parameter the plan records as a path (Griffin's `ckpt_root`).
    #[serde(default)]
    pub ckpt_root: String,
    /// The AP protocol the run is made for: `default` or `legacy`.
    #[serde(default = "default_eval_protocol")]
    pub eval_protocol: String,
    /// The built-in evaluation preset the scoring step names (`eval run --preset <id>`), as
    /// the CLI's `model run --evaluate --eval-preset <id>` job does. Empty, or absent from
    /// an older client: the run is scored under the AP protocol alone.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub eval_preset: String,
    /// The plugin's interpreter for a built-in model (`--plugin-python`): a full path on
    /// the cluster, or empty for the manifest's `environment`. New evaluation fills it
    /// from the server's default (Settings → Model runs) and the user may change it.
    #[serde(default)]
    pub plugin_python: String,
    #[serde(default)]
    pub environment_override: Option<EnvironmentSetup>,
    /// New evaluation's "Score the run after it finishes" (built-in models): the job
    /// runs `coperceive eval run` on the run after the model, as the CLI's
    /// `model run --evaluate --slurm` job does. Absent (an older client) = off.
    #[serde(default)]
    pub evaluate: bool,
    /// The scenes of the scenes folder the run covers (`model run --scene-ids`), in the
    /// order given. Empty: every scene of the folder, as before.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub scene_ids: Vec<String>,
    /// The fault spec as `model run --perturb` text, exactly as coperceive wrote it (a
    /// capsule's `job.perturbation`). Empty: no fault. The app never writes this text.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub perturb: String,
    /// The method that corrects the faulted poses (`model run --repair`); needs `perturb`.
    /// None: no repair.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub repair: Option<RepairChoice>,
    /// Write `--protocol` on the run line for the default protocol too, as the job of an
    /// experiment that names its protocol does (`coperceive experiment plan`).
    #[serde(default, skip_serializing_if = "is_false")]
    pub record_protocol: bool,
    /// New evaluation's "Save feature maps" (built-in models): `--capture-features` on the
    /// run line, as the CLI's `model run --capture-features --slurm` job writes it. Absent
    /// (an older client) = off.
    #[serde(default)]
    pub capture_features: bool,
    /// Its byte budget, `--capture-max-bytes`; absent = the CLI's default budget.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub capture_max_bytes: Option<u64>,
    /// The `--option` names in the order the run line passes them, as a capsule's job gave
    /// them (`model run` keeps its options in the order given). Empty: the app's own order.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub option_order: Vec<String>,
    /// The registered model codebase the run imports ("Bring your own model").
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub code: Option<CodeChoice>,
    /// Never take the interpreter recorded beside the clone (`--no-recorded-python`): a
    /// capsule's job names its interpreter or had none.
    #[serde(default, skip_serializing_if = "is_false")]
    pub no_recorded_python: bool,
    /// What an experiment's config overrides were checked with, for a run of registered code:
    /// the plan is refused when its own folder or interpreter differs.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub checked_code: Option<CheckedCode>,
}

fn is_false(value: &bool) -> bool {
    !*value
}

/// A repair method and its options, as a request names them and a plan records them.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct RepairChoice {
    pub name: String,
    /// The method's options, each `K=V` as `--repair-option` takes it, in the order given.
    #[serde(default)]
    pub options: Vec<String>,
}

/// A path recorded in the plan, with the sha256 read over SSH when it is a file.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct PlanArtifact {
    pub path: String,
    #[serde(default)]
    pub sha256: Option<String>,
    /// `file`, `folder` or `missing`.
    #[serde(default)]
    pub kind: String,
    /// Real path reported by the cluster, so symlink escapes are visible.
    #[serde(default)]
    pub real_path: Option<String>,
    /// A folder has no single sha256: the sha256 of its listing (the relative path and
    /// byte size of every regular file, sorted), computed by the same read-only check.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub listing_sha256: Option<String>,
    /// How many regular files that listing holds.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub file_count: Option<u64>,
}

impl PlanArtifact {
    /// A file with its sha256, or a non-empty folder with its listing fingerprint.
    pub fn is_fingerprinted(&self) -> bool {
        self.sha256.is_some()
            || (self.kind == "folder"
                && self.listing_sha256.is_some()
                && self.file_count.unwrap_or(0) > 0)
    }
}

/// One light login-node check. Failures are plain language and never abort the
/// flow; they just make the plan unsaveable until the user fixes them.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct PlanCheck {
    pub name: String,
    pub label: String,
    pub ok: bool,
    /// The login node could not look, so the check neither passed nor failed. `ok` is then
    /// true, because it does not stop the plan; the page says "Not checked".
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub not_checked: bool,
    #[serde(default)]
    pub detail: String,
    #[serde(default)]
    pub hint: Option<String>,
    #[serde(default)]
    pub duration_ms: u64,
}

/// Which pipeline a plan runs, without any cluster value or secret.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, Default)]
pub struct PlanPipelineRef {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub version: String,
    /// `builtin` or `custom`.
    pub source: String,
}

/// The saved run plan. Contains no credentials and no cluster defaults that were
/// not chosen by the user.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize, Default)]
pub struct RunPlan {
    pub schema: String,
    pub id: String,
    pub created_unix: u64,
    pub profile_id: String,
    pub profile_name: String,
    pub pipeline: PlanPipelineRef,
    pub argv: Vec<String>,
    pub environment: EnvironmentSetup,
    #[serde(default)]
    pub environment_from_override: bool,
    #[serde(default)]
    pub environment_note: String,
    #[serde(default)]
    pub checkpoint: PlanArtifact,
    #[serde(default)]
    pub split: PlanArtifact,
    /// Built-in model key and raw/media roots the plan runs with.
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub raw_root: PlanArtifact,
    #[serde(default)]
    pub media_root: PlanArtifact,
    /// The model's `ckpt_root` parameter: the released checkpoints root the plan runs
    /// with. Empty for a custom pipeline, a model that declares no such option, and on
    /// plans saved before it existed.
    #[serde(default)]
    pub ckpt_root: PlanArtifact,
    /// The `--option` keys the model's manifest declared when the plan was saved, so a
    /// submission can check a required parameter without asking the cluster again. Empty
    /// for a custom pipeline and on plans saved before this field existed.
    #[serde(default)]
    pub model_options: Vec<String>,
    /// The AP protocol the run was made for (`default` or `legacy`), recorded so a later
    /// `coperceive eval run` uses it. A plan saved before this field is `default`.
    #[serde(default = "default_eval_protocol")]
    pub eval_protocol: String,
    /// The evaluation preset the job's scoring step passes as `--preset`. Empty when the
    /// run is scored without one, and on plans saved before this field existed; an empty
    /// one is not written, so such a plan is saved as before.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub eval_preset: String,
    /// Score the run in the same job after the model (`eval run`, exit 5 when the model
    /// completed but scoring failed). Built-in models only; false on older plans.
    #[serde(default)]
    pub evaluate: bool,
    /// The scenes the run covers (`--scene-ids`), empty for every scene of the folder;
    /// the scoring step scores exactly these. Not written when empty, as on older plans.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub scene_ids: Vec<String>,
    /// The `--perturb` text of the run line, as given; empty for no fault.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub perturb: String,
    /// The repair of the run line (`--repair`, `--repair-option`). Not written when None,
    /// as on older plans.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub repair: Option<RepairChoice>,
    /// The run line and the scoring step name the default protocol too.
    #[serde(default, skip_serializing_if = "is_false")]
    pub record_protocol: bool,
    /// The plugin's interpreter the run line passes as `--plugin-python`, exactly as
    /// given; empty when the manifest's `environment` decides (and on older plans).
    #[serde(default)]
    pub plugin_python: String,
    /// The run saves feature maps (`--capture-features`), with `capture_max_bytes` as its
    /// `--capture-max-bytes`. Off and absent are not written, so a plan without capture is
    /// saved as before.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub capture_features: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub capture_max_bytes: Option<u64>,
    /// The clone folder the model's code is imported from, and what was found beside it when
    /// the plan was made. None (and not written) for a run of the plugin's own code.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub code: Option<PlanCode>,
    /// Work directory (inside the run output) and the staging seconds the job
    /// measured. Empty/None on plans saved before these fields existed.
    #[serde(default)]
    pub work_dir: String,
    #[serde(default)]
    pub staging_seconds: Option<f64>,
    /// Where a later submission would write the run (`results_root/runs/<id>`).
    pub output_dir: String,
    /// Scratch directory the contract-check job uses (profile template, expanded
    /// by the job at run time).
    pub scratch_dir: String,
    /// GPU default for a model evaluation on the chosen partition, or None for a
    /// CPU-only partition. The user can override it at submit time, but not clear it for
    /// a model whose manifest needs a GPU.
    #[serde(default)]
    pub gres: Option<String>,
    /// A built-in model's manifest resources (None for a custom pipeline).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model_resources: Option<ModelResources>,
    /// A built-in model's interpreter and its module (None for a custom pipeline or a
    /// container, and on plans saved before it was recorded).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub run_interpreter: Option<RunInterpreter>,
    /// A built-in run's `--time` as `plan_sbatch` estimates it (`time_limit` over the
    /// manifest's resources and the scenes' samples): the form's default walltime.
    #[serde(default)]
    pub time_estimate: Option<String>,
    /// What a built-in run's job spec records of that estimate, and the commit of the
    /// coperceive it runs (`crate::job_spec`). None on plans saved before it existed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub job_facts: Option<JobFacts>,
    /// The profile partition's time limit as discovery found it; a longer walltime is
    /// refused before the preview. None when none was discovered.
    #[serde(default)]
    pub partition_max_time: Option<String>,
    /// A built-in run's Slurm log folder: `<cluster HOME>/logs`, the default of
    /// `coperceive model run --slurm --slurm-logs` (coperceive/models/commands.py). The job
    /// writes `<logs>/%x-%j.{out,err}` there; None for a custom pipeline (results_root).
    #[serde(default)]
    pub logs_dir: Option<String>,
    pub checks: Vec<PlanCheck>,
    pub contract_check_script: String,
    /// Always true in this step: the app never submits from a plan.
    pub nothing_submitted: bool,
    #[serde(default)]
    pub saved_path: Option<String>,
}

impl RunPlan {
    /// Every check passed, so the plan may be saved and later submitted.
    pub fn is_saveable(&self) -> bool {
        self.checks.iter().all(|check| check.ok)
            && (self.checkpoint.path.is_empty() || self.checkpoint.sha256.is_some())
            && (self.split.path.is_empty() || self.split.is_fingerprinted())
    }
}

// ---------------------------------------------------------------------------
// Pure validation and building blocks
// ---------------------------------------------------------------------------

fn check(name: &str, label: &str, ok: bool, detail: impl Into<String>) -> PlanCheck {
    PlanCheck {
        name: name.to_string(),
        label: label.to_string(),
        ok,
        not_checked: false,
        detail: detail.into(),
        hint: None,
        duration_ms: 0,
    }
}

fn with_hint(mut check: PlanCheck, hint: impl Into<String>) -> PlanCheck {
    check.hint = Some(hint.into());
    check
}

/// The environment a plan runs with: a per-pipeline/per-plan override wins, else
/// the server profile's environment.
pub fn resolve_environment(
    profile: &ServerProfile,
    pipeline: &PipelineSpec,
    override_setup: Option<&EnvironmentSetup>,
) -> (EnvironmentSetup, bool, String) {
    if let Some(setup) = override_setup {
        return (
            setup.clone(),
            true,
            "Environment overridden for this plan. Change it in the plan form.".to_string(),
        );
    }
    if pipeline.environment.kind != EnvironmentKind::None {
        return (
            pipeline.environment.clone(),
            true,
            "Environment from the chart's pipeline registration, not the server profile."
                .to_string(),
        );
    }
    (
        profile.environment.clone(),
        false,
        "Environment from the server profile.".to_string(),
    )
}

/// Normalised profile roots (data + code), using the shared containment helpers
/// from `crate::hpc` (the same normalisation #45 introduced for server profiles).
fn normalised_roots(profile: &ServerProfile) -> Result<Vec<String>, String> {
    profile
        .data_roots
        .iter()
        .chain(profile.code_roots.iter())
        .filter(|root| !root.trim().is_empty())
        .map(|root| normalise_path(root, "profile root"))
        .collect()
}

/// Checks that a user-picked path is inside the profile's data or code roots.
/// This is the local (cheap) half; the real path check over SSH catches symlink
/// escapes.
pub fn validate_path_in_roots(
    profile: &ServerProfile,
    path: &str,
    what: &str,
) -> Result<(), String> {
    if path.trim().is_empty() {
        return Err(format!("Choose a {what} path."));
    }
    if path.chars().any(|c| c.is_control()) {
        return Err(format!("The {what} path contains a control character."));
    }
    if path.split('/').any(|part| part == "..") {
        return Err(format!(
            "The {what} path may not contain '..'. Paths must stay inside the server profile's \
             data and code folders."
        ));
    }
    if !path.starts_with('/') && !path.starts_with('~') {
        return Err(format!(
            "The {what} path must be an absolute path on the cluster (it may start with ~)."
        ));
    }
    let mut roots: Vec<String> = profile.data_roots.clone();
    roots.extend(profile.code_roots.iter().cloned());
    if path.starts_with('~') {
        // The remote check resolves ~ and verifies containment against the roots.
        return Ok(());
    }
    let normalised = normalise_path(path, &format!("{what} path"))
        .map_err(|error| format!("The {what} path {path:?} is not usable: {error}"))?;
    let allowed = normalised_roots(profile)?;
    if !allowed.iter().any(|root| is_under(&normalised, root)) {
        return Err(format!(
            "The {what} path {path:?} is outside this server's data and code folders. Pick a path \
             under {roots:?}."
        ));
    }
    Ok(())
}

/// The profile as the checks of a checkpoint's own path read it: besides the data and code
/// folders, a checkpoint may lie where the app packages a training's checkpoints
/// (`<results folder>/training-packages`). No other path of a run may.
fn checkpoint_folders(profile: &ServerProfile) -> ServerProfile {
    let mut wider = profile.clone();
    wider
        .data_roots
        .extend(crate::training_package::packages_folder(profile));
    wider
}

/// Why a checkpoint is refused whose real path is outside [`checkpoint_folders`]. Those are
/// compared as the profile writes them, so a results folder that is itself reached through a
/// link refuses the app's own packages; the message then says how to use one.
fn checkpoint_elsewhere(profile: &ServerProfile, path: &str, real_path: &str) -> String {
    let start = format!(
        "The checkpoint resolves to {real_path}, which is outside this server's data and code \
         folders"
    );
    match crate::training_package::packages_folder(profile) {
        Ok(folder) if is_under(path, &folder) => format!(
            "{start} and outside {folder}, where the app packages the checkpoints of trainings. \
             If the results folder is reached through a link, give it by its real path in the \
             server's settings, then choose the checkpoint by its real path here."
        ),
        _ => format!("{start}. Pick a checkpoint inside them."),
    }
}

/// Coerces one typed argument value exactly like the pipeline schema says.
pub fn coerce_value(
    name: &str,
    kind: ArgumentKind,
    choices: &[String],
    value: &serde_json::Value,
) -> Result<serde_json::Value, String> {
    match kind {
        ArgumentKind::Str | ArgumentKind::Path => match value {
            serde_json::Value::String(text) if !text.is_empty() => Ok(value.clone()),
            serde_json::Value::String(_) => Err(format!("Argument {name:?} must not be empty.")),
            _ => Err(format!("Argument {name:?} must be text.")),
        },
        ArgumentKind::Int => match value {
            serde_json::Value::Number(number) if number.is_i64() || number.is_u64() => {
                Ok(value.clone())
            }
            _ => Err(format!("Argument {name:?} must be a whole number.")),
        },
        ArgumentKind::Float => match value {
            serde_json::Value::Number(_) => Ok(value.clone()),
            _ => Err(format!("Argument {name:?} must be a number.")),
        },
        ArgumentKind::Bool => match value {
            serde_json::Value::Bool(_) => Ok(value.clone()),
            _ => Err(format!("Argument {name:?} must be true or false.")),
        },
        ArgumentKind::Enum => match value {
            serde_json::Value::String(text) if choices.iter().any(|choice| choice == text) => {
                Ok(value.clone())
            }
            serde_json::Value::String(text) => Err(format!(
                "Argument {name:?} must be one of: {}. Got {text:?}.",
                choices.join(", ")
            )),
            _ => Err(format!(
                "Argument {name:?} must be one of: {}.",
                choices.join(", ")
            )),
        },
    }
}

/// Turns JSON values into the typed values the pipeline accepts, applying
/// required/default rules.
pub fn typed_values(
    pipeline: &PipelineSpec,
    values: &BTreeMap<String, serde_json::Value>,
) -> Result<BTreeMap<String, serde_json::Value>, String> {
    let known: Vec<&str> = pipeline
        .arguments
        .iter()
        .map(|argument| argument.name.as_str())
        .collect();
    for key in values.keys() {
        if !known.contains(&key.as_str()) {
            return Err(format!("Unknown pipeline argument {key:?}."));
        }
    }
    let mut typed = BTreeMap::new();
    for argument in &pipeline.arguments {
        let raw = match values.get(&argument.name) {
            Some(value) => {
                if argument.multiple {
                    let items = value.as_array().ok_or_else(|| {
                        format!("Argument {:?} takes a list of values.", argument.name)
                    })?;
                    let mut coerced = Vec::new();
                    for item in items {
                        coerced.push(coerce_value(
                            &argument.name,
                            argument.kind,
                            &argument.choices,
                            item,
                        )?);
                    }
                    serde_json::Value::Array(coerced)
                } else {
                    coerce_value(&argument.name, argument.kind, &argument.choices, value)?
                }
            }
            None if argument.required => {
                return Err(format!(
                    "Argument {:?} is required. {}",
                    argument.name,
                    argument.help.trim()
                ));
            }
            None => match &argument.default {
                Some(default) => {
                    if argument.multiple && !default.is_array() {
                        serde_json::Value::Array(vec![default.clone()])
                    } else {
                        default.clone()
                    }
                }
                None => continue,
            },
        };
        typed.insert(argument.name.clone(), raw);
    }
    Ok(typed)
}

fn value_argv(value: &serde_json::Value) -> String {
    match value {
        serde_json::Value::String(text) => text.clone(),
        serde_json::Value::Bool(true) => "true".to_string(),
        serde_json::Value::Bool(false) => "false".to_string(),
        other => other.to_string(),
    }
}

/// Remove any app-owned `--output-dir` argument, in both the separate and `=`
/// forms, before appending the value the app computed.
pub(crate) fn strip_output_dir(argv: &mut Vec<String>) {
    let mut index = 0;
    while index < argv.len() {
        if argv[index] == "--output-dir" {
            let end = (index + 2).min(argv.len());
            argv.drain(index..end);
        } else if argv[index].starts_with("--output-dir=") {
            argv.remove(index);
        } else {
            index += 1;
        }
    }
}

/// Every `path`-typed pipeline argument must stay inside the profile roots, not
/// only the checkpoint and split.
fn validate_path_arguments(
    profile: &ServerProfile,
    pipeline: &PipelineSpec,
    values: &BTreeMap<String, serde_json::Value>,
) -> Result<(), String> {
    for argument in &pipeline.arguments {
        if argument.kind != ArgumentKind::Path {
            continue;
        }
        let Some(value) = values.get(&argument.name).or(argument.default.as_ref()) else {
            continue;
        };
        let texts: Vec<&str> = match value {
            serde_json::Value::String(text) => vec![text.as_str()],
            serde_json::Value::Array(items) => items
                .iter()
                .filter_map(serde_json::Value::as_str)
                .collect(),
            _ => Vec::new(),
        };
        for text in texts {
            validate_path_in_roots(profile, text, &format!("--{} argument", argument.name))?;
        }
    }
    Ok(())
}

/// Builds the full argv for one run. Values become separate argv elements; none
/// of them is ever joined into shell text.
pub fn build_pipeline_argv(
    pipeline: &PipelineSpec,
    values: &BTreeMap<String, serde_json::Value>,
    output_dir: &str,
) -> Result<Vec<String>, String> {
    pipeline.validate()?;
    let typed = typed_values(pipeline, values)?;
    let mut argv: Vec<String> = pipeline.interpreter.clone();
    argv.push(pipeline.script.clone());
    for argument in &pipeline.arguments {
        let Some(value) = typed.get(&argument.name) else {
            continue;
        };
        let flag = format!("--{}", argument.name);
        if argument.multiple {
            if let Some(items) = value.as_array() {
                for item in items {
                    argv.push(flag.clone());
                    argv.push(value_argv(item));
                }
            }
            continue;
        }
        match (argument.kind, value) {
            (ArgumentKind::Bool, serde_json::Value::Bool(true)) => argv.push(flag),
            (ArgumentKind::Bool, serde_json::Value::Bool(false)) => {}
            _ => {
                argv.push(flag);
                argv.push(value_argv(value));
            }
        }
    }
    argv.push("--output-dir".to_string());
    argv.push(output_dir.to_string());
    Ok(argv)
}

/// A path chosen by the user. The remote revalidation below records its real
/// path and sha, like checkpoint/split, but a folder has no sha.
fn artifact_from_check_for_input(path: &str, kind: &str) -> PlanArtifact {
    PlanArtifact {
        path: path.trim().to_string(),
        kind: kind.to_string(),
        ..PlanArtifact::default()
    }
}

/// The flag `coperceive model run` takes for the plugin's interpreter.
pub const PLUGIN_PYTHON_FLAG: &str = "--plugin-python";

/// Checks a plugin interpreter path as `coperceive model run --plugin-python` will on the
/// cluster, before anything is saved or submitted. Empty means no override. The path is
/// never resolved or rewritten (the job passes it exactly as given), so it must be a full
/// path; the check is a leading `/`, the cluster's form on every client OS. A line break
/// or another control character is refused: the path goes into a job script.
pub fn validate_plugin_python(path: &str) -> Result<(), String> {
    if path.is_empty() {
        return Ok(());
    }
    if path.chars().any(char::is_control) {
        return Err(format!(
            "{PLUGIN_PYTHON_FLAG}: the interpreter path contains a line break or another control \
             character."
        ));
    }
    if !path.starts_with('/') {
        return Err(format!("{PLUGIN_PYTHON_FLAG}: give a full path (got {path})"));
    }
    Ok(())
}

/// The plugin interpreter a request names: empty (or only spaces) is no override;
/// anything else is kept exactly as typed and checked.
fn requested_plugin_python(value: &str) -> Result<String, String> {
    if value.trim().is_empty() {
        return Ok(String::new());
    }
    validate_plugin_python(value)?;
    Ok(value.to_string())
}

/// The evaluation preset a request or a saved plan names, checked. Empty (or only spaces)
/// is none. Anything else must have the shape of a preset id
/// (`coperceive/evaluation/presets.py`: lowercase letters, digits and `-`, ending in a
/// version such as `-v1`), so nothing else can reach the job script, and must belong to a
/// run that is scored (`scored`), as `coperceive model run` refuses `--eval-preset` without
/// `--evaluate`. The app holds no copy of the preset registry: whether the id is a built-in
/// preset, and whether it agrees with the AP protocol, is decided by `coperceive eval run
/// --preset` in the job, with the CLI's own message.
pub fn requested_eval_preset(value: &str, scored: bool) -> Result<String, String> {
    let id = value.trim();
    if id.is_empty() {
        return Ok(String::new());
    }
    let words: Vec<&str> = id.split('-').collect();
    let plain = |word: &str| -> bool {
        !word.is_empty() && word.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit())
    };
    let version = words.last().and_then(|word| word.strip_prefix('v')).unwrap_or("");
    let is_id = words.len() >= 2
        && words[..words.len() - 1].iter().all(|word| plain(*word))
        && !version.is_empty()
        && !version.starts_with('0')
        && version.bytes().all(|b| b.is_ascii_digit());
    if !is_id {
        return Err(format!(
            "The evaluation preset {id:?} is not a preset id. An id is lowercase letters, digits \
             and '-', and ends in a version such as -v1 (for example coperceive-default-v1). Run \
             coperceive eval presets list on the cluster to see the ids, or clear the preset."
        ));
    }
    if !scored {
        return Err(
            "An evaluation preset applies only when the run is scored. Turn on \"Score the run \
             after it finishes\", or clear the evaluation preset."
                .to_string(),
        );
    }
    Ok(id.to_string())
}

/// The flags `coperceive model run` takes for feature capture.
pub const CAPTURE_FLAG: &str = "--capture-features";
pub const CAPTURE_MAX_BYTES_FLAG: &str = "--capture-max-bytes";

/// The feature capture a request or a saved plan asks for, checked as `coperceive model
/// run` checks it before it runs or plans anything: a budget needs the capture and is a
/// whole number of bytes above 0. Only a built-in model run captures; a custom pipeline
/// has no such option.
pub fn requested_capture(
    capture: bool,
    max_bytes: Option<u64>,
    builtin: bool,
) -> Result<(bool, Option<u64>), String> {
    if max_bytes.is_some() && !capture {
        return Err(
            "A feature-map budget applies only when the run saves feature maps. Turn on \
                    \"Save feature maps\", or clear the budget."
                .to_string(),
        );
    }
    if max_bytes == Some(0) {
        return Err(
            "The feature-map budget must be a whole number of bytes above 0, for \
                    example 268435456 (256 MiB). Change it, or clear it for the default."
                .to_string(),
        );
    }
    if capture && !builtin {
        return Err(
            "Only a built-in model run can save feature maps (coperceive model run \
                    --capture-features). Turn off \"Save feature maps\" for this pipeline."
                .to_string(),
        );
    }
    Ok((capture, max_bytes))
}

/// Appends `--capture-features` and, with a budget, `--capture-max-bytes <bytes>`, as the
/// CLI's job line writes them; nothing without capture, so the line is unchanged. Called
/// before [`push_interpreter`], whose words stay last.
pub fn push_capture(argv: &mut Vec<String>, capture: bool, max_bytes: Option<u64>) {
    if capture {
        argv.push(CAPTURE_FLAG.to_string());
        if let Some(bytes) = max_bytes {
            argv.push(CAPTURE_MAX_BYTES_FLAG.to_string());
            argv.push(bytes.to_string());
        }
    }
}

/// [`code_run`] of a built-in model, with its row in the plan's checks.
fn own_code(
    runner: &dyn RemoteRunner,
    request: &RunPlanRequest,
    choice: Option<&BuiltinChoice>,
    given: &str,
    checks: &mut Vec<PlanCheck>,
) -> Result<Option<CodeRun>, String> {
    let Some(choice) = choice else {
        return Ok(None);
    };
    let own = code_run(runner, request, &choice.model.options, given)?;
    if let Some(own) = &own {
        checks.push(check("model-code", "Model code", true, own.summary()));
    }
    Ok(own)
}

/// Appends `--plugin-python <path>` last, as the CLI's job line ends with it
/// (`coperceive/models/slurm.py`); nothing for no override, so the line is unchanged.
pub fn push_plugin_python(argv: &mut Vec<String>, plugin_python: &str) -> Result<(), String> {
    validate_plugin_python(plugin_python)?;
    if !plugin_python.is_empty() {
        argv.push(PLUGIN_PYTHON_FLAG.to_string());
        argv.push(plugin_python.to_string());
    }
    Ok(())
}

/// The scene ids a request selects, checked as `coperceive model run --scene-ids` reads
/// them: one comma-separated word, so no id may be empty, hold a comma or a control
/// character, or be named twice. An empty list selects every scene of the folder.
pub fn requested_scene_ids(ids: &[String]) -> Result<Vec<String>, String> {
    for (at, id) in ids.iter().enumerate() {
        if id.is_empty() || id.contains(',') || id.chars().any(char::is_control) {
            return Err(format!(
                "The scene id {id:?} cannot be selected: coperceive model run reads the scene \
                 ids as one comma-separated list, so an id may not be empty or hold a comma or \
                 a line break. Select the scenes by their folder names."
            ));
        }
        if ids[..at].contains(id) {
            return Err(format!(
                "The scene {id} is selected twice; select each scene once."
            ));
        }
    }
    Ok(ids.to_vec())
}

/// The `--perturb` text a request passes. It must be coperceive's own text for a fault
/// spec (one line of printable ASCII that does not start with `-`), which the app passes
/// unchanged: it never writes or rewrites a fault spec (coperceive's canonical text has
/// one producer, docs/design/v02-a6-fault-spec.md).
pub fn requested_perturb(text: &str) -> Result<String, String> {
    if text.is_empty() {
        return Ok(String::new());
    }
    if text.starts_with('-') || !text.bytes().all(|b| (0x20u8..0x7f).contains(&b)) {
        return Err(
            "The fault spec is not coperceive's text for one (a capsule's job.perturbation): \
             that text is one line of printable ASCII. Export the capsule again with \
             coperceive, or plan the experiment with coperceive experiment plan."
                .to_string(),
        );
    }
    Ok(text.to_string())
}

/// The repair method coperceive ships and what it reads from a frame
/// (coperceive/robustness/repair.py). The plan parity cases hold both to the CLI's.
pub const BUILTIN_REPAIR: (&str, &str) = ("bev-grid-search", "lidar");

/// The repair a request passes, by the rules the CLI has for it: a name, options as `K=V`
/// with a name before the `=`, and a fault spec to repair (`perturb`). A line break or
/// control character cannot stand in the app's run line, and an option given twice, of which
/// the CLI keeps the last, is refused. Which methods the cluster has and which options they
/// take is known only there: `coperceive model run` checks both when the job starts.
pub fn requested_repair(
    repair: Option<&RepairChoice>,
    perturb: &str,
) -> Result<Option<RepairChoice>, String> {
    let Some(repair) = repair else {
        return Ok(None);
    };
    if repair.name.trim().is_empty() {
        return Err(
            "The repair names no method. Enter the method's name (bev-grid-search is built in), \
             or remove its options to run without a repair."
                .to_string(),
        );
    }
    let mut words = std::iter::once(&repair.name).chain(&repair.options);
    if let Some(word) = words.find(|word| word.chars().any(char::is_control)) {
        return Err(format!(
            "The repair text {word:?} holds a line break or another control character, which \
             the job script cannot pass. Remove it."
        ));
    }
    let mut keys: Vec<&str> = Vec::new();
    for option in &repair.options {
        let key = option.split_once('=').map_or("", |(key, _)| key);
        if key.is_empty() {
            return Err(format!(
                "The repair option {option:?} is not a name and a value. Write it as K=V, for \
                 example cell_m=0.5."
            ));
        }
        if keys.contains(&key) {
            return Err(format!(
                "The repair option {key} is given twice; give each option once."
            ));
        }
        keys.push(key);
    }
    if perturb.is_empty() {
        return Err(
            "A repair method corrects the poses of a faulted run, so it needs a fault spec. Add \
             one, or remove the repair."
                .to_string(),
        );
    }
    Ok(Some(repair.clone()))
}

/// Refuses the built-in repair for a model whose frames do not carry what it reads, as
/// `activate()` does (coperceive/robustness/repair.py). `modalities` are the model's as the
/// cluster lists them. None or none listed, or a method of a package: the app cannot know,
/// and `coperceive model run` decides when the job starts.
pub fn check_repair_reads(
    repair: Option<&RepairChoice>,
    modalities: Option<&[String]>,
) -> Result<(), String> {
    let (builtin, reads) = BUILTIN_REPAIR;
    let carried = modalities.unwrap_or_default();
    let named = repair.is_some_and(|repair| repair.name == builtin);
    if !named || carried.is_empty() || carried.iter().any(|carried| carried == reads) {
        return Ok(());
    }
    Err(format!(
        "The repair method {builtin} reads {reads} data, but this model's frames carry only {}. \
         Choose a model that reads {reads}, or run without a repair.",
        carried.join(", ")
    ))
}

/// The run-line words of a repair, as `plan_sbatch` writes them (coperceive/models/slurm.py):
/// one word each, so that a value that starts with `-` is never read as a flag.
pub fn repair_words(repair: Option<&RepairChoice>) -> Vec<String> {
    let Some(repair) = repair else {
        return Vec::new();
    };
    std::iter::once(format!("--repair={}", repair.name))
        .chain(
            repair
                .options
                .iter()
                .map(|option| format!("--repair-option={option}")),
        )
        .collect()
}

/// A request's scene selection, fault spec, repair and recorded protocol, checked.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
struct Selection {
    scene_ids: Vec<String>,
    perturb: String,
    repair: Option<RepairChoice>,
    record_protocol: bool,
}

/// [`Selection`] of a request: built-in models only (a custom pipeline has no such flags).
fn builtin_selection(request: &RunPlanRequest, builtin: bool) -> Result<Selection, String> {
    let given =
        !request.scene_ids.is_empty() || !request.perturb.is_empty() || request.repair.is_some();
    if !builtin && (given || request.record_protocol) {
        return Err(
            "A scene selection, a fault spec, a repair method or a recorded protocol is for a \
             built-in model's run; a custom pipeline takes its inputs from its own arguments."
                .to_string(),
        );
    }
    Ok(Selection {
        scene_ids: requested_scene_ids(&request.scene_ids)?,
        perturb: requested_perturb(&request.perturb)?,
        repair: requested_repair(request.repair.as_ref(), &request.perturb)?,
        record_protocol: request.record_protocol,
    })
}

/// The words a request's scene selection, fault spec, repair and recorded protocol add to
/// the run line, as `plan_sbatch` writes them for `--scene-ids`, `--perturb`, `--repair` and
/// `--protocol` (coperceive/models/slurm.py). Called before [`push_interpreter`], which stays last.
/// `build_builtin_argv` already writes `--protocol legacy`; `default_protocol` adds
/// `--protocol default`.
fn push_selection(
    argv: &mut Vec<String>,
    scene_ids: &[String],
    perturb: &str,
    repair: Option<&RepairChoice>,
    default_protocol: bool,
) {
    if default_protocol {
        argv.extend(["--protocol".to_string(), DEFAULT_EVAL_PROTOCOL.to_string()]);
    }
    if !scene_ids.is_empty() {
        argv.extend(["--scene-ids".to_string(), scene_ids.join(",")]);
    }
    if !perturb.is_empty() {
        argv.extend(["--perturb".to_string(), perturb.to_string()]);
    }
    argv.extend(repair_words(repair));
}

/// Writes the `--option` values of `argv` in the order `order` names them, each into one of
/// the places the options already hold, so the parsed list of options is in that order; a
/// name `order` leaves out keeps its place after them. An empty `order` changes nothing.
fn keep_option_order(argv: &mut [String], order: &[String]) {
    if order.is_empty() {
        return;
    }
    let places: Vec<usize> = (1..argv.len())
        .filter(|&at| argv[at - 1] == "--option")
        .collect();
    let mut values: Vec<String> = places.iter().map(|&at| argv[at].clone()).collect();
    values.sort_by_key(|value| {
        let name = value
            .split_once('=')
            .map_or(value.as_str(), |(name, _)| name);
        order
            .iter()
            .position(|wanted| wanted == name)
            .unwrap_or(order.len())
    });
    for (at, value) in places.into_iter().zip(values) {
        argv[at] = value;
    }
}

/// Built-in argv for an installed model plugin: `coperceive model run` with its own
/// output flags (`--out`, `--run-id`, `--work`; it has no `--output-dir`). A
/// checkpoint is passed as `--option checkpoint=<path>` only when one is given, which
/// the callers allow only for a model whose manifest declares a `checkpoint` option.
pub fn build_builtin_argv(
    profile: &ServerProfile,
    plugin_manifest: &str,
    plan_id: &str,
    values: &BTreeMap<String, serde_json::Value>,
    split: &str,
    checkpoint: &str,
    output_dir: &str,
    model: &str,
    raw_root: &str,
    media_root: &str,
    ckpt_root: &str,
    eval_protocol: &str,
    work_dir: &str,
) -> Result<Vec<String>, String> {
    if plugin_manifest.trim().is_empty() {
        return Err(
            "This built-in model has no pipeline manifest. Reinstall the model or choose a \
             custom pipeline."
                .to_string(),
        );
    }
    let mut argv: Vec<String> = coperceive_argv(
        profile,
        &[
            "model".to_string(),
            "run".to_string(),
            "--manifest".to_string(),
            plugin_manifest.to_string(),
            "--scenes".to_string(),
            split.to_string(),
            "--out".to_string(),
            output_dir.to_string(),
            "--run-id".to_string(),
            plan_id.to_string(),
        ],
    );
    if !checkpoint.trim().is_empty() {
        argv.push("--option".to_string());
        argv.push(format!("checkpoint={}", checkpoint.trim()));
    }
    if !model.trim().is_empty() {
        argv.push("--model".to_string());
        argv.push(model.trim().to_string());
    }
    if !raw_root.trim().is_empty() {
        argv.push("--raw-root".to_string());
        argv.push(raw_root.trim().to_string());
    }
    if !media_root.trim().is_empty() {
        argv.push("--media-root".to_string());
        argv.push(media_root.trim().to_string());
    }
    // A model parameter the plan records as a path (Griffin's ckpt_root) reaches the
    // worker through the manifest's commands.batch template; model run takes it as an
    // --option, like the CLI's own --option ckpt_root=DIR.
    if !ckpt_root.trim().is_empty() {
        argv.push("--option".to_string());
        argv.push(format!("ckpt_root={}", ckpt_root.trim()));
    }
    // Record the AP protocol in the run so eval run can use it. The default is left
    // out, exactly as the CLI's no-flag command leaves it out; the parity then holds.
    if eval_protocol == "legacy" {
        argv.push("--protocol".to_string());
        argv.push("legacy".to_string());
    }
    if !work_dir.trim().is_empty() {
        argv.push("--work".to_string());
        argv.push(work_dir.trim().to_string());
    }
    if let Some(serde_json::Value::Array(extras)) = values.get("extras") {
        for extra in extras {
            argv.push("--option".to_string());
            argv.push(value_argv(extra));
        }
    }
    Ok(argv)
}

/// Asks the login node for the version of the profile's coperceive (read-only, bounded).
fn ask_coperceive(runner: &dyn RemoteRunner, entry: &ServerEntry) -> CoperceiveAnswer {
    let script = coperceive_version_script(&entry.profile.environment.coperceive_command);
    let hide = names_to_hide(&entry.profile, entry.ssh.as_ref());
    coperceive_answer(runner.run(&script, READ_TIMEOUT, None), READ_TIMEOUT, &hide)
}

/// The plan's row for that answer. Only a coperceive that ran passes.
fn coperceive_plan_check(answer: &CoperceiveAnswer, started: std::time::Instant) -> PlanCheck {
    let (detail, hint) = match answer {
        CoperceiveAnswer::Version(version) => (format!("coperceive {version}."), None),
        CoperceiveAnswer::NoVersion(line) if !line.is_empty() => (format!("{line}."), None),
        CoperceiveAnswer::NoVersion(_) => (
            "coperceive did not report a version.".to_string(),
            Some("Ask your administrators to check the coperceive install."),
        ),
        CoperceiveAnswer::NoAnswer(limit) => (
            format!(
                "coperceive did not answer within {} seconds, so its version was not checked.",
                limit.as_secs()
            ),
            Some("The login node may be busy. Check the plan again in a minute."),
        ),
        CoperceiveAnswer::Missing => (
            "coperceive was not found on the login node.".to_string(),
            Some(
                "Coperceive must be installed on the cluster for the run, and the server's \
                 coperceive command must name it. This step never installs anything.",
            ),
        ),
        CoperceiveAnswer::Failing(line) => (
            format!("coperceive is on the login node but does not start: {line}."),
            Some(
                "Run the server's coperceive command with --version on the login node to see \
                 the whole message, and repair that install.",
            ),
        ),
        CoperceiveAnswer::Unreached(line) => (
            format!("The app could not ask the login node for coperceive: {line}."),
            Some("Check the plan again. If it stays like this, run Test connection."),
        ),
    };
    PlanCheck {
        name: "coperceive".to_string(),
        label: "Coperceive on the cluster".to_string(),
        ok: hint.is_none(),
        not_checked: false,
        detail,
        hint: hint.map(str::to_string),
        duration_ms: started.elapsed().as_millis() as u64,
    }
}

/// Quotes argv for a shell script, keeping `$OUT_DIR` as a runtime expansion only
/// where this function places it.
fn quoted_command(argv: &[String]) -> String {
    quoted_command_with(argv, &[])
}

/// Quotes argv for a job script. The value after each flag of `expanded` is written as
/// the given shell text instead (a double-quoted runtime path such as `"$OUT_DIR"`);
/// every other element is single-quoted as needed, so nothing else expands.
pub(crate) fn quoted_command_with(argv: &[String], expanded: &[(&str, &str)]) -> String {
    let mut words = Vec::with_capacity(argv.len());
    let mut replace_next: Option<&str> = None;
    for element in argv {
        match replace_next.take() {
            Some(text) => words.push(text.to_string()),
            None => {
                replace_next = expanded
                    .iter()
                    .find(|(flag, _)| flag == element)
                    .map(|(_, text)| *text);
                words.push(shell_quote(element));
            }
        }
    }
    words.join(" ")
}

/// The lines a job writes before `module purge`, word for word `MODULE_GUARD` of
/// coperceive/models/slurm.py (the plan parity test holds the two equal). The batch shell is
/// a plain, non-login bash: it has the `module` function only when the submitting shell
/// exported it or a start-up file defines it. Without it the job stops with this message
/// instead of `module: command not found` (exit 127), as the generic profile job already
/// does (slurm_adapter.rs). No start-up file is guessed and sourced: the plan's environment
/// check already tests `module` in the same kind of shell.
pub(crate) const MODULE_GUARD: [&str; 6] = [
    "# 'module' is a shell function: a batch shell has it only when the submitting shell",
    "# exported it or a start-up file defines it. Without it the loads below cannot work.",
    "if ! command -v module >/dev/null 2>&1; then",
    "  echo \"coperceive: this script loads environment modules, but its shell has no 'module' \
     command. Nothing was run. Submit it again from a login shell (bash -l), by hand or by \
     running coperceive there. If the desktop app submitted it, or the login shell has no \
     'module' either, ask the cluster's administrators how batch shells get 'module'.\" >&2",
    "  exit 1",
    "fi",
];

/// The environment block of a job script: a modules profile's modules, and for a
/// built-in model on any other non-container profile the manifest's modules (Griffin's
/// CUDA), each after `module purge` as `plan_sbatch` writes them (behind [`MODULE_GUARD`]);
/// then a conda/venv profile's interpreter on PATH and a wheelhouse. A container brings
/// its own. A job that loads no modules gets no module line here, where `plan_sbatch` still
/// purges when its shell has `module`: a listed row of the plan parity ledger
/// (tests/fixtures/plan_parity/allowed_differences.json, case `no_modules`).
pub(crate) fn environment_lines(environment: &EnvironmentSetup, builtin: bool) -> Vec<String> {
    let mut lines = Vec::new();
    let loads_modules = match environment.kind {
        EnvironmentKind::Modules => true,
        EnvironmentKind::Conda | EnvironmentKind::Venv | EnvironmentKind::None => builtin,
        EnvironmentKind::Container => false,
    };
    if loads_modules && !environment.modules.is_empty() {
        lines.extend(MODULE_GUARD.map(str::to_string));
        lines.push("module purge".to_string());
        for module in &environment.modules {
            lines.push(format!("module load {}", shell_quote(module)));
        }
    }
    if matches!(environment.kind, EnvironmentKind::Conda | EnvironmentKind::Venv) {
        if let Some(interpreter) = environment
            .interpreter
            .as_deref()
            .filter(|interpreter| !interpreter.is_empty())
        {
            lines.push(format!("export COPERCEIVE_PYTHON={}", shell_quote(interpreter)));
            let parent = std::path::Path::new(interpreter)
                .parent()
                .map(|path| path.to_string_lossy().to_string())
                .unwrap_or_default();
            lines.push(format!("export PATH={}:$PATH", shell_quote(&parent)));
        }
    }
    if let Some(wheelhouse) = environment
        .wheelhouse
        .as_deref()
        .filter(|wheelhouse| !wheelhouse.is_empty())
    {
        lines.push(format!(
            "export PIP_FIND_LINKS={}\nexport PIP_NO_INDEX=1",
            shell_quote(wheelhouse)
        ));
    }
    lines
}

/// The `model run` output checks: `<out>/<run_id>/run.json` and one
/// `<out>/<run_id>/<scene>/boxes.parquet` per scene with boxes
/// (coperceive/evaluation/predictions.py write_run, called from models/batch.py).
///
/// Success is `model run`'s exit 0 (checked before these lines) and a run.json. A
/// boxes.parquet is required only when run.json says rows were written
/// (`provenance.boxes_written` above zero, coperceive/models/batch.py): scenes without a
/// detection write no boxes.parquet, and the CLI's job then exits 0 too.
pub(crate) fn model_run_output_checks(out: &str, run_id: &str) -> Vec<String> {
    let run_dir = format!("{out}/{run_id}");
    vec![
        format!(
            "test -s \"{run_dir}/run.json\" || {{ echo \"coperceive model run wrote no \
             run.json in {run_dir}.\" >&2; exit 1; }}"
        ),
        format!(
            "if grep -Eq '\"boxes_written\": *[1-9]' \"{run_dir}/run.json\"; then compgen -G \
             \"{run_dir}/*/boxes.parquet\" >/dev/null || {{ echo \"coperceive model run wrote \
             boxes but no boxes.parquet for any scene in {run_dir}.\" >&2; exit 1; }}; fi"
        ),
    ]
}

/// Validates the scratch and results folders selected by the profile.
pub fn validate_plan_destinations(profile: &ServerProfile) -> Result<(), String> {
    validate_scratch_template(&profile.scratch_template)?;
    if profile.results_root.trim().is_empty() {
        return Err("Set the server profile's shared results folder first.".to_string());
    }
    profile.validate_output_dir(&format!(
        "{}/runs/placeholder",
        profile.results_root.trim_end_matches('/')
    ))
}

/// Renders the complete Slurm contract-check script for a few frames. It is
/// shown to the user and stored in the plan; step 4/6 submits it. It is never
/// submitted or run from this step.
pub fn render_contract_check_script(
    profile: &ServerProfile,
    environment: &EnvironmentSetup,
    argv: &[String],
    plan_id: &str,
    builtin: bool,
) -> Result<String, String> {
    validate_scratch_template(&profile.scratch_template)?;
    let partition = profile
        .defaults
        .partition
        .as_deref()
        .map(str::trim)
        .filter(|partition| !partition.is_empty())
        .ok_or_else(|| {
            "Choose a partition on the server profile before rendering a contract-check \
             script."
                .to_string()
        })?;
    let safe_id: String = plan_id
        .chars()
        .map(|ch| {
            if ch.is_ascii_alphanumeric() || ch == '-' || ch == '_' {
                ch
            } else {
                '-'
            }
        })
        .collect();
    let job_name = format!("coperceive-check-{safe_id}");
    let mut lines: Vec<String> = vec![
        "#!/bin/bash".to_string(),
        if builtin {
            format!(
                "# Contract check for run plan {plan_id}: coperceive model run over the split, \
                 into scratch."
            )
        } else {
            format!(
                "# Contract check for run plan {plan_id}: {CONTRACT_CHECK_FRAMES} frames through \
                 the pipeline's output contract."
            )
        },
        "# Rendered by Coperceive from the server profile. NOT submitted: the app shows this \
         script first."
            .to_string(),
        format!("#SBATCH --job-name={job_name}"),
        format!("#SBATCH --partition={partition}"),
    ];
    if let Some(time_limit) = profile.defaults.time_limit.as_deref() {
        lines.push(format!("#SBATCH --time={time_limit}"));
    }
    if let Some(memory) = profile.defaults.memory.as_deref() {
        lines.push(format!("#SBATCH --mem={memory}"));
    }
    if let Some(cpus) = profile.defaults.cpus_per_task {
        lines.push(format!("#SBATCH --cpus-per-task={cpus}"));
    }
    // Contract check is a light job: never request a GPU from the profile.
    lines.push("# No GPU requested for this contract check.".to_string());
    if let Some(account) = profile.defaults.account.as_deref() {
        lines.push(format!("#SBATCH --account={account}"));
    }
    if let Some(qos) = profile.defaults.qos.as_deref() {
        lines.push(format!("#SBATCH --qos={qos}"));
    }
    lines.push(String::new());
    lines.push("set -euo pipefail".to_string());
    lines.push(format!("SCRATCH_DIR=\"{}\"", profile.scratch_template));
    lines.push("mkdir -p -m 0700 -- \"$SCRATCH_DIR\"".to_string());
    lines.push(format!(
        "OUT_DIR=\"$SCRATCH_DIR/coperceive-contract-{safe_id}\""
    ));
    lines.push("rm -rf -- \"$OUT_DIR\"".to_string());
    lines.push("mkdir -p -m 0700 -- \"$OUT_DIR\"".to_string());
    lines.push(String::new());

    let mut command: Vec<String> = argv.to_vec();
    // Drop the plan's output-dir argument in either form; the contract check
    // writes to scratch.
    strip_output_dir(&mut command);
    lines.extend(environment_lines(environment, builtin));
    lines.push(format!(
        "echo \"Contract check on $(hostname) for plan {plan_id}\""
    ));
    let check_command = if builtin {
        // `coperceive model run` writes under its own --out/--run-id/--work; the check's
        // copies point into this job's scratch. It has no frame limit (no --max-frames in
        // `coperceive model run --help`; --scene-ids would need scene ids the plan does
        // not know), so the check runs the whole split.
        lines.push(
            "# coperceive model run has no frame limit (its --help lists none), so this check \
             runs the whole split."
                .to_string(),
        );
        quoted_command_with(
            &command,
            &[("--out", "\"$OUT_DIR\""), ("--work", "\"$OUT_DIR/work\"")],
        )
    } else {
        format!(
            "{} --max-frames {CONTRACT_CHECK_FRAMES} --output-dir \"$OUT_DIR\"",
            quoted_command(&command)
        )
    };
    match environment.kind {
        EnvironmentKind::Container => {
            let image = environment
                .container_image
                .as_deref()
                .filter(|image| !image.is_empty())
                .ok_or_else(|| {
                    "This plan uses a container environment but has no image path.".to_string()
                })?;
            lines.push(format!(
                "apptainer exec --cleanenv --bind \"$SCRATCH_DIR\" {} {check_command}",
                shell_quote(image)
            ));
        }
        _ => lines.push(check_command),
    }
    lines.push(String::new());
    if builtin {
        let run_id = command
            .iter()
            .position(|word| word == "--run-id")
            .and_then(|at| command.get(at + 1))
            .cloned()
            .unwrap_or_else(|| plan_id.to_string());
        lines.extend(model_run_output_checks("$OUT_DIR", &run_id));
        lines.push(
            "echo \"Contract check finished: run.json and a boxes.parquet are present.\""
                .to_string(),
        );
        lines.push(String::new());
        return Ok(lines.join("\n"));
    }
    lines.push(
        "test -s \"$OUT_DIR/predictions.jsonl\" || { echo \"The pipeline wrote no \
         predictions.jsonl; it does not meet the output contract.\" >&2; exit 1; }"
            .to_string(),
    );
    lines.push(
        "test -s \"$OUT_DIR/metrics.json\" || { echo \"The pipeline wrote no metrics.json; it \
         does not meet the output contract.\" >&2; exit 1; }"
            .to_string(),
    );
    lines.push(
        "grep -q '\"schema\"[[:space:]]*:[[:space:]]*\"coperceive-pipeline-metrics\"' \
         \"$OUT_DIR/metrics.json\" || { echo \"metrics.json does not declare the pipeline metrics \
         schema.\" >&2; exit 1; }"
            .to_string(),
    );
    lines.push(
        "grep -q '\"version\"[[:space:]]*:[[:space:]]*1' \"$OUT_DIR/metrics.json\" || { echo \
         \"metrics.json does not declare version 1.\" >&2; exit 1; }"
            .to_string(),
    );
    lines.push(
        "echo \"Contract check finished: predictions.jsonl, progress and metrics.json are \
                present.\""
            .to_string(),
    );
    lines.push(String::new());
    Ok(lines.join("\n"))
}

// ---------------------------------------------------------------------------
// Remote, bounded checks
// ---------------------------------------------------------------------------

const PATH_CHECK_BODY: &str = r#"# coperceive-check:plan-path
set -u
P=$1
case "${P:-}" in
  "~")
    if [ -n "${HOME:-}" ]; then P="$HOME"; else echo "ERROR=The remote shell has no HOME, so the ~ path cannot be expanded."; exit 0; fi
    ;;
  "~/"*)
    if [ -n "${HOME:-}" ]; then P="$HOME/${P#"~/"}"
    else echo "ERROR=The remote shell has no HOME, so the ~ path cannot be expanded."; exit 0; fi
    ;;
esac
if [ ! -e "$P" ]; then echo EXISTS=0; echo READABLE=0; echo EXEC=0; echo "REALPATH="; echo "SHA256="; exit 0; fi
echo EXISTS=1
if [ -r "$P" ]; then echo READABLE=1; else echo READABLE=0; fi
if [ -x "$P" ]; then echo EXEC=1; else echo EXEC=0; fi
if [ -d "$P" ]; then echo ISDIR=1; else echo ISDIR=0; fi
if command -v realpath >/dev/null 2>&1; then
  R=$(realpath -m -- "$P" 2>/dev/null) || { echo "ERROR=realpath failed for this path, so coperceive cannot check that it stays inside your folders."; exit 0; }
elif command -v readlink >/dev/null 2>&1; then
  R=$(readlink -f -- "$P" 2>/dev/null) || R=""
  if [ -z "$R" ]; then
    echo "ERROR=This server has neither realpath nor a readlink that supports -f, so coperceive cannot check that the path stays inside your folders. Ask your administrators to install coreutils."
    exit 0
  fi
else
  echo "ERROR=This server has neither realpath nor readlink, so coperceive cannot check that the path stays inside your folders. Ask your administrators to install coreutils."
  exit 0
fi
echo "REALPATH=$R"
if [ -f "$P" ]; then
  S=$(sha256sum -- "$P" 2>/dev/null | cut -d" " -f1)
  if [ -z "$S" ]; then S=$(shasum -a 256 -- "$P" 2>/dev/null | cut -d" " -f1); fi
  echo "SHA256=$S"
else
  echo SHA256=
fi
"#;

/// The test split's fingerprint, after the path check: the sha256 of the sorted list of
/// every regular file's relative path and byte size. `find -L` follows symlinks, as the
/// CLI's scene loader does (coperceive/viewdata.py lists scenes with `child.is_dir()`).
/// A direct scene `raw` symlink is reserved for the dataset, not the prepared cache,
/// so it is pruned. Real `raw` directories and other symlinks remain in the listing.
/// A file that cannot be read, or a symlink loop, fails the check with an ERROR line
/// instead of dropping out of the listing. Only the split is listed: a container
/// sandbox image or an interpreter folder is never walked.
const SPLIT_LISTING_BODY: &str = r#"
# coperceive-check:plan-split
if [ -d "$P" ]; then
  W=$(cd -- "$P" 2>/dev/null && find -L . -path "./*/raw" ! -path "./*/*/raw" -exec test -L {} \; -prune -o -type f -exec wc -c {} + 2>/dev/null) || { echo "ERROR=A file under the test split $P could not be read (or a symlink in it loops), so its listing cannot be fingerprinted. Check the folder and its permissions."; exit 0; }
  L=$(printf "%s\n" "$W" | grep -v "^ *[0-9][0-9]* total\$" | grep -v "^\$" | sed "s/^ *//" | LC_ALL=C sort)
  N=$(printf "%s" "$L" | grep -c "")
  H=$(printf "%s\n" "$L" | sha256sum 2>/dev/null | cut -d" " -f1)
  if [ -z "$H" ]; then H=$(printf "%s\n" "$L" | shasum -a 256 2>/dev/null | cut -d" " -f1); fi
  echo "FILES=$N"
  echo "LISTING_SHA256=$H"
fi"#;

fn path_check_script(path: &str) -> String {
    format!("sh -c '{}' sh {}", PATH_CHECK_BODY, shell_quote(path))
}

/// The path check plus the folder listing, for the test split only.
fn split_check_script(path: &str) -> String {
    format!(
        "sh -c '{}{}' sh {}",
        PATH_CHECK_BODY,
        SPLIT_LISTING_BODY,
        shell_quote(path)
    )
}

/// The plain message a remote path check put in its `ERROR=` line, if any.
fn path_check_error(values: &BTreeMap<String, String>) -> Option<String> {
    values
        .get("ERROR")
        .map(|value| value.trim().to_string())
        .filter(|value| !value.is_empty())
}

/// Login-node environment probe (read-only): reports whether `module` (as an executable
/// file, exported bash function or `BASH_ENV` function in a non-login bash shell),
/// `LMOD_CMD`, a container runtime, `python3`, `coperceive` and `HOME` exist.
///
/// Shares [`crate::ssh::bash_or_sh_module_probe_script!`] with `detect::ENVIRONMENT_SCRIPT`
/// and `python_facts_script`. Emits a leading newline before `MODULE=` so a `BASH_ENV`
/// banner without a trailing newline cannot merge onto the `MODULE=` line.
pub const PLAN_ENV_SCRIPT: &str = crate::ssh::bash_or_sh_module_probe_script!(
    "# coperceive-check:plan-env",
    r#"printf "\nMODULE=%s\n" "$MOD"
printf "LMOD=%s\n" "${LMOD_CMD:-}"
printf "APPTAINER=%s\n" "$(command -v apptainer 2>/dev/null || true)"
printf "SINGULARITY=%s\n" "$(command -v singularity 2>/dev/null || true)"
printf "PYTHON3=%s\n" "$(command -v python3 2>/dev/null || true)"
printf "COPERCEIVE=%s\n" "$(command -v coperceive 2>/dev/null || true)"
printf "HOME=%s\n" "${HOME:-}""#
);

/// Whether the environment probe (`PLAN_ENV_SCRIPT`) found a `module` command or Lmod.
fn module_available(env_values: &BTreeMap<String, String>) -> bool {
    let present = |key: &str| {
        env_values
            .get(key)
            .map(|value| !value.trim().is_empty())
            .unwrap_or(false)
    };
    present("MODULE") || present("LMOD")
}

/// Reads the interpreter that runs `coperceive model run` (read-only): `$1` is a python
/// (`$2` = `python`) or a `<dir>/coperceive` console script (`$2` = `script`). For a
/// script, the `python` beside it if there is one, else the first two lines of the script
/// (its shebang, and pip's `/bin/sh` launcher line for a long path). For a python, the
/// `home` and `version` lines of its venv's `pyvenv.cfg`, found as
/// `interpreter_module` finds it (coperceive/models/slurm.py): `<bin>/../pyvenv.cfg` with
/// the bin directory resolved, else beside the resolved interpreter's parent.
const INTERPRETER_CHECK_BODY: &str = r#"# coperceive-check:plan-interpreter
set -u
P=$1
if [ "$2" = script ]; then
  B="$(dirname -- "$P")/python"
  if [ -x "$B" ] && [ ! -d "$B" ]; then
    echo "BESIDE=$B"
    P=$B
  else
    echo "BESIDE="
    if [ -f "$P" ] && [ -r "$P" ]; then
      printf "SHEBANG=%s\n" "$(head -c 1024 -- "$P" 2>/dev/null | head -n 1 | tr -d "\r")"
      printf "SHEBANG2=%s\n" "$(head -c 2048 -- "$P" 2>/dev/null | sed -n 2p | tr -d "\r")"
    fi
    exit 0
  fi
fi
echo "PYTHON=$P"
C=
D=$(cd -- "$(dirname -- "$P")" 2>/dev/null && pwd -P) || D=
if [ -n "$D" ] && [ -f "$(dirname -- "$D")/pyvenv.cfg" ]; then
  C="$(dirname -- "$D")/pyvenv.cfg"
else
  R=$(realpath "$P" 2>/dev/null || readlink -f "$P" 2>/dev/null || true)
  if [ -n "$R" ] && [ -f "$(dirname -- "$(dirname -- "$R")")/pyvenv.cfg" ]; then
    C="$(dirname -- "$(dirname -- "$R")")/pyvenv.cfg"
  fi
fi
echo "PYVENV_CFG=$C"
if [ -n "$C" ]; then
  grep -E "^[[:space:]]*(home|version)[[:space:]]*=" "$C" 2>/dev/null | head -n 20 | sed "s/^/PYVENV_LINE=/"
fi
exit 0"#;

fn interpreter_check_script(program: &str, mode: &str) -> String {
    format!(
        "sh -c '{}' sh {} {}",
        INTERPRETER_CHECK_BODY,
        shell_quote(program),
        shell_quote(mode)
    )
}

/// `python/<version>` from the check's `PYVENV_LINE`s, by `interpreter_module`'s rule:
/// `home = /software/python/<v>/bin` gives `python/<v>`, else the `version` line, else
/// none (not a venv). A version that is not a plain module name is refused: it would be
/// written into the job's `module load` line.
fn pyvenv_module(output: &str) -> Result<Option<String>, String> {
    let mut home: Option<String> = None;
    let mut version: Option<String> = None;
    for line in output.lines().filter_map(|line| line.strip_prefix("PYVENV_LINE=")) {
        let Some((key, value)) = line.split_once('=') else {
            continue;
        };
        match key.trim() {
            "home" => home = Some(value.trim().to_string()),
            "version" => version = Some(value.trim().to_string()),
            _ => {}
        }
    }
    let from_home = home.and_then(|home| {
        let home = format!("{home}/");
        home.match_indices("/software/python/").find_map(|(at, marker)| {
            let rest = &home[at + marker.len()..];
            let end = rest.find('/')?;
            (end > 0).then(|| rest[..end].to_string())
        })
    });
    let Some(found) = from_home.or(version.filter(|version| !version.is_empty())) else {
        return Ok(None);
    };
    if !found
        .chars()
        .all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '.' | '_' | '+' | '-'))
    {
        return Err(format!(
            "The interpreter's pyvenv.cfg names the Python {found:?}, which is not a module \
             name coperceive can load in the job. Check the venv's pyvenv.cfg on the cluster."
        ));
    }
    Ok(Some(format!("python/{found}")))
}

/// The interpreter a console script's shebang names: `#!/abs/python [args]`, or pip's
/// launcher for a long path (`#!/bin/sh` and `'''exec' "/abs/python" "$0" "$@"`). None
/// for `#!/usr/bin/env python3` (resolved on PATH when the job runs) or anything else.
fn shebang_python(line1: &str, line2: &str) -> Option<String> {
    let first = line1.strip_prefix("#!")?.split_whitespace().next()?;
    let python = if first == "/bin/sh" {
        let rest = line2.trim().strip_prefix("'''exec' \"")?;
        &rest[..rest.find('"')?]
    } else {
        first
    };
    let usable = python.starts_with('/')
        && !python.ends_with("/env")
        && !python.chars().any(|ch| ch.is_whitespace() || ch.is_control());
    usable.then(|| python.to_string())
}

/// What runs `model run`, before any remote read: `(program, mode, source)`, or None when
/// the profile's command names no interpreter (a bare `coperceive` on a modules or plain
/// profile).
fn interpreter_program(
    command: &[String],
    environment: &EnvironmentSetup,
) -> Option<(String, &'static str, &'static str)> {
    match command {
        [python, dash_m, module] if dash_m == "-m" && module == "coperceive" => {
            Some((python.clone(), "python", "command"))
        }
        [script] if script.starts_with('/') && script.ends_with("/coperceive") => {
            Some((script.clone(), "script", "beside"))
        }
        [] => interpreter_program(&["coperceive".to_string()], environment),
        [script]
            if script == "coperceive"
                && matches!(environment.kind, EnvironmentKind::Conda | EnvironmentKind::Venv) =>
        {
            environment
                .interpreter
                .as_deref()
                .map(str::trim)
                .filter(|python| !python.is_empty())
                .map(|python| (python.to_string(), "python", "profile"))
        }
        _ => None,
    }
}

/// Runs the interpreter check once; a cluster that does not answer stops the plan.
fn run_interpreter_check(
    runner: &dyn RemoteRunner,
    program: &str,
    mode: &str,
) -> Result<String, String> {
    let failed = |detail: String| {
        format!(
            "Could not read the interpreter that runs coperceive ({program}) on the cluster: \
             {detail}. Check the server profile's coperceive command and try again."
        )
    };
    match runner.run(&interpreter_check_script(program, mode), CHECK_TIMEOUT, None) {
        Ok(result) if result.success => Ok(result.stdout),
        Ok(result) => Err(failed(result.stderr.trim().to_string())),
        Err(error) => Err(failed(error)),
    }
}

/// The interpreter of a built-in run and its `python/<version>` module, read on the
/// cluster: the python of `<python> -m coperceive`; for a `<dir>/coperceive` script the
/// `python` beside it, else the interpreter its shebang names; for a bare `coperceive` on
/// a conda or venv profile that profile's interpreter. When none of these names one, the
/// python is None (the job records `python3`) and no module is loaded.
fn read_run_interpreter(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    environment: &EnvironmentSetup,
) -> Result<RunInterpreter, String> {
    let command = &profile.environment.coperceive_command;
    let program = if command.is_empty() {
        "coperceive".to_string()
    } else {
        command.join(" ")
    };
    let Some((target, mode, source)) = interpreter_program(command, environment) else {
        return Ok(RunInterpreter { python: None, source: "unknown".to_string(), program, module: None, package_root: None });
    };
    if target.chars().any(char::is_control) {
        return Err(format!(
            "The interpreter {target:?} contains a line break or another control character. \
             Fix the server profile's coperceive command or interpreter."
        ));
    }
    let program = if mode == "script" { target.clone() } else { program };
    if !target.starts_with('/') {
        // A relative python is resolved on PATH when the job runs; there is no venv to read.
        return Ok(RunInterpreter { python: Some(target), source: source.to_string(), program, module: None, package_root: None });
    }
    let mut output = run_interpreter_check(runner, &target, mode)?;
    let values = parse_key_values(&output);
    let (python, source) = if mode == "script" {
        match values.get("BESIDE").filter(|beside| !beside.is_empty()) {
            Some(beside) => (beside.clone(), source),
            None => {
                let named = shebang_python(
                    values.get("SHEBANG").map(String::as_str).unwrap_or(""),
                    values.get("SHEBANG2").map(String::as_str).unwrap_or(""),
                );
                let Some(named) = named else {
                    return Ok(RunInterpreter {
                        python: None,
                        source: "unknown".to_string(),
                        program,
                        module: None,
                        package_root: None,
                    });
                };
                output = run_interpreter_check(runner, &named, "python")?;
                (named, "shebang")
            }
        }
    } else {
        (target, source)
    };
    Ok(RunInterpreter {
        module: pyvenv_module(&output)?,
        python: Some(python),
        source: source.to_string(),
        program,
        package_root: None,
    })
}

/// The interpreter's module goes first, right after `module purge`, as `plan_sbatch`
/// writes it; the profile's and the manifest's modules follow, each once. Any other
/// python module of the profile is dropped: Lmod keeps one module per name, so a
/// `python/3.11` loaded after the interpreter's `python/3.9.18` would swap it, and
/// `plan_sbatch` loads only the interpreter's (the job script says which were dropped,
/// `dropped_python_modules`).
fn with_interpreter_module(
    mut environment: EnvironmentSetup,
    interpreter: &RunInterpreter,
) -> EnvironmentSetup {
    if let Some(module) = &interpreter.module {
        environment.modules.retain(|name| name != module && !is_python_module(name));
        environment.modules.insert(0, module.clone());
    }
    environment
}

/// `python` or `python/<anything>`: the module name Lmod swaps.
fn is_python_module(name: &str) -> bool {
    name == "python" || name.starts_with("python/")
}

/// The profile's python modules a built-in plan does not load because the interpreter's
/// own (`module`) replaces them (`with_interpreter_module`).
pub(crate) fn dropped_python_modules<'a>(
    profile_modules: &'a [String],
    planned: &[String],
    module: &str,
) -> Vec<&'a str> {
    profile_modules
        .iter()
        .filter(|name| is_python_module(name) && name.as_str() != module && !planned.contains(name))
        .map(String::as_str)
        .collect()
}

/// What the run's own python reports on the cluster (read-only): `ROOT=`, the parent of
/// the coperceive package it imports (`coperceive_root` in coperceive/models/slurm.py
/// resolves it the same way), and `SAMPLES=`, the pose times of every scene under the
/// scenes folder, or of the scenes the run selects (`argv[2]`, comma-separated), which
/// `plan_sbatch` counts for its `--time` estimate. With a selection it first prints
/// `MISSING=`, the positions in the selection of the ids that name no scene folder there
/// (`plan_scenes` refuses those), as numbers so that no id has to survive the cluster's
/// output encoding. Then `KINDS=`, what each path of the JSON list on stdin (the option values
/// that are spelled as a path, [`option_paths`]) is there: `dir`, `file` or `missing`, as
/// `_option_kind` in coperceive/models/jobspec.py decides it. Then `COMMIT=`, the commit
/// checked out at that root as the CLI's job spec records it (empty when it is no git checkout;
/// no line from an older coperceive). A run with a repair puts it on stdin beside the paths, as
/// `{"paths": [...], "repair": {...}}`, and the last line is `REPAIR=`: as JSON, what the run
/// will record of the method (`provenance.repair`), `{"refused": why}` when the method or its
/// options are not accepted, or null from a coperceive without repair methods. That imports
/// the method's package here, as `coperceive model run --slurm` does when it plans the job.
const PYTHON_FACTS_CODE: &str = r#"import os, sys
import coperceive
print("ROOT=" + os.path.dirname(os.path.dirname(os.path.realpath(coperceive.__file__))))
sys.stdout.flush()
from pathlib import Path
from coperceive.store import read_scene
from coperceive.viewdata import pose_times, scene_directories
ids = sys.argv[2].split(",") if len(sys.argv) > 2 and sys.argv[2] else None
dirs = scene_directories(Path(sys.argv[1]))
if ids is not None:
    names = set(d.name for d in dirs)
    print("MISSING=" + ",".join(str(at) for at, name in enumerate(ids) if name not in names))
    sys.stdout.flush()
    dirs = [d for d in dirs if d.name in ids]
print("SAMPLES=%d" % sum(len(pose_times(read_scene(d))) for d in dirs))
sys.stdout.flush()
import json
def kind(text):
    try:
        path = Path(text).expanduser()
        return "dir" if path.is_dir() else "file" if path.is_file() else "missing"
    except (OSError, RuntimeError, ValueError):
        return "missing"
asked = json.loads(sys.stdin.buffer.read() or b"[]")
paths, repair = (asked, None) if isinstance(asked, list) else (asked["paths"], asked["repair"])
print("KINDS=" + ",".join(kind(text) for text in paths))
sys.stdout.flush()
try:
    from coperceive.repro.export import repo_commit
    print("COMMIT=" + (repo_commit(Path(coperceive.__file__).resolve().parents[1]) or ""))
except Exception:
    pass
sys.stdout.flush()
def checked(name, options):
    try:
        from coperceive.robustness import repair as methods
    except ImportError:
        return None
    try:
        chosen = methods.RepairSelection(name, tuple((key, value) for key, value in options))
        reads = methods.resolve_repair(name).modalities
        return methods.activate(chosen, perturbed=True, modalities=reads).record()
    except methods.RepairError as error:
        return {"refused": str(error)}
if repair is not None:
    import contextlib
    with contextlib.redirect_stdout(sys.stderr):
        found = checked(repair["name"], repair["options"])
    print("REPAIR=" + json.dumps(found))
"#;

/// `$1` the python, `$2` its module (loaded first when the shared module probe finds
/// `module`, as the job loads it), `$3` the scenes folder, `$4` the code, `$5` the
/// selected scene ids (empty for every scene): every value a
/// positional parameter quoted outside the static single-quoted script body via
/// [`shell_quote`]. Shares [`crate::ssh::bash_or_sh_module_script`] with the other
/// module probes so non-login `bash` runs before `sh`, selecting the shell via
/// `command -v bash` before running the body so a failing Python command (including
/// under `SHELLOPTS=errexit` or `set -e` in `BASH_ENV`) never triggers the `sh`
/// fallback and never executes twice.
/// Read-only on the login node: `-B` writes no bytecode next to the cluster's coperceive,
/// and the code only imports and reads. It runs under `LISTING_TIMEOUT`, the limit of
/// the other login-node probe that reads the whole scenes tree (the split listing).
fn python_facts_script(python: &str, module: &str, scenes: &str, scene_ids: &[String]) -> String {
    let quoted_args = format!(
        "{} {} {} {} {}",
        shell_quote(python),
        shell_quote(module),
        shell_quote(scenes),
        shell_quote(PYTHON_FACTS_CODE),
        shell_quote(&scene_ids.join(","))
    );
    crate::ssh::bash_or_sh_module_script(
        "# coperceive-check:plan-python",
        "if [ -n \"$2\" ] && [ -n \"$MOD\" ]; then \"$MOD\" load \"$2\" >/dev/null 2>&1 </dev/null || true; fi\n\
         printf \"\\n\"\n\
         \"$1\" -B -c \"$4\" \"$3\" \"$5\"",
        &quoted_args,
        true,
    )
}

/// `time_limit` of coperceive/models/slurm.py: staging + conversion + per-sample x
/// samples, rounded up to the next 600 s (at least 600), doubled, `HH:MM:SS`.
pub(crate) fn cli_time_limit(per_sample: f64, staging: f64, conversion: f64, samples: u64) -> String {
    let estimate = staging + conversion + per_sample * samples as f64;
    let rounded = ((estimate / 600.0).ceil() as u64 * 600).max(600);
    let total = rounded * 2;
    format!("{:02}:{:02}:{:02}", total / 3600, (total % 3600) / 60, total % 60)
}

/// A Slurm time (`MM`, `MM:SS`, `HH:MM:SS`, `D-HH`, `D-HH:MM`, `D-HH:MM:SS`) in seconds;
/// None for `UNLIMITED`/`infinite` or anything else.
pub(crate) fn slurm_seconds(text: &str) -> Option<u64> {
    let text = text.trim();
    let (days, clock) = match text.split_once('-') {
        Some((days, clock)) => (days.parse::<u64>().ok()?, clock),
        None => (0, text),
    };
    let parts: Vec<u64> = clock
        .split(':')
        .map(|part| part.parse::<u64>().ok())
        .collect::<Option<Vec<u64>>>()?;
    let seconds = match (text.contains('-'), parts.as_slice()) {
        (false, [minutes]) => minutes * 60,
        (false, [minutes, seconds]) => minutes * 60 + seconds,
        (_, [hours, minutes, seconds]) => hours * 3600 + minutes * 60 + seconds,
        (true, [hours]) => hours * 3600,
        (true, [hours, minutes]) => hours * 3600 + minutes * 60,
        _ => return None,
    };
    Some(days * 86_400 + seconds)
}

/// `validate_logs_dir` of coperceive/models/slurm.py: an `#SBATCH --output`/`--error`
/// folder is read up to the first blank, so one with a space or a control character is
/// refused, as is one that is not absolute.
pub(crate) fn checked_logs_dir(logs_dir: &str) -> Result<&str, String> {
    if !logs_dir.starts_with('/')
        || logs_dir.chars().any(|ch| ch.is_whitespace() || ch.is_control())
    {
        return Err(format!(
            "The Slurm log folder {logs_dir:?} is not an absolute path without spaces or \
             control characters; #SBATCH --output/--error cannot hold it."
        ));
    }
    Ok(logs_dir)
}

/// A built-in run's log folder, as the CLI's `--slurm-logs` default: `~/logs` with the
/// cluster's HOME (read on the login node).
fn builtin_logs_dir(remote_home: Option<&str>) -> Result<String, String> {
    let home = remote_home.ok_or_else(|| {
        "The cluster did not report HOME, so the job's log folder (~/logs, where coperceive \
         model run --slurm writes it) is unknown. Check the server and try again."
            .to_string()
    })?;
    let logs = format!("{}/logs", home.trim_end_matches('/'));
    checked_logs_dir(&logs)?;
    Ok(logs)
}

/// The profile partition's discovered time limit, if discovery found one.
fn partition_max_time(entry: &ServerEntry) -> Option<String> {
    let partition = entry.profile.defaults.partition.as_deref()?.trim();
    entry
        .discovered
        .as_ref()?
        .partitions
        .iter()
        .find(|item| item.name == partition)?
        .max_time
        .clone()
        .filter(|text| slurm_seconds(text).is_some())
}

/// The selected scenes the run's python found no folder for (`MISSING=`, positions in
/// `scene_ids`), refused as `coperceive model run` refuses them when it plans the job
/// (`plan_scenes`). Nothing reported (no selection, or an answer without the line) is no
/// refusal: `model run` then refuses such an id in the job, before any model runs.
fn refuse_missing_scenes(
    scenes: &str,
    scene_ids: &[String],
    reported: Option<&String>,
) -> Result<(), String> {
    let Some(reported) = reported
        .map(|text| text.trim())
        .filter(|text| !text.is_empty())
    else {
        return Ok(());
    };
    let missing: Option<Vec<&str>> = reported
        .split(',')
        .map(|at| {
            at.parse::<usize>()
                .ok()
                .and_then(|at| scene_ids.get(at))
                .map(String::as_str)
        })
        .collect();
    match missing {
        Some(missing) => Err(format!(
            "The scenes folder {scenes} holds no scene {}, which the plan selects, so coperceive \
             model run would refuse the job. Prepare those scenes in the Library, or choose the \
             scenes folder that holds them.",
            missing.join(", ")
        )),
        None => Err(format!(
            "The cluster's python reported the selected scenes it did not find as {reported:?}, \
             which is not a list of positions in the selection. Check the server profile's \
             coperceive command."
        )),
    }
}

/// The option values of a built-in run that are spelled as a path, in the run line's order, as
/// the CLI's job spec tells them from text. The checkpoint is not among them: the plan checks
/// that file itself.
fn option_paths(values: &BTreeMap<String, serde_json::Value>, ckpt_root: &str) -> Vec<String> {
    let extras: Vec<String> = match values.get("extras") {
        Some(serde_json::Value::Array(extras)) => extras.iter().map(value_argv).collect(),
        _ => Vec::new(),
    };
    let given = extras.iter().filter_map(|text| text.split_once('=')).map(|(_, value)| value);
    std::iter::once(ckpt_root.trim())
        .chain(given)
        .filter(|value| value.starts_with(['/', '~']))
        .map(str::to_string)
        .collect()
}

/// What the cluster's coperceive answered for the repair (`REPAIR=`): the record the run will
/// keep of it, or None when it gave none. A method or an option it refuses is refused here in
/// its own words, because the job would stop for the same reason.
fn repair_answer(asked: &RepairChoice, answer: Option<&String>) -> Result<Option<RepairRecord>, String> {
    let Some(answer) = answer.and_then(|text| serde_json::from_str::<serde_json::Value>(text).ok())
    else {
        return Ok(None);
    };
    if let Some(why) = answer["refused"].as_str() {
        // One line: a line break or another control character between two words is a space.
        let why = why.replace(char::is_control, " ");
        let why = why.split_whitespace().collect::<Vec<_>>().join(" ");
        return Err(format!(
            "The cluster's coperceive refuses the repair, and the job would stop for the same \
             reason: {}.",
            why.trim_end_matches('.')
        ));
    }
    let record = serde_json::from_value::<RepairRecord>(answer).ok();
    Ok(record.filter(|record| record.name == asked.name))
}

/// Reads the run's python on the cluster for a built-in plan: sets the interpreter's
/// `package_root` (refused with control characters) and returns the CLI's `--time`
/// estimate (None, said in the check, when it cannot be computed), what the job spec records
/// of it, of the option values `paths` and of the repair, and the plan check.
fn read_python_facts(
    runner: &dyn RemoteRunner,
    choice: &BuiltinChoice,
    interpreter: &mut RunInterpreter,
    scenes: &str,
    scene_ids: &[String],
    paths: Vec<String>,
    repair: Option<&RepairChoice>,
) -> Result<(Option<String>, Option<JobFacts>, PlanCheck), String> {
    let Some(python) = interpreter.python.clone() else {
        return Ok((
            None,
            None,
            check(
                "python-facts",
                "Time estimate and PYTHONPATH",
                true,
                format!(
                    "The interpreter of {} cannot be known before the job runs, so the job \
                     exports no PYTHONPATH and there is no --time estimate: enter the walltime.",
                    interpreter.program
                ),
            ),
        ));
    };
    let module = interpreter.module.clone().unwrap_or_default();
    let asked = match repair {
        None => (!paths.is_empty()).then(|| serde_json::json!(paths).to_string()),
        Some(repair) => {
            let options: Vec<(&str, &str)> =
                repair.options.iter().filter_map(|option| option.split_once('=')).collect();
            let repair = serde_json::json!({"name": repair.name, "options": options});
            Some(serde_json::json!({"paths": paths, "repair": repair}).to_string())
        }
    };
    let result = runner
        .run(
            &python_facts_script(&python, &module, scenes, scene_ids),
            LISTING_TIMEOUT,
            asked.as_deref(),
        )
        .map_err(|error| format!("Could not run {python} on the cluster: {error}"))?;
    let values = parse_key_values(&result.stdout);
    let root = values.get("ROOT").map(|root| root.trim().to_string()).unwrap_or_default();
    if root.is_empty() {
        return Err(format!(
            "{python} on the cluster could not import coperceive, so coperceive model run could \
             not start with it either: {}. Check the server profile's coperceive command.",
            result.stderr.trim()
        ));
    }
    if root.chars().any(char::is_control) || !root.starts_with('/') {
        return Err(format!(
            "{python} reports its coperceive under {root:?}, which is not an absolute path \
             without control characters, so it cannot be written as the job's PYTHONPATH."
        ));
    }
    refuse_missing_scenes(scenes, scene_ids, values.get("MISSING"))?;
    let repair = match repair {
        Some(asked) => repair_answer(asked, values.get("REPAIR"))?,
        None => None,
    };
    interpreter.package_root = Some(root.clone());
    let samples = values.get("SAMPLES").and_then(|text| text.trim().parse::<u64>().ok());
    let mut order: Vec<String> = Vec::new();
    choice.visit(&choice.key, &mut Vec::new(), &mut order)?;
    let number = |value: &Option<serde_json::Number>| value.as_ref().and_then(serde_json::Number::as_f64);
    let models: Option<Vec<ModelSeconds>> = order
        .iter()
        .map(|key| {
            let model = if key == &choice.key { &choice.model } else { choice.models.get(key)? };
            Some(ModelSeconds {
                model: key.clone(),
                staging_s: number(&model.staging_seconds).unwrap_or(0.0),
                conversion_s: number(&model.conversion_seconds).unwrap_or(0.0),
                per_sample_s: number(&model.seconds_per_sample)?,
            })
        })
        .collect();
    let estimate = match (&models, samples) {
        (Some(models), Some(samples)) => {
            let (per, staging, conversion) = models.iter().fold((0.0, 0.0, 0.0), |sums, part| {
                (sums.0 + part.per_sample_s, sums.1 + part.staging_s, sums.2 + part.conversion_s)
            });
            Some((cli_time_limit(per, staging, conversion, samples), samples))
        }
        _ => None,
    };
    let kinds: Vec<&str> =
        values.get("KINDS").map(|text| text.trim().split(',').collect()).unwrap_or_default();
    let facts = JobFacts {
        coperceive_commit: values.get("COMMIT").filter(|text| is_commit(text)).cloned(),
        samples,
        models: models.unwrap_or_default(),
        // One answer for each path that was asked about, else none of them is known.
        option_paths: if kinds.len() == paths.len() {
            paths.into_iter().zip(kinds.into_iter().map(str::to_string)).collect()
        } else {
            Vec::new()
        },
        repair,
    };
    let detail = match &estimate {
        Some((limit, samples)) => format!(
            "{python} imports coperceive from {root} (the job's PYTHONPATH). --time {limit}, as \
             coperceive model run --slurm estimates it from the manifest's resources over \
             {samples} samples."
        ),
        None => format!(
            "{python} imports coperceive from {root} (the job's PYTHONPATH). No --time estimate: \
             {}; enter the walltime.",
            if samples.is_none() {
                "the scenes could not be counted on the cluster"
            } else {
                "the cluster's model list does not report the model's timing resources"
            }
        ),
    };
    Ok((
        estimate.map(|(limit, _)| limit),
        Some(facts),
        check("python-facts", "Time estimate and PYTHONPATH", true, detail),
    ))
}

/// The plan's record of the interpreter check.
fn interpreter_plan_check(interpreter: &RunInterpreter) -> PlanCheck {
    let detail = match (&interpreter.python, &interpreter.module) {
        (Some(python), Some(module)) => format!(
            "{python} runs coperceive; its venv's pyvenv.cfg names {module}, which the job \
             loads right after module purge."
        ),
        (Some(python), None) => format!(
            "{python} runs coperceive; it is not in a venv with a pyvenv.cfg, so the job \
             loads no python module for it."
        ),
        (None, _) => format!(
            "The interpreter of {} cannot be known before the job runs; environment.json \
             records python3.",
            interpreter.program
        ),
    };
    check("interpreter", "Interpreter and its module", true, detail)
}

fn read_file_script(path: &str) -> String {
    format!(
        "sh -c '# coperceive-check:plan-read\ncat -- \"$1\"' sh {}",
        shell_quote(path)
    )
}

fn write_plan_script(final_path: &str) -> String {
    format!(
        "sh -c '# coperceive-check:plan-write\n\
         set -e\n\
         umask 077\n\
         mkdir -p -- \"$(dirname -- \"$1\")\"\n\
         cat > \"$1.tmp\"\n\
         chmod 600 -- \"$1.tmp\"\n\
         mv -- \"$1.tmp\" \"$1\"' sh {}",
        shell_quote(final_path)
    )
}

fn parse_key_values(output: &str) -> BTreeMap<String, String> {
    let mut values = BTreeMap::new();
    for line in output.lines() {
        if let Some((key, value)) = line.split_once('=') {
            values.insert(key.trim().to_string(), value.trim().to_string());
        }
    }
    values
}

fn artifact_from_check(path: &str, values: &BTreeMap<String, String>) -> PlanArtifact {
    let exists = values.get("EXISTS").map(String::as_str) == Some("1");
    let is_dir = values.get("ISDIR").map(String::as_str) == Some("1");
    PlanArtifact {
        path: path.to_string(),
        sha256: values
            .get("SHA256")
            .map(|value| value.trim().trim_start_matches('\\').to_string())
            .filter(|value| !value.is_empty()),
        kind: if !exists {
            "missing".to_string()
        } else if is_dir {
            "folder".to_string()
        } else {
            "file".to_string()
        },
        real_path: values
            .get("REALPATH")
            .map(|value| value.trim().to_string())
            .filter(|value| !value.is_empty()),
        listing_sha256: values
            .get("LISTING_SHA256")
            .map(|value| value.trim().to_string())
            .filter(|value| is_dir && value.len() == 64),
        file_count: values
            .get("FILES")
            .filter(|_| is_dir)
            .and_then(|value| value.trim().parse::<u64>().ok()),
    }
}

/// Runs one bounded remote read and appends a plain-language check.
fn run_check(
    runner: &dyn RemoteRunner,
    checks: &mut Vec<PlanCheck>,
    name: &str,
    label: &str,
    remote_cmd: &str,
    timeout: Duration,
) -> Result<Option<BTreeMap<String, String>>, String> {
    let started = std::time::Instant::now();
    match runner.run(remote_cmd, timeout, None) {
        Ok(result) if result.success => {
            checks.push(PlanCheck {
                name: name.to_string(),
                label: label.to_string(),
                ok: true,
                not_checked: false,
                detail: String::new(),
                hint: None,
                duration_ms: started.elapsed().as_millis() as u64,
            });
            Ok(Some(parse_key_values(&result.stdout)))
        }
        Ok(result) => {
            let detail = if result.stderr.trim().is_empty() {
                result.stdout.trim().to_string()
            } else {
                result.stderr.trim().to_string()
            };
            checks.push(PlanCheck {
                name: name.to_string(),
                label: label.to_string(),
                ok: false,
                not_checked: false,
                detail: format!("The cluster returned: {detail}"),
                hint: Some(
                    "Check that the path exists and that your account may read it, then try again."
                        .to_string(),
                ),
                duration_ms: started.elapsed().as_millis() as u64,
            });
            Ok(None)
        }
        Err(error) => {
            checks.push(PlanCheck {
                name: name.to_string(),
                label: label.to_string(),
                ok: false,
                not_checked: false,
                detail: error,
                hint: Some(
                    "The cluster did not answer in time. Check the VPN and your connection, then \
                     try again."
                        .to_string(),
                ),
                duration_ms: started.elapsed().as_millis() as u64,
            });
            Ok(None)
        }
    }
}

/// Expands one profile root against the remote `$HOME` the same safe way as a
/// picked path: `~` becomes HOME and `~/x` becomes HOME/x.
fn expand_root_with_home(root: &str, remote_home: Option<&str>) -> String {
    match remote_home {
        Some(home) if root == "~" => home.to_string(),
        Some(home) => root
            .strip_prefix("~/")
            .map(|rest| format!("{home}/{rest}"))
            .unwrap_or_else(|| root.to_string()),
        None => root.to_string(),
    }
}

/// Reads the remote login node's HOME once for path/root expansion. Bounded and
/// read-only; a server without HOME simply gets no expansion.
fn remote_home(runner: &dyn RemoteRunner) -> Option<String> {
    let result = runner.run(PLAN_ENV_SCRIPT, ENVIRONMENT_TIMEOUT, None).ok()?;
    if !result.success {
        return None;
    }
    let values = parse_key_values(&result.stdout);
    values
        .get("HOME")
        .map(|home| home.trim().to_string())
        .filter(|home| home.starts_with('/'))
}

fn real_path_inside_roots(
    profile: &ServerProfile,
    real_path: &str,
    remote_home: Option<&str>,
) -> bool {
    let roots: Vec<String> = profile
        .data_roots
        .iter()
        .chain(profile.code_roots.iter())
        .map(|root| expand_root_with_home(root, remote_home))
        .filter_map(|root| normalise_path(&root, "profile root").ok())
        .collect();
    if real_path.starts_with('/') {
        normalise_path(real_path, "real path")
            .map(|normalised| roots.iter().any(|root| is_under(&normalised, root)))
            .unwrap_or(false)
    } else {
        // A `~`-based real path only remains when HOME was unavailable; compare
        // its tail against the roots' tails.
        let tail = real_path.trim_start_matches('~');
        roots.iter().any(|root| {
            let root = root.trim_start_matches('~');
            !root.is_empty() && (tail == root || tail.starts_with(&format!("{root}/")))
        })
    }
}

/// Checks that the environment's interpreter/image is inside the profile's
/// allowed roots (or clearly explains why it is refused).
pub fn validate_environment_roots(
    profile: &ServerProfile,
    environment: &EnvironmentSetup,
) -> Result<(), String> {
    environment.validate()?;
    match environment.kind {
        EnvironmentKind::Conda | EnvironmentKind::Venv => {
            if let Some(interpreter) = environment
                .interpreter
                .as_deref()
                .filter(|value| !value.trim().is_empty())
            {
                validate_path_in_roots(profile, interpreter, "python interpreter").map_err(
                    |error| {
                        format!(
                            "{error} Add the interpreter's folder to the profile's code                              folders, or use an interpreter inside them."
                        )
                    },
                )?;
            }
        }
        EnvironmentKind::Container => {
            if let Some(image) = environment
                .container_image
                .as_deref()
                .filter(|value| !value.trim().is_empty())
            {
                validate_path_in_roots(profile, image, "container image").map_err(|error| {
                    format!(
                        "{error} Add the image's folder to the profile's code folders, or use an                          image inside them."
                    )
                })?;
            }
        }
        EnvironmentKind::Modules | EnvironmentKind::None => {}
    }
    Ok(())
}

/// One GPU of the partition's detected type for a model evaluation. Light jobs
/// (contract check, viewer, scan) never use this. A CPU-only partition gets no
/// GRES; the UI says so.
fn default_eval_gres(entry: &ServerEntry) -> Option<String> {
    let partition_name = entry.profile.defaults.partition.as_deref()?.trim();
    if partition_name.is_empty() {
        return None;
    }
    let partition = entry
        .discovered
        .as_ref()?
        .partitions
        .iter()
        .find(|partition| partition.name == partition_name)?;
    let gpu = partition.gpu_types.first()?;
    Some(if gpu == "gpu" {
        "gpu:1".to_string()
    } else {
        format!("gpu:{gpu}:1")
    })
}

/// Which of the two dedicated pickers a pipeline needs. Builtin model plugins
/// always need a checkpoint and a split; a custom pipeline only when its own
/// registration declares the matching argument role.
fn required_plan_artifacts(source: &str, pipeline: &PipelineSpec) -> (bool, bool) {
    let builtin = source == "builtin";
    let checkpoint = builtin
        || pipeline
            .arguments
            .iter()
            .any(|argument| argument.role == ArgumentRole::Checkpoint);
    let split = builtin
        || pipeline
            .arguments
            .iter()
            .any(|argument| argument.role == ArgumentRole::TestData);
    (checkpoint, split)
}

/// The installed plugin and model a built-in plan runs, read from the cluster.
#[derive(Debug, Clone)]
struct BuiltinChoice {
    plugin: String,
    key: String,
    manifest: String,
    modules: Vec<String>,
    model: BuiltinModel,
    /// Every model of the plugin, for the run's `depends_on` closure.
    models: BTreeMap<String, BuiltinModel>,
}

impl BuiltinChoice {
    /// What the model reads from a frame, as the cluster lists it (its zoo block repeats the
    /// manifest's `inputs.modalities`); None from a listing that does not say.
    fn modalities(&self) -> Option<&[String]> {
        self.model.zoo.as_ref().map(|zoo| zoo.modalities.as_slice())
    }

    fn takes_checkpoint(&self) -> bool {
        self.model.options.iter().any(|option| option == "checkpoint")
    }

    /// Whether the model declares the required `ckpt_root` parameter (Griffin's released
    /// checkpoints root). The app materialises it as a plan field, like the raw root.
    fn declares_ckpt_root(&self) -> bool {
        self.model.options.iter().any(|option| option == "ckpt_root")
    }

    /// Whether the model reads raw files. `model list --json` reports `raw_inputs` from
    /// the manifest's `inputs.raw`. A listing that omits the field keeps the raw root
    /// required, which is what every plan did before that field existed.
    fn needs_raw_root(&self) -> bool {
        self.model.raw_inputs.unwrap_or(true)
    }

    /// Model options exactly as the manifest declares them: a checkpoint only when the
    /// model has a `checkpoint` option, and every extra `K=V` a declared key. The CLI's
    /// `check_options` would refuse anything else on the node, after the job queued.
    fn check_options(
        &self,
        checkpoint: &str,
        ckpt_root: &str,
        values: &BTreeMap<String, serde_json::Value>,
    ) -> Result<(), String> {
        let declared = if self.model.options.is_empty() {
            "none".to_string()
        } else {
            self.model.options.join(", ")
        };
        // ckpt_root has no default in the manifest: it must be given for a model that
        // declares it, and is not invented from any site path when it is missing.
        if self.declares_ckpt_root() && ckpt_root.trim().is_empty() {
            return Err(format!(
                "The model {} {} needs the ckpt_root parameter (the released checkpoints root): choose it on the cluster before checking the plan. It is the folder that holds griffin_50scenes_25m.",
                self.plugin, self.key
            ));
        }
        if !self.declares_ckpt_root() && !ckpt_root.trim().is_empty() {
            return Err(format!(
                "The model {} {} has no ckpt_root option in its manifest. Clear the checkpoint root field and check the plan again. Options it declares: {declared}.",
                self.plugin, self.key
            ));
        }
        if !self.takes_checkpoint() && !checkpoint.trim().is_empty() {
            return Err(format!(
                "The model {} {} has no checkpoint option in its manifest (it loads its own \
                 weights), so it cannot take the checkpoint {}. Clear the checkpoint field and \
                 check the plan again. Options it declares: {declared}.",
                self.plugin,
                self.key,
                checkpoint.trim()
            ));
        }
        if let Some(serde_json::Value::Array(extras)) = values.get("extras") {
            for extra in extras {
                let text = value_argv(extra);
                let key = text.split_once('=').map(|(key, _)| key.trim()).unwrap_or("");
                if key.is_empty() {
                    return Err(format!("The model option {text:?} must be KEY=VALUE."));
                }
                if key == "checkpoint" || !self.model.options.iter().any(|option| option == key) {
                    return Err(format!(
                        "The model {} {} has no option {key:?} in its manifest. Options it \
                         declares: {declared}.",
                        self.plugin, self.key
                    ));
                }
            }
        }
        Ok(())
    }

    /// The GPU request, exactly as `plan_sbatch` makes it (coperceive/models/slurm.py): a
    /// model whose manifest says `gpu: false` asks for none, one that says `gpu: true`
    /// asks for `gpu:1`. The type is never taken from discovery: the manifest's
    /// `--constraint` picks it, and on a partition with several types (`a100` and `a40`)
    /// a typed GRES could contradict that constraint and fit no node. A partition
    /// discovery found without any GPU is refused, so a GPU model never runs on a CPU
    /// node unnoticed.
    fn gres(&self, entry: &ServerEntry) -> Result<Option<String>, String> {
        if !self.model.gpu {
            return Ok(None);
        }
        let partition = entry.profile.defaults.partition.as_deref().unwrap_or("").trim();
        let discovered = entry
            .discovered
            .as_ref()
            .and_then(|server| server.partitions.iter().find(|item| item.name == partition));
        match discovered {
            Some(found)
                if !found.gpu_types.is_empty()
                    || found.gres.as_deref().is_some_and(|gres| gres.contains("gpu")) =>
            {
                Ok(Some("gpu:1".to_string()))
            }
            Some(_) => Err(format!(
                "The model {} {} needs a GPU (gpu: true in its manifest), but the server's \
                 discovery found no GPU on partition {partition:?}. Choose a GPU partition in \
                 the server profile, or check the server again if it has GPUs now.",
                self.plugin, self.key
            )),
            None => Ok(Some("gpu:1".to_string())),
        }
    }

    /// The manifest's modules (Griffin's CUDA). `plan_sbatch` writes `module purge` and
    /// loads them whatever the interpreter is: on a modules profile after the profile's
    /// own modules (its interpreter's), on a conda, venv or plain profile as the only
    /// modules (`environment_lines` writes them for a built-in model). A container
    /// brings its own libraries and loads none.
    fn environment(&self, mut environment: EnvironmentSetup) -> EnvironmentSetup {
        match environment.kind {
            EnvironmentKind::Modules => {
                for module in &self.modules {
                    if !environment.modules.contains(module) {
                        environment.modules.push(module.clone());
                    }
                }
            }
            EnvironmentKind::Conda | EnvironmentKind::Venv | EnvironmentKind::None => {
                environment.modules = self.modules.clone();
            }
            EnvironmentKind::Container => {}
        }
        environment
    }

    /// What the manifest asks of the job: the model's GPU, CPUs, memory and constraint,
    /// and the transient artefacts of the model and of every model it depends on (each
    /// once, dependencies first), as `plan_sbatch` and `work_copy_filter` use them. A
    /// dependency loop is refused: `model_closure` would visit each model once, but no
    /// order runs a loop's models after their dependencies.
    fn resources(&self) -> Result<ModelResources, String> {
        let mut order: Vec<String> = Vec::new();
        self.visit(&self.key, &mut Vec::new(), &mut order)?;
        let transient_artifacts = order
            .iter()
            .flat_map(|key| {
                let model = if key == &self.key { Some(&self.model) } else { self.models.get(key) };
                model
                    .map(|model| model.transient_artifacts.clone())
                    .unwrap_or_default()
                    .into_iter()
                    .map(move |name| format!("{key}/{name}"))
            })
            .collect();
        Ok(ModelResources {
            gpu: self.model.gpu,
            cpus: self.model.cpus,
            memory_gb: self.model.memory_gb,
            transient_artifacts,
            constraint: self
                .model
                .slurm_constraint
                .clone()
                .filter(|constraint| !constraint.trim().is_empty()),
        })
    }

    /// Depth-first over `depends_on`: `visiting` holds the models being visited, so a
    /// model met again before it is done closes a loop.
    fn visit(
        &self,
        key: &str,
        visiting: &mut Vec<String>,
        order: &mut Vec<String>,
    ) -> Result<(), String> {
        if order.iter().any(|done| done == key) {
            return Ok(());
        }
        if let Some(at) = visiting.iter().position(|open| open == key) {
            let mut cycle = visiting[at..].to_vec();
            cycle.push(key.to_string());
            return Err(format!(
                "The models of the plugin {} depend on each other in a loop ({}), so no model \
                 can run first. Fix depends_on in the plugin's manifest, then reload the \
                 pipeline list.",
                self.plugin,
                cycle.join(" -> ")
            ));
        }
        visiting.push(key.to_string());
        let depends_on = if key == self.key {
            self.model.depends_on.clone()
        } else {
            self.models.get(key).map(|model| model.depends_on.clone()).unwrap_or_default()
        };
        for dependency in &depends_on {
            self.visit(dependency, visiting, order)?;
        }
        visiting.pop();
        order.push(key.to_string());
        Ok(())
    }
}

/// The login node's `module` command, for a built-in model's manifest modules on a
/// profile that is not a modules profile.
fn manifest_modules_check(module_available: bool, modules: &[String]) -> PlanCheck {
    with_hint(
        check(
            "env-manifest-modules",
            "Model modules",
            module_available,
            if module_available {
                format!("The model's manifest loads: {}.", modules.join(", "))
            } else {
                format!(
                    "The model's manifest needs the modules {}, but no `module` command was \
                     found on the login node.",
                    modules.join(", ")
                )
            },
        ),
        "The job loads the manifest's modules (module purge, then module load), as \
         coperceive model run --slurm does.",
    )
}

/// Finds `plugin`'s `model` in the cluster's `coperceive model list --json`.
fn resolve_builtin_model(
    runner: &dyn RemoteRunner,
    entry: &ServerEntry,
    plugin: &str,
    model: &str,
) -> Result<BuiltinChoice, String> {
    let plugins = read_builtin_plugins(runner, entry)?;
    let found = plugins
        .into_iter()
        .find(|item| item.name == plugin)
        .ok_or_else(|| {
            format!(
                "The installed pipeline {plugin:?} is no longer on the cluster. Reload the \
                 pipeline list and rebuild the plan."
            )
        })?;
    let manifest = found
        .manifest
        .clone()
        .filter(|path| path.starts_with('/'))
        .ok_or_else(|| {
            format!(
                "This built-in model has no pipeline manifest. Reinstall the model or choose a \
                 custom pipeline.{}",
                found
                    .error
                    .as_deref()
                    .map(|error| format!(" The cluster said: {error}"))
                    .unwrap_or_default()
            )
        })?;
    let spec = found.models.get(model).cloned().ok_or_else(|| {
        format!(
            "The plugin {plugin} has no model {model:?}; its manifest lists: {}.",
            found.models.keys().cloned().collect::<Vec<_>>().join(", ")
        )
    })?;
    Ok(BuiltinChoice {
        plugin: plugin.to_string(),
        key: model.to_string(),
        manifest,
        modules: found.modules,
        model: spec,
        models: found.models,
    })
}

/// Builds and checks a run plan. Remote work is read-only and bounded; nothing is
/// submitted.
pub fn build_run_plan(
    runner: &dyn RemoteRunner,
    entry: &ServerEntry,
    request: &RunPlanRequest,
) -> Result<RunPlan, String> {
    let profile = &entry.profile;
    profile.validate()?;
    let request = &with_code(request, &profile.results_root)?;
    let mut pipeline = request.pipeline.clone();
    if !pipeline.script.starts_with('/') && !pipeline.script.starts_with('~') {
        let root = profile
            .code_roots
            .first()
            .or_else(|| profile.data_roots.first())
            .ok_or_else(|| {
                "Add a code folder or a data folder to the server profile before registering a                  pipeline script."
                    .to_string()
            })?;
        pipeline.script = format!(
            "{}/{}",
            root.trim_end_matches('/'),
            pipeline.script.trim_start_matches('/')
        );
    }
    pipeline.validate()?;
    profile.validate_pipeline_script(&pipeline.script)?;
    validate_path_arguments(profile, &pipeline, &request.values)?;
    let builtin = request.pipeline_source == "builtin";
    let builtin_choice = if builtin {
        // The cluster's `model list --json` is the authority on the manifest (the
        // client's plugin_manifest is never used), so it is read first: a cluster too old
        // to report one, or a plugin whose manifest cannot be read, is named with the
        // cluster's own reason instead of a generic "no manifest".
        if request.model.trim().is_empty() {
            return Err("Choose the model from the plugin manifest before checking the plan.".to_string());
        }
        let choice = resolve_builtin_model(
            runner,
            entry,
            request.pipeline.name.trim(),
            request.model.trim(),
        )?;
        choice.check_options(&request.checkpoint, &request.ckpt_root, &request.values)?;
        // A dependency loop in the manifest is refused before any other check.
        choice.resources()?;
        Some(choice)
    } else {
        None
    };
    let (needs_checkpoint, needs_split) = match &builtin_choice {
        Some(choice) => (choice.takes_checkpoint(), true),
        None => required_plan_artifacts(&request.pipeline_source, &pipeline),
    };
    if needs_checkpoint {
        let folders = checkpoint_folders(profile);
        validate_path_in_roots(&folders, &request.checkpoint, "checkpoint")?;
    }
    if needs_split {
        validate_path_in_roots(profile, &request.split, "split")?;
    }
    let gres = match &builtin_choice {
        Some(choice) => choice.gres(entry)?,
        None => default_eval_gres(entry),
    };
    let plugin_python = if builtin { requested_plugin_python(&request.plugin_python)? } else { String::new() };
    let eval_preset = requested_eval_preset(&request.eval_preset, builtin && request.evaluate)?;
    let selection = builtin_selection(request, builtin)?;
    if let Some(choice) = &builtin_choice {
        check_repair_reads(selection.repair.as_ref(), choice.modalities())?;
    }
    let (capture_features, capture_max_bytes) =
        requested_capture(request.capture_features, request.capture_max_bytes, builtin)?;
    if builtin {
        let eval_protocol = request.eval_protocol.trim();
        if !EVAL_PROTOCOLS.contains(&eval_protocol) {
            return Err(format!(
                "Choose the AP protocol for this run: one of {}.",
                EVAL_PROTOCOLS.join(", ")
            ));
        }
        let raw = request.raw_root.trim();
        let needs_raw = builtin_choice
            .as_ref()
            .map(|choice| choice.needs_raw_root())
            .unwrap_or(true);
        if needs_raw && raw.is_empty() {
            return Err("Choose the raw root on the cluster before checking the plan.".to_string());
        }
        // Optional when the model declares no inputs.raw: an empty one leaves --raw-root
        // out of the job script, as the CLI does. A given path is still confined.
        if !raw.is_empty() {
            validate_path_in_roots(profile, raw, "raw root")?;
        }
        // The media root is optional, as the CLI's repeatable --media-root is: an empty
        // one leaves the flag out of the job script instead of passing an empty path.
        let media = request.media_root.trim();
        if !media.is_empty() {
            validate_path_in_roots(profile, media, "media root")?;
        }
        if !request.ckpt_root.trim().is_empty() {
            validate_path_in_roots(profile, request.ckpt_root.trim(), "ckpt root")?;
        }
    }
    validate_plan_destinations(profile)?;

    let plan_id = new_plan_id();
    let base = profile.results_root.trim_end_matches('/').to_string();
    let output_dir = format!("{base}/runs/{plan_id}");
    let (environment, overridden, env_note) =
        resolve_environment(profile, &pipeline, request.environment_override.as_ref());
    let environment = match &builtin_choice {
        Some(choice) => choice.environment(environment),
        None => environment,
    };
    validate_environment_roots(profile, &environment)?;
    environment.validate()?;

    let mut checks: Vec<PlanCheck> = Vec::new();
    let own = own_code(runner, request, builtin_choice.as_ref(), &plugin_python, &mut checks)?;
    let plugin_python = own.as_ref().map_or(plugin_python, |own| own.plugin_python.clone());

    // 1. Checkpoint and split: existence, readability, sha256 and symlink escape.
    let checkpoint_values = if needs_checkpoint {
        run_check(
            runner,
            &mut checks,
            "checkpoint",
            "Checkpoint",
            &path_check_script(&request.checkpoint),
            CHECK_TIMEOUT,
        )?
    } else {
        None
    };
    let split_values = if needs_split {
        run_check(
            runner,
            &mut checks,
            "split",
            "Test split",
            &split_check_script(&request.split),
            LISTING_TIMEOUT,
        )?
    } else {
        None
    };
    for values in [checkpoint_values.as_ref(), split_values.as_ref()]
        .into_iter()
        .flatten()
    {
        if let Some(error) = path_check_error(values) {
            return Err(error);
        }
    }
    let checkpoint = if needs_checkpoint {
        artifact_from_check(
            &request.checkpoint,
            checkpoint_values.as_ref().unwrap_or(&BTreeMap::new()),
        )
    } else {
        PlanArtifact::default()
    };
    let split = if needs_split {
        artifact_from_check(
            &request.split,
            split_values.as_ref().unwrap_or(&BTreeMap::new()),
        )
    } else {
        PlanArtifact::default()
    };
    // Fail closed when the cluster cannot resolve the real path: a symlink escape
    // must never be waved through because realpath/readlink was missing.
    for (artifact, what) in [(&checkpoint, "checkpoint"), (&split, "test split")] {
        if !artifact.path.is_empty() && artifact.kind != "missing" && artifact.real_path.is_none() {
            return Err(format!(
                "The cluster did not report where the {what} resolves to, so coperceive cannot \
                 check that it stays inside your folders. Choose a path inside the profile's \
                 folders, or ask your administrators for a shell with realpath/readlink -f."
            ));
        }
    }

    let remote_home = remote_home(runner);
    if needs_checkpoint {
    if checkpoint.kind == "missing" {
        checks.push(check(
            "checkpoint-exists",
            "Checkpoint exists",
            false,
            format!("No file at {}.", request.checkpoint),
        ));
        if let Some(last) = checks.last_mut() {
            last.hint =
                Some("Type the checkpoint path exactly as it appears on the cluster.".to_string());
        }
    } else if checkpoint.sha256.is_some() {
        checks.push(check(
            "checkpoint-sha",
            "Checkpoint sha256",
            true,
            format!("sha256 {}", checkpoint.sha256.clone().unwrap_or_default()),
        ));
    } else if checkpoint.kind == "folder" {
        checks.push(with_hint(
            check(
                "checkpoint-sha",
                "Checkpoint sha256",
                false,
                "The checkpoint path is a folder; choose the checkpoint file itself.",
            ),
            "A checkpoint must be a file so its sha256 can be recorded.",
        ));
    } else {
        checks.push(with_hint(
            check(
                "checkpoint-sha",
                "Checkpoint sha256",
                false,
                "Could not read the checkpoint file's checksum.",
            ),
            "Check that the file is readable by your account.",
        ));
    }

    if let Some(real_path) = &checkpoint.real_path {
        let folders = checkpoint_folders(profile);
        let ok = real_path_inside_roots(&folders, real_path, remote_home.as_deref());
        checks.push(with_hint(
            check(
                "checkpoint-roots",
                "Checkpoint stays inside your folders",
                ok,
                if ok {
                    format!("Resolved to {real_path}.")
                } else {
                    format!("Resolved to {real_path}, outside the profile's data and code folders.")
                },
            ),
            "Symlinks that point outside the server profile are refused.",
        ));
        if !ok {
            let given = &request.checkpoint;
            return Err(checkpoint_elsewhere(profile, given, real_path));
        }
    }

    }

    if needs_split {
    if split.kind == "missing" {
        checks.push(check(
            "split-exists",
            "Test split exists",
            false,
            format!("No file or folder at {}.", request.split),
        ));
    } else if split.sha256.is_some() {
        checks.push(check(
            "split-sha",
            "Test split sha256",
            true,
            format!("sha256 {}", split.sha256.clone().unwrap_or_default()),
        ));
    } else if split.kind == "folder" {
        let ok = split.is_fingerprinted();
        checks.push(with_hint(
            check(
                "split-sha",
                "Test split fingerprint",
                ok,
                match (&split.listing_sha256, split.file_count) {
                    (Some(listing), Some(files)) if ok => format!(
                        "A folder of {files} file(s); its listing (path and size of every file) \
                         has sha256 {listing}."
                    ),
                    _ => "The split folder lists no files, so it cannot be fingerprinted."
                        .to_string(),
                },
            ),
            "A folder is recorded by the sha256 of its file listing; the save and the submit \
             check it again.",
        ));
    } else {
        checks.push(with_hint(
            check(
                "split-sha",
                "Test split sha256",
                false,
                "Could not read the split file's checksum.",
            ),
            "A split file gives a verifiable sha256.",
        ));
    }
    if let Some(real_path) = &split.real_path {
        let ok = real_path_inside_roots(profile, real_path, remote_home.as_deref());
        checks.push(with_hint(
            check(
                "split-roots",
                "Test split stays inside your folders",
                ok,
                if ok {
                    format!("Resolved to {real_path}.")
                } else {
                    format!("Resolved to {real_path}, outside the profile's data and code folders.")
                },
            ),
            "Symlinks that point outside the server profile are refused.",
        ));
        if !ok {
            return Err(format!(
                "The test split resolves to {real_path}, which is outside this server's data and \
                 code folders. Pick a split inside them."
            ));
        }
    }

    }

    // 2. The interpreter that runs a built-in model and its python module (the job
    //    loads it after module purge), then the environment pieces on the login node.
    let (environment, run_interpreter, time_estimate, job_facts) = match &builtin_choice {
        Some(choice) if environment.kind != EnvironmentKind::Container => {
            let mut found = read_run_interpreter(runner, profile, &environment)?;
            checks.push(interpreter_plan_check(&found));
            let (estimate, facts, checked) = read_python_facts(
                runner,
                choice,
                &mut found,
                &request.split,
                &selection.scene_ids,
                option_paths(&request.values, &request.ckpt_root),
                selection.repair.as_ref(),
            )?;
            checks.push(checked);
            (with_interpreter_module(environment, &found), Some(found), estimate, facts)
        }
        _ => (environment, None, None, None),
    };
    let env_values = run_check(
        runner,
        &mut checks,
        "environment",
        "Environment pieces",
        PLAN_ENV_SCRIPT,
        ENVIRONMENT_TIMEOUT,
    )?
    .unwrap_or_default();
    let module_available = module_available(&env_values);
    let container_available = !env_values
        .get("APPTAINER")
        .unwrap_or(&String::new())
        .is_empty()
        || !env_values
            .get("SINGULARITY")
            .unwrap_or(&String::new())
            .is_empty();
    if builtin
        && matches!(
            environment.kind,
            EnvironmentKind::Conda | EnvironmentKind::Venv | EnvironmentKind::None
        )
        && !environment.modules.is_empty()
    {
        checks.push(manifest_modules_check(module_available, &environment.modules));
    }
    match environment.kind {
        EnvironmentKind::Modules => {
            let has_modules = !environment.modules.is_empty();
            checks.push(with_hint(
                check(
                    "env-modules",
                    "Module system",
                    module_available && has_modules,
                    if module_available {
                        format!("Modules: {}.", environment.modules.join(", "))
                    } else {
                        "No `module` command was found on the login node.".to_string()
                    },
                ),
                "The run needs its modules on compute nodes too. Change the environment if the \
                 cluster uses a different setup.",
            ));
        }
        EnvironmentKind::Conda | EnvironmentKind::Venv => {
            let interpreter = environment.interpreter.clone().unwrap_or_default();
            let exec_ok = if interpreter.is_empty() {
                false
            } else {
                let values = run_check(
                    runner,
                    &mut checks,
                    "env-python",
                    "Python interpreter",
                    &path_check_script(&interpreter),
                    CHECK_TIMEOUT,
                )?
                .unwrap_or_default();
                if let Some(error) = path_check_error(&values) {
                    return Err(error);
                }
                values.get("EXEC").map(String::as_str) == Some("1")
            };
            checks.push(with_hint(
                check(
                    "env-python-exec",
                    "Python interpreter is executable",
                    exec_ok,
                    if exec_ok {
                        format!("{interpreter} is executable.")
                    } else {
                        format!("{interpreter} is not executable on the login node.")
                    },
                ),
                "Choose the environment's python path in the server profile or override it for \
                 this plan.",
            ));
        }
        EnvironmentKind::Container => {
            let image = environment.container_image.clone().unwrap_or_default();
            let image_values = if image.is_empty() {
                BTreeMap::new()
            } else {
                run_check(
                    runner,
                    &mut checks,
                    "env-image",
                    "Container image",
                    &path_check_script(&image),
                    CHECK_TIMEOUT,
                )?
                .unwrap_or_default()
            };
            if let Some(error) = path_check_error(&image_values) {
                return Err(error);
            }
            checks.push(with_hint(
                check(
                    "env-container",
                    "Container runtime and image",
                    container_available
                        && image_values.get("EXISTS").map(String::as_str) == Some("1"),
                    format!(
                        "{}{}",
                        if container_available {
                            "Apptainer/Singularity found. "
                        } else {
                            "No Apptainer/Singularity found on the login node. "
                        },
                        if image_values.get("EXISTS").map(String::as_str) == Some("1") {
                            format!("Image {image} exists.")
                        } else {
                            format!("Image {image} was not found.")
                        }
                    ),
                ),
                "Choose an image inside the profile's folders, and make sure the cluster provides \
                 Apptainer or Singularity.",
            ));
        }
        EnvironmentKind::None => {
            checks.push(check(
                "env-none",
                "Environment",
                true,
                "No module/conda/container setup is needed.".to_string(),
            ));
        }
    }

    // 3. coperceive on the cluster.
    let started = std::time::Instant::now();
    checks.push(coperceive_plan_check(&ask_coperceive(runner, entry), started));

    // 4. Scratch template and results root sanity.
    let started = std::time::Instant::now();
    match runner.run(
        &plan_folders_script(&profile.scratch_template, &profile.results_root),
        CHECK_TIMEOUT,
        None,
    ) {
        Ok(result) if result.success => {
            let values = parse_key_values(&result.stdout);
            checks.push(PlanCheck {
                duration_ms: started.elapsed().as_millis() as u64,
                ..scratch_plan_check(&profile.scratch_template, &values)
            });
            checks.push(PlanCheck {
                name: "results".to_string(),
                label: "Shared results folder".to_string(),
                ok: values.get("RESULTS_OK").map(String::as_str) == Some("1"),
                not_checked: false,
                detail: format!("{}.", profile.results_root),
                hint: if values.get("RESULTS_OK").map(String::as_str) == Some("1") {
                    None
                } else {
                    Some(
                        "The results folder must already exist and be writable for your account."
                            .to_string(),
                    )
                },
                duration_ms: started.elapsed().as_millis() as u64,
            });
        }
        Ok(result) => checks.push(with_hint(
            PlanCheck {
                name: "scratch".to_string(),
                label: "Scratch and results folders".to_string(),
                ok: false,
                not_checked: false,
                detail: format!(
                    "The cluster could not check the folders. {}",
                    result.stderr.trim()
                ),
                hint: Some("Check that the login node can read the profile's folders.".to_string()),
                duration_ms: started.elapsed().as_millis() as u64,
            },
            "Nothing was created on the cluster.",
        )),
        Err(error) => checks.push(with_hint(
            PlanCheck {
                name: "scratch".to_string(),
                label: "Scratch and results folders".to_string(),
                ok: false,
                not_checked: false,
                detail: error,
                hint: None,
                duration_ms: started.elapsed().as_millis() as u64,
            },
            "The cluster did not answer in time.",
        )),
    }

    // 5. Typed argv, then the contract-check script rendered from it.
    let argv = match request.pipeline_source.as_str() {
        "builtin" => {
            // The manifest the cluster resolved, never the path the client sent.
            let choice = builtin_choice
                .as_ref()
                .ok_or_else(|| "This built-in model has no pipeline manifest.".to_string())?;
            build_builtin_argv(
                profile,
                &choice.manifest,
                &plan_id,
                &request.values,
                &request.split,
                if needs_checkpoint { &request.checkpoint } else { "" },
                &output_dir,
                request.model.trim(),
                request.raw_root.trim(),
                request.media_root.trim(),
                request.ckpt_root.trim(),
                request.eval_protocol.trim(),
                WORK_IN_SCRATCH,
            )
            .and_then(|mut argv| {
                keep_option_order(&mut argv, &request.option_order);
                let default_protocol = selection.record_protocol
                    && request.eval_protocol.trim() == DEFAULT_EVAL_PROTOCOL;
                push_selection(
                    &mut argv,
                    &selection.scene_ids,
                    &selection.perturb,
                    selection.repair.as_ref(),
                    default_protocol,
                );
                push_capture(&mut argv, capture_features, capture_max_bytes);
                push_interpreter(&mut argv, &plugin_python, own.is_some()).map(|()| argv)
            })?
        }
        _ => build_pipeline_argv(&pipeline, &request.values, &output_dir)?,
    };
    checks.push(check(
        "argv",
        "Typed argv",
        true,
        format!(
            "{} separate argument(s); no shell string is used.",
            argv.len()
        ),
    ));
    let contract_check_script =
        render_contract_check_script(profile, &environment, &argv, &plan_id, builtin)?;
    if !environment.compute_has_internet {
        for forbidden in [
            "pip install",
            "conda install",
            "conda create",
            "git clone",
            "curl ",
            "wget ",
        ] {
            if contract_check_script.contains(forbidden) {
                return Err(format!(
                    "The contract-check script contains {forbidden:?}, but this server's compute \
                     nodes have no internet. Remove installs/downloads from the pipeline."
                ));
            }
        }
    }

    let pipeline_ref = PlanPipelineRef {
        id: request.pipeline.name.trim().to_string(),
        name: pipeline.name.clone(),
        version: String::new(),
        source: if request.pipeline_source.is_empty() {
            "custom".to_string()
        } else {
            request.pipeline_source.clone()
        },
    };

    Ok(RunPlan {
        schema: RUN_PLAN_SCHEMA.to_string(),
        id: plan_id,
        created_unix: now_unix(),
        profile_id: entry.id.clone(),
        profile_name: profile.name.clone(),
        pipeline: pipeline_ref,
        argv,
        environment,
        environment_from_override: overridden,
        environment_note: env_note,
        checkpoint,
        split,
        model: if builtin { request.model.trim().to_string() } else { String::new() },
        raw_root: if builtin { artifact_from_check_for_input(&request.raw_root, "folder") } else { PlanArtifact::default() },
        media_root: if builtin { artifact_from_check_for_input(&request.media_root, "folder") } else { PlanArtifact::default() },
        ckpt_root: if builtin { artifact_from_check_for_input(&request.ckpt_root, "folder") } else { PlanArtifact::default() },
        model_options: builtin_choice.as_ref().map(|choice| choice.model.options.clone()).unwrap_or_default(),
        eval_protocol: if builtin { request.eval_protocol.trim().to_string() } else { DEFAULT_EVAL_PROTOCOL.to_string() },
        eval_preset,
        scene_ids: selection.scene_ids,
        perturb: selection.perturb,
        repair: selection.repair,
        record_protocol: selection.record_protocol,
        plugin_python,
        capture_features,
        capture_max_bytes,
        code: own.map(|own| own.code),
        work_dir: if builtin { WORK_IN_SCRATCH.to_string() } else { String::new() },
        evaluate: builtin && request.evaluate,
        staging_seconds: None,
        output_dir,
        scratch_dir: profile.scratch_template.clone(),
        gres,
        model_resources: builtin_choice.as_ref().map(BuiltinChoice::resources).transpose()?,
        run_interpreter,
        time_estimate,
        job_facts,
        partition_max_time: if builtin { partition_max_time(entry) } else { None },
        logs_dir: if builtin { Some(builtin_logs_dir(remote_home.as_deref())?) } else { None },
        checks,
        contract_check_script,
        nothing_submitted: true,
        saved_path: None,
    })
}

/// `coperceive model list --json`: the plain listing's last word is the entry point
/// (`module:ATTR`), never the manifest path, so the app reads the JSON form. The
/// coperceive command goes in as `sh`'s positional parameters (`"$@"`), as the path and
/// interpreter checks pass theirs: a quoted word inside the single-quoted script body
/// would end it. On stderr the script says whether the command is there at all, and marks
/// where its own errors start: before them stand a login banner's lines.
fn model_list_script(profile: &ServerProfile) -> String {
    format!(
        "sh -c '# coperceive-check:model-list\n\
         if ! command -v \"$1\" >/dev/null 2>&1; then echo COPERCEIVE_ANSWER=missing >&2; exit 127; fi\n\
         echo COPERCEIVE_RUNS >&2\n\
         \"$@\" model list --json' sh {}",
        quoted_command(&profile.environment.coperceive_command)
    )
}

fn model_list_plain_script(profile: &ServerProfile) -> String {
    format!(
        "sh -c '# coperceive-check:model-list\n\"$@\" model list 2>/dev/null' sh {}",
        quoted_command(&profile.environment.coperceive_command)
    )
}

/// What argparse prints when this coperceive has no `model list --json`.
const ARGPARSE_REFUSES_JSON: &str = "error: unrecognized arguments: --json";

pub const MODEL_LIST_FORMAT: &str = "coperceive-model-list";

const MODEL_LIST_TOO_OLD: &str = "The cluster's coperceive is too old to report where its model \
     manifests are: it has no `coperceive model list --json`. Update coperceive on the cluster \
     (the profile's coperceive command) to v0.1.1 or later, then reload the pipeline list.";

#[derive(Deserialize)]
struct ModelList {
    format: String,
    format_version: u32,
    #[serde(default)]
    plugins: Vec<BuiltinPlugin>,
}

/// Why the model list was not read, for a command that ssh did not run to its end.
fn model_list_not_run(error: String) -> String {
    if error == no_answer_within(READ_TIMEOUT) {
        return format!(
            "The cluster did not answer within {} seconds, so its model plugins were not read. \
             The login node may be busy; try again in a minute.",
            READ_TIMEOUT.as_secs()
        );
    }
    format!("Could not list the installed models on the cluster: {error}")
}

/// The installed model plugins, from the cluster's `coperceive model list --json`
/// (read-only, bounded). An older coperceive without `--json` gets a plain error, and so do
/// one that does not answer in time, one that is not there and one that fails.
pub fn read_builtin_plugins(
    runner: &dyn RemoteRunner,
    entry: &ServerEntry,
) -> Result<Vec<BuiltinPlugin>, String> {
    let result = runner
        .run(&model_list_script(&entry.profile), READ_TIMEOUT, None)
        .map_err(model_list_not_run)?;
    if !result.success {
        if result.stderr.contains(ARGPARSE_REFUSES_JSON) {
            return Err(MODEL_LIST_TOO_OLD.to_string());
        }
        let hide = names_to_hide(&entry.profile, entry.ssh.as_ref());
        // The command's own errors; None when it never started.
        let errors = result.stderr.rsplit_once("COPERCEIVE_RUNS\n").map(|(_, own)| own);
        let missing = result.stderr.lines().any(|line| line == "COPERCEIVE_ANSWER=missing");
        if missing || errors.is_some_and(says_no_coperceive) {
            return Err(
                "coperceive was not found on the login node, so its model plugins were not \
                 read. Check the profile's coperceive command, then try again."
                    .to_string(),
            );
        }
        return Err(match errors {
            Some(errors) => format!(
                "Could not list the installed models on the cluster: {}. Check the profile's \
                 coperceive command, then try again.",
                first_error_line(errors, &hide)
            ),
            // ssh failed before that, so nothing is known about coperceive.
            None => format!(
                "The app could not ask the cluster for its model plugins: {}. Run Test \
                 connection under Servers, then try again.",
                ssh_error_line(&result.stderr, &hide)
            ),
        });
    }
    let listing: ModelList = serde_json::from_str(&result.stdout).map_err(|error| {
        format!(
            "The cluster's `coperceive model list --json` did not answer with the model list \
             ({error})."
        )
    })?;
    if listing.format != MODEL_LIST_FORMAT || listing.format_version != 1 {
        return Err(format!(
            "The cluster's model list has format {} {}, which this app does not read. Update \
             the app or the cluster's coperceive so they match.",
            listing.format, listing.format_version
        ));
    }
    Ok(listing.plugins)
}

/// `coperceive eval presets list --json`: the built-in evaluation presets of the cluster's
/// coperceive, which New evaluation offers (and only those), so that no id the cluster does
/// not know reaches a job. The command goes in as `sh`'s positional parameters (`"$@"`), as
/// the model list check passes it.
fn eval_presets_script(profile: &ServerProfile) -> String {
    format!(
        "sh -c '# coperceive-check:eval-presets\n\"$@\" eval presets list --json' sh {}",
        quoted_command(&profile.environment.coperceive_command)
    )
}

/// What argparse prints when this coperceive has no `eval presets` command (before v0.2).
const ARGPARSE_HAS_NO_PRESETS: &str = "invalid choice: 'presets'";

/// `LIST_FORMAT` of `coperceive/evaluation/presets.py`, version 1.
pub const EVAL_PRESET_LIST_FORMAT: &str = "coperceive-eval-preset-list";

pub const EVAL_PRESETS_TOO_OLD: &str = "No evaluation preset can be chosen: the cluster's \
     coperceive is too old to list them (it has no `coperceive eval presets list --json`), so \
     the run is scored under the AP protocol alone. To choose one, update coperceive on the \
     cluster (the profile's coperceive command) to v0.2 or later, then try again.";

/// One built-in evaluation preset as the chooser shows it. `ranking_scope` and `gt_scope`
/// are the preset's locked protocol keys: the job passes `--protocol legacy` for a legacy
/// run, and `eval run` refuses a preset whose keys say otherwise.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct EvalPresetChoice {
    pub id: String,
    pub title: String,
    pub summary: String,
    pub sha256: String,
    /// The outside protocol the preset approximates, or None for Coperceive's own rules.
    pub approximates: Option<String>,
    pub ranking_scope: String,
    pub gt_scope: String,
    /// The sha256 of the preset's config as a result records it (a result's
    /// `config_sha256`); None from a list that does not state it.
    pub config_sha256: Option<String>,
}

/// The chooser's choices: the cluster's presets, or none and the reason (`unavailable`).
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct EvalPresetChoices {
    pub presets: Vec<EvalPresetChoice>,
    pub unavailable: Option<String>,
}

#[derive(Deserialize)]
struct EvalPresetListing {
    format: String,
    format_version: u32,
    presets: Vec<ListedPreset>,
}

#[derive(Deserialize)]
struct ListedPreset {
    id: String,
    title: String,
    #[serde(default)]
    summary: String,
    sha256: String,
    #[serde(default)]
    approximates: Option<String>,
    #[serde(default)]
    config_sha256: Option<String>,
    config: ListedPresetConfig,
}

#[derive(Deserialize)]
struct ListedPresetConfig {
    ranking_scope: String,
    gt_scope: String,
}

/// The evaluation presets the cluster's coperceive lists (read-only, bounded). An older
/// coperceive without `eval presets` is not an error: no preset can be chosen, and
/// `unavailable` says why. Anything else that is not the version-1 list is an error, and
/// an id that is not a preset id or a hash that is not a SHA-256 refuses the whole list.
pub fn read_eval_presets(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
) -> Result<EvalPresetChoices, String> {
    let result = runner
        .run(&eval_presets_script(profile), READ_TIMEOUT, None)
        .map_err(|error| {
            format!("Could not list the evaluation presets on the cluster: {error}")
        })?;
    if !result.success {
        if result.stderr.contains(ARGPARSE_HAS_NO_PRESETS) {
            return Ok(EvalPresetChoices {
                presets: Vec::new(),
                unavailable: Some(EVAL_PRESETS_TOO_OLD.to_string()),
            });
        }
        // The last line is where the shell, argparse and a traceback put the error; the
        // message stays one line, as the app shows the first line of an error.
        let detail = result
            .stderr
            .lines()
            .map(str::trim)
            .rfind(|line| !line.is_empty())
            .map(|line| line.trim_end_matches('.'))
            .unwrap_or("");
        return Err(if detail.is_empty() {
            "Could not list the evaluation presets on the cluster: the command failed without \
             printing a message. Check the profile's coperceive command, then try again."
                .to_string()
        } else {
            format!(
                "Could not list the evaluation presets on the cluster: {detail}. Check the \
                 profile's coperceive command, then try again."
            )
        });
    }
    let listing: EvalPresetListing = serde_json::from_str(&result.stdout).map_err(|error| {
        format!(
            "The cluster's `coperceive eval presets list --json` did not answer with the \
             evaluation preset list ({error}). Check the profile's coperceive command."
        )
    })?;
    if listing.format != EVAL_PRESET_LIST_FORMAT || listing.format_version != 1 {
        return Err(format!(
            "The cluster's evaluation preset list has format {} {}, which this app does not \
             read. Update the app or the cluster's coperceive so they match.",
            listing.format, listing.format_version
        ));
    }
    let mut presets = Vec::with_capacity(listing.presets.len());
    for preset in listing.presets {
        // requested_eval_preset reads "" as "no preset", which is not an id the list may name.
        let is_id = !preset.id.is_empty()
            && requested_eval_preset(&preset.id, true).is_ok_and(|id| id == preset.id);
        let is_hash = preset.sha256.len() == 64
            && preset
                .sha256
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
        if !is_id || !is_hash {
            return Err(format!(
                "The cluster's evaluation preset list names {:?} with hash {:?}, which is not a \
                 preset id and a SHA-256. Update the app or the cluster's coperceive so they \
                 match.",
                preset.id, preset.sha256
            ));
        }
        presets.push(EvalPresetChoice {
            id: preset.id,
            title: preset.title,
            summary: preset.summary,
            sha256: preset.sha256,
            approximates: preset.approximates,
            ranking_scope: preset.config.ranking_scope,
            gt_scope: preset.config.gt_scope,
            config_sha256: preset.config_sha256,
        });
    }
    Ok(EvalPresetChoices {
        presets,
        unavailable: None,
    })
}

fn is_plugin_name(name: &str) -> bool {
    name.chars()
        .next()
        .map(|ch| ch.is_ascii_lowercase())
        .unwrap_or(false)
        && name
            .chars()
            .all(|ch| ch.is_ascii_lowercase() || ch.is_ascii_digit() || ch == '-' || ch == '_')
}

fn builtin_entry(name: &str, description: String, plugin: Option<BuiltinPlugin>) -> PipelineEntry {
    let plugin_manifest = plugin
        .as_ref()
        .and_then(|plugin| plugin.manifest.clone())
        .filter(|path| path.starts_with('/'));
    PipelineEntry {
        id: name.to_string(),
        name: name.to_string(),
        description,
        source: "builtin".to_string(),
        spec: PipelineSpec {
            name: name.to_string(),
            script: plugin_manifest.clone().unwrap_or_default(),
            interpreter: vec!["coperceive".to_string()],
            environment: EnvironmentSetup::default(),
            arguments: vec![crate::hpc::ArgumentSpec {
                name: "extras".to_string(),
                kind: ArgumentKind::Str,
                help: "Extra --option KEY=VALUE pairs for the model run.".to_string(),
                required: false,
                default: None,
                choices: Vec::new(),
                multiple: true,
                role: crate::hpc::ArgumentRole::Other,
            }],
            output_contract: "coperceive-pipeline-1".to_string(),
            description: String::new(),
        },
        registration_path: None,
        plugin_manifest,
        builtin: plugin,
    }
}

/// Reads a custom pipeline registration (`coperceive-pipeline.json` beside the
/// script) over SSH, read-only and bounded.
pub fn load_pipeline_registration(
    runner: &dyn RemoteRunner,
    profile: &ServerProfile,
    script_path: &str,
) -> Result<PipelineEntry, String> {
    let mut script = script_path.trim().to_string();
    if script.is_empty() {
        return Err("Type the path of the pipeline script on the cluster.".to_string());
    }
    profile.validate_pipeline_script(&script)?;
    if !script.starts_with('/') && !script.starts_with('~') {
        let root = profile
            .code_roots
            .first()
            .or_else(|| profile.data_roots.first())
            .ok_or_else(|| "Add a code folder to the server profile first.".to_string())?;
        script = format!(
            "{}/{}",
            root.trim_end_matches('/'),
            script.trim_start_matches('/')
        );
    }
    profile.validate_pipeline_script(&script)?;
    let parent = std::path::Path::new(&script)
        .parent()
        .map(|path| path.to_string_lossy().to_string())
        .ok_or_else(|| "The pipeline script has no folder.".to_string())?;
    let registration_path = format!("{}/{}", parent.trim_end_matches('/'), PIPELINE_SPEC_FILE);
    let result = runner
        .run(&read_file_script(&registration_path), READ_TIMEOUT, None)
        .map_err(|error| format!("Could not read the pipeline registration: {error}"))?;
    if !result.success {
        return Err(format!(
            "No readable {PIPELINE_SPEC_FILE} next to the script at {script}. Add one so the \
             pipeline's typed arguments can be shared, or fill the fields in yourself."
        ));
    }
    let mut payload: serde_json::Value = serde_json::from_str(&result.stdout).map_err(|error| {
        format!("The {PIPELINE_SPEC_FILE} at {registration_path} is not valid JSON: {error}")
    })?;
    if payload
        .get("script")
        .and_then(serde_json::Value::as_str)
        .is_none()
    {
        if let Some(object) = payload.as_object_mut() {
            object.insert(
                "script".to_string(),
                serde_json::Value::String(script.clone()),
            );
        }
    } else if let Some(relative) = payload
        .get("script")
        .and_then(serde_json::Value::as_str)
        .filter(|script| !script.starts_with('/') && !script.starts_with('~'))
        .map(str::to_string)
    {
        if let Some(object) = payload.as_object_mut() {
            object.insert(
                "script".to_string(),
                serde_json::Value::String(format!(
                    "{}/{}",
                    parent.trim_end_matches('/'),
                    relative.trim_start_matches('/')
                )),
            );
        }
    }
    let spec: PipelineSpec = serde_json::from_value(payload)
        .map_err(|error| format!("The pipeline registration is not valid: {error}"))?;
    spec.validate()?;
    profile.validate_pipeline_script(&spec.script)?;
    Ok(PipelineEntry {
        id: spec.name.clone(),
        name: spec.name.clone(),
        description: spec.description.clone(),
        source: "custom".to_string(),
        spec,
        registration_path: Some(registration_path),
        plugin_manifest: None,
        builtin: None,
    })
}

/// Lists installed model plugins as built-in pipelines. An empty list means that the
/// cluster answered and has none; a list that was not read is an error. A cluster whose
/// coperceive is too old for `model list --json` still lists its plugins by name, without a
/// manifest and with the reason as the description; planning one of them gives the same reason.
pub fn list_builtin_pipelines(
    runner: &dyn RemoteRunner,
    entry: &ServerEntry,
) -> Result<Vec<PipelineEntry>, String> {
    let plugins = match read_builtin_plugins(runner, entry) {
        Err(error) if error == MODEL_LIST_TOO_OLD => {
            let result = runner
                .run(&model_list_plain_script(&entry.profile), READ_TIMEOUT, None)
                .map_err(model_list_not_run)?;
            if !result.success {
                return Err(error);
            }
            return Ok(result
                .stdout
                .lines()
                .filter(|line| !line.trim().starts_with("no model plugins"))
                .filter_map(|line| line.split_whitespace().next())
                .filter(|name| is_plugin_name(name))
                .map(|name| builtin_entry(name, MODEL_LIST_TOO_OLD.to_string(), None))
                .collect());
        }
        read => read?,
    };
    Ok(plugins
        .into_iter()
        .filter(|plugin| is_plugin_name(&plugin.name))
        .map(|plugin| {
            let description = match &plugin.error {
                Some(error) => format!("Installed model plugin; its manifest could not be read: {error}"),
                None => "Installed model plugin; runs coperceive model run on the cluster."
                    .to_string(),
            };
            builtin_entry(&plugin.name.clone(), description, Some(plugin))
        })
        .collect())
}

fn now_unix() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|duration| duration.as_secs())
        .unwrap_or(0)
}

/// The generated plan id format: `plan-<unix-seconds>-<hex suffix>`.
///
/// The id comes back from the UI at save time, so it is validated here instead of
/// trusted: no `..`, no path separators, no arbitrary characters.
pub(crate) fn validate_plan_id(id: &str) -> Result<(), String> {
    let rest = id.strip_prefix("plan-").ok_or_else(|| {
        "This plan id is not one coperceive generated; refusing to save it.".to_string()
    })?;
    let (unix, suffix) = rest.split_once('-').ok_or_else(|| {
        "This plan id is not one coperceive generated; refusing to save it.".to_string()
    })?;
    let valid = !unix.is_empty()
        && unix.len() <= 20
        && unix.chars().all(|ch| ch.is_ascii_digit())
        && !suffix.is_empty()
        && suffix.len() <= 32
        && suffix.chars().all(|ch| ch.is_ascii_hexdigit());
    if !valid {
        return Err(
            "This plan id is not one coperceive generated; refusing to save it.".to_string(),
        );
    }
    Ok(())
}

const CREDENTIAL_WORDS: [&str; 10] = [
    "password",
    "passwd",
    "secret",
    "token",
    "apikey",
    "privatekey",
    "credential",
    "credentials",
    "bearer",
    "authorization",
];

fn key_looks_like_credential(key: &str) -> bool {
    let normalized: String = key
        .chars()
        .filter(|ch| ch.is_ascii_alphanumeric())
        .map(|ch| ch.to_ascii_lowercase())
        .collect();
    let split_match = key
        .split(|ch: char| !ch.is_ascii_alphanumeric())
        .filter(|word| !word.is_empty())
        .any(|word| {
            let word = word.to_ascii_lowercase();
            CREDENTIAL_WORDS.contains(&word.as_str())
        });
    // `api_key` -> "apikey", `auth_token` -> "authtoken"; a path word like
    // "tokenizer" is not mistaken for "token" because it neither equals nor ends
    // with a credential word.
    split_match
        || CREDENTIAL_WORDS
            .iter()
            .any(|word| normalized == *word || normalized.ends_with(word))
}

/// A real API key shape, not a path or a short label beginning with `sk-`.
///
/// `sk-test` is a split name; a secret key has `sk-` plus 20 or more key
/// characters.
fn is_secret_key(lower: &str) -> bool {
    let Some(rest) = lower.strip_prefix("sk-") else {
        return false;
    };
    rest.len() >= 20 && rest.chars().all(|ch| ch.is_ascii_alphanumeric() || ch == '-' || ch == '_')
}

fn value_looks_like_credential(value: &str) -> bool {
    let lower = value.to_ascii_lowercase();
    lower.starts_with("bearer ")
        || is_secret_key(&lower)
        || lower.contains("-----begin ")
        || [
            "password=",
            "passwd=",
            "token=",
            "secret=",
            "api_key=",
            "private_key=",
        ]
        .iter()
        .any(|needle| lower.contains(needle))
}

/// Walks the plan JSON and reports the first credential-shaped key or value.
///
/// Only key names and credential-shaped values are inspected, so an ordinary path
/// like `/data/tokenizer.json` is not mistaken for a secret.
fn find_credential(value: &serde_json::Value, at: &str) -> Option<String> {
    match value {
        serde_json::Value::Object(map) => {
            for (key, item) in map {
                if key_looks_like_credential(key) {
                    return Some(format!("a credential-like field {key:?} at {at}"));
                }
                if let Some(found) = find_credential(item, &format!("{at}.{key}")) {
                    return Some(found);
                }
            }
            None
        }
        serde_json::Value::Array(items) => items
            .iter()
            .enumerate()
            .find_map(|(index, item)| find_credential(item, &format!("{at}[{index}]"))),
        serde_json::Value::String(text) if value_looks_like_credential(text) => {
            Some(format!("a credential-like value at {at}"))
        }
        _ => None,
    }
}

pub(crate) fn new_plan_id() -> String {
    use std::io::Read;
    let mut bytes = [0u8; 6];
    let ok = std::fs::File::open("/dev/urandom")
        .and_then(|mut file| file.read_exact(&mut bytes))
        .is_ok();
    let suffix: String = if ok {
        bytes.iter().map(|byte| format!("{byte:02x}")).collect()
    } else {
        format!("{:x}", now_unix())
    };
    format!("plan-{}-{}", now_unix(), suffix)
}

/// The pipeline and environment a save request resolves to on the server.
///
/// Nothing here comes from the client's plan: the pipeline registration is read
/// from the cluster (or the installed-plugin list), its script is validated
/// against the profile, and the environment is resolved from the profile or the
/// registration, never from a client-supplied override.
struct SavePipeline {
    spec: PipelineSpec,
    source: String,
    builtin: Option<BuiltinChoice>,
    environment: EnvironmentSetup,
    run_interpreter: Option<RunInterpreter>,
    overridden: bool,
    env_note: String,
}

fn resolve_pipeline_for_save(
    runner: &dyn RemoteRunner,
    entry: &ServerEntry,
    request: &RunPlanRequest,
) -> Result<SavePipeline, String> {
    let profile = &entry.profile;
    let source = request.pipeline_source.trim().to_string();
    let (spec, builtin) = if source == "builtin" {
        let wanted = request.pipeline.name.trim();
        if wanted.is_empty() {
            return Err("Choose the installed pipeline to run.".to_string());
        }
        let choice = resolve_builtin_model(runner, entry, wanted, request.model.trim())?;
        let entry = builtin_entry(wanted, String::new(), None);
        let mut spec = entry.spec;
        spec.script = choice.manifest.clone();
        (spec, Some(choice))
    } else {
        let entry = load_pipeline_registration(runner, profile, &request.pipeline.script)?;
        (entry.spec, None)
    };
    spec.validate()?;
    profile.validate_pipeline_script(&spec.script)?;
    if let Some(collision) = spec
        .arguments
        .iter()
        .find(|argument| argument.name == "output-dir" || argument.name == "output_dir")
    {
        return Err(format!(
            "The pipeline argument {:?} collides with coperceive's own --output-dir; rename it.",
            collision.name
        ));
    }
    let (environment, overridden, env_note) = resolve_environment(profile, &spec, None);
    let mut environment = match &builtin {
        Some(choice) => choice.environment(environment),
        None => environment,
    };
    // A plan never turns on the internet for compute nodes: that is a profile fact.
    environment.compute_has_internet = profile.environment.compute_has_internet;
    validate_environment_roots(profile, &environment)?;
    // The interpreter and its module are read again on the cluster, as at build time.
    let run_interpreter = match &builtin {
        Some(choice) if environment.kind != EnvironmentKind::Container => {
            choice.resources()?;
            let found = read_run_interpreter(runner, profile, &environment)?;
            environment = with_interpreter_module(environment, &found);
            Some(found)
        }
        Some(choice) => {
            choice.resources()?;
            None
        }
        None => None,
    };
    Ok(SavePipeline {
        spec,
        source: if source == "builtin" {
            "builtin".to_string()
        } else {
            "custom".to_string()
        },
        builtin,
        environment,
        run_interpreter,
        overridden,
        env_note,
    })
}

/// Re-runs the server-side checks for a plan the UI sent back.
///
/// The client's `checks` and `sha256` values are never trusted: containment, the
/// login-node checks and every sha256 are recomputed here, on the cluster.
fn revalidate_plan_on_server(
    runner: &dyn RemoteRunner,
    entry: &ServerEntry,
    plan: &RunPlan,
    environment: &EnvironmentSetup,
    remote_home: Option<&str>,
    needs_checkpoint: bool,
    needs_split: bool,
    builtin: bool,
) -> Result<(PlanArtifact, PlanArtifact, Vec<PlanCheck>), String> {
    let profile = &entry.profile;
    if needs_checkpoint {
        let folders = checkpoint_folders(profile);
        validate_path_in_roots(&folders, &plan.checkpoint.path, "checkpoint")?;
    }
    if needs_split {
        validate_path_in_roots(profile, &plan.split.path, "test split")?;
    }
    let mut checks: Vec<PlanCheck> = Vec::new();
    let mut artifacts: [Option<PlanArtifact>; 2] = [None, None];
    for (index, (needed, path, name, label, what)) in [
        (needs_checkpoint, &plan.checkpoint.path, "checkpoint", "Checkpoint", "checkpoint"),
        (needs_split, &plan.split.path, "split", "Test split", "test split"),
    ]
    .into_iter()
    .enumerate()
    {
        if !needed {
            continue;
        }
        let (script, timeout) = if name == "split" {
            (split_check_script(path), LISTING_TIMEOUT)
        } else {
            (path_check_script(path), CHECK_TIMEOUT)
        };
        let values = run_check(runner, &mut checks, &format!("{name}-path"), label, &script, timeout)?
        .ok_or_else(|| format!("Could not read the {what} on the cluster."))?;
        if let Some(error) = path_check_error(&values) {
            return Err(error);
        }
        let artifact = artifact_from_check(path, &values);
        if artifact.kind == "missing" {
            return Err(format!(
                "The {what} {path} is no longer on the cluster. Fix the path and rebuild the plan."
            ));
        }
        let real_path = artifact.real_path.as_deref().ok_or_else(|| {
            format!(
                "The cluster did not report where the {what} resolves to, so coperceive cannot \
                 check that it stays inside your folders."
            )
        })?;
        if name == "checkpoint" {
            if !real_path_inside_roots(&checkpoint_folders(profile), real_path, remote_home) {
                return Err(checkpoint_elsewhere(profile, path, real_path));
            }
        } else if !real_path_inside_roots(profile, real_path, remote_home) {
            return Err(format!(
                "The {what} resolves to {real_path}, which is outside this server's data and \
                 code folders. Pick one inside them."
            ));
        }
        // A test split may be a folder (`model run --scenes` takes one): it is recorded
        // by the sha256 of its file listing. A checkpoint must be a file with a sha256.
        let folder_ok = name == "split" && artifact.kind == "folder";
        let fingerprinted = if folder_ok {
            artifact.is_fingerprinted()
        } else {
            artifact.sha256.is_some()
        };
        checks.push(check(
            &format!("{name}-sha"),
            &format!("{label} sha256"),
            fingerprinted,
            match (&artifact.sha256, &artifact.listing_sha256, artifact.file_count) {
                (Some(sha), _, _) => format!("sha256 {sha}"),
                (None, Some(listing), Some(files)) if fingerprinted => {
                    format!("folder of {files} file(s), listing sha256 {listing}")
                }
                _ => "Could not read a checksum for this path.".to_string(),
            },
        ));
        if folder_ok && !fingerprinted {
            return Err(format!(
                "The {what} folder {path} lists no files, so it has no fingerprint and the plan \
                 cannot be saved (the submit step compares that fingerprint with the cluster \
                 again). Choose the folder that holds the scenes."
            ));
        }
        if !fingerprinted {
            return Err(format!(
                "The cluster no longer reports a sha256 for the {what}, so the plan cannot be \
                 saved (the submit step compares that sha256 with the cluster again)."
            ));
        }
        artifacts[index] = Some(artifact);
    }
    let checkpoint = artifacts[0].clone().unwrap_or_default();
    let split = artifacts[1].clone().unwrap_or_default();

    // Environment pieces are re-checked instead of trusting the client's checks.
    let env_values = run_check(
        runner,
        &mut checks,
        "environment",
        "Environment pieces",
        PLAN_ENV_SCRIPT,
        ENVIRONMENT_TIMEOUT,
    )?
    .unwrap_or_default();
    let module_available = module_available(&env_values);
    let container_available = !env_values.get("APPTAINER").unwrap_or(&String::new()).is_empty()
        || !env_values.get("SINGULARITY").unwrap_or(&String::new()).is_empty();
    if builtin
        && matches!(
            environment.kind,
            EnvironmentKind::Conda | EnvironmentKind::Venv | EnvironmentKind::None
        )
        && !environment.modules.is_empty()
    {
        checks.push(manifest_modules_check(module_available, &environment.modules));
    }
    match environment.kind {
        EnvironmentKind::Modules => {
            let ok = module_available && !environment.modules.is_empty();
            checks.push(with_hint(
                check(
                    "env-modules",
                    "Module system",
                    ok,
                    if module_available {
                        format!("Modules: {}.", environment.modules.join(", "))
                    } else {
                        "No `module` command was found on the login node.".to_string()
                    },
                ),
                "The run needs its modules on compute nodes too.",
            ));
        }
        EnvironmentKind::Conda | EnvironmentKind::Venv => {
            let interpreter = environment.interpreter.clone().unwrap_or_default();
            let exec_ok = if interpreter.is_empty() {
                false
            } else {
                let values = run_check(
                    runner,
                    &mut checks,
                    "env-python",
                    "Python interpreter",
                    &path_check_script(&interpreter),
                    CHECK_TIMEOUT,
                )?
                .unwrap_or_default();
                if let Some(error) = path_check_error(&values) {
                    return Err(error);
                }
                values.get("EXEC").map(String::as_str) == Some("1")
            };
            checks.push(with_hint(
                check(
                    "env-python-exec",
                    "Python interpreter is executable",
                    exec_ok,
                    if exec_ok {
                        format!("{interpreter} is executable.")
                    } else {
                        format!("{interpreter} is not executable on the login node.")
                    },
                ),
                "Choose the environment's python path in the server profile.",
            ));
        }
        EnvironmentKind::Container => {
            let image = environment.container_image.clone().unwrap_or_default();
            let image_values = if image.is_empty() {
                BTreeMap::new()
            } else {
                run_check(
                    runner,
                    &mut checks,
                    "env-image",
                    "Container image",
                    &path_check_script(&image),
                    CHECK_TIMEOUT,
                )?
                .unwrap_or_default()
            };
            if let Some(error) = path_check_error(&image_values) {
                return Err(error);
            }
            checks.push(with_hint(
                check(
                    "env-container",
                    "Container runtime and image",
                    container_available
                        && image_values.get("EXISTS").map(String::as_str) == Some("1"),
                    format!(
                        "{}{}",
                        if container_available {
                            "Apptainer/Singularity found. "
                        } else {
                            "No Apptainer/Singularity found on the login node. "
                        },
                        if image_values.get("EXISTS").map(String::as_str) == Some("1") {
                            format!("Image {image} exists.")
                        } else {
                            format!("Image {image} was not found.")
                        }
                    ),
                ),
                "Choose an image inside the profile's folders.",
            ));
        }
        EnvironmentKind::None => checks.push(check(
            "env-none",
            "Environment",
            true,
            "No module/conda/container setup is needed.".to_string(),
        )),
    }

    let started = std::time::Instant::now();
    let coperceive = ask_coperceive(runner, entry);
    checks.push(coperceive_plan_check(&coperceive, started));

    let folders = run_check(
        runner,
        &mut checks,
        "folders",
        "Scratch and results folders",
        &plan_folders_script(&profile.scratch_template, &profile.results_root),
        CHECK_TIMEOUT,
    )?
    .unwrap_or_default();
    checks.push(scratch_plan_check(&profile.scratch_template, &folders));
    checks.push(with_hint(
        check(
            "results",
            "Shared results folder",
            folders.get("RESULTS_OK").map(String::as_str) == Some("1"),
            format!("{}", profile.results_root),
        ),
        "The results folder must exist and be writable for your account.",
    ));

    if let Some(failed) = checks.iter().find(|check| !check.ok) {
        // Nothing is wrong with a plan whose cluster only took too long.
        if failed.name == "coperceive" && matches!(coperceive, CoperceiveAnswer::NoAnswer(_)) {
            return Err(format!(
                "{} The plan was not saved. The login node may be busy; save it again in a minute.",
                failed.detail
            ));
        }
        return Err(format!(
            "The cluster's checks no longer pass ({}): {}. Rebuild the plan, fix the item and \
             try again.",
            failed.label,
            failed.detail.trim_end_matches('.')
        ));
    }
    Ok((checkpoint, split, checks))
}

/// Before a saved plan is submitted, its inputs are checked again on the cluster: the
/// checkpoint's sha256, and the test split's sha256 (a file) or listing fingerprint (a
/// folder), must equal what the save recorded, and each must still resolve to the same
/// real path. Read-only and bounded. A changed, missing or unreadable input is refused
/// with the reason, so nothing is submitted against data the user did not review.
pub fn verify_plan_inputs(runner: &dyn RemoteRunner, plan: &RunPlan) -> Result<(), String> {
    for (artifact, what, is_split) in [
        (&plan.checkpoint, "checkpoint", false),
        (&plan.split, "test split", true),
    ] {
        let path = artifact.path.trim();
        if path.is_empty() {
            continue;
        }
        if !artifact.is_fingerprinted() {
            return Err(format!(
                "The saved plan records no fingerprint for the {what} {path}, so it cannot be \
                 checked before submitting. Rebuild and save the plan. Nothing was submitted."
            ));
        }
        let (script, timeout) = if is_split && artifact.kind == "folder" {
            (split_check_script(path), LISTING_TIMEOUT)
        } else {
            (path_check_script(path), CHECK_TIMEOUT)
        };
        let result = runner.run(&script, timeout, None).map_err(|error| {
            format!(
                "Could not check the {what} {path} on the cluster before submitting: {error}. \
                 Nothing was submitted."
            )
        })?;
        if !result.success {
            return Err(format!(
                "Could not check the {what} {path} on the cluster before submitting: {}. \
                 Nothing was submitted.",
                result.stderr.trim()
            ));
        }
        let values = parse_key_values(&result.stdout);
        if let Some(error) = path_check_error(&values) {
            return Err(format!("{error} Nothing was submitted."));
        }
        let now = artifact_from_check(path, &values);
        if now.kind == "missing" {
            return Err(format!(
                "The {what} {path} is no longer on the cluster. Nothing was submitted."
            ));
        }
        let changed = if artifact.sha256.is_some() {
            (artifact.sha256 != now.sha256).then(|| {
                format!(
                    "sha256 {} was saved, the cluster now reports {}",
                    artifact.sha256.as_deref().unwrap_or("none"),
                    now.sha256.as_deref().unwrap_or("none")
                )
            })
        } else {
            (artifact.listing_sha256 != now.listing_sha256 || artifact.file_count != now.file_count)
                .then(|| {
                    format!(
                        "{} file(s) with listing sha256 {} were saved, the cluster now lists {} \
                         file(s) with listing sha256 {}",
                        artifact.file_count.unwrap_or(0),
                        artifact.listing_sha256.as_deref().unwrap_or("none"),
                        now.file_count.unwrap_or(0),
                        now.listing_sha256.as_deref().unwrap_or("none")
                    )
                })
        }
        .or_else(|| {
            (artifact.real_path.is_some() && artifact.real_path != now.real_path).then(|| {
                format!(
                    "it resolved to {}, it now resolves to {}",
                    artifact.real_path.as_deref().unwrap_or(""),
                    now.real_path.as_deref().unwrap_or("nothing")
                )
            })
        });
        if let Some(detail) = changed {
            return Err(format!(
                "The {what} {path} changed since the plan was saved ({detail}). Nothing was \
                 submitted. Check the {what}, then rebuild and save the plan."
            ));
        }
    }
    Ok(())
}

/// Saves a plan under the profile's `results_root/plans/<id>.json`.
///
/// The plan and request from the UI are untrusted: the id, pipeline, script,
/// typed argv, environment, output directory, containment, checks and sha256 are
/// all resolved or recomputed here from the server profile and the cluster, and
/// validated again at save time. The write is atomic (temp file + rename) and
/// 0600, and contains no secrets. Nothing is submitted.
pub fn save_run_plan(
    runner: &dyn RemoteRunner,
    entry: &ServerEntry,
    plan: &RunPlan,
    request: &RunPlanRequest,
) -> Result<RunPlan, String> {
    if !plan.nothing_submitted {
        return Err(
            "This plan claims a job was submitted; a plan is saved before submission.".to_string(),
        );
    }
    if plan.profile_id != entry.id || request.profile_id != entry.id {
        return Err("This plan belongs to a different server profile.".to_string());
    }
    validate_plan_id(&plan.id)?;
    let profile = &entry.profile;
    profile.validate()?;
    let request = &with_code(request, &profile.results_root)?;
    let remote_home = remote_home(runner);
    let save_pipeline = resolve_pipeline_for_save(runner, entry, request)?;
    let plans_dir = format!("{}/plans", profile.results_root.trim_end_matches('/'));
    profile.validate_output_dir(&plans_dir)?;
    let final_path = format!("{plans_dir}/{}.json", plan.id);

    // The client's checks and hashes are deliberately ignored: recompute them.
    let (needs_checkpoint, needs_split) = match &save_pipeline.builtin {
        Some(choice) => {
            let given = if plan.checkpoint.path.trim().is_empty() {
                request.checkpoint.as_str()
            } else {
                plan.checkpoint.path.as_str()
            };
            let ckpt_root = if plan.ckpt_root.path.trim().is_empty() {
                request.ckpt_root.as_str()
            } else {
                plan.ckpt_root.path.as_str()
            };
            choice.check_options(given, ckpt_root, &request.values)?;
            (choice.takes_checkpoint(), true)
        }
        None => required_plan_artifacts(&save_pipeline.source, &save_pipeline.spec),
    };
    let gres = match &save_pipeline.builtin {
        Some(choice) => choice.gres(entry)?,
        None => default_eval_gres(entry),
    };
    let (checkpoint, split, mut checks) = revalidate_plan_on_server(
        runner,
        entry,
        plan,
        &save_pipeline.environment,
        remote_home.as_deref(),
        needs_checkpoint,
        needs_split,
        save_pipeline.builtin.is_some(),
    )?;
    let output_dir = format!(
        "{}/runs/{}",
        profile.results_root.trim_end_matches('/'),
        plan.id
    );
    profile.validate_output_dir(&output_dir)?;

    validate_path_arguments(profile, &save_pipeline.spec, &request.values)?;
    // Rebuild the typed values and argv from the server pipeline, not the client's.
    let mut typed = typed_values(&save_pipeline.spec, &request.values)?;
    for argument in &save_pipeline.spec.arguments {
        match argument.role {
            ArgumentRole::Checkpoint => {
                typed.insert(
                    argument.name.clone(),
                    serde_json::Value::String(checkpoint.path.clone()),
                );
            }
            ArgumentRole::TestData => {
                typed.insert(
                    argument.name.clone(),
                    serde_json::Value::String(split.path.clone()),
                );
            }
            _ => {}
        }
    }
    let eval_protocol = if request.eval_protocol.trim().is_empty() {
        plan.eval_protocol.trim()
    } else {
        request.eval_protocol.trim()
    };
    // The form's value; a request without one (an older client) keeps the plan's. A run from
    // a clone folder never does: the interpreter recorded there is read again.
    let given = if save_pipeline.builtin.is_none() {
        String::new()
    } else {
        requested_plugin_python(&request.plugin_python)?
    };
    let own = own_code(runner, request, save_pipeline.builtin.as_ref(), &given, &mut checks)?;
    let plugin_python = match &own {
        Some(own) => own.plugin_python.clone(),
        None if given.is_empty() && save_pipeline.builtin.is_some() => {
            requested_plugin_python(&plan.plugin_python)?
        }
        None => given,
    };
    if save_pipeline.builtin.is_some() && !EVAL_PROTOCOLS.contains(&eval_protocol) {
        return Err(format!(
            "Choose the AP protocol for this run: one of {}.",
            EVAL_PROTOCOLS.join(", ")
        ));
    }
    // From the request, never from the client's plan, and checked again before saving.
    let eval_preset =
        requested_eval_preset(&request.eval_preset, save_pipeline.builtin.is_some() && request.evaluate)?;
    let selection = builtin_selection(request, save_pipeline.builtin.is_some())?;
    if let Some(choice) = &save_pipeline.builtin {
        check_repair_reads(selection.repair.as_ref(), choice.modalities())?;
    }
    let (capture_features, capture_max_bytes) = requested_capture(
        request.capture_features,
        request.capture_max_bytes,
        save_pipeline.builtin.is_some(),
    )?;
    let argv: Vec<String> = if let Some(choice) = &save_pipeline.builtin {
        let model = request.model.trim();
        let raw = request.raw_root.trim();
        let media = request.media_root.trim();
        let ckpt_root = if plan.ckpt_root.path.trim().is_empty() {
            request.ckpt_root.trim()
        } else {
            plan.ckpt_root.path.trim()
        };
        if model.is_empty() || (choice.needs_raw_root() && raw.is_empty()) {
            return Err(
                "This plan predates the model/raw fields; rebuild this plan before saving."
                    .to_string(),
            );
        }
        if !raw.is_empty() {
            validate_path_in_roots(profile, raw, "raw root")?;
        }
        // Optional, as the CLI's --media-root is; when empty build_builtin_argv writes no
        // --media-root at all.
        if !media.is_empty() {
            validate_path_in_roots(profile, media, "media root")?;
        }
        if !ckpt_root.is_empty() {
            validate_path_in_roots(profile, ckpt_root, "ckpt root")?;
        }
        // `coperceive model run` takes --out/--run-id/--work and has no --output-dir.
        build_builtin_argv(
            profile,
            &choice.manifest,
            &plan.id,
            &typed,
            &split.path,
            if needs_checkpoint { &checkpoint.path } else { "" },
            &output_dir,
            model,
            raw,
            media,
            ckpt_root,
            eval_protocol,
            WORK_IN_SCRATCH,
        )
        .and_then(|mut argv| {
            keep_option_order(&mut argv, &request.option_order);
            let default_protocol =
                selection.record_protocol && eval_protocol == DEFAULT_EVAL_PROTOCOL;
            push_selection(
                &mut argv,
                &selection.scene_ids,
                &selection.perturb,
                selection.repair.as_ref(),
                default_protocol,
            );
            push_capture(&mut argv, capture_features, capture_max_bytes);
            push_interpreter(&mut argv, &plugin_python, own.is_some()).map(|()| argv)
        })?
    } else {
        // A custom pipeline follows the output contract: force the output directory
        // pair to the recomputed value.
        let mut argv = build_pipeline_argv(&save_pipeline.spec, &typed, &output_dir)?;
        strip_output_dir(&mut argv);
        argv.push("--output-dir".to_string());
        argv.push(output_dir.clone());
        argv
    };
    if argv.is_empty() || argv.iter().any(|element| element.contains('\n')) {
        return Err("The rebuilt command arguments are empty or contain a line break.".to_string());
    }
    checks.push(check(
        "argv",
        "Typed argv",
        true,
        format!(
            "{} separate argument(s) rebuilt from the saved pipeline and typed values; no shell \
             string is used.",
            argv.len()
        ),
    ));

    let contract_check_script =
        render_contract_check_script(
            profile,
            &save_pipeline.environment,
            &argv,
            &plan.id,
            save_pipeline.builtin.is_some(),
        )?;
    if !save_pipeline.environment.compute_has_internet {
        for forbidden in [
            "pip install",
            "conda install",
            "conda create",
            "git clone",
            "curl ",
            "wget ",
        ] {
            if contract_check_script.contains(forbidden) {
                return Err(format!(
                    "The contract-check script contains {forbidden:?}, but this server's compute \
                     nodes have no internet. Remove installs/downloads from the pipeline."
                ));
            }
        }
    }

    let pipeline_ref = PlanPipelineRef {
        id: save_pipeline.spec.name.clone(),
        name: save_pipeline.spec.name.clone(),
        version: String::new(),
        source: save_pipeline.source.clone(),
    };
    let mut validated = plan.clone();
    // These identity fields come from the app at save time, never from the
    // client-supplied plan JSON.
    validated.schema = RUN_PLAN_SCHEMA.to_string();
    validated.created_unix = now_unix();
    validated.profile_id = entry.id.clone();
    validated.profile_name = profile.name.clone();
    validated.pipeline = pipeline_ref;
    validated.argv = argv;
    validated.environment = save_pipeline.environment;
    validated.environment_from_override = save_pipeline.overridden;
    validated.environment_note = save_pipeline.env_note;
    validated.checkpoint = checkpoint;
    validated.split = split;
    validated.model = if save_pipeline.source == "builtin" {
        request.model.trim().to_string()
    } else {
        String::new()
    };
    validated.raw_root = if save_pipeline.source == "builtin" {
        artifact_from_check_for_input(&request.raw_root, "folder")
    } else {
        PlanArtifact::default()
    };
    validated.media_root = if save_pipeline.source == "builtin" {
        artifact_from_check_for_input(&request.media_root, "folder")
    } else {
        PlanArtifact::default()
    };
    validated.ckpt_root = if save_pipeline.source == "builtin" {
        artifact_from_check_for_input(
            if plan.ckpt_root.path.trim().is_empty() {
                request.ckpt_root.trim()
            } else {
                plan.ckpt_root.path.trim()
            },
            "folder",
        )
    } else {
        PlanArtifact::default()
    };
    validated.model_options = save_pipeline
        .builtin
        .as_ref()
        .map(|choice| choice.model.options.clone())
        .unwrap_or_default();
    validated.eval_protocol = if save_pipeline.source == "builtin" {
        eval_protocol.to_string()
    } else {
        DEFAULT_EVAL_PROTOCOL.to_string()
    };
    validated.evaluate = save_pipeline.source == "builtin" && request.evaluate;
    validated.eval_preset = eval_preset;
    validated.scene_ids = selection.scene_ids;
    validated.perturb = selection.perturb;
    validated.repair = selection.repair;
    validated.record_protocol = selection.record_protocol;
    validated.plugin_python = plugin_python;
    validated.capture_features = capture_features;
    validated.capture_max_bytes = capture_max_bytes;
    validated.code = own.map(|own| own.code);
    validated.work_dir = if save_pipeline.source == "builtin" {
        WORK_IN_SCRATCH.to_string()
    } else {
        String::new()
    };
    validated.model_resources =
        save_pipeline.builtin.as_ref().map(BuiltinChoice::resources).transpose()?;
    // The run's python is read again too: its coperceive (PYTHONPATH, its commit) and the
    // --time estimate are never taken from the client's plan.
    let mut run_interpreter = save_pipeline.run_interpreter.clone();
    let mut time_estimate = None;
    let mut job_facts = None;
    if let Some(found) = run_interpreter.as_mut() {
        checks.push(interpreter_plan_check(found));
        if let Some(choice) = &save_pipeline.builtin {
            let (estimate, facts, checked) = read_python_facts(
                runner,
                choice,
                found,
                &validated.split.path,
                &validated.scene_ids,
                option_paths(&typed, &validated.ckpt_root.path),
                validated.repair.as_ref(),
            )?;
            checks.push(checked);
            time_estimate = estimate;
            job_facts = facts;
        }
    }
    validated.run_interpreter = run_interpreter;
    validated.time_estimate = time_estimate;
    validated.job_facts = job_facts;
    validated.partition_max_time = if save_pipeline.builtin.is_some() {
        partition_max_time(entry)
    } else {
        None
    };
    validated.logs_dir = if save_pipeline.builtin.is_some() {
        Some(builtin_logs_dir(remote_home.as_deref())?)
    } else {
        None
    };
    validated.checks = checks;
    validated.output_dir = output_dir;
    validated.scratch_dir = profile.scratch_template.clone();
    validated.gres = gres;
    validated.contract_check_script = contract_check_script;
    validated.saved_path = None;

    let value = serde_json::to_value(&validated)
        .map_err(|error| format!("Could not serialise the run plan: {error}"))?;
    if let Some(found) = find_credential(&value, "plan") {
        return Err(format!(
            "The run plan contains {found}; refusing to save it. Secrets must come from the \
             environment, never from a plan."
        ));
    }
    let serialized = serde_json::to_string_pretty(&validated)
        .map_err(|error| format!("Could not serialise the run plan: {error}"))?;
    let result = runner
        .run(&write_plan_script(&final_path), WRITE_TIMEOUT, Some(&serialized))
        .map_err(|error| format!("Could not write the plan on the cluster: {error}"))?;
    if !result.success {
        return Err(format!(
            "Could not write the plan to {final_path}. {}",
            result.stderr.trim()
        ));
    }
    let read_back = runner
        .run(&read_file_script(&final_path), READ_TIMEOUT, None)
        .map_err(|error| format!("Could not verify the saved plan: {error}"))?;
    if !read_back.success {
        return Err(format!(
            "The plan was written to {final_path}, but it could not be read back for verification."
        ));
    }
    let saved: RunPlan = serde_json::from_str(&read_back.stdout)
        .map_err(|error| format!("The saved plan could not be read back as JSON: {error}"))?;
    if saved.id != validated.id {
        return Err("The saved plan read back with a different id.".to_string());
    }
    let mut saved_plan = saved;
    saved_plan.saved_path = Some(final_path);
    Ok(saved_plan)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::hpc::{ArgumentRole, EnvironmentSetup, JobDefaults};
    use crate::ssh::CommandResult;
    use std::sync::Mutex;

    type CallLog = std::sync::Arc<Mutex<Vec<(String, Option<String>)>>>;

    #[derive(Default)]
    struct FakeRunner {
        calls: CallLog,
        responses: Mutex<Vec<(String, CommandResult)>>,
    }

    impl FakeRunner {
        fn calls(&self) -> CallLog {
            std::sync::Arc::clone(&self.calls)
        }

        fn with(self, needle: &str, stdout: &str) -> Self {
            self.with_result(needle, stdout, true)
        }

        fn with_result(self, needle: &str, stdout: &str, success: bool) -> Self {
            self.responses.lock().unwrap().push((
                needle.to_string(),
                CommandResult {
                    success,
                    stdout: stdout.to_string(),
                    stderr: if success {
                        String::new()
                    } else {
                        "fake failure".to_string()
                    },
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

    /// Records plan writes and answers the bounded revalidation checks, then
    /// returns the written JSON for the read-back verification.
    struct EchoRunner {
        written: Mutex<Vec<(String, Option<String>)>>,
        pipeline_json: Option<String>,
        model_list: Option<String>,
    }

    impl EchoRunner {
        fn new() -> Self {
            Self {
                written: Mutex::new(Vec::new()),
                pipeline_json: None,
                model_list: None,
            }
        }
    }

    /// What the version script prints for a coperceive that answers.
    const VERSION_REPLY: &str =
        "\nCOPERCEIVE_RUNS\ncoperceive 0.4.1\n\nCOPERCEIVE_ANSWER=0\n";

    impl RemoteRunner for EchoRunner {
        fn run(
            &self,
            remote_cmd: &str,
            _timeout: Duration,
            stdin: Option<&str>,
        ) -> Result<CommandResult, String> {
            self.written
                .lock()
                .unwrap()
                .push((remote_cmd.to_string(), stdin.map(str::to_string)));
            if remote_cmd.contains("coperceive-pipeline.json") {
                let stdout = self.pipeline_json.clone().unwrap_or_else(|| {
                    r#"{"name":"contract-check","script":"/data/code/pipelines/contract_pipeline.py","interpreter":["/usr/bin/python3"],"environment":{"kind":"none"},"arguments":[{"name":"checkpoint","kind":"path","role":"checkpoint","required":true},{"name":"split","kind":"path","role":"test_data","required":true},{"name":"extra","kind":"str"}]}"#.to_string()
                });
                return Ok(CommandResult {
                    success: true,
                    stdout,
                    stderr: String::new(),
                });
            }
            if remote_cmd.contains("coperceive-check:model-list") {
                return Ok(CommandResult {
                    success: true,
                    stdout: self.model_list.clone().unwrap_or_default(),
                    stderr: String::new(),
                });
            }
            if remote_cmd.contains("coperceive-check:plan-python") {
                return Ok(CommandResult {
                    success: true,
                    stdout: "ROOT=/data/code/coperceive\nSAMPLES=1490\n".to_string(),
                    stderr: String::new(),
                });
            }
            if remote_cmd.contains("coperceive-check:plan-read") {
                let payload = self
                    .written
                    .lock()
                    .unwrap()
                    .iter()
                    .rev()
                    .find(|(command, _)| command.contains("coperceive-check:plan-write"))
                    .and_then(|(_, stdin)| stdin.clone())
                    .unwrap_or_default();
                return Ok(CommandResult {
                    success: true,
                    stdout: payload,
                    stderr: String::new(),
                });
            }
            let stdout = if remote_cmd.contains("coperceive-check:plan-path") {
                "EXISTS=1\nREADABLE=1\nEXEC=0\nISDIR=0\nREALPATH=/data/code/checkpoints/model.pt\nSHA256=abc123\n"
            } else if remote_cmd.contains("coperceive-check:plan-env") {
                "MODULE=/usr/share/lmod/lmod/libexec/lmod\nLMOD=/usr/share/lmod/lmod/libexec/lmod\nAPPTAINER=\nSINGULARITY=\nPYTHON3=/usr/bin/python3\nCOPERCEIVE=/apps/coperceive/bin/coperceive\nHOME=/home/bob\n"
            } else if remote_cmd.contains("coperceive-check:coperceive-version") {
                VERSION_REPLY
            } else if remote_cmd.contains("coperceive-check:plan-folders") {
                "SCRATCH_OK=1\nRESULTS_OK=1\n"
            } else {
                ""
            };
            Ok(CommandResult {
                success: true,
                stdout: stdout.to_string(),
                stderr: String::new(),
            })
        }
    }

    const CLUSTER_B: &str = include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/tests/fixtures/hpc/cluster-b.json"
    ));

    fn entry() -> ServerEntry {
        serde_json::from_str(CLUSTER_B).expect("cluster-b fixture")
    }

    /// That server as Test connection saves it: its profile names only the SSH alias, and
    /// the host, the account and the jump host stand in the settings read from `ssh -G`.
    fn tested_entry() -> ServerEntry {
        let mut entry = entry();
        entry.ssh = Some(crate::server_profiles::SshHostSettings {
            alias: "cluster-b".to_string(),
            hostname: Some("cluster-b.internal.example.org".to_string()),
            user: Some("bob".to_string()),
            proxy_jump: Some("alice@jump.example.org:2222".to_string()),
            ..Default::default()
        });
        entry
    }

    fn pipeline() -> PipelineSpec {
        PipelineSpec {
            name: "contract-check".to_string(),
            script: "/data/code/pipelines/contract_pipeline.py".to_string(),
            interpreter: vec!["/usr/bin/python3".to_string()],
            environment: EnvironmentSetup::default(),
            arguments: vec![
                crate::hpc::ArgumentSpec {
                    name: "checkpoint".to_string(),
                    kind: ArgumentKind::Path,
                    help: "weights".to_string(),
                    required: true,
                    default: None,
                    choices: Vec::new(),
                    multiple: false,
                    role: ArgumentRole::Checkpoint,
                },
                crate::hpc::ArgumentSpec {
                    name: "split".to_string(),
                    kind: ArgumentKind::Path,
                    help: "test split".to_string(),
                    required: true,
                    default: None,
                    choices: Vec::new(),
                    multiple: false,
                    role: ArgumentRole::TestData,
                },
                crate::hpc::ArgumentSpec {
                    name: "extra".to_string(),
                    kind: ArgumentKind::Str,
                    help: "hostile test value".to_string(),
                    required: false,
                    default: None,
                    choices: Vec::new(),
                    multiple: false,
                    role: ArgumentRole::Other,
                },
            ],
            output_contract: "coperceive-pipeline-1".to_string(),
            description: String::new(),
        }
    }

    fn request() -> RunPlanRequest {
        let mut values = BTreeMap::new();
        values.insert(
            "checkpoint".to_string(),
            serde_json::json!("/data/code/checkpoints/model.pt"),
        );
        values.insert(
            "split".to_string(),
            serde_json::json!("/data/code/splits/test.txt"),
        );
        values.insert("extra".to_string(), serde_json::json!("a b; touch /tmp/x"));
        RunPlanRequest {
            profile_id: entry().id,
            pipeline: pipeline(),
            pipeline_source: "custom".to_string(),
            registration_path: Some("/data/code/pipelines/coperceive-pipeline.json".to_string()),
            plugin_manifest: None,
            values,
            checkpoint: "/data/code/checkpoints/model.pt".to_string(),
            split: "/data/code/splits/test.txt".to_string(),
            model: String::new(),
            raw_root: String::new(),
            media_root: String::new(),
            ckpt_root: String::new(),
            eval_protocol: "default".to_string(),
            eval_preset: String::new(),
            plugin_python: String::new(),
            environment_override: None,
            evaluate: false,
            scene_ids: Vec::new(),
            perturb: String::new(),
            repair: None,
            record_protocol: false,
            capture_features: false,
            capture_max_bytes: None,
            option_order: Vec::new(),
            code: None,
            no_recorded_python: false,
            checked_code: None,
        }
    }

    #[test]
    fn feature_capture_is_checked_as_model_run_checks_it() {
        assert_eq!(requested_capture(false, None, true), Ok((false, None)));
        assert_eq!(requested_capture(true, None, true), Ok((true, None)));
        assert_eq!(requested_capture(true, Some(1), true), Ok((true, Some(1))));
        for (capture, budget, builtin, says) in [
            (
                false,
                Some(10),
                true,
                "applies only when the run saves feature maps",
            ),
            (true, Some(0), true, "whole number of bytes above 0"),
            (
                true,
                None,
                false,
                "Only a built-in model run can save feature maps",
            ),
        ] {
            let error = requested_capture(capture, budget, builtin).expect_err(says);
            assert!(error.contains(says), "{error}");
        }
        let mut argv = vec!["run".to_string()];
        push_capture(&mut argv, false, None);
        assert_eq!(argv, ["run"]);
        push_capture(&mut argv, true, Some(5));
        assert_eq!(
            argv,
            ["run", "--capture-features", "--capture-max-bytes", "5"]
        );
        // Off is not written into a saved plan, so a plan without capture keeps its JSON.
        let plain = serde_json::to_value(RunPlan::default()).expect("json");
        assert!(plain.get("capture_features").is_none());
        assert!(plain.get("capture_max_bytes").is_none());
        let on = RunPlan {
            capture_features: true,
            capture_max_bytes: Some(5),
            ..RunPlan::default()
        };
        let json = serde_json::to_value(&on).expect("json");
        assert_eq!(json["capture_features"], serde_json::json!(true));
        assert_eq!(json["capture_max_bytes"], serde_json::json!(5));
        assert_eq!(serde_json::from_value::<RunPlan>(json).expect("back"), on);
    }

    fn checked_runner() -> FakeRunner {
        FakeRunner::default()
            .with(
                "coperceive-check:plan-path",
                "EXISTS=1\nREADABLE=1\nEXEC=0\nISDIR=0\nREALPATH=/data/code/checkpoints/model.pt\nSHA256=abc123\n",
            )
            .with(
                "coperceive-check:plan-env",
                "MODULE=/usr/share/lmod/lmod/libexec/lmod\nLMOD=/usr/share/lmod/lmod/libexec/lmod\nAPPTAINER=\nSINGULARITY=\nPYTHON3=/usr/bin/python3\nCOPERCEIVE=/apps/coperceive/bin/coperceive\nHOME=/home/bob\n",
            )
            .with("coperceive-check:coperceive-version", VERSION_REPLY)
            .with(
                "coperceive-check:plan-folders",
                "SCRATCH_OK=1\nRESULTS_OK=1\n",
            )
            .with("coperceive-check:model-list", MODEL_LIST_JSON)
            .with("coperceive-check:plan-python", "ROOT=/data/code/coperceive\nSAMPLES=1490\n")
    }

    /// `coperceive model list --json` on a cluster with Griffin installed: the
    /// manifest is a resolved path, with what each model needs (models/commands.py).
    const MODEL_LIST_JSON: &str = r#"{
  "format": "coperceive-model-list",
  "format_version": 1,
  "plugins": [
    {
      "error": null,
      "location": "coperceive_griffin_model:MANIFEST",
      "manifest": "/data/code/griffin/coperceive_griffin_model/model.yaml",
      "models": {
        "vehicle-side": {"cpus": 8, "depends_on": [], "gpu": true, "memory_gb": 64, "options": ["ckpt_root", "det_json", "min_score", "nusc_root", "subset"], "transient_artifacts": [], "seconds_per_sample": 0.394, "staging_seconds": 700.0, "conversion_seconds": 100.0},
        "drone-side": {"cpus": 8, "depends_on": [], "gpu": true, "memory_gb": 64, "options": ["ckpt_root", "subset"], "transient_artifacts": ["track_query"]},
        "fusion": {"cpus": 4, "depends_on": ["drone-side"], "gpu": true, "memory_gb": 32, "options": ["ckpt_root"], "transient_artifacts": []},
        "weights-from-option": {"cpus": 1, "depends_on": [], "gpu": false, "memory_gb": 2, "options": ["checkpoint"], "transient_artifacts": []}
      },
      "modules": ["nvidia/cuda-11.8", "nvidia/cuda-11.x_cudnn-8.6"],
      "name": "griffin",
      "source": "entry-point"
    }
  ]
}"#;

    /// A cluster with Griffin installed. It answers the read-only checks, keeps the
    /// one plan write for the read-back, and reports `directories` as folders.
    struct GriffinCluster {
        model_list: Result<String, String>,
        /// The answer to the version script; None is a coperceive that answers.
        version_answer: Option<Result<CommandResult, String>>,
        directories: Vec<String>,
        /// The interpreter check's answer per program (`coperceive-check:plan-interpreter`);
        /// any other program is a console script with a python beside it, or a python
        /// outside any venv.
        interpreters: Vec<(String, String)>,
        /// The run's python's answer to `coperceive-check:plan-python`.
        python_facts: String,
        /// The answer to `coperceive-check:model-code`: the clone folder and its record.
        model_code: Mutex<String>,
        /// The timeout the `plan-python` check ran under.
        facts_timeout: Mutex<Option<Duration>>,
        calls: Mutex<Vec<String>>,
        written: Mutex<Option<String>>,
    }

    impl GriffinCluster {
        fn new() -> Self {
            Self {
                model_list: Ok(MODEL_LIST_JSON.to_string()),
                version_answer: None,
                directories: vec!["/data/scenes/val".to_string()],
                interpreters: Vec::new(),
                python_facts: "ROOT=/data/code/coperceive\nSAMPLES=1490\n".to_string(),
                model_code: Mutex::default(),
                facts_timeout: Mutex::new(None),
                calls: Mutex::new(Vec::new()),
                written: Mutex::new(None),
            }
        }

        fn with_interpreter(mut self, program: &str, answer: &str) -> Self {
            self.interpreters.push((program.to_string(), answer.to_string()));
            self
        }
    }

    /// `(program, mode)` of a `sh -c '<script>' sh <program> <mode>` check.
    fn program_and_mode(remote_cmd: &str) -> (String, String) {
        let rest = remote_cmd.rsplit_once("' sh ").map(|(_, rest)| rest).unwrap_or("");
        let mut words = rest.split(' ').map(|word| word.trim_matches('\'').to_string());
        (words.next().unwrap_or_default(), words.next().unwrap_or_default())
    }

    impl RemoteRunner for GriffinCluster {
        fn run(
            &self,
            remote_cmd: &str,
            timeout: Duration,
            stdin: Option<&str>,
        ) -> Result<CommandResult, String> {
            for forbidden in ["sbatch", "scancel", "squeue"] {
                assert!(!remote_cmd.contains(forbidden), "{remote_cmd}");
            }
            self.calls.lock().unwrap().push(remote_cmd.to_string());
            let ok = |stdout: String| {
                Ok(CommandResult { success: true, stdout, stderr: String::new() })
            };
            if remote_cmd.contains("coperceive-check:model-list") {
                return match &self.model_list {
                    Ok(stdout) => ok(stdout.clone()),
                    Err(stderr) => Ok(CommandResult {
                        success: false,
                        stdout: String::new(),
                        stderr: stderr.clone(),
                    }),
                };
            }
            if remote_cmd.contains("coperceive-check:plan-path") {
                let path = remote_cmd
                    .rsplit_once(" sh ")
                    .map(|(_, rest)| rest.trim().trim_matches('\'').to_string())
                    .unwrap_or_default();
                return ok(if self.directories.contains(&path) {
                    format!(
                        "EXISTS=1\nREADABLE=1\nEXEC=1\nISDIR=1\nREALPATH={path}\nSHA256=\n\
                         FILES=12\nLISTING_SHA256={}\n",
                        "1f".repeat(32)
                    )
                } else {
                    format!(
                        "EXISTS=1\nREADABLE=1\nEXEC={}\nISDIR=0\nREALPATH={path}\nSHA256={}\n",
                        if path.ends_with("/bin/python") { 1 } else { 0 },
                        "ab".repeat(32)
                    )
                });
            }
            if remote_cmd.contains("coperceive-check:plan-interpreter") {
                let (program, mode) = program_and_mode(remote_cmd);
                if let Some((_, answer)) =
                    self.interpreters.iter().find(|(name, _)| *name == program)
                {
                    return ok(answer.clone());
                }
                let beside = format!("{}python", program.trim_end_matches("coperceive"));
                return ok(if mode == "script" {
                    format!("BESIDE={beside}\nPYTHON={beside}\nPYVENV_CFG=\n")
                } else {
                    format!("PYTHON={program}\nPYVENV_CFG=\n")
                });
            }
            if remote_cmd.contains("coperceive-check:model-code") {
                return ok(self.model_code.lock().unwrap().clone());
            }
            if remote_cmd.contains("coperceive-check:plan-python") {
                *self.facts_timeout.lock().unwrap() = Some(timeout);
                return ok(self.python_facts.clone());
            }
            if remote_cmd.contains("coperceive-check:plan-env") {
                return ok("MODULE=/usr/share/lmod/lmod/libexec/lmod\nLMOD=x\nAPPTAINER=\n\
                           SINGULARITY=\nPYTHON3=/usr/bin/python3\nCOPERCEIVE=\nHOME=/home/bob\n"
                    .to_string());
            }
            if remote_cmd.contains("coperceive-check:coperceive-version") {
                return self
                    .version_answer
                    .clone()
                    .unwrap_or_else(|| ok(VERSION_REPLY.to_string()));
            }
            if remote_cmd.contains("coperceive-check:plan-folders") {
                return ok("SCRATCH_OK=1\nRESULTS_OK=1\n".to_string());
            }
            if remote_cmd.contains("coperceive-check:plan-write") {
                *self.written.lock().unwrap() = stdin.map(str::to_string);
                return ok(String::new());
            }
            if remote_cmd.contains("cat -- \"$1\"") {
                return ok(self.written.lock().unwrap().clone().unwrap_or_default());
            }
            Ok(CommandResult {
                success: false,
                stdout: String::new(),
                stderr: format!("unexpected command {remote_cmd}"),
            })
        }
    }

    /// What NewEvaluation.tsx sends for Griffin vehicle-side on cluster-b: the scenes
    /// folder as the split and no checkpoint (the model pins its own weights).
    fn griffin_request() -> RunPlanRequest {
        let mut req = request();
        req.pipeline_source = "builtin".to_string();
        req.pipeline.name = "griffin".to_string();
        req.pipeline.script = "/data/code/griffin/coperceive_griffin_model/model.yaml".to_string();
        req.pipeline.arguments = Vec::new();
        req.registration_path = None;
        req.plugin_manifest = Some("/data/code/griffin/coperceive_griffin_model/model.yaml".to_string());
        req.values.clear();
        req.checkpoint = String::new();
        req.split = "/data/scenes/val".to_string();
        req.model = "vehicle-side".to_string();
        req.raw_root = "/data/scenes/raw".to_string();
        req.media_root = "/data/scenes/raw".to_string();
        req.ckpt_root = "/data/scenes/ckpts".to_string();
        req.eval_protocol = "default".to_string();
        req
    }

    #[test]
    fn a_builtin_plan_passes_model_run_its_own_output_flags_and_no_output_dir() {
        let cluster = GriffinCluster::new();
        let built = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &built, &griffin_request()).expect("save");
        for argv in [&built.argv, &saved.argv] {
            assert!(
                !argv.iter().any(|word| word.starts_with("--output-dir")),
                "{argv:?}"
            );
            let at = |flag: &str| argv.iter().position(|word| word == flag).map(|i| argv[i + 1].clone());
            assert_eq!(at("--out"), Some(saved.output_dir.clone()));
            assert_eq!(at("--run-id"), Some(saved.id.clone()));
            // The work directory is the job's scratch (the CLI's `--work "$SCRATCH/work"`).
            assert_eq!(at("--work"), Some("$SCRATCH_DIR/work".to_string()));
        }
    }

    #[test]
    fn a_plugin_interpreter_is_recorded_and_passed_last_on_build_and_save() {
        let cluster = GriffinCluster::new();
        // No override: the run line names none, as before.
        let plain = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        assert!(!plain.argv.iter().any(|word| word == "--plugin-python"), "{:?}", plain.argv);
        assert!(plain.plugin_python.is_empty());
        let mut req = griffin_request();
        req.plugin_python = "/opt/envs/opencood official/bin/python".to_string();
        let built = build_run_plan(&cluster, &entry(), &req).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &built, &req).expect("save");
        for plan in [&built, &saved] {
            assert_eq!(plan.plugin_python, req.plugin_python);
            // Last, exactly as given, as the CLI's job line ends.
            assert_eq!(
                &plan.argv[plan.argv.len() - 2..],
                ["--plugin-python", "/opt/envs/opencood official/bin/python"]
            );
        }
        // An older client's save request without the field keeps the plan's value.
        let mut older = req.clone();
        older.plugin_python = String::new();
        let kept = save_run_plan(&cluster, &entry(), &built, &older).expect("save");
        assert_eq!(kept.plugin_python, req.plugin_python);
        // Blank is no override.
        req.plugin_python = "   ".to_string();
        let blank = build_run_plan(&cluster, &entry(), &req).expect("blank");
        assert!(blank.plugin_python.is_empty() && !blank.argv.contains(&"--plugin-python".to_string()));
    }

    /// Model code is planned from the registration and what the server says of the clone; a
    /// save asks again, and never keeps the interpreter the earlier plan found.
    #[test]
    fn a_run_of_registered_code_takes_the_recorded_interpreter_when_planned_and_when_saved() {
        let mut cluster = GriffinCluster::new();
        let options = "\"options\": [\"code_dir\", \"code_package\", \"code_build\", ";
        cluster.model_list = Ok(MODEL_LIST_JSON.replace("\"options\": [", options));
        // The checkpoints folder and the clone folder, in the order they are asked about.
        cluster.python_facts.push_str("KINDS=dir,dir\n");
        let says = |record: &str| {
            *cluster.model_code.lock().unwrap() = format!(
                "\ncoperceive-model-code\nCLONE=1\nBUILT=1\n{record}\ncoperceive-model-code-end\n"
            );
        };
        let mut req = griffin_request();
        let commit = "0123456789abcdef0123456789abcdef01234567";
        req.code = Some(CodeChoice {
            url: "https://github.com/example-lab/example-model".to_string(),
            commit: commit.to_string(),
            package: "example_pkg".to_string(),
            python: None,
            build: true,
        });
        says("RECORD=1\n/opt/envs/a/bin/python\n");
        let built = build_run_plan(&cluster, &entry(), &req).expect("build");
        let words = |plan: &RunPlan| plan.argv.join(" ");
        assert!(words(&built).ends_with(" --plugin-python /opt/envs/a/bin/python"));
        let folder = format!(
            "{}/coperceive-models/github.com/example-lab/example-model/{commit}",
            entry().profile.results_root.trim_end_matches('/')
        );
        let passed = format!(
            " --option code_dir={folder} --option code_package=example_pkg --option code_build=true "
        );
        assert!(words(&built).contains(&passed), "{}", words(&built));
        let code = built.code.clone().expect("recorded in the plan");
        assert_eq!((code.commit.as_str(), code.build, code.listed), (commit, true, true));
        assert!(built.checks.iter().any(|row| row.name == "model-code" && row.ok));
        // The clone folder is one of the paths the job spec needs the kind of, so it is asked
        // about when the plan is built and when it is saved.
        let clone = |plan: &RunPlan| {
            let facts = plan.job_facts.as_ref().expect("facts");
            facts.option_paths.iter().find(|(path, _)| *path == folder).map(|(_, kind)| kind.clone())
        };
        assert_eq!(clone(&built).as_deref(), Some("dir"));

        says("RECORD=0");
        let saved = save_run_plan(&cluster, &entry(), &built, &req).expect("save");
        assert!(words(&saved).ends_with(" --no-recorded-python"), "{}", words(&saved));
        assert!(saved.plugin_python.is_empty() && !words(&saved).contains("--plugin-python"));
        assert_eq!(clone(&saved).as_deref(), Some("dir"));

        says("WHY=mode /data/x");
        let error = save_run_plan(&cluster, &entry(), &built, &req).expect_err("a bad record");
        assert!(error.contains("/data/x is writable by the group or by others"), "{error}");
        *cluster.model_code.lock().unwrap() = String::new();
        let error = build_run_plan(&cluster, &entry(), &req).expect_err("no answer");
        assert!(error.contains("so the plan stops"), "{error}");

        // The interpreter field wins, and a plan without model code asks nothing of all this.
        says("RECORD=1\n/opt/envs/a/bin/python\n");
        req.plugin_python = "/opt/envs/b/bin/python".to_string();
        let given = build_run_plan(&cluster, &entry(), &req).expect("given");
        assert!(words(&given).ends_with(" --plugin-python /opt/envs/b/bin/python"));
        cluster.calls.lock().unwrap().clear();
        let plain = build_run_plan(&cluster, &entry(), &griffin_request()).expect("plain");
        assert!(plain.code.is_none() && !words(&plain).contains("recorded-python"));
        let calls = cluster.calls.lock().unwrap();
        assert!(!calls.iter().any(|call| call.contains("model-code")), "{calls:?}");
    }

    /// Registered code, config overrides and a feature capture on one run line, in the order
    /// `tests/test_plan_parity.py` holds the CLI's job line to: the options, the capture, then
    /// the word that says where the interpreter comes from. A capsule's job names the clone
    /// folder itself and takes no record; its line keeps the same order.
    #[test]
    fn registered_code_overrides_and_a_feature_capture_share_the_run_line_in_the_clis_order() {
        let mut cluster = GriffinCluster::new();
        let options = "\"options\": [\"code_dir\", \"code_package\", \"code_build\", \
                       \"config_overrides\", ";
        cluster.model_list = Ok(MODEL_LIST_JSON.replace("\"options\": [", options));
        let commit = "0123456789abcdef0123456789abcdef01234567";
        let folder = format!(
            "{}/coperceive-models/github.com/example-lab/example-model/{commit}",
            entry().profile.results_root.trim_end_matches('/')
        );
        let overrides = r#"config_overrides=[{"path":["a"],"value":2}]"#;
        let mut chosen = griffin_request();
        chosen.capture_features = true;
        chosen.capture_max_bytes = Some(1024);
        let mut again = chosen.clone();
        chosen.values.insert("extras".to_string(), serde_json::json!([overrides]));
        chosen.code = Some(CodeChoice {
            url: "https://github.com/example-lab/example-model".to_string(),
            commit: commit.to_string(),
            package: "example_pkg".to_string(),
            python: None,
            build: false,
        });
        let code_dir = format!("code_dir={folder}");
        let recorded = serde_json::json!([code_dir, "code_package=example_pkg", overrides]);
        again.values.insert("extras".to_string(), recorded);
        again.no_recorded_python = true;
        let record = "RECORD=1\n/opt/envs/a/bin/python\n";
        for (req, record, end) in [
            (&chosen, record, "--plugin-python /opt/envs/a/bin/python"),
            (&chosen, "RECORD=0", "--no-recorded-python"),
            (&again, record, "--no-recorded-python"),
        ] {
            *cluster.model_code.lock().unwrap() = format!(
                "\ncoperceive-model-code\nCLONE=1\nBUILT=0\n{record}\ncoperceive-model-code-end\n"
            );
            let built = build_run_plan(&cluster, &entry(), req).expect("build");
            let saved = save_run_plan(&cluster, &entry(), &built, req).expect("save");
            for plan in [&built, &saved] {
                assert_eq!(plan.code.as_ref().map(|code| code.commit.as_str()), Some(commit));
                assert_eq!((plan.capture_features, plan.capture_max_bytes), (true, Some(1024)));
                let at = plan.argv.iter().position(|word| *word == code_dir).expect("code_dir");
                assert_eq!(
                    plan.argv[at..].join(" "),
                    format!(
                        "{code_dir} --option code_package=example_pkg --option {overrides} \
                         --capture-features --capture-max-bytes 1024 {end}"
                    )
                );
            }
        }
    }

    #[test]
    fn a_relative_or_multi_line_plugin_interpreter_is_refused_before_a_plan_exists() {
        let cluster = GriffinCluster::new();
        for (path, message) in [
            ("envs/opencood/bin/python", "--plugin-python: give a full path (got envs/opencood/bin/python)"),
            ("~/envs/opencood/bin/python", "--plugin-python: give a full path"),
            ("/opt/envs/x\n/bin/python", "line break"),
            ("/opt/envs/x\r/bin/python", "line break"),
            ("/opt/envs/x\u{0}/bin/python", "control"),
        ] {
            let mut req = griffin_request();
            req.plugin_python = path.to_string();
            let error = build_run_plan(&cluster, &entry(), &req).expect_err(path);
            assert!(error.contains(message), "{path:?}: {error}");
        }
        // The save path checks the plan it is sent back too.
        let mut built = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        built.plugin_python = "relative/python".to_string();
        let error = save_run_plan(&cluster, &entry(), &built, &griffin_request()).expect_err("save");
        assert!(error.contains("give a full path"), "{error}");
    }

    #[test]
    fn a_model_without_a_checkpoint_option_gets_none_and_a_given_one_is_refused() {
        let cluster = GriffinCluster::new();
        let plan = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        assert!(
            !plan.argv.iter().any(|word| word.starts_with("checkpoint=")),
            "{:?}",
            plan.argv
        );
        assert!(plan.checkpoint.path.is_empty());
        let mut req = griffin_request();
        req.checkpoint = "/data/code/checkpoints/vehicle.pth".to_string();
        let error = build_run_plan(&cluster, &entry(), &req).expect_err("refused");
        assert!(error.contains("vehicle-side"), "{error}");
        assert!(error.contains("no checkpoint option"), "{error}");
        let error = save_run_plan(&cluster, &entry(), &plan, &req).expect_err("refused at save");
        assert!(error.contains("no checkpoint option"), "{error}");
    }

    #[test]
    fn a_model_that_declares_a_checkpoint_option_takes_the_checkpoint() {
        let cluster = GriffinCluster::new();
        let mut req = griffin_request();
        req.model = "weights-from-option".to_string();
        // This fixture model declares only checkpoint, not the required ckpt_root.
        req.ckpt_root = String::new();
        req.checkpoint = String::new();
        let error = build_run_plan(&cluster, &entry(), &req).expect_err("needs one");
        assert!(error.contains("Choose a checkpoint path"), "{error}");
        req.checkpoint = "/data/code/checkpoints/vehicle.pth".to_string();
        let plan = build_run_plan(&cluster, &entry(), &req).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &plan, &req).expect("save");
        assert!(saved
            .argv
            .contains(&"checkpoint=/data/code/checkpoints/vehicle.pth".to_string()));
        assert_eq!(saved.checkpoint.sha256.as_deref(), Some("ab".repeat(32).as_str()));
    }

    #[test]
    fn a_scenes_directory_survives_save_and_load_with_its_listing_fingerprint() {
        let cluster = GriffinCluster::new();
        let plan = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        assert!(plan.is_saveable(), "checks: {:?}", plan.checks);
        let saved = save_run_plan(&cluster, &entry(), &plan, &griffin_request()).expect("save");
        let loaded =
            crate::job_submit::load_saved_plan(&cluster, &entry().profile, &saved.id).expect("load");
        assert_eq!(loaded.split.kind, "folder");
        let json = serde_json::to_value(&loaded).unwrap();
        assert_eq!(json["split"]["listing_sha256"], serde_json::json!("1f".repeat(32)));
        assert_eq!(json["split"]["file_count"], serde_json::json!(12));
    }

    #[test]
    fn an_empty_scenes_directory_cannot_be_saved() {
        struct Empty(GriffinCluster);
        impl RemoteRunner for Empty {
            fn run(&self, cmd: &str, t: Duration, stdin: Option<&str>) -> Result<CommandResult, String> {
                let mut result = self.0.run(cmd, t, stdin)?;
                result.stdout = result
                    .stdout
                    .replace("FILES=12", "FILES=0")
                    .replace(&"1f".repeat(32), &"e3".repeat(32));
                Ok(result)
            }
        }
        let cluster = GriffinCluster::new();
        let plan = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        let error = save_run_plan(&Empty(GriffinCluster::new()), &entry(), &plan, &griffin_request())
            .expect_err("an empty folder");
        assert!(error.contains("no files"), "{error}");
    }

    #[test]
    #[cfg(unix)]
    fn path_check_fingerprints_a_folder_by_its_file_listing() {
        if !std::path::Path::new("/bin/sh").exists() {
            return;
        }
        let root = std::env::temp_dir().join(format!("cp-listing-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("scenes/val00")).unwrap();
        std::fs::create_dir_all(root.join("scenes/val 01")).unwrap();
        std::fs::write(root.join("scenes/val00/manifest.json"), b"{}").unwrap();
        std::fs::write(root.join("scenes/val 01/manifest.json"), b"{\"a\":1}").unwrap();
        let bin = std::path::PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/bin"));
        let check = || {
            let output = std::process::Command::new("/bin/sh")
                .args([
                    "-c",
                    &format!("{PATH_CHECK_BODY}{SPLIT_LISTING_BODY}"),
                    "sh",
                    &root.join("scenes").to_string_lossy(),
                ])
                .env("PATH", format!("{}:/usr/bin:/bin", bin.display()))
                .output()
                .expect("run sh");
            parse_key_values(&String::from_utf8_lossy(&output.stdout))
        };
        let first = check();
        assert_eq!(first.get("ISDIR").map(String::as_str), Some("1"), "{first:?}");
        assert_eq!(first.get("FILES").map(String::as_str), Some("2"), "{first:?}");
        let listing = first.get("LISTING_SHA256").cloned().unwrap_or_default();
        assert_eq!(listing.len(), 64, "{first:?}");
        assert_eq!(check().get("LISTING_SHA256"), Some(&listing), "deterministic");
        // A file that changes size, or a new file, changes the fingerprint.
        std::fs::write(root.join("scenes/val00/manifest.json"), b"{\"b\":22}").unwrap();
        let resized = check().get("LISTING_SHA256").cloned().unwrap_or_default();
        assert_ne!(resized, listing);
        std::fs::write(root.join("scenes/val00/extra.bin"), b"").unwrap();
        let added = check();
        assert_eq!(added.get("FILES").map(String::as_str), Some("3"));
        assert_ne!(added.get("LISTING_SHA256"), Some(&resized));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn the_manifest_path_comes_from_model_list_json_not_the_entry_point_text() {
        let runner = FakeRunner::default().with("coperceive-check:model-list", MODEL_LIST_JSON);
        let pipelines = list_builtin_pipelines(&runner, &entry()).expect("the list");
        assert_eq!(pipelines.len(), 1);
        assert_eq!(
            pipelines[0].plugin_manifest.as_deref(),
            Some("/data/code/griffin/coperceive_griffin_model/model.yaml")
        );
        let calls = runner.calls();
        let calls = calls.lock().unwrap();
        assert!(calls.iter().any(|(command, _)| command.contains("model list --json")), "{calls:?}");
        // The plain listing's last word is the entry point, never a path. An answer in
        // that form is not the JSON listing: it is refused with the reason, and no
        // pipeline is offered with the entry point text as its manifest.
        let runner = FakeRunner::default().with(
            "coperceive-check:model-list",
            "griffin  entry-point  coperceive_griffin_model:MANIFEST\n",
        );
        let error = read_builtin_plugins(&runner, &entry()).expect_err("not JSON");
        assert!(error.contains("did not answer with the model list"), "{error}");
        let listed = list_builtin_pipelines(&runner, &entry());
        assert_eq!(listed.expect_err("no list, and no pipeline of it"), error);
    }

    #[test]
    fn a_cluster_coperceive_too_old_for_model_list_json_is_named() {
        let mut cluster = GriffinCluster::new();
        cluster.model_list = Err(
            "usage: coperceive [-h] ...\ncoperceive: error: unrecognized arguments: --json\n"
                .to_string(),
        );
        let error = build_run_plan(&cluster, &entry(), &griffin_request()).expect_err("too old");
        assert!(error.contains("too old"), "{error}");
        assert!(error.contains("model list --json"), "{error}");
    }

    /// Runs every command with this machine's `/bin/sh` from `cwd`, as the login shell
    /// runs the remote command string.
    #[cfg(unix)]
    struct LocalShell {
        cwd: std::path::PathBuf,
    }

    #[cfg(unix)]
    impl RemoteRunner for LocalShell {
        fn run(&self, cmd: &str, _timeout: Duration, _stdin: Option<&str>) -> Result<CommandResult, String> {
            let output = std::process::Command::new("/bin/sh")
                .args(["-c", cmd])
                .current_dir(&self.cwd)
                .env("PATH", "/usr/bin:/bin")
                .output()
                .map_err(|error| error.to_string())?;
            Ok(CommandResult {
                success: output.status.success(),
                stdout: String::from_utf8_lossy(&output.stdout).to_string(),
                stderr: String::from_utf8_lossy(&output.stderr).to_string(),
            })
        }
    }

    #[test]
    #[cfg(unix)]
    fn the_model_list_check_runs_a_coperceive_command_with_quoted_words_under_sh() {
        // A venv under a folder whose name has a space, a quote and a `;`: shell_quote
        // single-quotes it, so it must reach `sh -c` as a positional parameter, never
        // inside the single-quoted script body.
        let root = std::env::temp_dir().join(format!("cp-model-list-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let bin = root.join("my env's;touch pwned").join("bin");
        std::fs::create_dir_all(&bin).unwrap();
        let fake = |name: &str, too_old: bool| {
            let python = bin.join(name);
            let json = if too_old {
                "echo \"usage: coperceive [-h] ...\" >&2\n\
                 echo \"coperceive: error: unrecognized arguments: --json\" >&2\nexit 2\n"
                    .to_string()
            } else {
                format!("cat <<'EOF'\n{MODEL_LIST_JSON}\nEOF\nexit 0\n")
            };
            crate::test_seams::write_executable_atomically(
                &python,
                &format!(
                    "#!/bin/sh\n\
                     [ \"$1 $2 $3 $4\" = \"-m coperceive model list\" ] || {{ echo \"bad argv: $*\" >&2; exit 9; }}\n\
                     if [ \"${{5:-}}\" = --json ]; then\n{json}fi\n\
                     echo \"griffin  entry-point  coperceive_griffin_model:MANIFEST\"\n"
                ),
            )
            .expect("write fake coperceive");
            python.to_string_lossy().to_string()
        };
        let runner = LocalShell { cwd: root.clone() };
        let mut entry = entry();
        entry.profile.environment.coperceive_command =
            vec![fake("python", false), "-m".to_string(), "coperceive".to_string()];
        let plugins = read_builtin_plugins(&runner, &entry).expect("model list --json under sh");
        assert_eq!(plugins.len(), 1, "{plugins:?}");
        assert_eq!(plugins[0].name, "griffin");
        // The older coperceive: argparse refuses --json, the plain listing names griffin.
        entry.profile.environment.coperceive_command =
            vec![fake("python-old", true), "-m".to_string(), "coperceive".to_string()];
        let error = read_builtin_plugins(&runner, &entry).expect_err("too old");
        assert_eq!(error, MODEL_LIST_TOO_OLD);
        let listed = list_builtin_pipelines(&runner, &entry).expect("the plain listing");
        assert_eq!(listed.iter().map(|p| p.name.as_str()).collect::<Vec<_>>(), ["griffin"]);
        assert!(!root.join("pwned").exists(), "a word of the command ran as a command");
        let _ = std::fs::remove_dir_all(&root);
    }

    /// Which option names a model's checkpoint reaches the page as the cluster's listing says
    /// it: its name, null for a model without one, and no key when an older listing has none.
    #[test]
    fn the_model_list_says_which_option_names_the_checkpoint() {
        let listing = include_str!("../../tests/fixtures/plan_parity/model_list_no_raw.json");
        let runner = FakeRunner::default().with("coperceive-check:model-list", listing);
        let plugins = read_builtin_plugins(&runner, &entry()).expect("the listing");
        let named = Some(Some("checkpoint".to_string()));
        assert!(plugins[0].models.values().all(|model| model.checkpoint_option == named));

        let three = r#"{"format": "coperceive-model-list", "format_version": 1, "plugins": [
            {"name": "p", "source": "entry-point", "location": "x", "manifest": "/m.yaml",
             "error": null, "modules": [], "models": {
               "named": {"gpu": false, "options": ["weights"], "checkpoint_option": "weights"},
               "none": {"gpu": false, "options": ["checkpoint"], "checkpoint_option": null},
               "older": {"gpu": false, "options": ["checkpoint"]}}}]}"#;
        let runner = FakeRunner::default().with("coperceive-check:model-list", three);
        let plugins = read_builtin_plugins(&runner, &entry()).expect("the listing");
        let page = serde_json::to_value(&plugins[0].models).unwrap();
        assert_eq!(page["named"]["checkpoint_option"], "weights");
        assert_eq!(page["none"].get("checkpoint_option"), Some(&serde_json::Value::Null));
        assert_eq!(page["older"].get("checkpoint_option"), None);
    }

    /// The experiment builder lists models by their `zoo` block, which the app reads from
    /// the cluster's listing: the CLI's real listing of the OpenCOOD plugin (the plan parity
    /// fixture) carries it, a model without one has none, and a block with keys missing,
    /// unknown keys or values of another type never stops the listing from being read.
    #[test]
    fn the_model_list_carries_each_models_zoo_facts() {
        let listing = include_str!("../../tests/fixtures/plan_parity/model_list_no_raw.json");
        let runner = FakeRunner::default();
        let runner = runner.with("coperceive-check:model-list", listing);
        let plugins = read_builtin_plugins(&runner, &entry()).expect("the listing");
        let cobevt = &plugins[0].models["cobevt-lidar-v2xset"];
        assert_eq!(
            cobevt.zoo,
            Some(ZooFacts {
                title: "CoBEVT LiDAR (V2XSet)".to_string(),
                dataset: "v2xset".to_string(),
                fusion: "intermediate".to_string(),
                method: "point_pillar_cobevt".to_string(),
                modalities: vec!["lidar".to_string()],
            })
        );
        let listed = &plugins[0].models;
        assert!(
            listed.values().all(|model| model.zoo.is_some()),
            "every OpenCOOD entry has a zoo block"
        );

        let odd = r#"{"format": "coperceive-model-list", "format_version": 1, "plugins": [
            {"name": "p", "source": "entry-point", "location": "x", "manifest": "/m.yaml",
             "error": null, "modules": [], "models": {
               "plain": {"gpu": false, "options": []},
               "partial": {"gpu": true, "options": [], "zoo": {"title": "T", "later": 1}},
               "typed": {"gpu": true, "options": [],
                         "zoo": {"title": null, "dataset": "v2xset", "modalities": "lidar"}},
               "text": {"gpu": true, "options": [], "zoo": "v2xset"}}}]}"#;
        let runner = FakeRunner::default();
        let runner = runner.with("coperceive-check:model-list", odd);
        let plugins = read_builtin_plugins(&runner, &entry()).expect("still read");
        let models = &plugins[0].models;
        assert_eq!(models["plain"].zoo, None);
        assert_eq!(models["typed"].zoo, None, "a block of other types is none");
        assert_eq!(
            models["text"].zoo, None,
            "a block that is not an object is none"
        );
        let partial = models["partial"].zoo.as_ref().expect("a block");
        assert_eq!(
            (partial.title.as_str(), partial.dataset.as_str()),
            ("T", "")
        );
        let written = serde_json::to_value(&models["plain"]).expect("serialise");
        assert!(
            written.get("zoo").is_none(),
            "no zoo key where the listing had none"
        );
    }

    #[test]
    fn only_argparses_refusal_of_json_means_too_old() {
        struct Fails(&'static str);
        impl RemoteRunner for Fails {
            fn run(&self, _cmd: &str, _t: Duration, _stdin: Option<&str>) -> Result<CommandResult, String> {
                Ok(CommandResult { success: false, stdout: String::new(), stderr: self.0.to_string() })
            }
        }
        // A broken command whose error text happens to echo "--json" is not "too old".
        let error = read_builtin_plugins(
            &Fails("COPERCEIVE_RUNS\nsh: 1: /home/u/my: not found\nenvs/bin/python -m coperceive model list --json\n"),
            &entry(),
        )
        .expect_err("broken");
        assert_ne!(error, MODEL_LIST_TOO_OLD);
        // The home folder is taken out of the line.
        assert!(error.contains("sh: 1: ~/my: not found"), "{error}");
        let error = read_builtin_plugins(
            &Fails("usage: coperceive [-h] ...\ncoperceive: error: unrecognized arguments: --json\n"),
            &entry(),
        )
        .expect_err("too old");
        assert_eq!(error, MODEL_LIST_TOO_OLD);
    }

    const PRESET_HASH_ONE: &str =
        "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
    const PRESET_HASH_TWO: &str =
        "fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210";

    fn eval_preset_list(id: &str, hash: &str) -> String {
        format!(
            r#"{{
  "format": "coperceive-eval-preset-list",
  "format_version": 1,
  "presets": [
    {{"id": "{id}", "title": "Own rules", "summary": "The first set.", "sha256": "{hash}",
     "approximates": null, "config_sha256": "ab12", "requirements": {{}}, "sources": {{}},
     "deviations": [], "config": {{"criterion": "iou_bev", "ranking_scope": "per_frame",
     "gt_scope": "connected_union", "comm_range_m": 70.0}}}},
    {{"id": "preset-older-v2", "title": "Older rules", "summary": "", "sha256": "{PRESET_HASH_TWO}",
     "approximates": "Another toolkit's protocol", "deviations": ["One difference."],
     "config": {{"ranking_scope": "pooled", "gt_scope": "ego_only"}}}}
  ]
}}"#
        )
    }

    #[test]
    fn the_eval_presets_come_from_the_clusters_json_list() {
        let listing = eval_preset_list("preset-one-v1", PRESET_HASH_ONE);
        let runner = FakeRunner::default().with("coperceive-check:eval-presets", &listing);
        let choices = read_eval_presets(&runner, &entry().profile).expect("read");
        assert_eq!(choices.unavailable, None);
        assert_eq!(
            choices.presets,
            [
                EvalPresetChoice {
                    id: "preset-one-v1".to_string(),
                    title: "Own rules".to_string(),
                    summary: "The first set.".to_string(),
                    sha256: PRESET_HASH_ONE.to_string(),
                    approximates: None,
                    ranking_scope: "per_frame".to_string(),
                    gt_scope: "connected_union".to_string(),
                    config_sha256: Some("ab12".to_string()),
                },
                EvalPresetChoice {
                    id: "preset-older-v2".to_string(),
                    title: "Older rules".to_string(),
                    summary: String::new(),
                    sha256: PRESET_HASH_TWO.to_string(),
                    approximates: Some("Another toolkit's protocol".to_string()),
                    ranking_scope: "pooled".to_string(),
                    gt_scope: "ego_only".to_string(),
                    config_sha256: None,
                },
            ]
        );
        let calls = runner.calls();
        let calls = calls.lock().unwrap();
        assert_eq!(calls.len(), 1, "{calls:?}");
        assert!(
            calls[0].0.starts_with(
                "sh -c '# coperceive-check:eval-presets\n\"$@\" eval presets list --json' sh "
            ),
            "{calls:?}"
        );
        assert!(calls[0].1.is_none(), "nothing is sent on stdin");
        drop(calls);

        // Anything but the version-1 list, or one id or hash that could not be a preset's,
        // refuses the whole list: nothing else may reach a job's scoring line.
        for (bad, why) in [
            (
                listing.replace("coperceive-eval-preset-list", "coperceive-model-list"),
                "format",
            ),
            (
                listing.replace("\"format_version\": 1", "\"format_version\": 2"),
                "format",
            ),
            ("evaluation presets: 7\n".to_string(), "did not answer"),
            (
                eval_preset_list("Preset One v1", PRESET_HASH_ONE),
                "not a preset id",
            ),
            (
                eval_preset_list("preset-one-v1 --strict", PRESET_HASH_ONE),
                "not a preset id",
            ),
            (eval_preset_list("", PRESET_HASH_ONE), "not a preset id"),
            (eval_preset_list("preset-one-v1", "abc"), "not a preset id"),
            (
                eval_preset_list("preset-one-v1", &PRESET_HASH_ONE.to_uppercase()),
                "SHA-256",
            ),
        ] {
            let runner = FakeRunner::default().with("coperceive-check:eval-presets", &bad);
            let error = read_eval_presets(&runner, &entry().profile).expect_err(&bad);
            assert!(error.contains(why), "{why}: {error}");
        }
    }

    #[test]
    fn a_coperceive_without_eval_presets_offers_none_and_says_why() {
        struct Fails(&'static str);
        impl RemoteRunner for Fails {
            fn run(
                &self,
                _cmd: &str,
                _t: Duration,
                _stdin: Option<&str>,
            ) -> Result<CommandResult, String> {
                Ok(CommandResult {
                    success: false,
                    stdout: String::new(),
                    stderr: self.0.to_string(),
                })
            }
        }
        let old = "usage: coperceive eval [-h] {run,report,compare} ...\ncoperceive eval: error: \
                   argument eval_command: invalid choice: 'presets' (choose from 'run', 'report', \
                   'compare')\n";
        let choices =
            read_eval_presets(&Fails(old), &entry().profile).expect("too old is no error");
        assert!(choices.presets.is_empty());
        assert_eq!(choices.unavailable.as_deref(), Some(EVAL_PRESETS_TOO_OLD));
        assert!(EVAL_PRESETS_TOO_OLD.contains("scored under the AP protocol alone"));
        assert!(EVAL_PRESETS_TOO_OLD.contains("update coperceive on the cluster"));
        // Any other failure is an error with the cluster's own words, never "too old".
        for other in [
            "sh: 1: /home/u/my env/bin/coperceive: not found\n",
            "coperceive: error: unrecognized arguments: --json\n",
        ] {
            let error = read_eval_presets(&Fails(other), &entry().profile).expect_err(other);
            assert!(error.contains(other.trim()), "{error}");
            assert!(
                error.contains("Check the profile's coperceive command"),
                "{error}"
            );
        }
        // One line, ending in the error the program printed last; and a failure that printed
        // nothing says so instead of leaving an empty gap.
        let traceback = "Traceback (most recent call last):\n  File \"x\", line 1\n\
                         ModuleNotFoundError: No module named 'coperceive'\n";
        assert_eq!(
            read_eval_presets(&Fails(traceback), &entry().profile).expect_err("traceback"),
            "Could not list the evaluation presets on the cluster: ModuleNotFoundError: No \
             module named 'coperceive'. Check the profile's coperceive command, then try again."
        );
        assert_eq!(
            read_eval_presets(&Fails(" \n"), &entry().profile).expect_err("silent"),
            "Could not list the evaluation presets on the cluster: the command failed without \
             printing a message. Check the profile's coperceive command, then try again."
        );
    }

    #[test]
    #[cfg(unix)]
    fn the_eval_presets_check_passes_every_word_of_the_coperceive_command_unchanged() {
        // Spaces, both quotes, `$`, a backtick command, a leading `-` and non-ASCII, in the
        // folder of the program and in its words: each reaches it as one argument, as typed,
        // and none of it runs.
        let root = std::env::temp_dir().join(format!("cp-eval-presets-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let bin = root
            .join("my env's \"$HOME\" `touch pwned` -x über")
            .join("bin");
        std::fs::create_dir_all(&bin).unwrap();
        let listing = eval_preset_list("preset-one-v1", PRESET_HASH_ONE);
        let fake = |name: &str, too_old: bool| {
            let program = bin.join(name);
            let answer = if too_old {
                "echo \"usage: coperceive eval [-h] {run,report,compare} ...\" >&2\n\
                 echo \"coperceive eval: error: argument eval_command: invalid choice: 'presets' \
                 (choose from 'run', 'report', 'compare')\" >&2\nexit 2\n"
                    .to_string()
            } else {
                String::from("cat <<'EOF'\n") + &listing + "\nEOF\n"
            };
            let script =
                String::from("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"${0%/*}/argv.txt\"\n") + &answer;
            crate::test_seams::write_executable_atomically(&program, &script).expect("write fake");
            program.to_string_lossy().to_string()
        };
        let words = [
            "-X",
            "with space",
            "it's \"quoted\"",
            "$HOME",
            "`touch pwned`",
            "naïve-ü",
        ];
        let runner = LocalShell { cwd: root.clone() };
        let mut profile = entry().profile;
        profile.environment.coperceive_command = std::iter::once(fake("coperceive", false))
            .chain(words.iter().map(|word| word.to_string()))
            .collect();
        let choices =
            read_eval_presets(&runner, &profile).expect("eval presets list --json under sh");
        assert_eq!(
            choices
                .presets
                .iter()
                .map(|preset| preset.id.as_str())
                .collect::<Vec<_>>(),
            ["preset-one-v1", "preset-older-v2"]
        );
        let argv = std::fs::read_to_string(bin.join("argv.txt")).expect("the fake's argv");
        let expected: Vec<&str> = words
            .iter()
            .copied()
            .chain(["eval", "presets", "list", "--json"])
            .collect();
        assert_eq!(argv.lines().collect::<Vec<_>>(), expected);

        profile.environment.coperceive_command[0] = fake("coperceive-old", true);
        let choices = read_eval_presets(&runner, &profile).expect("too old under sh");
        assert_eq!(choices.unavailable.as_deref(), Some(EVAL_PRESETS_TOO_OLD));
        assert!(
            !root.join("pwned").exists(),
            "a word of the command ran as a command"
        );
        assert!(
            !bin.join("pwned").exists(),
            "a word of the command ran as a command"
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_gpu_model_without_gpu_discovery_requests_a_gpu_and_the_manifest_cuda_modules() {
        // cluster-b: a modules profile (python/3.12) with no discovery at all.
        let cluster = GriffinCluster::new();
        let plan = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &plan, &griffin_request()).expect("save");
        for plan in [&plan, &saved] {
            assert_eq!(plan.gres.as_deref(), Some("gpu:1"), "as plan_sbatch: --gres=gpu:1");
            assert_eq!(
                plan.environment.modules,
                ["python/3.12", "nvidia/cuda-11.8", "nvidia/cuda-11.x_cudnn-8.6"]
            );
        }
    }

    #[test]
    fn a_gpu_model_on_a_partition_discovery_found_without_gpus_is_refused() {
        let cluster = GriffinCluster::new();
        let entry = entry_with_discovered("main-cpu", &[]);
        let error = build_run_plan(&cluster, &entry, &griffin_request()).expect_err("no GPU");
        assert!(error.contains("needs a GPU"), "{error}");
        assert!(error.contains("main-cpu"), "{error}");
        // With discovered GPUs it is gpu:1, as plan_sbatch writes; the manifest's
        // --constraint picks the type.
        let entry = entry_with_discovered("gpu-a40", &["a40"]);
        let plan = build_run_plan(&cluster, &entry, &griffin_request()).expect("build");
        assert_eq!(plan.gres.as_deref(), Some("gpu:1"));
    }

    /// cluster-b's Griffin with `slurm_constraint: "a40"` on every model, as the real
    /// manifest pins it.
    fn model_list_with_a40_constraint() -> String {
        MODEL_LIST_JSON.replace("\"gpu\": true,", "\"gpu\": true, \"slurm_constraint\": \"a40\",")
    }

    #[test]
    fn the_time_estimate_is_the_clis_time_limit() {
        // coperceive/models/slurm.py time_limit: Griffin over the 1,490-sample fixture.
        assert_eq!(cli_time_limit(0.394, 700.0, 100.0, 1490), "01:00:00");
        assert_eq!(cli_time_limit(0.01, 0.0, 0.0, 5), "00:20:00");
        assert_eq!(cli_time_limit(1.0, 0.0, 0.0, 601), "00:40:00");
        assert_eq!(cli_time_limit(10.0, 0.0, 0.0, 9000), "50:00:00");
        for (text, seconds) in [
            ("30", Some(1800)),
            ("01:00:00", Some(3600)),
            ("1-00:00:00", Some(86_400)),
            ("2-12", Some(216_000)),
            ("1-01:30", Some(91_800)),
            ("infinite", None),
            ("UNLIMITED", None),
        ] {
            assert_eq!(slurm_seconds(text), seconds, "{text}");
        }
    }

    #[test]
    fn a_builtin_plan_carries_the_clis_time_estimate_and_its_pythons_coperceive() {
        let cluster = GriffinCluster::new();
        let mut entry = entry_with_discovered("gpu-a40", &["a40"]);
        entry.discovered.as_mut().unwrap().partitions[0].max_time = Some("2-00:00:00".to_string());
        let built = build_run_plan(&cluster, &entry, &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry, &built, &griffin_request()).expect("save");
        for plan in [&built, &saved] {
            assert_eq!(plan.time_estimate.as_deref(), Some("01:00:00"));
            assert_eq!(plan.partition_max_time.as_deref(), Some("2-00:00:00"));
            assert_eq!(
                plan.run_interpreter.as_ref().and_then(|found| found.package_root.as_deref()),
                Some("/data/code/coperceive")
            );
            let facts = plan.checks.iter().find(|item| item.name == "python-facts").expect("check");
            assert!(facts.detail.contains("1490 samples"), "{}", facts.detail);
        }
        // The python ran with the scenes folder and its own module, every value a parameter.
        let calls = cluster.calls.lock().unwrap();
        let facts = calls.iter().find(|call| call.contains("coperceive-check:plan-python")).unwrap();
        assert!(facts.contains(" /data/scenes/val "), "{facts}");
        // Read-only and time-bounded on the login node: no bytecode written, and the same
        // limit as the split listing, the other probe that reads the whole scenes tree.
        assert!(facts.contains("\"$1\" -B -c "), "{facts}");
        assert_eq!(*cluster.facts_timeout.lock().unwrap(), Some(LISTING_TIMEOUT));
        // A client plan's estimate is never kept: save reads the cluster again.
        drop(calls);
        let mut edited = built.clone();
        edited.time_estimate = Some("99:00:00".to_string());
        let saved = save_run_plan(&cluster, &entry, &edited, &griffin_request()).expect("save");
        assert_eq!(saved.time_estimate.as_deref(), Some("01:00:00"));
    }

    #[test]
    fn a_builtin_plan_logs_to_the_clusters_home_logs_as_the_cli_does() {
        // coperceive model run --slurm: --slurm-logs defaults to ~/logs (commands.py).
        let cluster = GriffinCluster::new();
        let built = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        let mut edited = built.clone();
        edited.logs_dir = Some("/tmp/elsewhere".to_string());
        let saved = save_run_plan(&cluster, &entry(), &edited, &griffin_request()).expect("save");
        for plan in [&built, &saved] {
            assert_eq!(plan.logs_dir.as_deref(), Some("/home/bob/logs"), "never the client's");
        }
        // A custom pipeline keeps its logs in results_root.
        let custom = build_run_plan(&checked_runner(), &entry(), &request()).expect("custom");
        assert_eq!(custom.logs_dir, None);
    }

    #[test]
    fn a_python_that_cannot_import_coperceive_or_names_a_bad_root_is_refused() {
        let mut cluster = GriffinCluster::new();
        cluster.python_facts = String::new();
        let error = build_run_plan(&cluster, &entry(), &griffin_request()).expect_err("no import");
        assert!(error.contains("could not import coperceive"), "{error}");
        cluster.python_facts = "ROOT=/data/x\u{1b}[2J\nSAMPLES=1\n".to_string();
        let error = build_run_plan(&cluster, &entry(), &griffin_request()).expect_err("control");
        assert!(error.contains("PYTHONPATH"), "{error}");
        // Scenes that cannot be counted: no estimate, said so, the walltime is entered.
        cluster.python_facts = "ROOT=/data/code/coperceive\n".to_string();
        let plan = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        assert_eq!(plan.time_estimate, None);
        let facts = plan.checks.iter().find(|item| item.name == "python-facts").unwrap();
        assert!(facts.detail.contains("enter the walltime"), "{}", facts.detail);
    }

    #[test]
    fn a_mixed_partition_gets_gpu_1_and_the_manifest_constraint_picks_the_type() {
        // sinfo lists a100 first: a typed gpu:a100:1 next to --constraint="a40" fits no node.
        let mut cluster = GriffinCluster::new();
        cluster.model_list = Ok(model_list_with_a40_constraint());
        let entry = entry_with_discovered("gpu-mixed", &["a100", "a40"]);
        let plan = build_run_plan(&cluster, &entry, &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry, &plan, &griffin_request()).expect("save");
        for plan in [&plan, &saved] {
            assert_eq!(plan.gres.as_deref(), Some("gpu:1"), "as plan_sbatch: --gres=gpu:1");
            assert_eq!(
                plan.model_resources.as_ref().and_then(|r| r.constraint.as_deref()),
                Some("a40")
            );
        }
    }

    #[test]
    fn a_model_whose_manifest_says_gpu_false_asks_for_no_gpu() {
        let cluster = GriffinCluster::new();
        let mut req = griffin_request();
        req.model = "weights-from-option".to_string();
        req.ckpt_root = String::new();
        req.checkpoint = "/data/code/checkpoints/vehicle.pth".to_string();
        for entry in [entry(), entry_with_discovered("gpu-a40", &["a40"])] {
            let plan = build_run_plan(&cluster, &entry, &req).expect("build");
            let saved = save_run_plan(&cluster, &entry, &plan, &req).expect("save");
            for plan in [&plan, &saved] {
                assert_eq!(plan.gres, None, "plan_sbatch writes no --gres for gpu: false");
            }
        }
    }

    #[test]
    fn a_custom_pipeline_keeps_the_partitions_typed_gpu() {
        let entry = entry_with_discovered("gpu-mixed", &["a100", "a40"]);
        let plan = build_run_plan(&checked_runner(), &entry, &request()).expect("plan");
        assert_eq!(plan.gres.as_deref(), Some("gpu:a100:1"));
    }

    // -- Round 2 (review findings) ------------------------------------------------------

    /// What NewEvaluation.tsx sends for a listed built-in pipeline (`request` in
    /// `checkPlan`): the listing's own spec, source and manifest, which is None when the
    /// cluster could not report one.
    fn ui_request(pipeline: &PipelineEntry) -> RunPlanRequest {
        let mut req = griffin_request();
        req.pipeline = pipeline.spec.clone();
        req.pipeline_source = pipeline.source.clone();
        req.registration_path = pipeline.registration_path.clone();
        req.plugin_manifest = pipeline.plugin_manifest.clone();
        req
    }

    /// A cluster whose coperceive predates `model list --json`: the JSON call fails with
    /// argparse's message, the plain listing names griffin.
    struct TooOld(GriffinCluster);

    impl RemoteRunner for TooOld {
        fn run(&self, cmd: &str, t: Duration, stdin: Option<&str>) -> Result<CommandResult, String> {
            if cmd.contains("model list 2>/dev/null") {
                return Ok(CommandResult {
                    success: true,
                    stdout: "griffin  entry-point  coperceive_griffin_model:MANIFEST\n".to_string(),
                    stderr: String::new(),
                });
            }
            self.0.run(cmd, t, stdin)
        }
    }

    #[test]
    fn a_too_old_cluster_is_named_for_the_request_the_ui_sends() {
        let mut cluster = GriffinCluster::new();
        cluster.model_list = Err(
            "usage: coperceive [-h] ...\ncoperceive: error: unrecognized arguments: --json\n"
                .to_string(),
        );
        let cluster = TooOld(cluster);
        let pipelines = list_builtin_pipelines(&cluster, &entry()).expect("the list");
        let griffin = pipelines.first().expect("griffin is listed by name");
        assert_eq!(griffin.plugin_manifest, None);
        let error = build_run_plan(&cluster, &entry(), &ui_request(griffin)).expect_err("too old");
        assert!(error.contains("too old"), "{error}");
        assert!(error.contains("Update coperceive on the cluster"), "{error}");
    }

    #[test]
    fn a_plugin_whose_manifest_cannot_be_read_shows_the_clusters_reason() {
        let mut cluster = GriffinCluster::new();
        cluster.model_list = Ok(r#"{"format": "coperceive-model-list", "format_version": 1,
            "plugins": [{"name": "griffin", "source": "entry-point",
              "location": "coperceive_griffin_model:MANIFEST", "manifest": null,
              "error": "RuntimeError: CUDA is not available on the login node",
              "modules": [], "models": {}}]}"#
            .to_string());
        let pipelines = list_builtin_pipelines(&cluster, &entry()).expect("the list");
        let griffin = pipelines.first().expect("griffin is listed with its error");
        let error = build_run_plan(&cluster, &entry(), &ui_request(griffin)).expect_err("broken");
        assert!(error.contains("no pipeline manifest"), "{error}");
        assert!(error.contains("CUDA is not available on the login node"), "{error}");
    }

    #[test]
    fn a_listed_griffin_plans_through_the_ui_request_shape() {
        let cluster = GriffinCluster::new();
        let pipelines = list_builtin_pipelines(&cluster, &entry()).expect("the list");
        let plan = build_run_plan(&cluster, &entry(), &ui_request(&pipelines[0])).expect("build");
        assert!(plan.is_saveable(), "{:?}", plan.checks);
    }

    #[test]
    fn a_builtin_plan_records_what_the_manifest_asks_of_the_job() {
        // plan_sbatch writes --cpus-per-task/--mem from the manifest and excludes the
        // closure's transient artefacts from the work copy (coperceive/models/slurm.py).
        let cluster = GriffinCluster::new();
        let built = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &built, &griffin_request()).expect("save");
        for plan in [&built, &saved] {
            let json = serde_json::to_value(plan).unwrap();
            assert_eq!(
                json["model_resources"],
                serde_json::json!({"gpu": true, "cpus": 8, "memory_gb": 64, "transient_artifacts": []}),
                "{json}"
            );
        }
        let mut req = griffin_request();
        req.model = "fusion".to_string();
        let built = build_run_plan(&cluster, &entry(), &req).expect("build fusion");
        let json = serde_json::to_value(&built).unwrap();
        assert_eq!(
            json["model_resources"]["transient_artifacts"],
            serde_json::json!(["drone-side/track_query"]),
            "{json}"
        );
    }

    #[test]
    fn a_builtin_plan_keeps_the_work_directory_in_scratch() {
        // The CLI runs `--work "$SCRATCH/work"` and copies only logs and artefacts home;
        // Griffin's work holds a toolkit copy and the converted dataset.
        let cluster = GriffinCluster::new();
        let built = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &built, &griffin_request()).expect("save");
        for plan in [&built, &saved] {
            let at = plan.argv.iter().position(|word| word == "--work").expect("--work");
            assert_eq!(plan.argv[at + 1], "$SCRATCH_DIR/work");
            assert!(!plan.argv.iter().any(|word| word.starts_with(&plan.output_dir) && word.ends_with("/work")));
        }
    }

    #[test]
    fn a_venv_profile_loads_the_manifest_modules_too() {
        // plan_sbatch writes `module purge` and the manifest's modules whatever the
        // interpreter is (coperceive/models/slurm.py); a venv profile ran Griffin without CUDA.
        let mut entry = entry();
        entry.profile.environment = EnvironmentSetup {
            kind: EnvironmentKind::Venv,
            interpreter: Some("/data/code/venv/bin/python".to_string()),
            coperceive_command: vec![
                "/data/code/venv/bin/python".to_string(),
                "-m".to_string(),
                "coperceive".to_string(),
            ],
            ..EnvironmentSetup::default()
        };
        let cluster = GriffinCluster::new();
        let built = build_run_plan(&cluster, &entry, &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry, &built, &griffin_request()).expect("save");
        for plan in [&built, &saved] {
            assert_eq!(plan.environment.kind, EnvironmentKind::Venv);
            assert_eq!(plan.environment.modules, ["nvidia/cuda-11.8", "nvidia/cuda-11.x_cudnn-8.6"]);
        }
        let script = crate::job_submit::render_run_script(
            &entry.profile,
            &saved,
            &crate::job_submit::SubmitOptions::default(),
        )
        .expect("render")
        .script;
        assert!(
            script.contains("module purge\nmodule load nvidia/cuda-11.8\nmodule load nvidia/cuda-11.x_cudnn-8.6\n"),
            "{script}"
        );
    }

    /// A venv on this cluster's /software/python base, as `pyvenv.cfg` writes it.
    fn venv_answer(python: &str, home: &str, version: &str) -> String {
        let venv = python.trim_end_matches("/bin/python");
        format!(
            "PYTHON={python}\nPYVENV_CFG={venv}/pyvenv.cfg\nPYVENV_LINE=home = {home}\n\
             PYVENV_LINE=version = {version}\n"
        )
    }

    /// The form's submit: its walltime is the plan's estimate, or one the user entered.
    fn render_saved(entry: &ServerEntry, plan: &RunPlan) -> String {
        let walltime = plan.time_estimate.clone().unwrap_or_else(|| "02:00:00".to_string());
        crate::job_submit::render_run_script(
            &entry.profile,
            plan,
            &crate::job_submit::SubmitOptions { walltime, ..Default::default() },
        )
        .expect("render")
        .script
    }

    #[test]
    fn a_venv_interpreter_loads_its_python_module_right_after_module_purge() {
        // plan_sbatch reloads python/<v> from the venv's pyvenv.cfg after `module purge`
        // (coperceive/models/slurm.py interpreter_module); without it a venv on a module's
        // python cannot start on the compute node (libpython not found).
        let mut entry = entry();
        entry.profile.environment = EnvironmentSetup {
            kind: EnvironmentKind::Venv,
            interpreter: Some("/data/code/venv/bin/python".to_string()),
            coperceive_command: vec![
                "/data/code/venv/bin/python".to_string(),
                "-m".to_string(),
                "coperceive".to_string(),
            ],
            ..EnvironmentSetup::default()
        };
        let cluster = GriffinCluster::new().with_interpreter(
            "/data/code/venv/bin/python",
            &venv_answer("/data/code/venv/bin/python", "/software/python/3.9.18/bin", "3.9.18"),
        );
        let built = build_run_plan(&cluster, &entry, &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry, &built, &griffin_request()).expect("save");
        let script = render_saved(&entry, &saved);
        assert!(
            script.contains(
                "module purge\nmodule load python/3.9.18\nmodule load nvidia/cuda-11.8\n\
                 module load nvidia/cuda-11.x_cudnn-8.6\n"
            ),
            "{script}"
        );
        // On a modules profile too: the interpreter's module first, then the profile's own
        // modules and the manifest's, each once.
        let mut modules = self::entry();
        modules.profile.environment.coperceive_command = vec![
            "/data/code/venv/bin/python".to_string(),
            "-m".to_string(),
            "coperceive".to_string(),
        ];
        modules.profile.environment.modules = vec!["nvidia/cuda-11.8".to_string()];
        let built = build_run_plan(&cluster, &modules, &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &modules, &built, &griffin_request()).expect("save");
        let script = render_saved(&modules, &saved);
        assert!(
            script.contains(
                "module purge\nmodule load python/3.9.18\nmodule load nvidia/cuda-11.8\n\
                 module load nvidia/cuda-11.x_cudnn-8.6\n"
            ),
            "{script}"
        );
    }

    #[test]
    fn a_modules_profiles_other_python_module_never_swaps_the_interpreters() {
        // Lmod keeps one module per name: the profile's python/3.11 loaded after the venv's
        // python/3.9.18 would swap it, and the 3.9 venv would run on the wrong base.
        // plan_sbatch loads only the interpreter's python module.
        let mut entry = entry();
        entry.profile.environment.coperceive_command = vec![
            "/data/code/venv/bin/python".to_string(),
            "-m".to_string(),
            "coperceive".to_string(),
        ];
        entry.profile.environment.modules =
            vec!["python/3.11".to_string(), "gcc/12".to_string(), "python/3.9.18".to_string()];
        let cluster = GriffinCluster::new().with_interpreter(
            "/data/code/venv/bin/python",
            &venv_answer("/data/code/venv/bin/python", "/software/python/3.9.18/bin", "3.9.18"),
        );
        let built = build_run_plan(&cluster, &entry, &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry, &built, &griffin_request()).expect("save");
        for plan in [&built, &saved] {
            assert_eq!(
                plan.environment.modules,
                ["python/3.9.18", "gcc/12", "nvidia/cuda-11.8", "nvidia/cuda-11.x_cudnn-8.6"]
            );
        }
        let script = render_saved(&entry, &saved);
        assert!(
            script.contains(
                "module purge\nmodule load python/3.9.18\nmodule load gcc/12\n\
                 module load nvidia/cuda-11.8\nmodule load nvidia/cuda-11.x_cudnn-8.6\n"
            ),
            "{script}"
        );
        assert!(!script.contains("module load python/3.11"), "{script}");
        let comment = script
            .lines()
            .find(|line| line.starts_with('#') && line.contains("python/3.11"))
            .unwrap_or_else(|| panic!("no comment names the dropped module:\n{script}"));
        assert!(comment.contains("python/3.9.18"), "{comment}");
        // Without a known interpreter module the profile's python module stays.
        let unknown = GriffinCluster::new().with_interpreter(
            "/data/code/venv/bin/python",
            "PYTHON=/data/code/venv/bin/python\nPYVENV_CFG=\n",
        );
        let built = build_run_plan(&unknown, &entry, &griffin_request()).expect("build");
        assert_eq!(built.environment.modules[0], "python/3.11");
        assert!(!render_saved(&entry, &built).lines().any(|line| line.starts_with('#') && line.contains("python/3.11")));
    }

    #[test]
    fn the_interpreter_module_follows_the_clis_pyvenv_rule() {
        // home = /software/python/<v>/bin wins; else the version line; else none.
        for (answer, module) in [
            (
                venv_answer("/data/code/venv/bin/python", "/software/python/3.12/bin", "3.12.4"),
                Some("python/3.12"),
            ),
            (
                venv_answer("/data/code/venv/bin/python", "/usr/bin", "3.11.2"),
                Some("python/3.11.2"),
            ),
            ("PYTHON=/data/code/venv/bin/python\nPYVENV_CFG=\n".to_string(), None),
        ] {
            let cluster =
                GriffinCluster::new().with_interpreter("/data/code/venv/bin/python", &answer);
            let mut entry = entry();
            entry.profile.environment.modules = vec!["nvidia/cuda-11.8".to_string()];
            entry.profile.environment.coperceive_command = vec![
                "/data/code/venv/bin/python".to_string(),
                "-m".to_string(),
                "coperceive".to_string(),
            ];
            let built = build_run_plan(&cluster, &entry, &griffin_request()).expect("build");
            let first = built.environment.modules.first().cloned();
            match module {
                Some(module) => assert_eq!(first.as_deref(), Some(module), "{answer}"),
                None => assert!(
                    !built.environment.modules.iter().any(|name| name.starts_with("python/")),
                    "{answer}: {:?}",
                    built.environment.modules
                ),
            }
        }
        // A version that is not a plain module name is refused, never written into the job.
        let cluster = GriffinCluster::new().with_interpreter(
            "/apps/python/3.12/bin/python",
            "PYTHON=/apps/python/3.12/bin/python\nPYVENV_CFG=/apps/python/3.12/pyvenv.cfg\n\
             PYVENV_LINE=version = 3.12; touch /tmp/x\n",
        );
        let mut entry = entry();
        entry.profile.environment.coperceive_command = vec![
            "/apps/python/3.12/bin/python".to_string(),
            "-m".to_string(),
            "coperceive".to_string(),
        ];
        let error =
            build_run_plan(&cluster, &entry, &griffin_request()).expect_err("unsafe version");
        assert!(error.contains("pyvenv.cfg"), "{error}");
    }

    #[test]
    #[cfg(unix)]
    fn the_interpreter_check_reads_pyvenv_cfg_and_the_shebang_on_a_real_shell() {
        // The check itself, run by /bin/sh on real files: a venv's bin/python (a symlink),
        // its pyvenv.cfg, and console scripts with and without a python beside them.
        let root = std::env::temp_dir().join(format!("cp-interp-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let venv = root.join("venv");
        std::fs::create_dir_all(venv.join("bin")).unwrap();
        std::fs::write(
            venv.join("pyvenv.cfg"),
            "home = /software/python/3.9.18/bin\ninclude-system-site-packages = false\n\
             version = 3.9.18\nversion_info = 3.9.18.final.0\n",
        )
        .unwrap();
        std::os::unix::fs::symlink("/bin/sh", venv.join("bin/python")).unwrap();
        let pipx = root.join("bin");
        std::fs::create_dir_all(&pipx).unwrap();
        let script = pipx.join("coperceive");
        std::fs::write(&script, format!("#!{}/bin/python\nimport sys\n", venv.display()))
            .unwrap();
        let run = |program: &str, mode: &str| {
            let output = std::process::Command::new("/bin/sh")
                .args(["-c", &interpreter_check_script(program, mode)])
                .output()
                .unwrap();
            assert!(output.status.success(), "{output:?}");
            String::from_utf8_lossy(&output.stdout).to_string()
        };
        let python = format!("{}/bin/python", venv.display());
        let found = run(&python, "python");
        assert!(found.contains("PYVENV_LINE=home = /software/python/3.9.18/bin\n"), "{found}");
        assert!(found.contains("PYVENV_LINE=version = 3.9.18\n"), "{found}");
        assert!(!found.contains("version_info"), "{found}");
        assert_eq!(pyvenv_module(&found).unwrap(), Some("python/3.9.18".to_string()));
        // No python beside the script: its shebang.
        let shebang = run(&script.display().to_string(), "script");
        assert!(shebang.contains("BESIDE=\n"), "{shebang}");
        assert!(shebang.contains(&format!("SHEBANG=#!{python}\n")), "{shebang}");
        // The script inside the venv: the python beside it.
        std::fs::copy(&script, venv.join("bin/coperceive")).unwrap();
        let beside = run(&format!("{}/bin/coperceive", venv.display()), "script");
        assert!(beside.contains(&format!("BESIDE={python}\n")), "{beside}");
        assert!(beside.contains("PYVENV_LINE=home = /software/python/3.9.18/bin\n"), "{beside}");
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_dependency_loop_in_the_manifest_is_refused_instead_of_hanging() {
        // model_closure marks a model as seen before its dependencies; a loop (A -> B -> A,
        // or a model that depends on itself) must end plan building with a clear message.
        let looped = MODEL_LIST_JSON
            .replace(
                r#""drone-side": {"cpus": 8, "depends_on": []"#,
                r#""drone-side": {"cpus": 8, "depends_on": ["fusion"]"#,
            )
            .replace(
                r#""vehicle-side": {"cpus": 8, "depends_on": []"#,
                r#""vehicle-side": {"cpus": 8, "depends_on": ["vehicle-side"]"#,
            );
        for (model, names) in [
            ("fusion", ["fusion", "drone-side"]),
            ("vehicle-side", ["vehicle-side", "vehicle-side"]),
        ] {
            let (sender, receiver) = std::sync::mpsc::channel();
            let list = looped.clone();
            std::thread::spawn(move || {
                let mut cluster = GriffinCluster::new();
                cluster.model_list = Ok(list);
                let mut req = griffin_request();
                req.model = model.to_string();
                let _ = sender.send(build_run_plan(&cluster, &entry(), &req));
            });
            let result = receiver.recv_timeout(Duration::from_secs(2)).unwrap_or_else(|_| {
                panic!("building a plan for {model} did not finish: the dependency loop hangs")
            });
            let error = result.expect_err("a dependency loop");
            assert!(error.contains("loop"), "{error}");
            for name in names {
                assert!(error.contains(name), "{error}");
            }
        }
    }

    /// cluster-b with Griffin's `slurm_constraint` in the listing, on `partition` with
    /// what discovery found there (`None`: no discovery).
    fn constrained(partition: &str, gpu_types: Option<&[&str]>) -> (ServerEntry, GriffinCluster) {
        let mut entry = match gpu_types {
            Some(types) => entry_with_discovered(partition, types),
            None => entry(),
        };
        entry.profile.defaults.partition = Some(partition.to_string());
        let mut cluster = GriffinCluster::new();
        cluster.model_list = Ok(MODEL_LIST_JSON.replace(
            r#""vehicle-side": {"cpus": 8,"#,
            r#""vehicle-side": {"slurm_constraint": "a40", "cpus": 8,"#,
        ));
        (entry, cluster)
    }

    #[test]
    fn the_manifests_gpu_constraint_is_written_in_every_discovery_state() {
        // plan_sbatch writes resources.slurm_constraint as #SBATCH --constraint="a40" after
        // --time and --signal (Griffin's torch ships SASS for sm_86/sm_80 only). The GPU request is
        // gpu:1 in every state, as plan_sbatch writes it: the constraint picks the type.
        for (partition, types, gres) in [
            ("main", None, "gpu:1"),
            ("gpu-a40", Some(&["a40"][..]), "gpu:1"),
            ("gpu", Some(&["gpu"][..]), "gpu:1"),
            ("gpu-mixed", Some(&["a100", "a40"][..]), "gpu:1"),
        ] {
            let (entry, cluster) = constrained(partition, types);
            let built = build_run_plan(&cluster, &entry, &griffin_request()).expect("build");
            let saved =
                save_run_plan(&cluster, &entry, &built, &griffin_request()).expect("save");
            let script = render_saved(&entry, &saved);
            assert!(script.contains(&format!("#SBATCH --gres={gres}\n")), "{partition}: {script}");
            let lines: Vec<&str> = script.lines().collect();
            let time = lines.iter().position(|line| line.starts_with("#SBATCH --time=")).unwrap();
            assert!(lines[time + 1].starts_with("#SBATCH --signal=B:TERM@"), "{partition}: {script}");
            assert_eq!(lines[time + 2], "#SBATCH --constraint=\"a40\"", "{partition}: {script}");
            assert_eq!(script.matches("--constraint").count(), 1, "{script}");
        }
        // A model without one gets no constraint line.
        let cluster = GriffinCluster::new();
        let built = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &built, &griffin_request()).expect("save");
        assert!(!render_saved(&entry(), &saved).contains("--constraint"));
    }

    #[test]
    fn a_console_script_without_a_python_beside_it_is_recorded_with_its_shebang() {
        // pipx (~/.local/bin/coperceive, a symlink into its own venv) and /usr/local/bin
        // have no python beside the script: environment.json uses the interpreter the
        // script's shebang names, read when the plan is checked, and its venv's module.
        let pipx_python = "/data/code/pipx/venvs/coperceive/bin/python";
        let launcher = format!("'''exec' \"{pipx_python}\" \"$0\" \"$@\"");
        for (shebang, line2) in [
            (format!("#!{pipx_python}"), String::new()),
            // pip's launcher for a path too long for a shebang line.
            ("#!/bin/sh".to_string(), launcher),
        ] {
            let mut entry = entry();
            entry.profile.environment.coperceive_command =
                vec!["/home/bob/.local/bin/coperceive".to_string()];
            let cluster = GriffinCluster::new()
                .with_interpreter(
                    "/home/bob/.local/bin/coperceive",
                    &format!("BESIDE=\nSHEBANG={shebang}\nSHEBANG2={line2}\n"),
                )
                .with_interpreter(
                    pipx_python,
                    &venv_answer(pipx_python, "/software/python/3.11.4/bin", "3.11.4"),
                );
            let built = build_run_plan(&cluster, &entry, &griffin_request()).expect("build");
            let saved =
                save_run_plan(&cluster, &entry, &built, &griffin_request()).expect("save");
            let script = render_saved(&entry, &saved);
            assert!(
                script.contains(&format!(
                    "\n{pipx_python} - \"$OUT_DIR/{}/environment.json\" <<'PY' || true\n",
                    saved.id
                )),
                "{script}"
            );
            assert!(!script.contains("/home/bob/.local/bin/python"), "{script}");
            assert!(script.contains("module purge\nmodule load python/3.11.4\n"), "{script}");
        }
        // `#!/usr/bin/env python3` names no interpreter before the job runs: python3, said so.
        let mut entry = entry();
        entry.profile.environment.coperceive_command =
            vec!["/usr/local/bin/coperceive".to_string()];
        let cluster = GriffinCluster::new().with_interpreter(
            "/usr/local/bin/coperceive",
            "BESIDE=\nSHEBANG=#!/usr/bin/env python3\nSHEBANG2=\n",
        );
        let built = build_run_plan(&cluster, &entry, &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry, &built, &griffin_request()).expect("save");
        let script = render_saved(&entry, &saved);
        let lines: Vec<&str> = script.lines().collect();
        let capture = lines
            .iter()
            .position(|line| {
                line.ends_with(&format!("\"$OUT_DIR/{}/environment.json\" <<'PY' || true", saved.id))
            })
            .expect("capture line");
        assert!(lines[capture].starts_with("python3 - "), "{script}");
        assert!(
            lines[capture - 1].starts_with('#') && lines[capture - 1].contains("python3"),
            "{script}"
        );
        assert!(!script.contains("/usr/local/bin/python "), "{script}");
    }

    #[test]
    fn the_builtin_contract_check_runs_model_run_with_its_own_flags() {
        // `coperceive model run --help` has no --max-frames and no --output-dir, and
        // model run writes run.json and boxes.parquet, not predictions.jsonl.
        let cluster = GriffinCluster::new();
        let built = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &built, &griffin_request()).expect("save");
        for script in [&built.contract_check_script, &saved.contract_check_script] {
            for absent in ["--max-frames", "--output-dir", "predictions.jsonl", "metrics.json"] {
                assert!(!script.contains(absent), "{absent}:\n{script}");
            }
            let run = script
                .lines()
                .find(|line| !line.starts_with('#') && line.contains(" model run "))
                .unwrap_or_else(|| panic!("no model run line:\n{script}"));
            assert!(run.contains("--out \"$OUT_DIR\""), "{run}");
            assert!(run.contains("--work \"$OUT_DIR/work\""), "{run}");
            assert!(run.contains(&format!("--run-id {}", built.id)) || run.contains(&format!("--run-id {}", saved.id)), "{run}");
            assert!(script.contains("run.json"), "{script}");
            assert!(script.contains("boxes.parquet"), "{script}");
            assert!(script.contains("no frame limit"), "{script}");
        }
    }

    /// Runs the plan's path checks with this machine's shell (the fixture `realpath`
    /// stands in for GNU `realpath -m`) and answers the rest as GriffinCluster does.
    struct LocalPaths {
        cluster: GriffinCluster,
        timeouts: Mutex<Vec<(String, Duration)>>,
    }

    impl RemoteRunner for LocalPaths {
        fn run(&self, cmd: &str, timeout: Duration, stdin: Option<&str>) -> Result<CommandResult, String> {
            if cmd.contains("coperceive-check:plan-path") {
                self.timeouts.lock().unwrap().push((cmd.to_string(), timeout));
                let bin = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/bin");
                let output = std::process::Command::new("/bin/sh")
                    .args(["-c", cmd])
                    .env("PATH", format!("{bin}:/usr/bin:/bin"))
                    .output()
                    .map_err(|error| error.to_string())?;
                return Ok(CommandResult {
                    success: output.status.success(),
                    stdout: String::from_utf8_lossy(&output.stdout).to_string(),
                    stderr: String::from_utf8_lossy(&output.stderr).to_string(),
                });
            }
            self.cluster.run(cmd, timeout, stdin)
        }
    }

    /// A real scenes folder under a fresh temp root, and cluster-b with that root as its
    /// data folder.
    fn local_scenes(tag: &str) -> (std::path::PathBuf, ServerEntry, RunPlanRequest) {
        let root = std::env::temp_dir().join(format!("cp-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("scenes")).unwrap();
        let root = root.canonicalize().unwrap();
        let mut entry = entry();
        entry.profile.data_roots = vec![root.to_string_lossy().to_string()];
        let mut req = griffin_request();
        req.split = root.join("scenes").to_string_lossy().to_string();
        req.raw_root = root.join("raw").to_string_lossy().to_string();
        req.media_root = req.raw_root.clone();
        req.ckpt_root = req.raw_root.clone();
        (root, entry, req)
    }

    #[test]
    #[cfg(unix)]
    fn a_scenes_folder_of_symlinks_is_fingerprinted_as_the_cli_reads_it() {
        // coperceive/viewdata.py lists scenes with child.is_dir(), which follows symlinks.
        let (root, entry, req) = local_scenes("symlinked-scenes");
        std::fs::create_dir_all(root.join("store/val00")).unwrap();
        std::fs::write(root.join("store/val00/manifest.json"), b"{}").unwrap();
        std::fs::write(root.join("store/frames.bin"), b"0123").unwrap();
        std::fs::create_dir_all(root.join("scenes/val01")).unwrap();
        std::os::unix::fs::symlink(root.join("store/val00"), root.join("scenes/val00")).unwrap();
        std::os::unix::fs::symlink(root.join("store/frames.bin"), root.join("scenes/val01/frames.bin"))
            .unwrap();
        let runner = LocalPaths { cluster: GriffinCluster::new(), timeouts: Mutex::new(Vec::new()) };
        let plan = build_run_plan(&runner, &entry, &req).expect("build");
        let _ = std::fs::remove_dir_all(&root);
        assert_eq!(plan.split.file_count, Some(2), "{:?}", plan.split);
        assert!(plan.is_saveable(), "{:?}", plan.checks);
    }

    #[test]
    #[cfg(unix)]
    fn prepared_scenes_fingerprint_cache_files_without_walking_raw_links() {
        use std::os::unix::fs::symlink;
        let (root, entry, req) = local_scenes("prepared-raw-links");
        std::fs::create_dir_all(root.join("raw/train")).unwrap();
        std::fs::write(root.join("raw/train/huge.bin"), b"raw").unwrap();
        std::fs::create_dir_all(root.join("scenes/val00")).unwrap();
        std::fs::write(root.join("scenes/val00/COMPLETE.json"), b"{}").unwrap();
        symlink(root.join("raw"), root.join("scenes/val00/raw")).unwrap();
        std::fs::create_dir_all(root.join("store/val01")).unwrap();
        std::fs::write(root.join("store/val01/points.bin"), b"1234").unwrap();
        symlink(root.join("raw"), root.join("store/val01/raw")).unwrap();
        symlink(root.join("store/val01"), root.join("scenes/val01")).unwrap();
        // A real directory named raw is still cache content, not the prepared link.
        std::fs::create_dir_all(root.join("scenes/val02/raw")).unwrap();
        std::fs::write(root.join("scenes/val02/raw/cache.bin"), b"cache").unwrap();
        let runner = LocalPaths { cluster: GriffinCluster::new(), timeouts: Mutex::new(Vec::new()) };
        let before = build_run_plan(&runner, &entry, &req).expect("build");
        assert_eq!(before.split.file_count, Some(3), "{:?}", before.split);
        std::fs::write(root.join("raw/train/huge.bin"), b"changed raw content").unwrap();
        let changed_raw = build_run_plan(&runner, &entry, &req).expect("build");
        assert_eq!(before.split.listing_sha256, changed_raw.split.listing_sha256);
        std::fs::write(root.join("store/val01/points.bin"), b"changed cache").unwrap();
        let changed_cache = build_run_plan(&runner, &entry, &req).expect("build");
        assert_ne!(before.split.listing_sha256, changed_cache.split.listing_sha256);
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    #[cfg(unix)]
    fn an_unreadable_scenes_file_fails_the_fingerprint_instead_of_dropping_out() {
        use std::os::unix::fs::PermissionsExt;
        let (root, entry, req) = local_scenes("unreadable-scene");
        std::fs::create_dir_all(root.join("scenes/val00")).unwrap();
        std::fs::write(root.join("scenes/val00/manifest.json"), b"{}").unwrap();
        let locked = root.join("scenes/val00/frames.bin");
        std::fs::write(&locked, b"0123").unwrap();
        std::fs::set_permissions(&locked, std::fs::Permissions::from_mode(0o000)).unwrap();
        let runner = LocalPaths { cluster: GriffinCluster::new(), timeouts: Mutex::new(Vec::new()) };
        let result = build_run_plan(&runner, &entry, &req);
        std::fs::set_permissions(&locked, std::fs::Permissions::from_mode(0o644)).unwrap();
        let _ = std::fs::remove_dir_all(&root);
        let error = result.expect_err("an unreadable file must fail the fingerprint");
        assert!(error.contains("could not be read"), "{error}");
    }

    #[test]
    #[cfg(unix)]
    fn the_split_listing_has_its_own_timeout_and_no_other_path_is_walked() {
        let (root, mut entry, req) = local_scenes("split-timeout");
        std::fs::create_dir_all(root.join("scenes/val00")).unwrap();
        std::fs::write(root.join("scenes/val00/manifest.json"), b"{}").unwrap();
        // A sandbox container image is a directory too: its check must not list it.
        std::fs::create_dir_all(root.join("image.sif/usr/lib")).unwrap();
        std::fs::write(root.join("image.sif/usr/lib/libx.so"), b"x").unwrap();
        let image = root.join("image.sif").to_string_lossy().to_string();
        entry.profile.code_roots.push(root.to_string_lossy().to_string());
        entry.profile.environment = EnvironmentSetup {
            kind: EnvironmentKind::Container,
            container_image: Some(image.clone()),
            coperceive_command: entry.profile.environment.coperceive_command.clone(),
            ..EnvironmentSetup::default()
        };
        let runner = LocalPaths { cluster: GriffinCluster::new(), timeouts: Mutex::new(Vec::new()) };
        let _ = build_run_plan(&runner, &entry, &req);
        let timeouts = runner.timeouts.lock().unwrap().clone();
        let bin = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/bin");
        let image_check = std::process::Command::new("/bin/sh")
            .args(["-c", PATH_CHECK_BODY, "sh", &image])
            .env("PATH", format!("{bin}:/usr/bin:/bin"))
            .output()
            .unwrap();
        let _ = std::fs::remove_dir_all(&root);
        let split = timeouts
            .iter()
            .find(|(cmd, _)| cmd.contains(&req.split))
            .expect("the split was checked");
        assert!(split.1 > CHECK_TIMEOUT, "split check timeout {:?}", split.1);
        let image_values = parse_key_values(&String::from_utf8_lossy(&image_check.stdout));
        assert_eq!(image_values.get("ISDIR").map(String::as_str), Some("1"), "{image_values:?}");
        assert!(!image_values.contains_key("FILES"), "{image_values:?}");
        assert!(!image_values.contains_key("LISTING_SHA256"), "{image_values:?}");
    }

    #[test]
    fn argv_values_stay_separate_elements_even_when_hostile() {
        let mut values = BTreeMap::new();
        values.insert(
            "checkpoint".to_string(),
            serde_json::json!("/data/code/checkpoints/model.pt"),
        );
        values.insert(
            "split".to_string(),
            serde_json::json!("/data/code/splits/test.txt"),
        );
        values.insert("extra".to_string(), serde_json::json!("a b; touch /tmp/x"));
        let argv = build_pipeline_argv(&pipeline(), &values, "/data/results/runs/plan-1").unwrap();
        assert!(argv.contains(&"a b; touch /tmp/x".to_string()));
        assert!(!argv.iter().any(|element| element.contains("--extra a b")));
        // Every element is a plain string; the hostile value is exactly one element.
        assert_eq!(
            argv.iter()
                .filter(|element| *element == "a b; touch /tmp/x")
                .count(),
            1
        );
        // The output directory is passed as its own element pair.
        let len = argv.len();
        assert_eq!(argv[len - 2], "--output-dir");
        assert_eq!(argv[len - 1], "/data/results/runs/plan-1");
    }

    #[test]
    fn plan_builds_checks_sha_and_contract_script_for_module_environment() {
        let runner = checked_runner();
        let plan = build_run_plan(&runner, &entry(), &request()).expect("build plan");
        assert_eq!(plan.schema, RUN_PLAN_SCHEMA);
        assert!(plan.nothing_submitted);
        assert!(plan.checkpoint.sha256.as_deref() == Some("abc123"));
        assert!(plan.is_saveable(), "checks: {:?}", plan.checks);
        assert!(plan.checks.iter().all(|check| check.name != "contract"));
        assert!(plan
            .checks
            .iter()
            .any(|check| check.name == "env-modules" && check.ok));
        assert!(plan
            .contract_check_script
            .contains("#SBATCH --job-name=coperceive-check-"));
        assert!(plan
            .contract_check_script
            .contains("#SBATCH --partition=main-cpu"));
        assert!(plan
            .contract_check_script
            .contains("module load python/3.12"));
        assert!(plan.contract_check_script.contains("--max-frames 3"));
        assert!(plan.contract_check_script.contains("'a b; touch /tmp/x'"));
        assert!(plan.contract_check_script.contains("predictions.jsonl"));
        assert!(plan.contract_check_script.contains("metrics.json"));
        assert!(!plan.contract_check_script.contains("pip install"));
        assert!(plan.environment_note.contains("server profile"));
        // The plan never contains a secret.
        let json = serde_json::to_string(&plan).unwrap().to_lowercase();
        for forbidden in ["token", "password", "private_key", "secret"] {
            assert!(!json.contains(forbidden), "plan leaked {forbidden}");
        }
        // No sbatch or scancel was ever called.
        let calls = runner.calls();
        let calls = calls.lock().unwrap();
        assert!(!calls
            .iter()
            .any(|(command, _)| command.contains("sbatch") || command.contains("scancel")));
    }

    #[test]
    fn container_override_is_resolved_and_rendered() {
        let runner = checked_runner().with(
            "coperceive-check:plan-path",
            "EXISTS=1\nREADABLE=1\nEXEC=0\nISDIR=0\nREALPATH=/data/code/checkpoints/model.pt\nSHA256=abc123\n",
        );
        // The fake answers every path check the same way; the image existence check
        // is answered by the same response, so the container check passes.
        let mut override_setup = EnvironmentSetup::default();
        override_setup.kind = EnvironmentKind::Container;
        override_setup.container_image = Some("/data/code/containers/pipeline.sif".to_string());
        let mut request = request();
        request.environment_override = Some(override_setup);
        let plan = build_run_plan(&runner, &entry(), &request).expect("build plan");
        assert!(plan.environment_from_override);
        assert_eq!(plan.environment.kind, EnvironmentKind::Container);
        assert!(plan.environment_note.contains("overridden"));
        assert!(plan
            .contract_check_script
            .contains("apptainer exec --cleanenv"));
        assert!(plan
            .contract_check_script
            .contains("/data/code/containers/pipeline.sif"));
        assert!(!plan
            .contract_check_script
            .contains("module load python/3.12"));
    }

    #[test]
    fn path_outside_the_profile_roots_is_refused_before_any_remote_call() {
        let runner = FakeRunner::default();
        let mut request = request();
        request.checkpoint = "/etc/passwd".to_string();
        let error = build_run_plan(&runner, &entry(), &request).expect_err("must refuse");
        assert!(error.contains("outside this server"));
        assert!(runner.calls().lock().unwrap().is_empty());
    }

    /// The app packages a training's checkpoint into `<results folder>/training-packages`: a
    /// checkpoint from there is planned, and nothing else of the results folder is.
    #[test]
    fn a_packaged_training_checkpoint_can_be_planned_and_no_other_results_file() {
        const PACKAGE: &str = "/data/results/training-packages/train-1-ckpt-2.zip";
        let found = |real_path: &str| {
            format!(
                "EXISTS=1\nREADABLE=1\nEXEC=0\nISDIR=0\nREALPATH={real_path}\nSHA256=abc123\n"
            )
        };
        let asked = |checkpoint: &str| {
            let mut request = request();
            request.checkpoint = checkpoint.to_string();
            request
        };
        let build = |checkpoint: &str, real_path: &str| {
            let mut runner = checked_runner();
            let packed = FakeRunner::default().with(checkpoint, &found(real_path));
            let first = packed.responses.lock().unwrap().remove(0);
            runner.responses.get_mut().unwrap().insert(0, first);
            build_run_plan(&runner, &entry(), &asked(checkpoint))
        };
        let plan = build(PACKAGE, PACKAGE).expect("a package is planned");
        assert_eq!(plan.checkpoint.path, PACKAGE);
        for path in [
            "/data/results/training/train-1/ckpt-2.bin",
            "/data/results/training-packages-2/train-1-ckpt-2.zip",
            "/data/results/run-1/x.zip",
        ] {
            let error = build(path, path).expect_err("outside the packages folder");
            assert!(error.contains("outside this server"), "{error}");
        }
        let error = build(PACKAGE, "/data/results/training/x").expect_err("a link that leaves it");
        assert!(
            error.contains("resolves to /data/results/training/x"),
            "{error}"
        );
        // A results folder that is itself a link: the app's own package is refused too, when it
        // is planned and when the plan is saved, and the message says how to use it.
        let real = "/mnt/shared/results/training-packages/train-1-ckpt-2.zip";
        let planned = build(PACKAGE, real).expect_err("the results folder is a link");
        let linked = FakeRunner::default()
            .with(
                "coperceive-pipeline.json",
                r#"{"name":"contract-check","script":"/data/code/pipelines/contract_pipeline.py","interpreter":["/usr/bin/python3"],"environment":{"kind":"none"},"arguments":[{"name":"checkpoint","kind":"path","role":"checkpoint","required":true},{"name":"split","kind":"path","role":"test_data","required":true},{"name":"extra","kind":"str"}]}"#,
            )
            .with(PACKAGE, &found(real));
        let saved = save_run_plan(&linked, &entry(), &plan, &asked(PACKAGE));
        for error in [planned, saved.expect_err("also when it is saved")] {
            assert!(error.contains(&format!("resolves to {real}")), "{error}");
            assert!(
                error.contains("outside /data/results/training-packages"),
                "{error}"
            );
            assert!(
                error.contains("by its real path in the server's settings"),
                "{error}"
            );
        }

        let mut request = request();
        request.split = "/data/results/training-packages/scenes".to_string();
        let error = build_run_plan(&checked_runner(), &entry(), &request).expect_err("a split");
        assert!(error.contains("The split path"), "{error}");
    }

    #[test]
    fn symlink_escape_reported_by_the_cluster_is_refused() {
        let runner = FakeRunner::default().with(
            "coperceive-check:plan-path",
            "EXISTS=1\nREADABLE=1\nEXEC=0\nISDIR=0\nREALPATH=/etc/shadow\nSHA256=abc123\n",
        );
        let error = build_run_plan(&runner, &entry(), &request()).expect_err("must refuse");
        assert!(error.contains("outside this server"));
    }

    #[test]
    fn scratch_template_only_allows_expansion_variables_coperceive_controls() {
        assert!(validate_scratch_template("/scratch/$USER/$SLURM_JOB_ID").is_ok());
        assert!(validate_scratch_template("/scratch/${USER}").is_ok());
        assert!(validate_scratch_template("/scratch/$(rm -rf /)").is_err());
        assert!(validate_scratch_template("/scratch/`whoami`").is_err());
        assert!(validate_scratch_template("/scratch/$OTHER").is_err());
    }

    #[test]
    fn a_custom_pipeline_without_generic_roles_needs_no_checkpoint_or_split() {
        let mut req = request();
        req.checkpoint = String::new();
        req.split = String::new();
        req.values.clear();
        req.values.insert(
            "input".to_string(),
            serde_json::json!("/data/code/inputs/scene.txt"),
        );
        req.pipeline.arguments = vec![crate::hpc::ArgumentSpec {
            name: "input".to_string(),
            kind: ArgumentKind::Path,
            help: "the pipeline's own input".to_string(),
            required: true,
            default: None,
            choices: Vec::new(),
            multiple: false,
            role: ArgumentRole::Other,
        }];
        let plan = build_run_plan(&checked_runner(), &entry(), &req).expect("roleless plan");
        assert!(plan.checkpoint.path.is_empty());
        assert!(plan.split.path.is_empty());
        assert!(plan.is_saveable(), "checks: {:?}", plan.checks);
        for name in ["checkpoint", "checkpoint-sha", "split", "split-sha"] {
            assert!(!plan.checks.iter().any(|check| check.name == name), "{name}");
        }
        assert!(plan.argv.contains(&"--input".to_string()));
    }

    #[test]
    fn a_builtin_plugin_requires_the_split_and_only_a_declared_checkpoint() {
        // A built-in model always needs its scenes; a checkpoint only when its manifest
        // declares a `checkpoint` option (Griffin vehicle-side declares none).
        let mut req = griffin_request();
        req.model = "weights-from-option".to_string();
        req.ckpt_root = String::new();
        req.checkpoint = String::new();
        let error = build_run_plan(&checked_runner(), &entry(), &req).expect_err("builtin");
        assert!(error.contains("Choose a checkpoint path"), "{error}");
        let mut req = griffin_request();
        req.split = String::new();
        let error = build_run_plan(&checked_runner(), &entry(), &req).expect_err("no split");
        assert!(error.contains("Choose a split path"), "{error}");
    }

    #[test]
    fn path_typed_arguments_outside_profile_roots_are_refused() {
        let mut req = request();
        req.pipeline.arguments.push(crate::hpc::ArgumentSpec {
            name: "config".to_string(),
            kind: ArgumentKind::Path,
            help: "config".to_string(),
            required: true,
            default: None,
            choices: Vec::new(),
            multiple: false,
            role: ArgumentRole::Other,
        });
        req.values
            .insert("config".to_string(), serde_json::json!("/etc/passwd"));
        let error = build_run_plan(&checked_runner(), &entry(), &req)
            .expect_err("path outside profile roots must be refused");
        assert!(error.contains("--config argument"), "{error}");
        assert!(error.contains("outside this server"), "{error}");
    }

    #[test]
    fn a_builtin_plan_without_a_plugin_manifest_is_refused() {
        // The cluster's listing is the authority for the manifest (the client's
        // plugin_manifest is ignored): a plugin listed without one is refused.
        let mut req = request();
        req.pipeline_source = "builtin".to_string();
        req.pipeline.name = "griffin".to_string();
        req.model = "vehicle-side".to_string();
        req.raw_root = "/data/code/raw".to_string();
        req.media_root = "/data/code/raw".to_string();
        req.plugin_manifest = None;
        let no_manifest = MODEL_LIST_JSON.replace(
            "\"manifest\": \"/data/code/griffin/coperceive_griffin_model/model.yaml\"",
            "\"manifest\": null",
        );
        assert_ne!(no_manifest, MODEL_LIST_JSON);
        let runner = FakeRunner::default()
            .with("coperceive-check:model-list", &no_manifest)
            .with("coperceive-check:plan-path", "EXISTS=1\nREADABLE=1\nEXEC=0\nISDIR=0\nREALPATH=/data/code/checkpoints/model.pt\nSHA256=abc123\n");
        let error = build_run_plan(&runner, &entry(), &req).expect_err("builtin without manifest");
        assert!(error.contains("no pipeline manifest"), "{error}");
    }

    #[test]
    fn output_dir_is_stripped_in_both_argument_forms() {
        let mut argv = vec![
            "coperceive".to_string(),
            "model".to_string(),
            "--output-dir=/tmp/a".to_string(),
            "--output-dir".to_string(),
            "/tmp/b".to_string(),
            "--keep".to_string(),
            "yes".to_string(),
        ];
        strip_output_dir(&mut argv);
        assert_eq!(argv, vec!["coperceive", "model", "--keep", "yes"]);
    }

    #[test]
    fn save_writes_json_atomically_via_stdin_and_names_the_plan_path() {
        let echo = EchoRunner::new();
        let mut plan = build_run_plan(&checked_runner(), &entry(), &request()).expect("build");
        assert!(plan.is_saveable(), "checks: {:?}", plan.checks);
        // Client-supplied identity must not survive the save.
        plan.schema = "tampered-schema".to_string();
        plan.created_unix = 1;
        plan.profile_name = "tampered profile".to_string();
        let saved = save_run_plan(&echo, &entry(), &plan, &request()).expect("save plan");
        assert_eq!(saved.schema, RUN_PLAN_SCHEMA);
        assert_eq!(saved.profile_name, entry().profile.name);
        assert!(saved.created_unix > 1, "save time must come from the app");
        assert!(saved
            .saved_path
            .as_deref()
            .unwrap()
            .starts_with("/data/results/plans/"));
        assert!(saved.saved_path.as_deref().unwrap().ends_with(".json"));
        let written = echo.written.lock().unwrap();
        let write_call = written
            .iter()
            .find(|(command, _)| command.contains("coperceive-check:plan-write"))
            .expect("plan write");
        assert!(write_call.0.contains("umask 077"));
        assert!(write_call.0.contains("chmod 600"));
        assert!(write_call.0.contains("mv --"));
        assert!(!write_call.0.contains("sbatch"));
        let payload = write_call.1.as_deref().expect("stdin payload");
        let parsed: serde_json::Value = serde_json::from_str(payload).expect("plan JSON");
        assert_eq!(parsed["schema"], RUN_PLAN_SCHEMA);
        assert_eq!(parsed["profile_name"], entry().profile.name);
        assert!(parsed["created_unix"].as_u64().unwrap_or(0) > 1);
        assert_eq!(parsed["nothing_submitted"], true);
        // The follow-up read verifies the saved bytes.
        assert!(written
            .iter()
            .any(|(command, _)| command.contains("coperceive-check:plan-read")));
    }

    #[test]
    fn reads_custom_pipeline_registration_and_resolves_the_script() {
        let runner = FakeRunner::default().with(
            "coperceive-check:plan-read",
            r#"{"name":"contract-check","interpreter":["/usr/bin/python3"],"environment":{"kind":"none"},"arguments":[{"name":"checkpoint","kind":"path","role":"checkpoint","required":true}]}"#,
        );
        let entry = self::entry();
        let pipeline = load_pipeline_registration(
            &runner,
            &entry.profile,
            "/data/code/pipelines/contract_pipeline.py",
        )
        .expect("registration");
        assert_eq!(pipeline.source, "custom");
        assert_eq!(pipeline.spec.name, "contract-check");
        assert_eq!(
            pipeline.spec.script,
            "/data/code/pipelines/contract_pipeline.py"
        );
        assert_eq!(
            pipeline.registration_path.as_deref(),
            Some("/data/code/pipelines/coperceive-pipeline.json")
        );
        assert_eq!(pipeline.spec.arguments.len(), 1);
    }

    #[test]
    fn lists_installed_plugins_as_builtin_pipelines() {
        let runner = FakeRunner::default().with("coperceive-check:model-list", MODEL_LIST_JSON);
        let pipelines = list_builtin_pipelines(&runner, &entry()).expect("the list");
        assert_eq!(pipelines.len(), 1);
        assert_eq!(pipelines[0].id, "griffin");
        assert_eq!(pipelines[0].source, "builtin");
        assert_eq!(
            pipelines[0].plugin_manifest.as_deref(),
            Some("/data/code/griffin/coperceive_griffin_model/model.yaml")
        );
        assert_eq!(pipelines[0].spec.arguments[0].name, "extras");
        let plugin = pipelines[0].builtin.as_ref().expect("the listing");
        assert!(plugin.models["vehicle-side"].gpu);
    }

    #[test]
    fn a_too_old_cluster_still_lists_its_plugins_with_the_reason() {
        let runner = FakeRunner::default()
            .with_result("model list --json", "", false)
            .with("coperceive-check:model-list", "griffin  entry-point  coperceive_griffin_model:MANIFEST\n");
        // FakeRunner's failure says "fake failure", not --json: no fallback, and its reason.
        let error = list_builtin_pipelines(&runner, &entry()).expect_err("not listed");
        assert!(error.contains("fake failure"), "{error}");
        let mut cluster = GriffinCluster::new();
        cluster.model_list = Err("coperceive: error: unrecognized arguments: --json".to_string());
        struct Plain(GriffinCluster);
        impl RemoteRunner for Plain {
            fn run(&self, cmd: &str, t: Duration, stdin: Option<&str>) -> Result<CommandResult, String> {
                if cmd.contains("model list 2>/dev/null") {
                    return Ok(CommandResult {
                        success: true,
                        stdout: "griffin  entry-point  coperceive_griffin_model:MANIFEST\n".to_string(),
                        stderr: String::new(),
                    });
                }
                self.0.run(cmd, t, stdin)
            }
        }
        let pipelines =
            list_builtin_pipelines(&Plain(cluster), &entry()).expect("the list");
        assert_eq!(pipelines.len(), 1);
        assert_eq!(pipelines[0].name, "griffin");
        assert_eq!(pipelines[0].plugin_manifest, None);
        assert!(pipelines[0].description.contains("too old"), "{}", pipelines[0].description);
    }

    #[test]
    fn a_plugin_list_that_was_not_read_is_an_error_and_an_empty_one_is_not() {
        /// Answers the JSON listing with `.0` and the plain one with `.1`.
        struct Lists(Result<CommandResult, String>, Result<CommandResult, String>);
        impl RemoteRunner for Lists {
            fn run(&self, cmd: &str, _t: Duration, _stdin: Option<&str>) -> Result<CommandResult, String> {
                if cmd.contains("--json") { self.0.clone() } else { self.1.clone() }
            }
        }
        let failed = |stderr: &str| {
            Ok(CommandResult { success: false, stdout: String::new(), stderr: stderr.to_string() })
        };
        let listed = |json, plain| list_builtin_pipelines(&Lists(json, plain), &tested_entry());
        let silent = || Err(no_answer_within(READ_TIMEOUT));
        let busy = "The cluster did not answer within 8 seconds, so its model plugins were not \
                    read. The login node may be busy; try again in a minute.";
        assert_eq!(listed(silent(), silent()).expect_err("no answer"), busy);
        for missing in [
            "Welcome to the cluster\nCOPERCEIVE_ANSWER=missing\n",
            "COPERCEIVE_RUNS\n/usr/bin/python3: No module named coperceive\n",
        ] {
            let error = listed(failed(missing), silent()).expect_err("not there");
            assert!(error.starts_with("coperceive was not found on the login node"), "{error}");
        }
        // There, but failing: the exception, not the banner or the traceback's first line.
        let crash = "Welcome to the cluster, no errors today\nCOPERCEIVE_RUNS\n\
                     Traceback (most recent call last):\n  File \"/home/bob/app/cli.py\", line 1\n\
                     ImportError: /scratch/bob/libexample.so: cannot open shared object file\n";
        assert_eq!(
            listed(failed(crash), silent()).expect_err("failing"),
            "Could not list the installed models on the cluster: ImportError: \
             /scratch/<server-4>/libexample.so: cannot open shared object file. Check the \
             profile's coperceive command, then try again."
        );
        // ssh itself failed: its own words, and nothing said against the coperceive command.
        let refused = "Authorized users only\nssh: connect to host \
                       cluster-b.internal.example.org port 22: Connection refused\n";
        assert_eq!(
            listed(failed(refused), silent()).expect_err("not asked"),
            "The app could not ask the cluster for its model plugins: ssh: connect to host \
             <server-3> port 22: Connection refused. Run Test connection under Servers, then \
             try again."
        );
        // Too old for --json, and the plain listing that should replace it is not read either.
        let old = || failed("coperceive: error: unrecognized arguments: --json\n");
        assert_eq!(listed(old(), silent()).expect_err("no answer"), busy);
        assert_eq!(listed(old(), failed("")).expect_err("too old"), MODEL_LIST_TOO_OLD);
        // A cluster that answers and has none.
        let none = r#"{"format": "coperceive-model-list", "format_version": 1, "plugins": []}"#;
        let answered = CommandResult {
            success: true,
            stdout: none.to_string(),
            stderr: "COPERCEIVE_RUNS\n".to_string(),
        };
        assert!(listed(Ok(answered), silent()).expect("an empty list").is_empty());
    }

    #[test]
    fn the_plan_check_and_the_save_keep_no_answer_missing_and_failing_apart() {
        let said = |stdout: &str, stderr: &str| {
            Ok(CommandResult {
                success: stderr.is_empty(),
                stdout: stdout.to_string(),
                stderr: stderr.to_string(),
            })
        };
        let answers = [
            (
                Err(no_answer_within(READ_TIMEOUT)),
                "coperceive did not answer within 8 seconds, so its version was not checked.",
                "coperceive did not answer within 8 seconds, so its version was not checked. The \
                 plan was not saved. The login node may be busy; save it again in a minute.",
            ),
            (
                said("\nCOPERCEIVE_ANSWER=missing\n", ""),
                "coperceive was not found on the login node.",
                "The cluster's checks no longer pass (Coperceive on the cluster): coperceive was \
                 not found on the login node. Rebuild the plan, fix the item and try again.",
            ),
            (
                said(
                    "\nCOPERCEIVE_RUNS\n\nCOPERCEIVE_ANSWER=1\n\
                     COPERCEIVE_ERR=Traceback (most recent call last):\n\
                     COPERCEIVE_ERR=  File \"/home/bob/app/cli.py\", line 1, in <module>\n\
                     COPERCEIVE_ERR=ImportError: no numpy for bob\n",
                    "",
                ),
                "coperceive is on the login node but does not start: ImportError: no numpy for \
                 <server-4>.",
                "The cluster's checks no longer pass (Coperceive on the cluster): coperceive is \
                 on the login node but does not start: ImportError: no numpy for <server-4>. \
                 Rebuild the plan, fix the item and try again.",
            ),
            (
                said("", "ssh: connect to host jump.example.org port 2222: Connection refused\n"),
                "The app could not ask the login node for coperceive: ssh: connect to host \
                 <server-6> port 2222: Connection refused.",
                "The cluster's checks no longer pass (Coperceive on the cluster): The app could \
                 not ask the login node for coperceive: ssh: connect to host <server-6> port \
                 2222: Connection refused. Rebuild the plan, fix the item and try again.",
            ),
        ];
        let entry = tested_entry();
        let good = build_run_plan(&GriffinCluster::new(), &entry, &griffin_request()).expect("build");
        for (answer, row, refusal) in answers {
            let mut cluster = GriffinCluster::new();
            cluster.version_answer = Some(answer);
            let plan = build_run_plan(&cluster, &entry, &griffin_request()).expect("build");
            let check = plan.checks.iter().find(|check| check.name == "coperceive").expect("row");
            assert_eq!((check.ok, check.detail.as_str()), (false, row));
            assert!(check.hint.is_some(), "{check:?}");
            let error = save_run_plan(&cluster, &entry, &good, &griffin_request()).expect_err(row);
            assert_eq!(error, refusal);
        }
    }

    #[test]
    fn plan_id_format_is_enforced() {
        validate_plan_id("plan-1793183539-a1b2c3d4e5f6").expect("generated id");
        for bad in [
            "../../etc/passwd",
            "plan-1-../../x",
            "plan-abc-1",
            "plan-1-ZZ",
            "plan-1-",
            "plan-1-a/b",
            "other-1-ab",
            "",
        ] {
            assert!(
                validate_plan_id(bad).is_err(),
                "plan id {bad:?} must be refused"
            );
        }
    }

    #[test]
    fn save_revalidates_on_the_cluster_and_ignores_client_claims() {
        let built = build_run_plan(&checked_runner(), &entry(), &request()).expect("build");
        // The UI could fake all checks and hashes; save must not trust them.
        let mut claimed = built.clone();
        claimed.checkpoint.sha256 = Some("f".repeat(64));
        claimed.split.sha256 = Some("f".repeat(64));
        let echo = EchoRunner::new();
        let saved = save_run_plan(&echo, &entry(), &claimed, &request()).expect("save");
        assert_eq!(
            saved.checkpoint.sha256.as_deref(),
            Some("abc123"),
            "save must record the server's sha256, not the client's"
        );
        assert_eq!(saved.split.sha256.as_deref(), Some("abc123"));
        assert!(!saved.checks.is_empty());
        assert!(saved.checks.iter().all(|check| check.ok));

        // A symlink escape discovered at save time is refused even when the client
        // said the plan was checked and saveable.
        let escaping = FakeRunner::default()
            .with(
                "coperceive-pipeline.json",
                r#"{"name":"contract-check","script":"/data/code/pipelines/contract_pipeline.py","interpreter":["/usr/bin/python3"],"environment":{"kind":"none"},"arguments":[{"name":"checkpoint","kind":"path","role":"checkpoint","required":true},{"name":"split","kind":"path","role":"test_data","required":true},{"name":"extra","kind":"str"}]}"#,
            )
            .with(
                "coperceive-check:plan-path",
                "EXISTS=1\nREADABLE=1\nEXEC=0\nISDIR=0\nREALPATH=/etc/shadow\nSHA256=abc123\n",
            )
            .with(
                "coperceive-check:plan-env",
                "MODULE=/usr/share/lmod/lmod/libexec/lmod\nLMOD=\nAPPTAINER=\nSINGULARITY=\nPYTHON3=/usr/bin/python3\nCOPERCEIVE=/apps/bin/coperceive\nHOME=/home/bob\n",
            )
            .with("coperceive-check:coperceive-version", VERSION_REPLY)
            .with("coperceive-check:plan-folders", "SCRATCH_OK=1\nRESULTS_OK=1\n");
        let error = save_run_plan(&escaping, &entry(), &built, &request()).expect_err("escape refused");
        assert!(
            error.contains("outside this server's data and code folders"),
            "{error}"
        );
    }

    #[test]
    fn credential_check_uses_keys_and_values_not_path_words() {
        assert!(find_credential(
            &serde_json::json!({"checkpoint": {"path": "/data/tokenizer.json"}}),
            "plan"
        )
        .is_none());
        assert!(find_credential(
            &serde_json::json!({"checkpoint": {"path": "/data/code/token.json"}}),
            "plan"
        )
        .is_none());
        assert!(find_credential(&serde_json::json!({"note": "Bearer abc"}), "plan").is_some());
        assert!(find_credential(&serde_json::json!({"password": "hunter2"}), "plan").is_some());
        assert!(find_credential(&serde_json::json!({"api_key": "x"}), "plan").is_some());
        assert!(find_credential(
            &serde_json::json!({"pipeline": {"argv": ["--x", "token=abc"]}}),
            "plan"
        )
        .is_some());

        // A plan rebuilt with a credential-shaped typed value is refused at save time.
        let mut cred_request = request();
        cred_request
            .values
            .insert("extra".to_string(), serde_json::json!("secret=abc"));
        let plan = build_run_plan(&checked_runner(), &entry(), &cred_request).expect("build");
        let echo = EchoRunner::new();
        let error = save_run_plan(&echo, &entry(), &plan, &cred_request)
            .expect_err("credential refused");
        assert!(error.contains("credential-like"), "{error}");
    }

    #[test]
    fn save_refuses_a_bad_id_or_a_path_outside_the_roots() {
        let plan = build_run_plan(&checked_runner(), &entry(), &request()).expect("build");
        let echo = || EchoRunner::new();
        let mut bad_id = plan.clone();
        bad_id.id = "../../etc/evil".to_string();
        assert!(save_run_plan(&echo(), &entry(), &bad_id, &request())
            .expect_err("bad id")
            .contains("plan id"));
        let mut escaped = plan;
        escaped.checkpoint.path = "/data/../etc/passwd".to_string();
        assert!(save_run_plan(&echo(), &entry(), &escaped, &request())
            .expect_err("traversal")
            .contains("'..'"));
    }

    #[test]
    #[cfg(unix)]
    fn path_check_expands_tilde_against_remote_home() {
        if !std::path::Path::new("/bin/sh").exists() {
            return;
        }
        let root = std::env::temp_dir().join(format!("cp-tilde-{}", std::process::id()));
        let home = root.join("home");
        let bin = std::path::PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/bin"));
        std::fs::create_dir_all(home.join("sub")).unwrap();
        std::fs::write(home.join("sub/file.txt"), b"x").unwrap();
        let output = std::process::Command::new("/bin/sh")
            .args(["-c", PATH_CHECK_BODY, "sh", "~/sub/file.txt"])
            .env("HOME", &home)
            .env("PATH", format!("{}:/usr/bin:/bin", bin.display()))
            .output()
            .expect("run sh");
        let stdout = String::from_utf8_lossy(&output.stdout);
        assert!(stdout.contains("EXISTS=1"), "{stdout}");
        assert!(
            stdout.contains(&format!("REALPATH={}", home.join("sub/file.txt").display())),
            "{stdout}"
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn path_check_fails_closed_without_home_or_realpath_tools() {
        if !std::path::Path::new("/bin/sh").exists() {
            return;
        }
        // No HOME: ~ cannot be expanded, so the check reports a plain error.
        let output = std::process::Command::new("/bin/sh")
            .args(["-c", PATH_CHECK_BODY, "sh", "~/x"])
            .env_remove("HOME")
            .env("PATH", "/usr/bin:/bin")
            .output()
            .expect("run sh");
        let stdout = String::from_utf8_lossy(&output.stdout);
        assert!(
            stdout.contains("ERROR=The remote shell has no HOME"),
            "{stdout}"
        );

        // Neither realpath nor readlink: the symlink check must fail closed, not
        // silently fall back to the unresolved path.
        let root = std::env::temp_dir().join(format!("cp-tools-{}", std::process::id()));
        std::fs::create_dir_all(&root).unwrap();
        std::fs::write(root.join("file.txt"), b"x").unwrap();
        let path = root.join("file.txt");
        let output = std::process::Command::new("/bin/sh")
            .args(["-c", PATH_CHECK_BODY, "sh", &path.to_string_lossy()])
            .env("PATH", "")
            .env("HOME", &root)
            .output()
            .expect("run sh");
        let stdout = String::from_utf8_lossy(&output.stdout);
        assert!(
            stdout.contains("ERROR=") && stdout.contains("neither realpath nor readlink"),
            "{stdout}"
        );
        assert!(
            !PATH_CHECK_BODY.contains(r#"|| printf "%s" "$P""#),
            "the old silent fallback must be gone"
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn save_rebuilds_argv_pipeline_env_and_output_from_the_server() {
        let built = build_run_plan(&checked_runner(), &entry(), &request()).expect("build");
        let mut forged = built.clone();
        forged.argv = vec![
            "evil".to_string(),
            "--output-dir=/tmp/evil".to_string(),
            "--output-dir".to_string(),
            "/tmp/also-evil".to_string(),
        ];
        forged.pipeline = PlanPipelineRef {
            id: "evil".to_string(),
            name: "evil".to_string(),
            version: "9.9".to_string(),
            source: "builtin".to_string(),
        };
        forged.output_dir = "/tmp/evil".to_string();
        forged.environment = EnvironmentSetup {
            kind: EnvironmentKind::None,
            compute_has_internet: true,
            ..EnvironmentSetup::default()
        };
        forged.environment_note = "forged".to_string();
        let mut req = request();
        req.environment_override = Some(EnvironmentSetup {
            kind: EnvironmentKind::None,
            compute_has_internet: true,
            ..EnvironmentSetup::default()
        });
        let echo = EchoRunner::new();
        let saved = save_run_plan(&echo, &entry(), &forged, &req).expect("save");
        // Pipeline ref, argv, environment and output dir are rebuilt, not copied.
        assert_eq!(saved.pipeline.name, "contract-check");
        assert_eq!(saved.pipeline.source, "custom");
        assert!(!saved.argv.iter().any(|element| element == "evil"));
        assert!(!saved
            .argv
            .iter()
            .any(|element| element.contains("/tmp/evil") || element.contains("/tmp/also-evil")));
        assert!(saved.argv.contains(&"a b; touch /tmp/x".to_string()));
        let len = saved.argv.len();
        assert_eq!(saved.argv[len - 2], "--output-dir");
        assert_eq!(
            saved.argv[len - 1],
            format!(
                "{}/runs/{}",
                entry().profile.results_root.trim_end_matches('/'),
                forged.id
            )
        );
        assert_eq!(
            saved.output_dir,
            format!(
                "{}/runs/{}",
                entry().profile.results_root.trim_end_matches('/'),
                forged.id
            )
        );
        assert_eq!(saved.environment, entry().profile.environment);
        assert!(!saved.environment.compute_has_internet);
        assert!(!saved.environment_from_override);
        assert!(saved.environment_note.contains("server profile"));
    }

    #[test]
    fn save_refuses_a_forged_pipeline_script() {
        let built = build_run_plan(&checked_runner(), &entry(), &request()).expect("build");
        let mut req = request();
        req.pipeline.script = "/etc/evil.py".to_string();
        let echo = EchoRunner::new();
        let error = save_run_plan(&echo, &entry(), &built, &req).expect_err("script refused");
        assert!(
            error.contains("outside code_roots and data_roots")
                || error.contains("outside this server's data and code folders")
                || error.contains("'..'"),
            "{error}"
        );
    }

    #[test]
    fn tilde_roots_are_expanded_against_the_remote_home() {
        // A profile root of ~/scenes must match the absolute real path under HOME.
        let profile = ServerProfile {
            data_roots: vec!["/data/code".to_string(), "~/scenes".to_string()],
            ..entry().profile
        };
        assert!(real_path_inside_roots(
            &profile,
            "/home/bob/scenes/checkpoint.pt",
            Some("/home/bob")
        ));
        assert!(!real_path_inside_roots(
            &profile,
            "/home/bob/scenes/checkpoint.pt",
            None
        ));
        assert!(!real_path_inside_roots(
            &profile,
            "/home/eve/scenes/checkpoint.pt",
            Some("/home/bob")
        ));
        assert!(real_path_inside_roots(
            &profile,
            "/data/code/checkpoints/model.pt",
            Some("/home/bob")
        ));
    }

    #[test]
    fn short_sk_prefix_is_not_treated_as_an_api_key() {
        // A split named sk-test is a path/label, not an API key.
        assert!(!value_looks_like_credential("sk-test"));
        assert!(!value_looks_like_credential("/data/splits/sk-test.txt"));
        assert!(!value_looks_like_credential("sk-short"));
        let real = format!("sk-{}", "a".repeat(20));
        assert!(value_looks_like_credential(&real));
        assert!(value_looks_like_credential(&format!("sk-{}", "A1b2C3d4E5f6G7h8I9j0")));
    }

    #[test]
    fn environment_paths_must_be_inside_the_profile_roots() {
        let mut request = request();
        request.environment_override = Some(EnvironmentSetup {
            kind: EnvironmentKind::Venv,
            interpreter: Some("/etc/python3".to_string()),
            ..EnvironmentSetup::default()
        });
        let error = build_run_plan(&FakeRunner::default(), &entry(), &request)
            .expect_err("outside interpreter refused");
        assert!(error.contains("python interpreter"), "{error}");
        request.environment_override = Some(EnvironmentSetup {
            kind: EnvironmentKind::Container,
            container_image: Some("/etc/image.sif".to_string()),
            ..EnvironmentSetup::default()
        });
        let error = build_run_plan(&FakeRunner::default(), &entry(), &request)
            .expect_err("outside image refused");
        assert!(error.contains("container image"), "{error}");
        // Inside the profile's code folder is accepted by the local check.
        request.environment_override = Some(EnvironmentSetup {
            kind: EnvironmentKind::Venv,
            interpreter: Some("/data/code/venv/bin/python".to_string()),
            ..EnvironmentSetup::default()
        });
        let plan = build_run_plan(&checked_runner(), &entry(), &request).expect("build");
        assert_eq!(plan.environment.kind, EnvironmentKind::Venv);
        assert_eq!(
            plan.environment.interpreter.as_deref(),
            Some("/data/code/venv/bin/python")
        );
    }

    #[test]
    fn real_fake_ssh_builds_and_saves_a_plan_without_submitting() {
        use crate::ssh::SshTarget;

        let _turn = crate::test_seams::FAKE_SSH_LOCK
            .lock()
            .unwrap_or_else(|p| p.into_inner());

        struct EnvGuard;
        impl Drop for EnvGuard {
            fn drop(&mut self) {
                std::env::remove_var("FAKE_REMOTE_ROOT");
                std::env::remove_var("FAKE_SSH_LOG");
            }
        }

        let root =
            std::env::temp_dir().join(format!("coperceive-plan-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(root.join("data/code/pipelines")).unwrap();
        std::fs::create_dir_all(root.join("data/code/checkpoints")).unwrap();
        std::fs::create_dir_all(root.join("data/code/splits")).unwrap();
        std::fs::create_dir_all(root.join("data/results")).unwrap();
        std::fs::create_dir_all(root.join("work/alice")).unwrap();
        std::fs::write(
            root.join("data/code/checkpoints/model.pt"),
            b"checkpoint-bytes\n",
        )
        .unwrap();
        std::fs::write(
            root.join("data/code/splits/test.txt"),
            b"scene-a\nscene-b\n",
        )
        .unwrap();
        std::fs::write(
            root.join("data/code/pipelines/contract_pipeline.py"),
            b"#!/usr/bin/env python3\n",
        )
        .unwrap();
        std::fs::write(
            root.join("data/code/pipelines/coperceive-pipeline.json"),
            br#"{"name":"contract-check","script":"contract_pipeline.py","interpreter":["/usr/bin/python3"],"environment":{"kind":"none"},"arguments":[{"name":"checkpoint","kind":"path","role":"checkpoint","required":true},{"name":"split","kind":"path","role":"test_data","required":true},{"name":"extra","kind":"str"}]}"#,
        )
        .unwrap();
        let log = root.join("ssh.log");
        std::env::set_var("FAKE_REMOTE_ROOT", &root);
        std::env::set_var("FAKE_SSH_LOG", &log);
        let _guard = EnvGuard;
        let fake = format!(
            "{}/tests/fixtures/hpc/fake_ssh.sh",
            env!("CARGO_MANIFEST_DIR")
        );
        let runner = crate::slurm_adapter::SshRunner::new(fake, SshTarget::alias("cluster-b"));
        let entry = self::entry();
        let plan = build_run_plan(&runner, &entry, &request()).expect("build plan");
        assert!(plan.is_saveable(), "checks: {:?}", plan.checks);
        let checkpoint_sha = plan.checkpoint.sha256.clone().expect("checkpoint sha");
        assert_eq!(checkpoint_sha.len(), 64);
        assert!(checkpoint_sha.chars().all(|ch| ch.is_ascii_hexdigit()));
        let split_sha = plan.split.sha256.clone().expect("split sha");
        assert_eq!(split_sha.len(), 64);
        let saved = save_run_plan(&runner, &entry, &plan, &request()).expect("save plan");
        let saved_path = saved.saved_path.expect("saved path");
        let local = format!("{}{}", root.display(), saved_path);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = std::fs::metadata(&local).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600);
        }
        let text = std::fs::read_to_string(&local).unwrap();
        let stored: RunPlan = serde_json::from_str(&text).unwrap();
        assert_eq!(stored.nothing_submitted, true);
        assert!(stored.contract_check_script.contains("--max-frames 3"));
        let commands = std::fs::read_to_string(&log).unwrap();
        assert!(!commands.contains("sbatch"));
        assert!(!commands.contains("scancel"));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn typed_values_apply_required_defaults_and_reject_unknown_arguments() {
        let mut spec = pipeline();
        spec.arguments[2].default = Some(serde_json::json!("default-extra"));
        let mut values = BTreeMap::new();
        values.insert(
            "checkpoint".to_string(),
            serde_json::json!("/data/code/checkpoints/model.pt"),
        );
        values.insert(
            "split".to_string(),
            serde_json::json!("/data/code/splits/test.txt"),
        );
        let typed = typed_values(&spec, &values).expect("typed");
        assert_eq!(
            typed.get("extra"),
            Some(&serde_json::json!("default-extra"))
        );
        values.insert("unknown".to_string(), serde_json::json!("x"));
        assert!(typed_values(&spec, &values).is_err());
    }

    #[test]
    fn contract_script_refuses_a_partition_that_was_never_chosen() {
        let mut profile = entry().profile;
        profile.defaults = JobDefaults::default();
        let error = render_contract_check_script(&profile, &EnvironmentSetup::default(), &[], "p", false)
            .expect_err("must refuse");
        assert!(error.contains("Choose a partition"));
    }

    fn entry_with_discovered(partition: &str, gpu_types: &[&str]) -> ServerEntry {
        let mut entry = entry();
        entry.profile.defaults.partition = Some(partition.to_string());
        entry.discovered = Some(crate::server_profiles::DiscoveredServer {
            partitions: vec![crate::hpc::DiscoveredPartition {
                name: partition.to_string(),
                nodes: Some(8),
                state: Some("up".to_string()),
                max_time: None,
                gres: gpu_types.first().map(|gpu| format!("gpu:{gpu}:1")),
                gpu_types: gpu_types.iter().map(|gpu| gpu.to_string()).collect(),
            }],
            gpu_types: gpu_types.iter().map(|gpu| gpu.to_string()).collect(),
            ..Default::default()
        });
        entry
    }

    #[test]
    fn an_eval_plan_on_a_gpu_partition_has_one_gpu_by_default() {
        let entry = entry_with_discovered("gpu-h100", &["h100"]);
        let plan = build_run_plan(&checked_runner(), &entry, &request()).expect("plan");
        assert_eq!(plan.gres.as_deref(), Some("gpu:h100:1"));
        // The light contract check never requests that GPU.
        assert!(!plan.contract_check_script.contains("--gres"));
        assert!(plan
            .contract_check_script
            .contains("No GPU requested for this contract check"));
    }

    #[test]
    fn an_eval_plan_on_a_cpu_only_partition_has_no_gres() {
        let entry = entry_with_discovered("main-cpu", &[]);
        let plan = build_run_plan(&checked_runner(), &entry, &request()).expect("plan");
        assert!(plan.gres.is_none());
        assert!(!plan.contract_check_script.contains("--gres"));
    }

    #[test]
    fn contract_check_ignores_an_old_profile_gpu_default() {
        let mut profile = entry().profile;
        profile.defaults.gres = Some("gpu:a100:1".to_string());
        let script = render_contract_check_script(
            &profile,
            &EnvironmentSetup::default(),
            &[],
            "plan-1793222864-c5af819dbd2b",
            false,
        )
        .expect("script");
        assert!(!script.contains("--gres"));
        assert!(script.contains("No GPU requested for this contract check"));
    }

    #[test]
    fn builtin_argv_and_contract_script_prefix_the_saved_command() {
        let profile = entry().profile;
        let argv = build_builtin_argv(
            &profile,
            "/data/code/griffin/manifest.yaml",
            "plan-1",
            &BTreeMap::new(),
            "/data/scenes",
            "/data/code/checkpoints/model.pt",
            "/data/results/runs/plan-1",
            "", "", "", "", "", "",
        )
        .expect("argv");
        assert_eq!(
            &argv[..3],
            &[
                "/home/bob/coperceive-app/.venv/bin/python",
                "-m",
                "coperceive"
            ]
        );
        let script = render_contract_check_script(
            &profile,
            &profile.environment,
            &argv,
            "plan-1793222864-c5af819dbd2b",
            true,
        )
        .expect("contract script");
        assert!(
            script.contains("/home/bob/coperceive-app/.venv/bin/python -m coperceive model run"),
            "{script}"
        );
    }

    #[test]
    fn builtin_argv_parity_with_the_cli_golden_sections() {
        // The app builds the inner `coperceive model run` argv; the CLI --slurm
        // path wraps the same kind of argv. Compare the shared sections and
        // pin the deliberate differences so a drift is visible in review.
        let argv = build_builtin_argv(
            &entry().profile,
            "/data/code/griffin/manifest.yaml",
            "plan-1790000000-aabbccddeeff",
            &BTreeMap::new(),
            "/data/scenes",
            // vehicle-side declares no checkpoint option: the plan passes none.
            "",
            "/data/results/runs/plan-1790000000-aabbccddeeff",
            "vehicle-side", "/data/raw", "/data/raw", "", "default", "/data/results/runs/plan-1790000000-aabbccddeeff/work",
        )
        .expect("argv");
        for item in [
            "model",
            "run",
            "--manifest",
            "/data/code/griffin/manifest.yaml",
            "--scenes",
            "/data/scenes",
            "--out",
            "/data/results/runs/plan-1790000000-aabbccddeeff",
            "--run-id",
            "plan-1790000000-aabbccddeeff",
            "--model",
            "vehicle-side",
            "--raw-root",
            "/data/raw",
            "--media-root",
            "/data/raw",
            "--work",
            "/data/results/runs/plan-1790000000-aabbccddeeff/work",
        ] {
            assert!(argv.iter().any(|value| value == item), "missing {item}: {argv:?}");
        }
        // Any flag not listed here is an unlisted difference and fails this test.
        let mut flags: Vec<&str> = argv
            .iter()
            .filter(|value| value.starts_with("--"))
            .map(String::as_str)
            .collect();
        flags.sort_unstable();
        assert_eq!(
            flags,
            [
                "--manifest", "--media-root", "--model", "--out",
                "--raw-root", "--run-id", "--scenes", "--work",
            ]
        );
        // The CLI-only staging timer is the one justified missing value: the app
        // runs against already-present cluster paths, not an rsync stage.
        assert!(!argv.iter().any(|value| value == "--staging-seconds"));
    }

    #[test]
    fn builtin_argv_uses_plugin_manifest_and_separate_option_elements() {
        let mut values = BTreeMap::new();
        values.insert(
            "extras".to_string(),
            serde_json::json!(["epochs=2", "a b; touch /tmp/x"]),
        );
        let argv = build_builtin_argv(
            &entry().profile,
            "/data/code/griffin/manifest.yaml",
            "plan-1",
            &values,
            "/data/scenes",
            "/data/code/checkpoints/model.pt",
            "/data/results/runs/plan-1",
            "", "", "", "", "", "",
        )
        .expect("argv");
        assert_eq!(argv[0], "/home/bob/coperceive-app/.venv/bin/python");
        assert_eq!(argv[1], "-m");
        assert_eq!(argv[2], "coperceive");
        assert!(argv.contains(&"--manifest".to_string()));
        assert!(argv.contains(&"/data/code/griffin/manifest.yaml".to_string()));
        assert!(argv.contains(&"checkpoint=/data/code/checkpoints/model.pt".to_string()));
        assert!(argv.contains(&"a b; touch /tmp/x".to_string()));
    }

    #[test]
    fn an_empty_plugin_manifest_is_not_an_argv_element() {
        let error = build_builtin_argv(
            &entry().profile,
            "  ",
            "plan-1",
            &BTreeMap::new(),
            "/data/scenes",
            "/data/code/checkpoints/model.pt",
            "/data/results/runs/plan-1",
            "", "", "", "", "", "",
        )
        .expect_err("empty manifest");
        assert!(error.contains("no pipeline manifest"), "{error}");
    }

    #[test]
    fn save_refuses_a_path_argument_outside_the_profile_roots() {
        let mut req = request();
        req.pipeline.arguments.push(crate::hpc::ArgumentSpec {
            name: "config".to_string(),
            kind: ArgumentKind::Path,
            help: "config".to_string(),
            required: true,
            default: None,
            choices: Vec::new(),
            multiple: false,
            role: ArgumentRole::Other,
        });
        req.values
            .insert("config".to_string(), serde_json::json!("/etc/passwd"));
        let plan = build_run_plan(&checked_runner(), &entry(), &request()).expect("build");
        let mut echo = EchoRunner::new();
        echo.pipeline_json = Some(
            r#"{"name":"contract-check","script":"/data/code/pipelines/contract_pipeline.py","interpreter":["/usr/bin/python3"],"environment":{"kind":"none"},"arguments":[{"name":"checkpoint","kind":"path","role":"checkpoint","required":true},{"name":"split","kind":"path","role":"test_data","required":true},{"name":"extra","kind":"str"},{"name":"config","kind":"path","role":"other","required":true}]}"#.to_string(),
        );
        let error = save_run_plan(&echo, &entry(), &plan, &req).expect_err("path refused");
        assert!(error.contains("--config argument"), "{error}");
        assert!(error.contains("outside this server"), "{error}");
        let written = echo.written.lock().unwrap();
        assert!(!written
            .iter()
            .any(|(command, _)| command.contains("coperceive-check:plan-write")));
    }

    #[test]
    fn save_refuses_an_installed_model_whose_manifest_path_is_missing() {
        let mut req = griffin_request();
        req.raw_root = "/data/code/raw".to_string();
        req.media_root = "/data/code/raw".to_string();
        req.plugin_manifest = Some("/tmp/client-manifest.yaml".to_string());
        let plan = build_run_plan(&checked_runner(), &entry(), &req).expect("build");
        let mut echo = EchoRunner::new();
        // The cluster lists the plugin, but its entry point names no readable manifest.
        echo.model_list = Some(
            r#"{"format":"coperceive-model-list","format_version":1,"plugins":[{"name":"griffin","manifest":null,"error":"entry point 'griffin' names a missing manifest","modules":[],"models":{}}]}"#
                .to_string(),
        );
        let error = save_run_plan(&echo, &entry(), &plan, &req).expect_err("no manifest");
        assert!(error.contains("no pipeline manifest"), "{error}");
        let written = echo.written.lock().unwrap();
        assert!(!written.iter().any(|(command, stdin)| {
            stdin.as_deref().unwrap_or("").contains("--manifest")
                && command.contains("coperceive-check:plan-write")
        }));
    }

    #[test]
    fn a_builtin_plan_carries_model_raw_media_and_work() {
        let mut req = griffin_request();
        req.split = "/data/code/splits/test.txt".to_string();
        req.model = "vehicle-side".to_string();
        req.raw_root = "/data/code/raw".to_string();
        req.media_root = "/data/code/raw".to_string();
        let plan = build_run_plan(&checked_runner(), &entry(), &req).expect("build");
        assert_eq!(plan.model, "vehicle-side");
        assert_eq!(plan.raw_root.path, "/data/code/raw");
        assert_eq!(plan.media_root.path, "/data/code/raw");
        // The job's scratch, as the CLI's `--work "$SCRATCH/work"`.
        assert_eq!(plan.work_dir, WORK_IN_SCRATCH);
        for item in ["--model", "vehicle-side", "--raw-root", "/data/code/raw", "--media-root", "/data/code/raw", "--work"] {
            assert!(plan.argv.iter().any(|value| value == item), "missing {item}: {:?}", plan.argv);
        }
    }

    #[test]
    fn a_builtin_plan_without_a_media_root_is_accepted_and_has_no_flag() {
        // The CLI's --media-root is optional (coperceive/cli.py); the media root is not
        // what identifies a plan field. An empty one must be accepted and leave the flag
        // out entirely, in both the built argv and the saved plan.
        let mut req = griffin_request();
        req.split = "/data/code/splits/test.txt".to_string();
        req.raw_root = "/data/code/raw".to_string();
        req.media_root = String::new();
        let plan = build_run_plan(&checked_runner(), &entry(), &req).expect("build");
        assert_eq!(plan.model, "vehicle-side");
        assert_eq!(plan.raw_root.path, "/data/code/raw");
        assert!(plan.media_root.path.is_empty());
        assert!(!plan.argv.iter().any(|word| word == "--media-root"), "{:?}", plan.argv);

        let mut echo = EchoRunner::new();
        echo.model_list = Some(MODEL_LIST_JSON.to_string());
        let saved = save_run_plan(&echo, &entry(), &plan, &req).expect("save");
        assert!(saved.media_root.path.is_empty());
        assert!(!saved.argv.iter().any(|word| word == "--media-root"), "{:?}", saved.argv);
    }

    #[test]
    fn a_builtin_plan_needs_its_manifest_required_ckpt_root_and_passes_it_through() {
        // The real Griffin manifest declares ckpt_root without a default. The plan must
        // carry the value the user gave, pass it as an --option (the worker gets it as
        // --ckpt-root from commands.batch), and refuse a missing one by name.
        let mut req = griffin_request();
        req.split = "/data/code/splits/test.txt".to_string();
        req.raw_root = "/data/code/raw".to_string();
        req.media_root = "/data/code/raw".to_string();
        req.ckpt_root = "/data/code/ckpts".to_string();
        let plan = build_run_plan(&checked_runner(), &entry(), &req).expect("build");
        assert_eq!(plan.ckpt_root.path, "/data/code/ckpts");
        assert!(plan.model_options.iter().any(|option| option == "ckpt_root"));
        let at = plan
            .argv
            .iter()
            .position(|word| word == "ckpt_root=/data/code/ckpts")
            .expect("ckpt_root option");
        assert_eq!(plan.argv[at - 1], "--option");

        req.ckpt_root = String::new();
        let error = build_run_plan(&checked_runner(), &entry(), &req).expect_err("missing");
        assert!(error.contains("ckpt_root"), "{error}");
        assert!(error.contains("vehicle-side"), "{error}");
    }

    #[test]
    fn a_legacy_plan_carries_the_protocol_and_an_old_plan_defaults() {
        // The plan records the AP protocol and passes it to model run, which writes it
        // into run.json for a later eval run. A plan saved before the field is default.
        let mut req = griffin_request();
        req.split = "/data/code/splits/test.txt".to_string();
        req.raw_root = "/data/code/raw".to_string();
        req.media_root = "/data/code/raw".to_string();
        req.ckpt_root = "/data/code/ckpts".to_string();
        req.eval_protocol = "legacy".to_string();
        let plan = build_run_plan(&checked_runner(), &entry(), &req).expect("build");
        assert_eq!(plan.eval_protocol, "legacy");
        let at = plan
            .argv
            .iter()
            .position(|word| word == "--protocol")
            .expect("--protocol");
        assert_eq!(plan.argv[at + 1], "legacy");
        let mut echo = EchoRunner::new();
        echo.model_list = Some(MODEL_LIST_JSON.to_string());
        let saved = save_run_plan(&echo, &entry(), &plan, &req).expect("save");
        assert_eq!(saved.eval_protocol, "legacy");
        assert!(saved.argv.iter().any(|word| word == "legacy"));

        let mut json = serde_json::to_value(&plan).unwrap();
        json.as_object_mut().unwrap().remove("eval_protocol");
        let old: RunPlan = serde_json::from_value(json).unwrap();
        assert_eq!(old.eval_protocol, DEFAULT_EVAL_PROTOCOL);
    }

    #[test]
    fn a_builtin_plan_refuses_an_unknown_evaluation_protocol() {
        let mut req = griffin_request();
        req.eval_protocol = "v0.1.1".to_string();
        let error = build_run_plan(&checked_runner(), &entry(), &req).expect_err("bad protocol");
        assert!(error.contains("AP protocol"), "{error}");
    }

    /// The Griffin request of the protocol test above: paths the fake cluster answers for.
    fn preset_request() -> RunPlanRequest {
        let mut req = griffin_request();
        req.split = "/data/code/splits/test.txt".to_string();
        req.raw_root = "/data/code/raw".to_string();
        req.media_root = "/data/code/raw".to_string();
        req.ckpt_root = "/data/code/ckpts".to_string();
        req
    }

    #[test]
    fn a_scored_plan_carries_its_evaluation_preset_and_a_plan_without_one_is_saved_as_before() {
        // The preset is for the scoring step only: the plan records it, the run line
        // (model run) does not change, and a plan without one has no such key at all.
        let mut req = preset_request();
        let plain = build_run_plan(&checked_runner(), &entry(), &req).expect("build");
        assert_eq!(plain.eval_preset, "");
        let plain_json = serde_json::to_value(&plain).unwrap();
        assert!(plain_json.get("eval_preset").is_none(), "{plain_json}");
        assert!(serde_json::to_value(&req).unwrap().get("eval_preset").is_none());

        req.evaluate = true;
        req.eval_preset = " griffin-25m-acceptance-iou-v1 ".to_string();
        let plan = build_run_plan(&checked_runner(), &entry(), &req).expect("build");
        assert_eq!(plan.eval_preset, "griffin-25m-acceptance-iou-v1");
        assert!(plan.evaluate);
        assert!(!plan.argv.iter().any(|word| word.contains("preset")), "{:?}", plan.argv);
        let mut echo = EchoRunner::new();
        echo.model_list = Some(MODEL_LIST_JSON.to_string());
        let saved = save_run_plan(&echo, &entry(), &plan, &req).expect("save");
        assert_eq!(saved.eval_preset, "griffin-25m-acceptance-iou-v1");
        let json = serde_json::to_value(&saved).unwrap();
        assert_eq!(json["eval_preset"], "griffin-25m-acceptance-iou-v1");
        // The saved value is the request's, never the client's plan's: a plan that names
        // another preset, or text that is no id at all, is saved with the request's.
        for claimed in ["coperceive-default-v1", "x; touch /tmp/y", ""] {
            let mut client_plan = plan.clone();
            client_plan.eval_preset = claimed.to_string();
            let saved = save_run_plan(&echo, &entry(), &client_plan, &req).expect("save");
            assert_eq!(saved.eval_preset, "griffin-25m-acceptance-iou-v1", "{claimed}");
        }
        // And a request without one saves none, whatever the client's plan says.
        let mut without = req.clone();
        without.eval_preset = String::new();
        let saved = save_run_plan(&echo, &entry(), &plan, &without).expect("save");
        assert_eq!(saved.eval_preset, "");
        assert!(serde_json::to_value(&saved).unwrap().get("eval_preset").is_none());
        // A plan saved before the field existed reads as "no preset".
        let old: RunPlan = serde_json::from_value(plain_json).unwrap();
        assert_eq!(old.eval_preset, "");
    }

    #[test]
    fn an_evaluation_preset_needs_scoring_and_the_shape_of_a_preset_id() {
        let mut req = preset_request();
        req.eval_preset = "coperceive-default-v1".to_string();
        let error = build_run_plan(&checked_runner(), &entry(), &req).expect_err("not scored");
        assert!(error.contains("only when the run is scored"), "{error}");
        assert!(error.contains("Score the run after it finishes"), "{error}");
        req.evaluate = true;
        build_run_plan(&checked_runner(), &entry(), &req).expect("scored");
        // Spaces, quotes, $, backticks, a leading -, non-ASCII, a missing or zero version:
        // none of them is a preset id, so none reaches a plan or a job script.
        for bad in [
            "coperceive default-v1",
            "it's-v1",
            "\"q\"-v1",
            "$HOME-v1",
            "`id`-v1",
            "-v1",
            "--help",
            "caf\u{e9}-v1",
            "Coperceive-Default-v1",
            "coperceive-default",
            "coperceive-default-v0",
            "coperceive-default-v01",
            "coperceive--default-v1",
            "v1",
            "a-v1;b",
            "a-v1\nb-v1",
        ] {
            req.eval_preset = bad.to_string();
            let error = build_run_plan(&checked_runner(), &entry(), &req).expect_err(bad);
            assert!(error.contains("is not a preset id"), "{bad}: {error}");
            assert!(error.contains("eval presets list"), "{bad}: {error}");
            assert!(requested_eval_preset(bad, true).is_err(), "{bad}");
        }
        for good in ["coperceive-default-v1", "griffin-25m-acceptance-centre-mapped-v1", "a-v12", "x-v1-v2"] {
            assert_eq!(requested_eval_preset(good, true), Ok(good.to_string()), "{good}");
        }
        assert_eq!(requested_eval_preset("  ", false), Ok(String::new()));
    }

    #[test]
    fn save_uses_the_installed_manifest_not_the_client_path() {
        let mut req = griffin_request();
        req.split = "/data/code/splits/test.txt".to_string();
        req.model = "vehicle-side".to_string();
        req.raw_root = "/data/code/raw".to_string();
        req.media_root = "/data/code/raw".to_string();
        req.plugin_manifest = Some("/tmp/client-manifest.yaml".to_string());
        // The installed plugin's spec only accepts its own arguments. Checkpoint
        // and split travel in the dedicated fields, not as unknown values.
        req.values.clear();
        let plan = build_run_plan(&checked_runner(), &entry(), &req).expect("build");
        let mut echo = EchoRunner::new();
        echo.model_list = Some(MODEL_LIST_JSON.to_string());
        let saved = save_run_plan(&echo, &entry(), &plan, &req).expect("save");
        assert!(saved
            .argv
            .contains(&"/data/code/griffin/coperceive_griffin_model/model.yaml".to_string()));
        assert!(!saved
            .argv
            .iter()
            .any(|element| element.contains("/tmp/client-manifest")));
        let manifest_at = saved
            .argv
            .iter()
            .position(|element| element == "--manifest")
            .expect("manifest flag");
        assert!(!saved.argv[manifest_at + 1].is_empty());
    }

    #[test]
    fn module_available_accepts_bash_function_or_lmod_and_rejects_missing() {
        for (output, expected) in [
            ("MODULE=module\nLMOD=\n", true),
            ("Welcome to cluster\nMODULE=module\nLMOD=\n", true),
            ("MODULE=/usr/bin/module\nLMOD=\n", true),
            ("MODULE=\nLMOD=/usr/share/lmod/lmod/libexec/lmod\n", true),
            ("MODULE=\nLMOD=\n", false),
            ("MODULE=   \nLMOD=\t\n", false),
            ("Welcome to cluster\nMODULE=\nLMOD=\n", false),
            ("HOME=/home/bob\n", false),
        ] {
            let values = parse_key_values(output);
            assert_eq!(module_available(&values), expected, "output={output:?}");
        }
    }

    #[test]
    fn plan_env_script_probes_bash_before_sh_without_path_heuristics() {
        assert!(PLAN_ENV_SCRIPT.starts_with("bash -c '# coperceive-check:plan-env\n"));
        assert!(PLAN_ENV_SCRIPT.contains("|| sh -c '# coperceive-check:plan-env\n"));
        assert!(PLAN_ENV_SCRIPT.contains(r#"printf "\nMODULE=%s\n" "$MOD""#));
        assert!(PLAN_ENV_SCRIPT.contains(r#"[ -f "$CAND" ] && [ -x "$CAND" ]"#));
        assert!(!PLAN_ENV_SCRIPT.contains("-lc"));
        assert!(!PLAN_ENV_SCRIPT.contains("MODULESHOME"));
        assert!(!PLAN_ENV_SCRIPT.contains("/etc/profile.d/modules.sh"));
    }

    #[test]
    fn venv_builtin_plan_saves_with_env_modules_function_and_refuses_without_module() {
        struct EnvOverrideRunner {
            cluster: GriffinCluster,
            env_stdout: String,
        }
        impl RemoteRunner for EnvOverrideRunner {
            fn run(
                &self,
                remote_cmd: &str,
                timeout: Duration,
                stdin: Option<&str>,
            ) -> Result<CommandResult, String> {
                if remote_cmd.contains("coperceive-check:plan-env") {
                    return Ok(CommandResult {
                        success: true,
                        stdout: self.env_stdout.clone(),
                        stderr: String::new(),
                    });
                }
                self.cluster.run(remote_cmd, timeout, stdin)
            }
        }

        let mut venv_entry = entry();
        venv_entry.profile.environment = EnvironmentSetup {
            kind: EnvironmentKind::Venv,
            interpreter: Some("/data/code/venv/bin/python".to_string()),
            coperceive_command: vec![
                "/data/code/venv/bin/python".to_string(),
                "-m".to_string(),
                "coperceive".to_string(),
            ],
            ..EnvironmentSetup::default()
        };
        let make_cluster = || {
            GriffinCluster::new().with_interpreter(
                "/data/code/venv/bin/python",
                &venv_answer("/data/code/venv/bin/python", "/software/python/3.13.14/bin", "3.13.14"),
            )
        };

        // Environment Modules as a bash function (LMOD_CMD empty): probe reports MODULE=module.
        let with_env_modules = EnvOverrideRunner {
            cluster: make_cluster(),
            env_stdout: "MODULE=module\nLMOD=\nAPPTAINER=\nSINGULARITY=\n\
                         PYTHON3=/usr/bin/python3\nCOPERCEIVE=\nHOME=/home/bob\n"
                .to_string(),
        };
        let built = build_run_plan(&with_env_modules, &venv_entry, &griffin_request()).expect("build");
        let model_modules = built
            .checks
            .iter()
            .find(|row| row.name == "env-manifest-modules")
            .expect("Model modules check");
        assert!(model_modules.ok, "{model_modules:?}");
        assert!(built.is_saveable(), "{:?}", built.checks);
        let saved =
            save_run_plan(&with_env_modules, &venv_entry, &built, &griffin_request()).expect("save");
        assert!(saved.environment.modules.iter().any(|m| m == "python/3.13.14"));

        // No module command on the login node: must fail Model modules and refuse save.
        let without_modules = EnvOverrideRunner {
            cluster: make_cluster(),
            env_stdout: "MODULE=\nLMOD=\nAPPTAINER=\nSINGULARITY=\n\
                         PYTHON3=/usr/bin/python3\nCOPERCEIVE=\nHOME=/home/bob\n"
                .to_string(),
        };
        let failed_build =
            build_run_plan(&without_modules, &venv_entry, &griffin_request()).expect("build");
        let model_modules = failed_build
            .checks
            .iter()
            .find(|row| row.name == "env-manifest-modules")
            .expect("Model modules check");
        assert!(!model_modules.ok, "nonexistent module must fail check: {model_modules:?}");
        assert!(!failed_build.is_saveable());
        let error = save_run_plan(&without_modules, &venv_entry, &built, &griffin_request())
            .expect_err("save must refuse when module is missing");
        assert!(error.contains("Model modules"), "{error}");

        // Modules profile without a module command must fail env-modules and refuse save.
        let modules_entry = entry();
        let failed_modules =
            build_run_plan(&without_modules, &modules_entry, &griffin_request()).expect("build");
        let env_modules = failed_modules
            .checks
            .iter()
            .find(|row| row.name == "env-modules")
            .expect("Module system check");
        assert!(!env_modules.ok, "{env_modules:?}");
        assert!(!failed_modules.is_saveable());
    }

    #[test]
    #[cfg(unix)]
    fn plan_env_script_finds_module_bash_function_and_avoids_false_positives() {
        use std::os::unix::fs::PermissionsExt;

        let root = std::env::temp_dir().join(format!("cp-plan-env-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let empty_home = root.join("empty_home");
        std::fs::create_dir_all(&empty_home).unwrap();

        let run_probe = |mut cmd: std::process::Command,
                         prelude: &str,
                         home: &std::path::Path,
                         path: &str,
                         extra: &[(&str, &str)]| {
            let shell = cmd.get_program().to_string_lossy().into_owned();
            if prelude.is_empty() {
                cmd.args(["-c", PLAN_ENV_SCRIPT]);
            } else {
                let script = format!("{prelude}; eval \"$1\"");
                cmd.args(["-c", script.as_str(), shell.as_str(), PLAN_ENV_SCRIPT]);
            }
            cmd.env_clear()
                .env("HOME", home)
                .env("PATH", path);
            for (k, v) in extra {
                cmd.env(k, v);
            }
            let output = cmd.output().expect("run probe");
            assert!(
                output.status.success(),
                "{shell} failed: stderr={}",
                String::from_utf8_lossy(&output.stderr)
            );
            String::from_utf8_lossy(&output.stdout).to_string()
        };

        // 1. Exported bash function (Environment Modules) with LMOD_CMD unset.
        let out = run_probe(
            std::process::Command::new("bash"),
            "module() { :; }; export -f module",
            &empty_home,
            "/usr/bin:/bin",
            &[],
        );
        let values = parse_key_values(&out);
        assert_eq!(values.get("MODULE").map(String::as_str), Some("module"), "{out}");
        assert!(module_available(&values), "{out}");

        // 2. BASH_ENV defines module() and prints a banner without a trailing newline.
        let mod_init = root.join("mod_init.sh");
        std::fs::write(&mod_init, "printf 'Welcome to cluster'\nmodule() { :; }\n").unwrap();
        let out = run_probe(
            std::process::Command::new("bash"),
            "",
            &empty_home,
            "/usr/bin:/bin",
            &[("BASH_ENV", mod_init.to_str().unwrap())],
        );
        let values = parse_key_values(&out);
        assert_eq!(values.get("MODULE").map(String::as_str), Some("module"), "{out}");
        assert!(module_available(&values), "{out}");

        // 3. Login-only profile defining module() is not accepted (matches non-login #!/bin/bash batch script).
        let login_home = root.join("login_home");
        std::fs::create_dir_all(&login_home).unwrap();
        std::fs::write(
            login_home.join(".bash_profile"),
            "printf 'Welcome to cluster'\nmodule() { :; }\n",
        )
        .unwrap();
        let out = run_probe(
            std::process::Command::new("/bin/sh"),
            "",
            &login_home,
            "/usr/bin:/bin",
            &[],
        );
        let values = parse_key_values(&out);
        assert_eq!(values.get("MODULE").map(String::as_str), Some(""), "{out}");
        assert!(!module_available(&values), "{out}");

        // 4. Executable `module` binary on PATH (including after a non-executable 0644 file).
        let bin_mod = root.join("bin_mod");
        std::fs::create_dir_all(&bin_mod).unwrap();
        let mod_exe = bin_mod.join("module");
        std::fs::write(&mod_exe, "#!/bin/sh\nexit 0\n").unwrap();
        std::fs::set_permissions(&mod_exe, std::fs::Permissions::from_mode(0o755)).unwrap();
        let bad_file_dir = root.join("bad_bin_file");
        std::fs::create_dir_all(&bad_file_dir).unwrap();
        std::fs::write(bad_file_dir.join("module"), "#!/bin/sh\n").unwrap();
        std::fs::set_permissions(
            bad_file_dir.join("module"),
            std::fs::Permissions::from_mode(0o644),
        )
        .unwrap();
        let path_with_mod = format!("{}:{}:/usr/bin:/bin", bad_file_dir.display(), bin_mod.display());
        let out = run_probe(
            std::process::Command::new("bash"),
            "",
            &empty_home,
            &path_with_mod,
            &[],
        );
        let values = parse_key_values(&out);
        assert_eq!(values.get("MODULE").map(String::as_str), Some(mod_exe.to_str().unwrap()), "{out}");
        assert!(module_available(&values), "{out}");

        // 5. Fallback to `sh` when `bash` is absent from PATH.
        let no_bash_bin = root.join("no_bash_bin");
        std::fs::create_dir_all(&no_bash_bin).unwrap();
        std::os::unix::fs::symlink("/bin/sh", no_bash_bin.join("sh")).unwrap();
        let out = run_probe(
            std::process::Command::new("/bin/sh"),
            "",
            &empty_home,
            no_bash_bin.to_str().unwrap(),
            &[],
        );
        let values = parse_key_values(&out);
        assert_eq!(values.get("MODULE").map(String::as_str), Some(""), "{out}");
        assert_eq!(values.get("HOME").map(String::as_str), Some(empty_home.to_str().unwrap()), "{out}");
        assert!(!module_available(&values), "{out}");

        // 6. Nonexistent modules: no false positives.
        // 6a. Plain environment without module.
        let out = run_probe(
            std::process::Command::new("bash"),
            "",
            &empty_home,
            "/usr/bin:/bin",
            &[],
        );
        let values = parse_key_values(&out);
        assert_eq!(values.get("MODULE").map(String::as_str), Some(""), "{out}");
        assert!(!module_available(&values), "{out}");

        // 6b. Non-executable mode-0644 files (shebang and plain text) on PATH must not match.
        let plain_file_dir = root.join("plain_bin_file");
        std::fs::create_dir_all(&plain_file_dir).unwrap();
        std::fs::write(plain_file_dir.join("module"), "not executable\n").unwrap();
        std::fs::set_permissions(
            plain_file_dir.join("module"),
            std::fs::Permissions::from_mode(0o644),
        )
        .unwrap();
        for dir in [&bad_file_dir, &plain_file_dir] {
            let bad_path = format!("{}:/usr/bin:/bin", dir.display());
            let out = run_probe(
                std::process::Command::new("bash"),
                "",
                &empty_home,
                &bad_path,
                &[],
            );
            let values = parse_key_values(&out);
            assert_eq!(values.get("MODULE").map(String::as_str), Some(""), "{out}");
            assert!(!module_available(&values), "{out}");
        }

        // 6c. Noisy BASH_ENV printing fake MODULE=/LMOD= lines without defining module.
        let noisy_env = root.join("noisy_env.sh");
        std::fs::write(
            &noisy_env,
            "printf 'Welcome!'\necho 'MODULE=/fake/module'\necho 'LMOD=/fake/lmod'\nprintf 'trailing'",
        )
        .unwrap();
        let out = run_probe(
            std::process::Command::new("bash"),
            "",
            &empty_home,
            "/usr/bin:/bin",
            &[("BASH_ENV", noisy_env.to_str().unwrap())],
        );
        let values = parse_key_values(&out);
        assert_eq!(values.get("MODULE").map(String::as_str), Some(""), "{out}");
        assert_eq!(values.get("LMOD").map(String::as_str), Some(""), "{out}");
        assert!(!module_available(&values), "{out}");

        // 6d. MODULESHOME pointing nowhere, unrelated exported function, and directory named `module`.
        let bad_dir = root.join("bad_bin_dir");
        std::fs::create_dir_all(bad_dir.join("module")).unwrap();
        let bad_path = format!("{}:/usr/bin:/bin", bad_dir.display());
        let out = run_probe(
            std::process::Command::new("bash"),
            "module_helper() { :; }; export -f module_helper",
            &empty_home,
            &bad_path,
            &[("MODULESHOME", "/nonexistent/modules")],
        );
        let values = parse_key_values(&out);
        assert_eq!(values.get("MODULE").map(String::as_str), Some(""), "{out}");
        assert!(!module_available(&values), "{out}");

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn python_facts_script_uses_shared_probe_and_quotes_dynamic_args() {
        let script = python_facts_script(
            "/opt/py bin/python'3",
            "python/3.13; touch /tmp/x",
            "/data/scenes val",
            &[],
        );
        assert!(script.starts_with(
            "if command -v bash >/dev/null 2>&1; then bash -c '# coperceive-check:plan-python\n"
        ));
        assert!(script.contains("; else sh -c '# coperceive-check:plan-python\n"));
        assert!(script.contains(crate::ssh::MODULE_PROBE_BASH));
        assert!(script.contains(crate::ssh::MODULE_PROBE_SH));
        assert!(script.contains(r#"printf "\n""#));
        assert!(script.contains("\"$1\" -B -c \"$4\" \"$3\""));
        assert!(script.contains("'/opt/py bin/python'\\''3'"));
        assert!(script.contains("'python/3.13; touch /tmp/x'"));
        assert!(script.contains("'/data/scenes val'"));
        assert!(script.ends_with("; fi"));
        assert!(!script.contains("-lc"));
        assert!(!script.contains("MODULESHOME"));
    }

    /// The selected scene ids are the fifth positional argument, one quoted word after the
    /// code, whatever they hold; no selection is an empty word, which the code reads as
    /// every scene.
    #[test]
    fn python_facts_script_passes_the_selected_scenes_as_one_quoted_fifth_argument() {
        let ids = ["a b", "it's", "$HOME`id`", "sc\u{e9}ne"].map(str::to_string);
        let script = python_facts_script("/opt/py/bin/python", "", "/data/scenes", &ids);
        assert!(script.contains("\"$1\" -B -c \"$4\" \"$3\" \"$5\""), "{script}");
        let quoted = shell_quote("a b,it's,$HOME`id`,sc\u{e9}ne");
        assert_eq!(quoted, "'a b,it'\\''s,$HOME`id`,sc\u{e9}ne'");
        for shell in [" bash ", " sh "] {
            let tail = format!(" {} {quoted}", shell_quote(PYTHON_FACTS_CODE));
            let at = script.find(&format!("'{shell}")).expect(shell);
            assert!(script[at..].contains(&tail), "{shell}: {script}");
        }
        let every = python_facts_script("/opt/py/bin/python", "", "/data/scenes", &[]);
        assert!(every.contains(&format!("{} ''", shell_quote(PYTHON_FACTS_CODE))), "{every}");
    }

    /// The probe's code, run by the machine's python3 over a fake coperceive: it counts
    /// only the selected scenes and reports, by position, the selected ids that name no
    /// scene folder.
    #[test]
    #[cfg(unix)]
    fn the_python_facts_code_counts_the_selected_scenes_and_reports_the_missing_ones() {
        let root = std::env::temp_dir().join(format!("cp-plan-python-code-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let package = root.join("site/coperceive");
        std::fs::create_dir_all(&package).unwrap();
        std::fs::write(package.join("__init__.py"), "").unwrap();
        // A scene reads as its folder; it has as many pose times as its `n` file says.
        std::fs::write(package.join("store.py"), "def read_scene(d):\n    return d\n").unwrap();
        std::fs::write(
            package.join("viewdata.py"),
            "def pose_times(d):\n    return range(int((d / \"n\").read_text()))\n\
             def scene_directories(root):\n    return sorted(p for p in root.iterdir() if p.is_dir())\n",
        )
        .unwrap();
        let scenes = root.join("scenes");
        for (name, count) in [("a b", 3), ("$x", 5), ("c", 7)] {
            std::fs::create_dir_all(scenes.join(name)).unwrap();
            std::fs::write(scenes.join(name).join("n"), count.to_string()).unwrap();
        }
        let run = |ids: &str| {
            // spawn-guard: allowed (test-only: the system `python3` runs the cluster probe's code, not the bundled interpreter)
            let out = std::process::Command::new("python3")
                .args(["-B", "-c", PYTHON_FACTS_CODE, scenes.to_str().unwrap(), ids])
                .env("PYTHONPATH", root.join("site"))
                .output()
                .expect("python3 on PATH");
            assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
            parse_key_values(&String::from_utf8(out.stdout).unwrap())
        };
        let every = run("");
        assert_eq!(every.get("SAMPLES").map(String::as_str), Some("15"));
        assert_eq!(every.get("MISSING"), None, "no selection, no MISSING line");
        let selected = run("$x,gone,a b,also gone");
        assert_eq!(selected.get("SAMPLES").map(String::as_str), Some("8"));
        assert_eq!(selected.get("MISSING").map(String::as_str), Some("1,3"));
        let ids: Vec<String> = ["$x", "gone", "a b", "also gone"].map(str::to_string).to_vec();
        let error = refuse_missing_scenes("/data/scenes", &ids, selected.get("MISSING"))
            .expect_err("refused");
        assert!(
            error.contains("holds no scene gone, also gone, which the plan selects"),
            "{error}"
        );
        let none = run("c");
        assert_eq!(refuse_missing_scenes("/data/scenes", &ids, none.get("MISSING")), Ok(()));
        let odd = "1,x".to_string();
        let error = refuse_missing_scenes("/s", &ids, Some(&odd)).expect_err("odd");
        assert!(error.contains("not a list of positions"), "{error}");

        // What each path on stdin is, in the order asked, whatever its name holds.
        use std::io::Write;
        let folder = root.join("it's \"$x\", caf\u{e9}");
        std::fs::create_dir_all(&folder).unwrap();
        std::fs::write(folder.join("boxes.json"), "{}").unwrap();
        let asked = [folder.clone(), folder.join("boxes.json"), folder.join("gone"), "~/".into()];
        // spawn-guard: allowed (test-only: the system `python3` runs the cluster probe's code, not the bundled interpreter)
        let mut child = std::process::Command::new("python3")
            .args(["-B", "-c", PYTHON_FACTS_CODE, scenes.to_str().unwrap(), "c"])
            .env("PYTHONPATH", root.join("site"))
            .env("HOME", &root)
            .stdin(std::process::Stdio::piped())
            .stdout(std::process::Stdio::piped())
            .spawn()
            .expect("python3 on PATH");
        let text = serde_json::json!(asked).to_string();
        child.stdin.take().unwrap().write_all(text.as_bytes()).unwrap();
        let out = String::from_utf8(child.wait_with_output().unwrap().stdout).unwrap();
        let kinds = parse_key_values(&out).get("KINDS").cloned();
        assert_eq!(kinds.as_deref(), Some("dir,file,missing,dir"), "{out}");
        assert_eq!(none.get("KINDS").map(String::as_str), Some(""), "none asked, none answered");

        // A repair is asked about beside the paths, and the paths are answered as before.
        let ask = |paths: &[&std::path::Path], name: &str| {
            let options = [["b", "x=\"y\" \u{e9}"], ["a", "1"]];
            let asked = serde_json::json!({
                "paths": paths, "repair": {"name": name, "options": options},
            });
            // spawn-guard: allowed (test-only: the system `python3` runs the cluster probe's code, not the bundled interpreter)
            let mut child = std::process::Command::new("python3")
                .args(["-B", "-c", PYTHON_FACTS_CODE, scenes.to_str().unwrap(), "c"])
                .env("PYTHONPATH", root.join("site"))
                .stdin(std::process::Stdio::piped())
                .stdout(std::process::Stdio::piped())
                .spawn()
                .expect("python3 on PATH");
            child.stdin.take().unwrap().write_all(asked.to_string().as_bytes()).unwrap();
            let out = child.wait_with_output().unwrap();
            assert!(out.status.success());
            parse_key_values(&String::from_utf8(out.stdout).unwrap())
        };
        let choice = |name: &str| RepairChoice { name: name.to_string(), options: Vec::new() };
        let old = ask(&[&scenes, &root.join("gone")], "grid");
        assert_eq!(old.get("KINDS").map(String::as_str), Some("dir,missing"));
        assert_eq!(old.get("REPAIR").map(String::as_str), Some("null"), "no repair methods");
        assert_eq!(repair_answer(&choice("grid"), old.get("REPAIR")), Ok(None));
        std::fs::create_dir_all(package.join("robustness")).unwrap();
        std::fs::write(package.join("robustness/__init__.py"), "").unwrap();
        // A coperceive with the method `grid`, whose package prints when it is loaded.
        std::fs::write(
            package.join("robustness/repair.py"),
            r#"class RepairError(ValueError):
    pass
class RepairSelection:
    def __init__(self, name, options):
        self.name, self.options = name, options
class Method:
    modalities = ("lidar",)
def resolve_repair(name):
    print("REPAIR=noise")
    if name != "grid":
        raise RepairError("no repair method named " + repr(name) + "; known: grid.\nInstall it.")
    return Method
class Active:
    def __init__(self, chosen):
        self.chosen = chosen
    def record(self):
        return {"name": self.chosen.name, "version": "3", "options": dict(self.chosen.options)}
def activate(chosen, *, perturbed, modalities):
    assert perturbed and modalities == ("lidar",)
    return Active(chosen)
"#,
        )
        .unwrap();
        let found = ask(&[], "grid");
        let pairs = [("a", "1"), ("b", "x=\"y\" \u{e9}")];
        let record = RepairRecord {
            name: "grid".to_string(),
            version: "3".to_string(),
            options: pairs.map(|(name, value)| (name.to_string(), value.to_string())).into(),
        };
        assert_eq!(repair_answer(&choice("grid"), found.get("REPAIR")), Ok(Some(record)));
        assert_eq!(repair_answer(&choice("other"), found.get("REPAIR")), Ok(None));
        let error = repair_answer(&choice("gone"), ask(&[], "gone").get("REPAIR")).unwrap_err();
        assert_eq!(
            error,
            "The cluster's coperceive refuses the repair, and the job would stop for the same \
             reason: no repair method named 'gone'; known: grid. Install it."
        );
        assert_eq!(repair_answer(&choice("grid"), None), Ok(None), "an older probe's answer");
        let _ = std::fs::remove_dir_all(&root);
    }

    /// The fields an experiment adds to a request: checked when the plan is built and
    /// saved, written on the run line before `--plugin-python`, passed to the facts probe,
    /// and refused for a custom pipeline.
    #[test]
    fn a_scene_selection_fault_text_and_named_protocol_reach_the_run_line_on_build_and_save() {
        let cluster = GriffinCluster::new();
        let mut req = griffin_request();
        req.scene_ids = vec!["val 1".to_string(), "val-2".to_string()];
        req.perturb = "{\"agents\":{\"a'$`b\":{\"drop\":true}},\"seed\":3}".to_string();
        req.record_protocol = true;
        req.plugin_python = "/opt/envs/x/bin/python".to_string();
        let built = build_run_plan(&cluster, &entry(), &req).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &built, &req).expect("save");
        for plan in [&built, &saved] {
            assert_eq!(plan.scene_ids, req.scene_ids);
            assert_eq!(plan.perturb, req.perturb);
            assert!(plan.record_protocol);
            let n = plan.argv.len();
            assert_eq!(
                &plan.argv[n - 8..],
                [
                    "--protocol",
                    "default",
                    "--scene-ids",
                    "val 1,val-2",
                    "--perturb",
                    req.perturb.as_str(),
                    "--plugin-python",
                    "/opt/envs/x/bin/python",
                ]
            );
        }
        let calls = cluster.calls.lock().unwrap();
        let probes: Vec<&String> =
            calls.iter().filter(|call| call.contains("coperceive-check:plan-python")).collect();
        assert_eq!(probes.len(), 2, "build and save each read the facts");
        for probe in probes {
            assert!(probe.ends_with(&format!(" {}; fi", shell_quote("val 1,val-2"))), "{probe}");
        }
        drop(calls);
        // A legacy protocol is written once, as before; a selection of no scenes, no fault
        // and no named protocol leaves the run line as New evaluation's.
        req.eval_protocol = "legacy".to_string();
        let legacy = build_run_plan(&cluster, &entry(), &req).expect("legacy");
        assert_eq!(legacy.argv.iter().filter(|word| *word == "--protocol").count(), 1);
        let plain = build_run_plan(&cluster, &entry(), &griffin_request()).expect("plain");
        for flag in ["--scene-ids", "--perturb", "--protocol"] {
            assert!(!plain.argv.iter().any(|word| word == flag), "{flag}: {:?}", plain.argv);
        }
    }

    /// A selection and a feature capture on one run line, in the order of the CLI's job
    /// line (coperceive/models/slurm.py): the selection and `--perturb`, then the capture
    /// words, then `--plugin-python` last.
    #[test]
    fn a_selection_and_a_feature_capture_share_the_run_line_in_the_clis_order() {
        let cluster = GriffinCluster::new();
        let mut req = griffin_request();
        req.scene_ids = vec!["val 1".to_string(), "val-2".to_string()];
        req.perturb = "{\"agents\":{\"a'$`b\":{\"drop\":true}},\"seed\":3}".to_string();
        req.capture_features = true;
        req.capture_max_bytes = Some(1024);
        req.plugin_python = "/opt/envs/x/bin/python".to_string();
        let built = build_run_plan(&cluster, &entry(), &req).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &built, &req).expect("save");
        for plan in [&built, &saved] {
            assert!(plan.capture_features);
            assert_eq!(plan.capture_max_bytes, Some(1024));
            let n = plan.argv.len();
            assert_eq!(
                &plan.argv[n - 9..],
                [
                    "--scene-ids",
                    "val 1,val-2",
                    "--perturb",
                    req.perturb.as_str(),
                    "--capture-features",
                    "--capture-max-bytes",
                    "1024",
                    "--plugin-python",
                    "/opt/envs/x/bin/python",
                ]
            );
        }
    }

    #[test]
    fn the_builtin_repair_is_refused_for_a_model_the_cluster_lists_without_lidar() {
        let mut cluster = GriffinCluster::new();
        let mut listing: serde_json::Value = serde_json::from_str(MODEL_LIST_JSON).unwrap();
        listing["plugins"][0]["models"]["vehicle-side"]["zoo"] =
            serde_json::json!({"modalities": ["camera"]});
        cluster.model_list = Ok(listing.to_string());
        let mut req = repaired_request();
        let built = build_run_plan(&cluster, &entry(), &req).expect("a package's method");
        req.repair.as_mut().unwrap().name = "bev-grid-search".to_string();
        let error = build_run_plan(&cluster, &entry(), &req).expect_err("refused");
        assert!(error.contains("reads lidar data, but this model's frames carry only camera"));
        assert_eq!(
            save_run_plan(&cluster, &entry(), &built, &req).expect_err("save"),
            error
        );
        // A listing that does not say what the model reads: the job decides.
        build_run_plan(&GriffinCluster::new(), &entry(), &req).expect("left to the job");
    }

    /// A request with a fault spec, and a repair whose options hold what a shell would read.
    fn repaired_request() -> RunPlanRequest {
        let options = [
            "a=x y",
            "b=it's \"q\"",
            "c=$HOME `id`",
            "d=-5",
            "e=na\u{ef}ve=1",
            "f=",
        ];
        RunPlanRequest {
            perturb: "pose_noise_xy=0.5,seed=0".to_string(),
            repair: Some(RepairChoice {
                name: "-odd name".to_string(),
                options: options.map(str::to_string).to_vec(),
            }),
            ..griffin_request()
        }
    }

    #[test]
    fn a_repair_follows_the_fault_spec_on_the_run_line_on_build_and_save() {
        let cluster = GriffinCluster::new();
        let mut req = repaired_request();
        req.plugin_python = "/opt/envs/x/bin/python".to_string();
        let built = build_run_plan(&cluster, &entry(), &req).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &built, &req).expect("save");
        for plan in [&built, &saved] {
            assert_eq!(plan.repair, req.repair);
            let at = plan
                .argv
                .iter()
                .position(|word| word == "--perturb")
                .expect("--perturb");
            assert_eq!(
                &plan.argv[at + 1..],
                [
                    "pose_noise_xy=0.5,seed=0",
                    "--repair=-odd name",
                    "--repair-option=a=x y",
                    "--repair-option=b=it's \"q\"",
                    "--repair-option=c=$HOME `id`",
                    "--repair-option=d=-5",
                    "--repair-option=e=na\u{ef}ve=1",
                    "--repair-option=f=",
                    "--plugin-python",
                    "/opt/envs/x/bin/python",
                ]
            );
        }
        // Without a repair the plan and its file say nothing of one, as before.
        req.repair = None;
        let plain = build_run_plan(&cluster, &entry(), &req).expect("no repair");
        assert!(
            !plain.argv.iter().any(|word| word.contains("repair")),
            "{:?}",
            plain.argv
        );
        assert!(serde_json::to_value(&plain)
            .unwrap()
            .get("repair")
            .is_none());
        assert!(serde_json::to_value(&req).unwrap().get("repair").is_none());
    }

    /// A repair and a feature capture in one request, in the words and the order
    /// `tests/test_repair.py` holds the CLI's job line to: the fault spec, the repair, the
    /// capture, and `--plugin-python` last.
    #[test]
    fn a_repair_comes_before_a_feature_capture_on_the_run_line_on_build_and_save() {
        let cluster = GriffinCluster::new();
        let mut req = repaired_request();
        req.repair = Some(RepairChoice {
            name: "echo-test".to_string(),
            options: vec!["window=2".to_string()],
        });
        req.capture_features = true;
        req.capture_max_bytes = Some(500_000);
        req.plugin_python = "/opt/envs/x/bin/python".to_string();
        let built = build_run_plan(&cluster, &entry(), &req).expect("build");
        let saved = save_run_plan(&cluster, &entry(), &built, &req).expect("save");
        for plan in [&built, &saved] {
            assert_eq!(plan.repair, req.repair);
            assert_eq!(
                (plan.capture_features, plan.capture_max_bytes),
                (true, Some(500_000))
            );
            let at = plan
                .argv
                .iter()
                .position(|word| word == "--perturb")
                .expect("--perturb");
            assert_eq!(
                &plan.argv[at + 1..],
                [
                    "pose_noise_xy=0.5,seed=0",
                    "--repair=echo-test",
                    "--repair-option=window=2",
                    "--capture-features",
                    "--capture-max-bytes",
                    "500000",
                    "--plugin-python",
                    "/opt/envs/x/bin/python",
                ]
            );
        }
    }

    #[test]
    fn a_repair_the_job_would_refuse_is_refused_with_what_to_do() {
        let changes: [(fn(&mut RunPlanRequest), &str); 7] = [
            (|r| r.perturb = String::new(), "so it needs a fault spec"),
            (
                |r| r.repair.as_mut().unwrap().name = " ".to_string(),
                "names no method",
            ),
            (
                |r| r.repair.as_mut().unwrap().name.push('\n'),
                "a line break or another control",
            ),
            (
                |r| r.repair.as_mut().unwrap().options[0] = "a=\u{7}".to_string(),
                "a line break or",
            ),
            (
                |r| r.repair.as_mut().unwrap().options[0] = "a".to_string(),
                "Write it as K=V",
            ),
            (
                |r| r.repair.as_mut().unwrap().options[0] = "=1".to_string(),
                "Write it as K=V",
            ),
            (
                |r| r.repair.as_mut().unwrap().options[0] = "b=1".to_string(),
                "b is given twice",
            ),
        ];
        let cluster = GriffinCluster::new();
        let built = build_run_plan(&cluster, &entry(), &repaired_request()).expect("build");
        for (change, expected) in changes {
            let mut req = repaired_request();
            change(&mut req);
            let error = build_run_plan(&cluster, &entry(), &req).expect_err(expected);
            assert!(
                error.contains(expected) && error.ends_with('.'),
                "{expected}: {error}"
            );
            let saved = save_run_plan(&cluster, &entry(), &built, &req).expect_err(expected);
            assert_eq!(saved, error, "the same refusal when the plan is saved");
        }
        let mut custom = request();
        custom.repair = repaired_request().repair;
        let error = build_run_plan(&checked_runner(), &entry(), &custom).expect_err("custom");
        assert!(
            error.contains("a custom pipeline takes its inputs"),
            "{error}"
        );
    }

    /// What the job spec says of the time estimate and of the coperceive the run uses comes
    /// from the cluster at each save: a client's own values are not kept.
    #[test]
    fn a_plan_records_the_samples_the_seconds_and_the_commit_the_cluster_gave() {
        let mut cluster = GriffinCluster::new();
        let commit = "0a".repeat(20);
        for (line, expected) in [
            (format!("COMMIT={commit}\n"), Some(commit.as_str())),
            ("COMMIT=\n".to_string(), None),
            (format!("COMMIT={}\n", "zz".repeat(20)), None),
            (String::new(), None),
        ] {
            cluster.python_facts = format!("ROOT=/data/code/coperceive\nSAMPLES=1490\n{line}");
            let mut built = build_run_plan(&cluster, &entry(), &griffin_request()).expect("build");
            let read = built.job_facts.clone().expect("facts");
            assert_eq!(read.coperceive_commit.as_deref(), expected);
            assert_eq!(read.samples, Some(1490));
            assert_eq!(read.models.last().map(|part| part.model.as_str()), Some("vehicle-side"));
            built.job_facts.as_mut().unwrap().samples = Some(1);
            built.job_facts.as_mut().unwrap().coperceive_commit = Some("ff".repeat(20));
            let saved = save_run_plan(&cluster, &entry(), &built, &griffin_request()).expect("save");
            assert_eq!(saved.job_facts, Some(read));
        }
        // What each option path is there: the checkpoints folder and the paths among the model's
        // own options; an answer that does not fit the question is none.
        let mut request = griffin_request();
        let extras = ["min_score=0.1", "nusc_root=~/nu", "det_json=/data/b.json"];
        request.values.insert("extras".to_string(), serde_json::json!(extras));
        for (kinds, expected) in [
            ("dir,missing,file", vec![("/data/scenes/ckpts", "dir"), ("~/nu", "missing"), ("/data/b.json", "file")]),
            ("dir", vec![]),
        ] {
            cluster.python_facts = format!("ROOT=/data/code/coperceive\nSAMPLES=1\nKINDS={kinds}\n");
            let built = build_run_plan(&cluster, &entry(), &request).expect("build");
            let saved = save_run_plan(&cluster, &entry(), &built, &request).expect("save");
            for plan in [&built, &saved] {
                let found = &plan.job_facts.as_ref().unwrap().option_paths;
                let found: Vec<_> = found.iter().map(|(path, kind)| (path.as_str(), kind.as_str())).collect();
                assert_eq!(found, expected, "{kinds}");
            }
        }
        // A plan an earlier version saved has none, and reads as before.
        let mut old = serde_json::to_value(RunPlan::default()).unwrap();
        assert!(old.as_object_mut().unwrap().remove("job_facts").is_none());
        assert_eq!(serde_json::from_value::<RunPlan>(old).unwrap().job_facts, None);
    }

    #[test]
    fn a_selected_scene_the_scenes_folder_does_not_hold_is_refused_when_the_plan_is_built() {
        let mut cluster = GriffinCluster::new();
        cluster.python_facts = "ROOT=/data/code/coperceive\nMISSING=1\nSAMPLES=149\n".to_string();
        let mut req = griffin_request();
        req.scene_ids = vec!["val00".to_string(), "val99".to_string()];
        let error = build_run_plan(&cluster, &entry(), &req).expect_err("refused");
        assert!(
            error.contains("/data/scenes/val holds no scene val99, which the plan selects"),
            "{error}"
        );
    }

    #[test]
    fn scene_ids_and_fault_texts_the_app_cannot_pass_are_refused_with_what_to_do() {
        fn ids(list: &[&str]) -> Vec<String> {
            list.iter().map(|id| id.to_string()).collect()
        }
        assert_eq!(requested_scene_ids(&ids(&["a", "b c"])), Ok(ids(&["a", "b c"])));
        for (given, expected) in [
            (ids(&["a", ""]), "may not be empty or hold a comma or a line break"),
            (ids(&["a,b"]), "may not be empty or hold a comma or a line break"),
            (ids(&["a\nb"]), "may not be empty or hold a comma or a line break"),
            (ids(&["a\u{7}"]), "may not be empty or hold a comma or a line break"),
            (ids(&["a", "b", "a"]), "The scene a is selected twice"),
        ] {
            let error = requested_scene_ids(&given).expect_err("refused");
            assert!(error.contains(expected), "{given:?}: {error}");
            assert!(error.ends_with('.'), "{error}");
        }
        assert_eq!(requested_perturb(""), Ok(String::new()));
        let text = "seed=0,latency_frames=1";
        assert_eq!(requested_perturb(text), Ok(text.to_string()));
        for text in ["-seed=0", "seed=0\n", "seed=0\tx", "{\"agents\":{\"\u{e9}\":{}}}"] {
            let error = requested_perturb(text).expect_err(text);
            assert!(error.contains("one line of printable ASCII"), "{text:?}: {error}");
        }
        // A custom pipeline takes none of the three.
        let changes: [fn(&mut RunPlanRequest); 3] = [
            |r| r.scene_ids = vec!["a".to_string()],
            |r| r.perturb = "seed=0".to_string(),
            |r| r.record_protocol = true,
        ];
        for change in changes {
            let mut custom = request();
            change(&mut custom);
            let error = builtin_selection(&custom, false).expect_err("custom");
            assert!(error.contains("a custom pipeline takes its inputs"), "{error}");
            let error = build_run_plan(&checked_runner(), &entry(), &custom).expect_err("build");
            assert!(error.contains("a custom pipeline takes its inputs"), "{error}");
        }
    }

    #[test]
    #[cfg(unix)]
    fn python_facts_script_loads_module_across_bash_function_binary_and_sh_fallback() {
        use std::os::unix::fs::PermissionsExt;

        let root = std::env::temp_dir().join(format!("cp-plan-python-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let empty_home = root.join("empty_home");
        std::fs::create_dir_all(&empty_home).unwrap();

        let fake_python = root.join("fake-python");
        std::fs::write(
            &fake_python,
            "#!/bin/sh\nprintf 'ROOT=/loaded/%s\\nSAMPLES=42\\n' \"${CP_MOD_LOADED:-none}\"\n",
        )
        .unwrap();
        std::fs::set_permissions(&fake_python, std::fs::Permissions::from_mode(0o755)).unwrap();

        let run_script = |mut cmd: std::process::Command,
                          script: &str,
                          prelude: &str,
                          path: &str,
                          extra: &[(&str, &str)]| {
            let shell = cmd.get_program().to_string_lossy().into_owned();
            if prelude.is_empty() {
                cmd.args(["-c", script]);
            } else {
                let wrapped = format!("{prelude}; eval \"$1\"");
                cmd.args(["-c", wrapped.as_str(), shell.as_str(), script]);
            }
            cmd.env_clear().env("HOME", &empty_home).env("PATH", path);
            for (k, v) in extra {
                cmd.env(k, v);
            }
            let out = cmd.output().expect("run python_facts_script");
            assert!(
                out.status.success(),
                "status={} stderr={}",
                out.status,
                String::from_utf8_lossy(&out.stderr)
            );
            String::from_utf8(out.stdout).unwrap()
        };

        let script =
            python_facts_script(fake_python.to_str().unwrap(), "python/3.13", "/scenes", &[]);

        // 1. Exported bash function under bash.
        let out = run_script(
            std::process::Command::new("bash"),
            &script,
            "module() { if [ \"$1\" = load ]; then export CP_MOD_LOADED=\"$2\"; fi; }; export -f module",
            "/usr/bin:/bin",
            &[],
        );
        let values = parse_key_values(&out);
        assert_eq!(values.get("ROOT").map(String::as_str), Some("/loaded/python/3.13"), "{out}");
        assert_eq!(values.get("SAMPLES").map(String::as_str), Some("42"), "{out}");

        // 2. BASH_ENV function with noisy banner without trailing newline (invoked via /bin/sh, dash).
        let bash_env = root.join("mod_and_noise.sh");
        std::fs::write(
            &bash_env,
            "module() { if [ \"$1\" = load ]; then export CP_MOD_LOADED=\"$2\"; fi; }\nprintf 'BANNER'",
        )
        .unwrap();
        let out = run_script(
            std::process::Command::new("/bin/sh"),
            &script,
            "",
            "/usr/bin:/bin",
            &[("BASH_ENV", bash_env.to_str().unwrap())],
        );
        let values = parse_key_values(&out);
        assert_eq!(values.get("ROOT").map(String::as_str), Some("/loaded/python/3.13"), "{out}");

        // 3. Executable module binary on PATH (sh fallback invokes the binary too).
        let bin_dir = root.join("bin_mod");
        std::fs::create_dir_all(&bin_dir).unwrap();
        let mod_log = root.join("mod-invoked.txt");
        let mod_exe = bin_dir.join("module");
        std::fs::write(
            &mod_exe,
            format!("#!/bin/sh\necho \"$@\" >> '{}'\n", mod_log.display()),
        )
        .unwrap();
        std::fs::set_permissions(&mod_exe, std::fs::Permissions::from_mode(0o755)).unwrap();
        let mod_path = format!("{}:/usr/bin:/bin", bin_dir.display());
        let out = run_script(std::process::Command::new("/bin/sh"), &script, "", &mod_path, &[]);
        assert_eq!(
            parse_key_values(&out).get("SAMPLES").map(String::as_str),
            Some("42"),
            "{out}"
        );
        assert_eq!(std::fs::read_to_string(&mod_log).unwrap().trim(), "load python/3.13");

        // 4. sh fallback when bash is absent from PATH (without module).
        let no_bash = root.join("no_bash");
        std::fs::create_dir_all(&no_bash).unwrap();
        std::os::unix::fs::symlink("/bin/sh", no_bash.join("sh")).unwrap();
        let out = run_script(
            std::process::Command::new("/bin/sh"),
            &script,
            "",
            no_bash.to_str().unwrap(),
            &[],
        );
        assert_eq!(
            parse_key_values(&out).get("ROOT").map(String::as_str),
            Some("/loaded/none"),
            "{out}"
        );

        // 5. Failing python under bash (including SHELLOPTS=errexit) must execute once,
        // preserving exit status and stderr without triggering the `sh` fallback.
        let count_file = root.join("run-count.txt");
        let failing_python = root.join("failing-python");
        std::fs::write(
            &failing_python,
            format!("#!/bin/sh\necho x >> '{}'\necho 'boom' >&2\nexit 1\n", count_file.display()),
        )
        .unwrap();
        std::fs::set_permissions(&failing_python, std::fs::Permissions::from_mode(0o755)).unwrap();
        let fail_script = python_facts_script(
            failing_python.to_str().unwrap(),
            "python/3.13",
            "/scenes",
            &[],
        );
        for extra in [&[][..], &[("SHELLOPTS", "errexit")][..]] {
            let _ = std::fs::remove_file(&count_file);
            let mut cmd = std::process::Command::new("/bin/sh");
            cmd.args(["-c", &fail_script])
                .env_clear()
                .env("HOME", &empty_home)
                .env("PATH", "/usr/bin:/bin");
            for (k, v) in extra {
                cmd.env(k, v);
            }
            let out = cmd.output().expect("run failing python_facts_script");
            assert!(!out.status.success(), "python failure exit status is preserved");
            assert!(String::from_utf8_lossy(&out.stderr).contains("boom"));
            assert_eq!(std::fs::read_to_string(&count_file).unwrap().lines().count(), 1);
        }

        let _ = std::fs::remove_dir_all(&root);
    }

    /// The module lines of a job under a bash that has no `module` (its PATH holds nothing
    /// but what the test puts there, so no `module` of this machine is found): the job
    /// stops with exit 1 and the message, never with `command not found` (127). With a
    /// `module` program on PATH the same lines purge and load.
    #[test]
    #[cfg(unix)]
    fn the_module_lines_stop_with_a_message_in_a_shell_without_module() {
        let environment = EnvironmentSetup {
            kind: EnvironmentKind::Modules,
            modules: vec!["tool/1.0".to_string(), "other/2".to_string()],
            ..EnvironmentSetup::default()
        };
        let lines = environment_lines(&environment, true);
        let purge = lines.iter().position(|line| line == "module purge").expect("module purge");
        assert_eq!(lines[..purge], MODULE_GUARD.map(str::to_string));
        assert_eq!(lines[purge + 1..], ["module load tool/1.0", "module load other/2"]);
        // A profile with no modules writes no module line at all, so it needs no guard.
        assert!(environment_lines(&EnvironmentSetup::default(), true).is_empty());

        let bash = std::env::var_os("PATH")
            .and_then(|path| std::env::split_paths(&path).map(|dir| dir.join("bash")).find(|file| file.is_file()))
            .expect("bash on PATH");
        let root = std::env::temp_dir().join(format!("cp-module-guard-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let empty = root.join("empty");
        let with_module = root.join("with-module");
        std::fs::create_dir_all(&empty).unwrap();
        std::fs::create_dir_all(&with_module).unwrap();
        let log = root.join("module.log");
        let program = with_module.join("module");
        // Written through the shared helper, so no write descriptor of this process is open
        // on the file when bash executes it (the "Text file busy" case of #261).
        crate::test_seams::write_executable_atomically(
            &program,
            "#!/bin/sh\necho \"$*\" >> \"$MODULE_LOG\"\n",
        )
        .expect("fake module program");
        let script = format!("set -euo pipefail\n{}\necho PROLOGUE_DONE\n", lines.join("\n"));
        let run = |path: &std::path::Path| {
            // spawn-guard: allowed (bash runs the job script's first lines in a test, not the bundled interpreter)
            std::process::Command::new(&bash)
                .args(["--noprofile", "--norc", "-c", script.as_str()])
                .env_clear()
                .env("PATH", path)
                .env("MODULE_LOG", &log)
                .output()
                .expect("run bash")
        };

        let missing = run(&empty);
        let stderr = String::from_utf8_lossy(&missing.stderr);
        assert_eq!(missing.status.code(), Some(1), "{stderr}");
        assert!(stderr.contains("has no 'module' command"), "{stderr}");
        assert!(stderr.contains("login shell"), "{stderr}");
        assert!(!stderr.contains("command not found"), "{stderr}");
        assert!(!String::from_utf8_lossy(&missing.stdout).contains("PROLOGUE_DONE"));
        assert!(!log.exists(), "module was called");

        let present = run(&with_module);
        assert!(present.status.success(), "{}", String::from_utf8_lossy(&present.stderr));
        assert!(String::from_utf8_lossy(&present.stdout).contains("PROLOGUE_DONE"));
        assert_eq!(
            std::fs::read_to_string(&log).unwrap(),
            "purge\nload tool/1.0\nload other/2\n"
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn a_reruns_option_order_moves_only_the_option_values() {
        let words = |list: &[&str]| list.iter().map(|word| word.to_string()).collect::<Vec<_>>();
        let order = |list: &[&str]| words(list);
        let before = words(&[
            "model",
            "run",
            "--run-id",
            "plan-1",
            "--option",
            "checkpoint=/c.zip",
            "--model",
            "m",
            "--work",
            "w",
            "--option",
            "trust=true",
        ]);
        let mut line = before.clone();
        keep_option_order(&mut line, &[]);
        assert_eq!(line, before, "no order: nothing changes");
        keep_option_order(&mut line, &order(&["checkpoint", "trust"]));
        assert_eq!(line, before, "already in the order");
        keep_option_order(&mut line, &order(&["trust", "checkpoint"]));
        assert_eq!(
            line,
            words(&[
                "model",
                "run",
                "--run-id",
                "plan-1",
                "--option",
                "trust=true",
                "--model",
                "m",
                "--work",
                "w",
                "--option",
                "checkpoint=/c.zip",
            ])
        );
        // A name the order leaves out keeps its place after the named ones.
        let mut three = words(&["--option", "a=1", "--option", "b=2", "--option", "c=3"]);
        keep_option_order(&mut three, &order(&["c"]));
        assert_eq!(
            three,
            words(&["--option", "c=3", "--option", "a=1", "--option", "b=2"])
        );
    }
}
