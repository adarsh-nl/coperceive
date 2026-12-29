// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import {
  acceptedRows,
  askOf,
  bulkRows,
  fitFields,
  lookHint,
  suggestionText,
  suggestSummary,
  suggestTitle,
  type SuggestFields,
  type Suggestion,
  type Suggestions,
} from "./annotationSuggest.ts";
import type { RunInfo, RunOutput } from "./predictionTypes.ts";

// Every number here is made up for the test.
const NAMES = new Map([["cav-a", "Vehicle 1"]]);
const EMPTY: SuggestFields = { run: "", agent: "", source: "", target: "", score: "", category: "", overlap: "" };

const output = (agent_id: string, source: string): RunOutput => ({ agent_id, source, totals: {}, ap: {}, cooperative: {} });
const run = (run_id: string, sources: string[], categories: string[], outputs: RunOutput[] = []): RunInfo => ({
  run_id,
  run: {
    format: "coperceive-predictions",
    format_version: 1,
    run_id,
    model: "made-up detector",
    created_utc: "2026-01-01T00:00:00Z",
    score_note: "made-up confidence",
    categories,
    sources: Object.fromEntries(sources.map((name) => [name, ""])),
  },
  evaluated: outputs.length > 0,
  config: null,
  outputs,
});
const RUNS = [run("det-v1", ["fused", "single"], ["car", "truck"], [output("gone", "fused"), output("cav-b", "single")]), run("det-v2", ["late"], ["car"])];

const item = (row: number, extra: Partial<Suggestion> = {}): Suggestion => ({
  row,
  category: "car",
  scene_class: true,
  score: 0.83456,
  center: [10, 20.04, -0.01],
  size_lwh: [4, 1.8, 1.5],
  yaw_deg: 90,
  overlap_iou: null,
  near: null,
  other_agent: null,
  overlaps_row: null,
  overlaps_row_iou: null,
  reason: null,
  ...extra,
});
const plan = (suggestions: Suggestion[]): Suggestions => ({
  scene_id: "s",
  patch_id: "p",
  entries: 0,
  run_id: "det-v1",
  model: null,
  agent_id: "cav-b",
  source: "fused",
  for_agent: "cav-a",
  time_us: 100_000,
  min_score: null,
  category: null,
  overlap: 0.5,
  boxes_sha256: "a".repeat(64),
  scene_classes: ["car"],
  notes: [],
  suggestions,
});

test("the form starts from an output the run was evaluated for, with no limit set", () => {
  assert.deepEqual(fitFields(EMPTY, RUNS, ["cav-a", "cav-b"]), {
    ...EMPTY,
    run: "det-v1",
    agent: "cav-b",
    source: "single",
    target: "cav-b",
  });
  assert.deepEqual(fitFields(EMPTY, [], []), EMPTY);
});

test("another run keeps the choices it has and drops the ones it does not", () => {
  const kept = { ...EMPTY, run: "det-v2", agent: "cav-a", source: "fused", target: "cav-b", category: "truck", score: "0.3" };
  assert.deepEqual(fitFields(kept, RUNS, ["cav-a", "cav-b"]), { ...kept, source: "late", category: "" });
});

test("the form starts from the run of the Predictions card and says how to see its boxes", () => {
  assert.equal(fitFields(EMPTY, RUNS, ["cav-b"], "det-v2").run, "det-v2");
  assert.equal(fitFields({ ...EMPTY, run: "det-v1" }, RUNS, ["cav-b"], "det-v2").run, "det-v1");
  assert.equal(fitFields(EMPTY, RUNS, ["cav-b"], "gone").run, "det-v1");
  const evaluated = run("det-v1", ["single"], ["car"], [output("cav-b", "single")]);
  assert.match(lookHint(evaluated, "det-v1"), /^The 3D view draws .* look at each box there before you add it\.$/);
  assert.match(lookHint(evaluated, "det-v2"), /choose it as Run in the Predictions card/);
  // A run without an evaluation is drawn too, and has no status to filter by.
  assert.match(lookHint(run("det-v2", ["late"], ["car"]), "det-v2"), /lets through \(by source and score\): look at each box there before you add it\.$/);
});

