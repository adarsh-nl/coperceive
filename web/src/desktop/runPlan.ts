// SPDX-License-Identifier: Apache-2.0
/**
 * "New evaluation" run plan types and pure helpers.
 *
 * A plan is built and checked by Rust over SSH; this module mirrors the JSON
 * contract and holds the small pure functions the panel uses. Nothing here
 * submits a job: a plan is shown and saved, and the next step submits it after
 * the user has seen the full script.
 */
import type { EnvironmentSetup, EnvironmentKind, ServerEntry } from "./hpc";

export type ArgumentKind = "str" | "int" | "float" | "bool" | "path" | "enum";
export type ArgumentRole = "checkpoint" | "test_data" | "config" | "output" | "other";

export interface ArgumentSpec {
  name: string;
  kind: ArgumentKind;
  help: string;
  required: boolean;
  default: unknown;
  choices: string[];
  multiple: boolean;
  role: ArgumentRole;
}

export interface PipelineSpec {
  name: string;
  script: string;
  interpreter: string[];
  environment: EnvironmentSetup;
  arguments: ArgumentSpec[];
  output_contract: string;
  description: string;
}

/** One model of an installed plugin, as `coperceive model list --json` reports it. */
export interface BuiltinModel {
  gpu: boolean;
  /** The `--option` keys the model's manifest declares. */
  options: string[];
  /** The option that names its checkpoint file, null for none; an older listing lacks the key. */
  checkpoint_option?: string | null;
  /**
   * True when the manifest's `inputs.raw` is non-empty. Absent on a listing from an
   * older coperceive: the raw root stays required.
   */
  raw_inputs?: boolean;
  cpus?: number | null;
  memory_gb?: number | null;
  transient_artifacts?: string[];
  depends_on?: string[];
  /** The manifest's `zoo` block: what the model is, for the experiment builder's lists. */
  zoo?: ZooFacts | null;
}

/** The `zoo` facts of a model in `coperceive model list --json` that the app reads. */
export interface ZooFacts {
  title: string;
  /** The built-in dataset adapter the checkpoint was trained on, as scenes are indexed. */
  dataset: string;
  fusion: string;
  method: string;
  modalities: string[];
}

/** An installed plugin from the cluster's `coperceive model list --json`. */
export interface BuiltinPlugin {
  name: string;
  manifest: string | null;
  error: string | null;
  modules: string[];
  models: Record<string, BuiltinModel>;
}

export interface PipelineEntry {
  id: string;
  name: string;
  description: string;
  source: "builtin" | "custom";
  spec: PipelineSpec;
  registration_path: string | null;
  plugin_manifest: string | null;
  /** The cluster's listing of a built-in plugin; absent for a custom pipeline or a
   * cluster whose coperceive is too old to list its models. */
  builtin?: BuiltinPlugin | null;
}

/** A repair method of a faulted run and its options as `K=V` (`--repair`, `--repair-option`). */
export interface RepairChoice {
  name: string;
  options: string[];
}

/** A registered codebase a run imports ("Bring your own model"), as the shell takes it. */
export interface CodeChoice {
  url: string;
  commit: string;
  package: string;
  /** The interpreter of the registration; the run takes the one recorded on the server. */
  python?: string;
  /** Use the compiled modules of its build folder. */
  build: boolean;
}

/** The code a planned run imports, as the shell recorded it in the plan. */
export interface PlanCode {
  url: string;
  commit: string;
  package: string;
  folder: string;
  build: boolean;
  /** Where the run's interpreter (`plugin_python`) comes from. */
  interpreter: "given" | "recorded" | "manifest";
}

/** What a rendered job script runs of it: the plan's code and its run line's trust settings. */
export interface CodeFacts extends PlanCode {
  plugin_python: string;
  allow_partial_weights: boolean;
  trust_checkpoint_pickle: boolean;
}

export interface RunPlanRequest {
  profile_id: string;
  pipeline: PipelineSpec;
  pipeline_source: string;
  registration_path: string | null;
  plugin_manifest: string | null;
  values: Record<string, unknown>;
  checkpoint: string;
  split: string;
  model: string;
  raw_root: string;
  media_root: string;
  /** A model parameter the plan records as a path (Griffin's required ckpt_root). */
  ckpt_root: string;
  /** The AP protocol the run is made for: `default` or `legacy`. */
  eval_protocol: string;
  /**
   * The evaluation preset the job's scoring step names (`eval run --preset <id>`): an id the
   * cluster listed (`chosenEvalPreset`). Absent when the run is scored without one; an
   * empty value is never sent.
   */
  eval_preset?: string;
  /**
   * The plugin's interpreter for a built-in model (`--plugin-python`): a full path on
   * the cluster, or empty for the manifest's environment.
   */
  plugin_python?: string;
  environment_override: EnvironmentSetup | null;
  /** "Score the run after it finishes" (built-in models): the job runs eval run after the model. */
  evaluate?: boolean;
  /** "Save feature maps" (built-in models): `--capture-features` on the run line. */
  capture_features?: boolean;
  /** Its budget in bytes (`--capture-max-bytes`); absent = the default budget. */
  capture_max_bytes?: number;
  /** An experiment's selected scenes (`--scene-ids`); absent for every scene of the folder. */
  scene_ids?: string[];
  /** An experiment's fault spec, exactly as coperceive wrote it (`--perturb`). */
  perturb?: string;
  /** The method that corrects the faulted poses; absent for none. Needs `perturb`. */
  repair?: RepairChoice;
  /** The run line names the default protocol too, as an experiment that names it does. */
  record_protocol?: boolean;
  /** The registered codebase the run imports; absent for the plugin's own. */
  code?: CodeChoice;
}

