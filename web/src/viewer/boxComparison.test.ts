// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import {
  SPLIT_SIZE,
  STATUS_LETTERS,
  apKeys,
  binLines,
  boxComparisonFailure,
  boxComparisonPath,
  comparisonOutput,
  defaultApKey,
  differenceIndex,
  filterByDifference,
  footprint,
  frameAt,
  isBoxComparison,
  rowDifference,
  splitBoxes,
  splitExtent,
  splitRows,
  tableNumber,
  type BoxComparison,
  type Difference,
} from "./boxComparison.ts";
import { buildPredictionObjects, STATUS_CHIPS } from "./predictionLayer.ts";
import type { PredictionRow } from "./predictionTypes.ts";

// A hand-written answer of the route: output ego/fused at two samples and ego/single at
// the first. At 0 µs ego/fused holds one ground-truth box of every class (rows 0 to 4);
// run A found rows 0 and 1 and has a false positive, run B found rows 0 and 2.
const zero = { both: 0, only_a: 0, only_b: 0, neither: 0, excluded: 0 };
const runZero = { tp: 0, fp: 0, miss: 0, ignored_gt: 0, ignored_predictions: 0, below_threshold: 0 };
const counts = (differences: Partial<typeof zero> = {}) => ({ differences: { ...zero, ...differences }, a: { ...runZero }, b: { ...runZero } });
const gt = (row: number, a: string, b: string, difference: Difference) => ({
  key: `gt:s:ego:0:${row}`,
  row,
  track_id: null,
  category: "car",
  distance_m: 10 + row,
  distance_bin: "0-30",
  visibility: null,
  occlusion: "unknown",
  a,
  b,
  difference,
});
const ap = (mean: number | null, n: number) => ({ mean, n_objects: n, note: n === 0 ? "no objects" : null, by_class: {} });
const bin = (label: string, a: number, b: number, apA: number | null, apB: number | null) => ({
  bin: label,
  runs: { a: { n_objects: a, ap: { "0.5": ap(apA, a), "0.7": ap(apA === null ? null : apA / 2, a) } }, b: { n_objects: b, ap: { "0.5": ap(apB, b), "0.7": ap(apB, b) } } },
  delta_b_minus_a: { "0.5": { mean: apA === null || apB === null ? null : apB - apA, by_class: {} }, "0.7": { mean: null, by_class: {} } },
  differences: { ...zero, both: a > 0 ? 1 : 0 },
});

function makeDoc(): BoxComparison {
  return {
    format: "coperceive-box-comparison",
    format_version: 1,
    scene_id: "s",
    runs: {
      a: { run_id: "det-a", preset: null, display_threshold: 0.7, score_threshold: 0.3, records: "outcomes" },
      b: { run_id: "det-b", preset: null, display_threshold: 0.7, score_threshold: 0.3, records: "outcomes" },
    },
    thresholds: [0.5, 0.7],
    protocol: { label: "default", legacy: false, criterion: "iou_bev", iou: "bev", ranking_scope: "pooled", gt_scope: "all", comm_range_m: null },
    notes: [],
    distance_source: "outcomes",
    distance_edges_m: [30, 50],
    visibility_edges: [0.3, 0.7],
    outputs: [
      {
        agent_id: "ego",
        source: "fused",
        frames: [
          {
            time_us: 0,
            ground_truth: [gt(0, "tp", "tp", "both"), gt(1, "tp", "miss", "only_a"), gt(2, "miss", "tp", "only_b"), gt(3, "miss", "miss", "neither"), gt(4, "ignored", "tp", "excluded")],
            predictions: {
              a: [
                { row: 0, category: "car", score: 0.9, status: "tp", gt_row: 0 },
                { row: 1, category: "car", score: 0.8, status: "tp", gt_row: 1 },
                { row: 2, category: "car", score: 0.6, status: "fp", gt_row: null },
              ],
              b: [
                { row: 0, category: "car", score: 0.9, status: "tp", gt_row: 0 },
                { row: 1, category: "car", score: 0.8, status: "tp", gt_row: 2 },
              ],
            },
            counts: counts({ both: 1, only_a: 1, only_b: 1, neither: 1, excluded: 1 }),
          },
          { time_us: 100_000, ground_truth: [gt(1, "miss", "tp", "only_b")], predictions: { a: [], b: [] }, counts: counts({ only_b: 1 }) },
        ],
        totals: counts({ both: 1, only_a: 1, only_b: 2, neither: 1, excluded: 1 }),
        breakdowns: { distance: [bin("0-30", 2, 2, 0.5, 1), bin("30-50", 0, 1, null, 1)], occlusion: [bin("unknown", 2, 3, 0.5, 1)] },
      },
      {
        agent_id: "ego",
        source: "single",
        frames: [{ time_us: 0, ground_truth: [gt(1, "miss", "miss", "neither")], predictions: { a: [], b: [] }, counts: counts({ neither: 1 }) }],
        totals: counts({ neither: 1 }),
        breakdowns: { distance: [], occlusion: [] },
      },
    ],
    outputs_only_in: { a: [], b: [] },
  };
}

