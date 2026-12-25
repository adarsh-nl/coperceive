// SPDX-License-Identifier: Apache-2.0
/**
 * Model comparison in the viewer (docs/viewer.md, "Model comparison"): the answer of
 * `GET /api/scenes/{id}/predictions/{run}/box-comparison?compare=<run>`, its join to the
 * frame route's rows, the range and occlusion tables and the boxes of the split view.
 * Every number shown is the document's; nothing here matches a box or computes an AP.
 *
 * The join: a ground-truth row of the frame route and a ground-truth entry of the document
 * are the same box when they have the same output (`agent_id`, `source`), `time_us` and
 * annotation `row`; a prediction row and a listed prediction of the same run are the same
 * box by output, time and `boxes.parquet` row. A true positive takes the class of the
 * ground-truth box it was paired with (`gt_row`). False positives, ignored predictions and
 * the rows of an output only one run has get no class.
 */
import type { components } from "../api/schema";
import { STATUS_STYLES, chipFor, cooperativeViews, type StatusChip } from "./predictionLayer";
import type { CooperativeView, PredictionRow, RunTag } from "./predictionTypes";

type Schemas = components["schemas"];
export type BoxComparison = Schemas["BoxComparison"];
export type ComparisonOutput = Schemas["BoxComparisonOutput"];
export type ComparisonFrame = Schemas["BoxComparisonFrame"];
export type DifferenceCounts = Schemas["BoxComparisonDifferences"];
export type RunCounts = Schemas["BoxComparisonRunCounts"];
export type Difference = keyof DifferenceCounts;
export type BinKind = "distance" | "occlusion";

export const DIFFERENCES: readonly Difference[] = ["both", "only_a", "only_b", "neither", "excluded"];

export const DIFFERENCE_WORDS: Record<Difference, string> = {
  both: "Found by both",
  only_a: "Only A found",
  only_b: "Only B found",
  neither: "Missed by both",
  excluded: "Not compared",
};

/** What each class means, for the table's titles and the guide. */
export const DIFFERENCE_MEANING: Record<Difference, string> = {
  both: "a true positive in run A and in run B",
  only_a: "a true positive in run A that run B missed",
  only_b: "a true positive in run B that run A missed",
  neither: "missed by both runs",
  excluded: "ignored by a run, or not in one run's evaluation, so there is nothing to compare",
};

/** The letter each status carries in the legend and beside each box of the split view. */
export const STATUS_LETTERS: Record<StatusChip, string> = { tp: "T", fp: "F", miss: "M", ignored: "I" };

/** The line each status is drawn with, in words: the style is the first cue, colour the second. */
export const STATUS_LINES: Record<StatusChip, string> = {
  tp: "solid line",
  fp: "long dashes",
  miss: "short dashes, thicker line",
  ignored: "faded solid line (also predictions under the score)",
};

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);
const isNumber = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const isList = (value: unknown, item: (entry: unknown) => boolean): boolean => Array.isArray(value) && value.every(item);
const isCounts = (value: unknown, keys: readonly string[]): boolean => isObject(value) && keys.every((key) => isNumber(value[key]));
const RUN_KEYS = ["tp", "fp", "miss", "ignored_gt", "ignored_predictions", "below_threshold"];

function isFrameCounts(value: unknown): boolean {
  return isObject(value) && isCounts(value.differences, DIFFERENCES) && isCounts(value.a, RUN_KEYS) && isCounts(value.b, RUN_KEYS);
}

function isGroundTruth(value: unknown): boolean {
  return isObject(value) && isNumber(value.row) && typeof value.a === "string" && typeof value.b === "string" && DIFFERENCES.includes(value.difference as Difference);
}

function isPrediction(value: unknown): boolean {
  return isObject(value) && isNumber(value.row) && (value.status === "tp" || value.status === "fp") && (value.gt_row === null || isNumber(value.gt_row));
}

