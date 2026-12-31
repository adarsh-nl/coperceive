// SPDX-License-Identifier: Apache-2.0
/**
 * A robustness sweep as one Slurm job array, from the app.
 *
 * The cluster's own `coperceive robustness sweep ... --slurm --slurm-array` writes the
 * array; the app shows that command, then the limits, script and task map it wrote, and
 * the command line that shows each task's state on the server. This module holds the data
 * and the rules; `SweepArray.tsx` draws them.
 *
 * A sweep over several models is the same request with `models`, whose command is
 * `coperceive experiment grid` (`src-tauri/src/sweep_grid.rs`).
 *
 * Both take faults of single agents (`agents`), which the viewer's fault studio fills in; a
 * sweep of one model also takes a repair.
 */
import { AGENT_FIELDS, AXES, calibrationField } from "../viewer/faultStudio";
import { isTauriEnvironment } from "./clusterDatasets";
import type { RepairChoice } from "./runPlan";

/** The fields a sweep can vary, in coperceive's order, with their units. */
export const SWEEP_AXES: ReadonlyArray<{ name: string; label: string; unit: string }> = [
  { name: "latency_frames", label: "Latency", unit: "frames" },
  { name: "latency_ms", label: "Latency", unit: "ms" },
  { name: "packet_loss", label: "Packet loss", unit: "fraction" },
  { name: "pose_noise_xy", label: "Pose noise (x, y)", unit: "m" },
  { name: "pose_noise_yaw", label: "Pose noise (yaw)", unit: "deg" },
  { name: "max_agents", label: "Agents at most", unit: "agents" },
  { name: "agent_dropout", label: "Agent dropout", unit: "fraction" },
];
export const ARRAY_LIMIT_MAX = 8;
/** coperceive's own cell cap (`--max-cells`, default 64). */
export const MAX_CELLS = 64;

/** One model of a sweep over models: its key in the manifest and its own checkpoint file. */
export interface GridModel {
  key: string;
  /** An absolute path on the cluster; "" for a model that takes none. */
  checkpoint: string;
}

/** Where a fault of one agent is in coperceive's fault spec: the keys inside the agent's block. */
export interface AgentFault {
  agent: string;
  path: string[];
}

/** A fault of one agent with its values, as the request has it. */
export interface AgentAxis extends AgentFault {
  values: string[];
}

/** The same in the form: its values as typed. */
export interface AgentRow extends AgentFault {
  values: string;
}

/**
 * One sweep. Without `models` it is a robustness sweep of `model`. With `models` it compares
 * them: `run_id` is `grid-<seconds>`, `plugin` the plugin's name in the cluster's list,
 * `model` the first of the models, and `axes` and `seeds` may be empty.
 */
export interface SweepArrayRequest {
  run_id: string;
  manifest: string;
  model: string;
  scenes: string;
  scene_ids: string[];
  raw_root: string;
  options: string[];
  plugin_python: string;
  axes: Record<string, string[]>;
  seeds: string[];
  limit: number;
  gres: string;
  constraint: string;
  /** Faults of single agents; absent when there are none. */
  agents?: AgentAxis[];
  /** The repair every cell's poses go through; a sweep over models has none. */
  repair?: RepairChoice;
  models?: GridModel[];
  plugin?: string;
  /** Only in the submission of a sweep over models: `files_sha256` of the written plan. */
  files_sha256?: string;
}

export interface ArrayLimits {
  /** The three lines coperceive printed first, as printed. */
  lines: string[];
  job_name: string;
  tasks: number;
  at_once: number;
  time_limit: string;
  bound: string;
}

export interface ArrayCell {
  index: number;
  run_id: string;
  argv: string[];
}

export interface SweepArrayPlan {
  command: string;
  out: string;
  limits: ArrayLimits;
  script: string;
  task_map: string;
  cells: ArrayCell[];
  job_id: string | null;
  /** The `warning: ...` lines coperceive printed, as printed. */
  warnings: string[];
  /** For a sweep over models: SHA-256 of the script and the task map shown. */
  files_sha256?: string;
}

/** The models the form compares, all of one plugin (`sweepModels.ts` holds the rules). */
export interface ModelComparison {
  plugin: string;
  /** Only models trained on this dataset are listed; "" for every model. */
  dataset: string;
  /** The keys of the chosen models, in the list's order. */
  chosen: string[];
  /** The checkpoint path typed for each model. */
  checkpoints: Record<string, string>;
}

