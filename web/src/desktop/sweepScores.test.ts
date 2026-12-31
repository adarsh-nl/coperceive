// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert";
import { readFileSync } from "node:fs";
import type { ArrayCell } from "./sweepArrayPlan";
import { openedCellNote, type ArrayTaskState, type TaskStateName } from "./sweepResults";
import {
  canScore,
  cellScoreText,
  firstMetric,
  metricLabel,
  metricNote,
  scoresLine,
  scoreTexts,
  shownMetric,
  type ScoreMetric,
  type SweepScoresAnswer,
} from "./sweepScores";

const { createElement } = await import("react");
const { renderToStaticMarkup } = await import("react-dom/server");
const { SweepMatrixTable } = await import("./SweepResultsView.tsx");

const RUN = "sweep-1790000000";
const metric = (patch: Partial<ScoreMetric>): ScoreMetric => ({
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
  headline: false,
  ...patch,
});
const METRICS = [metric({ field: "mAP@0.7 all", threshold: 0.7 }), metric({ headline: true })];
const SCORED: SweepScoresAnswer = {
  scores: { metrics: METRICS, preset: null, cells: [[0.1, 0.7123456789012345], [null, 0.7124]] },
  problem: null,
  job: null,
};
const UNSCORED: SweepScoresAnswer = { scores: null, problem: null, job: null };
const CELLS: ArrayCell[] = [0, 1].map((index) => ({
  index,
  run_id: `${RUN}-000000000${index}`,
  argv: [`--perturb=pose_noise_xy=${index},seed=0`],
}));
const task = (index: number, state: TaskStateName): ArrayTaskState => ({ index, state, reported: state.toUpperCase() });
const states = (...names: TaskStateName[]) => new Map(names.map((name, index) => [index, task(index, name)]));
const withJob = (state: TaskStateName | null): SweepScoresAnswer => ({ ...UNSCORED, job: { job_id: "4250", state } });

test("two different numbers never read the same, and every digit is a choice away", () => {
  assert.deepStrictEqual(scoreTexts([0.25, 0.5, null], false), ["0.250", "0.500", null]);
  // Both are 0.712 to three decimals.
  assert.deepStrictEqual(scoreTexts([0.7123456789012345, 0.7124], false), ["0.7123", "0.7124"]);
  assert.deepStrictEqual(scoreTexts([0.7123456789012345, 0.7124], true), ["0.7123456789012345", "0.7124"]);
  assert.deepStrictEqual(scoreTexts([0.30000000000000004, 0.3], false), ["0.30000000000000004", "0.3"]);
  // Equal numbers stay equal at three decimals.
  assert.deepStrictEqual(scoreTexts([0.5, 0.5], false), ["0.500", "0.500"]);
});

test("a cell says its number with its metric, or why it has none", () => {
  assert.strictEqual(firstMetric(METRICS), 1);
  assert.strictEqual(cellScoreText(SCORED, 1, 0, task(0, "completed"), false), "mAP@0.5 0.7123");
  assert.strictEqual(cellScoreText(SCORED, 1, 0, task(0, "completed"), true), "mAP@0.5 0.7123456789012345");
  assert.strictEqual(cellScoreText(SCORED, 0, 1, task(1, "completed"), false), "No mAP@0.7: no class has ground truth");
  assert.strictEqual(cellScoreText(null, 0, 0, undefined, false), "");
  assert.strictEqual(cellScoreText(UNSCORED, 0, 0, task(0, "completed"), false), "Not scored yet");
  assert.strictEqual(cellScoreText(UNSCORED, 0, 0, task(0, "failed"), false), "No score: its task failed");
  assert.strictEqual(cellScoreText(UNSCORED, 0, 0, task(0, "cancelled"), false), "No score: its task was cancelled");
  const damaged = { ...UNSCORED, problem: "The file is not JSON." };
  assert.strictEqual(cellScoreText(damaged, 0, 0, task(0, "completed"), false), "Score not shown, see above");
});

