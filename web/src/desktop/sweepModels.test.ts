// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert";
import type { BuiltinPlugin, PipelineEntry } from "./runPlan";
import {
  cellCount,
  formProblems,
  requestFromForm,
  statusCommand,
  submissionRequest,
  type ArrayCell,
  type ModelComparison,
  type SweepArrayPlan,
  type SweepForm,
} from "./sweepArrayPlan";
import { datasetWarning, editedComparison, modelRows, newComparison, relistedComparison, trainingDatasets } from "./sweepModels";
import { cellValues, openedCellNote, sweepMatrix, type ArrayTaskState, type TaskStateName } from "./sweepResults";
import { canScore, cellScoreText, metricNote, scoresLine, type ScoreMetric, type SweepScoresAnswer } from "./sweepScores";

const { createElement } = await import("react");
const { renderToStaticMarkup } = await import("react-dom/server");
const { SweepModelChoice } = await import("./SweepModelChoice.tsx");
const { SweepMatrixTable } = await import("./SweepResultsView.tsx");

const zoo = (title: string, dataset: string, fusion: string) => ({ title, dataset, fusion, method: fusion, modalities: ["lidar"] });
const PLUGIN: BuiltinPlugin = {
  name: "fake",
  manifest: "/data/code/fake/grid-model.yaml",
  error: null,
  modules: [],
  models: {
    late: { gpu: true, options: ["checkpoint"], zoo: zoo("Late fusion", "opv2v", "late") },
    early: { gpu: true, options: ["checkpoint"], zoo: zoo("Early fusion", "opv2v", "early") },
    other: { gpu: true, options: ["checkpoint"], zoo: zoo("Other", "griffin", "late") },
    plain: { gpu: false, options: [] },
    chained: { gpu: false, options: [], depends_on: ["late"] },
  },
};
const LATE = "/data/code/ckpt/late.zip";
const EARLY = "/data/code/ckpt/early.zip";
const CHOSEN: ModelComparison = {
  ...newComparison("fake"),
  dataset: "opv2v",
  chosen: ["late", "early"],
  checkpoints: { late: ` ${LATE} `, early: EARLY },
};
const FORM: SweepForm = {
  manifest: "/data/code/fake/grid-model.yaml",
  model: "",
  scenes: "/data/scenes/prepared",
  sceneIds: "",
  rawRoot: "",
  options: "",
  pluginPython: "",
  axes: {},
  seeds: "0",
  limit: 1,
  gres: "",
  constraint: "",
  comparison: CHOSEN,
};
const RUN = "grid-1790000000";
const CELLS: ArrayCell[] = [
  ["late", "0"],
  ["late", "0.5"],
  ["early", "0"],
  ["early", "0.5"],
].map(([model, noise], index) => ({
  index,
  run_id: `${RUN}-00000000000${index}`,
  argv: [`--model=${model}`, `--perturb=pose_noise_xy=${noise},seed=0`],
}));
const states = (...names: TaskStateName[]) =>
  new Map(names.map((state, index): [number, ArrayTaskState] => [index, { index, state, reported: state.toUpperCase() }]));

test("a model can be chosen only once its checkpoint is named, and every other row says why not", () => {
  const rows = modelRows(PLUGIN, { ...newComparison("fake"), checkpoints: { late: LATE, early: "~/early.zip" } });
  assert.deepStrictEqual(
    rows.map((row) => [row.key, row.reason]),
    [
      ["late", ""],
      ["early", "Give its checkpoint as an absolute path that starts with / to choose it."],
      ["other", "Name its checkpoint file to choose it."],
      ["plain", ""],
      ["chained", "It needs other models to run first, which the tasks of one job array cannot do. Run it on its own."],
    ],
  );
  assert.strictEqual(rows[0].title, "Late fusion (late)");
  assert.strictEqual(rows[0].facts, "Fusion: late. Trained on opv2v.");
  assert.strictEqual(rows[3].facts, "Its manifest names no fusion method or training dataset.");
  assert.deepStrictEqual(trainingDatasets(PLUGIN), ["griffin", "opv2v"]);
  const html = renderToStaticMarkup(
    createElement(SweepModelChoice, { plugin: PLUGIN, comparison: newComparison("fake"), onChange: () => undefined }),
  );
  assert.match(html, /<fieldset[^>]*><legend[^>]*>Models to compare<\/legend>/);
  assert.strictEqual(html.match(/type="checkbox"[^>]*disabled/g)?.length, 4, "only the model without a checkpoint is free");
  assert.ok(html.includes("Name its checkpoint file to choose it."));
  assert.ok(html.includes("A repair and LiDAR calibration faults need one sweep per model."));
});