export interface PlanArtifact {
  path: string;
  sha256: string | null;
  kind: string;
  real_path: string | null;
  /** A folder's fingerprint: the sha256 of its file listing (path and size of every file). */
  listing_sha256?: string | null;
  /** How many files that listing holds. */
  file_count?: number | null;
}

export interface PlanCheck {
  name: string;
  label: string;
  ok: boolean;
  /** The login node could not look: neither passed nor failed, and no reason to stop. */
  not_checked?: boolean;
  detail: string;
  hint: string | null;
  duration_ms: number;
}

export interface PlanPipelineRef {
  id: string;
  name: string;
  version: string;
  source: string;
}

export interface RunPlan {
  schema: string;
  id: string;
  created_unix: number;
  profile_id: string;
  profile_name: string;
  pipeline: PlanPipelineRef;
  argv: string[];
  environment: EnvironmentSetup;
  environment_from_override: boolean;
  environment_note: string;
  checkpoint: PlanArtifact;
  split: PlanArtifact;
  model: string;
  raw_root: PlanArtifact;
  media_root: PlanArtifact;
  /** The model's ckpt_root parameter; empty for a model that declares none. */
  ckpt_root: PlanArtifact;
  /** The --option keys the model's manifest declared when the plan was saved. */
  model_options?: string[];
  /** The AP protocol recorded with the plan; old plans are `default`. */
  eval_protocol: string;
  /** The evaluation preset the scoring step names; absent or empty = none. */
  eval_preset?: string;
  /** The job scores the run after the model (exit 5: model completed, scoring failed). */
  evaluate?: boolean;
  /** The `--plugin-python` the run line passes; empty or absent = the manifest's environment. */
  plugin_python?: string;
  /** The run saves feature maps; absent = off. `capture_max_bytes` absent = the default budget. */
  capture_features?: boolean;
  capture_max_bytes?: number;
  /** The clone folder the run imports; absent for the plugin's own code. */
  code?: PlanCode | null;
  work_dir: string;
  staging_seconds: number | null;
  output_dir: string;
  scratch_dir: string;
  /** Model-evaluation GPU default, e.g. gpu:lovelace:1; null for CPU-only. */
  gres?: string | null;
  /** A built-in run's --time as `coperceive model run --slurm` estimates it. */
  time_estimate?: string | null;
  /** The profile partition's discovered time limit; null when none was found. */
  partition_max_time?: string | null;
  checks: PlanCheck[];
  contract_check_script: string;
  nothing_submitted: boolean;
  saved_path: string | null;
}

/** One editable value per pipeline argument. */
export type ArgumentForm = Record<string, string | boolean | string[]>;

export function emptyEnvironmentOverride(): EnvironmentSetup {
  return {
    kind: "none",
    modules: [],
    interpreter: null,
    container_image: null,
    coperceive_command: ["coperceive"],
    wheelhouse: null,
    compute_has_internet: false,
  };
}

/** Form values for a pipeline: typed defaults from its schema. */
export function initialArgumentForm(spec: PipelineSpec): ArgumentForm {
  const form: ArgumentForm = {};
  for (const argument of spec.arguments) {
    const fallback = argument.default;
    if (argument.multiple) {
      form[argument.name] = Array.isArray(fallback)
        ? fallback.map((item) => String(item))
        : [];
    } else if (argument.kind === "bool") {
      form[argument.name] = fallback === true;
    } else if (fallback !== null && fallback !== undefined) {
      form[argument.name] = String(fallback);
    } else {
      form[argument.name] = "";
    }
  }
  return form;
}

/** Values to send to Rust; empty optional fields are omitted so defaults apply. */
export function collectValues(spec: PipelineSpec, form: ArgumentForm): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const argument of spec.arguments) {
    const raw = form[argument.name];
    if (argument.multiple) {
      const items = Array.isArray(raw) ? raw.map((item) => item.trim()).filter(Boolean) : [];
      if (items.length > 0) values[argument.name] = items;
      continue;
    }
    if (argument.kind === "bool") {
      values[argument.name] = raw === true;
      continue;
    }
    const text = typeof raw === "string" ? raw.trim() : "";
    if (text === "") continue;
    if (argument.kind === "int") {
      values[argument.name] = Number.parseInt(text, 10);
    } else if (argument.kind === "float") {
      values[argument.name] = Number.parseFloat(text);
    } else {
      values[argument.name] = text;
    }
  }
  return values;
}

/** Plain pre-flight errors; Rust still validates everything authoritatively. */
export function validateArgumentForm(spec: PipelineSpec, form: ArgumentForm): string[] {
  const errors: string[] = [];
  for (const argument of spec.arguments) {
    const raw = form[argument.name];
    if (argument.multiple) continue;
    if (argument.kind === "bool") continue;
    const text = typeof raw === "string" ? raw.trim() : "";
    if (argument.required && text === "") {
      errors.push(`“${argument.name}” is required. ${argument.help}`.trim());
    }
    if (text !== "" && argument.kind === "int" && !Number.isInteger(Number(text))) {
      errors.push(`“${argument.name}” must be a whole number.`);
    }
    if (text !== "" && argument.kind === "float" && Number.isNaN(Number(text))) {
      errors.push(`“${argument.name}” must be a number.`);
    }
    if (text !== "" && argument.kind === "enum" && !argument.choices.includes(text)) {
      errors.push(`“${argument.name}” must be one of: ${argument.choices.join(", ")}.`);
    }
  }
  return errors;
}

