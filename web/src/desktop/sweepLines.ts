// SPDX-License-Identifier: Apache-2.0
/**
 * A sweep's scores of one metric against one of its fault fields, as lines, sentences and the
 * texts of a table. No DOM here; `SweepChart.tsx` draws it. The numbers are the ones the
 * results matrix shows; over several seeds the page takes their mean, as `sweep.json` does.
 *
 * Nothing is ranked or called best, and nothing stands where a seed has no number.
 */
import { unbroken } from "./curvePlot";
import { axisLabel, variedFields } from "./sweepResults";

/** One cell's values, as `sweepValues` gives them. */
type CellValues = Readonly<Record<string, string>>;

/** The cells of one line at one tested value: one cell per seed. */
export interface SweepPoint {
  x: number;
  /** The value as the matrix writes it. */
  text: string;
  /** Null unless every seed has a number: a mean of fewer would stand beside means of all. */
  score: { mean: number; low: number; high: number } | null;
  seeds: number;
  /** How many of the seeds have a number. */
  found: number;
}

/** One combination of the model and the other varied fields; a point per tested value, ascending. */
export interface SweepLine {
  name: string;
  points: SweepPoint[];
}

/** More lines than this cannot be told apart by dash and mark. */
export const MAX_LINES = 8;
/** More missing points than this are counted; the table names each. */
const MAX_GAPS_NAMED = 4;

const DASHES = [undefined, "9 5", "2 4", "12 4 2 4"];
const MARKS = ["square", "circle", "triangle", "diamond"] as const;
export type LineMark = (typeof MARKS)[number];

/** How a line is drawn: no two of the first `MAX_LINES` share both the dash and the mark. */
export function lineStyle(index: number): { dash: string | undefined; mark: LineMark } {
  const turn = Math.floor(index / DASHES.length);
  return { dash: DASHES[index % DASHES.length], mark: MARKS[(index + turn) % MARKS.length] };
}

/** The fault fields with two or more values, each a number in every cell, in the matrix's order. */
export function chartFields(values: readonly CellValues[]): string[] {
  return variedFields(values).filter(
    (name) => name !== "model" && name !== "seed" && values.every((row) => Number.isFinite(Number(row[name] ?? NaN))),
  );
}

function pointOf(x: number, text: string, scores: readonly (number | null)[]): SweepPoint {
  const numbers = scores.filter((score): score is number => score !== null);
  const point = { x, text, seeds: scores.length, found: numbers.length, score: null };
  if (numbers.length === 0 || numbers.length < scores.length) return point;
  const [low, high] = [Math.min(...numbers), Math.max(...numbers)];
  // A sum rounds in its last digits; two means that differ only there are one number.
  const mean = low === high ? low : Number((numbers.reduce((sum, score) => sum + score, 0) / numbers.length).toPrecision(12));
  return { ...point, score: { mean, low, high } };
}

/**
 * The lines over `field`: one per combination of the other fields that vary, without the seed,
 * in the order of the cells. `scores` has one entry per cell; `model` names the cells of a sweep
 * over one model, which do not name it themselves.
 */
export function chartLines(
  values: readonly CellValues[],
  scores: readonly (number | null)[],
  field: string,
  model: string,
): SweepLine[] {
  const others = variedFields(values).filter((name) => name !== field && name !== "model" && name !== "seed");
  const tested = new Map<number, string>();
  const lines = new Map<string, { name: string; at: Map<number, (number | null)[]> }>();
  values.forEach((row, index) => {
    const x = Number(row[field]);
    if (!tested.has(x)) tested.set(x, row[field]);
    const key = JSON.stringify([row.model ?? model, ...others.map((other) => row[other] ?? null)]);
    const name = [row.model ?? model, ...others.map((other) => `${axisLabel(other)} ${row[other] ?? "not set"}`)].join(", ");
    const line = lines.get(key) ?? { name, at: new Map<number, (number | null)[]>() };
    line.at.set(x, [...(line.at.get(x) ?? []), scores[index] ?? null]);
    lines.set(key, line);
  });
  const ascending = [...tested].sort(([left], [right]) => left - right);
  return [...lines.values()].map(({ name, at }) => ({
    name,
    points: ascending.map(([x, text]) => pointOf(x, text, at.get(x) ?? [])),
  }));
}