test("an edit that takes a model's checkpoint or dataset away also takes the choice away", () => {
  assert.deepStrictEqual(editedComparison(PLUGIN, { ...CHOSEN, chosen: [] }, { chosen: ["early", "late"] }).chosen, ["late", "early"]);
  assert.deepStrictEqual(editedComparison(PLUGIN, CHOSEN, { checkpoints: { early: EARLY } }).chosen, ["early"]);
  assert.deepStrictEqual(editedComparison(PLUGIN, CHOSEN, { dataset: "griffin" }).chosen, []);
  assert.deepStrictEqual(editedComparison(PLUGIN, CHOSEN, { dataset: "" }).chosen, ["late", "early"]);
});

test("the manifest's checkpoint block says which model needs a checkpoint, not the option's name", () => {
  const plugin: BuiltinPlugin = {
    ...PLUGIN,
    models: {
      named: { gpu: true, options: ["weights"], checkpoint_option: "weights" },
      plain: { gpu: true, options: ["checkpoint"], checkpoint_option: null },
      shared: { gpu: true, options: ["ckpt_root"], checkpoint_option: null },
      older: { gpu: true, options: ["checkpoint"] },
      olderShared: { gpu: true, options: ["ckpt_root"] },
    },
  };
  const rows = modelRows(plugin, newComparison("fake"));
  assert.deepStrictEqual(
    rows.map((row) => [row.key, row.takesCheckpoint, row.reason]),
    [
      ["named", true, "Name its checkpoint file to choose it."],
      ["plain", false, ""],
      ["shared", false, ""],
      ["older", true, "Name its checkpoint file to choose it."],
      ["olderShared", false, ""],
    ],
  );
  const shared = "Its weights come from the option ckpt_root: give ckpt_root=<path> under Model options, for all models together.";
  assert.deepStrictEqual(rows.map((row) => row.facts.endsWith(shared)), [false, false, true, false, true]);
  assert.ok(rows[1].facts.includes("give checkpoint=<path> under Model options"));
  assert.ok(!rows[0].facts.includes("Model options"));
  const html = renderToStaticMarkup(
    createElement(SweepModelChoice, { plugin, comparison: newComparison("fake"), onChange: () => undefined }),
  );
  assert.ok(html.includes("give ckpt_root=&lt;path&gt; under Model options"));
  assert.ok(html.includes("Checkpoint of named") && !html.includes("Checkpoint of shared"));
});

test("chosen models that were trained on different datasets are named as such, and stay chosen", () => {
  const checkpoints = { late: LATE, early: EARLY, other: "/data/code/ckpt/other.zip" };
  const mixed: ModelComparison = { plugin: "fake", dataset: "", chosen: ["late", "other"], checkpoints };
  const warning =
    "The chosen models were trained on different datasets (griffin, opv2v); on one scenes folder this is not a fair comparison.";
  assert.strictEqual(datasetWarning(PLUGIN, mixed), warning);
  assert.strictEqual(datasetWarning(PLUGIN, CHOSEN), "");
  // A model whose manifest names no dataset is not known to differ.
  assert.strictEqual(datasetWarning(PLUGIN, { ...mixed, chosen: ["late", "plain"] }), "");
  assert.deepStrictEqual(formProblems(requestFromForm({ ...FORM, comparison: mixed }, "sweep-1")), []);
  const list = (comparison: ModelComparison) =>
    renderToStaticMarkup(createElement(SweepModelChoice, { plugin: PLUGIN, comparison, onChange: () => undefined }));
  assert.match(list(mixed), /<p role="status" aria-label="Training datasets"[^>]*>The chosen models were trained on different/);
  assert.match(list(CHOSEN), /<p role="status" aria-label="Training datasets"[^>]*><\/p>/);
});

