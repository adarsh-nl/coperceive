// SPDX-License-Identifier: Apache-2.0
//! An experiment as the app's run plan request (v0.2 experiment builder, part a3e).
//!
//! An experiment is the `experiment` block of a reproducibility capsule (repro card version
//! 2): dataset, scenes, model, checkpoint, evaluation and fault spec, without paths.
//! `coperceive experiment plan` turns it and its `--bind NAME=PATH` values into the command
//! line of `coperceive model run --slurm --evaluate` and is the reference (ADR 0021).
//! [`experiment_plan_request`] maps the same experiment and the same bindings onto the
//! [`RunPlanRequest`] New evaluation sends, so the plan the app builds, saves and renders
//! runs the job the CLI writes. The plan parity cases named `experiment_*` hold the two
//! equal; those with a repair are planned with `coperceive model run --slurm`, because
//! `coperceive experiment plan` takes no repair.
//!
//! What an app plan cannot honour is refused, never dropped. A fault spec travels only as
//! the text coperceive wrote for it (a capsule's `job.perturbation`): the app checks that
//! the text says what the experiment's `fault` object says and passes it unchanged. It never
//! writes or rewrites that text (ADR 0026). Config overrides travel as one text too, the
//! model option `config_overrides` that the experiment builder writes, and only with a
//! check of exactly this run that passed on the cluster (`crate::overrides_check`).

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::hpc::ServerProfile;
use crate::job_spec::{sha256_hex, RepairRecord};
use crate::job_submit::{load_saved_plan, render_run_script, SubmissionPreview, SubmitOptions};
use crate::model_code::register;
use crate::model_code_plan::{CheckedCode, CodeChoice, CodeRun};
use crate::overrides_check::{Passed, OPTION as CONFIG_OVERRIDES};
use crate::run_plan::{
    build_run_plan, list_builtin_pipelines, read_eval_presets, save_run_plan, EvalPresetChoice,
    PipelineEntry, RepairChoice, RunPlan, RunPlanRequest, BUILTIN_REPAIR, DEFAULT_EVAL_PROTOCOL,
    EVAL_PROTOCOLS,
};
use crate::server_profiles::ServerEntry;
use crate::slurm_adapter::RemoteRunner;

/// The experiment, and everything besides its block that a plan of it needs.
#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize)]
pub struct ExperimentInput {
    /// The experiment block, with or without its `id`; null when `capsule` is given.
    #[serde(default)]
    pub experiment: Value,
    /// The `--perturb` text coperceive wrote for the experiment's fault spec (a capsule's
    /// `job.perturbation`); None for an experiment without one.
    #[serde(default)]
    pub perturbation: Option<String>,
    /// A capsule (repro card version 2) instead of `experiment` and `perturbation`: its
    /// experiment block and its job's recorded fault spec text are used.
    #[serde(default)]
    pub capsule: Option<Value>,
    /// Where each binding is on the cluster, by the job spec's names: `scenes` (required),
    /// `raw`, `media-1`, `plugin_python` and `option-<name>`.
    #[serde(default)]
    pub bindings: BTreeMap<String, String>,
    /// Model options that name no path, as `K=V` (the CLI's `--option`).
    #[serde(default)]
    pub options: Vec<String>,
    /// The run's own GPU request and node features (the CLI's `--slurm-gres` and
    /// `--slurm-constraint`); None keeps the plan's GPU and the manifest's constraint.
    #[serde(default)]
    pub gres: Option<String>,
    #[serde(default)]
    pub constraint: Option<String>,
    /// The `config_overrides` text of the experiment's `config.overrides`, as the experiment
    /// builder writes it; None for none, or for a capsule, whose job records the text.
    #[serde(default)]
    pub config_overrides: Option<String>,
    /// The last check of overrides that passed on this server. The app sets it; one that
    /// the page sends is ignored.
    #[serde(skip)]
    pub overrides_check: Option<Passed>,
    /// The run's repair method (the CLI's `--repair` and `--repair-option`). The experiment
    /// format has no field for one, so it stands beside the experiment, as the resources do.
    #[serde(default)]
    pub repair: Option<RepairChoice>,
    /// The registered codebase the run imports. The experiment names the same one
    /// (`model.code`); how it is used on this server (its folder, its build) stands here.
    #[serde(default)]
    pub code: Option<CodeChoice>,
    /// What that code is on this server now: its folder and the interpreter its job runs
    /// with. The app reads it there (`overrides_check::read_code`) before it checks config
    /// overrides or holds a plan to the check; one that the page sends is ignored.
    #[serde(skip)]
    pub code_run: Option<CodeRun>,
}

/// The model of an experiment's run line, its `--option` values in order and its interpreter.
pub(crate) struct ModelOptions {
    pub model: String,
    pub options: Vec<String>,
    pub plugin_python: String,
}

/// The plan request of an experiment, the run's own resources for its submission, and one
/// note for each fact of the experiment that the app does not check.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ExperimentPlan {
    pub request: RunPlanRequest,
    pub gres: Option<String>,
    pub constraint: Option<String>,
    pub notes: Vec<String>,
    /// The check the plan's overrides passed, for the confirmation; None without overrides.
    pub overrides_check: Option<Passed>,
}

/// The keys of the experiment block that the app maps. Keys it does not read are left to
/// the format's own check (`coperceive experiment plan`, `coperceive repro validate`); a
/// `train` key is refused before the block is read ([`TRAINING_REFUSED`]).
#[derive(Debug, Deserialize)]
struct Block {
    #[serde(default)]
    dataset: Option<Value>,
    split: Split,
    model: Model,
    checkpoint: Checkpoint,
    config: Config,
    eval: Eval,
    fault: Option<Value>,
    seeds: Seeds,
}

#[derive(Debug, Deserialize)]
struct Split {
    scene_count: Option<u64>,
    scene_ids: Option<Vec<String>>,
    scene_ids_sha256: Option<String>,
    listing_sha256: Option<String>,
}

#[derive(Debug, Deserialize)]
struct Model {
    plugin: String,
    key: String,
    plugin_version: Option<String>,
    manifest_sha256: Option<String>,
    code: Option<Value>,
}

#[derive(Debug, Deserialize)]
struct Checkpoint {
    file_name: Option<String>,
    sha256: Option<String>,
    md5: Option<String>,
    size_bytes: Option<u64>,
}

#[derive(Debug, Deserialize)]
struct Config {
    base_sha256: Option<String>,
    overrides: Vec<Value>,
}

#[derive(Debug, Deserialize)]
struct Eval {
    preset: Option<Preset>,
    protocol: Option<String>,
    config_sha256: Option<String>,
}

#[derive(Debug, Deserialize)]
struct Preset {
    id: String,
    sha256: String,
}

#[derive(Debug, Deserialize)]
struct Seeds {
    fault: Option<i64>,
}

/// What the app says about an experiment with a `train` block (a training, which
/// `coperceive experiment train` plans), in the words `coperceive experiment plan` refuses it
/// with; the refusal case of tests/fixtures/plan_parity/train_cases.json holds both to it.
pub const TRAINING_REFUSED: &str = "The experiment trains a model (it has a train block), and \
     an evaluation plan cannot run a training. Plan it with 'coperceive experiment train'.";

/// What the app says while the experiment builder setting is off, as it is by default.
pub const EXPERIMENT_BUILDER_OFF: &str = "The experiment builder is turned off in this app, so \
     it plans no experiment and no plan with a scene selection, a fault spec, a repair method \
     or a recorded protocol. Plan the experiment on the cluster with coperceive experiment plan \
     instead, or with coperceive model run --slurm when it has a repair method.";

/// Refuses the plan request fields only an experiment sets (a scene selection, a fault spec,
/// a repair, a recorded protocol) while the experiment builder is off, so that no request
/// reaches them before the builder is turned on.
pub fn experiment_fields_allowed(request: &RunPlanRequest, builder_on: bool) -> Result<(), String> {
    let set = !request.scene_ids.is_empty()
        || !request.perturb.is_empty()
        || request.repair.is_some()
        || request.record_protocol;
    if set && !builder_on {
        return Err(EXPERIMENT_BUILDER_OFF.to_string());
    }
    Ok(())
}

impl ExperimentInput {
    /// The experiment block and its recorded fault spec text: from the capsule when one is
    /// given, otherwise as given.
    pub fn resolved(&self) -> Result<(Value, Option<String>), String> {
        match &self.capsule {
            None => Ok((self.experiment.clone(), self.perturbation.clone())),
            Some(card) if self.experiment.is_null() && self.perturbation.is_none() => {
                from_capsule(card)
            }
            Some(_) => Err(
                "Give either a capsule or an experiment with its fault spec text, not both."
                    .to_string(),
            ),
        }
    }

    /// The value of the option `config_overrides`: the builder's text or the one a capsule's
    /// job records, when it says what the experiment's `config.overrides` says; empty for
    /// none. Whether it is coperceive's canonical text is coperceive's own check.
    pub(crate) fn overrides(&self) -> Result<String, String> {
        let (experiment, _) = self.resolved()?;
        let recorded = || {
            let options = self.capsule.as_ref()?["job"]["options"].as_array()?;
            let row = options.iter().find(|row| row["name"] == CONFIG_OVERRIDES)?;
            row["value"].as_str().map(str::to_string)
        };
        let text = self.config_overrides.clone().or_else(recorded);
        let text = text.unwrap_or_default();
        let rows = experiment["config"]["overrides"].as_array();
        if !same_overrides(&text, rows.map(Vec::as_slice).unwrap_or_default()) {
            return Err(
                "The overrides text of the run does not say what the experiment's \
                 config.overrides says, so the app plans neither. Enter the overrides in the \
                 experiment builder, or plan this experiment with coperceive experiment plan."
                    .to_string(),
            );
        }
        Ok(text)
    }

    /// The model options of the experiment's run line, as New evaluation's plan writes them:
    /// the checkpoint and `ckpt_root`, a registered codebase, then the others, the overrides
    /// last. The interpreter is the job's too: the one the run names, or the one recorded
    /// with the clone (empty when there is none).
    pub(crate) fn model_options(&self) -> Result<ModelOptions, String> {
        let (experiment, _) = self.resolved()?;
        let paths = Paths::of(&self.bindings)?;
        let (code, plugin_python) = match (&self.code, &self.code_run) {
            (None, _) => {
                let by_hand = |option: &String| {
                    option
                        .split_once('=')
                        .is_some_and(|(name, _)| name.trim() == "code_dir")
                };
                if paths.options.contains_key("code_dir") || self.options.iter().any(by_hand) {
                    return Err(
                        "The run gives its code folder as the option code_dir, and the app \
                         checks config overrides only for code it can hold to its registration. \
                         Register the code under \"Bring your own model\" and choose it there, \
                         or plan this experiment with coperceive experiment plan."
                            .to_string(),
                    );
                }
                (Vec::new(), paths.plugin_python)
            }
            (Some(_), Some(run)) => (run.code.options(), run.plugin_python.clone()),
            (Some(_), None) => {
                return Err(
                    "The app has not read the registered model code on the server, so it cannot \
                     say what the check of the config overrides runs with. Check the overrides \
                     again."
                        .to_string(),
                )
            }
        };
        let mut options: Vec<String> = ["checkpoint", "ckpt_root"]
            .iter()
            .filter_map(|name| Some(format!("{name}={}", paths.options.get(*name)?)))
            .collect();
        options.extend(code);
        options.extend(experiment_extras(
            &paths.options,
            &self.options,
            &self.overrides()?,
        )?);
        Ok(ModelOptions {
            model: experiment["model"]["key"]
                .as_str()
                .unwrap_or("")
                .to_string(),
            options,
            plugin_python,
        })
    }
}

/// Whether the text of a `config_overrides` option holds `rows`, the overrides of an
/// experiment. The page's numbers arrive as JSON numbers, which lose how the text spells
/// them (`1.0` or `1`, `1e-05` or `0.00001`), so numbers are equal up to their last digits;
/// the text is what the check and the job get.
fn same_overrides(text: &str, rows: &[Value]) -> bool {
    fn same(one: &Value, other: &Value) -> bool {
        match (one, other) {
            (Value::Object(one), Value::Object(other)) => {
                one.len() == other.len()
                    && one
                        .iter()
                        .all(|(key, value)| other.get(key).is_some_and(|item| same(value, item)))
            }
            (Value::Array(one), Value::Array(other)) => {
                one.len() == other.len() && one.iter().zip(other).all(|(a, b)| same(a, b))
            }
            (Value::Number(one), Value::Number(other)) => {
                let (a, b) = (one.as_f64(), other.as_f64());
                a.zip(b)
                    .is_some_and(|(a, b)| (a - b).abs() <= a.abs() * 1e-15)
            }
            _ => one == other,
        }
    }
    if text.is_empty() {
        return rows.is_empty();
    }
    // An empty list is no canonical text: a run without overrides has no such option.
    !rows.is_empty()
        && serde_json::from_str::<Vec<Value>>(text)
            .is_ok_and(|read| same(&Value::from(read), &Value::from(rows.to_vec())))
}

/// The check that lets the experiment's overrides into a plan, when it needs one: like
/// `coperceive experiment plan`, for overrides or a `config.base_sha256` on a model that
/// takes overrides. The hash is then held against the checked config.
fn checked_overrides(
    input: &ExperimentInput,
    block: &Block,
    takes_overrides: bool,
    manifest: &str,
) -> Result<Option<Passed>, String> {
    let named = &block.config.base_sha256;
    if !takes_overrides && !block.config.overrides.is_empty() {
        return Err(format!(
            "The experiment overrides values of the model's config, but model {} of plugin {} \
             takes no config overrides (its manifest declares no config_overrides option). Set \
             config.overrides to [] to run the checkpoint's own config.",
            block.model.key, block.model.plugin
        ));
    }
    if !takes_overrides || (block.config.overrides.is_empty() && named.is_none()) {
        return Ok(None);
    }
    let passed = input
        .overrides_check
        .as_ref()
        .filter(|passed| passed.covers(input, manifest))
        .ok_or(
            "The config overrides are not checked against this checkpoint's own config, or the \
             overrides, the model, its registered code, the checkpoint, an option or the \
             interpreter changed since the check. Check the overrides on the cluster, then check \
             the plan again.",
        )?;
    if named.is_some() && passed.base_sha256 != *named {
        return Err(format!(
            "The checkpoint's own config has sha256 {}, the experiment names config.base_sha256 \
             {}: its overrides were written for another config. Bind the checkpoint the \
             experiment was written for.",
            passed.base_sha256.as_deref().unwrap_or("unknown"),
            named.as_deref().unwrap_or("")
        ));
    }
    Ok(Some(passed.clone()))
}

/// The experiment block and the recorded `--perturb` text of a capsule (repro card version
/// 2), for [`ExperimentInput::resolved`].
fn from_capsule(card: &Value) -> Result<(Value, Option<String>), String> {
    let experiment = card
        .get("experiment")
        .filter(|value| value.is_object())
        .ok_or_else(|| {
            "This file holds no experiment block. Open a capsule (repro card version 2) or an \
         experiment file."
                .to_string()
        })?;
    let perturbation = match card.get("job").and_then(|job| job.get("perturbation")) {
        None | Some(Value::Null) => None,
        Some(Value::String(text)) => Some(text.clone()),
        Some(_) => {
            return Err(
                "The capsule's job.perturbation is not text. Export the capsule again \
                        with coperceive."
                    .to_string(),
            )
        }
    };
    Ok((experiment.clone(), perturbation))
}