/**
 * Whether the plan needs a checkpoint path. A built-in model takes one only when its
 * manifest declares a `checkpoint` option (Griffin's models pin their own weights, and
 * the cluster refuses a checkpoint for them). A model the listing does not know, or a
 * cluster too old to list its models, gets no field: checking the plan names the reason.
 * A custom pipeline takes one when its registration has a checkpoint-role argument.
 */
export function pipelineNeedsCheckpoint(entry: PipelineEntry | null, model: string): boolean {
  if (!entry) return false;
  if (entry.source === "builtin") {
    return entry.builtin?.models[model.trim()]?.options.includes("checkpoint") ?? false;
  }
  return entry.spec.arguments.some((argument) => argument.role === "checkpoint");
}

/**
 * Whether a built-in model declares the required ckpt_root parameter (Griffin's released
 * checkpoints folder). Like the checkpoint rule, the cluster's model list is the authority:
 * a model the listing does not know gets no field, and the plan check names the reason.
 */
export function pipelineNeedsCkptRoot(entry: PipelineEntry | null, model: string): boolean {
  if (!entry || entry.source !== "builtin") return false;
  return entry.builtin?.models[model.trim()]?.options.includes("ckpt_root") ?? false;
}

export type EvalProtocol = "default" | "legacy";

export const DEFAULT_EVAL_PROTOCOL: EvalProtocol = "default";

/** The two choices New evaluation offers, with the wording of docs/eval.md. */
export const EVAL_PROTOCOL_CHOICES: ReadonlyArray<{
  value: EvalProtocol;
  label: string;
  description: string;
}> = [
  {
    value: "default",
    label: "Default",
    description:
      "OpenCOOD-style: per-frame ranking, ground truth from every connected agent within 70 m",
  },
  {
    value: "legacy",
    label: "Legacy (v0.1.1)",
    description: "for numbers comparable to v0.1.1",
  },
];

/**
 * Why a plugin interpreter path cannot be used, or null when it can (empty = none).
 * The same rules as the app's Rust check and `coperceive model run --plugin-python`:
 * a full path (the job passes it exactly as given, so a relative one would resolve
 * against the compute node's directory) and no line break or other control character.
 */
export function pluginPythonProblem(value: string): string | null {
  if (value.trim() === "") return null;
  // Control characters (U+0000–U+001F, U+007F–U+009F): a job-script line must stay one line.
  const isControl = (code: number) => code <= 0x1f || (code >= 0x7f && code <= 0x9f);
  if ([...value].some((char) => isControl(char.codePointAt(0) ?? 0))) {
    return "--plugin-python: the interpreter path contains a line break or another control character.";
  }
  if (!value.startsWith("/")) return `--plugin-python: give a full path (got ${value})`;
  return null;
}

/** The plan review's line for the plugin interpreter. */
export function pluginPythonLabel(value: string | null | undefined): string {
  return value && value.trim() !== "" ? value : "From the model's manifest (environment)";
}

/** One line for the plan review, the run history and the job watch. */
export function evalProtocolLabel(value: string | null | undefined): string {
  const found = EVAL_PROTOCOL_CHOICES.find((choice) => choice.value === value);
  return found ? `${found.label} — ${found.description}` : `${DEFAULT_EVAL_PROTOCOL} (not recorded)`;
}

/** The `metrics.json` config keys that identify an evaluated run's protocol. */
export interface EvalProtocolConfig {
  ranking_scope?: string | null;
  gt_scope?: string | null;
  comm_range_m?: number | null;
}

/**
 * The label `coperceive eval report` prints (coperceive/evaluation/report.py,
 * config_protocol_label): a config without the keys, or pooled + ego-only, is the
 * legacy protocol. `eval compare` refuses two runs whose labels differ.
 */
export function evalProtocolConfigLabel(config: EvalProtocolConfig | null | undefined): string {
  if (!config || config.ranking_scope == null || config.gt_scope == null) {
    return "legacy (pooled, ego-only)";
  }
  if (config.ranking_scope === "pooled" && config.gt_scope === "ego_only") {
    return "legacy (pooled, ego-only)";
  }
  let text = `ranking ${config.ranking_scope}, ground truth ${config.gt_scope}`;
  if (config.gt_scope === "connected_union" && typeof config.comm_range_m === "number") {
    text += ` (${config.comm_range_m} m)`;
  }
  return text;
}

/** Whether two evaluated runs can be compared (same ranking scope, GT scope and range). */
export function sameEvalProtocol(
  a: EvalProtocolConfig | null | undefined,
  b: EvalProtocolConfig | null | undefined,
): boolean {
  return evalProtocolConfigLabel(a) === evalProtocolConfigLabel(b);
}

/**
 * Whether a built-in model reads raw files (`inputs.raw` in its manifest). The cluster's
 * model list reports that as `raw_inputs`. A listing that omits the field, or a model it
 * does not name, keeps the raw root required.
 */
export function pipelineNeedsRawRoot(entry: PipelineEntry | null, model: string): boolean {
  if (!entry || entry.source !== "builtin") return false;
  return entry.builtin?.models[model.trim()]?.raw_inputs !== false;
}

/** A built-in model always runs over its scenes; a custom pipeline when it declares one. */
export function pipelineNeedsSplit(entry: PipelineEntry | null): boolean {
  if (!entry) return false;
  if (entry.source === "builtin") return true;
  return entry.spec.arguments.some((argument) => argument.role === "test_data");
}

