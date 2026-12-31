// SPDX-License-Identifier: Apache-2.0
/**
 * A submitted sweep's results side: each task's state, the results matrix of the cells by
 * their fault values, a finished cell's run opened in the viewer, and the submitted sweeps
 * kept on this computer. `SweepResultsView.tsx` draws them.
 *
 * Everything shown about a task comes from what the command line reads too: the task map
 * the cluster's coperceive wrote (each cell's run id and `--perturb=` text) and the
 * scheduler's answer to the questions `coperceive robustness status` asks, read by the app's
 * job watcher by the same rule (one vector file holds the two readers equal).
 */
import { isTauriEnvironment } from "./clusterDatasets";
import { readFaultText } from "./experimentBuilder";
import type { ImportedPredictions } from "./runPlan";
import {
  SWEEP_AXES,
  agentAxisLabel,
  isGridId,
  type AgentFault,
  type ArrayCell,
  type SweepArrayPlan,
  type SweepArrayRequest,
} from "./sweepArrayPlan";

/** The shared job states (`JobState` in coperceive/hpc/scheduler.py and in the app). */
export type TaskStateName = "pending" | "running" | "completed" | "failed" | "cancelled" | "unknown";

/** The states in `JobState`'s order, the order `coperceive robustness status` counts them in. */
export const TASK_STATE_ORDER: TaskStateName[] = ["pending", "running", "completed", "failed", "cancelled", "unknown"];

export interface ArrayTaskState {
  index: number;
  state: TaskStateName;
  /** The scheduler's own word; null when neither the queue nor the accounting lists the task. */
  reported: string | null;
}

export interface ArrayTasksWatch {
  job_id: string;
  tasks: ArrayTaskState[];
  /** The programs that gave no answer: "sacct", "squeue". */
  unanswered: string[];
}

/**
 * A task's state in words, as `coperceive robustness status` prints it for the cell (the
 * shared state, then the scheduler's own word when it says more), in sentence case.
 */
export function taskStateText(task: ArrayTaskState | undefined, submitted: boolean): string {
  if (!submitted) return "Not submitted";
  if (!task) return "Not asked yet";
  const word = task.state.charAt(0).toUpperCase() + task.state.slice(1);
  if (task.reported === null) return `${word} (the scheduler lists no such task)`;
  if (task.reported.toLowerCase() !== task.state) return `${word} (the scheduler says ${task.reported})`;
  return word;
}

/**
 * The count line `coperceive robustness status` prints after the cells (`pending 1, running
 * 2`), said when a refresh has read the states.
 */
export function taskCountLine(watch: ArrayTasksWatch): string {
  const counts = new Map<TaskStateName, number>();
  for (const task of watch.tasks) counts.set(task.state, (counts.get(task.state) ?? 0) + 1);
  const words = TASK_STATE_ORDER.filter((name) => counts.has(name)).map((name) => `${name} ${counts.get(name)}`);
  return `Task states read for job array ${watch.job_id}: ${words.join(", ")}.`;
}

/**
 * What a missing answer means for the states shown: the note `coperceive robustness status`
 * prints, and only that one. A silent accounting (`sacct`) leaves a task that has left the
 * queue unknown. A failed queue question (`squeue`) says nothing: the queue no longer knows
 * an array that has ended ("Invalid job id specified"), so it fails for every finished
 * sweep, and the accounting's states are then the answer.
 */
export function unansweredNotes(watch: ArrayTasksWatch): string[] {
  if (!watch.unanswered.includes("sacct")) return [];
  return ["sacct gave no answer: a task that has left the queue shows as unknown, whatever its result."];
}

/** Only a completed task's run has come home and can be opened. */
export function canOpenCell(task: ArrayTaskState | undefined): boolean {
  return task?.state === "completed";
}

/** A cell's run copied into the app and shown in the viewer, and whether it is scored. */
export interface OpenedSweepCell {
  run: ImportedPredictions;
  /** Whether a copied scene has the scores (`metrics.json`) the Failures section reads. */
  scored: boolean;
}

