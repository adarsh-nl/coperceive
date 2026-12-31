// SPDX-License-Identifier: Apache-2.0
/**
 * A training's curve as the page draws it: the points in chart units, the axes' ticks and the
 * sentences around the chart. No DOM here. The page states what the curve file holds; it
 * never says whether a training goes well.
 */
import { extentOf, type ChartPoint, type ChartRun, type Extent } from "../viewer/charts";
import { jobOutcome } from "./jobNotifications";
import type { JobWatchStatus } from "./runPlan";

/** One training step; `position` is in epochs (1.5: the middle of the second epoch). */
export interface CurveStep {
  position: number;
  epoch: number;
  iteration: number;
  /** null: the training printed a value that is not a finite number. */
  values: Record<string, number | null>;
}

/** What `coperceive model curve --json` says about one training. */
export interface TrainingCurve {
  /** False while the training has written no curve. */
  curve_file: boolean;
  /** The training value the chart shows. */
  value: string | null;
  metric: string;
  better: string;
  has_validation: boolean;
  train_points: number;
  validation_points: number;
  train: CurveStep[];
  validation: { epoch: number; value: number | null }[];
  best_epoch: number | null;
  /** Steps whose drawn value is not a finite number, and epochs whose validation value is not. */
  train_not_finite: number;
  validation_not_finite: number;
  /** How many more names of training values the file has than the steps here hold. */
  names_left_out: number;
  skipped: number;
  truncated: boolean;
}

/** `null`: the job has made no run folder; `undefined`: not asked yet. */
export type CurveRead = TrainingCurve | null | undefined;

const finite = (value: number | null | undefined): value is number => typeof value === "number" && Number.isFinite(value);

/** A place on the horizontal axis with its value; null: no finite number, undefined: none there. */
type Read = readonly [at: number, value: number | null | undefined];
const trainValues = (curve: TrainingCurve) => curve.train.map((step): Read => [step.position, step.values[curve.value ?? ""]]);
const validationValues = (curve: TrainingCurve) => curve.validation.map((point): Read => [point.epoch, point.value]);

/** Unbroken runs of points, with a gap where a value was not a finite number. */
export function unbroken(points: readonly Read[]): ChartRun[] {
  const runs: ChartPoint[][] = [[]];
  for (const [at, value] of points) {
    if (finite(value)) runs[runs.length - 1].push([at, value]);
    else if (value === null && runs[runs.length - 1].length > 0) runs.push([]);
  }
  return runs.filter((run) => run.length > 0);
}

/** The training line: one point per step. */
export const trainRuns = (curve: TrainingCurve): ChartRun[] => unbroken(trainValues(curve));

/** The validation line: one point per epoch, at the end of its epoch. */
export const validationRuns = (curve: TrainingCurve): ChartRun[] => unbroken(validationValues(curve));

/**
 * The epochs both charts show: from the start of the first epoch in the file, which for a
 * resumed training is the one after its checkpoint, to the last point.
 */
export function epochDomain(curve: TrainingCurve): Extent {
  const starts = [...curve.train.map((step) => step.epoch - 1), ...curve.validation.map((point) => point.epoch - 1)];
  const ends = [...curve.train.map((step) => step.position), ...curve.validation.map((point) => point.epoch)];
  return { min: extentOf(starts)?.min ?? 0, max: extentOf(ends)?.max ?? 1 };
}

/** Beyond this a chart's own sums could leave what a number can hold. */
const DRAWN_MAX = 1e300;
export const clamp = (value: number, { min, max }: Extent): number => Math.min(Math.max(value, min), max);

/**
 * A domain of values with some room above and below. Values that differ only by rounding make
 * a level line, not noise drawn over the full height.
 */
export function valueDomain(values: readonly number[]): Extent {
  const extent = extentOf(values) ?? { min: 0, max: 1 };
  const [min, max] = [extent.min, extent.max].map((value) => clamp(value, { min: -DRAWN_MAX, max: DRAWN_MAX }));
  const largest = Math.max(Math.abs(min), Math.abs(max));
  const span = max - min > largest * 1e-9 ? max - min : largest * 0.1 || 1;
  return { min: min - span * 0.06, max: max + span * 0.06 };
}

/**
 * Round numbers inside `domain`, `about` that many: steps of 1, 2 or 5 times a power of ten.
 * The ticks are counted, so the list is short for any domain: where the domain is so narrow
 * that a step is lost in rounding, adding one would never reach its end.
 */
