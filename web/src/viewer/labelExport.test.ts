// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import {
  canSend,
  exportProblems,
  fieldsFor,
  formatRows,
  leftOutLine,
  optionNote,
  outcomeLines,
  stageOf,
  stageTitle,
  type LabelExportOutcome,
  type LabelExportRun,
  type LabelExportView,
} from "./labelExport.ts";

const PART = { agent_id: "ego", time_us: 100_000, box: "box added by edit e3", what: "track id", reason: "no ids" };
const OUTCOME: LabelExportOutcome = {
  files: 2,
  files_changed: 1,
  kept: 1,
  changed: 3,
  added: 0,
  deleted: 2,
  left_out: [],
  fields_kept: [],
  fields_emptied: [],
  keyframe_marks_not_written: 0,
  holds_ids: true,
};
const RUN: LabelExportRun = {
  state: "done",
  write: false,
  scene_id: "s",
  patch_id: "p",
  entries: 4,
  raw: "/raw",
  out: "/new",
  params: { split: "val" },
  folder: "/new",
  outcome: OUTCOME,
  problem: null,
};
const FIELDS = { raw: "/raw", out: "/new", params: { split: "val" } };

function view(run: LabelExportRun | null, recorded: string | null = null): LabelExportView {
  return {
    scene_id: "s",
    patch_id: "p",
    entries: 4,
    unavailable: null,
    format: null,
    params: [{ name: "split", recorded }],
    run,
  };
}

test("the fields start from this patch's last run, else from what the scene records", () => {
  assert.deepEqual(fieldsFor(view(null)), { raw: "", out: "", params: { split: "" } });
  assert.deepEqual(fieldsFor(view(null, "train")), { raw: "", out: "", params: { split: "train" } });
  assert.deepEqual(fieldsFor(view(RUN, "train")), FIELDS);
  assert.deepEqual(fieldsFor(view({ ...RUN, patch_id: "other" })), { raw: "", out: "", params: { split: "" } });
});

test("folders must be full paths and no parameter may be empty", () => {
  for (const path of ["/data/raw", "~/raw", "C:\\raw", "d:/raw", "\\\\server\\share"]) {
    assert.ok(canSend(exportProblems({ ...FIELDS, raw: path, out: path })), path);
  }
  for (const path of ["", "  ", "raw", "./raw", "../raw", "C:raw"]) {
    assert.ok(exportProblems({ ...FIELDS, raw: path }).raw, path);
    assert.ok(exportProblems({ ...FIELDS, out: path }).out, path);
  }
  const problems = exportProblems({ ...FIELDS, params: { split: "" } });
  assert.deepEqual(problems.params, { split: "Give the split the scene was prepared with." });
  assert.equal(canSend(problems), false);
});

test("a check or a refusal counts only for the fields and the log it was made for", () => {
  assert.equal(stageOf(view(null), FIELDS, 4).kind, "ask");
  assert.equal(stageOf(view(RUN), FIELDS, 4).kind, "checked");
  assert.equal(stageOf(view(RUN), FIELDS, 5).kind, "ask");
  for (const other of [{ ...FIELDS, raw: "/r" }, { ...FIELDS, out: "/o" }, { ...FIELDS, params: { split: "train" } }]) {
    assert.equal(stageOf(view(RUN), other, 4).kind, "ask");
    assert.equal(stageOf(view({ ...RUN, state: "failed", outcome: null, problem: "no" }), other, 4).kind, "ask");
  }
  assert.equal(stageOf(view({ ...RUN, state: "failed", outcome: null, problem: "no" }), FIELDS, 4).kind, "refused");
});

test("a running one and a finished export stay on screen; another patch's shows only while it runs", () => {
  const other = { ...FIELDS, out: "/other" };
  assert.equal(stageOf(view({ ...RUN, state: "running", outcome: null }), other, 9).kind, "running");
  assert.equal(stageOf(view({ ...RUN, write: true }), other, 9).kind, "written");
  assert.equal(stageOf(view({ ...RUN, scene_id: "t", state: "running", outcome: null }), FIELDS, 4).kind, "other");
  assert.equal(stageOf(view({ ...RUN, scene_id: "t", write: true }), FIELDS, 4).kind, "ask");
});

test("the title says how it went, and how many parts cannot be held", () => {
  assert.equal(stageTitle(stageOf(view(RUN), FIELDS, 4)), "The check passed");
  const one = { ...RUN, outcome: { ...OUTCOME, left_out: [PART] } };
  assert.equal(stageTitle(stageOf(view(one), FIELDS, 4)), "The format cannot hold 1 part of this patch");
  const two = { ...RUN, outcome: { ...OUTCOME, left_out: [PART, PART] } };
  assert.equal(stageTitle(stageOf(view(two), FIELDS, 4)), "The format cannot hold 2 parts of this patch");
  const running = { ...RUN, state: "running" as const, outcome: null };
  assert.equal(stageTitle(stageOf(view(running), FIELDS, 4)), "Checking…");
  assert.equal(stageTitle(stageOf(view({ ...running, write: true }), FIELDS, 4)), "Writing the labels…");
});

test("the outcome is told in full, and only what there is", () => {
  assert.deepEqual(outcomeLines(OUTCOME), ["2 label files, 1 changed.", "1 box as recorded, 3 changed, 0 added, 2 deleted."]);
  const all = outcomeLines({
    ...OUTCOME,
    files: 1,
    fields_kept: ["speed"],
    fields_emptied: ["2d_box", "alpha"],
    holds_ids: false,
    keyframe_marks_not_written: 1,
  });
  assert.equal(all[0], "1 label file, 1 changed.");
  assert.ok(all[2]?.endsWith("may not hold any more: speed."));
  assert.ok(all[3]?.endsWith("set to null: 2d_box, alpha."));
  assert.ok(all[4]?.startsWith("This format has no track ids"));
  assert.equal(all[5], "1 keyframe mark is not in the files: no label format holds them.");
  assert.equal(
    leftOutLine(PART, new Map([["ego", "Vehicle 1"]])),
    "Vehicle 1 at 100000 µs, box added by edit e3: track id: no ids",
  );
});

test("a reason that names the command's options is told in the dialog's words", () => {
  assert.equal(optionNote("/new exists."), null);
  assert.equal(optionNote("Point --raw at the folder."), "Here, --raw is the field Raw dataset folder.");
  const both = optionNote("Point --raw at it, with the same --param values.") ?? "";
  assert.ok(both.includes("Raw dataset folder, and --param is one of the fields"), both);
});

test("what the format holds is shown without the guide's code marks", () => {
  const format = {
    dataset: "griffin",
    files: "`.txt` per frame",
    whose: "each agent's own",
    track_id: "a whole number, required",
    category: "any one word",
    tilt: "yes",
    visibility: "no",
  };
  const rows = formatRows(format);
  assert.equal(rows.length, 6);
  assert.deepEqual(rows[0], ["Label files", ".txt per frame"]);
});