/**
 * Why a built-in model's plan inputs cannot be checked, or null. The model key is required.
 * The raw root is required only when the model declares raw inputs (`needsRawInputs`,
 * from `inputs.raw`); omitted means required, as an older listing does. The media root is
 * optional, exactly as the CLI's repeatable `--media-root` is (the job script then leaves
 * the flag out).
 */
export function builtinPlanInputProblem(input: {
  model: string;
  rawRoot: string;
  mediaRoot: string;
  needsRawInputs?: boolean;
}): string | null {
  const needsRaw = input.needsRawInputs !== false;
  if (!input.model.trim() || (needsRaw && !input.rawRoot.trim())) {
    return "Choose the model key and raw root for this built-in model.";
  }
  // input.mediaRoot is deliberately not checked: it is optional.
  return null;
}

/** A file with its sha256, or a non-empty folder with its listing fingerprint (as Rust's
 * `PlanArtifact::is_fingerprinted`). */
export function artifactIsFingerprinted(artifact: PlanArtifact): boolean {
  if (artifact.sha256) return true;
  return (
    artifact.kind === "folder" &&
    Boolean(artifact.listing_sha256) &&
    (artifact.file_count ?? 0) > 0
  );
}

/** What identifies the recorded checkpoint or split, in words for the plan view. */
export function artifactFingerprintText(artifact: PlanArtifact): string {
  if (artifact.sha256) return `sha256 ${artifact.sha256}`;
  if (artifact.kind === "folder" && artifact.listing_sha256) {
    const files = artifact.file_count ?? 0;
    return `listing sha256 ${artifact.listing_sha256} (${files} ${files === 1 ? "file" : "files"})`;
  }
  return "not recorded";
}

/** Every check passed and every given path is fingerprinted, so the plan can be saved
 * (the same rule as Rust's `RunPlan::is_saveable`). */
export function planIsSaveable(plan: RunPlan | null): boolean {
  if (!plan) return false;
  if (!plan.checks.every((check) => check.ok)) return false;
  if (plan.checkpoint.path && !plan.checkpoint.sha256) return false;
  if (plan.split.path && !artifactIsFingerprinted(plan.split)) return false;
  return plan.nothing_submitted === true;
}

/** argv rendered one element per line, never joined into one shell string. */
export function formatArgv(argv: string[]): { index: number; element: string }[] {
  return argv.map((element, index) => ({ index, element }));
}

export function environmentSummary(environment: EnvironmentSetup): string {
  switch (environment.kind) {
    case "modules":
      return environment.modules.length > 0
        ? `Modules: ${environment.modules.join(", ")}`
        : "Modules: none selected";
    case "conda":
    case "venv":
      return `Python: ${environment.interpreter ?? "not set"}`;
    case "container":
      return `Container: ${environment.container_image ?? "no image"}`;
    default:
      return "No modules, conda or container setup";
  }
}

export function environmentKindLabel(kind: EnvironmentKind): string {
  switch (kind) {
    case "modules":
      return "Environment modules";
    case "conda":
      return "conda";
    case "venv":
      return "Python virtualenv";
    case "container":
      return "Container (Apptainer/Singularity)";
    default:
      return "No special environment";
  }
}

/** What a check's line says first: a check nobody could make never reads as passed. */
export function checkWord(check: PlanCheck): "Passed" | "Needs attention" | "Not checked" {
  if (check.not_checked) return "Not checked";
  return check.ok ? "Passed" : "Needs attention";
}

/** All checks of a plan in a word or two. */
export function planChecksWord(plan: RunPlan): string {
  if (!plan.checks.every((check) => check.ok)) return "needs attention";
  return plan.checks.some((check) => check.not_checked) ? "passed, except one not checked" : "passed";
}

/** Plain-language summary of a plan's result, for the panel header. */
export function planSummary(plan: RunPlan | null, entry: ServerEntry | null): string {
  if (!plan) return "No plan checked yet.";
  const server = entry?.profile.name ?? plan.profile_name;
  const words = plan.checks.map(checkWord);
  const ok = words.filter((word) => word === "Passed").length;
  const open = words.filter((word) => word === "Not checked").length;
  return `${plan.pipeline.name} on ${server} · ${ok}/${plan.checks.length} checks passed${open > 0 ? `, ${open} not checked` : ""}`;
}

/** What the user can change under Advanced before submitting a saved plan. */
export interface SubmitOptions {
  walltime: string;
  cpus_per_task: number | null;
  account: string | null;
  qos: string | null;
  /** "" explicitly requests no GPU; a value requests that GRES; null keeps the plan default. */
  gres?: string | null;
  /** The run's own node features (names joined by & or |); null keeps the model's own. */
  constraint?: string | null;
}

/** The Advanced form as the options sent for a preview and for the submission. Outer
 * whitespace is dropped from every field here, where the text is read, as the command line
 * does for its flags; the server validates what remains as it is. An empty node-features
 * field is "not set": the model's own constraint, if it has one, stays. */
export function submitOptionsFromForm(form: {
  walltime: string;
  cpus: string;
  gres: string;
  constraint: string;
}): SubmitOptions {
  const cpus = form.cpus.trim();
  const constraint = form.constraint.trim();
  return {
    walltime: form.walltime.trim(),
    cpus_per_task: cpus ? Number(cpus) : null,
    account: null,
    qos: null,
    gres: form.gres.trim(),
    constraint: constraint ? constraint : null,
  };
}