/**
 * What the page says after Open run. An array task runs the model only; its cell is scored
 * by the scoring job of Score the cells… or by the sweep command run once more without the
 * Slurm flags, and only then has failure groups.
 */
export function openedCellNote(opened: OpenedSweepCell): string {
  const shown = `Opened run ${opened.run.run_id} in the viewer.`;
  if (opened.scored) return `${shown} Its failure groups are in the viewer's Failures section.`;
  if (isGridId(opened.run.run_id)) {
    return (
      `${shown} It has no scores, so the viewer's Failures section has no failure groups for it. A task of a ` +
      "sweep over models scores its run itself: the task's log in ~/logs on the server says why it did not."
    );
  }
  return (
    `${shown} This run is not scored yet, so the viewer's Failures section has no failure groups for it. ` +
    "To score the cells, choose Score the cells… once every task has completed, or run the sweep command " +
    "once more without the Slurm flags on the cluster, then open the run again."
  );
}

const isBlock = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

// A fault of one agent has the key `["<agent id>","<path>",...]`; a shared field its own name.
const isAgentKey = (name: string): boolean => name.startsWith("[");

/** Adds every number under an agent's block to `values`; false when something else is there. */
function readAgentFaults(block: unknown, path: string[], values: Record<string, string>): boolean {
  if (typeof block === "number") {
    values[JSON.stringify(path)] = String(block);
    return true;
  }
  return isBlock(block) && Object.entries(block).every(([key, inner]) => readAgentFaults(inner, [...path, key], values));
}

/** The numbers of the JSON form; null when it holds anything that is no number. */
function jsonFaultValues(text: string): Record<string, string> | null {
  const read = readFaultText(text);
  if ("error" in read) return null;
  const { format: _format, format_version: _version, agents, ...shared } = read.fault;
  const values: Record<string, string> = {};
  for (const [name, value] of Object.entries(shared)) {
    if (typeof value !== "number") return null;
    values[name] = String(value);
  }
  return readAgentFaults(agents, [], values) ? values : null;
}

/**
 * The numbers of coperceive's own fault text, `latency_frames=0,pose_noise_xy=0.5,seed=0` or
 * the JSON it writes when there are faults of single agents; null for any other text.
 */
export function faultValues(text: string): Record<string, string> | null {
  if (text.startsWith("{")) return jsonFaultValues(text);
  const values: Record<string, string> = {};
  for (const pair of text.split(",")) {
    const found = /^([a-z][a-z_]*)=([^=,\s]+)$/.exec(pair);
    if (!found || found[1] in values) return null;
    values[found[1]] = found[2];
  }
  return values;
}

/**
 * A cell's fault values from its `--perturb=` argument as coperceive wrote it, and its model
 * from `--model=`, which only a sweep over models has. Only read, never written: the text has
 * one producer, coperceive's fault spec. Null when the cell has neither argument or its text is
 * in another form: the matrix is then not drawn.
 */
export function cellValues(cell: ArrayCell): Record<string, string> | null {
  const words = cell.argv.filter((argument) => argument.startsWith("--perturb="));
  const models = cell.argv.filter((argument) => argument.startsWith("--model="));
  const values: Record<string, string> = {};
  if (models.length === 1) values.model = models[0].slice("--model=".length);
  if (models.length === 1 && words.length === 0) return values;
  if (models.length > 1 || words.length !== 1) return null;
  const faults = faultValues(words[0].slice("--perturb=".length));
  return faults && { ...values, ...faults };
}

/** A shared field's number in one spelling: the pairs form has 6 digits (`1e-05`), the JSON all. */
function oneSpelling(text: string): string {
  const value = Number(text);
  return String(Number.isInteger(value) ? value : Number(value.toPrecision(6)));
}

/**
 * The values of all cells, comparable with each other. coperceive leaves a 0 of a single
 * agent's fault out of a cell's text, and writes a cell with no such fault left in the pairs
 * form, so one sweep can hold both forms. The left out fault is written as 0 here and the
 * shared numbers get one spelling, or one row of the matrix would be drawn as two. A shared
 * field that a cell lacks stays absent: that is another fault than its 0. Null when a cell's
 * text cannot be read.
 */