test("reading the cluster's list again keeps only what it still offers", () => {
  const listed = (plugin: BuiltinPlugin) =>
    [{ source: "builtin", plugin_manifest: FORM.manifest, builtin: plugin }] as unknown as PipelineEntry[];
  const again = (plugin: BuiltinPlugin) => relistedComparison(listed(plugin), FORM.manifest, CHOSEN);
  const { late, early, other } = PLUGIN.models;
  assert.deepStrictEqual(again(PLUGIN), CHOSEN);
  assert.deepStrictEqual(again({ ...PLUGIN, models: { late, other } })?.chosen, ["late"]);
  assert.deepStrictEqual(again({ ...PLUGIN, models: { late, early: { ...early, depends_on: ["late"] } } })?.chosen, ["late"]);
  // The path of a model that takes no checkpoint any more would be sent and refused.
  const plain = again({ ...PLUGIN, models: { late, early: { ...early, checkpoint_option: null } } });
  assert.deepStrictEqual([plain?.chosen, Object.keys(plain?.checkpoints ?? {})], [["late", "early"], ["late"]]);
  // A dataset that no model names any more would hide every row.
  assert.deepStrictEqual(again({ ...PLUGIN, models: { other } }), { plugin: "fake", dataset: "", chosen: [], checkpoints: {} });
  assert.strictEqual(relistedComparison([], FORM.manifest, CHOSEN), null);
  assert.strictEqual(relistedComparison(listed(PLUGIN), "/data/code/gone.yaml", CHOSEN), null);
  assert.strictEqual(relistedComparison(listed(PLUGIN), FORM.manifest, null), null);
});