/// The plan request for `input` on the built-in plugin `pipeline` (from
/// `list_builtin_pipelines`), with the cluster's evaluation presets (`read_eval_presets`).
pub fn experiment_plan_request(
    profile_id: &str,
    pipeline: &PipelineEntry,
    presets: &[EvalPresetChoice],
    input: &ExperimentInput,
) -> Result<ExperimentPlan, String> {
    let (experiment, perturbation) = input.resolved()?;
    // A training is never planned as an evaluation, whatever else its block holds.
    if experiment.get("train").is_some() {
        return Err(TRAINING_REFUSED.to_string());
    }
    let block: Block = serde_json::from_value(experiment).map_err(|error| {
        format!(
            "The experiment is not the experiment block of a capsule ({error}). Write it with \
             coperceive, or check it with coperceive experiment plan."
        )
    })?;
    let plugin = match (&pipeline.builtin, pipeline.source.as_str()) {
        (Some(plugin), "builtin") if plugin.name == block.model.plugin => plugin,
        _ => {
            return Err(format!(
                "The experiment runs a model of the plugin {}, but the chosen plugin is {}. \
                 Choose the installed plugin the experiment names.",
                block.model.plugin, pipeline.name
            ))
        }
    };
    let model = plugin.models.get(&block.model.key).ok_or_else(|| {
        let keys: Vec<&str> = plugin.models.keys().map(String::as_str).collect();
        format!(
            "The cluster's plugin {} has no model {}; its models are {}. Update the cluster's \
             coperceive, or choose an experiment of one of these models.",
            plugin.name,
            block.model.key,
            keys.join(", ")
        )
    })?;
    refuse_unsupported(&block)?;
    check_code(block.model.code.as_ref(), input.code.as_ref())?;
    let (eval_preset, config_checked) = checked_preset(&block.eval, presets)?;
    let protocol = match block.eval.protocol.as_deref() {
        Some(name) if !EVAL_PROTOCOLS.contains(&name) => {
            return Err(format!(
                "The experiment's eval.protocol is {name:?}; coperceive knows {}. Write the \
                 experiment again with one of them, or with null.",
                EVAL_PROTOCOLS.join(" and ")
            ))
        }
        other => other,
    };
    let perturb = checked_fault(&block, perturbation.as_deref())?;
    let paths = Paths::of(&input.bindings)?;
    let checkpoint = paths.options.get("checkpoint").cloned().unwrap_or_default();
    check_checkpoint(
        &block,
        model.options.iter().any(|name| name == "checkpoint"),
        &checkpoint,
    )?;
    let extras = experiment_extras(&paths.options, &input.options, &input.overrides()?)?;
    let overrides_check = checked_overrides(
        input,
        &block,
        model.options.iter().any(|name| name == CONFIG_OVERRIDES),
        pipeline.plugin_manifest.as_deref().unwrap_or(""),
    )?;
    let mut values = BTreeMap::new();
    if !extras.is_empty() {
        values.insert("extras".to_string(), Value::from(extras));
    }
    let request = RunPlanRequest {
        profile_id: profile_id.to_string(),
        pipeline: pipeline.spec.clone(),
        pipeline_source: pipeline.source.clone(),
        registration_path: pipeline.registration_path.clone(),
        plugin_manifest: pipeline.plugin_manifest.clone(),
        values,
        checkpoint,
        split: paths.scenes,
        model: block.model.key.clone(),
        raw_root: paths.raw,
        media_root: paths.media,
        ckpt_root: paths.options.get("ckpt_root").cloned().unwrap_or_default(),
        eval_protocol: protocol.unwrap_or(DEFAULT_EVAL_PROTOCOL).to_string(),
        eval_preset,
        plugin_python: paths.plugin_python,
        environment_override: None,
        // An experiment's job is always scored, as `coperceive experiment plan` writes it.
        evaluate: true,
        scene_ids: block.split.scene_ids.clone().unwrap_or_default(),
        perturb,
        repair: input.repair.clone(),
        record_protocol: protocol.is_some(),
        // An experiment names no feature capture, so its job saves none, as the job
        // `coperceive experiment plan` writes.
        capture_features: false,
        capture_max_bytes: None,
        option_order: Vec::new(),
        code: input.code.clone(),
        no_recorded_python: false,
        checked_code: checked_code(input).filter(|_| overrides_check.is_some()),
    };
    let mut notes = unchecked_notes(
        &block,
        config_checked,
        overrides_check.is_some(),
        "coperceive experiment plan",
    );
    if input.code.is_some() {
        // Held to the registration by `check_code`.
        notes.retain(|note| !note.starts_with("model.code "));
    }
    notes.extend(input.repair.as_ref().map(repair_note));
    Ok(ExperimentPlan {
        request,
        gres: input.gres.clone(),
        constraint: input.constraint.clone(),
        notes,
        overrides_check,
    })
}

/// The registered code the overrides of `input` were checked with, for the plan's own read of
/// the server to be held to.
fn checked_code(input: &ExperimentInput) -> Option<CheckedCode> {
    let run = input.code.as_ref().and(input.code_run.as_ref())?;
    Some(CheckedCode {
        folder: run.code.folder.clone(),
        plugin_python: run.plugin_python.clone(),
    })
}

/// Refuses a registered codebase that is not the one the experiment names (`model.code`), so
/// that the record of a run never names other code than it ran.
fn check_code(named: Option<&Value>, chosen: Option<&CodeChoice>) -> Result<(), String> {
    let Some(chosen) = chosen else {
        return Ok(());
    };
    let code = register(
        &chosen.url,
        &chosen.commit,
        &chosen.package,
        chosen.python.as_deref(),
    )?;
    let same = |field: &str, value: &str| {
        named.and_then(|named| named.get(field)).and_then(Value::as_str) == Some(value)
    };
    if same("forge", &code.forge)
        && same("owner", &code.owner)
        && same("name", &code.name)
        && same("commit", &code.commit)
        && same("package", &code.package)
    {
        return Ok(());
    }
    Err(format!(
        "The run uses the model code {} at commit {}, but the experiment's model.code does not \
         name it with that package. Choose the code the experiment names, or build the \
         experiment again with this one.",
        code.clone_url(),
        code.commit
    ))
}

/// What a `model run` job cannot honour, refused with the CLI's reason
/// (coperceive/models/experiment_commands.py `_check_supported`), and what an app plan
/// cannot score under: an evaluation config named only by its hash, with neither a preset
/// nor a protocol (the CLI then needs the `eval_config` binding). With a preset or a protocol
/// the job scores under it, and the hash is checked or noted (`checked_preset`).
fn refuse_unsupported(block: &Block) -> Result<(), String> {
    let eval = &block.eval;
    if eval.config_sha256.is_some() && eval.preset.is_none() && eval.protocol.is_none() {
        return Err(
            "The experiment names its evaluation config only by a hash (eval.config_sha256), \
             with no preset or protocol to score under, which an app plan can neither check \
             nor bind. Plan it with coperceive experiment plan and the eval_config binding."
                .to_string(),
        );
    }
    if let Some(ids) = &block.split.scene_ids {
        if ids.is_empty() {
            return Err(
                "split.scene_ids is an empty list; list the scenes, or use null.".to_string(),
            );
        }
        if ids.iter().any(|id| id.contains(',')) {
            return Err("A scene id with a ',' cannot be selected by model run.".to_string());
        }
        if let Some(count) = block.split.scene_count {
            if count != ids.len() as u64 {
                return Err(format!(
                    "The experiment has {count} scenes, the plan selects {}.",
                    ids.len()
                ));
            }
        }
    }
    let fault_seed = block
        .fault
        .as_ref()
        .map(|fault| fault.get("seed").and_then(Value::as_i64));
    let fault_seed = fault_seed.map(|seed| seed.unwrap_or(0));
    if block.seeds.fault != fault_seed {
        let text = |seed: Option<i64>| seed.map_or("null".to_string(), |seed| seed.to_string());
        return Err(format!(
            "seeds.fault is {}, but the fault spec's seed is {}. Make them the same (null when \
             there is no fault spec).",
            text(block.seeds.fault),
            text(fault_seed)
        ));
    }
    Ok(())
}

/// The evaluation preset's id, when the cluster lists a preset of that id and hash, and
/// whether `eval.config_sha256` was checked: a preset's job scores under the preset's own
/// config, whose hash the cluster's list states, so a different hash is refused, as
/// `coperceive experiment plan` refuses it. Without a preset, or from a list that states no
/// config hash, the hash is not checked (a note says so).
fn checked_preset(eval: &Eval, presets: &[EvalPresetChoice]) -> Result<(String, bool), String> {
    let Some(preset) = &eval.preset else {
        return Ok((String::new(), false));
    };
    let listed = presets
        .iter()
        .find(|choice| choice.id == preset.id)
        .ok_or_else(|| {
            format!(
            "The experiment names the evaluation preset {}, which the cluster's coperceive does \
             not list. Update the cluster's coperceive, or write the experiment again with one \
             of its presets.",
            preset.id
        )
        })?;
    if listed.sha256 != preset.sha256 {
        return Err(format!(
            "The experiment names evaluation preset {} with sha256 {}, but the cluster's {} has \
             sha256 {}: its rules are not the ones the experiment was written for. Plan it with \
             the coperceive it was written with, or write the experiment again with this preset.",
            preset.id, preset.sha256, preset.id, listed.sha256
        ));
    }
    let checked = match (&eval.config_sha256, &listed.config_sha256) {
        (Some(wanted), Some(config)) if wanted != config => {
            return Err(format!(
                "The experiment was scored with the evaluation config of sha256 {wanted} \
                 (eval.config_sha256), but the cluster's preset {} scores with the config of \
                 sha256 {config}. Plan it with coperceive experiment plan and the eval_config \
                 binding it was scored with, or write the experiment again with this preset.",
                preset.id
            ))
        }
        (Some(_), Some(_)) => true,
        _ => false,
    };
    Ok((preset.id.clone(), checked))
}

/// The `--perturb` text for the experiment's fault spec: the recorded text, unchanged, when
/// it says what the `fault` object says.
fn checked_fault(block: &Block, text: Option<&str>) -> Result<String, String> {
    match (&block.fault, text) {
        (None, None) => Ok(String::new()),
        (None, Some(_)) => Err(
            "A fault spec text was given, but the experiment has no fault \
                                spec (fault is null). Open the capsule the text belongs to."
                .to_string(),
        ),
        (Some(_), None) => Err(
            "The experiment has a fault spec, and the app passes one only as \
                                the text coperceive wrote for it (a capsule's \
                                job.perturbation). Open the capsule of a run of this \
                                experiment, or plan it with coperceive experiment plan."
                .to_string(),
        ),
        (Some(fault), Some(text)) if fault_matches(fault, text) => Ok(text.to_string()),
        (Some(_), Some(_)) => Err(
            "The fault spec text (job.perturbation) is not the text coperceive writes \
             for the experiment's fault object, or does not say what that object says. \
             Export the capsule again with coperceive instead of editing it."
                .to_string(),
        ),
    }
}

/// Whether `text` is coperceive's canonical `--perturb` text and says what `fault` says:
/// the version 2 JSON text, or the version 1 `key=value` pairs, read back and held against
/// the object with its null fields left out and numbers compared by value. A text that is
/// visibly not the canonical one (another key order, spaces, a key written twice, version 1
/// without its seed) is refused: the CLI's job carries the canonical text, so the app's
/// must too. The text is only read, never written.
pub fn fault_matches(fault: &Value, text: &str) -> bool {
    let read = if text.starts_with('{') {
        canonical_json_layout(text)
            .then(|| serde_json::from_str::<Value>(text).ok())
            .flatten()
    } else {
        canonical_pairs(text)
    };
    read.is_some_and(|read| same_value(fault, &read))
}

/// The keys of a version 1 text in the order coperceive writes them (`_KEYS` in
/// coperceive/robustness/spec.py); the last, `seed`, is always written.
const FAULT_V1_KEYS: [&str; 8] = [
    "latency_frames",
    "latency_ms",
    "packet_loss",
    "pose_noise_xy",
    "pose_noise_yaw",
    "max_agents",
    "agent_dropout",
    "seed",
];

/// A version 1 text's pairs, when they come in coperceive's key order, each key once, with
/// `seed` and plain numbers.
fn canonical_pairs(text: &str) -> Option<Value> {
    let mut read = serde_json::Map::new();
    let mut last: Option<usize> = None;
    for pair in text.split(',') {
        let (key, value) = pair.split_once('=')?;
        let rank = FAULT_V1_KEYS.iter().position(|known| *known == key)?;
        let plain = !value.is_empty()
            && value
                .bytes()
                .all(|b| b.is_ascii_digit() || b"+-.e".contains(&b));
        if last.is_some_and(|last| rank <= last) || !plain {
            return None;
        }
        last = Some(rank);
        let number = serde_json::Number::from_f64(value.parse::<f64>().ok()?)?;
        read.insert(key.to_string(), Value::Number(number));
    }
    (last == Some(FAULT_V1_KEYS.len() - 1)).then_some(Value::Object(read))
}

/// Whether a JSON text is laid out as coperceive's canonical one, read without writing
/// anything: no whitespace outside strings, and the keys of every object in strictly
/// increasing order (sorted, so no key is written twice).
fn canonical_json_layout(text: &str) -> bool {
    let bytes = text.as_bytes();
    // One entry per open object (its last key so far) or array (None).
    let mut open: Vec<Option<Option<String>>> = Vec::new();
    let mut previous = b' ';
    let mut at = 0;
    while at < bytes.len() {
        match bytes[at] {
            b'"' => {
                let start = at;
                at += 1;
                while at < bytes.len() && bytes[at] != b'"' {
                    at += if bytes[at] == b'\\' { 2 } else { 1 };
                }
                if at >= bytes.len() {
                    return false;
                }
                if let (Some(Some(last)), b'{' | b',') = (open.last_mut(), previous) {
                    let Ok(key) = serde_json::from_str::<String>(&text[start..=at]) else {
                        return false;
                    };
                    if last.as_ref().is_some_and(|last| *last >= key) {
                        return false;
                    }
                    *last = Some(key);
                }
            }
            b'{' => open.push(Some(None)),
            b'[' => open.push(None),
            b'}' | b']' => {
                open.pop();
            }
            b' ' | b'\t' | b'\n' | b'\r' => return false,
            _ => {}
        }
        previous = bytes[at];
        at += 1;
    }
    true
}

fn same_value(one: &Value, other: &Value) -> bool {
    match (one, other) {
        (Value::Object(one), Value::Object(other)) => {
            let names = present_keys(one);
            names == present_keys(other)
                && names.iter().all(|key| same_value(&one[*key], &other[*key]))
        }
        (Value::Array(one), Value::Array(other)) => {
            one.len() == other.len() && one.iter().zip(other).all(|(a, b)| same_value(a, b))
        }
        (Value::Number(one), Value::Number(other)) => one.as_f64() == other.as_f64(),
        _ => one == other,
    }
}

/// The keys of `map` whose value is not null, sorted.
fn present_keys(map: &serde_json::Map<String, Value>) -> Vec<&String> {
    let mut keys: Vec<&String> = map
        .iter()
        .filter(|(_, value)| !value.is_null())
        .map(|(key, _)| key)
        .collect();
    keys.sort();
    keys
}

/// The bindings an app plan takes, by the job spec's names.
#[derive(Debug, Default)]
struct Paths {
    scenes: String,
    raw: String,
    media: String,
    plugin_python: String,
    /// `option-<name>` bindings by option name.
    options: BTreeMap<String, String>,
}

impl Paths {
    fn of(bindings: &BTreeMap<String, String>) -> Result<Paths, String> {
        let mut paths = Paths::default();
        for (name, path) in bindings {
            if path.is_empty() {
                return Err(format!(
                    "The binding {name} has no path; give one or leave it out."
                ));
            }
            let slot = match name.as_str() {
                "scenes" => &mut paths.scenes,
                "raw" => &mut paths.raw,
                "media-1" => &mut paths.media,
                "plugin_python" => &mut paths.plugin_python,
                "out" | "manifest" | "python" | "logs" | "results" | "coperceive" => {
                    return Err(format!(
                        "The binding {name} comes from the server profile in the app (the \
                         model list, the results folder and the coperceive command); leave it \
                         out."
                    ))
                }
                other => match other.strip_prefix("option-").filter(|key| !key.is_empty()) {
                    Some(key) => paths.options.entry(key.to_string()).or_default(),
                    None => {
                        return Err(format!(
                            "The binding {name} is not one an app plan takes. It takes scenes, \
                             raw, media-1, plugin_python and option-<name>; plan anything else \
                             with coperceive experiment plan."
                        ))
                    }
                },
            };
            *slot = path.clone();
        }
        if paths.scenes.is_empty() {
            return Err(
                "Bind the scenes folder (scenes): an experiment holds no paths.".to_string(),
            );
        }
        Ok(paths)
    }
}

/// The checkpoint the experiment names must be the bound one, by file name, as
/// `coperceive experiment plan` checks it; its size and hashes are notes. The app passes a
/// checkpoint only as the model option named `checkpoint` (the cluster's model listing
/// does not say which option a manifest's checkpoint is), so a model without that option
/// is a model that takes none here, and an experiment that names a checkpoint file or its
/// size for it is refused, as the CLI refuses it for a model that takes none.
fn check_checkpoint(block: &Block, takes_checkpoint: bool, bound: &str) -> Result<(), String> {
    let named = &block.checkpoint;
    if !takes_checkpoint {
        if named.file_name.is_some() || named.size_bytes.is_some() {
            return Err(format!(
                "The experiment names a checkpoint file, but model {} has no checkpoint \
                 option, which is how the app passes a checkpoint. If the model takes none, \
                 set checkpoint.file_name and checkpoint.size_bytes to null; otherwise plan \
                 it with coperceive experiment plan.",
                block.model.key
            ));
        }
        return Ok(());
    }
    let Some(wanted) = &named.file_name else {
        return Ok(());
    };
    let name = bound.trim_end_matches('/').rsplit('/').next().unwrap_or("");
    if !bound.is_empty() && name != wanted {
        return Err(format!(
            "The checkpoint is {name}, the experiment names {wanted}; bind option-checkpoint to \
             the checkpoint the experiment was written for."
        ));
    }
    Ok(())
}