/** What the form holds, as typed. */
export interface SweepForm {
  manifest: string;
  model: string;
  scenes: string;
  sceneIds: string;
  rawRoot: string;
  options: string;
  pluginPython: string;
  axes: Record<string, string>;
  seeds: string;
  limit: number;
  gres: string;
  constraint: string;
  /** Faults of single agents, filled in from the viewer's fault studio. */
  agents?: AgentRow[];
  /** The repair method's name; not used while several models are compared. */
  repair?: string;
  /** Its options, one `key=value` per line. */
  repairOptions?: string;
  /** Set while the form compares several models; the form's `model` is then not used. */
  comparison?: ModelComparison | null;
}

/** A sweep's run id: `sweep-<seconds>`, made once when the sweep is first written. */
export function newSweepRunId(now: number = Date.now()): string {
  return `sweep-${Math.floor(now / 1000)}`;
}

/** Whether a run id is that of a sweep over models, or of one of its cells. */
export const isGridId = (runId: string): boolean => runId.startsWith("grid-");

/** Values typed with commas or spaces between them. */
export function splitValues(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((value) => value.trim())
    .filter(Boolean);
}

const typedLines = (text: string): string[] =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

/** What a fault of one agent is called on the page: the agent, the fault and its unit. */
export function agentAxisLabel(agent: string, path: readonly string[]): string {
  const [name, sensor, part, axis] = path;
  const field = AGENT_FIELDS.find((item) => item.key === name);
  if (field && path.length === 1) return `${agent}: ${field.label} (${field.unit})`;
  if (name === "sensor_dropout" && path.length === 2) return `${agent}: Dropout of ${sensor} (fraction, 0 to 1)`;
  const known = AXES.find((item) => item === axis);
  if (name === "lidar_calibration" && path.length === 4 && known && (part === "offset" || part === "drift_per_s")) {
    const { label, unit } = calibrationField(part, known);
    return `${agent}: ${label} of ${sensor} (${unit})`;
  }
  return `${agent}: ${path.join(" ")}`;
}

export function requestFromForm(form: SweepForm, runId: string): SweepArrayRequest {
  const axes: Record<string, string[]> = {};
  for (const axis of SWEEP_AXES) {
    const values = splitValues(form.axes[axis.name] ?? "");
    if (values.length > 0) axes[axis.name] = values;
  }
  const request: SweepArrayRequest = {
    run_id: runId,
    manifest: form.manifest,
    model: form.model,
    scenes: form.scenes.trim(),
    scene_ids: form.sceneIds
      .split(",")
      .map((id) => id.trim())
      .filter(Boolean),
    raw_root: form.rawRoot.trim(),
    options: typedLines(form.options),
    plugin_python: form.pluginPython.trim(),
    axes,
    seeds: splitValues(form.seeds),
    limit: form.limit,
    gres: form.gres.trim(),
    constraint: form.constraint.trim(),
  };
  const { agents = [], comparison } = form;
  if (agents.length > 0) {
    request.agents = agents.map(({ agent, path, values }) => ({ agent, path, values: splitValues(values) }));
  }
  if (!comparison) {
    const repair = { name: (form.repair ?? "").trim(), options: typedLines(form.repairOptions ?? "") };
    return repair.name || repair.options.length > 0 ? { ...request, repair } : request;
  }
  const models = comparison.chosen.map((key) => ({ key, checkpoint: (comparison.checkpoints[key] ?? "").trim() }));
  return {
    ...request,
    run_id: runId.replace(/^sweep-/, "grid-"),
    model: models[0]?.key ?? "",
    models,
    plugin: comparison.plugin,
  };
}

/** The request of the submission: for a sweep over models it names the files that were shown. */
export function submissionRequest(request: SweepArrayRequest, plan: SweepArrayPlan): SweepArrayRequest {
  return plan.files_sha256 ? { ...request, files_sha256: plan.files_sha256 } : request;
}

/** The values of every fault field of the request, those of single agents included. */
const valueLists = ({ axes, agents = [] }: SweepArrayRequest): string[][] => [
  ...Object.values(axes),
  ...agents.map((axis) => axis.values),
];

/** How many cells the request makes; models without a fault field are one cell each, with no seed. */
export function cellCount(request: SweepArrayRequest): number {
  const counts = valueLists(request).map((values) => values.length);
  if (request.models && counts.length === 0) return request.models.length;
  if (request.models) counts.push(request.models.length);
  if (counts.length === 0) return 0;
  return counts.reduce((product, count) => product * count, 1) * request.seeds.length;
}