/** The complete job script the user reviews before an explicit confirm. */
export interface SubmissionPreview {
  plan_id: string;
  job_name: string;
  partition: string;
  walltime: string;
  cpus_per_task: number | null;
  gres?: string | null;
  /** The node features the script asks for (the run's own, else the model's), if any. */
  constraint?: string | null;
  script: string;
  /** The job spec written on the cluster just before the job is submitted, and where. */
  job_spec?: string | null;
  job_spec_path?: string | null;
  /** Why a built-in run has no job spec, or what the spec leaves out. */
  job_spec_note?: string;
  preview_hash: string;
  /** The registered code the script runs, read with it; absent for the plugin's own. */
  code?: CodeFacts | null;
}

/** The line above a generated script: what the job asks the scheduler for. */
export function submissionSummary(
  preview: Pick<SubmissionPreview, "partition" | "walltime" | "gres" | "constraint" | "job_name">,
): string {
  const gpu = preview.gres && preview.gres.trim() ? preview.gres : "no GPU requested";
  const features =
    preview.constraint && preview.constraint.trim() ? ` · node features: ${preview.constraint}` : "";
  return `Partition ${preview.partition} · walltime ${preview.walltime} · GPU: ${gpu}${features} · ${preview.job_name}`;
}

/** What the scheduler answered when the user confirmed the submission. */
export interface JobSubmitOutcome {
  job_id: string;
  state: string;
  queue_reason: string | null;
  plan_id: string;
  /** Why the submitted run has no job spec on the cluster; absent when it has one. */
  job_spec_note?: string | null;
}

/** Plain-language scheduler state, including the pending queue reason, and the line that
 * says why the run has no job spec when it has none. */
export function jobStateLabel(outcome: JobSubmitOutcome): string {
  const note = outcome.job_spec_note ? ` (${outcome.job_spec_note.replace(/\.$/, "")})` : "";
  if (outcome.state === "pending") {
    const waiting = "PENDING — waiting in the queue";
    return (outcome.queue_reason ? `${waiting}: ${outcome.queue_reason}` : waiting) + note;
  }
  return outcome.state.toUpperCase() + note;
}

/** A live view of a submitted run (mirrors the Rust JobWatchStatus). */
export interface JobWatchStatus {
  job_id: string;
  plan_id: string;
  job_name: string;
  state: string;
  queue_reason: string | null;
  elapsed: string | null;
  time_left: string | null;
  node: string | null;
  /** The job's exit code once it ended (sacct ExitCode); absent while live. */
  exit_code?: number | null;
}

/**
 * A scored run's `<run>/evaluation.json` (docs/spec/predictions.md): that scoring ran,
 * under which protocol, and how it went. AP numbers are not in it.
 */
export interface EvaluationRecord {
  status: "ok" | "errors" | "failed";
  error: string | null;
  protocol: string | null;
  config_sha256: string | null;
  /** The evaluation preset the run was scored under; null or absent = none recorded. */
  preset?: EvalPresetRef | null;
  created_utc: string | null;
  command: string | null;
  evaluated: string[];
  skipped: string[];
  errors: string[];
  /** A later scoring that failed and left this record and its scores as they were. */
  last_failure?: EvaluationRecord | null;
}

/** A recorded evaluation preset: its id and the SHA-256 of its locked content. */
export interface EvalPresetRef {
  id: string;
  sha256: string;
}

/** One built-in evaluation preset of the cluster's coperceive, as the chooser offers it. */
export interface EvalPresetChoice {
  id: string;
  title: string;
  summary: string;
  sha256: string;
  /** The outside protocol it approximates; null for Coperceive's own rules. */
  approximates: string | null;
  /** The preset's locked protocol keys. */
  ranking_scope: string;
  gt_scope: string;
  /** The sha256 of the preset's config as a result records it; null when not listed. */
  config_sha256?: string | null;
}

/** The cluster's presets, or none and why (`unavailable`, an older coperceive). */
export interface EvalPresetChoices {
  presets: EvalPresetChoice[];
  unavailable: string | null;
}

/**
 * Whether a preset can score a run made for this AP protocol. The job passes
 * `--protocol legacy` for a legacy run and nothing for the default one, and `eval run`
 * refuses a preset whose ranking and ground-truth scopes contradict `--protocol`
 * (coperceive/evaluation/scoring.py): so a legacy run takes only a pooled, ego-only preset.
 */
export function evalPresetFitsProtocol(preset: EvalPresetChoice, protocol: string): boolean {
  if (protocol !== "legacy") return true;
  return preset.ranking_scope === "pooled" && preset.gt_scope === "ego_only";
}

/**
 * The preset id the plan request sends: the chosen one when the run is scored and the
 * cluster listed it for this protocol, otherwise "" (and the request then has no field).
 */
export function chosenEvalPreset(
  chosen: string,
  offered: readonly EvalPresetChoice[],
  input: { scored: boolean; protocol: string },
): string {
  if (!input.scored || chosen === "") return "";
  const preset = offered.find((item) => item.id === chosen);
  return preset && evalPresetFitsProtocol(preset, input.protocol) ? preset.id : "";
}

/** The chooser's line for one preset: its id and title, marked when it is an approximation. */
export function evalPresetOptionLabel(preset: EvalPresetChoice): string {
  return `${preset.id}: ${preset.title}${preset.approximates ? " (an approximation)" : ""}`;
}

/** One line for the plan summary and the job watch. */
export function evalPresetLabel(id: string | null | undefined): string {
  return id && id.trim() !== "" ? id : "None: scored under the AP protocol alone";
}