function makeRow(overrides: Partial<PredictionRow> = {}): PredictionRow {
  const cx = overrides.cx ?? 10;
  const cy = overrides.cy ?? 0;
  return {
    kind: "gt",
    agent_id: "ego",
    source: "fused",
    time_us: 0,
    category: "car",
    row: 0,
    score: null,
    track_id: null,
    visibility: null,
    status: "miss",
    pair_id: null,
    iou_bev: null,
    centre_error_m: null,
    yaw_error_deg: null,
    cx,
    cy,
    cz: 0,
    length: 4,
    width: 2,
    height: 1.5,
    qw: 1,
    qx: 0,
    qy: 0,
    qz: 0,
    status_single: null,
    status_fused: null,
    other_kind: null,
    seen_by_other_gt: null,
    other_agent_tp: null,
    center: [cx, cy, 0],
    size_lwh: [4, 2, 1.5],
    pose: { qw: 1, qx: 0, qy: 0, qz: 0, tx: cx, ty: cy, tz: 0 },
    lines: Array.from({ length: 72 }, () => 0),
    ...overrides,
  };
}

const prediction = (row: number, status: PredictionRow["status"], pair: number | null, score = 0.8) =>
  makeRow({ kind: "prediction", row, status, pair_id: pair, score });

test("a complete answer passes the guard and a partial one does not", () => {
  assert.equal(isBoxComparison(makeDoc()), true);
  const damaged: [string, (doc: Record<string, any>) => void][] = [
    ["format", (doc) => (doc.format = "coperceive-compare")],
    ["version", (doc) => (doc.format_version = 2)],
    ["run id", (doc) => delete doc.runs.b.run_id],
    ["frames", (doc) => delete doc.outputs[0].frames],
    ["class", (doc) => (doc.outputs[0].frames[0].ground_truth[0].difference = "found")],
    ["status", (doc) => (doc.outputs[0].frames[0].predictions.a[0].status = "ignored")],
    ["counts", (doc) => delete doc.outputs[0].frames[0].counts.differences.excluded],
    ["totals", (doc) => delete doc.outputs[0].totals.b],
    ["bin", (doc) => delete doc.outputs[0].breakdowns.distance[0].runs.a.n_objects],
    ["occlusion", (doc) => delete doc.outputs[0].breakdowns.occlusion],
  ];
  for (const [name, damage] of damaged) {
    const doc = makeDoc() as unknown as Record<string, any>;
    damage(doc);
    assert.equal(isBoxComparison(doc), false, name);
  }
});

test("the path encodes the scene and both runs, and a failure says what to do", () => {
  assert.equal(boxComparisonPath("a b", "run/1", "r&2"), "/api/scenes/a%20b/predictions/run%2F1/box-comparison?compare=r%262");
  assert.equal(
    boxComparisonFailure("no run 'x' under the predictions root."),
    "Could not read the model comparison: no run 'x' under the predictions root. Turn Show model comparison off and on again to retry, or choose another run B.",
  );
  assert.match(boxComparisonFailure(""), /: the request failed\. /);
});