/**
 * What the form still needs before the command can be shown, in plain words. The app's
 * renderer and coperceive check every value again; this only keeps an empty form from
 * asking the cluster.
 */
export function formProblems(request: SweepArrayRequest): string[] {
  const problems: string[] = [];
  const lists = valueLists(request);
  const fields = lists.length;
  if (request.models && request.models.length < 2) problems.push("Choose at least two models to compare.");
  else if (!request.manifest || !request.model) problems.push("Choose a model from the cluster's list.");
  if (!request.scenes) problems.push("Give the prepared scenes folder on the cluster.");
  if (!request.models && fields === 0) problems.push("Give values for at least one fault field.");
  for (const { agent, path, values } of request.agents ?? []) {
    if (values.length > 0) continue;
    problems.push(`${agentAxisLabel(agent, path)} has no value. Give at least one, or remove the field.`);
  }
  if (request.repair && !request.repair.name) {
    problems.push("Name the repair method the options are for, or remove the options.");
  }
  if (request.models && lists.filter((values) => values.length > 1).length > 1) {
    problems.push(
      "Compare models with several values for at most one fault field. For more fields, write a grid file and run " +
        "coperceive experiment grid on the cluster.",
    );
  }
  if (request.models && request.agents?.some(({ path }) => path[0] === "lidar_calibration")) {
    problems.push(
      "Comparing models has no LiDAR calibration faults: remove those fields, or make one sweep per model.",
    );
  }
  if ((!request.models || fields > 0) && request.seeds.length === 0) problems.push("Give at least one seed, for example 0.");
  if (!(Number.isInteger(request.limit) && request.limit >= 1 && request.limit <= ARRAY_LIMIT_MAX)) {
    problems.push(`Choose 1 to ${ARRAY_LIMIT_MAX} tasks running at once.`);
  }
  const cells = cellCount(request);
  if (cells > MAX_CELLS) {
    problems.push(`The sweep has ${cells} cells, more than coperceive's limit of ${MAX_CELLS}. Use fewer values.`);
  }
  return problems;
}

/** One word for a POSIX shell: as it is when it is plain, else in single quotes. */
export function shellWord(word: string): string {
  return /^[A-Za-z0-9_./=:-]+$/.test(word) ? word : `'${word.replaceAll("'", "'\\''")}'`;
}

/**
 * The command that shows each task's state on the server: `robustness status`, or for a sweep
 * over models `experiment grid-status`, of the same coperceive command the array was written
 * with. The run id is the last folder of `--out`, where the app puts a sweep.
 */
export function statusCommand(plan: Pick<SweepArrayPlan, "command" | "out">): string {
  const runId = plan.out.slice(plan.out.lastIndexOf("/") + 1);
  const grid = isGridId(runId);
  const at = plan.command.indexOf(grid ? " experiment grid " : " robustness sweep ");
  const program = at > 0 ? plan.command.slice(0, at) : "coperceive";
  const words = grid ? ["experiment", "grid-status"] : ["robustness", "status"];
  return [program, [...words, "--out", plan.out, "--run-id", runId].map(shellWord).join(" ")].join(" ");
}

/** The note for a submission whose limits differ from the ones confirmed. */
export function changedLimitsNote(shown: ArrayLimits, submitted: ArrayLimits): string | null {
  if (shown.lines.join("\n") === submitted.lines.join("\n")) return null;
  return (
    "coperceive planned the sweep again when it submitted it, and the limits changed from the ones " +
    `you confirmed (for example the manifest on the server was edited): ${submitted.lines.join(" ")} ` +
    "If you do not want this array, cancel it on the server with scancel and its job id."
  );
}

async function invoke<T>(command: string, args: Record<string, unknown>): Promise<T> {
  if (!isTauriEnvironment()) throw new Error("Sweeps on a cluster are only available in the desktop app.");
  const { invoke: tauriInvoke } = await import("@tauri-apps/api/core");
  return await tauriInvoke<T>(command, args);
}

export function sweepArrayCommand(profileId: string, request: SweepArrayRequest, submit: boolean): Promise<string> {
  return invoke<string>("sweep_array_command", { profileId, request, submit });
}

export function sweepArrayWrite(profileId: string, request: SweepArrayRequest, command: string): Promise<SweepArrayPlan> {
  return invoke<SweepArrayPlan>("sweep_array_write", { profileId, request, command });
}

export function sweepArraySubmit(profileId: string, request: SweepArrayRequest, command: string): Promise<SweepArrayPlan> {
  return invoke<SweepArrayPlan>("sweep_array_submit", { profileId, request, command });
}