export function sweepValues(cells: ArrayCell[]): Record<string, string>[] | null {
  const values: Record<string, string>[] = [];
  for (const cell of cells) {
    const found = cellValues(cell);
    if (found === null) return null;
    values.push(found);
  }
  const single = new Set(values.flatMap((row) => Object.keys(row).filter(isAgentKey)));
  if (single.size === 0) return values;
  return values.map((row) => {
    const own: Record<string, string> = {};
    for (const [name, text] of Object.entries(row)) {
      own[name] = name === "model" || isAgentKey(name) ? text : oneSpelling(text);
    }
    for (const name of single) own[name] ??= "0";
    return own;
  });
}

export interface MatrixCell {
  cell: ArrayCell;
  /** The values of this cell that are neither the row's nor the column's, the seed included. */
  others: string;
}

export interface SweepMatrix {
  rowAxis: string | null;
  columnAxis: string | null;
  rows: string[];
  columns: string[];
  /** `matrixKey(row, column)` to the cells there, in task order. */
  at: Map<string, MatrixCell[]>;
}

export function matrixKey(row: string, column: string): string {
  return `${row}\u0000${column}`;
}

/** The agent and the path of a key of `faultValues` for a fault of one agent, else null. */
export function agentFault(name: string): AgentFault | null {
  if (!isAgentKey(name)) return null;
  const [agent, ...path] = JSON.parse(name) as string[];
  return { agent, path };
}

/** A field's name on the page: its label and unit (and the agent), "Model" or "Seed". */
export function axisLabel(name: string): string {
  if (name === "model") return "Model";
  if (name === "seed") return "Seed";
  const single = agentFault(name);
  if (single) return agentAxisLabel(single.agent, single.path);
  const axis = SWEEP_AXES.find((item) => item.name === name);
  return axis ? `${axis.label} (${axis.unit})` : name;
}

/** The fields of the cells: the model, coperceive's in its order, those of single agents, the seed. */
function fieldOrder(values: readonly Record<string, string>[]): string[] {
  const order = ["model", ...SWEEP_AXES.map((axis) => axis.name)];
  for (const row of values) {
    for (const name of Object.keys(row)) if (name !== "seed" && !order.includes(name)) order.push(name);
  }
  return [...order, "seed"];
}

/** The fields that differ between the cells, in that order. */
export function variedFields(values: readonly Record<string, string>[]): string[] {
  return fieldOrder(values).filter((name) => new Set(values.map((row) => row[name] ?? "")).size > 1);
}

/**
 * The cells laid out by their model and fault values: the first of them that varies across
 * the cells (the model, the fields in coperceive's order, those of single agents, the seed)
 * gives the rows, the second the columns; every other varied value and the seed are written in
 * the cell. Values keep the order of the task map, which is coperceive's. Null when a cell's
 * fault text cannot be read (see `cellValues`).
 */
export function sweepMatrix(cells: ArrayCell[]): SweepMatrix | null {
  const values = sweepValues(cells);
  if (values === null) return null;
  const order = fieldOrder(values);
  const varied = variedFields(values);
  const rowAxis = varied[0] ?? null;
  const columnAxis = varied[1] ?? null;
  const distinct = (name: string | null) => (name === null ? [""] : [...new Set(values.map((row) => row[name] ?? ""))]);
  const at = new Map<string, MatrixCell[]>();
  cells.forEach((cell, index) => {
    const own = values[index];
    const row = rowAxis === null ? "" : (own[rowAxis] ?? "");
    const column = columnAxis === null ? "" : (own[columnAxis] ?? "");
    const others = order
      .filter((name) => name !== rowAxis && name !== columnAxis && own[name] !== undefined)
      .filter((name) => varied.includes(name) || name === "seed")
      .map((name) => `${name === "seed" ? "seed" : axisLabel(name)} ${own[name]}`)
      .join(", ");
    const key = matrixKey(row, column);
    at.set(key, [...(at.get(key) ?? []), { cell, others }]);
  });
  return { rowAxis, columnAxis, rows: distinct(rowAxis), columns: distinct(columnAxis), at };
}