test("frame rows join the document by output, time and row; a true positive takes its box's class", () => {
  const doc = makeDoc();
  const index = differenceIndex(doc, 0);
  const classes: [PredictionRow, "A" | "B", Difference | null][] = [
    [makeRow({ row: 0, status: "tp", pair_id: 7 }), "A", "both"],
    [makeRow({ row: 1 }), "B", "only_a"],
    [makeRow({ row: 2 }), "A", "only_b"],
    [makeRow({ row: 3 }), "A", "neither"],
    [makeRow({ row: 4, status: "ignored" }), "A", "excluded"],
    [prediction(1, "tp", 8), "A", "only_a"], // A's row 1 found ground-truth row 1
    [prediction(1, "tp", 8), "B", "only_b"], // B's row 1 found ground-truth row 2
    [prediction(2, "fp", null), "A", null], // a false positive has no class
    [prediction(5, "below_threshold", null, 0.1), "A", null], // not listed in the document
    [makeRow({ row: 1, source: "single" }), "A", "neither"], // same row, other output
    [makeRow({ row: 1, agent_id: "rsu" }), "A", null], // an output the document lacks
    [makeRow({ row: 1, time_us: 100_000 }), "A", null], // another sample than the index's
    [makeRow({ row: null }), "A", null],
  ];
  for (const [row, tag, wanted] of classes) {
    assert.equal(rowDifference(index, row, tag), wanted, `${row.kind} ${row.source} ${row.row} ${tag}`);
  }
  assert.equal(rowDifference(differenceIndex(doc, 100_000), makeRow({ row: 1, time_us: 100_000 }), "A"), "only_b");
  assert.equal(differenceIndex(doc, 5).size, 0);
});

test("the difference filter keeps the rows of the chosen classes, and every row without a choice", () => {
  const doc = makeDoc();
  const index = differenceIndex(doc, 0);
  const rows = [makeRow({ row: 0, status: "tp", pair_id: 1 }), makeRow({ row: 1 }), makeRow({ row: 2 }), prediction(0, "tp", 1), prediction(1, "tp", 2), prediction(2, "fp", null)];
  assert.equal(filterByDifference(rows, "A", index, new Set()), rows);
  assert.equal(filterByDifference(rows, "A", null, new Set(["both"])), rows);
  const kept = (tag: "A" | "B", shown: Difference[]) =>
    filterByDifference(rows, tag, index, new Set(shown)).map((row) => `${row.kind}:${row.row}`);
  assert.deepEqual(kept("A", ["only_a"]), ["gt:1", "prediction:1"]);
  assert.deepEqual(kept("B", ["only_a"]), ["gt:1"]);
  assert.deepEqual(kept("B", ["only_b", "both"]), ["gt:0", "gt:2", "prediction:0", "prediction:1"]);
  assert.deepEqual(kept("A", ["excluded"]), []);
});

test("the bin tables read each run's objects, AP at the chosen key and the classes, and say no objects", () => {
  const output = comparisonOutput(makeDoc(), "ego", "fused");
  assert.ok(output);
  assert.deepEqual(apKeys(output), ["0.5", "0.7"]);
  assert.equal(defaultApKey(["0.5", "0.7"], 0.7), "0.7");
  assert.equal(defaultApKey(["0.5", "0.7"], 0.3), "0.5");
  assert.equal(defaultApKey([], 0.5), "");
  const [near, far] = binLines(output, "distance", "0.5");
  assert.deepEqual(near, {
    bin: "0-30",
    objects: { a: 2, b: 2 },
    ap: { a: 0.5, b: 1 },
    empty: { a: false, b: false },
    delta: 0.5,
    differences: { ...zero, both: 1 },
  });
  assert.deepEqual(far?.empty, { a: true, b: false });
  assert.deepEqual(far?.ap, { a: null, b: 1 });
  assert.equal(binLines(output, "distance", "0.7")[0]?.ap.a, 0.25);
  assert.equal(binLines(output, "occlusion", "0.5")[0]?.bin, "unknown");
  assert.equal(comparisonOutput(makeDoc(), "ego", "late"), null);
  assert.equal(frameAt(output, 100_000)?.counts.differences.only_b, 1);
  assert.equal(frameAt(output, null), null);
  assert.deepEqual([tableNumber(null), tableNumber(3), tableNumber(0.12345)], ["—", "3", "0.123"]);
});