test("the chosen models become the request of a grid, alone or with one fault field", () => {
  const alone = requestFromForm(FORM, "sweep-1790000000");
  assert.strictEqual(alone.run_id, RUN);
  assert.strictEqual(alone.model, "late");
  assert.strictEqual(alone.plugin, "fake");
  assert.deepStrictEqual(alone.models, [
    { key: "late", checkpoint: LATE },
    { key: "early", checkpoint: EARLY },
  ]);
  // Without a fault there is no seed, so it is neither counted nor asked for.
  assert.strictEqual(cellCount(alone), 2);
  assert.strictEqual(cellCount({ ...alone, seeds: ["0", "1", "2"] }), 2);
  assert.deepStrictEqual(formProblems({ ...alone, seeds: [] }), []);
  const noise = requestFromForm({ ...FORM, axes: { pose_noise_xy: "0 0.5" }, seeds: "0 1" }, "sweep-1790000000");
  assert.strictEqual(cellCount(noise), 8);
  assert.deepStrictEqual(formProblems(noise), []);
  assert.deepStrictEqual(formProblems({ ...noise, seeds: [] }), ["Give at least one seed, for example 0."]);
  const one = requestFromForm({ ...FORM, comparison: { ...CHOSEN, chosen: ["late"] } }, "sweep-1");
  assert.deepStrictEqual(formProblems(one), ["Choose at least two models to compare."]);
  const two = requestFromForm({ ...FORM, axes: { pose_noise_xy: "0 1", latency_frames: "0 1" } }, "sweep-1");
  assert.match(formProblems(two).join(" "), /at most one fault field.*coperceive experiment grid on the cluster\.$/);
  // Fields with one value each stand beside the one that is compared: they add no combination.
  const uav = { agent: "uav", path: ["pose_offset_x"], values: "0 1" };
  const beside = requestFromForm(
    { ...FORM, axes: { pose_noise_xy: "0.2", latency_frames: "1" }, agents: [uav], repair: "bev-grid-search" },
    "sweep-1",
  );
  assert.strictEqual(cellCount(beside), 4);
  assert.deepStrictEqual(formProblems(beside), []);
  // A comparison has no repair: the typed name stays in the form for a sweep of one model.
  assert.ok(!("repair" in beside));
  const both = requestFromForm({ ...FORM, axes: { pose_noise_xy: "0 1" }, agents: [uav] }, "sweep-1");
  assert.match(formProblems(both).join(" "), /with several values for at most one fault field/);
  const drift = { agent: "uav", path: ["lidar_calibration", "top", "drift_per_s", "yaw"], values: "0.1" };
  assert.deepStrictEqual(formProblems(requestFromForm({ ...FORM, agents: [drift] }, "sweep-1")), [
    "Comparing models has no LiDAR calibration faults: remove those fields, or make one sweep per model.",
  ]);
  const values = Array.from({ length: 33 }, (_, n) => String(n)).join(" ");
  const many = requestFromForm({ ...FORM, axes: { latency_frames: values } }, "sweep-1");
  assert.match(formProblems(many).join(" "), /66 cells, more than coperceive's limit of 64/);
  assert.match(formProblems({ ...alone, limit: 9 }).join(" "), /Choose 1 to 8 tasks running at once/);
  // The form without a comparison is the robustness sweep it was, with none of the new keys.
  const sweep = requestFromForm({ ...FORM, comparison: null }, "sweep-1");
  assert.ok(!("models" in sweep) && !("plugin" in sweep) && sweep.run_id === "sweep-1");
});

test("the submission names the files that were shown, and the page the grid's own status command", () => {
  const request = requestFromForm(FORM, "sweep-1790000000");
  const plan = {
    command: "/opt/bin/coperceive experiment grid '{}' --bind out=x",
    out: `/data/results/sweeps/${RUN}`,
    files_sha256: "ab".repeat(32),
  } as SweepArrayPlan;
  assert.strictEqual(submissionRequest(request, plan).files_sha256, "ab".repeat(32));
  assert.strictEqual(submissionRequest(request, { ...plan, files_sha256: undefined }), request);
  assert.strictEqual(
    statusCommand(plan),
    `/opt/bin/coperceive experiment grid-status --out /data/results/sweeps/${RUN} --run-id ${RUN}`,
  );
});

test("the matrix has the models as its rows, read from the cells' own arguments", () => {
  assert.deepStrictEqual(cellValues(CELLS[1]), { model: "late", pose_noise_xy: "0.5", seed: "0" });
  assert.deepStrictEqual(cellValues({ index: 0, run_id: "x", argv: ["--model=late"] }), { model: "late" });
  assert.strictEqual(cellValues({ index: 0, run_id: "x", argv: ["--model=a", "--model=b"] }), null);
  const agents = { index: 0, run_id: "x", argv: ["--model=a", '--perturb={"agents":{"uav":{}},"seed":0}'] };
  assert.strictEqual(cellValues(agents), null);
  const matrix = sweepMatrix(CELLS);
  assert.deepStrictEqual(
    [matrix?.rowAxis, matrix?.columnAxis, matrix?.rows, matrix?.columns],
    ["model", "pose_noise_xy", ["late", "early"], ["0", "0.5"]],
  );
  const alone = sweepMatrix(["late", "early"].map((key, index) => ({ index, run_id: `x${index}`, argv: [`--model=${key}`] })));
  assert.deepStrictEqual([alone?.rowAxis, alone?.columnAxis, alone?.rows], ["model", null, ["late", "early"]]);
  const html = renderToStaticMarkup(
    createElement(SweepMatrixTable, { cells: CELLS, states: states(), submitted: false, busy: "", onOpen: () => undefined }),
  );
  assert.match(html, /Rows: Model\. Columns: Pose noise \(x, y\) \(m\)\./);
  assert.match(html, /<th scope="row">early<\/th>/);
});

test("scores of a grid are collected as cells finish, and a cell without one says why", () => {
  const metric: ScoreMetric = {
    eval: "default",
    path: null,
    field: "mAP@0.5 all",
    threshold: 0.5,
    criterion: "iou_bev",
    protocol: "ranking per_frame, ground truth connected_union (70 m)",
    class_thresholds: false,
    max_range_m: null,
    min_visibility: null,
    classes_renamed: false,
    headline: true,
  };
  const none: SweepScoresAnswer = { scores: null, problem: null, job: null };
  const some: SweepScoresAnswer = {
    ...none,
    scores: {
      metrics: [metric],
      preset: null,
      cells: [[0.5], [null], [0.25], [null]],
      unscored: [null, "it has no run yet", null, "it has no run yet"],
    },
  };
  const running = states("completed", "running", "completed", "pending");
  // One finished cell is enough, and a sweep's rule (every task) does not apply.
  assert.strictEqual(canScore(none, CELLS, running), true);
  assert.strictEqual(canScore(none, CELLS, states("running", "failed", "pending", "pending")), false);
  assert.strictEqual(canScore(null, CELLS, running), false);
  // Offered again only when a cell without a number has finished since.
  assert.strictEqual(canScore(some, CELLS, running), false);
  assert.strictEqual(canScore(some, CELLS, states("completed", "completed", "completed", "pending")), true);
  assert.strictEqual(scoresLine(some, RUN, CELLS, running), "Scores read for 2 of 4 cells: 1 metric.");
  assert.match(scoresLine(none, RUN, CELLS, running), /not collected yet\. Collect the scores of the finished cells/);
  assert.match(scoresLine(none, RUN, CELLS, states("running")), /can be collected once a task has completed\.$/);
  assert.strictEqual(cellScoreText(some, 0, 2, undefined, false), "mAP@0.5 0.250");
  assert.strictEqual(cellScoreText(some, 0, 1, undefined, false), "No score when they were collected: it has no run yet");
  assert.match(metricNote({ ...metric, eval: "config" }, null), /An evaluation config other than coperceive's default/);
  const run = { run_id: CELLS[0].run_id, scenes: [], predictions_root: "", url: "" };
  assert.match(openedCellNote({ run, scored: false }), /scores its run itself/);
});

test("failed and cancelled tasks of a grid are counted, with where their logs are and what to do", () => {
  const none: SweepScoresAnswer = { scores: null, problem: null, job: null };
  const next =
    ", without a score. Each task's log in ~/logs on the server says why; its name ends with the job's id, _ and the " +
    "task's number. Then write a new sweep over the models that are missing (add another when it is only one).";
  // Every task failed: nothing can be collected, so the page does not say that it can.
  const failed = states("failed", "failed", "failed", "failed");
  assert.strictEqual(canScore(none, CELLS, failed), false);
  assert.strictEqual(scoresLine(none, RUN, CELLS, failed), `4 tasks failed${next}`);
  const cancelled = states("cancelled", "cancelled", "cancelled", "failed");
  assert.strictEqual(scoresLine(none, RUN, CELLS, cancelled), `1 task failed and 3 tasks were cancelled${next}`);
  // Some failed before a collection: the finished cells are offered, and the failed ones named.
  const some = states("completed", "failed", "completed", "cancelled");
  assert.strictEqual(canScore(none, CELLS, some), true);
  assert.strictEqual(
    scoresLine(none, RUN, CELLS, some),
    "Each task scores its own run; the scores are not collected yet. Collect the scores of the finished cells to see " +
      `them here. 1 task failed and 1 task was cancelled${next}`,
  );
  // While a task can still end otherwise, the page waits with the advice.
  const early = states("failed", "running", "pending", "pending");
  assert.match(scoresLine(none, RUN, CELLS, early), /can be collected once a task has completed\.$/);
  // Some failed after a collection, which had found no run of theirs, or a part of one.
  const unscored = [null, "it has no run yet", null, "its run is not scored"];
  const cells = [[0.5], [null], [0.25], [null]];
  const scores = { metrics: [{ field: "mAP@0.5 all" }], preset: null, cells, unscored };
  const answer = { ...none, scores } as unknown as SweepScoresAnswer;
  const after = states("completed", "failed", "completed", "cancelled");
  assert.strictEqual(canScore(answer, CELLS, after), false);
  assert.strictEqual(
    scoresLine(answer, RUN, CELLS, after),
    `Scores read for 2 of 4 cells: 1 metric. 1 task failed and 1 task was cancelled${next}`,
  );
  const text = (index: number) => cellScoreText(answer, 0, index, after.get(index), false);
  assert.strictEqual(text(1), "No score: its task failed");
  assert.strictEqual(text(3), "No score: its task was cancelled, and its run is not scored");
});
