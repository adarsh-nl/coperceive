// SPDX-License-Identifier: Apache-2.0
/**
 * A robustness sweep as one Slurm job array, from the app.
 *
 * The cluster's own `coperceive robustness sweep ... --slurm --slurm-array` writes the
 * array; the app shows that command, then the limits, script and task map it wrote, and
 * the command line that shows each task's state on the server. This module holds the data
 * and the rules; `SweepArray.tsx` draws them.
 */
import { isTauriEnvironment } from "./clusterDatasets";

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
}

/** A sweep's run id: `sweep-<seconds>`, made once when the sweep is first written. */
export function newSweepRunId(now: number = Date.now()): string {
  return `sweep-${Math.floor(now / 1000)}`;
}

/** Values typed with commas or spaces between them. */
export function splitValues(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((value) => value.trim())
    .filter(Boolean);
}

export function requestFromForm(form: SweepForm, runId: string): SweepArrayRequest {
  const axes: Record<string, string[]> = {};
  for (const axis of SWEEP_AXES) {
    const values = splitValues(form.axes[axis.name] ?? "");
    if (values.length > 0) axes[axis.name] = values;
  }
  return {
    run_id: runId,
    manifest: form.manifest,
    model: form.model,
    scenes: form.scenes.trim(),
    scene_ids: form.sceneIds
      .split(",")
      .map((id) => id.trim())
      .filter(Boolean),
    raw_root: form.rawRoot.trim(),
    options: form.options
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean),
    plugin_python: form.pluginPython.trim(),
    axes,
    seeds: splitValues(form.seeds),
    limit: form.limit,
    gres: form.gres.trim(),
    constraint: form.constraint.trim(),
  };
}

/** How many cells the request makes: the product of the value counts, times the seeds. */
export function cellCount(request: SweepArrayRequest): number {
  const counts = Object.values(request.axes).map((values) => values.length);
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
  if (!request.manifest || !request.model) problems.push("Choose a model from the cluster's list.");
  if (!request.scenes) problems.push("Give the prepared scenes folder on the cluster.");
  if (Object.keys(request.axes).length === 0) problems.push("Give values for at least one fault field.");
  if (request.seeds.length === 0) problems.push("Give at least one seed, for example 0.");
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
 * The command that shows each task's state on the server: `robustness status` of the same
 * coperceive command the array was written with, for the sweep's `--out` and its run id (the
 * last folder of `--out`, where the app puts a sweep). It reads the array's record and asks
 * the scheduler.
 */
export function statusCommand(plan: Pick<SweepArrayPlan, "command" | "out">): string {
  const at = plan.command.indexOf(" robustness sweep ");
  const program = at > 0 ? plan.command.slice(0, at) : "coperceive";
  const runId = plan.out.slice(plan.out.lastIndexOf("/") + 1);
  return [program, ["robustness", "status", "--out", plan.out, "--run-id", runId].map(shellWord).join(" ")].join(" ");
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
