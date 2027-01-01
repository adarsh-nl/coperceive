// SPDX-License-Identifier: Apache-2.0
/**
 * The chart of a sweep's scores: its lines, its words and its table, and the frame it shares
 * with a training's curves. Every score is invented.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import type { TrainingCurve } from "./curvePlot";
import type { ArrayCell } from "./sweepArrayPlan";
import {
  MAX_LINES,
  chartFields,
  chartLines,
  chartNotes,
  chartSummary,
  drawnValues,
  lineRuns,
  lineStyle,
  noChartText,
  pointText,
} from "./sweepLines";
import { sweepValues } from "./sweepResults";
import { scoreFormat, type ScoreMetric, type SweepScores } from "./sweepScores";

const { createElement } = await import("react");
const { renderToStaticMarkup } = await import("react-dom/server");
const { SweepChart } = await import("./SweepChart.tsx");
const { TrainingCurves } = await import("./TrainingCurves.tsx");

/** The cells of these fault texts, or of a model and its faults, in task order. */
function cells(texts: readonly (string | [model: string, faults: string])[]): ArrayCell[] {
  return texts.map((text, index) => ({
    index,
    run_id: `sweep-1790000000-${String(index).padStart(10, "0")}`,
    argv: typeof text === "string" ? [`--perturb=${text}`] : [`--model=${text[0]}`, `--perturb=${text[1]}`],
  }));
}

function valuesOf(list: ArrayCell[]): Record<string, string>[] {
  const values = sweepValues(list);
  assert.ok(values);
  return values;
}

const lines = (list: ArrayCell[], scores: (number | null)[], field: string) => chartLines(valuesOf(list), scores, field, "default");
const plain = (value: number) => String(value);

const CELLS_2X2 = cells([
  "latency_frames=0,pose_noise_xy=0,seed=0",
  "latency_frames=0,pose_noise_xy=1.5,seed=0",
  "latency_frames=1,pose_noise_xy=0,seed=0",
  "latency_frames=1,pose_noise_xy=1.5,seed=0",
]);
const NOISE_0 = "default, Pose noise (x, y) (m) 0";
const NOISE_15 = "default, Pose noise (x, y) (m) 1.5";

test("a line goes through its values by their number, whatever the order they were typed in", () => {
  const typed = cells(["pose_noise_xy=1,seed=0", "pose_noise_xy=0,seed=0", "pose_noise_xy=0.5,seed=0"]);
  assert.deepEqual(chartFields(valuesOf(typed)), ["pose_noise_xy"]);
  const [line, ...more] = lines(typed, [0.3, 0.7, 0.5], "pose_noise_xy");
  assert.equal(more.length, 0);
  assert.equal(line.name, "default");
  assert.deepEqual(line.points.map((point) => point.text), ["0", "0.5", "1"]);
  assert.deepEqual(lineRuns(line), [[[0, 0.7], [0.5, 0.5], [1, 0.3]]]);
});

test("the other varied fields and the model make the lines, the seed does not", () => {
  const byLatency = lines(CELLS_2X2, [0.7, 0.6, 0.5, 0.4], "latency_frames");
  assert.deepEqual(byLatency.map((line) => [line.name, lineRuns(line)]), [
    [NOISE_0, [[[0, 0.7], [1, 0.5]]]],
    [NOISE_15, [[[0, 0.6], [1, 0.4]]]],
  ]);
  const byNoise = lines(CELLS_2X2, [0.7, 0.6, 0.5, 0.4], "pose_noise_xy");
  assert.deepEqual(byNoise.map((line) => [line.name, lineRuns(line)]), [
    ["default, Latency (frames) 0", [[[0, 0.7], [1.5, 0.6]]]],
    ["default, Latency (frames) 1", [[[0, 0.5], [1.5, 0.4]]]],
  ]);
  const models = cells([
    ["late", "pose_noise_xy=0,seed=0"], ["late", "pose_noise_xy=0,seed=1"],
    ["late", "pose_noise_xy=0.5,seed=0"], ["late", "pose_noise_xy=0.5,seed=1"],
    ["early", "pose_noise_xy=0,seed=0"], ["early", "pose_noise_xy=0,seed=1"],
    ["early", "pose_noise_xy=0.5,seed=0"], ["early", "pose_noise_xy=0.5,seed=1"],
  ]);
  assert.deepEqual(chartFields(valuesOf(models)), ["pose_noise_xy"], "neither the model nor the seed");
  const compared = lines(models, [0.8, 0.6, 0.5, 0.25, 0.9, 0.7, 0.375, 0.125], "pose_noise_xy");
  assert.deepEqual(compared.map((line) => [line.name, line.points.map((point) => point.score?.mean)]), [
    ["late", [0.7, 0.375]],
    ["early", [0.8, 0.25]],
  ]);
});

