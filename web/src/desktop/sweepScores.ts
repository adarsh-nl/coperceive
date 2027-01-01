// SPDX-License-Identifier: Apache-2.0
/**
 * The scores of a submitted sweep: what the app read from the sweep's `sweep.json` on the
 * server, in the words the results matrix shows, and the scoring job of a finished sweep.
 * `SweepScoresView.tsx` draws them; `src-tauri/src/sweep_scores.rs` reads and checks the file.
 *
 * Each task of a sweep over models scores its own run; there `experiment grid-scores`
 * collects the scores of the finished cells without a job, and gives the reason of any other.
 *
 * Numbers stand beside each other only within one metric: nothing is ranked or marked best.
 */
import type { EvalPresetRef } from "./runPlan";
import { isGridId, type ArrayCell, type SweepArrayRequest } from "./sweepArrayPlan";
import { invoke, type ArrayTaskState, type TaskStateName } from "./sweepResults";

/** One number the file holds for every cell. */
export interface ScoreMetric {
  eval: string;
  /** The config's file on the server; null for a preset or coperceive's default config. */
  path: string | null;
  /** The column of `metrics.json`: `mAP@0.5 all`. */
  field: string;
  threshold: number;
  criterion: string;
  /** The protocol line `coperceive eval report` prints. */
  protocol: string;
  class_thresholds: boolean;
  /** Settings that change the number: a range in metres, a least visibility, renamed classes. */
  max_range_m: number | null;
  min_visibility: number | null;
  classes_renamed: boolean;
  headline: boolean;
}

export interface SweepScores {
  metrics: ScoreMetric[];
  preset: EvalPresetRef | null;
  /** Per cell in task order, one exact number per metric; null: no class had ground truth. */
  cells: (number | null)[][];
  /** Only for a sweep over models: per cell why it had no score, null for a scored one. */
  unscored?: (string | null)[];
}

export interface ScoreJob {
  job_id: string;
  state: TaskStateName | null;
}

export interface SweepScoresAnswer {
  scores: SweepScores | null;
  /** Why scores that may be there are not shown. */
  problem: string | null;
  job: ScoreJob | null;
}

export interface ScoreCommand {
  command: string;
  /** "" when the command submits no job, as for a sweep over models. */
  partition: string;
  time_limit: string;
}

/** `mAP@0.5`: the column without its last word, which `metricNote` explains. */
export function metricName(metric: ScoreMetric): string {
  return metric.field.replace(/ all$/, "");
}

/** A metric in the list: its name, and its evaluation config when the sweep has several. */
export function metricLabel(metric: ScoreMetric, metrics: readonly ScoreMetric[]): string {
  const several = metrics.some((other) => other.eval !== metric.eval);
  return several ? `${metricName(metric)}, evaluation config ${metric.eval}` : metricName(metric);
}

/** The metric shown first: the first evaluation config's headline threshold. */
export function firstMetric(metrics: readonly ScoreMetric[]): number {
  return Math.max(0, metrics.findIndex((metric) => metric.headline));
}

/** A metric the user chose, by what it is: its place in the list may change with a new scoring. */
export type MetricChoice = Pick<ScoreMetric, "eval" | "field">;

/** The place of the metric to show: the chosen one, or the first one when it is not there. */
export function shownMetric(metrics: readonly ScoreMetric[], chosen: MetricChoice | null): number {
  const at = metrics.findIndex((metric) => metric.eval === chosen?.eval && metric.field === chosen?.field);
  return at >= 0 ? at : firstMetric(metrics);
}

/** What the shown number is and how it was made. */
export function metricNote(metric: ScoreMetric, preset: EvalPresetRef | null): string {
  const matched =
    metric.criterion === "centre"
      ? `its centre is within ${metric.threshold} m of the object's`
      : `its bird's-eye-view IoU with the object is ${metric.threshold} or more`;
  return [
    `${metricName(metric)}: mean average precision over all classes that have ground truth; a detection counts when ${matched}.`,
    metric.class_thresholds ? "Some classes have a threshold of their own in this config." : "",
    metric.max_range_m === null ? "" : `Only boxes within ${metric.max_range_m} m of the agent count.`,
    metric.min_visibility === null ? "" : `Objects with a visibility below ${metric.min_visibility} are left out.`,
    metric.classes_renamed ? "Some object classes are renamed before matching." : "",
    preset
      ? `Evaluation preset ${preset.id} (sha256 ${preset.sha256.slice(0, 12)}). The cells were scored under the ` +
        "preset's rules, but a cell with a fault may contradict what the preset assumes: quote it as a robustness " +
        "result, not under the preset's name."
      : metric.path === null
        ? metric.eval === "default"
          ? "Coperceive's default evaluation config, no preset."
          : "An evaluation config other than coperceive's default, no preset."
        : `Evaluation config ${metric.eval} (${metric.path}), no preset.`,
    `Protocol: ${metric.protocol}.`,
  ]
    .filter(Boolean)
    .join(" ");
}