test("empty limits are asked as none, and a number out of range is not asked at all", () => {
  const fields = { ...EMPTY, run: "det-v1", agent: "cav-b", source: "fused", target: "cav-a" };
  const base = { run_id: "det-v1", agent_id: "cav-b", source: "fused", time_us: 5, for_agent: "cav-a" };
  assert.deepEqual(askOf(fields, 5), { errors: {}, ask: { ...base, min_score: null, category: null, overlap: null } });
  assert.deepEqual(askOf({ ...fields, score: " -1.5 ", category: "car", overlap: "1" }, 5).ask, {
    ...base,
    min_score: -1.5,
    category: "car",
    overlap: 1,
  });
  for (const overlap of ["0", "-0.1", "1.01", "NaN", "Infinity", "a lot"]) {
    const { ask, errors } = askOf({ ...fields, overlap }, 5);
    assert.equal(ask, null, overlap);
    assert.match(errors.overlap ?? "", /above 0 and at most 1/);
  }
  const { ask, errors } = askOf({ ...fields, score: "high" }, 5);
  assert.equal(ask, null);
  assert.match(errors.score ?? "", /leave it empty to see every score/);
});

test("a box is described by the server's numbers, its class as predicted and what it overlaps", () => {
  assert.equal(suggestionText(item(3)), "Row 3: car, score 0.8346 · at 10.0, 20.0, 0.0 m · 4.0 × 1.8 × 1.5 m · yaw 90.0°");
  const odd = item(4, { category: "lorry", scene_class: false, near: "car with track id 7", overlap_iou: 0.123 });
  assert.equal(
    suggestionText({ ...odd, center: null, size_lwh: null, yaw_deg: null }),
    "Row 4: lorry, score 0.8346 · no box of the prepared scene has this class · overlaps car with track id 7 (BEV IoU 0.12)",
  );
  // The server's reason names the overlap already.
  assert.doesNotMatch(suggestionText({ ...odd, reason: "cav-a already has a box here." }), /overlaps/);
});

test("a box says which label another agent has there, and which better suggestion it overlaps", () => {
  const seen = "cav-c has a car with track id 9 at this place (BEV IoU 0.87)";
  assert.match(suggestionText(item(5, { other_agent: seen })), /yaw 90\.0° · cav-c has a car with track id 9 at this place \(BEV IoU 0\.87\)$/);
  const twin = item(6, { category: "truck", overlaps_row: 5, overlaps_row_iou: 0.912 });
  assert.match(suggestionText(twin), / · overlaps the suggestion of row 5 \(BEV IoU 0\.91\): add only one of them$/);
  // One tick for all never adds two boxes for one object; both can still be ticked by hand.
  const shown = plan([item(5), twin, item(2, { reason: "below the minimum." }), item(8)]);
  assert.deepEqual(bulkRows(shown), [5, 8]);
  assert.deepEqual(acceptedRows(shown, new Map([[6, ""]])), [{ row: 6, track_id: null }]);
});

test("the summary counts what is offered, what is not and what is chosen", () => {
  const shown = plan([item(1), item(2, { reason: "below the minimum." }), item(7)]);
  assert.equal(suggestTitle(shown, NAMES), "Boxes of run det-v1 for Vehicle 1 at 100000 µs");
  assert.equal(
    suggestSummary(shown, NAMES, 0),
    "3 boxes of this output (cav-b, fused): 2 can be added, 1 not, each with the reason. A box counts as labelled already from BEV IoU 0.5. None is chosen. Nothing is written yet.",
  );
  assert.equal(
    suggestSummary({ ...plan([item(1)]), overlap: 0.25 }, NAMES, 1),
    "1 box of this output (cav-b, fused): 1 can be added. A box counts as labelled already from BEV IoU 0.25. Adds 1 box in one step of undo. Nothing is written yet.",
  );
  assert.match(suggestSummary(plan([]), NAMES, 0), /^The run has no box of this output \(cav-b, fused\) at this sample\./);
});

test("only ticked rows that are offered are accepted, with a track id only when one is typed", () => {
  const shown = plan([item(9), item(2, { reason: "below the minimum." }), item(4), item(5)]);
  const chosen = new Map([[4, " 31 "], [2, "8"], [9, "  "]]);
  assert.deepEqual(acceptedRows(shown, chosen), [
    { row: 9, track_id: null },
    { row: 4, track_id: "31" },
  ]);
  assert.deepEqual(acceptedRows(shown, new Map()), []);
});
