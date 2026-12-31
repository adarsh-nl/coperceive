// SPDX-License-Identifier: Apache-2.0
/** "Accuracy against bytes": the request, the guard of the answer and its words. Every number is made up. */
import assert from "node:assert/strict";
import test from "node:test";
import { budgetRequest, bytesOf, isBudgetView, joinedRuns, optionHint, scoredRuns, thresholdChoices, type BudgetView } from "./accuracyBytes.ts";
import type { RunInfo } from "./predictionTypes.ts";

function view(): BudgetView {
  return {
    table: { header: ["", "Run", "Sent", "Remark"], rows: [["1", "late", "boxes", ""]] },
    caption: "caption",
    lines: [["mid-2", "mid-8", "mid-32"]],
    remarks: ["warning: w", "note: n"],
    figure_png: "AAEC",
    no_figure: null,
    files: ["communication-budget.json"],
    archive_name: "communication-budget.zip",
    archive: "AAEC",
  };
}

const run = (run_id: string, evaluated: boolean, thresholds: number[]) =>
  ({ run_id, evaluated, config: evaluated ? { thresholds } : null }) as unknown as RunInfo;

test("the request names the runs and says a payload only where the user did", () => {
  assert.deepEqual(budgetRequest(["b", "a"], new Map([["a", "boxes"], ["b", ""], ["gone", "features"]]), ""), {
    runs: [
      { run_id: "b", payload: null },
      { run_id: "a", payload: "boxes" },
    ],
    threshold: null,
  });
  assert.equal(budgetRequest([], new Map(), "0.7").threshold, 0.7);
  // A run may have the name of something every object has.
  const names = ["constructor", "toString", "__proto__"];
  assert.deepEqual(budgetRequest(names, new Map([["__proto__", "boxes"]]), "").runs.map((run) => run.payload), [null, null, "boxes"]);
});

test("only scored runs are offered, and only thresholds they were scored at", () => {
  const runs = [run("a", true, [0.5, 0.7]), run("b", false, []), run("c", true, [2, 0.5])];
  assert.deepEqual(scoredRuns(runs).map((item) => item.run_id), ["a", "c"]);
  assert.deepEqual(thresholdChoices(runs, ["a", "b", "c"]), ["0.5", "0.7", "2"]);
  assert.deepEqual(thresholdChoices(runs, ["b"]), []);
});

test("the guard refuses an answer without any one field the screen reads", () => {
  assert.equal(isBudgetView(view()), true);
  for (const key of Object.keys(view())) {
    const body: Record<string, unknown> = { ...view() };
    delete body[key];
    assert.equal(isBudgetView(body), false, key);
  }
  assert.equal(isBudgetView({ ...view(), lines: ["mid-2"] }), false);
  assert.equal(isBudgetView({ ...view(), lines: [["mid-2", 8]] }), false);
  assert.equal(isBudgetView({ ...view(), remarks: [{ message: "w" }] }), false);
  // A row that is short would shift every number after it into another column.
  assert.equal(isBudgetView({ ...view(), table: { header: ["", "Run"], rows: [["1"]] } }), false);
  assert.equal(isBudgetView({ ...view(), table: { header: ["", "Run"], rows: [["1", 2]] } }), false);
  // Without a plot there is a reason, and never both or neither.
  assert.equal(isBudgetView({ ...view(), figure_png: null, no_figure: "no plot was written" }), true);
  assert.equal(isBudgetView({ ...view(), figure_png: null }), false);
  assert.equal(isBudgetView({ ...view(), no_figure: "why" }), false);
  assert.equal(isBudgetView(null), false);
});

test("the runs that a line of the plot joins are named in words, and only with a plot", () => {
  assert.deepEqual(joinedRuns(view()), ["Joined by a line: mid-2, mid-8, mid-32."]);
  assert.deepEqual(joinedRuns({ ...view(), lines: [] }), []);
  assert.deepEqual(joinedRuns({ ...view(), figure_png: null, no_figure: "no plot was written" }), []);
});

test("a refusal that names an option says where it is in the window", () => {
  assert.equal(optionHint("different protocols"), null);
  assert.equal(optionHint("pass --payload late=KIND"), "In this window, --payload is the list beside each run.");
  assert.match(optionHint("transmitted sizes of run 'a': transmitted.json is missing; run it again") ?? "", /choose Open predictions/);
  assert.match(optionHint("--threshold 0.6 is not one") ?? "", /--threshold is the list Accuracy at\.$/);
});

test("the archive's bytes are those the server encoded", () => {
  assert.deepEqual([...bytesOf("AAH/gA==")], [0, 1, 255, 128]);
});