/** The job exit code of a model run that reached a time limit or was asked to stop. */
export const EXIT_RUN_STOPPED = 4;

/** The job exit code that means "the model completed, but scoring it failed". */
export const EXIT_SCORING_FAILED = 5;

export interface ScoringSummary {
  headline: string;
  /** Lines under the headline; the protocol is always one of them when known. */
  detail: string[];
  /** True when scoring itself did not succeed (not when the model failed). */
  failed: boolean;
  /** The job ended with exit 5: the model is fine, only scoring failed. */
  modelFinished: boolean;
}

/**
 * What the job watch says about scoring once a job that scores its run has ended:
 * `record` is its evaluation.json (undefined while being read, null when absent).
 * Exit 5 is "Model finished, scoring failed" with the record's error, never a model
 * failure; a model failure (any other non-zero exit, a timeout) keeps its own panel.
 * A scoring that failed after an earlier one replaced nothing: both are said, and the
 * facts are the earlier one's.
 * No AP number is shown here: the pooled AP of a run is what `eval report` prints.
 */
export function scoringSummary(input: {
  evaluate: boolean;
  state: string;
  exitCode?: number | null;
  record: EvaluationRecord | null | undefined;
}): ScoringSummary | null {
  const { evaluate, state, exitCode, record } = input;
  if (!evaluate || isJobActive(state)) return null;
  const modelFinished = state === "failed" && exitCode === EXIT_SCORING_FAILED;
  if (record === undefined) {
    return { headline: "Reading the scoring record…", detail: [], failed: false, modelFinished };
  }
  const detail = (lines: Array<string | null | undefined>) =>
    lines.filter((line): line is string => typeof line === "string" && line.trim() !== "");
  const facts = record
    ? [
        record.protocol ? `AP protocol: ${record.protocol}` : "AP protocol: not recorded",
        record.preset
          ? `Evaluation preset: ${record.preset.id} (sha256 ${record.preset.sha256.slice(0, 12)})`
          : null,
        `${record.evaluated.length} scene${record.evaluated.length === 1 ? "" : "s"} scored` +
          (record.skipped.length ? `, ${record.skipped.length} skipped` : "") +
          (record.errors.length ? `, ${record.errors.length} failed to score` : ""),
      ]
    : [];
  const reason = (failed: EvaluationRecord) => [
    failed.error ?? `Scoring status: ${failed.status}.`,
    ...failed.errors.slice(0, 5),
  ];
  const kept = `The earlier scores are still there, from ${record?.created_utc ?? "an unknown date"}:`;
  if (modelFinished) {
    return {
      headline: "Model finished, scoring failed.",
      detail: detail([
        ...(!record
          ? [
              "No evaluation.json was written (the run left no run.json to score, or the job was asked to stop before the run was scored); the stderr tail below says why.",
            ]
          : record.last_failure
            ? [...reason(record.last_failure), kept]
            : record.status === "ok"
              ? ["This job's scoring did not start or did not end; the stderr tail below says why.", kept]
              : reason(record)),
        ...facts,
      ]),
      failed: true,
      modelFinished,
    };
  }
  if (!record) {
    return state === "completed"
      ? { headline: "Not scored: the job wrote no evaluation.json.", detail: [], failed: true, modelFinished }
      : {
          headline: "Not scored: the model did not finish, so the job did not score it.",
          detail: [],
          failed: false,
          modelFinished,
        };
  }
  if (record.last_failure) {
    return {
      headline: "The last scoring failed. The earlier scores are still there.",
      detail: detail([...reason(record.last_failure), kept, ...facts]),
      failed: true,
      modelFinished,
    };
  }
  // A job that is asked to stop scores nothing; one whose run reached --run-timeout does.
  const stopped = exitCode === EXIT_RUN_STOPPED || state === "cancelled" || state === "timeout";
  if (record.status === "ok" && stopped) {
    return {
      headline: "The run stopped early. It has scores, perhaps from an earlier job.",
      detail: detail([
        `Scored at ${record.created_utc ?? "an unknown date"}. A job that was asked to stop is not scored: then these scores are older and leave out the scenes this job finished.`,
        ...facts,
      ]),
      failed: false,
      modelFinished,
    };
  }
  if (record.status === "ok") {
    return {
      headline: state === "completed" ? "Scored." : "The model's finished scenes were scored.",
      detail: detail([
        ...facts,
        "Per-scene AP is in each scene's metrics.json; the run's pooled AP is what coperceive eval report prints.",
      ]),
      failed: false,
      modelFinished,
    };
  }
  return {
    headline: record.status === "errors" ? "Scoring had errors." : "Scoring failed.",
    detail: detail([record.error, ...record.errors.slice(0, 5), ...facts]),
    failed: true,
    modelFinished,
  };
}

/** A bounded tail of one log stream. */
export interface JobLogTail {
  job_id: string;
  stream: string;
  lines: number;
  text: string;
  truncated: boolean;
}

/** The scheduler's answer to an explicit cancel. */
export interface JobCancelResult {
  job_id: string;
  state: string;
  queue_reason: string | null;
}

/** Terminal states never poll again. */
export function isJobActive(state: string): boolean {
  return state === "pending" || state === "running";
}

/** Plain-language live state, including the pending reason and timings. */
export function jobWatchLabel(status: JobWatchStatus): string {
  const base = status.state.toUpperCase();
  if (status.state === "pending") {
    const queue = status.queue_reason ? ` — waiting in the queue: ${status.queue_reason}` : " — waiting in the queue";
    return `PENDING${queue}`;
  }
  const parts = [base];
  if (status.elapsed) parts.push(`${status.elapsed} elapsed`);
  if (status.time_left && isJobActive(status.state)) parts.push(`${status.time_left} left`);
  return parts.join(" · ");
}