test("a fault of one agent is a field too, named by its agent, and its cell without it is 0", () => {
  const faulted = JSON.stringify({
    agents: { uav: { pose_offset_x: 1.5 } },
    format: "coperceive-fault-spec",
    format_version: 2,
    seed: 0,
  });
  const list = cells([faulted, "seed=0"]);
  const [field] = chartFields(valuesOf(list));
  const own = lines(list, [0.25, 0.75], field);
  assert.deepEqual(own.map(lineRuns), [[[[0, 0.75], [1.5, 0.25]]]]);
  assert.match(chartSummary(own, "mAP@0.5", field, plain), /^mAP@0\.5 against uav: Pose offset x \(m, world x\), 1 line\./);
});

test("a point over seeds is the mean that sweep.json has, with the lowest and the highest", () => {
  const file = new URL("../../../tests/fixtures/sweep_scores/seed_means.json", import.meta.url);
  const means = JSON.parse(readFileSync(file, "utf8")) as {
    cells: { perturb: string; score: number | null }[];
    aggregates: { pose_noise_xy: string; mean: number; n: number }[];
  };
  const [line] = lines(cells(means.cells.map((cell) => cell.perturb)), means.cells.map((cell) => cell.score), "pose_noise_xy");
  assert.deepEqual(line.points.map((point) => point.text), means.aggregates.map((row) => row.pose_noise_xy));
  assert.deepEqual(line.points.map((point) => point.found), means.aggregates.map((row) => row.n));
  for (const at of [0, 1]) {
    const { score } = line.points[at];
    assert.ok(score && Math.abs(score.mean - means.aggregates[at].mean) <= 1e-12, `${score?.mean}`);
  }
  // 0.7125 + 0.725 + 0.7381 = 2.1756, a third of which is 0.7252.
  assert.deepEqual(line.points[0].score, { mean: 0.7252, low: 0.7125, high: 0.7381 });
  assert.deepEqual([line.points[1].score?.low, line.points[1].score?.high], [0.5877, 0.6431]);
  // The file's mean of 1.5 is over the two seeds that have a number; the chart draws none.
  assert.equal(line.points[2].score, null);
  assert.deepEqual(line.points.map((point) => pointText(point, (value) => value.toFixed(3))), [
    "0.725 (0.713 to 0.738, 3 seeds)",
    "0.611 (0.588 to 0.643, 3 seeds)",
    "No mean: 2 of 3 seeds have a number",
  ]);
});

test("means that differ only by the rounding of a sum are one number and stay short", () => {
  const list = cells([0, 1].flatMap((noise) => [0, 1, 2].map((seed) => `pose_noise_xy=${noise},seed=${seed}`)));
  assert.notEqual((0.1 + 0.2 + 0.3) / 3, (0.3 + 0.2 + 0.1) / 3, "the plain sums differ");
  const [line] = lines(list, [0.1, 0.2, 0.3, 0.3, 0.2, 0.1], "pose_noise_xy");
  const drawn = line.points.map((point) => point.score?.mean ?? null);
  assert.deepEqual(drawn, [0.2, 0.2]);
  assert.equal(scoreFormat(drawn, false)(0.2), "0.200");
});

test("no line is drawn over a value whose seeds have not all a number, and the note says which", () => {
  const list = cells([0, 1, 2].flatMap((frames) => [0, 1].map((seed) => `latency_frames=${frames},seed=${seed}`)));
  const [line] = lines(list, [0.75, 0.25, 0.5, null, 0.125, 0.375], "latency_frames");
  assert.deepEqual(lineRuns(line), [[[0, 0.5]], [[2, 0.25]]]);
  assert.deepEqual(chartNotes([line], 0.1), [
    "Lines join the values that were tested; nothing was measured between them.",
    "Each point is the mean of 2 seeds; its bar goes from the lowest to the highest.",
    "The vertical axis does not start at 0.",
    "No point for default at 1: 1 of 2 seeds have a number.",
  ]);
  assert.equal(chartSummary([line], "mAP@0.5", "latency_frames", plain), "mAP@0.5 against Latency (frames), 1 line. default: 0.5 at 0, no number at 1, 0.25 at 2.");
  // With one seed a point is a run, and an axis that starts at or below 0 needs no word.
  const single = lines(CELLS_2X2, [0.7, 0.6, null, 0], "latency_frames");
  assert.deepEqual(chartNotes(single, -0.04).slice(1), [
    "One seed: each point is one run.",
    `No point for ${NOISE_0} at 1: its cell has no number.`,
  ]);
  assert.equal(pointText(single[0].points[1], plain), "No number");
  assert.equal(pointText(single[1].points[1], plain), "0", "a score of 0 is a number");
});