/// The [`extras`] of a new experiment, then its `overrides` text when it has one, where the
/// CLI puts it. Overrides given beside the experiment are refused.
fn experiment_extras(
    bound: &BTreeMap<String, String>,
    options: &[String],
    overrides: &str,
) -> Result<Vec<String>, String> {
    let by_hand = format!("{CONFIG_OVERRIDES}=");
    if bound.contains_key(CONFIG_OVERRIDES) || options.iter().any(|o| o.starts_with(&by_hand)) {
        return Err(
            "The config_overrides option of an experiment's job comes from the experiment \
             file's config.overrides, so that the experiment says what ran. Write the overrides \
             there and leave out this option."
                .to_string(),
        );
    }
    let mut extras = extras(bound, options)?;
    if !overrides.is_empty() {
        extras.push(format!("{by_hand}{overrides}"));
    }
    Ok(extras)
}

/// The model options besides the checkpoint and `ckpt_root` (which are plan fields): the
/// other `option-<name>` bindings as `name=path` by name, then the options that name no
/// path, in order. An option given twice is refused, as the CLI refuses it. A rerun passes
/// every option its job records, `config_overrides` among them.
fn extras(bound: &BTreeMap<String, String>, options: &[String]) -> Result<Vec<String>, String> {
    let mut extras: Vec<String> = bound
        .iter()
        .filter(|(name, _)| !matches!(name.as_str(), "checkpoint" | "ckpt_root"))
        .map(|(name, path)| format!("{name}={path}"))
        .collect();
    for option in options {
        let key = option.split_once('=').map(|(key, _)| key).unwrap_or("");
        if key.is_empty() {
            return Err(format!("The model option {option:?} must be KEY=VALUE."));
        }
        if key == "checkpoint" || key == "ckpt_root" {
            return Err(format!(
                "The model option {key} names a path; bind it as option-{key} instead."
            ));
        }
        if bound.contains_key(key)
            || options
                .iter()
                .filter(|o| o.starts_with(&format!("{key}=")))
                .count()
                > 1
        {
            return Err(format!(
                "Option {key} is given twice; give each option once."
            ));
        }
        extras.push(option.clone());
    }
    Ok(extras)
}

/// What the app cannot know of a repair when it plans the run, and who checks it. What the
/// built-in method reads is held against the model when the plan is built, if the cluster
/// lists what the model reads (`run_plan::check_repair_reads`); what another method reads is
/// known only on the cluster.
fn repair_note(repair: &RepairChoice) -> String {
    let (builtin, data) = BUILTIN_REPAIR;
    let reads = if repair.name == builtin {
        format!("that a model listed without its modalities carries the {data} data it reads")
    } else {
        "that it can read what this model's frames carry".to_string()
    };
    format!(
        "the cluster's coperceive checks, when the plan is built, that it has the repair method \
         {} and that the method takes these options, unless it is too old to say; the app does \
         not check {reads}, or that faults reach this model; coperceive model run checks these \
         when the job starts, and a refusal ends the job before the model runs",
        repair.name
    )
}

/// One note for each fact of the experiment the app does not check when it plans the run.
/// `checker` (`coperceive experiment plan`, or `coperceive repro rerun` for a rerun) checks
/// the scenes, dataset, checkpoint and evaluation config facts against the bound files and
/// notes the others. `config_checked`: the evaluation config's hash was held against the
/// cluster's preset; `base_checked`: the model config's hash was held against the
/// checkpoint's own.
fn unchecked_notes(
    block: &Block,
    config_checked: bool,
    base_checked: bool,
    checker: &str,
) -> Vec<String> {
    let dataset = block
        .dataset
        .as_ref()
        .and_then(|dataset| dataset.get("manifest_sha256"));
    let facts = [
        (
            "dataset.manifest_sha256",
            dataset.is_some_and(|value| !value.is_null()),
        ),
        (
            "split.scene_count",
            block.split.scene_ids.is_none() && block.split.scene_count.is_some(),
        ),
        (
            "split.scene_ids_sha256",
            block.split.scene_ids_sha256.is_some(),
        ),
        ("split.listing_sha256", block.split.listing_sha256.is_some()),
        (
            "checkpoint.size_bytes",
            block.checkpoint.size_bytes.is_some(),
        ),
        ("checkpoint.sha256", block.checkpoint.sha256.is_some()),
        ("checkpoint.md5", block.checkpoint.md5.is_some()),
        (
            "config.base_sha256",
            block.config.base_sha256.is_some() && !base_checked,
        ),
        (
            "eval.config_sha256",
            block.eval.config_sha256.is_some() && !config_checked,
        ),
        ("model.plugin_version", block.model.plugin_version.is_some()),
        (
            "model.manifest_sha256",
            block.model.manifest_sha256.is_some(),
        ),
        (
            "model.code",
            block
                .model
                .code
                .as_ref()
                .is_some_and(|code| !code.is_null()),
        ),
    ];
    facts
        .iter()
        .filter(|(_, given)| *given)
        .map(|(field, _)| {
            format!(
                "{field} is not checked when the app plans the run; {checker} on the cluster \
                 checks or notes it"
            )
        })
        .collect()
}

// ---------------------------------------------------------------------------
// A capsule's job, run again from the app (item B6, part b6c)
// ---------------------------------------------------------------------------
//
// `coperceive repro rerun` plans a capsule's `job` block again with the CLI's renderer. The
// app reads the same block, maps it onto the request New evaluation sends (the job's own
// scenes, options, fault text, protocol and preset) and the submit options that ask the
// scheduler for what the job asked for, then builds, saves and renders the plan under a new
// plan id as for any plan. The app's script differs from the CLI's only on the lines ADR 0021
// lists; the plan parity cases hold that for every rerun case (the app column). A job the app
// wrote itself (renderer `app`, crate::job_spec) takes the same way and the same checks, and
// gives the recorded script again but for the plan id ([`script_note`]).

/// The largest capsule file the app reads, as `coperceive repro rerun` (`CAPSULE_LIMIT`).
pub const CAPSULE_FILE_LIMIT: u64 = 64 << 20;

/// The names of a capsule's job whose path the server profile gives a rerun in the app,
/// with what gives it. The app never asks for these and never takes them from the user.
const PROFILE_BINDINGS: [(&str, &str); 6] = [
    (
        "manifest",
        "The plugin manifest that the cluster's model list names.",
    ),
    (
        "python",
        "The interpreter of the server profile's coperceive command.",
    ),
    (
        "coperceive",
        "The coperceive that the server profile's command runs.",
    ),
    (
        "out",
        "A new run folder under the profile's results folder, named after the new plan.",
    ),
    (
        "results",
        "Not needed: the app's job writes the run in its run folder and copies nothing home.",
    ),
    (
        "logs",
        "The logs folder in your home folder on the cluster.",
    ),
];

/// What the app says when a capsule's job needs the plan fields that only the experiment
/// builder turns on (a scene selection, a fault spec or a named default protocol).
pub const RERUN_BUILDER_OFF: &str = "This capsule's job selects scenes, applies a fault spec \
     or names its protocol, which the app plans only while its experiment builder is turned \
     on, and it is off. Run it again on the cluster with coperceive repro rerun and the same \
     paths instead.";

const NO_JOB: &str = "The capsule records no job, so there is no job script to write again. \
     The common cause is a run an earlier version of the desktop app submitted: plan such a \
     run again in New evaluation, or finish one that stopped part-way with Re-run with same plan \
     in Run history.";

/// One name of a capsule's job, and where a rerun in the app takes its path from.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct RerunBinding {
    pub name: String,
    /// `file`, `dir` or `interpreter`, as the job records it.
    pub kind: String,
    /// The last part of the path when the job was planned: a hint, never a path.
    pub file_name: Option<String>,
    /// What gives the path when the server profile does; None for a path you give.
    pub from_profile: Option<String>,
}

/// What the app reads of a capsule before it plans the rerun.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct RerunCapsule {
    pub capsule_id: String,
    /// The run id the capsule's job was planned under.
    pub rerun_of: String,
    pub plugin: String,
    pub model: String,
    pub bindings: Vec<RerunBinding>,
}

/// A capsule, and the path on the cluster the user gave for each name of its job that the
/// server profile does not give.
#[derive(Debug, Clone, PartialEq, Default, Serialize, Deserialize)]
pub struct RerunInput {
    pub capsule: Value,
    #[serde(default)]
    pub bindings: BTreeMap<String, String>,
}

/// The plan request of a capsule's job, the submit options that ask the scheduler for what
/// the job asked for, and one note for each fact of the capsule the app does not check.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct RerunPlan {
    pub request: RunPlanRequest,
    pub options: SubmitOptions,
    pub notes: Vec<String>,
}

/// A rerun the app has planned and saved under a new plan id: the script as it will be
/// submitted (`preview`), the options that render it, and the notes for the confirmation.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct CapsuleRerun {
    pub capsule_id: String,
    pub rerun_of: String,
    pub plan_id: String,
    pub options: SubmitOptions,
    pub preview: SubmissionPreview,
    pub notes: Vec<String>,
    /// For a job the app wrote: whether this script is the recorded one but for the plan id.
    pub script_note: Option<String>,
}

/// The keys of a capsule's `job` block that a rerun reads (docs/spec/repro-card.md). Of a run
/// that was one task of a job array the block plans that one run, as any other job, and its
/// `array` key only says which task it was: the page shows it (`capsule.ts`) and the rerun is
/// a single job.
#[derive(Debug, Deserialize)]
struct Job {
    kind: String,
    renderer: Renderer,
    run_id: String,
    model: Option<String>,
    scene_ids: Option<Vec<String>>,
    agents: Option<Vec<String>>,
    source: Option<String>,
    options: Vec<JobOption>,
    flags: Flags,
    perturbation: Option<String>,
    slurm: JobSlurm,
    bindings: Vec<JobBinding>,
    script_sha256: Option<String>,
    /// `--repair`, absent without it.
    #[serde(default)]
    repair: Option<JobRepair>,
}

/// The repair of a job: what the run recorded of the method, and the options it was `given`.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct JobRepair {
    name: String,
    version: String,
    options: Vec<TextRow>,
    given: Vec<TextRow>,
}

#[derive(Debug, Deserialize)]
struct TextRow {
    name: String,
    value: String,
}

impl JobRepair {
    fn record(&self) -> RepairRecord {
        let options = self.options.iter().map(|row| (row.name.clone(), row.value.clone()));
        RepairRecord {
            name: self.name.clone(),
            version: self.version.clone(),
            options: options.collect(),
        }
    }
}

#[derive(Debug, Deserialize)]
struct Renderer {
    name: String,
}

#[derive(Debug, Deserialize)]
struct JobOption {
    name: String,
    value: OptionValue,
}

#[derive(Debug, Deserialize)]
#[serde(untagged)]
enum OptionValue {
    Text(String),
    Binding { binding: String },
}

/// The flags a job was planned with. A flag this app does not know refuses the job, so that
/// a run is never written again without one of its settings.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Flags {
    evaluate: bool,
    eval_protocol: Option<String>,
    cache: bool,
    hash_inputs: bool,
    auto_dependencies: bool,
    force: bool,
    frame_timeout_s: Option<f64>,
    run_timeout_s: Option<f64>,
    #[serde(default)]
    eval_preset: Option<String>,
    /// `--capture-features`, absent without it.
    #[serde(default)]
    capture: Option<Capture>,
}

/// The feature capture of a job; `max_bytes` is `--capture-max-bytes`, null for the default.
#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct Capture {
    max_bytes: Option<u64>,
}

#[derive(Debug, Deserialize)]
struct JobSlurm {
    partition: String,
    gres: Option<String>,
    constraint: Option<String>,
    own_constraint: bool,
    cpus: u32,
    mem_gb: u32,
    time: String,
    modules: Vec<String>,
    interpreter_module: Option<String>,
    scratch_template: Vec<String>,
}

#[derive(Debug, Deserialize)]
struct JobBinding {
    name: String,
    kind: String,
    file_name: Option<String>,
}

/// A capsule's job and experiment block, and the capsule's id; refused, with what to do,
/// when the app cannot write that job again.
fn capsule_job(card: &Value) -> Result<(Job, Block, String), String> {
    if card.get("schema_version").and_then(Value::as_u64) != Some(2) {
        return Err(
            "This file is not a capsule (repro card version 2), and only a capsule records \
             the job of a run. Export one with coperceive repro export --capsule."
                .to_string(),
        );
    }
    let job = match card.get("job") {
        None | Some(Value::Null) => return Err(NO_JOB.to_string()),
        Some(job) => job.clone(),
    };
    let job: Job = serde_json::from_value(job).map_err(|error| {
        format!(
            "The capsule's job block is not one this app reads ({error}). Check the file with \
             coperceive repro check."
        )
    })?;
    if job.kind != "model-run" || !matches!(job.renderer.name.as_str(), "cli" | "app") {
        return Err(format!(
            "The capsule's job is a {} job written by the {} renderer; the app runs again only \
             a job that coperceive model run --slurm, experiment plan or the app itself wrote. \
             Run it again on the cluster with coperceive repro rerun.",
            job.kind, job.renderer.name
        ));
    }
    let (experiment, _) = from_capsule(card)?;
    let block: Block = serde_json::from_value(experiment).map_err(|error| {
        format!(
            "The capsule's experiment block is not one this app reads ({error}). Check the \
             file with coperceive repro check."
        )
    })?;
    refuse_job_flags(&job)?;
    for row in &job.options {
        if let OptionValue::Binding { binding } = &row.value {
            if *binding != format!("option-{}", row.name) {
                return Err(format!(
                    "The capsule's option {} names the path {binding}, not option-{}, which \
                     this app does not read. Run it again on the cluster with coperceive \
                     repro rerun.",
                    row.name, row.name
                ));
            }
        }
    }
    let id = card.get("id").and_then(Value::as_str).unwrap_or("");
    Ok((job, block, id.to_string()))
}

/// `text` for the capsule `card`: `coperceive repro rerun` does not take a job the app wrote
/// (ADR 0021: the two scripts differ on listed lines), so a message about such a job says what
/// to do in the app instead of naming that command.
fn app_words(card: &Value, text: String) -> String {
    if card["job"]["renderer"]["name"] != "app" {
        return text;
    }
    [
        (
            " Run it again on the cluster with coperceive repro rerun and the same paths instead.",
            " Turn it on in Settings (General, Experiment builder), then open the capsule again.",
        ),
        (", or run it again on the cluster with coperceive repro rerun.", "."),
        (
            "; run it again on the cluster with coperceive repro rerun, which asks for the \
             recorded one.",
            ". Set the recorded one there, or plan a new run in New evaluation.",
        ),
        (
            " Run it again on the cluster with coperceive repro rerun.",
            " The app never writes such a job: export the capsule again instead of editing it.",
        ),
        ("; coperceive repro rerun on the cluster checks or notes it", ""),
        ("; coperceive repro rerun on the cluster compares them", ""),
    ]
    .iter()
    .fold(text, |text, (cli, app)| text.replace(cli, app))
}

/// Whether `script`, under the plan id `plan_id`, is the script `job` records but for that id.
/// None for a job the command line wrote: the app's script of it is always another one.
fn script_note(job: &Job, script: &str, plan_id: &str) -> Option<String> {
    if job.renderer.name != "app" {
        return None;
    }
    let digest = sha256_hex(script.replace(plan_id, &job.run_id).as_bytes());
    Some(match job.script_sha256.as_deref() {
        Some(recorded) if recorded == digest => {
            "The script is the recorded one but for the plan id (script_sha256 agrees).".to_string()
        }
        Some(_) => "The script is not the recorded one, also apart from the plan id (script_sha256 \
                    differs). The reason is another path, another setting of the server profile, or \
                    another version of the app. Read the script before you submit it."
            .to_string(),
        None => "The capsule records no script_sha256, so the script cannot be compared with the \
                 recorded one."
            .to_string(),
    })
}

/// A flag of `coperceive model run` that a job the app writes never passes.
fn refuse_job_flags(job: &Job) -> Result<(), String> {
    let flags = &job.flags;
    let planned = [
        (job.agents.is_some(), "--agents"),
        (job.source.is_some(), "--source"),
        (flags.force, "--force"),
        (!flags.cache, "--no-cache"),
        (flags.hash_inputs, "--hash-inputs"),
        (!flags.auto_dependencies, "--no-auto-dependencies"),
        (flags.frame_timeout_s.is_some(), "--frame-timeout"),
        (flags.run_timeout_s.is_some(), "--run-timeout"),
    ];
    match planned.iter().find(|(set, _)| *set) {
        Some((_, flag)) => Err(format!(
            "The capsule's job was planned with {flag}, which a job the app writes never \
             passes, so the app cannot write the same job. Run it again on the cluster with \
             coperceive repro rerun."
        )),
        None => Ok(()),
    }
}