function isFrame(value: unknown): boolean {
  if (!isObject(value) || !isNumber(value.time_us) || !isObject(value.predictions)) return false;
  const { a, b } = value.predictions;
  return isList(value.ground_truth, isGroundTruth) && isList(a, isPrediction) && isList(b, isPrediction) && isFrameCounts(value.counts);
}

function isBin(value: unknown): boolean {
  if (!isObject(value) || typeof value.bin !== "string" || !isObject(value.runs) || !isObject(value.delta_b_minus_a)) return false;
  const runs = value.runs;
  const side = (run: unknown) => isObject(run) && isNumber(run.n_objects) && isObject(run.ap) && Object.values(run.ap).every(isObject);
  return side(runs.a) && side(runs.b) && isCounts(value.differences, DIFFERENCES);
}

function isOutput(value: unknown): boolean {
  if (!isObject(value) || typeof value.agent_id !== "string" || typeof value.source !== "string" || !isObject(value.breakdowns)) return false;
  const { distance, occlusion } = value.breakdowns;
  return isList(value.frames, isFrame) && isFrameCounts(value.totals) && isList(distance, isBin) && isList(occlusion, isBin);
}

/** A complete answer of the route; a partial body is refused, never shown in part. */
export function isBoxComparison(value: unknown): value is BoxComparison {
  if (!isObject(value) || value.format !== "coperceive-box-comparison" || value.format_version !== 1) return false;
  const runs = value.runs;
  return (
    typeof value.scene_id === "string" &&
    isObject(runs) &&
    isObject(runs.a) &&
    isObject(runs.b) &&
    typeof runs.a.run_id === "string" &&
    typeof runs.b.run_id === "string" &&
    isList(value.thresholds, isNumber) &&
    isList(value.notes, (note) => typeof note === "string") &&
    isList(value.outputs, isOutput) &&
    isObject(value.outputs_only_in)
  );
}

export function boxComparisonPath(sceneId: string, runA: string, runB: string): string {
  const scene = encodeURIComponent(sceneId);
  return `/api/scenes/${scene}/predictions/${encodeURIComponent(runA)}/box-comparison?compare=${encodeURIComponent(runB)}`;
}

/** The note for a failed request: what happened, and what the user can do about it. */
export function boxComparisonFailure(detail: string): string {
  const said = detail.trim().replace(/[.\s]*$/, "") || "the request failed";
  return `Could not read the model comparison: ${said}. Turn Show model comparison off and on again to retry, or choose another run B.`;
}

export function comparisonOutput(doc: BoxComparison, agentId: string, source: string): ComparisonOutput | null {
  return doc.outputs.find((item) => item.agent_id === agentId && item.source === source) ?? null;
}

export function frameAt(output: ComparisonOutput, timeUs: number | null): ComparisonFrame | null {
  return timeUs === null ? null : (output.frames.find((frame) => frame.time_us === timeUs) ?? null);
}

/* The join of the document to the frame route's rows. */

/** Difference class (null: none) by box, for one sample of every compared output. */
export type DifferenceIndex = ReadonlyMap<string, Difference | null>;

function joinKey(side: "gt" | RunTag, agentId: string, source: string, timeUs: number, row: number): string {
  return `${side}|${agentId}|${source}|${timeUs}|${row}`;
}

export function differenceIndex(doc: BoxComparison, timeUs: number): DifferenceIndex {
  const index = new Map<string, Difference | null>();
  for (const output of doc.outputs) {
    const frame = frameAt(output, timeUs);
    if (!frame) continue;
    const byRow = new Map<number, Difference>();
    for (const box of frame.ground_truth) {
      index.set(joinKey("gt", output.agent_id, output.source, timeUs, box.row), box.difference);
      byRow.set(box.row, box.difference);
    }
    for (const [side, tag] of [["a", "A"], ["b", "B"]] as const) {
      for (const item of frame.predictions[side]) {
        const found = item.status === "tp" && item.gt_row !== null ? (byRow.get(item.gt_row) ?? null) : null;
        index.set(joinKey(tag, output.agent_id, output.source, timeUs, item.row), found);
      }
    }
  }
  return index;
}