test("many missing points are counted instead of listed", () => {
  const list = cells([0, 1, 2, 3, 4, 5].map((frames) => `latency_frames=${frames},seed=0`));
  const four = chartNotes(lines(list, [0.5, 0.5, null, null, null, null], "latency_frames"), 0);
  assert.equal(four.filter((note) => note.startsWith("No point for")).length, 4);
  const five = chartNotes(lines(list, [0.5, null, null, null, null, null], "latency_frames"), 0);
  assert.equal(five.at(-1), "5 points are missing, because a cell has no number; the table names each.");
  assert.equal(five.filter((note) => note.startsWith("No point for")).length, 0);
});

/** `count` lines of two points each: that many yaw noises by two latencies. */
const manyCells = (count: number) =>
  cells(Array.from({ length: count }, (_, yaw) => [0, 1].map((frames) => `latency_frames=${frames},pose_noise_yaw=${yaw},seed=0`)).flat());

test("eight lines are told apart by dash and mark, and nine are not drawn", () => {
  assert.equal(new Set(Array.from({ length: MAX_LINES }, (_, index) => JSON.stringify(lineStyle(index)))).size, MAX_LINES);
  const eight = lines(manyCells(8), new Array<number>(16).fill(0.5), "latency_frames");
  assert.equal(eight.length, 8);
  assert.equal(noChartText(eight, "mAP@0.5", 2), null);
  const nine = lines(manyCells(9), new Array<number>(18).fill(0.5), "latency_frames");
  const text = "No chart: this sweep has 9 lines, and the chart can tell 8 apart. The table has the numbers.";
  assert.equal(noChartText(nine, "mAP@0.5", 1), text);
  // With another field to choose the page says so: over the yaw noise the same cells are 2 lines.
  assert.equal(noChartText(nine, "mAP@0.5", 2), `${text} Another field on the horizontal axis may give fewer lines.`);
  assert.equal(lines(manyCells(9), new Array<number>(18).fill(0.5), "pose_noise_yaw").length, 2);
});

test("without two values of a fault, or without a number, the page says why there is no chart", () => {
  const seeds = cells(["pose_noise_xy=0.2,seed=0", "pose_noise_xy=0.2,seed=1"]);
  assert.deepEqual(chartFields(valuesOf(seeds)), []);
  assert.equal(noChartText([], "mAP@0.5", 0), "No chart: no fault field of this sweep has two or more values.");
  const none = lines(CELLS_2X2, [null, null, null, null], "latency_frames");
  assert.equal(noChartText(none, "mAP@0.7", 2), "No chart: no cell has a number for mAP@0.7.");
  const list = cells([0, 1].flatMap((frames) => [0, 1].map((seed) => `latency_frames=${frames},seed=${seed}`)));
  const partly = lines(list, [0.5, null, null, 0.5], "latency_frames");
  assert.deepEqual(drawnValues(partly), []);
  assert.equal(noChartText(partly, "mAP@0.7", 1), "No chart: no tested value has a number for mAP@0.7 from every seed.");
});

const metric = (field: string): ScoreMetric => ({
  eval: "default",
  path: null,
  field,
  threshold: 0.5,
  criterion: "iou_bev",
  protocol: "ranking per_frame, ground truth connected_union (70 m)",
  class_thresholds: false,
  max_range_m: null,
  min_visibility: null,
  classes_renamed: false,
  headline: true,
});
const chart = (list: ArrayCell[], scores: SweepScores["cells"], exact = false, at = 0) =>
  renderToStaticMarkup(
    createElement(SweepChart, {
      cells: list,
      scores: { metrics: [metric("mAP@0.5 all"), metric("mAP@0.7 all")], preset: null, cells: scores },
      metric: at,
      exact,
      model: "default",
    }),
  );