/** A submitted sweep, kept on this computer so it can be followed again after a restart. */
export interface SavedSweep {
  profileId: string;
  serverName: string;
  request: SweepArrayRequest;
  plan: SweepArrayPlan;
  savedAt: number;
}

export const SAVED_SWEEPS_KEY = "coperceive-sweep-arrays";
export const SAVED_SWEEPS_MAX = 20;

const sameSweep = (left: SavedSweep, right: SavedSweep) =>
  left.profileId === right.profileId && left.request.run_id === right.request.run_id;

const strings = (value: unknown) => Array.isArray(value) && value.every((item) => typeof item === "string");

/** A kept cell the page can draw: its index, run id and argv. */
function validCell(value: unknown): boolean {
  const cell = value as Partial<ArrayCell> | null;
  return (
    typeof cell === "object" &&
    cell !== null &&
    typeof cell.index === "number" &&
    typeof cell.run_id === "string" &&
    strings(cell.argv)
  );
}

function validSaved(value: unknown): value is SavedSweep {
  if (typeof value !== "object" || value === null) return false;
  const entry = value as Partial<SavedSweep>;
  const plan = entry.plan as Partial<SweepArrayPlan> | undefined;
  return (
    typeof entry.profileId === "string" &&
    typeof entry.serverName === "string" &&
    typeof entry.savedAt === "number" &&
    typeof entry.request?.run_id === "string" &&
    typeof plan === "object" &&
    plan !== null &&
    typeof plan.command === "string" &&
    typeof plan.job_id === "string" &&
    typeof plan.out === "string" &&
    typeof plan.limits?.job_name === "string" &&
    typeof plan.limits.tasks === "number" &&
    strings(plan.limits.lines) &&
    Array.isArray(plan.cells) &&
    plan.cells.every(validCell) &&
    strings(plan.warnings)
  );
}

function storageOrNull(): Storage | null {
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch {
    return null;
  }
}

/** The kept sweeps, newest first; a damaged entry is left out, never shown. */
export function savedSweeps(): SavedSweep[] {
  try {
    const raw = storageOrNull()?.getItem(SAVED_SWEEPS_KEY);
    const parsed = raw ? (JSON.parse(raw) as unknown) : [];
    return Array.isArray(parsed) ? parsed.filter(validSaved) : [];
  } catch {
    return [];
  }
}

/**
 * Keeps a submitted sweep: one entry per profile and run id, newest first, at most
 * `SAVED_SWEEPS_MAX`. When the storage is full the oldest entries go first; `kept` is false
 * when even this entry could not be stored (the sweep on screen still works).
 */
export function rememberSweep(entry: SavedSweep): { saved: SavedSweep[]; kept: boolean } {
  const storage = storageOrNull();
  const next = [entry, ...savedSweeps().filter((item) => !sameSweep(item, entry))].slice(0, SAVED_SWEEPS_MAX);
  while (storage && next.length > 0) {
    try {
      storage.setItem(SAVED_SWEEPS_KEY, JSON.stringify(next));
      return { saved: next, kept: true };
    } catch {
      next.pop();
    }
  }
  return { saved: savedSweeps(), kept: false };
}

export async function invoke<T>(command: string, args: Record<string, unknown>): Promise<T> {
  if (!isTauriEnvironment()) throw new Error("Sweeps on a cluster are only available in the desktop app.");
  const { invoke: tauriInvoke } = await import("@tauri-apps/api/core");
  return await tauriInvoke<T>(command, args);
}

/** Each task's state, read only over SSH (`sacct`, then `squeue`; the queue wins). */
export function sweepArrayStatus(profileId: string, jobId: string, jobName: string, tasks: number): Promise<ArrayTasksWatch> {
  return invoke<ArrayTasksWatch>("sweep_array_status", { profileId, jobId, jobName, tasks });
}

/** Copies a finished cell's run into the app's own folder and shows it in the viewer. */
export function openSweepCell(profileId: string, request: SweepArrayRequest, runId: string): Promise<OpenedSweepCell> {
  return invoke<OpenedSweepCell>("open_sweep_cell", { profileId, request, runId });
}