/** The class of one row of run `tag` at the sample the index was built for, or null. */
export function rowDifference(index: DifferenceIndex, row: PredictionRow, tag: RunTag): Difference | null {
  if (row.row === null) return null;
  return index.get(joinKey(row.kind === "gt" ? "gt" : tag, row.agent_id, row.source, row.time_us, row.row)) ?? null;
}

/** The rows of the chosen classes; every row when none is chosen. */
export function filterByDifference(
  rows: readonly PredictionRow[],
  tag: RunTag,
  index: DifferenceIndex | null,
  shown: ReadonlySet<Difference>,
): readonly PredictionRow[] {
  if (index === null || shown.size === 0) return rows;
  return rows.filter((row) => {
    const found = rowDifference(index, row, tag);
    return found !== null && shown.has(found);
  });
}

/* The range and occlusion tables. */

/** The AP keys of an output's bins ("0.5", "0.7"), in threshold order. */
export function apKeys(output: ComparisonOutput): string[] {
  const first = output.breakdowns.distance[0] ?? output.breakdowns.occlusion[0];
  return Object.keys(first?.runs.a.ap ?? {}).sort((left, right) => Number(left) - Number(right));
}

/** The key the tables open on: run A's display threshold when it has one, else the first. */
export function defaultApKey(keys: readonly string[], display: number | null): string {
  return keys.find((key) => display !== null && Number(key) === display) ?? keys[0] ?? "";
}

export type BinLine = {
  bin: string;
  objects: { a: number; b: number };
  /** AP of each run at the key; null with `empty` true when the run has no objects in the bin. */
  ap: { a: number | null; b: number | null };
  empty: { a: boolean; b: boolean };
  delta: number | null;
  differences: DifferenceCounts;
};

export function binLines(output: ComparisonOutput, kind: BinKind, key: string): BinLine[] {
  return output.breakdowns[kind].map((bin) => {
    const a = bin.runs.a.ap[key];
    const b = bin.runs.b.ap[key];
    return {
      bin: bin.bin,
      objects: { a: bin.runs.a.n_objects, b: bin.runs.b.n_objects },
      ap: { a: a?.mean ?? null, b: b?.mean ?? null },
      empty: { a: bin.runs.a.n_objects === 0 || a?.note === "no objects", b: bin.runs.b.n_objects === 0 || b?.note === "no objects" },
      delta: bin.delta_b_minus_a[key]?.mean ?? null,
      differences: bin.differences,
    };
  });
}

/* The split view: run A and run B of one output at one sample, side by side, same extent. */

/** Width and height of each pane's drawing, in SVG units (the pane scales it). */
export const SPLIT_SIZE = 200;
const MARGIN_M = 3;

export type SplitFilters = {
  agentId: string;
  source: string;
  minScore: number;
  showStatuses: ReadonlySet<StatusChip>;
  cooperative: ReadonlySet<CooperativeView>;
};

/**
 * The rows of one output that the 3D view's prediction layer draws, by its rules: ground
 * truth only when no prediction was paired with it (a true positive is drawn on its box),
 * predictions at or above the score, the statuses chosen and the cooperative views chosen.
 */
export function splitRows(rows: readonly PredictionRow[], filters: SplitFilters): PredictionRow[] {
  const gtByPair = new Map<number, PredictionRow>();
  for (const row of rows) if (row.kind === "gt" && row.pair_id !== null) gtByPair.set(row.pair_id, row);
  const viewOk = (row: PredictionRow | null | undefined) =>
    filters.cooperative.size === 0 || (!!row && cooperativeViews(row).some((view) => filters.cooperative.has(view)));
  return rows.filter((row) => {
    if (row.agent_id !== filters.agentId || row.source !== filters.source || !filters.showStatuses.has(chipFor(row.status))) return false;
    if (row.kind === "gt") return row.pair_id === null && viewOk(row);
    if (row.score !== null && row.score < filters.minScore) return false;
    return viewOk(row.pair_id === null ? null : gtByPair.get(row.pair_id));
  });
}