/// What gives the path of a job's name in the app: the server profile (Some), you (None),
/// or nothing (refused, as the app's job cannot take it).
fn binding_source(name: &str) -> Result<Option<&'static str>, String> {
    if let Some((_, what)) = PROFILE_BINDINGS.iter().find(|(known, _)| *known == name) {
        return Ok(Some(*what));
    }
    let given = matches!(name, "scenes" | "raw" | "media-1" | "plugin_python")
        || name
            .strip_prefix("option-")
            .is_some_and(|key| !key.is_empty());
    if given {
        return Ok(None);
    }
    Err(format!(
        "The capsule's job names {name}, which a job the app writes cannot take (it takes the \
         scenes, raw and first media folders, the plugin's interpreter and model options that \
         name a path). Run it again on the cluster with coperceive repro rerun."
    ))
}

/// Each name of a capsule's job and where a rerun in the app takes its path from, without
/// asking the cluster anything; refused when the app cannot write that job again.
pub fn rerun_capsule(card: &Value) -> Result<RerunCapsule, String> {
    read_rerun_capsule(card).map_err(|error| app_words(card, error))
}

fn read_rerun_capsule(card: &Value) -> Result<RerunCapsule, String> {
    let (job, block, capsule_id) = capsule_job(card)?;
    let bindings = job
        .bindings
        .iter()
        .map(|binding| {
            Ok::<_, String>(RerunBinding {
                name: binding.name.clone(),
                kind: binding.kind.clone(),
                file_name: binding.file_name.clone(),
                from_profile: binding_source(&binding.name)?.map(str::to_string),
            })
        })
        .collect::<Result<Vec<_>, String>>()?;
    Ok(RerunCapsule {
        capsule_id,
        rerun_of: job.run_id,
        plugin: block.model.plugin,
        model: job.model.unwrap_or_default(),
        bindings,
    })
}

/// The plan request for a capsule's job on the built-in plugin `pipeline`, with the
/// cluster's evaluation presets, and the submit options that ask for the job's own time
/// limit, GPU request, CPUs and node features. Nothing is asked of the cluster here.
pub fn rerun_plan_request(
    profile_id: &str,
    pipeline: &PipelineEntry,
    presets: &[EvalPresetChoice],
    input: &RerunInput,
) -> Result<RerunPlan, String> {
    let (job, block, _) = capsule_job(&input.capsule)?;
    let paths = rerun_paths(&job, &input.bindings)?;
    let plugin = match (&pipeline.builtin, pipeline.source.as_str()) {
        (Some(plugin), "builtin") if plugin.name == block.model.plugin => plugin,
        _ => {
            return Err(format!(
                "The capsule's job runs a model of the plugin {}, but the chosen plugin is {}. \
                 Choose the installed plugin the capsule names.",
                block.model.plugin, pipeline.name
            ))
        }
    };
    let model = job.model.clone().unwrap_or_default();
    if !plugin.models.contains_key(&model) {
        let keys: Vec<&str> = plugin.models.keys().map(String::as_str).collect();
        return Err(format!(
            "The cluster's plugin {} has no model {model:?}, which the capsule's job runs; its \
             models are {}. Update the cluster's coperceive, or open a capsule of one of these \
             models.",
            plugin.name,
            keys.join(", ")
        ));
    }
    let text: Vec<String> = job
        .options
        .iter()
        .filter_map(|row| match &row.value {
            OptionValue::Text(value) => Some(format!("{}={value}", row.name)),
            OptionValue::Binding { .. } => None,
        })
        .collect();
    let extras = extras(&paths.options, &text)?;
    let mut values = BTreeMap::new();
    if !extras.is_empty() {
        values.insert("extras".to_string(), Value::from(extras));
    }
    let (eval_preset, config_checked, mut notes) = rerun_preset(&job.flags, &block.eval, presets)?;
    // The CLI writes --protocol on the run line only when the job was planned with one;
    // the app writes it for `legacy` always and for `default` only when asked to record it.
    let (protocol, record_protocol) = match job.flags.eval_protocol.as_deref() {
        None => (DEFAULT_EVAL_PROTOCOL, false),
        Some(DEFAULT_EVAL_PROTOCOL) => (DEFAULT_EVAL_PROTOCOL, true),
        Some(name) if EVAL_PROTOCOLS.contains(&name) => (name, false),
        Some(name) => {
            return Err(format!(
                "The capsule's job scores under the protocol {name:?}; coperceive knows {}. \
                 Run it again with the coperceive the job was planned with.",
                EVAL_PROTOCOLS.join(" and ")
            ))
        }
    };
    let perturb = match &job.perturbation {
        None => String::new(),
        Some(text) if canonical_fault_text(text) => text.clone(),
        Some(_) => {
            return Err(
                "The capsule's fault spec text (job.perturbation) is not the text coperceive \
                 writes for a fault spec. Export the capsule again with coperceive instead of \
                 editing it."
                    .to_string(),
            )
        }
    };
    let scene_ids = job.scene_ids.clone().unwrap_or_default();
    if job.scene_ids.as_ref().is_some_and(Vec::is_empty) {
        return Err(
            "The capsule's job selects an empty list of scenes, which no job runs. Export the \
             capsule again from its run with coperceive repro export --capsule."
                .to_string(),
        );
    }
    if scene_ids.iter().any(|id| id.contains(',')) {
        return Err(
            "The capsule's job selects a scene id with a ',', which model run cannot select. \
             Run it again on the cluster with coperceive repro rerun."
                .to_string(),
        );
    }
    notes.extend(
        unchecked_notes(&block, config_checked, false, "coperceive repro rerun")
            .into_iter()
            // The checkpoint's sha256 is held against the file the cluster hashes when the
            // plan is built (`rerun_plan_problems`).
            .filter(|note| !note.starts_with("checkpoint.sha256 ")),
    );
    if !block.config.overrides.is_empty() {
        // The capsule check holds the job's option to the experiment's overrides, so the
        // recorded text runs again as it is; only the checkpoint's own config is not read.
        notes.push(
            "config.overrides is not checked against the checkpoint's own config when the app \
             plans the run; the job passes the recorded config_overrides option again, and the \
             model's plugin checks it when the job loads the model"
                .to_string(),
        );
    }
    let repair = job.repair.as_ref().map(|repair| RepairChoice {
        name: repair.name.clone(),
        options: repair.given.iter().map(|row| format!("{}={}", row.name, row.value)).collect(),
    });
    notes.extend(repair.as_ref().map(repair_note));
    let request = RunPlanRequest {
        profile_id: profile_id.to_string(),
        pipeline: pipeline.spec.clone(),
        pipeline_source: pipeline.source.clone(),
        registration_path: pipeline.registration_path.clone(),
        plugin_manifest: pipeline.plugin_manifest.clone(),
        values,
        checkpoint: paths.options.get("checkpoint").cloned().unwrap_or_default(),
        split: paths.scenes,
        model,
        raw_root: paths.raw,
        media_root: paths.media,
        ckpt_root: paths.options.get("ckpt_root").cloned().unwrap_or_default(),
        eval_protocol: protocol.to_string(),
        eval_preset,
        plugin_python: paths.plugin_python,
        environment_override: None,
        evaluate: job.flags.evaluate,
        scene_ids,
        perturb,
        repair,
        record_protocol,
        capture_features: job.flags.capture.is_some(),
        capture_max_bytes: job.flags.capture.as_ref().and_then(|capture| capture.max_bytes),
        // `model run` keeps its options in the order given, so the job's order is kept.
        option_order: job.options.iter().map(|row| row.name.clone()).collect(),
        code: None,
        no_recorded_python: true,
        checked_code: None,
    };
    let slurm = &job.slurm;
    let options = SubmitOptions {
        walltime: slurm.time.clone(),
        cpus_per_task: Some(slurm.cpus),
        account: None,
        qos: None,
        // The job's GPU request as recorded, also when it was the manifest's: the scheduler
        // is asked for what the job asked for ("" is a job without a GPU).
        gres: Some(slurm.gres.clone().unwrap_or_default()),
        constraint: slurm.constraint.clone().filter(|_| slurm.own_constraint),
    };
    Ok(RerunPlan {
        request,
        options,
        notes,
    })
}

/// The paths of a rerun: one for each name of the job that the profile does not give,
/// exactly those, each given; a missing one is refused and listed, never guessed.
fn rerun_paths(job: &Job, given: &BTreeMap<String, String>) -> Result<Paths, String> {
    let mut wanted: Vec<&JobBinding> = Vec::new();
    for binding in &job.bindings {
        if binding_source(&binding.name)?.is_none() {
            wanted.push(binding);
        }
    }
    let names: Vec<&str> = wanted.iter().map(|binding| binding.name.as_str()).collect();
    if let Some(extra) = given.keys().find(|name| !names.contains(&name.as_str())) {
        return Err(format!(
            "{extra} is not a name of the capsule's job that takes a path from you; those \
             are {}.",
            names.join(", ")
        ));
    }
    let missing: Vec<String> = wanted
        .iter()
        .filter(
            |binding| !matches!(given.get(&binding.name), Some(path) if !path.trim().is_empty()),
        )
        .map(|binding| match &binding.file_name {
            Some(file) => format!("{} (named {file} when the job was planned)", binding.name),
            None => binding.name.clone(),
        })
        .collect();
    if !missing.is_empty() {
        return Err(format!(
            "A rerun needs a path on the cluster for every name the capsule's job records, and \
             never guesses one. Give a path for: {}.",
            missing.join("; ")
        ));
    }
    Paths::of(given)
}

/// The evaluation preset of the job's scoring step, whether its config hash was held
/// against the cluster's list, and a note when the capsule does not record the preset's
/// hash. A job and an experiment that name different presets are refused.
fn rerun_preset(
    flags: &Flags,
    eval: &Eval,
    presets: &[EvalPresetChoice],
) -> Result<(String, bool, Vec<String>), String> {
    match (flags.eval_preset.as_deref(), &eval.preset) {
        (None, None) => Ok((String::new(), false, Vec::new())),
        (Some(id), Some(named)) if named.id == id => {
            let (id, checked) = checked_preset(eval, presets)?;
            Ok((id, checked, Vec::new()))
        }
        (Some(id), None) => {
            if !presets.iter().any(|choice| choice.id == id) {
                return Err(format!(
                    "The capsule's job scores with the evaluation preset {id}, which the \
                     cluster's coperceive does not list. Update the cluster's coperceive."
                ));
            }
            Ok((
                id.to_string(),
                false,
                vec![format!(
                    "eval.preset is not recorded, so the rules of preset {id} are not checked \
                     when the app plans the run; coperceive repro rerun on the cluster compares \
                     them"
                )],
            ))
        }
        (job, named) => Err(format!(
            "The capsule's job scores with the evaluation preset {}, but its experiment names \
             {}. Export the capsule again with coperceive instead of editing it.",
            job.unwrap_or("none"),
            named.as_ref().map_or("none", |preset| preset.id.as_str())
        )),
    }
}

/// Whether `text` is a fault spec as coperceive writes it, for a text that comes with no
/// `fault` object to hold it against ([`fault_matches`]): the canonical layout and, for
/// version 2, the format's own header around its agents. The CLI reads it again.
pub fn is_fault_text(text: &str) -> bool {
    canonical_fault_text(text)
        && (!text.starts_with('{')
            || serde_json::from_str::<Value>(text).is_ok_and(|fault| {
                fault["format"] == "coperceive-fault-spec"
                    && fault["format_version"] == 2
                    && fault["seed"].is_u64()
                    && fault["agents"].is_object()
            }))
}

/// Whether `text` is laid out as coperceive writes a `--perturb` text: version 2 JSON or
/// the version 1 pairs (as [`fault_matches`] reads them). The text is passed on unchanged.
pub(crate) fn canonical_fault_text(text: &str) -> bool {
    if text.starts_with('{') {
        canonical_json_layout(text) && serde_json::from_str::<Value>(text).is_ok()
    } else {
        canonical_pairs(text).is_some()
    }
}

/// A repair in words, as the exporter names one (`_repair_text`, coperceive/repro/capsule_export.py).
fn repair_text(repair: &RepairRecord) -> String {
    let options: Vec<String> =
        repair.options.iter().map(|(name, value)| format!("{name}={value}")).collect();
    let options = if options.is_empty() { "no options".to_string() } else { options.join(", ") };
    format!("the repair {} version {} ({options})", repair.name, repair.version)
}

/// What the plan and its script must keep of the capsule's job, once the app has built the
/// plan and rendered the script: the checkpoint the cluster hashed is the one the capsule
/// records, the repair method is the one the run used, and the script asks the scheduler for
/// what the job asked for, with the same modules and the profile's scratch folder the job used.
/// One sentence for each difference.
pub fn rerun_plan_problems(
    card: &Value,
    profile: &ServerProfile,
    plan: &RunPlan,
    script: &str,
) -> Vec<String> {
    let Ok((job, block, _)) = capsule_job(card) else {
        return vec![
            "The capsule's job can no longer be read. Open the capsule again; check it with \
             coperceive repro check."
                .to_string(),
        ];
    };
    let mut problems = Vec::new();
    if let (Some(wanted), false) = (&block.checkpoint.sha256, plan.checkpoint.path.is_empty()) {
        let found = plan.checkpoint.sha256.as_deref().unwrap_or("unknown");
        if found != wanted.as_str() {
            problems.push(format!(
                "The checkpoint at {} has sha256 {found}, but the capsule's run loaded one of \
                 sha256 {wanted}. Bind option-checkpoint to the file the run loaded.",
                plan.checkpoint.path
            ));
        }
    }
    if let Some(wanted) = job.repair.as_ref().map(JobRepair::record) {
        let found = plan.job_facts.as_ref().and_then(|facts| facts.repair.as_ref());
        if found != Some(&wanted) {
            problems.push(format!(
                "The capsule's run used {}, and the cluster's coperceive {}. Install there the \
                 version of the method's package that the run used, or run it again on the \
                 cluster with coperceive repro rerun.",
                repair_text(&wanted),
                found.map_or("does not say what it has".to_string(), |found| {
                    format!("has {}", repair_text(found))
                })
            ));
        }
    }
    let slurm = &job.slurm;
    let header: BTreeMap<&str, &str> = script
        .lines()
        .filter_map(|line| line.strip_prefix("#SBATCH --")?.split_once('='))
        .collect();
    let memory = format!("{}G", slurm.mem_gb);
    let cpus = slurm.cpus.to_string();
    let constraint = slurm
        .constraint
        .as_ref()
        .map(|value| format!("\"{value}\""));
    let wanted: [(&str, Option<&str>); 6] = [
        ("partition", Some(slurm.partition.as_str())),
        ("gres", slurm.gres.as_deref()),
        ("cpus-per-task", Some(cpus.as_str())),
        ("mem", Some(memory.as_str())),
        ("time", Some(slurm.time.as_str())),
        ("constraint", constraint.as_deref()),
    ];
    for (key, want) in wanted {
        let found = header.get(key).copied();
        if found == want {
            continue;
        }
        let shown = |value: Option<&str>| {
            value.map_or(format!("no --{key}"), |value| format!("--{key}={value}"))
        };
        let remedy = if key == "partition" {
            format!(
                "Set the server profile's partition to {}, or run it again on the cluster with \
                 coperceive repro rerun.",
                slurm.partition
            )
        } else {
            "The server profile or the cluster's model list gives another value; run it again \
             on the cluster with coperceive repro rerun, which asks for the recorded one."
                .to_string()
        };
        problems.push(format!(
            "The capsule's job asked the scheduler for {}, and the app's job would ask for {}. \
             {remedy}",
            shown(want),
            shown(found)
        ));
    }
    // `model run` keeps its options in the order given: the run line must pass the job's
    // options in the job's order, as the CLI's rerun does.
    let given: Vec<&str> = plan
        .argv
        .windows(2)
        .filter(|pair| pair[0] == "--option")
        .map(|pair| {
            pair[1]
                .split_once('=')
                .map_or(pair[1].as_str(), |(name, _)| name)
        })
        .collect();
    let named: Vec<&str> = job.options.iter().map(|row| row.name.as_str()).collect();
    if given != named {
        let words = |names: &[&str]| {
            if names.is_empty() {
                "none".to_string()
            } else {
                names.join(", ")
            }
        };
        problems.push(format!(
            "The capsule's job passed the model options {} in this order, and the app's job \
             would pass {}. Run it again on the cluster with coperceive repro rerun.",
            words(&named),
            words(&given)
        ));
    }
    let loaded: std::collections::BTreeSet<&str> = script
        .lines()
        .filter_map(|line| line.strip_prefix("module load "))
        .flat_map(str::split_whitespace)
        .collect();
    let recorded: std::collections::BTreeSet<&str> = slurm
        .modules
        .iter()
        .chain(&slurm.interpreter_module)
        .map(String::as_str)
        .collect();
    if loaded != recorded {
        let list = |set: &std::collections::BTreeSet<&str>| {
            if set.is_empty() {
                "none".to_string()
            } else {
                set.iter().copied().collect::<Vec<_>>().join(", ")
            }
        };
        problems.push(format!(
            "The capsule's job loaded the modules {}, and the app's job would load {}. Make the \
             server profile's modules the job's, or run it again on the cluster with \
             coperceive repro rerun.",
            list(&recorded),
            list(&loaded)
        ));
    }
    let scratch = format!("/{}", slurm.scratch_template.join("/"));
    if profile.scratch_template.trim_end_matches('/') != scratch {
        problems.push(format!(
            "The capsule's job used the scratch folder {scratch}, and the server profile's is \
             {}. Set the profile's scratch folder to {scratch}, or run it again on the cluster \
             with coperceive repro rerun.",
            profile.scratch_template
        ));
    }
    problems
}