/** Poll only while the job can still change; never in a tight loop. */
export function shouldPollJob(state: string | null): boolean {
  return state !== null && isJobActive(state);
}

/** Latest progress counters from the pipeline's `{"type":"progress"}` lines. */
export interface PredictionProgress {
  scenes_done: number | null;
  scenes_total: number | null;
  frames_done: number | null;
  frames_total: number | null;
}

export interface LatestPrediction {
  agent_id: string;
  source: string;
  time_us: number;
}

export interface PredictionSourceCount {
  source: string;
  boxes: number;
}

/** One bounded read of the streamed predictions file. */
export interface PredictionTail {
  offset: number;
  size: number;
  boxes: number;
  sources: PredictionSourceCount[];
  progress: PredictionProgress | null;
  idle: boolean;
  latest: LatestPrediction | null;
}

/** The pipeline's own final report (docs/spec/pipeline-output.md). */
export interface MetricsReport {
  run: unknown;
  outputs: unknown;
  metrics: unknown;
  notes: string | null;
  raw: string;
}

/** What `Open predictions` imported and the viewer link it opens. */
export interface ImportedPredictions {
  run_id: string;
  scenes: string[];
  predictions_root: string;
  url: string;
}

export function progressLabel(progress: PredictionProgress | null): string {
  if (!progress) return "";
  const parts: string[] = [];
  if (progress.scenes_done !== null || progress.scenes_total !== null) {
    parts.push(`scenes ${progress.scenes_done ?? 0}/${progress.scenes_total ?? "?"}`);
  }
  if (progress.frames_done !== null || progress.frames_total !== null) {
    parts.push(`frames ${progress.frames_done ?? 0}/${progress.frames_total ?? "?"}`);
  }
  return parts.join(" · ");
}

/** Flatten the pipeline report's free-form metrics/outputs into table rows. */
export function metricsRows(report: MetricsReport): { label: string; value: string }[] {
  const rows: { label: string; value: string }[] = [];
  const run = report.run;
  if (run && typeof run === "object") {
    for (const key of ["model", "checkpoint"]) {
      const value = (run as Record<string, unknown>)[key];
      if (typeof value === "string" && value) rows.push({ label: key, value });
    }
  }
  if (report.metrics && typeof report.metrics === "object") {
    for (const [key, value] of Object.entries(report.metrics as Record<string, unknown>)) {
      rows.push({ label: key, value: typeof value === "string" ? value : String(value) });
    }
  }
  if (Array.isArray(report.outputs)) {
    for (const output of report.outputs) {
      if (!output || typeof output !== "object") continue;
      const item = output as Record<string, unknown>;
      const source = typeof item.source === "string" ? item.source : "output";
      const agent = typeof item.agent_id === "string" ? item.agent_id : "?";
      const boxes = typeof item.boxes === "number" ? item.boxes : "?";
      rows.push({ label: `${agent}/${source}`, value: `${boxes} boxes` });
    }
  }
  return rows;
}

/** Whether a failed job is a built-in model run that stopped early and kept its finished scenes. */
function runStopped(exitCode?: number | null, builtin = false): boolean {
  return builtin && exitCode === EXIT_RUN_STOPPED;
}

/** The line above the stderr tail of a failed run. */
export function failureHeadline(exitCode?: number | null, builtin = false): string {
  return runStopped(exitCode, builtin)
    ? "The model run stopped before every scene was done: it reached a time limit or was cancelled."
    : "Run failed.";
}

/** The single next action shown after a failed run. */
export function failureNextAction(exitCode?: number | null, builtin = false): string {
  if (runStopped(exitCode, builtin)) {
    return 'The finished scenes are kept. In Run history, choose "Re-run with same plan" to run only the missing ones.';
  }
  return "Open the stderr tail above, fix the reported cause (checkpoint, environment, or split), then submit a new run from this plan.";
}

/** One submitted run in the history table. */
export interface RunHistoryEntry {
  job_id: string;
  plan_id: string;
  state: string;
  active: boolean;
  elapsed: string | null;
  time_limit: string | null;
  partition: string | null;
  started: string | null;
  ended: string | null;
  plan_available: boolean;
  /** The protocol the saved plan records; old plans are `default`. */
  eval_protocol?: string;
}

/** Seconds in a Slurm duration ("[D-]HH:MM:SS", "MM:SS"), or null. */
export function slurmSeconds(value: string | null): number | null {
  if (!value) return null;
  const match = /^(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)$/.exec(value.trim());
  if (!match) return null;
  const [, days, hours, minutes, seconds] = match;
  return Number(days ?? 0) * 86400 + Number(hours ?? 0) * 3600 + Number(minutes) * 60 + Number(seconds);
}

/** The form's walltime for a plan: the CLI's own estimate, never a fixed default. */
export function defaultWalltime(plan: Pick<RunPlan, "time_estimate"> | null): string {
  return plan?.time_estimate ?? "";
}

/** Why the walltime cannot be submitted (checked before the preview), or null. With no
 * discovered partition limit nothing is refused; the server checks it again. */