const pointsOf = (lines: readonly SweepLine[]): SweepPoint[] => lines.flatMap((line) => line.points);

/** The line in unbroken pieces: none is drawn over a value without a number. */
export const lineRuns = (line: SweepLine) => unbroken(line.points.map((point) => [point.x, point.score?.mean ?? null]));

/** Every number the chart draws. */
export const drawnValues = (lines: readonly SweepLine[]): number[] =>
  pointsOf(lines).flatMap(({ score }) => (score ? [score.mean, score.low, score.high] : []));

/** Whether any cell has a number, so the table says more than the sentence above it. */
export const hasNumbers = (lines: readonly SweepLine[]): boolean => pointsOf(lines).some((point) => point.found > 0);

/**
 * Why there is no chart, or null when there is something to draw. `fields` is how many fault
 * fields the user can put on the horizontal axis.
 */
export function noChartText(lines: readonly SweepLine[], metric: string, fields: number): string | null {
  if (lines.length === 0) return "No chart: no fault field of this sweep has two or more values.";
  if (!hasNumbers(lines)) return `No chart: no cell has a number for ${metric}.`;
  if (drawnValues(lines).length === 0) return `No chart: no tested value has a number for ${metric} from every seed.`;
  if (lines.length > MAX_LINES) {
    const other = fields > 1 ? " Another field on the horizontal axis may give fewer lines." : "";
    return `No chart: this sweep has ${lines.length} lines, and the chart can tell ${MAX_LINES} apart. The table has the numbers.${other}`;
  }
  return null;
}

/** A point in the table: its number, or the mean with its lowest and highest, or why there is none. */
export function pointText({ score, seeds, found }: SweepPoint, say: (value: number) => string): string {
  if (score === null) return seeds > 1 ? `No mean: ${found} of ${seeds} seeds have a number` : "No number";
  return seeds > 1 ? `${say(score.mean)} (${say(score.low)} to ${say(score.high)}, ${seeds} seeds)` : say(score.mean);
}

/** The chart in words, with the numbers of the table, for a reader who does not see it. */
export function chartSummary(
  lines: readonly SweepLine[],
  metric: string,
  field: string,
  say: (value: number) => string,
): string {
  const said = lines.map(({ name, points }) => {
    const each = points.map(({ score, text }) => `${score ? say(score.mean) : "no number"} at ${text}`);
    return `${name}: ${each.join(", ")}.`;
  });
  return [`${metric} against ${axisLabel(field)}, ${lines.length} ${lines.length === 1 ? "line" : "lines"}.`, ...said].join(" ");
}

/** What a reader must know about the chart: what a point is, where the axis starts, what is missing. */
export function chartNotes(lines: readonly SweepLine[], axisStart: number): string[] {
  const seeds = Math.max(...pointsOf(lines).map((point) => point.seeds));
  const gaps = lines.flatMap(({ name, points }) =>
    points
      .filter((point) => point.score === null)
      .map((point) => {
        const why = point.seeds > 1 ? `${point.found} of ${point.seeds} seeds have a number` : "its cell has no number";
        return `No point for ${name} at ${point.text}: ${why}.`;
      }),
  );
  return [
    "Lines join the values that were tested; nothing was measured between them.",
    seeds > 1
      ? `Each point is the mean of ${seeds} seeds; its bar goes from the lowest to the highest.`
      : "One seed: each point is one run.",
    ...(axisStart > 0 ? ["The vertical axis does not start at 0."] : []),
    ...(gaps.length > MAX_GAPS_NAMED
      ? [`${gaps.length} points are missing, because a cell has no number; the table names each.`]
      : gaps),
  ];
}