test("the split view keeps what the prediction layer draws for one output", () => {
  const rows = [
    makeRow({ row: 0, status: "tp", pair_id: 1 }), // drawn as its true positive only
    makeRow({ row: 1, status: "miss" }),
    makeRow({ row: 2, status: "ignored" }),
    prediction(0, "tp", 1),
    prediction(1, "fp", null, 0.6),
    prediction(2, "below_threshold", null, 0.1),
    prediction(3, "ignored", null, 0.5),
    makeRow({ row: 5, source: "single" }),
    makeRow({ kind: "prediction", row: 9, status: "fp", score: 0.9, agent_id: "rsu" }),
  ];
  for (const [minScore, hidden] of [[0.3, []], [0.05, []], [0.3, ["fp", "ignored"]], [0.7, ["miss"]]] as const) {
    const showStatuses = new Set(STATUS_CHIPS.filter((chip) => !(hidden as readonly string[]).includes(chip)));
    const kept = splitRows(rows, { agentId: "ego", source: "fused", minScore, showStatuses, cooperative: new Set() });
    const one = rows.filter((row) => row.agent_id === "ego" && row.source === "fused");
    const layer = buildPredictionObjects(one, { showSources: new Set(["fused"]), showStatuses, cooperative: new Set(), minScore, runTag: "A", runId: "det-a" });
    const drawn = { tp: 0, fp: 0, miss: 0, ignored: 0 };
    for (const row of kept) drawn[row.status === "below_threshold" ? "ignored" : (row.status as keyof typeof drawn)] += 1;
    assert.deepEqual(drawn, layer.counts, `score ${minScore}, hidden ${hidden.join(",")}`);
  }
  const recovered = makeRow({ row: 1, status_single: "miss", status_fused: "tp", seen_by_other_gt: true, other_kind: "computed" });
  const kept = splitRows([recovered, makeRow({ row: 3 })], { agentId: "ego", source: "fused", minScore: 0.3, showStatuses: new Set(STATUS_CHIPS), cooperative: new Set(["recovered"]) });
  assert.deepEqual(kept.map((row) => row.row), [1]);
});

test("a footprint turns with the box's yaw and both panes share one square extent", () => {
  const half = Math.SQRT1_2;
  const turned = footprint(makeRow({ cx: 0, cy: 0, qw: half, qz: half })); // 90 degrees: length along y
  const rounded = turned.map(([x, y]) => [Math.round(x * 1e6) / 1e6 + 0, Math.round(y * 1e6) / 1e6 + 0]);
  assert.deepEqual(rounded, [[-1, 2], [-1, -2], [1, -2], [1, 2]]);
  assert.equal(splitExtent([[], []]), null);
  const a = [makeRow({ cx: 0, cy: 0 })];
  const b = [makeRow({ cx: 20, cy: 4 })];
  // x from -2 to 22, y from -1 to 5: the span is the larger side plus 3 m each way.
  assert.deepEqual(splitExtent([a, b]), { x0: -5, y0: 2 - 15, span: 30 });
});

test("pane boxes are drawn from above in the status line with its letter, run B's dashes shifted", () => {
  const extent = { x0: 0, y0: 0, span: 20 };
  const index = differenceIndex(makeDoc(), 0);
  const [miss, fp] = [makeRow({ row: 1, cx: 10, cy: 10 }), prediction(2, "fp", null)];
  const [boxA] = splitBoxes([miss], "A", extent, index);
  assert.ok(boxA);
  // (10, 10) with 4 m by 2 m, 10 units a metre, y up: corners at x 80 and 120, y 90 and 110.
  assert.equal(boxA.points, "120,90 80,90 80,110 120,110");
  assert.deepEqual([boxA.chip, boxA.letter, boxA.difference, boxA.dash, boxA.dashOffset, boxA.width], ["miss", "M", "only_a", "1.5 3", 0, 2.25]);
  assert.deepEqual(boxA.label, [120, 88]);
  const [boxB] = splitBoxes([miss], "B", extent, index);
  assert.ok(Math.abs((boxB?.dashOffset ?? 0) - 2.25) < 1e-9); // half of the 4.5 unit period
  const [false_] = splitBoxes([fp], "A", extent, index);
  assert.deepEqual([false_?.letter, false_?.difference, false_?.dash], ["F", null, "6 3"]);
  assert.deepEqual(Object.values(STATUS_LETTERS), ["T", "F", "M", "I"]);
  assert.equal(SPLIT_SIZE, 200);
});