test("the page draws the metric the matrix shows, with the numbers in words and in a table", () => {
  const scores = [[0.7123456789012345, 0.25], [0.7124, 0.125], [0.5, null], [0.375, 0]];
  const html = chart(CELLS_2X2, scores);
  const said = `mAP@0.5 against Latency (frames), 2 lines. ${NOISE_0}: 0.7123 at 0, 0.5000 at 1. ${NOISE_15}: 0.7124 at 0, 0.3750 at 1.`;
  assert.ok(html.includes(`<svg role="img" aria-label="${said}"`), html);
  assert.ok(html.includes(">mAP@0.5 against Latency (frames)</figcaption>"));
  assert.ok(html.includes('<option value="latency_frames" selected="">Latency (frames)</option><option value="pose_noise_xy">'));
  assert.match(html, /<th scope="row">1<\/th><td[^>]*>0\.5000<\/td><td[^>]*>0\.3750<\/td>/);
  // The value 1 of 0 to 1 and the score 0.5 of 0.375 to 0.7124, each with 6 % of room, in the
  // frame from 68 to 708 and from 170 up to 10.
  assert.ok(html.includes('transform="translate(673.71 108.50)"'), html);
  assert.equal(html.match(/transform="translate\(/g)?.length, 4 + 2, "four points and two samples in the legend");
  assert.match(chart(CELLS_2X2, scores, true), /<td[^>]*>0\.7123456789012345<\/td>/);

  const other = chart(CELLS_2X2, scores, false, 1);
  assert.ok(other.includes(">mAP@0.7 against Latency (frames)</figcaption>"));
  assert.ok(other.includes(`No point for ${NOISE_0} at 1: its cell has no number.`));
  assert.ok(!other.includes("does not start at 0"));
  assert.ok(html.includes("The vertical axis does not start at 0."));
  assert.ok(!/best/i.test(html + other), "nothing is ranked");
});

test("one field needs no choice; a chart that is not drawn leaves its table where there are numbers", () => {
  const seeds = cells([0, 1].flatMap((frames) => [0, 1].map((seed) => `latency_frames=${frames},seed=${seed}`)));
  const html = chart(seeds, [[0.5], [0.75], [0.25], [0.25]]);
  assert.ok(!html.includes("<select"));
  // One bar: the two seeds of latency 1 have the same number.
  assert.equal(html.match(/h8M/g)?.length, 1);
  assert.match(html, /<td[^>]*>0\.625 \(0\.500 to 0\.750, 2 seeds\)<\/td>/);

  const nine = chart(manyCells(9), new Array<number[]>(18).fill([0.5]));
  assert.ok(nine.includes("this sweep has 9 lines") && nine.includes("<table") && !nine.includes("<svg"));
  const hint = "Another field on the horizontal axis may give fewer lines.";
  assert.ok(nine.includes(hint) && nine.includes("<select"));
  const models = Array.from({ length: 9 }, (_, model) => [0, 1].map((frames): [string, string] => [`m${model}`, `latency_frames=${frames},seed=0`]));
  const oneField = chart(cells(models.flat()), new Array<number[]>(18).fill([0.5]));
  assert.ok(oneField.includes("this sweep has 9 lines") && !oneField.includes(hint) && !oneField.includes("<select"));
  const none = chart(CELLS_2X2, [[null], [null], [null], [null]]);
  assert.ok(none.includes("No chart: no cell has a number for mAP@0.5.") && !none.includes("<table"));
  // Faults the matrix cannot lay out: the page has said so in the matrix's place.
  assert.equal(chart(cells(["seed=0,seed=1", "seed=0"]), [[0.5], [0.5]]), "");
});

test("a training's curves keep their axes and their names in the shared frame", () => {
  const curve: TrainingCurve = {
    curve_file: true, value: "loss", metric: "score", better: "higher", has_validation: true,
    train_points: 2, validation_points: 2,
    train: [1, 2].map((epoch) => ({ position: epoch, epoch, iteration: 4, values: { loss: 3 - epoch } })),
    validation: [{ epoch: 1, value: 0.25 }, { epoch: 2, value: 0.5 }],
    best_epoch: 2, train_not_finite: 0, validation_not_finite: 0, names_left_out: 0, skipped: 0, truncated: false,
  };
  const html = renderToStaticMarkup(createElement(TrainingCurves, { curve, status: null, runId: "train-1", resumeFrom: "" }));
  const figures = html.match(/<figure style="margin:0">.*?<\/figure>/g) ?? [];
  assert.equal(figures.length, 2);
  for (const [at, name] of ["Training loss", "Validation score"].entries()) {
    const small = 'style="font-size:12px;fill:var(--text-subtle)"';
    assert.ok(figures[at].includes(`<text x="388" y="205" text-anchor="middle" ${small}>Finished epochs</text>`), figures[at]);
    assert.ok(figures[at].includes(`<text x="12" y="90" text-anchor="middle" transform="rotate(-90 12 90)" ${small}>${name}</text>`), figures[at]);
    // Both charts go from the start of epoch 1, at 0, to the end of epoch 2.
    assert.ok(figures[at].includes(`<text x="68" y="188" text-anchor="middle" ${small}>0</text>`), figures[at]);
    assert.ok(figures[at].includes(`<text x="708" y="188" text-anchor="middle" ${small}>2</text>`), figures[at]);
  }
});