/**
 * How the numbers of one metric are written beside each other: three decimals, and more where
 * two different numbers would otherwise read the same. `exact` gives every digit.
 */
export function scoreFormat(values: readonly (number | null)[], exact: boolean): (value: number) => string {
  const numbers = values.filter((value): value is number => value !== null);
  const distinct = new Set(numbers).size;
  let decimals = 3;
  while (decimals < 17 && new Set(numbers.map((value) => value.toFixed(decimals))).size < distinct) decimals += 1;
  return (value) => (exact || decimals === 17 ? String(value) : value.toFixed(decimals));
}

/** The numbers of one metric as text (`scoreFormat`); `exact` gives them as coperceive wrote them. */
export function scoreTexts(values: readonly (number | null)[], exact: boolean): (string | null)[] {
  const text = scoreFormat(values, exact);
  return values.map((value) => (value === null ? null : text(value)));
}

type States = ReadonlyMap<number, ArrayTaskState>;

/** How a task ended that did not complete; "" for any other task. */
function lostTask(task: ArrayTaskState | undefined): string {
  if (task?.state === "failed") return "its task failed";
  return task?.state === "cancelled" ? "its task was cancelled" : "";
}

/** What one cell says of its score: the number with its metric, or why there is none. */
export function cellScoreText(
  answer: SweepScoresAnswer | null,
  metric: number,
  index: number,
  task: ArrayTaskState | undefined,
  exact: boolean,
): string {
  if (!answer) return "";
  const lost = lostTask(task);
  if (answer.scores) {
    const reason = answer.scores.unscored?.[index];
    // A task that ended so will not have a run later, which "no run yet" would promise.
    if (reason && lost) return `No score: ${lost}${reason === "it has no run yet" ? "" : `, and ${reason}`}`;
    if (reason) return `No score when they were collected: ${reason}`;
    const name = metricName(answer.scores.metrics[metric]);
    const column = answer.scores.cells.map((row) => row[metric]);
    const text = scoreTexts(column, exact)[index];
    return text === null ? `No ${name}: no class has ground truth` : `${name} ${text}`;
  }
  if (answer.problem) return "Score not shown, see above";
  if (lost) return `No score: ${lost}`;
  return "Not scored yet";
}

/** Whether these are the cells of a sweep over models, whose scores are collected. */
export const overModels = (cells: readonly ArrayCell[]) => cells.length > 0 && isGridId(cells[0].run_id);

const live = (job: ScoreJob | null) => job?.state === "pending" || job?.state === "running";

/**
 * Whether the page offers the scoring job: the scores were asked for and are not there, no
 * scoring job waits or runs, and no task is waiting, running or ended without a run. A task
 * whose state the scheduler no longer knows does not hold it back: coperceive looks at the
 * runs themselves and refuses a sweep with a missing one before it submits anything.
 *
 * The scores of a sweep over models are collected instead: offered as soon as one finished
 * cell has no number on the page.
 */
export function canScore(
  answer: SweepScoresAnswer | null,
  cells: readonly ArrayCell[],
  states: ReadonlyMap<number, ArrayTaskState>,
): boolean {
  const ended = (cell: ArrayCell) => ["completed", "unknown"].includes(states.get(cell.index)?.state ?? "pending");
  if (overModels(cells)) {
    return Boolean(answer) && cells.some((cell) => ended(cell) && (!answer?.scores || answer.scores.unscored?.[cell.index]));
  }
  if (!answer || answer.scores || live(answer.job)) return false;
  return cells.every(ended);
}

/** `1 task failed and 2 tasks were cancelled`, of these cells; "" when none did. */
function lostTasks(cells: readonly ArrayCell[], states: States): string {
  const count = (state: string) => cells.filter((cell) => states.get(cell.index)?.state === state).length;
  const tasks = (n: number, one: string, many: string) => (n ? [n === 1 ? `1 task ${one}` : `${n} tasks ${many}`] : []);
  return [
    ...tasks(count("failed"), "failed", "failed"),
    ...tasks(count("cancelled"), "was cancelled", "were cancelled"),
  ].join(" and ");
}