export function axisTicks(domain: Extent, about: number): number[] {
  const width = domain.max - domain.min;
  if (!(width > 0 && Number.isFinite(width))) return [domain.min];
  const power = 10 ** Math.floor(Math.log10(width / about));
  const step = [1, 2, 5, 10].map((factor) => factor * power).find((size) => width / size <= about) ?? width;
  const first = Math.ceil(domain.min / step - 1e-9);
  const ticks: number[] = [];
  for (let count = 0; count <= about + 1; count += 1) {
    const tick = (first + count) * step + 0; // + 0 makes a zero that is negative a plain one
    if (tick > domain.max + step * 1e-9) break;
    if (tick !== ticks.at(-1)) ticks.push(tick);
  }
  return ticks.length > 0 ? ticks : [domain.min];
}

/** A number as the chart and its table write it. */
export function shortNumber(value: number | null | undefined): string {
  return finite(value) ? String(Number(value.toPrecision(5))) : "not a finite number";
}

/** The curve in one sentence per kind, for a reader who does not see the charts. */
export function curveSummary(curve: TrainingCurve): { train: string; validation: string } {
  // The first and the last value are said also when they are not finite numbers.
  const said = (points: readonly Read[], what: string, unit: string) => {
    const values = points.map((point) => point[1]).filter((value) => value !== undefined);
    const extent = extentOf(values);
    if (extent === null) return `No ${what} value.`;
    return (
      `${what} against the epoch, ${values.filter(finite).length} ${unit}: first ${shortNumber(values[0])}, last ${shortNumber(values.at(-1))}, ` +
      `lowest ${shortNumber(extent.min)}, highest ${shortNumber(extent.max)}.`
    );
  };
  const best = curve.best_epoch === null ? "" : ` Best (${curve.better} is better): epoch ${curve.best_epoch}.`;
  return {
    train: said(trainValues(curve), `Training ${curve.value ?? "value"}`, "steps shown"),
    validation: `${said(validationValues(curve), `Validation ${curve.metric}`, "epochs shown")}${best}`,
  };
}

const hasEnded = (status: JobWatchStatus | null): boolean => jobOutcome(status?.state ?? "") !== null;

/** Why there is no chart, or null when there is something to draw. */
export function noCurveText(curve: TrainingCurve | null, status: JobWatchStatus | null): string | null {
  const ended = hasEnded(status);
  if (curve === null) {
    return ended ? "No curve: the job made no run folder." : "No curve yet: the job has not made its run folder.";
  }
  if (curve.train.length > 0 || curve.validation.length > 0) return null;
  return ended ? "No curve: the training wrote no point." : "No curve yet: the training has not written a point.";
}

/** What a reader must know about the numbers: what is left out, thinned or missing. */
export function curveNotes(curve: TrainingCurve, resumeFrom: string): string[] {
  const notes: string[] = [];
  if (resumeFrom) {
    const start = epochDomain(curve).min + 1;
    notes.push(`This run goes on from ${resumeFrom.split("/").at(-1)}: its curve starts at epoch ${start}. Earlier epochs are in the curve of the run it continues.`);
  }
  const thinned = [
    ...(curve.train.length < curve.train_points ? [`${curve.train.length} of ${curve.train_points} training steps`] : []),
    ...(curve.validation.length < curve.validation_points ? [`${curve.validation.length} of ${curve.validation_points} validation values`] : []),
  ];
  if (thinned.length > 0) {
    notes.push(`Shown: ${thinned.join(" and ")}. Each equal part of the training keeps its lowest and highest value; the first, the last and the best validation value stay, a value that is not a finite number still leaves a gap, and nothing is averaged.`);
  }
  if (!curve.has_validation) notes.push("The plugin's log has no validation value, so there is no validation chart.");
  else if (curve.validation_points === 0) notes.push("No validation value yet: the plugin prints one after an epoch it validates.");
  const gaps = (count: number, unit: string, what: string) => {
    if (count > 0) notes.push(`${count} ${count === 1 ? `${unit} has` : `${unit}s have`} a ${what} that is not a finite number (NaN or infinity); no line is drawn over ${count === 1 ? "it" : "them"}.`);
  };
  gaps(curve.train_not_finite, "training step", `training ${curve.value ?? "value"}`);
  gaps(curve.validation_not_finite, "epoch", `validation ${curve.metric}`);
  if (curve.names_left_out > 0) notes.push(`${curve.names_left_out} more training ${curve.names_left_out === 1 ? "value is" : "values are"} named in the curve file and not shown here.`);
  if (curve.skipped > 0) notes.push(`${curve.skipped} ${curve.skipped === 1 ? "line" : "lines"} of the curve file could not be read as a point and ${curve.skipped === 1 ? "is" : "are"} left out.`);
  if (curve.truncated) notes.push("The curve file stopped at its size limit: later points are only in the training's log.");
  return notes;
}