export function walltimeProblem(
  walltime: string,
  plan: Pick<RunPlan, "time_estimate" | "partition_max_time"> | null,
): string | null {
  const text = walltime.trim();
  if (!text) {
    return "Enter the walltime for this run: the plan has no time estimate.";
  }
  const limit = plan?.partition_max_time ?? null;
  const wanted = slurmSeconds(text);
  const max = slurmSeconds(limit);
  if (limit && wanted !== null && max !== null && wanted > max) {
    return `The walltime ${text} is longer than the partition's time limit ${limit}; enter ${limit} or less.`;
  }
  return null;
}

/** Plain-language state for a history row. */
export function historyStateLabel(entry: RunHistoryEntry): string {
  if (entry.state === "pending") return "PENDING";
  if (entry.state === "running") return "RUNNING";
  return entry.state.toUpperCase();
}

/** Re-run is possible only while the saved plan is still on the server. */
export function historyCanRerun(entry: RunHistoryEntry): boolean {
  return entry.plan_available;
}

function reproText(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function reproObject(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" ? (value as Record<string, unknown>) : null;
}

/** What each field of a card's `unknown` list means, in plain language. */
export const REPRO_UNKNOWN_PHRASES: Readonly<Record<string, string>> = {
  "dataset.id": "The dataset name was not recorded.",
  "dataset.version": "The dataset version was not recorded.",
  "dataset.manifest_sha256": "The dataset manifest hash was not recorded.",
  "split.name": "The split name was not recorded.",
  "split.scene_ids": "The scene list was not recorded.",
  "split.split_file_sha256": "The split file hash was not recorded.",
  "pipeline.name": "The pipeline name was not recorded.",
  "pipeline.registration_sha256": "The pipeline registration hash was not recorded.",
  "checkpoint.file_name": "The checkpoint file name was not recorded.",
  "checkpoint.sha256": "The checkpoint hash was not recorded.",
  "checkpoint.size_bytes": "The checkpoint size was not recorded.",
  "code.git_commit": "The code version was not recorded.",
  "coperceive.git_commit": "The coperceive git commit was not recorded.",
  "environment.python": "The Python version was not captured.",
  "environment.pip_freeze_sha256": "The package list hash was not captured.",
  "environment.container_image_digest": "The container digest was not recorded.",
  "environment.cuda": "The CUDA version was not captured.",
  "environment.driver": "The driver version was not captured.",
  "environment.modules": "The module list was not recorded.",
  "resources.gpus": "The requested GPUs were not recorded.",
  "resources.time": "The requested time limit was not recorded.",
  "resources.memory": "The requested memory was not recorded.",
  metrics: "coperceive has not scored this run yet, so the card has no score.",
  predictions_sha256: "The predictions file hash was not recorded.",
};

/** Plain-language lines for the repro-card preview. */
export function reproPreviewLines(card: Record<string, unknown>): { included: string[]; missing: string[] } {
  const datasetObj = reproObject(card.dataset);
  const datasetId = reproText(datasetObj?.id);
  const datasetVersion = reproText(datasetObj?.version);
  const dataset = datasetId
    ? `Dataset ${datasetId}${datasetVersion ? ` ${datasetVersion}` : ""}.`
    : "The dataset name was not recorded.";
  const splitObj = reproObject(card.split);
  const sceneIds = Array.isArray(splitObj?.scene_ids) ? splitObj.scene_ids : [];
  const scenes = sceneIds.length;
  const splitName = reproText(splitObj?.name);
  const split = splitName
    ? `Split ${splitName}, ${scenes} scene${scenes === 1 ? "" : "s"}.`
    : scenes
      ? `Split name was not recorded. ${scenes} scene${scenes === 1 ? "" : "s"} are listed.`
      : "The split was not recorded.";
  const pipelineName = reproText(reproObject(card.pipeline)?.name);
  const pipeline = pipelineName ? `Pipeline ${pipelineName}.` : "The pipeline name was not recorded.";
  const checkpointObj = reproObject(card.checkpoint);
  const checkpointName = reproText(checkpointObj?.file_name);
  const checkpoint = checkpointName
    ? `Checkpoint ${checkpointName}${reproText(checkpointObj?.sha256) ? ", with its hash." : "."}`
    : "The checkpoint file name was not recorded.";
  const codeCommit = reproText(reproObject(card.code)?.git_commit);
  const code = codeCommit
    ? `Code version ${codeCommit.slice(0, 12)}.`
    : "The code version was not recorded.";
  const appVersion = reproText(reproObject(card.coperceive)?.version);
  const version = appVersion ? `coperceive ${appVersion}.` : "The coperceive version was not recorded.";
  const python = reproText(reproObject(card.environment)?.python);
  const environment = python
    ? `Python ${python}.`
    : "The environment was not captured for this run.";
  const scores = card.metrics
    ? "Scores are the ones coperceive computed for this run."
    : "coperceive has not scored this run yet, so the card has no score.";
  const missing: string[] = [];
  const unknownFields = Array.isArray(card.unknown) ? card.unknown : [];
  for (const field of unknownFields) {
    if (typeof field !== "string") continue;
    const phrase = REPRO_UNKNOWN_PHRASES[field] ?? `${field} was not recorded.`;
    if (!missing.includes(phrase)) missing.push(phrase);
  }
  return {
    included: [dataset, split, pipeline, checkpoint, code, version, environment, scores],
    missing,
  };
}

/** A compact "elapsed / limit" column. */
export function historyTiming(entry: RunHistoryEntry): string {
  const elapsed = entry.elapsed ? `${entry.elapsed} elapsed` : "";
  const limit = entry.time_limit ? `${entry.time_limit} limit` : "";
  return [elapsed, limit].filter(Boolean).join(" · ") || "—";
}