/// Plans a capsule's job again from the app with `bindings` (the paths the user gave):
/// the cluster's plugin and, when the job scores with one, its evaluation presets are read
/// (read only), the plan is built, checked against the capsule (`rerun_plan_problems`),
/// saved under a new plan id and rendered. Nothing is submitted: the script goes into the
/// confirmation dialog, then through `submit_saved_plan` with the returned options.
pub fn plan_capsule_rerun(
    runner: &dyn RemoteRunner,
    entry: &ServerEntry,
    card: &Value,
    bindings: &BTreeMap<String, String>,
    builder_on: bool,
) -> Result<CapsuleRerun, String> {
    plan_job_again(runner, entry, card, bindings, builder_on)
        .map_err(|error| app_words(card, error))
}

fn plan_job_again(
    runner: &dyn RemoteRunner,
    entry: &ServerEntry,
    card: &Value,
    bindings: &BTreeMap<String, String>,
    builder_on: bool,
) -> Result<CapsuleRerun, String> {
    let (job, block, capsule_id) = capsule_job(card)?;
    let profile = &entry.profile;
    let pipeline = list_builtin_pipelines(runner, profile)
        .into_iter()
        .find(|item| item.source == "builtin" && item.name == block.model.plugin)
        .ok_or_else(|| {
            format!(
                "The cluster lists no installed model plugin {:?}, which the capsule's job \
                 runs. Install it on the cluster, or choose another server profile.",
                block.model.plugin
            )
        })?;
    let presets = if job.flags.eval_preset.is_some() || block.eval.preset.is_some() {
        read_eval_presets(runner, profile)?.presets
    } else {
        Vec::new()
    };
    let input = RerunInput {
        capsule: card.clone(),
        bindings: bindings.clone(),
    };
    let rerun = rerun_plan_request(&entry.id, &pipeline, &presets, &input)?;
    experiment_fields_allowed(&rerun.request, builder_on)
        .map_err(|_| RERUN_BUILDER_OFF.to_string())?;
    let built = build_run_plan(runner, entry, &rerun.request)?;
    if let Some(failed) = built.checks.iter().find(|check| !check.ok) {
        return Err(format!(
            "The plan's check \"{}\" failed: {}. Nothing was saved or submitted.",
            failed.label,
            failed.detail.trim_end_matches('.')
        ));
    }
    let refused = |plan: &RunPlan, script: &str| {
        let problems = rerun_plan_problems(card, profile, plan, script);
        if problems.is_empty() {
            Ok(())
        } else {
            Err(format!("{} Nothing was submitted.", problems.join(" ")))
        }
    };
    let first = render_run_script(profile, &built, &rerun.options)?;
    refused(&built, &first.script)?;
    let saved = save_run_plan(runner, entry, &built, &rerun.request)?;
    let loaded = load_saved_plan(runner, profile, &saved.id)?;
    let preview = render_run_script(profile, &loaded, &rerun.options)?;
    refused(&loaded, &preview.script)?;
    Ok(CapsuleRerun {
        capsule_id,
        script_note: script_note(&job, &preview.script, &loaded.id),
        rerun_of: job.run_id,
        plan_id: loaded.id,
        options: rerun.options,
        preview,
        notes: rerun.notes.into_iter().map(|note| app_words(card, note)).collect(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::hpc::{EnvironmentSetup, PipelineSpec};
    use crate::run_plan::BuiltinPlugin;
    use serde_json::json;

    const PRESET_SHA: &str = "fbba943623807aaf9649fbc96efe97eb1a871973fbfb5f66dcf85dbc8fb57dac";
    const CONFIG_SHA: &str = "18da13b42a31572f82eb9597c8b99e6888d909d5805b70a563e654bd95886302";
    // An agent id with quotes, `$`, a backtick, a leading `-` and non-ASCII, and the text
    // coperceive writes for a version 2 spec that faults it (ASCII escapes, sorted keys).
    const AGENT: &str = "-rsu 'a' \"b\" $HOME `id` \u{e9}";
    const FAULT_TEXT: &str = "{\"agents\":{\"-rsu 'a' \\\"b\\\" $HOME `id` \\u00e9\":\
                              {\"pose_offset_x\":0.5,\"pose_offset_yaw\":10.0}},\
                              \"format\":\"coperceive-fault-spec\",\"format_version\":2,\"seed\":7}";

    /// The OpenCOOD plugin as the cluster lists it (the parity fixture's listing).
    fn opencood() -> PipelineEntry {
        let listing: Value = serde_json::from_str(include_str!(
            "../../tests/fixtures/plan_parity/model_list_no_raw.json"
        ))
        .unwrap();
        let plugin: BuiltinPlugin = serde_json::from_value(listing["plugins"][0].clone()).unwrap();
        PipelineEntry {
            id: "opencood".to_string(),
            name: "opencood".to_string(),
            description: String::new(),
            source: "builtin".to_string(),
            spec: PipelineSpec {
                name: "opencood".to_string(),
                script: plugin.manifest.clone().unwrap(),
                interpreter: vec!["coperceive".to_string()],
                environment: EnvironmentSetup::default(),
                arguments: Vec::new(),
                output_contract: "coperceive-pipeline-1".to_string(),
                description: String::new(),
            },
            registration_path: None,
            plugin_manifest: plugin.manifest.clone(),
            builtin: Some(plugin),
        }
    }

    fn presets() -> Vec<EvalPresetChoice> {
        vec![EvalPresetChoice {
            id: "coperceive-default-v1".to_string(),
            title: "Coperceive default".to_string(),
            summary: String::new(),
            sha256: PRESET_SHA.to_string(),
            approximates: None,
            ranking_scope: "per_frame".to_string(),
            gt_scope: "connected_union".to_string(),
            config_sha256: Some(CONFIG_SHA.to_string()),
        }]
    }

    /// A version 2 fault spec as a run records it (every key, nulls included) that offsets
    /// the pose of [`AGENT`]; [`FAULT_TEXT`] is its canonical text.
    fn fault_v2() -> Value {
        let mut agents = serde_json::Map::new();
        agents.insert(
            AGENT.to_string(),
            json!({"pose_offset_x": 0.5, "pose_offset_yaw": 10.0}),
        );
        json!({
            "format": "coperceive-fault-spec", "format_version": 2, "seed": 7,
            "latency_frames": null, "latency_ms": null, "packet_loss": null,
            "pose_noise_xy": null, "pose_noise_yaw": null, "max_agents": null,
            "agent_dropout": null, "agents": Value::Object(agents)
        })
    }

    /// The experiment of the A3d verification in shape: two scenes of a folder, the
    /// registered V2XSet CoBEVT checkpoint, no preset, no fault.
    fn experiment() -> Value {
        json!({
            "dataset": {"id": null, "version": null, "manifest_sha256": null, "adapter": null},
            "split": {"name": "test", "scene_count": 2, "scene_ids": ["scene-b", "scene-a"],
                      "scene_ids_sha256": null, "listing_sha256": null},
            "model": {"plugin": "opencood", "plugin_version": null, "key": "cobevt-lidar-v2xset",
                      "manifest_sha256": null, "code": null},
            "checkpoint": {"file_name": "cobevt.zip", "sha256": null, "md5": null,
                           "size_bytes": 11},
            "config": {"base_sha256": null, "overrides": []},
            "eval": {"preset": null, "protocol": null, "config_sha256": null},
            "fault": null,
            "seeds": {"fault": null, "model": null}
        })
    }

    fn input(experiment: Value) -> ExperimentInput {
        let bindings = [
            ("scenes", "/data/v2xset/scenes"),
            ("option-checkpoint", "/data/v2xset/checkpoints/cobevt.zip"),
            ("plugin_python", "/opt/envs/opencood/bin/python"),
        ];
        ExperimentInput {
            experiment,
            bindings: bindings
                .iter()
                .map(|(k, v)| (k.to_string(), v.to_string()))
                .collect(),
            options: vec!["trust_checkpoint_pickle=true".to_string()],
            gres: Some("gpu:typea:1".to_string()),
            constraint: Some("feata|featb".to_string()),
            ..ExperimentInput::default()
        }
    }

    fn plan(input: &ExperimentInput) -> Result<ExperimentPlan, String> {
        experiment_plan_request("profile-1", &opencood(), &presets(), input)
    }

    fn refusal(change: impl Fn(&mut ExperimentInput)) -> String {
        let mut changed = input(experiment());
        change(&mut changed);
        plan(&changed).expect_err("refused")
    }

    #[test]
    fn an_experiment_becomes_the_request_new_evaluation_sends_for_the_same_job() {
        let planned = plan(&input(experiment())).unwrap();
        let request = &planned.request;
        assert_eq!(request.profile_id, "profile-1");
        assert_eq!(request.pipeline_source, "builtin");
        assert_eq!(request.model, "cobevt-lidar-v2xset");
        assert_eq!(request.split, "/data/v2xset/scenes");
        assert_eq!(request.scene_ids, ["scene-b", "scene-a"]);
        assert_eq!(request.checkpoint, "/data/v2xset/checkpoints/cobevt.zip");
        assert_eq!(request.plugin_python, "/opt/envs/opencood/bin/python");
        assert_eq!(
            request.values["extras"],
            json!(["trust_checkpoint_pickle=true"])
        );
        assert!(request.evaluate, "an experiment's job is always scored");
        assert_eq!(
            (request.eval_protocol.as_str(), request.record_protocol),
            ("default", false)
        );
        assert_eq!(
            (request.eval_preset.as_str(), request.perturb.as_str()),
            ("", "")
        );
        assert_eq!(
            (request.raw_root.as_str(), request.media_root.as_str()),
            ("", "")
        );
        assert_eq!(request.ckpt_root, "");
        assert_eq!(planned.gres.as_deref(), Some("gpu:typea:1"));
        assert_eq!(planned.constraint.as_deref(), Some("feata|featb"));
        assert_eq!(planned.notes.len(), 1, "{:?}", planned.notes);
        assert!(planned.notes[0].starts_with("checkpoint.size_bytes is not checked"));
    }

    #[test]
    fn a_preset_and_a_named_protocol_reach_the_request() {
        let mut block = experiment();
        block["eval"] = json!({"preset": {"id": "coperceive-default-v1", "sha256": PRESET_SHA},
                               "protocol": "default", "config_sha256": null});
        let request = plan(&input(block.clone())).unwrap().request;
        assert_eq!(request.eval_preset, "coperceive-default-v1");
        assert_eq!(
            (request.eval_protocol.as_str(), request.record_protocol),
            ("default", true)
        );
        block["eval"]["protocol"] = json!("legacy");
        let request = plan(&input(block)).unwrap().request;
        assert_eq!(
            (request.eval_protocol.as_str(), request.record_protocol),
            ("legacy", true)
        );
    }

    #[test]
    fn a_preset_the_cluster_does_not_list_or_lists_with_another_hash_is_refused() {
        let mut block = experiment();
        block["eval"]["preset"] = json!({"id": "other-v1", "sha256": PRESET_SHA});
        let error = plan(&input(block.clone())).unwrap_err();
        assert!(
            error.contains("other-v1, which the cluster's coperceive does not list"),
            "{error}"
        );
        block["eval"]["preset"] = json!({"id": "coperceive-default-v1", "sha256": "0".repeat(64)});
        let error = plan(&input(block)).unwrap_err();
        assert!(
            error.contains(&format!(
                "the cluster's coperceive-default-v1 has sha256 {PRESET_SHA}"
            )),
            "{error}"
        );
    }

    #[test]
    fn the_recorded_fault_text_is_passed_unchanged_when_it_says_what_the_fault_says() {
        let mut block = experiment();
        block["fault"] = fault_v2();
        block["seeds"]["fault"] = json!(7);
        let mut given = input(block.clone());
        given.perturbation = Some(FAULT_TEXT.to_string());
        assert_eq!(plan(&given).unwrap().request.perturb, FAULT_TEXT);
        // Another value, another agent, a text that is not the canonical one (a space, keys
        // out of order, a key written twice), or no text at all is refused, never rewritten.
        for text in [
            FAULT_TEXT.replace("0.5", "0.4"),
            FAULT_TEXT.replace("-rsu", "rsu"),
            FAULT_TEXT.replace(",\"seed\"", ", \"seed\""),
            FAULT_TEXT.replace(
                "\"pose_offset_x\":0.5,\"pose_offset_yaw\":10.0",
                "\"pose_offset_yaw\":10.0,\"pose_offset_x\":0.5",
            ),
            FAULT_TEXT.replace("\"seed\":7}", "\"seed\":7,\"seed\":7}"),
        ] {
            given.perturbation = Some(text);
            assert!(plan(&given).unwrap_err().contains("does not say what"));
        }
        given.perturbation = None;
        assert!(plan(&given).unwrap_err().contains("job.perturbation"));
        // A seed that is not the fault spec's.
        block["seeds"]["fault"] = json!(8);
        let mut given = input(block);
        given.perturbation = Some(FAULT_TEXT.to_string());
        assert!(plan(&given)
            .unwrap_err()
            .contains("seeds.fault is 8, but the fault spec's seed is 7"));
    }

    /// coperceive writes a version 1 text in its key order, `seed` last and always, null
    /// fields left out; only that text is taken.
    #[test]
    fn version_1_text_is_read_as_its_pairs_in_coperceives_order() {
        let fault = json!({"seed": 0, "latency_frames": 2, "latency_ms": null, "packet_loss": null,
                           "pose_noise_xy": 0.2, "pose_noise_yaw": null, "max_agents": null,
                           "agent_dropout": null});
        assert!(fault_matches(
            &fault,
            "latency_frames=2,pose_noise_xy=0.2,seed=0"
        ));
        for text in [
            "seed=0,latency_frames=2,pose_noise_xy=0.2",
            "pose_noise_xy=0.2,latency_frames=2,seed=0",
            "latency_frames=2,pose_noise_xy=0.2",
            "latency_frames=2,latency_frames=2,pose_noise_xy=0.2,seed=0",
            "latency_frames=2,pose_noise_xy= 0.2,seed=0",
            "latency_frames=2,seed=0",
            "latency_frames=2,pose_noise_xy=0.3,seed=0",
            "latency_frames=2,pose_noise_xy=x,seed=0",
            "latency_frames=2,pose_noise_xy=inf,seed=0",
        ] {
            assert!(!fault_matches(&fault, text), "{text}");
        }
    }

    #[test]
    fn a_fault_text_without_a_fault_is_refused() {
        let error = refusal(|given| given.perturbation = Some("seed=0".to_string()));
        assert!(error.contains("no fault spec (fault is null)"), "{error}");
    }

    /// A training is refused, from an experiment or a capsule, with the text of the refusal
    /// case that tests/test_experiment_train.py holds `coperceive experiment plan` and
    /// `submit` to.
    #[test]
    fn an_experiment_that_trains_is_refused_in_the_clis_words() {
        let cases: Value = serde_json::from_str(include_str!(
            "../../tests/fixtures/plan_parity/train_cases.json"
        ))
        .unwrap();
        let refusals = cases["refusals"]
            .as_array()
            .expect("train_cases.json: refusals");
        assert_eq!(refusals.len(), 1);
        assert_eq!(refusals[0]["refused"], json!(TRAINING_REFUSED));
        let train = refusals[0]["train"].clone();
        assert!(train.is_object());
        for value in [train.clone(), Value::Null] {
            assert_eq!(
                refusal(|g| g.experiment["train"] = value.clone()),
                TRAINING_REFUSED
            );
        }
        let mut block = experiment();
        block["train"] = train;
        let given = ExperimentInput {
            capsule: Some(json!({"experiment": block})),
            ..input(Value::Null)
        };
        assert_eq!(plan(&given).unwrap_err(), TRAINING_REFUSED);
    }

    #[test]
    fn what_an_app_plan_cannot_honour_is_refused_with_what_to_do() {
        type Change = fn(&mut ExperimentInput);
        let cases: [(&str, Change); 12] = [
            ("does not say what", |g| {
                g.experiment["config"]["overrides"] = json!([{"path": ["a"]}])
            }),
            ("eval.config_sha256", |g| {
                g.experiment["eval"]["config_sha256"] = json!("ab")
            }),
            ("empty list", |g| {
                g.experiment["split"]["scene_ids"] = json!([])
            }),
            ("with a ','", |g| {
                g.experiment["split"]["scene_ids"] = json!(["a,b", "c"])
            }),
            ("has 3 scenes", |g| {
                g.experiment["split"]["scene_count"] = json!(3)
            }),
            ("eval.protocol is", |g| {
                g.experiment["eval"]["protocol"] = json!("other")
            }),
            ("has no model", |g| {
                g.experiment["model"]["key"] = json!("missing")
            }),
            ("plugin griffin", |g| {
                g.experiment["model"]["plugin"] = json!("griffin")
            }),
            ("the experiment names cobevt.zip", |g| {
                g.bindings.insert(
                    "option-checkpoint".to_string(),
                    "/data/other.zip".to_string(),
                );
            }),
            ("from the server profile", |g| {
                g.bindings
                    .insert("out".to_string(), "/data/out".to_string());
            }),
            ("not one an app plan takes", |g| {
                g.bindings
                    .insert("media-2".to_string(), "/data/media".to_string());
            }),
            ("given twice", |g| {
                g.options.push("trust_checkpoint_pickle=false".to_string())
            }),
        ];
        for (expected, change) in cases {
            let error = refusal(change);
            assert!(error.contains(expected), "{expected:?} not in {error:?}");
            assert!(error.ends_with('.'), "{error}");
        }
    }

    const OVERRIDES: &str = "[{\"path\":[\"post\",\"score\"],\"value\":1.0}]";

    /// An experiment with one override, and the check of it that passed.
    fn overridden() -> ExperimentInput {
        let mut given = input(experiment());
        given.experiment["config"]["overrides"] = json!([{"path": ["post", "score"], "value": 1}]);
        given.config_overrides = Some(OVERRIDES.to_string());
        check(&mut given, None);
        given
    }

    fn check(given: &mut ExperimentInput, base: Option<&str>) {
        let manifest = opencood().plugin_manifest.unwrap();
        given.overrides_check = Some(crate::overrides_check::tests::passed(
            given, &manifest, base,
        ));
    }

    #[test]
    fn overrides_reach_the_request_last_and_only_with_a_passed_check_of_this_run() {
        let planned = plan(&overridden()).unwrap();
        assert_eq!(
            planned.request.values["extras"],
            json!([
                "trust_checkpoint_pickle=true",
                format!("config_overrides={OVERRIDES}")
            ])
        );
        assert_eq!(planned.overrides_check, overridden().overrides_check);
        assert_eq!(plan(&input(experiment())).unwrap().overrides_check, None);

        let changes: [fn(&mut ExperimentInput); 5] = [
            |g| g.overrides_check = None,
            |g| g.config_overrides = Some(OVERRIDES.replace("1.0", "1")),
            |g| {
                g.experiment["checkpoint"]["file_name"] = Value::Null;
                g.bindings
                    .insert("option-checkpoint".to_string(), "/data/b.zip".to_string());
            },
            |g| g.options.clear(),
            |g| g.experiment["model"]["key"] = json!("fcooper-lidar-opv2v"),
        ];
        for (at, change) in changes.iter().enumerate() {
            let mut changed = overridden();
            change(&mut changed);
            let error = plan(&changed).expect_err("stale");
            assert!(
                error.contains("Check the overrides on the cluster"),
                "{at}: {error}"
            );
        }
    }

    /// A run with overrides and a repair keeps both, each where a run with only one has it,
    /// and the check of its overrides is the one of the run without the repair.
    #[test]
    fn overrides_and_a_repair_together_reach_the_request_unchanged() {
        let alone = plan(&overridden()).unwrap();
        let mut both = overridden();
        let repair = RepairChoice {
            name: "echo-test".to_string(),
            options: vec!["a=x y".to_string()],
        };
        both.repair = Some(repair.clone());
        let planned = plan(&both).unwrap();
        assert_eq!(planned.request.values, alone.request.values);
        assert_eq!(planned.request.repair, Some(repair.clone()));
        assert_eq!(planned.overrides_check, alone.overrides_check);
        assert!(planned.overrides_check.is_some());
        let mut notes = alone.notes;
        notes.push(repair_note(&repair));
        assert_eq!(planned.notes, notes);

        both.overrides_check = None;
        let error = plan(&both).expect_err("not checked");
        assert!(
            error.contains("Check the overrides on the cluster"),
            "{error}"
        );
    }

    /// The check arrives from the app's own state: a page that sends one has none.
    #[test]
    fn a_check_the_page_sends_is_ignored() {
        let sent = json!({"config_overrides": OVERRIDES,
                          "overrides_check": {"args": [], "answer": "{}", "base_sha256": null}});
        let read: ExperimentInput = serde_json::from_value(sent).unwrap();
        assert_eq!(read.config_overrides.as_deref(), Some(OVERRIDES));
        assert_eq!(read.overrides_check, None);
    }

    #[test]
    fn the_text_must_say_what_the_experiment_says_and_comes_from_nowhere_else() {
        for text in [
            "",
            "[",
            "[{\"path\":[\"post\",\"score\"],\"value\":1.1}]",
            "[]",
        ] {
            let mut given = overridden();
            given.config_overrides = Some(text.to_string());
            assert!(
                plan(&given).unwrap_err().contains("does not say what"),
                "{text}"
            );
        }
        let error = refusal(|g| g.options.push("config_overrides=[]".to_string()));
        assert!(
            error.contains("comes from the experiment file's config.overrides"),
            "{error}"
        );
        let error = refusal(|g| {
            let name = "option-config_overrides".to_string();
            g.bindings.insert(name, "/data/x".to_string());
        });
        assert!(
            error.contains("comes from the experiment file's config.overrides"),
            "{error}"
        );
        // The page's numbers: another spelling of the same value.
        for (text, page) in [
            ("1e-05", "0.00001"),
            ("1e+20", "100000000000000000000"),
            ("-0.0", "0"),
            ("9007199254740993", "9007199254740992"),
        ] {
            let rows: Vec<Value> = serde_json::from_str(&format!("[{page}]")).unwrap();
            assert!(same_overrides(&format!("[{text}]"), &rows), "{text}");
        }
        assert!(!same_overrides("[1]", &[json!(true)]));
        assert!(!same_overrides("[]", &[]), "no overrides is no text");
        assert!(!same_overrides("[0.3]", &[json!(0.30001)]));
    }

    /// An experiment that runs registered code and overrides its config, with the check passed
    /// while the interpreter `recorded` (empty: none) stood beside the clone.
    fn own_code_overridden(recorded: &str) -> ExperimentInput {
        use crate::overrides_check::tests::{own_code, passed};
        let mut given = overridden();
        given.bindings.remove("plugin_python");
        own_code(&mut given, recorded);
        let manifest = opencood().plugin_manifest.unwrap();
        given.overrides_check = Some(passed(&given, &manifest, None));
        given
    }

    /// Both reach the request: the code as its choice, which the plan writes before the other
    /// options, and the overrides last. The request holds the plan to what was checked.
    #[test]
    fn registered_code_and_overrides_together_reach_the_request() {
        for recorded in ["/opt/envs/own/bin/python", ""] {
            let given = own_code_overridden(recorded);
            let planned = plan(&given).unwrap();
            assert_eq!(planned.request.code, given.code);
            assert_eq!(planned.request.plugin_python, "", "the plan reads the record");
            assert_eq!(
                planned.request.values["extras"],
                json!([
                    "trust_checkpoint_pickle=true",
                    format!("config_overrides={OVERRIDES}")
                ])
            );
            let folder = given.code_run.as_ref().unwrap().code.folder.clone();
            assert_eq!(
                planned.request.checked_code,
                Some(CheckedCode {
                    folder,
                    plugin_python: recorded.to_string()
                })
            );
            assert!(planned.overrides_check.is_some());
            assert!(!planned
                .notes
                .iter()
                .any(|note| note.starts_with("model.code ")));
        }
        // Without overrides nothing was checked, so nothing is held.
        let mut plain = own_code_overridden("");
        plain.experiment["config"]["overrides"] = json!([]);
        plain.config_overrides = None;
        assert_eq!(plan(&plain).unwrap().request.checked_code, None);
    }

    /// The config an opened experiment file names is held against a run of registered code as
    /// against the plugin's own: with overrides and without, the check ran with the clone's
    /// words, and the plan is held to the code it ran with.
    #[test]
    fn a_named_config_is_held_against_the_check_of_registered_code() {
        let (ours, other) = ("ab".repeat(32), "cd".repeat(32));
        let recorded = "/opt/envs/own/bin/python";
        for overrides in [true, false] {
            let mut given = own_code_overridden(recorded);
            given.experiment["config"]["base_sha256"] = json!(ours);
            if !overrides {
                given.experiment["config"]["overrides"] = json!([]);
                given.config_overrides = None;
            }
            given.overrides_check = None;
            let error = plan(&given).unwrap_err();
            assert!(
                error.contains("Check the overrides on the cluster"),
                "{error}"
            );
            check(&mut given, Some(&ours));
            let held = plan(&given).unwrap().request.checked_code;
            assert_eq!(
                held.map(|code| code.plugin_python).as_deref(),
                Some(recorded)
            );
            check(&mut given, Some(&other));
            let error = plan(&given).unwrap_err();
            assert!(
                error.contains(&format!(
                    "has sha256 {other}, the experiment names config.base_sha256 {ours}"
                )),
                "{error}"
            );
        }
    }

    #[test]
    fn a_check_with_other_code_or_another_interpreter_lets_no_plan_through() {
        let recorded = "/opt/envs/own/bin/python";
        let changes: [fn(&mut ExperimentInput); 6] = [
            // The registered code as the experiment names it, too.
            |g| {
                g.code.as_mut().unwrap().package = "other_pkg".to_string();
                g.code_run.as_mut().unwrap().code.package = "other_pkg".to_string();
                g.experiment["model"]["code"]["package"] = json!("other_pkg");
            },
            |g| g.code_run.as_mut().unwrap().code.folder.push_str("-moved"),
            |g| g.code_run.as_mut().unwrap().code.build = true,
            |g| g.code_run.as_mut().unwrap().plugin_python = "/opt/envs/b/bin/python".into(),
            |g| g.code_run.as_mut().unwrap().plugin_python.clear(),
            // Not read on the server: nothing says what the job would run.
            |g| g.code_run = None,
        ];
        for (at, change) in changes.iter().enumerate() {
            let mut changed = own_code_overridden(recorded);
            change(&mut changed);
            let error = plan(&changed).expect_err("stale");
            assert!(error.contains("its registered code"), "{at}: {error}");
        }
        // A check of the plugin's own code is none of the registered code, nor the other way.
        let mut plain = own_code_overridden(recorded);
        (plain.code, plain.code_run) = (None, None);
        plain.experiment["model"]["code"] = Value::Null;
        let mut other = plain.clone();
        plan(&plain).expect_err("the check ran with the clone's options");
        check(&mut other, None);
        plan(&other).expect("the plugin's own code");
        let own = own_code_overridden(recorded);
        (other.code, other.code_run) = (own.code, own.code_run);
        other.experiment = own.experiment;
        plan(&other).expect_err("the check ran without them");
    }

    #[test]
    fn a_model_without_the_option_takes_no_overrides() {
        let mut without = opencood();
        for model in without.builtin.as_mut().unwrap().models.values_mut() {
            model.options.retain(|option| option != "config_overrides");
        }
        let error = experiment_plan_request("p", &without, &presets(), &overridden()).unwrap_err();
        assert!(error.contains("takes no config overrides"), "{error}");
        // A base_sha256 alone stays a note there, as the CLI notes it.
        let mut named = input(experiment());
        named.experiment["config"]["base_sha256"] = json!("ab".repeat(32));
        let planned = experiment_plan_request("p", &without, &presets(), &named).unwrap();
        assert!(planned
            .notes
            .iter()
            .any(|note| note.starts_with("config.base_sha256 is not")));
    }

    #[test]
    fn the_base_configs_sha256_is_held_against_the_check() {
        let (ours, other) = ("ab".repeat(32), "cd".repeat(32));
        let mut given = input(experiment());
        given.experiment["config"]["base_sha256"] = json!(ours);
        let error = plan(&given).unwrap_err();
        assert!(
            error.contains("Check the overrides on the cluster"),
            "{error}"
        );
        check(&mut given, Some(&ours));
        let planned = plan(&given).unwrap();
        assert!(
            !planned
                .notes
                .iter()
                .any(|note| note.contains("base_sha256")),
            "checked"
        );
        assert!(planned.overrides_check.is_some());
        check(&mut given, Some(&other));
        let error = plan(&given).unwrap_err();
        assert!(
            error.contains(&format!(
                "has sha256 {other}, the experiment names config.base_sha256 {ours}"
            )),
            "{error}"
        );
    }

    #[test]
    fn a_capsules_recorded_overrides_text_is_the_runs() {
        let mut given = overridden();
        let block = given.experiment.take();
        given.config_overrides = None;
        given.capsule = Some(json!({"experiment": block, "job": {"options": [
            {"name": "checkpoint", "value": {"binding": "option-checkpoint"}},
            {"name": "config_overrides", "value": OVERRIDES}]}}));
        let request = plan(&given).unwrap().request;
        assert_eq!(
            request.values["extras"][1],
            json!(format!("config_overrides={OVERRIDES}"))
        );
    }

    #[test]
    fn path_options_are_bindings_and_other_bindings_come_before_the_options() {
        let error = refusal(|g| g.options.push("checkpoint=/data/x.zip".to_string()));
        assert!(error.contains("bind it as option-checkpoint"), "{error}");
        let error = refusal(|g| {
            g.bindings.remove("scenes");
        });
        assert!(error.contains("Bind the scenes folder"), "{error}");
        let mut given = input(experiment());
        given
            .bindings
            .insert("option-ckpt_root".to_string(), "/data/ckpts".to_string());
        given
            .bindings
            .insert("option-score_map".to_string(), "/data/map.json".to_string());
        let request = plan(&given).unwrap().request;
        assert_eq!(request.ckpt_root, "/data/ckpts");
        assert_eq!(
            request.values["extras"],
            json!(["score_map=/data/map.json", "trust_checkpoint_pickle=true"])
        );
    }

    #[test]
    fn a_checkpoint_named_for_a_model_that_takes_none_is_refused() {
        let mut no_checkpoint = opencood();
        let plugin = no_checkpoint.builtin.as_mut().unwrap();
        for model in plugin.models.values_mut() {
            model.options.retain(|option| option != "checkpoint");
        }
        let error = experiment_plan_request("p", &no_checkpoint, &presets(), &input(experiment()))
            .unwrap_err();
        assert!(
            error.contains("has no checkpoint option, which is how the app passes a checkpoint"),
            "{error}"
        );
        // Its size alone is refused too, as the CLI refuses it; with neither, it plans.
        let mut sized = input(experiment());
        sized.experiment["checkpoint"]["file_name"] = Value::Null;
        sized.bindings.remove("option-checkpoint");
        let error = experiment_plan_request("p", &no_checkpoint, &presets(), &sized).unwrap_err();
        assert!(error.contains("has no checkpoint option"), "{error}");
        sized.experiment["checkpoint"]["size_bytes"] = Value::Null;
        experiment_plan_request("p", &no_checkpoint, &presets(), &sized).expect("no checkpoint");
    }

    #[test]
    fn registered_code_runs_only_as_the_experiment_names_it() {
        let commit = "0123456789abcdef0123456789abcdef01234567";
        let mut own = input(experiment());
        own.code = Some(CodeChoice {
            url: "https://github.com/example-lab/example-model".to_string(),
            commit: commit.to_string(),
            package: "example_pkg".to_string(),
            python: None,
            build: true,
        });
        let plan = |own: &ExperimentInput| {
            experiment_plan_request("p", &opencood(), &presets(), own)
        };
        let error = plan(&own).unwrap_err();
        assert!(error.contains("the experiment's model.code does not name it"), "{error}");
        own.experiment["model"]["code"] = json!({
            "forge": "github", "owner": "example-lab", "name": "example-model",
            "commit": commit, "package": "example_pkg",
        });
        let planned = plan(&own).expect("the same code");
        assert_eq!(planned.request.code, own.code);
        assert!(!planned.notes.iter().any(|note| note.starts_with("model.code ")));
        for field in ["owner", "name", "commit", "package"] {
            let mut other = own.clone();
            other.experiment["model"]["code"][field] = json!("other");
            assert!(plan(&other).is_err(), "{field}");
        }
        own.code = None;
        let named = plan(&own).expect("planned without it").notes;
        assert!(named.iter().any(|note| note.starts_with("model.code ")), "{named:?}");
    }

    #[test]
    fn a_custom_pipeline_or_a_block_that_is_not_an_experiment_is_refused() {
        let mut custom = opencood();
        custom.source = "custom".to_string();
        let error =
            experiment_plan_request("p", &custom, &presets(), &input(experiment())).unwrap_err();
        assert!(
            error.contains("Choose the installed plugin the experiment names"),
            "{error}"
        );
        let error = refusal(|g| g.experiment = json!({"model": {}}));
        assert!(
            error.contains("is not the experiment block of a capsule"),
            "{error}"
        );
    }

    #[test]
    fn every_fact_the_app_does_not_check_is_one_note() {
        let mut block = experiment();
        block["dataset"]["manifest_sha256"] = json!("ab".repeat(32));
        block["split"]["scene_ids"] = Value::Null;
        block["split"]["listing_sha256"] = json!("cd".repeat(32));
        block["model"]["code"] =
            json!({"forge": "github", "owner": "o", "name": "n", "commit": "c"});
        let notes = plan(&input(block)).unwrap().notes;
        let fields: Vec<&str> = notes
            .iter()
            .map(|note| note.split(' ').next().unwrap())
            .collect();
        assert_eq!(
            fields,
            [
                "dataset.manifest_sha256",
                "split.scene_count",
                "split.listing_sha256",
                "checkpoint.size_bytes",
                "model.code"
            ]
        );
    }

    #[test]
    fn a_capsule_gives_its_experiment_and_its_recorded_fault_text() {
        let card = json!({"experiment": experiment(), "job": {"perturbation": "seed=0"}});
        let (block, text) = from_capsule(&card).unwrap();
        assert_eq!((block, text.as_deref()), (experiment(), Some("seed=0")));
        let (_, text) = from_capsule(&json!({"experiment": experiment(), "job": null})).unwrap();
        assert_eq!(text, None);
        assert!(from_capsule(&json!({"job": {}}))
            .unwrap_err()
            .contains("no experiment block"));
        let wrong = json!({"experiment": experiment(), "job": {"perturbation": 3}});
        assert!(from_capsule(&wrong).unwrap_err().contains("is not text"));
    }

    /// The experiment block of a capsule as coperceive exports one for a scored run with a
    /// fault spec: every hash it can state, the protocol it was scored under and that
    /// config's hash (an exported capsule always names both).
    fn exported_block() -> Value {
        let mut block = experiment();
        block["id"] = json!("experiment-0123abcd");
        block["dataset"]["manifest_sha256"] = json!("11".repeat(32));
        block["split"]["scene_ids_sha256"] = json!("22".repeat(32));
        block["split"]["listing_sha256"] = json!("33".repeat(32));
        block["model"]["plugin_version"] = json!("0.2.0");
        block["model"]["manifest_sha256"] = json!("44".repeat(32));
        block["checkpoint"] = json!({"file_name": "cobevt.zip", "sha256": "55".repeat(32),
                                     "md5": "66".repeat(16), "size_bytes": 11});
        block["eval"] = json!({"preset": null, "protocol": "default",
                               "config_sha256": "77".repeat(32)});
        block["fault"] = fault_v2();
        block["seeds"]["fault"] = json!(7);
        block
    }

    #[test]
    fn an_exported_capsule_is_planned_with_its_fault_text_and_its_unchecked_hashes_noted() {
        let card = json!({"schema_version": 2, "experiment": exported_block(),
                          "job": {"perturbation": FAULT_TEXT}});
        let given = ExperimentInput {
            capsule: Some(card.clone()),
            ..input(Value::Null)
        };
        let planned = plan(&given).expect("an exported capsule plans");
        let request = &planned.request;
        assert_eq!(request.perturb, FAULT_TEXT);
        assert_eq!(request.scene_ids, ["scene-b", "scene-a"]);
        assert_eq!(
            (request.eval_protocol.as_str(), request.record_protocol),
            ("default", true)
        );
        let fields: Vec<&str> = planned
            .notes
            .iter()
            .map(|note| note.split(' ').next().unwrap())
            .collect();
        assert_eq!(
            fields,
            [
                "dataset.manifest_sha256",
                "split.scene_ids_sha256",
                "split.listing_sha256",
                "checkpoint.size_bytes",
                "checkpoint.sha256",
                "checkpoint.md5",
                "eval.config_sha256",
                "model.plugin_version",
                "model.manifest_sha256"
            ]
        );
        // A capsule and an experiment at once is refused, as is a hash with nothing to
        // score under.
        let both = ExperimentInput {
            experiment: experiment(),
            ..given.clone()
        };
        assert!(plan(&both).unwrap_err().contains("not both"));
        let mut bare = card;
        bare["experiment"]["eval"]["protocol"] = Value::Null;
        let error = plan(&ExperimentInput {
            capsule: Some(bare),
            ..given
        })
        .unwrap_err();
        assert!(
            error.contains("with no preset or protocol to score under"),
            "{error}"
        );
    }

    #[test]
    fn a_presets_config_hash_is_held_against_the_clusters_list() {
        let mut block = experiment();
        block["eval"] = json!({"preset": {"id": "coperceive-default-v1", "sha256": PRESET_SHA},
                               "protocol": "default", "config_sha256": CONFIG_SHA});
        let planned = plan(&input(block.clone())).expect("the listed config");
        assert!(
            !planned
                .notes
                .iter()
                .any(|note| note.starts_with("eval.config_sha256")),
            "{:?}",
            planned.notes
        );
        block["eval"]["config_sha256"] = json!("88".repeat(32));
        let error = plan(&input(block.clone())).unwrap_err();
        assert!(
            error.contains(&format!("scores with the config of sha256 {CONFIG_SHA}")),
            "{error}"
        );
        // A list that states no config hash: the hash is a note.
        let mut unstated = presets();
        unstated[0].config_sha256 = None;
        let planned =
            experiment_plan_request("p", &opencood(), &unstated, &input(block)).expect("noted");
        assert!(planned
            .notes
            .iter()
            .any(|note| note.starts_with("eval.config_sha256 is not checked")));
    }

    #[test]
    fn a_repair_reaches_the_request_with_a_note_of_what_the_app_does_not_check() {
        let mut given = input(experiment());
        let before = plan(&given).unwrap();
        assert_eq!(before.request.repair, None);
        // What the app does check of the built-in method is not said of it.
        let reads = [
            (
                "echo-test",
                "that it can read what this model's frames carry",
            ),
            (
                "bev-grid-search",
                "that a model listed without its modalities carries the lidar data it reads",
            ),
        ];
        for (name, unread) in reads {
            let repair = RepairChoice {
                name: name.to_string(),
                options: vec!["a=x y".to_string()],
            };
            given.repair = Some(repair.clone());
            let planned = plan(&given).unwrap();
            assert_eq!(planned.request.repair, Some(repair));
            let (note, others) = planned.notes.split_last().unwrap();
            assert_eq!(others, before.notes);
            let has = format!(
                "the cluster's coperceive checks, when the plan is built, that it has the repair \
                 method {name} and "
            );
            assert!(note.starts_with(&has), "{note}");
            for fact in [
                "that the method takes these options",
                unread,
                "that faults reach this model",
                "coperceive model run checks these when the job starts",
            ] {
                assert!(note.contains(fact), "{fact}: {note}");
            }
            assert!(note.ends_with("before the model runs"), "{note}");
        }
    }

    #[test]
    fn the_fields_only_an_experiment_sets_are_refused_while_the_builder_is_off() {
        let request = plan(&input(experiment())).unwrap().request;
        assert_eq!(
            experiment_fields_allowed(&request, false),
            Err(EXPERIMENT_BUILDER_OFF.to_string())
        );
        assert_eq!(experiment_fields_allowed(&request, true), Ok(()));
        let mut plain = request.clone();
        plain.scene_ids.clear();
        assert_eq!(
            experiment_fields_allowed(&plain, false),
            Ok(()),
            "New evaluation's"
        );
        let changes: [fn(&mut RunPlanRequest); 3] = [
            |r| r.perturb = "seed=0".to_string(),
            |r| r.repair = Some(RepairChoice::default()),
            |r| r.record_protocol = true,
        ];
        for change in changes {
            let mut one = plain.clone();
            change(&mut one);
            assert_eq!(
                experiment_fields_allowed(&one, false),
                Err(EXPERIMENT_BUILDER_OFF.to_string())
            );
        }
    }

    // --- Rerun from a capsule (b6c) ---

    /// A job spec as `coperceive experiment plan` writes one for the A3d experiment's job
    /// (two scenes, the checkpoint as a path option beside a plain one, the run's own GPU
    /// request and node features), in the shape of the parity fixtures.
    fn job() -> Value {
        let binding = |name: &str, kind: &str, file: Option<&str>| {
            json!({"name": name, "kind": kind, "role": null, "relative": null,
                   "file_name": file, "sha256": null})
        };
        json!({
            "kind": "model-run",
            "renderer": {"name": "cli", "coperceive_commit": null},
            "run_id": "run-a",
            "model": "cobevt-lidar-v2xset",
            "scene_ids": ["scene-b", "scene-a"],
            "agents": null,
            "source": null,
            "options": [
                {"name": "checkpoint", "value": {"binding": "option-checkpoint"}},
                {"name": "trust_checkpoint_pickle", "value": "true"}
            ],
            "flags": {"evaluate": true, "eval_protocol": null, "cache": true,
                      "hash_inputs": false, "auto_dependencies": true, "force": false,
                      "frame_timeout_s": null, "run_timeout_s": null},
            "perturbation": null,
            "slurm": {"job_name": "model-opencood-run-a", "partition": "gpu-typea",
                      "gres": "gpu:typea:1", "own_gres": true, "constraint": "feata|featb",
                      "own_constraint": true, "cpus": 8, "mem_gb": 16, "time": "00:20:00",
                      "modules": [], "interpreter_module": "python/3.9.18",
                      "scratch_template": ["scratch", "$USER", "$SLURM_JOB_ID"],
                      "estimate": {"samples": 144, "models": []}},
            "bindings": [
                binding("manifest", "file", Some("model.yaml")),
                binding("scenes", "dir", Some("test")),
                binding("out", "dir", Some("predictions")),
                binding("python", "interpreter", Some("python")),
                binding("logs", "dir", Some("logs")),
                binding("results", "dir", Some("results")),
                binding("coperceive", "dir", None),
                binding("plugin_python", "interpreter", Some("python")),
                binding("option-checkpoint", "file", Some("cobevt.zip"))
            ],
            "script_sha256": null
        })
    }

    fn rerun_card() -> Value {
        json!({"schema": "coperceive-repro-card", "schema_version": 2,
               "id": "card-0123456789ab", "experiment": experiment(), "job": job()})
    }

    fn rerun_paths() -> BTreeMap<String, String> {
        [
            ("scenes", "/data/v2xset/scenes"),
            ("option-checkpoint", "/data/v2xset/checkpoints/cobevt.zip"),
            ("plugin_python", "/opt/envs/opencood/bin/python"),
        ]
        .iter()
        .map(|(name, path)| (name.to_string(), path.to_string()))
        .collect()
    }

    fn rerun_of(card: &Value, paths: BTreeMap<String, String>) -> Result<RerunPlan, String> {
        let input = RerunInput {
            capsule: card.clone(),
            bindings: paths,
        };
        rerun_plan_request("profile-1", &opencood(), &presets(), &input)
    }

    fn rerun_refusal(change: impl Fn(&mut Value)) -> String {
        let mut card = rerun_card();
        change(&mut card);
        rerun_of(&card, rerun_paths()).expect_err("refused")
    }

    #[test]
    fn a_capsules_job_becomes_the_request_and_asks_the_scheduler_for_what_it_asked_for() {
        let planned = rerun_of(&rerun_card(), rerun_paths()).unwrap();
        let request = &planned.request;
        assert_eq!(request.model, "cobevt-lidar-v2xset");
        assert_eq!(request.split, "/data/v2xset/scenes");
        assert_eq!(request.scene_ids, ["scene-b", "scene-a"]);
        assert_eq!(request.checkpoint, "/data/v2xset/checkpoints/cobevt.zip");
        assert_eq!(request.plugin_python, "/opt/envs/opencood/bin/python");
        assert_eq!(
            request.values["extras"],
            json!(["trust_checkpoint_pickle=true"])
        );
        assert_eq!(
            request.option_order,
            ["checkpoint", "trust_checkpoint_pickle"]
        );
        // A job that gave a plain option before the checkpoint (`model run --slurm
        // --option trust_checkpoint_pickle=true --option checkpoint=...`) keeps that order.
        let mut plain_first = rerun_card();
        let options = plain_first["job"]["options"].as_array_mut().unwrap();
        options.reverse();
        assert_eq!(
            rerun_of(&plain_first, rerun_paths())
                .unwrap()
                .request
                .option_order,
            ["trust_checkpoint_pickle", "checkpoint"]
        );
        assert!(request.evaluate);
        assert_eq!(
            (request.eval_protocol.as_str(), request.record_protocol),
            ("default", false),
            "a job planned without --protocol is written without it"
        );
        assert_eq!(
            (request.eval_preset.as_str(), request.perturb.as_str()),
            ("", "")
        );
        let options = &planned.options;
        assert_eq!(
            options.walltime, "00:20:00",
            "the time limit is the job's, never estimated"
        );
        assert_eq!(options.cpus_per_task, Some(8));
        assert_eq!(options.gres.as_deref(), Some("gpu:typea:1"));
        assert_eq!(options.constraint.as_deref(), Some("feata|featb"));
        assert_eq!(planned.notes.len(), 1, "{:?}", planned.notes);
        assert!(planned.notes[0].starts_with("checkpoint.size_bytes is not checked"));
        let tail = "coperceive repro rerun on the cluster checks or notes it";
        assert!(planned.notes[0].ends_with(tail), "{:?}", planned.notes);
        // The manifest's node features stay the manifest's: no own constraint is sent.
        let mut card = rerun_card();
        card["job"]["slurm"]["own_constraint"] = json!(false);
        assert_eq!(
            rerun_of(&card, rerun_paths()).unwrap().options.constraint,
            None
        );
        // A job without a GPU asks for none.
        card["job"]["slurm"]["gres"] = Value::Null;
        assert_eq!(
            rerun_of(&card, rerun_paths())
                .unwrap()
                .options
                .gres
                .as_deref(),
            Some("")
        );
    }

    #[test]
    fn the_server_profile_gives_six_names_and_you_give_a_path_for_the_others() {
        let read = rerun_capsule(&rerun_card()).unwrap();
        assert_eq!(read.capsule_id, "card-0123456789ab");
        assert_eq!(read.rerun_of, "run-a");
        assert_eq!(read.plugin, "opencood");
        assert_eq!(read.model, "cobevt-lidar-v2xset");
        let given: Vec<&str> = read
            .bindings
            .iter()
            .filter(|binding| binding.from_profile.is_none())
            .map(|binding| binding.name.as_str())
            .collect();
        assert_eq!(given, ["scenes", "plugin_python", "option-checkpoint"]);
        assert_eq!(read.bindings.len() - given.len(), PROFILE_BINDINGS.len());
    }

    #[test]
    fn a_missing_path_is_refused_and_listed_and_never_guessed() {
        let mut paths = rerun_paths();
        paths.remove("scenes");
        paths.insert("plugin_python".to_string(), "  ".to_string());
        let error = rerun_of(&rerun_card(), paths).unwrap_err();
        assert!(
            error.contains(
                "Give a path for: scenes (named test when the job was planned); plugin_python \
                 (named python when the job was planned)."
            ),
            "{error}"
        );
        // A name the profile gives, or one the job does not have, is refused too.
        for name in ["out", "media-1"] {
            let mut paths = rerun_paths();
            paths.insert(name.to_string(), "/data/x".to_string());
            let error = rerun_of(&rerun_card(), paths).unwrap_err();
            assert!(
                error.starts_with(&format!("{name} is not a name")),
                "{error}"
            );
        }
    }

    #[test]
    fn what_a_job_the_app_writes_cannot_take_is_refused_with_what_to_do() {
        type Change = fn(&mut Value);
        let cases: [(&str, Change); 11] = [
            ("planned with --agents", |c| {
                c["job"]["agents"] = json!(["ego"])
            }),
            ("planned with --force", |c| {
                c["job"]["flags"]["force"] = json!(true)
            }),
            ("planned with --no-cache", |c| {
                c["job"]["flags"]["cache"] = json!(false)
            }),
            ("planned with --run-timeout", |c| {
                c["job"]["flags"]["run_timeout_s"] = json!(60)
            }),
            ("names artifacts, which a job", |c| {
                c["job"]["bindings"][1]["name"] = json!("artifacts")
            }),
            ("names media-2, which a job", |c| {
                c["job"]["bindings"][1]["name"] = json!("media-2")
            }),
            ("written by the other renderer", |c| {
                c["job"]["renderer"]["name"] = json!("other")
            }),
            ("records no job", |c| c["job"] = Value::Null),
            ("not a capsule", |c| c["schema_version"] = json!(1)),
            ("names the path option-x", |c| {
                c["job"]["options"][0]["value"]["binding"] = json!("option-x")
            }),
            ("not the text coperceive", |c| {
                c["job"]["perturbation"] = json!("seed=0, latency_frames=2")
            }),
        ];
        for (expected, change) in cases {
            let error = rerun_refusal(change);
            assert!(error.contains(expected), "{expected:?} not in {error:?}");
            assert!(error.ends_with('.'), "{error}");
        }
        let error = rerun_refusal(|c| c["job"]["flags"]["eval_protocol"] = json!("other"));
        assert!(error.contains("protocol \"other\""), "{error}");
    }

    /// A job the app wrote takes the way of the CLI's: the same request, options and
    /// refusals. No message about it names `coperceive repro rerun`, which does not take it.
    #[test]
    fn a_job_the_app_wrote_is_planned_as_the_clis_and_never_sent_to_the_clis_rerun() {
        let mut card = rerun_card();
        let of_cli = rerun_of(&card, rerun_paths()).unwrap();
        card["job"]["renderer"]["name"] = json!("app");
        let of_app = rerun_of(&card, rerun_paths()).unwrap();
        assert_eq!(of_app.request, of_cli.request);
        assert_eq!(of_app.options, of_cli.options);
        assert_eq!(rerun_capsule(&card).unwrap(), rerun_capsule(&rerun_card()).unwrap());

        let (mut profile, _) = rerun_profile_and_plan();
        profile.scratch_template = "/work/alice".to_string();
        let plan = RunPlan::default();
        let mut texts = vec![app_words(&card, RERUN_BUILDER_OFF.to_string())];
        texts.extend(of_app.notes.iter().map(|note| app_words(&card, note.clone())));
        // Nothing of an empty script is what the job asked for: every problem is listed.
        let problems = rerun_plan_problems(&card, &profile, &plan, "#!/bin/bash\n");
        assert_eq!(problems.len(), 9, "{problems:?}");
        texts.extend(problems.into_iter().map(|problem| app_words(&card, problem)));
        let changes: [fn(&mut Value); 4] = [
            |c| c["job"]["flags"]["force"] = json!(true),
            |c| c["job"]["bindings"][1]["name"] = json!("media-2"),
            |c| c["job"]["scene_ids"] = json!(["a,b"]),
            |c| c["job"]["kind"] = json!("other"),
        ];
        for change in changes {
            let mut card = card.clone();
            change(&mut card);
            let error = match rerun_capsule(&card) {
                Err(error) => error,
                Ok(_) => app_words(&card, rerun_of(&card, rerun_paths()).unwrap_err()),
            };
            texts.push(error);
        }
        for text in &texts {
            assert!(!text.contains("repro rerun"), "{text}");
        }
        // The CLI's job keeps its words.
        let cli = app_words(&rerun_card(), RERUN_BUILDER_OFF.to_string());
        assert_eq!(cli, RERUN_BUILDER_OFF);
    }

    #[test]
    fn the_rerun_of_an_app_job_says_whether_the_script_is_the_recorded_one() {
        let recorded = "#SBATCH --job-name=coperceive-run-run-a\n--run-id run-a\n";
        let again = recorded.replace("run-a", "plan-2");
        let mut card = rerun_card();
        let note = |card: &Value, script: &str| script_note(&capsule_job(card).unwrap().0, script, "plan-2");
        card["job"]["script_sha256"] = json!(sha256_hex(recorded.as_bytes()));
        assert_eq!(note(&card, &again), None, "the CLI's script is always another one");
        card["job"]["renderer"]["name"] = json!("app");
        assert!(note(&card, &again).unwrap().starts_with("The script is the recorded one but for"));
        let other = note(&card, &again.replace("--run-id", "--run_id")).unwrap();
        assert!(other.starts_with("The script is not the recorded one"), "{other}");
        assert!(other.contains("another version of the app"), "{other}");
        card["job"]["script_sha256"] = Value::Null;
        assert!(note(&card, &again).unwrap().contains("records no script_sha256"));
    }

    #[test]
    fn a_job_that_saves_feature_maps_is_written_again_with_them_and_their_budget() {
        let capture = |card: &Value| {
            let request = rerun_of(card, rerun_paths()).unwrap().request;
            (request.capture_features, request.capture_max_bytes)
        };
        let mut card = rerun_card();
        assert_eq!(capture(&card), (false, None));
        card["job"]["flags"]["capture"] = json!({"max_bytes": null});
        assert_eq!(capture(&card), (true, None));
        card["job"]["flags"]["capture"] = json!({"max_bytes": 67_108_864});
        assert_eq!(capture(&card), (true, Some(67_108_864)));
        // A flag this app does not know is refused, never left out of the job.
        let error = rerun_refusal(|c| c["job"]["flags"]["later_flag"] = json!(true));
        assert!(error.contains("later_flag"), "{error}");
    }

    #[test]
    fn the_jobs_protocol_preset_and_fault_text_reach_the_request_unchanged() {
        let mut card = rerun_card();
        card["job"]["flags"]["eval_protocol"] = json!("default");
        let request = rerun_of(&card, rerun_paths()).unwrap().request;
        assert_eq!(
            (request.eval_protocol.as_str(), request.record_protocol),
            ("default", true)
        );
        card["job"]["flags"]["eval_protocol"] = json!("legacy");
        let request = rerun_of(&card, rerun_paths()).unwrap().request;
        assert_eq!(
            (request.eval_protocol.as_str(), request.record_protocol),
            ("legacy", false)
        );
        // A preset the experiment names too, with the cluster's hashes: no note.
        card["job"]["flags"]["eval_preset"] = json!("coperceive-default-v1");
        card["experiment"]["eval"] = json!({"preset": {"id": "coperceive-default-v1",
            "sha256": PRESET_SHA}, "protocol": "legacy", "config_sha256": CONFIG_SHA});
        let planned = rerun_of(&card, rerun_paths()).unwrap();
        assert_eq!(planned.request.eval_preset, "coperceive-default-v1");
        assert!(
            !planned.notes.iter().any(|note| note.starts_with("eval.")),
            "{:?}",
            planned.notes
        );
        // A preset only the job names: planned, with a note; another one is refused.
        card["experiment"]["eval"]["preset"] = Value::Null;
        card["experiment"]["eval"]["config_sha256"] = Value::Null;
        let planned = rerun_of(&card, rerun_paths()).unwrap();
        assert!(
            planned.notes[0].starts_with("eval.preset is not recorded"),
            "{:?}",
            planned.notes
        );
        card["experiment"]["eval"]["preset"] = json!({"id": "other-v1", "sha256": PRESET_SHA});
        let error = rerun_of(&card, rerun_paths()).unwrap_err();
        assert!(
            error.contains("but its experiment names other-v1"),
            "{error}"
        );
        // The fault text in coperceive's layout is passed on byte for byte.
        for text in [FAULT_TEXT, "latency_frames=2,pose_noise_xy=0.2,seed=0"] {
            let mut card = rerun_card();
            card["job"]["perturbation"] = json!(text);
            assert_eq!(
                rerun_of(&card, rerun_paths()).unwrap().request.perturb,
                text
            );
        }
    }

    #[test]
    fn a_jobs_scene_selection_is_held_back_while_the_experiment_builder_is_off() {
        let request = rerun_of(&rerun_card(), rerun_paths()).unwrap().request;
        assert!(experiment_fields_allowed(&request, false).is_err());
        let mut card = rerun_card();
        card["job"]["scene_ids"] = Value::Null;
        let request = rerun_of(&card, rerun_paths()).unwrap().request;
        assert!(request.scene_ids.is_empty());
        assert_eq!(
            experiment_fields_allowed(&request, false),
            Ok(()),
            "a plain model run"
        );
    }

    /// A rerun repeats the recorded job, so the config overrides it carries run again as the
    /// same text, in the job's place, also while the experiment builder is off. A new plan
    /// from the same capsule's experiment is another run, which the app still refuses until
    /// its overrides passed the check against the checkpoint's own config.
    #[test]
    fn a_jobs_config_overrides_run_again_unchanged_and_a_new_plan_with_them_is_refused() {
        // Spaces, both quotes, `$`, backticks, commas, brackets and braces, `=`, a leading
        // `-` and a non-ASCII letter.
        let text = "[{\"path\":[\"name\"],\"value\":\"-x it's $HOME `id` {a,b}=c \u{e9}\"},\
                    {\"path\":[\"postprocess\",\"score_threshold\"],\"value\":0.3}]";
        let mut card = rerun_card();
        let without = rerun_of(&card, rerun_paths()).unwrap();
        card["experiment"]["config"]["overrides"] = serde_json::from_str(text).unwrap();
        card["job"]["scene_ids"] = Value::Null;
        card["job"]["options"]
            .as_array_mut()
            .unwrap()
            .insert(1, json!({"name": "config_overrides", "value": text}));
        assert!(rerun_capsule(&card).is_ok(), "the page opens the capsule");
        let planned = rerun_of(&card, rerun_paths()).unwrap();
        assert_eq!(
            planned.request.values["extras"],
            json!([
                format!("config_overrides={text}"),
                "trust_checkpoint_pickle=true"
            ])
        );
        assert_eq!(
            planned.request.option_order,
            ["checkpoint", "config_overrides", "trust_checkpoint_pickle"]
        );
        assert_eq!(experiment_fields_allowed(&planned.request, false), Ok(()));
        // One note more than the same job without overrides: what was not checked, and what
        // checks it.
        let (last, others) = planned.notes.split_last().unwrap();
        assert_eq!(others, without.notes);
        assert_eq!(
            last,
            "config.overrides is not checked against the checkpoint's own config when the app \
             plans the run; the job passes the recorded config_overrides option again, and the \
             model's plugin checks it when the job loads the model"
        );
        let mut new_plan = input(card["experiment"].clone());
        new_plan.config_overrides = Some(text.to_string());
        let error = plan(&new_plan).unwrap_err();
        assert!(
            error.starts_with("The config overrides are not checked against this checkpoint's"),
            "{error}"
        );
    }

    /// The header and module lines the app renders for the job of [`job`], on a profile
    /// whose scratch folder is the job's.
    fn rerun_script() -> String {
        [
            "#!/bin/bash",
            "#SBATCH --job-name=coperceive-run-plan-1",
            "#SBATCH --partition=gpu-typea",
            "#SBATCH --gres=gpu:typea:1",
            "#SBATCH --cpus-per-task=8",
            "#SBATCH --mem=16G",
            "#SBATCH --time=00:20:00",
            "#SBATCH --constraint=\"feata|featb\"",
            "module purge",
            "module load python/3.9.18",
        ]
        .join("\n")
    }

    fn rerun_profile_and_plan() -> (ServerProfile, RunPlan) {
        let entry: ServerEntry =
            serde_json::from_str(include_str!("../tests/fixtures/hpc/cluster-b.json")).unwrap();
        let mut profile = entry.profile;
        profile.scratch_template = "/scratch/$USER/$SLURM_JOB_ID/".to_string();
        let mut plan = RunPlan::default();
        plan.checkpoint.path = "/data/v2xset/checkpoints/cobevt.zip".to_string();
        plan.checkpoint.sha256 = Some("55".repeat(32));
        plan.argv = [
            "--run-id",
            "plan-1",
            "--option",
            "checkpoint=/data/v2xset/checkpoints/cobevt.zip",
            "--model",
            "cobevt-lidar-v2xset",
            "--option",
            "trust_checkpoint_pickle=true",
        ]
        .map(str::to_string)
        .to_vec();
        (profile, plan)
    }

    #[test]
    fn a_rerun_repeats_the_jobs_repair_and_holds_the_cluster_to_its_version() {
        let row = |name: &str, value: &str| json!({"name": name, "value": value});
        let mut card = rerun_card();
        card["job"]["perturbation"] = json!("{\"agents\":{\"a\":{\"drop\":true}},\"seed\":3}");
        let plain = rerun_of(&card, rerun_paths()).unwrap();
        assert_eq!(plain.request.repair, None);
        card["job"]["repair"] = json!({
            "name": "grid", "version": "1",
            "options": [row("cell_m", "0.5"), row("window_m", "1.6")],
            "given": [row("window_m", "1.6"), row("cell_m", "0.50")]
        });
        let planned = rerun_of(&card, rerun_paths()).unwrap();
        let repair = RepairChoice {
            name: "grid".to_string(),
            options: vec!["window_m=1.6".to_string(), "cell_m=0.50".to_string()],
        };
        assert_eq!(planned.request.repair, Some(repair.clone()), "as given, in its order");
        assert_eq!(planned.notes.len(), plain.notes.len() + 1);
        assert_eq!(planned.notes.last(), Some(&repair_note(&repair)));

        let (profile, mut plan) = rerun_profile_and_plan();
        plan.checkpoint.sha256 = None;
        let script = rerun_script();
        let found = |version: &str| RepairRecord {
            name: "grid".to_string(),
            version: version.to_string(),
            options: [("cell_m", "0.5"), ("window_m", "1.6")]
                .map(|(name, value)| (name.to_string(), value.to_string()))
                .into(),
        };
        let mut facts = crate::job_spec::JobFacts::default();
        for (repair, said) in [
            (Some(found("1")), None),
            (Some(found("2")), Some("has the repair grid version 2 (cell_m=0.5, window_m=1.6). Install")),
            (None, Some("does not say what it has. Install")),
        ] {
            facts.repair = repair;
            plan.job_facts = Some(facts.clone());
            let problems = rerun_plan_problems(&card, &profile, &plan, &script);
            let repairs: Vec<&String> =
                problems.iter().filter(|problem| problem.contains("repair")).collect();
            assert_eq!(repairs.len(), usize::from(said.is_some()), "{problems:?}");
            for (problem, said) in repairs.iter().zip(said) {
                let used = "The capsule's run used the repair grid version 1 (cell_m=0.5, window_m=1.6), ";
                assert!(problem.starts_with(used) && problem.contains(said), "{problem}");
                // The command does not take a job the app wrote, so no message names it there.
                let app = json!({"job": {"renderer": {"name": "app"}}});
                let words = app_words(&app, problem.to_string());
                assert!(words.ends_with("package that the run used."), "{words}");
            }
        }
        card["job"]["repair"]["more"] = json!(1);
        assert!(rerun_of(&card, rerun_paths()).is_err(), "a field this app does not know");
    }

    #[test]
    fn the_plan_and_its_script_must_keep_the_jobs_checkpoint_request_modules_and_scratch() {
        let mut card = rerun_card();
        card["experiment"]["checkpoint"]["sha256"] = json!("55".repeat(32));
        let (profile, plan) = rerun_profile_and_plan();
        let script = rerun_script();
        assert_eq!(
            rerun_plan_problems(&card, &profile, &plan, &script),
            Vec::<String>::new()
        );
        let constraint = "#SBATCH --constraint=\"feata|featb\"\n";
        let changed: [(String, &str); 6] = [
            (
                script.replace("=gpu-typea", "=other"),
                "Set the server profile's partition to gpu-typea",
            ),
            (
                script.replace("--mem=16G", "--mem=64G"),
                "for --mem=16G, and the app's job would ask for --mem=64G",
            ),
            (
                script.replace(constraint, ""),
                "would ask for no --constraint",
            ),
            (
                script.replace("--time=00:20:00", "--time=04:00:00"),
                "--time=04:00:00",
            ),
            (
                format!("{script}\nmodule load cuda/11.8"),
                "would load cuda/11.8, python/3.9.18",
            ),
            (
                script.replace("module load python/3.9.18", ""),
                "would load none",
            ),
        ];
        for (text, expected) in changed {
            let problems = rerun_plan_problems(&card, &profile, &plan, &text);
            assert_eq!(problems.len(), 1, "{problems:?}");
            assert!(
                problems[0].contains(expected),
                "{expected:?} not in {problems:?}"
            );
        }
        // The options in another order than the job's.
        let mut reordered = plan.clone();
        reordered.argv.swap(3, 7);
        let problems = rerun_plan_problems(&card, &profile, &reordered, &script);
        assert_eq!(
            problems,
            ["The capsule's job passed the model options checkpoint, trust_checkpoint_pickle in \
              this order, and the app's job would pass trust_checkpoint_pickle, checkpoint. Run \
              it again on the cluster with coperceive repro rerun."]
        );
        // Another checkpoint than the run loaded, and another scratch folder.
        let mut other = plan.clone();
        other.checkpoint.sha256 = Some("66".repeat(32));
        let problems = rerun_plan_problems(&card, &profile, &other, &script);
        let bind = "Bind option-checkpoint to the file the run loaded";
        assert!(problems[0].contains(bind), "{problems:?}");
        let mut elsewhere = profile.clone();
        elsewhere.scratch_template = "/work/alice".to_string();
        let problems = rerun_plan_problems(&card, &elsewhere, &plan, &script);
        let scratch = "Set the profile's scratch folder to /scratch/$USER/$SLURM_JOB_ID";
        assert!(problems[0].contains(scratch), "{problems:?}");
    }
}