/** The four ground-plane corners of a row's box, from its centre, size and yaw. */
export function footprint(row: PredictionRow): [number, number][] {
  const yaw = Math.atan2(2 * (row.qw * row.qz + row.qx * row.qy), 1 - 2 * (row.qy * row.qy + row.qz * row.qz));
  const [cx = 0, cy = 0] = row.center;
  const [length = 0, width = 0] = row.size_lwh;
  const cos = Math.cos(yaw);
  const sin = Math.sin(yaw);
  return [
    [1, 1],
    [-1, 1],
    [-1, -1],
    [1, -1],
  ].map(([u = 0, v = 0]): [number, number] => {
    const x = (u * length) / 2;
    const y = (v * width) / 2;
    return [cx + x * cos - y * sin, cy + x * sin + y * cos];
  });
}

/** One square extent in metres for both panes (x0, y0, span), or null without boxes. */
export type SplitExtent = { x0: number; y0: number; span: number };

export function splitExtent(lists: readonly (readonly PredictionRow[])[]): SplitExtent | null {
  const corners = lists.flatMap((rows) => rows.flatMap(footprint));
  if (corners.length === 0) return null;
  const xs = corners.map(([x]) => x);
  const ys = corners.map(([, y]) => y);
  const left = Math.min(...xs);
  const right = Math.max(...xs);
  const bottom = Math.min(...ys);
  const top = Math.max(...ys);
  const span = Math.max(right - left, top - bottom) + 2 * MARGIN_M;
  return { x0: (left + right) / 2 - span / 2, y0: (bottom + top) / 2 - span / 2, span };
}

export type SplitBox = {
  kind: PredictionRow["kind"];
  row: number | null;
  chip: StatusChip;
  letter: string;
  difference: Difference | null;
  /** The footprint in pane units, as an SVG `points` value. */
  points: string;
  /** Where the letter goes: just above the box's highest corner. */
  label: [number, number];
  dash: string | undefined;
  dashOffset: number;
  width: number;
  opacity: number;
};

const round = (value: number) => Math.round(value * 100) / 100;

/** The boxes of one pane: x to the right and y up, as seen from above in the ENU frame. */
export function splitBoxes(rows: readonly PredictionRow[], tag: RunTag, extent: SplitExtent, index: DifferenceIndex | null): SplitBox[] {
  const scale = SPLIT_SIZE / extent.span;
  return rows.map((row) => {
    const chip = chipFor(row.status);
    const style = STATUS_STYLES[chip];
    const corners = footprint(row).map(([x, y]): [number, number] => [round((x - extent.x0) * scale), round(SPLIT_SIZE - (y - extent.y0) * scale)]);
    let top: [number, number] = corners[0] ?? [0, 0];
    for (const corner of corners) if (corner[1] < top[1]) top = corner;
    const period = style.dash ? (style.dash[0] + style.dash[1]) * 10 : 0;
    return {
      kind: row.kind,
      row: row.row,
      chip,
      letter: STATUS_LETTERS[chip],
      difference: index === null ? null : rowDifference(index, row, tag),
      points: corners.map(([x, y]) => `${x},${y}`).join(" "),
      label: [top[0], round(Math.max(8, top[1] - 2))],
      dash: style.dash ? `${style.dash[0] * 10} ${style.dash[1] * 10}` : undefined,
      dashOffset: tag === "B" ? period / 2 : 0,
      width: 1.5 * style.width,
      opacity: style.opacity,
    };
  });
}

/** A number of the tables: an integer as it is, another value to three decimals, — when undefined. */
export function tableNumber(value: number | null): string {
  if (value === null) return "—";
  return Number.isInteger(value) ? String(value) : value.toFixed(3);
}