test("a chosen metric is found again by what it is, not by its place in the list", () => {
  const seventy = { eval: "default", field: "mAP@0.7 all" };
  assert.strictEqual(shownMetric(METRICS, null), 1);
  assert.strictEqual(shownMetric(METRICS, seventy), 0);
  // Scored again with one more threshold: position 0 is another metric now.
  const later = [metric({ field: "mAP@0.3 all", threshold: 0.3 }), metric({ headline: true }), METRICS[0]];
  assert.strictEqual(shownMetric(later, seventy), 2);
  // The same column of another evaluation config is another metric: back to the first one.
  assert.strictEqual(shownMetric(later, { ...seventy, eval: "strict" }), 1);
  assert.strictEqual(shownMetric([], seventy), 0);
});

test("the metric's note says the threshold, the classes, the preset or config, and the protocol", () => {
  const note = metricNote(METRICS[1], null);
  assert.match(note, /^mAP@0\.5: mean average precision over all classes that have ground truth; /);
  assert.match(note, /bird's-eye-view IoU with the object is 0\.5 or more\. Coperceive's default evaluation config, no preset\. /);
  assert.doesNotMatch(note, /robustness result|Only boxes|left out|renamed/);
  assert.match(note, /Protocol: ranking per_frame, ground truth connected_union \(70 m\)\.$/);
  const metres = metric({ eval: "metres", field: "mAP@2.0 all", threshold: 2, criterion: "centre", class_thresholds: true });
  const named = metricNote(metres, { id: "a-preset-v1", sha256: "0123456789abcdef".repeat(4) });
  assert.match(named, /its centre is within 2 m of the object's\. Some classes have a threshold of their own/);
  assert.match(named, /Evaluation preset a-preset-v1 \(sha256 0123456789ab\)\. The cells were scored under the preset's rules, /);
  assert.match(named, /a cell with a fault may contradict what the preset assumes: quote it as a robustness result, not under/);
  // The settings that change the number, and the file of a user's own config even when it is
  // named like coperceive's.
  const own = metric({ path: "/data/my.yaml", max_range_m: 50, min_visibility: 0.4, classes_renamed: true });
  const settings = metricNote(own, null);
  assert.match(settings, /Only boxes within 50 m of the agent count\. Objects with a visibility below 0\.4 are left out\. /);
  assert.match(settings, /Some object classes are renamed before matching\. /);
  assert.match(settings, /Evaluation config default \(\/data\/my\.yaml\), no preset\./);
  assert.strictEqual(metricLabel(METRICS[0], METRICS), "mAP@0.7");
  assert.strictEqual(metricLabel(metres, [...METRICS, metres]), "mAP@2.0, evaluation config metres");
});

test("scoring is offered once no task can still bring or miss a run, and never twice at once", () => {
  assert.strictEqual(canScore(UNSCORED, CELLS, states("completed", "completed")), true);
  // No accounting on the site: coperceive looks at the runs themselves.
  assert.strictEqual(canScore(UNSCORED, CELLS, states("completed", "unknown")), true);
  for (const state of ["pending", "running", "failed", "cancelled"] as const) {
    assert.strictEqual(canScore(UNSCORED, CELLS, states("completed", state)), false, state);
  }
  assert.strictEqual(canScore(UNSCORED, CELLS, states("completed")), false, "a task never asked about");
  assert.strictEqual(canScore(null, CELLS, states("completed", "completed")), false);
  assert.strictEqual(canScore(SCORED, CELLS, states("completed", "completed")), false);
  assert.strictEqual(canScore(withJob("pending"), CELLS, states("completed", "completed")), false);
  assert.strictEqual(canScore(withJob("running"), CELLS, states("completed", "completed")), false);
  assert.strictEqual(canScore(withJob("failed"), CELLS, states("completed", "completed")), true);
});

test("the line above the matrix says what a refresh found", () => {
  const line = (answer: SweepScoresAnswer | null, ...names: TaskStateName[]) =>
    scoresLine(answer, RUN, CELLS, states(...names));
  assert.strictEqual(line(null, "completed", "completed"), "");
  assert.strictEqual(line(SCORED, "completed", "completed"), "Scores read for 2 cells: 2 metrics.");
  assert.strictEqual(line(UNSCORED, "completed", "completed"), "The sweep has no scores on the server.");
  assert.match(line(UNSCORED, "completed", "running"), /can be scored once every task has completed\.$/);
  assert.strictEqual(
    line(withJob("running"), "completed", "completed"),
    "Scoring job 4250 is running. Refresh again when it has ended.",
  );
  const log = `Its log is ~/logs/score-${RUN}-4250.err on the server.`;
  assert.strictEqual(line(withJob("failed"), "completed", "completed"), `Scoring job 4250 failed. ${log}`);
  assert.strictEqual(line(withJob(null), "completed", "completed"), `The state of scoring job 4250 is not known. ${log}`);
  // The log's name is the job name and number the script's #SBATCH lines give it.
  const cli = readFileSync(new URL("../../../coperceive/robustness/score_job.py", import.meta.url), "utf8");
  assert.ok(cli.includes('name = f"score-{run_id}"') && cli.includes('Path.home() / "logs"'));
});

test("a sweep with a failed or cancelled task is not told to wait, but what to do", () => {
  for (const [names, said] of [
    [["completed", "failed"], "1 task failed, and the app cannot run a cell again"],
    [["cancelled", "cancelled"], "2 tasks were cancelled, and the app"],
    // Also while another task still runs: waiting for it does not bring the missing run.
    [["failed", "running"], "1 task failed, and"],
    [["failed", "cancelled"], "1 task failed and 1 task was cancelled, and"],
  ] as [TaskStateName[], string][]) {
    const line = scoresLine(UNSCORED, RUN, CELLS, states(...names));
    assert.ok(line.includes(said), line);
    assert.match(line, /cannot be scored from here\. Either run the sweep command on the cluster without the Slurm flags/);
    assert.match(line, /Or submit a new sweep\.$/);
    assert.doesNotMatch(line, /once every task has completed/);
  }
});

test("the matrix shows each cell's score in words, and marks none as best", () => {
  const props = { cells: CELLS, states: states("completed", "completed"), submitted: true, busy: "", onOpen: () => undefined };
  const score = (cell: ArrayCell) => cellScoreText(SCORED, 1, cell.index, undefined, false);
  const drawn = renderToStaticMarkup(createElement(SweepMatrixTable, { ...props, score }));
  assert.match(drawn, /<span class="c-sweep-score">mAP@0\.5 0\.7123<\/span>/);
  assert.match(drawn, /<span class="c-sweep-score">mAP@0\.5 0\.7124<\/span>/);
  assert.doesNotMatch(drawn, /best|rank/i);
  assert.doesNotMatch(renderToStaticMarkup(createElement(SweepMatrixTable, props)), /c-sweep-score/);
});

test("Open run on an unscored cell names the page's own way to score it", () => {
  const run = { run_id: `${RUN}-0000000000`, scenes: ["coop"], predictions_root: "/tmp/p", url: "http://127.0.0.1:1/" };
  assert.match(openedCellNote({ run, scored: false }), /choose Score the cells… once every task has completed/);
});

test("the page calls the scoring commands with the names of their arguments", () => {
  // Tauri passes camelCase arguments to the Rust command's snake_case parameters.
  const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");
  const rust = read("../../../src-tauri/src/sweep_score_commands.rs");
  const page = read("./sweepScores.ts");
  const camel = (name: string) => name.replace(/_([a-z])/g, (_, letter: string) => letter.toUpperCase());
  for (const [command, sent] of [
    ["sweep_scores", "{ profileId, runId, cells }"],
    ["sweep_score_command", "{ profileId, request }"],
    ["sweep_score_submit", "{ profileId, request, command }"],
  ]) {
    const found = new RegExp(`async fn ${command}\\(([^)]*)\\)`).exec(rust);
    assert.ok(found, `${command} is a command of the app`);
    const names = [...found[1].matchAll(/(\w+):\s/g)].map((match) => camel(match[1]));
    assert.strictEqual(`{ ${names.join(", ")} }`, sent, command);
    assert.ok(page.includes(`("${command}", ${sent})`), command);
    assert.match(read("../../../src-tauri/src/main.rs"), new RegExp(`sweep_score_commands::${command},`));
  }
});