/** For a sweep over models whose tasks have all ended: those that left no score, and what to do. */
function leftUnscored(answer: SweepScoresAnswer, cells: readonly ArrayCell[], states: States): string {
  if (cells.some((cell) => ["pending", "running"].includes(states.get(cell.index)?.state ?? "pending"))) return "";
  const lost = lostTasks(cells.filter((cell) => !answer.scores || answer.scores.unscored?.[cell.index]), states);
  if (!lost) return "";
  return (
    `${lost}, without a score. Each task's log in ~/logs on the server says why; its name ends with the job's id, _ ` +
    "and the task's number. Then write a new sweep over the models that are missing (add another when it is only one)."
  );
}

/** Why the page does not offer the scoring job yet, or cannot, and what to do. */
function notOffered(cells: readonly ArrayCell[], states: ReadonlyMap<number, ArrayTaskState>): string {
  const lost = lostTasks(cells, states);
  if (!lost) return "Its cells can be scored once every task has completed.";
  return (
    `${lost}, and the app cannot run a cell again, so this sweep cannot be scored from here. ` +
    "Either run the sweep command on the cluster without the Slurm flags: it runs the model for the missing cells on " +
    "the machine it is started on, so start it inside a job, and then scores the sweep. Or submit a new sweep."
  );
}

/** What the refresh found of the scores, announced above the matrix. */
export function scoresLine(
  answer: SweepScoresAnswer | null,
  runId: string,
  cells: readonly ArrayCell[],
  states: ReadonlyMap<number, ArrayTaskState>,
): string {
  if (!answer) return "";
  if (answer.scores) {
    const { cells: rows, metrics } = answer.scores;
    const count = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
    const missing = (answer.scores.unscored ?? []).filter(Boolean).length;
    const some = `Scores read for ${rows.length - missing} of ${rows.length} cells: ${count(metrics.length, "metric")}.`;
    if (missing) return [some, leftUnscored(answer, cells, states)].filter(Boolean).join(" ");
    return `Scores read for ${count(rows.length, "cell")}: ${count(metrics.length, "metric")}.`;
  }
  if (overModels(cells)) {
    const lost = leftUnscored(answer, cells, states);
    const offered = canScore(answer, cells, states);
    // Not offered and tasks lost: every task failed or was cancelled, so none can complete.
    const uncollected = offered || !lost ? "Each task scores its own run; the scores are not collected yet." : "";
    const wait = lost ? "" : "The scores can be collected once a task has completed.";
    const next = offered ? "Collect the scores of the finished cells to see them here." : wait;
    return [answer.problem ?? uncollected, next, lost].filter(Boolean).join(" ");
  }
  const lines = [answer.problem ?? ""];
  const { job } = answer;
  const log = job ? `Its log is ~/logs/score-${runId}-${job.job_id}.err on the server.` : "";
  if (job && live(job)) lines.push(`Scoring job ${job.job_id} is ${job.state}. Refresh again when it has ended.`);
  else if (job?.state === "completed") lines.push(`Scoring job ${job.job_id} completed without scores the app can show. ${log}`);
  else if (job?.state === "failed" || job?.state === "cancelled")
    lines.push(`Scoring job ${job.job_id} ${job.state === "failed" ? "failed" : "was cancelled"}. ${log}`);
  else if (job) lines.push(`The state of scoring job ${job.job_id} is not known. ${log}`);
  else if (!answer.problem) lines.push("The sweep has no scores on the server.");
  if (!live(job) && !canScore(answer, cells, states)) lines.push(notOffered(cells, states));
  return lines.filter(Boolean).join(" ");
}

/** The sweep's scores, read only over SSH; without scores, its scoring job's state. */
export function sweepScores(profileId: string, runId: string, cells: string[]): Promise<SweepScoresAnswer> {
  return invoke<SweepScoresAnswer>("sweep_scores", { profileId, runId, cells });
}

export function sweepScoreCommand(profileId: string, request: SweepArrayRequest): Promise<ScoreCommand> {
  return invoke<ScoreCommand>("sweep_score_command", { profileId, request });
}

/** Runs the confirmed command once; the id of the scoring job, "" when it submits none. */
export function sweepScoreSubmit(profileId: string, request: SweepArrayRequest, command: string): Promise<string> {
  return invoke<string>("sweep_score_submit", { profileId, request, command });
}
