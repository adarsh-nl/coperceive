// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import {
  addEdit,
  addFieldsFor,
  boxLabel,
  conflictText,
  deleteEdit,
  editKeyOf,
  editsFor,
  fieldText,
  fieldsOf,
  historyLines,
  identicalRow,
  lastEntryId,
  lineWhere,
  listedSummary,
  parseNumber,
  patchIdProblem,
  patchSummary,
  quaternionOf,
  rpyOf,
  selectedIndex,
  stepText,
  unusableReason,
  wrapDegrees,
  type PatchHistory,
} from "./annotationEdit.ts";
import { toPick } from "./inspect.ts";
import type { FrameBox, FrameDocument } from "./types.ts";

// Every number here is made up for the test.
const ROW = "a".repeat(64);
const OTHER = "b".repeat(64);
const DEG = Math.PI / 180;

function pose(roll: number, pitch: number, yaw: number, at: [number, number, number] = [0, 0, 0]) {
  const [qw, qx, qy, qz] = quaternionOf({ roll: roll * DEG, pitch: pitch * DEG, yaw: yaw * DEG });
  return { qw, qx, qy, qz, tx: at[0], ty: at[1], tz: at[2] };
}

function box(extra: Partial<FrameBox> = {}): FrameBox {
  return {
    agent_id: "cav-a",
    lines: [],
    category: "car",
    track_id: "7",
    center: [6.25, -1.8, 0.75],
    size_lwh: [4.5, 1.9, 1.5],
    pose: pose(0, 0, 30, [6.25, -1.8, 0.75]),
    row_digest: ROW,
    added_by: null,
    ...extra,
  };
}

function frame(boxes: FrameBox[]): FrameDocument {
  return {
    scene_id: "s",
    time_us: 100_000,
    agents: [
      { agent_id: "cav-a", pose: pose(0, 0, 90, [10, 2, 0.5]) },
      { agent_id: "rsu", pose: null },
    ],
    boxes,
    frustums: [],
    point_sensors: [],
  };
}

const close = (actual: number, expected: number, tolerance = 1e-9) =>
  assert.ok(Math.abs(actual - expected) <= tolerance, `${actual} is not ${expected}`);

test("an edit names a scene box by its row digest and an added box by the add that made it", () => {
  assert.deepEqual(editKeyOf(box()), { row: ROW });
  assert.deepEqual(editKeyOf(box({ row_digest: null, added_by: "e3" })), { added_by: "e3" });
  assert.equal(editKeyOf(box({ row_digest: "ABC" })), null, "not a sha256");
  assert.equal(editKeyOf(box({ row_digest: undefined })), null, "an older server sends no key");
});

test("two boxes with the same row cannot be named, an added box always can", () => {
  const twin = box({ track_id: null });
  assert.equal(identicalRow(frame([twin, { ...twin }]), twin), true);
  assert.equal(identicalRow(frame([twin, box({ row_digest: OTHER })]), twin), false);
  const added = box({ row_digest: null, added_by: "e1" });
  assert.equal(identicalRow(frame([added, { ...added }]), added), false);
});

test("of two boxes of one agent that share a track id, the one chosen stays selected", () => {
  const first = box({ center: [6, -1.8, 0.75] });
  const second = box({ center: [9, 2.5, 0.75], row_digest: OTHER });
  const doc = frame([first, second]);
  const chosen = toPick(second, 1);
  assert.ok(chosen);
  assert.equal(selectedIndex(doc, chosen, `row:${OTHER}`), 1, "by its key");
  assert.equal(selectedIndex(doc, chosen, null), 1, "by its place, as the 3D view outlines it");
  // The frame drawn again with the boxes in another order: the key still names the second.
  assert.equal(selectedIndex(frame([second, first]), chosen, `row:${OTHER}`), 0);
  // At another sample neither row is there: the box follows its track id.
  const later = frame([box({ row_digest: "c".repeat(64) })]);
  assert.equal(selectedIndex(later, chosen, `row:${OTHER}`), 0);
  assert.equal(selectedIndex(frame([]), chosen, `row:${OTHER}`), null);
  // Its delete names its own row, not the first box's.
  const picked = doc.boxes[selectedIndex(doc, chosen, null) ?? -1];
  assert.ok(picked);
  assert.deepEqual(deleteEdit(picked, 0, "")?.box, { row: OTHER });

  const names = new Map([["cav-a", "Vehicle 1"]]);
  assert.equal(boxLabel(first, names), "car 7 · Vehicle 1 · at 6.0, -1.8 m · row aaaaaaaa");
  assert.equal(boxLabel(second, names), "car 7 · Vehicle 1 · at 9.0, 2.5 m · row bbbbbbbb");
  const twins = [box({ track_id: null }), box({ track_id: null, row_digest: OTHER })];
  assert.notEqual(boxLabel(twins[0] as FrameBox, names), boxLabel(twins[1] as FrameBox, names), "untracked boxes read apart");
  assert.equal(
    boxLabel(box({ track_id: null, row_digest: null, added_by: "e5", category: "cone" }), new Map()),
    "cone (no track id) · cav-a · at 6.3, -1.8 m · added by e5",
  );
});

test("patch ids follow the patch format's rule", () => {
  for (const good of ["review-1", "a", "R2.fix_b", "9".repeat(64)]) assert.equal(patchIdProblem(good), null, good);
  for (const bad of ["", "-lead", ".hidden", "with space", "a/b", "é", "9".repeat(65)]) {
    assert.match(patchIdProblem(bad) ?? "", /1 to 64 letters/, bad);
  }
});

test("roll, pitch and yaw go through Rz(yaw) Ry(pitch) Rx(roll) and back", () => {
  const quarter = quaternionOf({ roll: 0, pitch: 0, yaw: 90 * DEG });
  close(quarter[0], Math.SQRT1_2, 1e-15);
  close(quarter[3], Math.SQRT1_2, 1e-15);
  assert.deepEqual([quarter[1], quarter[2]], [0, 0]);
  for (const [roll, pitch, yaw] of [
    [10, 5, 30],
    [-20, -40, 170],
    [0, 0, -179.5],
    [35, 80, -90],
  ] as const) {
    const back = rpyOf(pose(roll, pitch, yaw));
    close(back.roll / DEG, roll);
    close(back.pitch / DEG, pitch);
    close(back.yaw / DEG, yaw);
    const q = quaternionOf({ roll: roll * DEG, pitch: pitch * DEG, yaw: yaw * DEG });
    close(Math.hypot(...q), 1, 1e-15);
  }
  // Pitch +90 about y turns body x onto world -z: R = Ry(90) only.
  const nose = pose(0, 90, 0);
  close(2 * (nose.qx * nose.qz - nose.qw * nose.qy), -1, 1e-12);
});

test("yaw wraps into (-180, 180], and fields never show -0", () => {
  assert.deepEqual([190, -180, 540, 0, 180, -190, 359.5].map(wrapDegrees), [-170, 180, 180, 0, 180, 170, -0.5]);
  assert.equal(fieldText(-0.0004, 3), "0.000");
  assert.equal(fieldText(-0.002, 3), "-0.002");
  assert.equal(fieldText(6.25, 3), "6.250");
});

test("a number field takes decimal notation only", () => {
  assert.deepEqual(["1.5", " -2 ", ".5", "1e3", "+4.", "-0"].map(parseNumber), [1.5, -2, 0.5, 1000, 4, -0]);
  for (const bad of ["", " ", "0x10", "Infinity", "NaN", "1,5", "1.5 m", "abc", "1e999"]) {
    assert.equal(parseNumber(bad), null, bad);
  }
});

test("the fields show the drawn box: world centre and size to the millimetre, yaw to 0.01 degree", () => {
  assert.deepEqual(fieldsOf(box()), {
    cx: "6.250",
    cy: "-1.800",
    cz: "0.750",
    length: "4.500",
    width: "1.900",
    height: "1.500",
    yaw: "30.00",
    category: "car",
  });
  assert.equal(fieldsOf(box({ pose: null })), null);
  assert.equal(fieldsOf(box({ size_lwh: [1, 2] })), null);
});

test("only changed groups are sent, in order, with the untouched numbers kept exact", () => {
  const shown = box({ center: [6.2504, -1.8, 0.75] });
  const initial = fieldsOf(shown);
  assert.ok(initial);
  assert.deepEqual(editsFor(shown, 100_000, initial, initial, ""), { errors: {}, edits: [] });

  const moved = editsFor(shown, 100_000, initial, { ...initial, cy: "-1.25", category: "van", height: "1.6" }, "on the returns");
  assert.deepEqual(moved.errors, {});
  const base = { agent_id: "cav-a", time_us: 100_000, box: { row: ROW }, note: "on the returns" };
  assert.deepEqual(moved.edits, [
    { ...base, op: "set_center", frame: "world", center: [6.2504, -1.25, 0.75] },
    { ...base, op: "set_size", size_lwh: [4.5, 1.9, 1.6] },
    { ...base, op: "set_class", category: "van" },
  ]);
  const plain = editsFor(shown, 100_000, initial, { ...initial, cx: "7" }, "  ");
  assert.deepEqual(plain.edits, [
    { agent_id: "cav-a", time_us: 100_000, box: { row: ROW }, op: "set_center", frame: "world", center: [7, -1.8, 0.75] },
  ]);
});

test("a new yaw keeps the box's roll and pitch", () => {
  const tilted = box({ pose: pose(10, 5, 30) });
  const initial = fieldsOf(tilted);
  assert.ok(initial);
  const { edits } = editsFor(tilted, 0, initial, { ...initial, yaw: "-135" }, "");
  assert.equal(edits.length, 1);
  const edit = edits[0];
  assert.equal(edit?.op, "set_rotation");
  assert.equal(edit?.frame, "world");
  const [qw, qx, qy, qz] = edit?.rotation ?? [];
  const back = rpyOf({ qw: qw ?? 0, qx: qx ?? 0, qy: qy ?? 0, qz: qz ?? 0 });
  close(back.roll / DEG, 10);
  close(back.pitch / DEG, 5);
  close(back.yaw / DEG, -135);
  close(Math.hypot(qw ?? 0, qx ?? 0, qy ?? 0, qz ?? 0), 1, 1e-15);
  const wrapped = editsFor(tilted, 0, initial, { ...initial, yaw: "225" }, "").edits[0]?.rotation;
  assert.deepEqual(wrapped, edit?.rotation, "225 degrees is -135 degrees");
});

test("values the checker refuses are refused at the field, and nothing is sent", () => {
  const shown = box();
  const initial = fieldsOf(shown);
  assert.ok(initial);
  const refused = editsFor(
    shown,
    0,
    initial,
    { ...initial, cx: "", width: "0", length: "-1", yaw: "north", category: "" },
    "x".repeat(501),
  );
  assert.deepEqual(refused.edits, []);
  assert.deepEqual(Object.keys(refused.errors).sort(), ["category", "cx", "length", "note", "width", "yaw"]);
  assert.match(refused.errors.width ?? "", /above 0, in metres/);
  assert.match(refused.errors.cx ?? "", /in metres/);
  assert.match(refused.errors.note ?? "", /at most 500 characters/);
  const long = editsFor(shown, 0, initial, { ...initial, category: "c".repeat(201) }, "");
  assert.match(long.errors.category ?? "", /at most 200 characters/);
  assert.deepEqual(editsFor(box({ row_digest: null }), 0, initial, { ...initial, cx: "1" }, "").edits, []);
});

test("what the checker accepts is sent: a class of spaces, and limits counted in characters", () => {
  const shown = box();
  const initial = fieldsOf(shown);
  assert.ok(initial);
  const spaces = editsFor(shown, 0, initial, { ...initial, category: " " }, "");
  assert.deepEqual(spaces.errors, {});
  assert.equal(spaces.edits[0]?.category, " ");
  // 200 characters outside the Basic Multilingual Plane are 400 UTF-16 units, and allowed.
  const astral = "\u{1F697}".repeat(200);
  assert.equal(astral.length, 400);
  const wide = editsFor(shown, 0, initial, { ...initial, category: astral }, "\u{1F4DD}".repeat(500));
  assert.deepEqual(wide.errors, {});
  assert.equal(wide.edits[0]?.category, astral);
  assert.equal(wide.edits[0]?.note, "\u{1F4DD}".repeat(500));
  const over = editsFor(shown, 0, initial, { ...initial, category: `${astral}\u{1F697}` }, "");
  assert.match(over.errors.category ?? "", /at most 200 characters/);
  const fields = { ...addFieldsFor(frame([]), null, "cav-a"), category: " ", length: "1", width: "1", height: "1" };
  assert.deepEqual(addEdit({ ...fields, track: astral }, 0, "").errors, {});
  assert.match(addEdit({ ...fields, track: `${astral}x` }, 0, "").errors.track ?? "", /at most 200 characters/);
});

test("a delete names the box and carries the note", () => {
  assert.deepEqual(deleteEdit(box({ row_digest: null, added_by: "e2" }), 5, "duplicate"), {
    op: "delete",
    agent_id: "cav-a",
    time_us: 5,
    box: { added_by: "e2" },
    note: "duplicate",
  });
  assert.equal(deleteEdit(box({ row_digest: null }), 5, ""), null);
});

test("a new box starts as a copy of the selected one without its track id, else at the agent", () => {
  const doc = frame([box()]);
  assert.deepEqual(addFieldsFor(doc, box(), "rsu"), { ...fieldsOf(box()), agent: "cav-a", track: "" });
  assert.deepEqual(addFieldsFor(doc, null, "cav-a"), {
    agent: "cav-a",
    track: "",
    category: "",
    cx: "10.000",
    cy: "2.000",
    cz: "0.500",
    length: "",
    width: "",
    height: "",
    yaw: "90.00",
  });
  const noPose = addFieldsFor(doc, null, "rsu");
  assert.deepEqual([noPose.cx, noPose.yaw], ["", ""]);
});

test("an add is stored in the world frame, level, with a null track id when none is given", () => {
  const fields = { ...addFieldsFor(frame([]), null, "cav-a"), category: "barrier", length: "2", width: "0.5", height: "1", yaw: "180" };
  const { errors, edit } = addEdit(fields, 100_000, "");
  assert.deepEqual(errors, {});
  assert.deepEqual({ ...edit, rotation: undefined }, {
    op: "add",
    agent_id: "cav-a",
    time_us: 100_000,
    frame: "world",
    track_id: null,
    category: "barrier",
    center: [10, 2, 0.5],
    rotation: undefined,
    size_lwh: [2, 0.5, 1],
  });
  const [qw, qx, qy, qz] = edit?.rotation ?? [];
  close(qw ?? 1, 0, 1e-15);
  assert.deepEqual([qx, qy], [0, 0]);
  close(qz ?? 0, 1, 1e-15);
  assert.equal(addEdit({ ...fields, track: "t-9" }, 0, "n").edit?.track_id, "t-9");
  assert.equal(addEdit({ ...fields, track: "t-9" }, 0, "n").edit?.note, "n");

  const missing = addEdit({ ...fields, agent: "", category: "", height: "", yaw: "" }, 0, "");
  assert.equal(missing.edit, null);
  assert.deepEqual(Object.keys(missing.errors).sort(), ["agent", "category", "height", "yaw"]);
});

const HISTORY: PatchHistory = {
  scene_id: "s",
  patch_id: "review-1",
  entries: 5,
  edits_in_effect: 2,
  undone: 1,
  undo_target: "e3",
  redo_target: null,
  history: [
    {
      entry: { id: "e1", entry: "edit", op: "set_center", agent_id: "cav-a", time_us: 0, box: { row: ROW }, frame: "world", center: [6.5, -1.8, 0.75] },
      state: "applied",
      target: null,
    },
    {
      entry: { id: "e2", entry: "edit", op: "delete", agent_id: "cav-a", time_us: 0, box: { track_id: "9" }, note: "a ghost" },
      state: "undone",
      target: null,
    },
    { entry: { id: "u3", entry: "undo" }, state: null, target: "e2" },
    {
      entry: { id: "e3", entry: "edit", op: "add", agent_id: "rsu", time_us: 100000, frame: "world", track_id: null, category: "cone", center: [1, 2, 0], rotation: [1, 0, 0, 0], size_lwh: [0.5, 0.5, 1] },
      state: "applied",
      target: null,
    },
    {
      entry: { id: "e4", entry: "edit", op: "set_rotation", agent_id: "rsu", time_us: 100000, box: { added_by: "e3" }, frame: "body", rotation: [Math.SQRT1_2, 0, 0, Math.SQRT1_2] },
      state: "undone",
      target: null,
    },
  ],
};

test("the history says what each entry did and whether it is in effect, in words", () => {
  const lines = historyLines(HISTORY);
  assert.deepEqual(
    lines.map((line) => [line.id, line.text, line.state, line.agentId, line.timeUs, line.note]),
    [
      ["e1", "Edit e1: moved the box of row aaaaaaaa to (6.500, -1.800, 0.750) m", "applied", "cav-a", 0, null],
      ["e2", "Edit e2: deleted the box with track id 9", "undone", "cav-a", 0, "a ghost"],
      ["u3", "Undo u3 of e2", "", null, null, null],
      ["e3", "Edit e3: added a box of class cone", "applied", "rsu", 100000, null],
      ["e4", "Edit e4: turned the box added by e3 to yaw 90.00°, body frame", "undone", "rsu", 100000, null],
    ],
  );
  assert.equal(lastEntryId(HISTORY), "e4");
  assert.equal(stepText(HISTORY, "undo"), "Undo edit e3: added a box of class cone");
  assert.equal(stepText(HISTORY, "redo"), null);
  assert.equal(patchSummary(HISTORY), "5 entries in the log, 2 edits in effect, 1 undone.");
  assert.equal(
    patchSummary({ ...HISTORY, entries: 1, edits_in_effect: 1, undone: 0 }),
    "1 entry in the log, 1 edit in effect, 0 undone.",
  );
  const listed = { patch_id: "p", problem: null, entries: 1, edits_in_effect: 1, matches_scene: true };
  assert.equal(listedSummary(listed), "1 entry, 1 edit in effect");
  assert.equal(listedSummary({ ...listed, entries: 3, edits_in_effect: 0 }), "3 entries, 0 edits in effect");
});

test("an add and a keyframe read as sentences", () => {
  const lines = historyLines({
    ...HISTORY,
    history: [
      {
        entry: { id: "e1", entry: "edit", op: "add", agent_id: "rsu", time_us: 0, frame: "world", track_id: "t-2", category: "ambulance", center: [1, 2, 0], rotation: [1, 0, 0, 0], size_lwh: [5, 2, 2] },
        state: "applied",
        target: null,
      },
      {
        entry: { id: "e2", entry: "edit", op: "keyframe", agent_id: "rsu", time_us: 0, box: { track_id: "7" } },
        state: "applied",
        target: null,
      },
    ],
  });
  assert.deepEqual(
    lines.map((line) => line.text),
    ["Edit e1: added a box of class ambulance with track id t-2", "Edit e2: marked the box with track id 7 as a keyframe"],
  );
});

test("the edits of one step share a history line, and its undo names all of them", () => {
  const add = (id: string, agent_id: string, time_us: number, extra: Record<string, unknown> = {}) => ({
    entry: { id, entry: "edit", op: "add", agent_id, time_us, category: "car", track_id: "7", ...extra },
    state: "undone" as const,
    target: null,
  });
  const steps: PatchHistory = {
    ...HISTORY,
    entries: 8,
    undo_target: "e4",
    redo_target: "e6",
    history: [
      { ...add("e1", "cav-b", 0, { group: "e1", note: "copied" }), state: "applied" },
      { ...add("e2", "rsu", 0, { group: "e1" }), state: "applied" },
      { entry: { id: "e3", entry: "edit", op: "clear_keyframe", agent_id: "cav-a", time_us: 0, box: { track_id: "7" } }, state: "applied", target: null },
      { ...add("e4", "cav-a", 5, { group: "e4" }), state: "applied" },
      add("e6", "cav-a", 100_000, { group: "e6" }),
      add("e7", "cav-a", 200_000, { group: "e6" }),
      add("e8", "cav-a", 300_000, { group: "e6" }),
      { entry: { id: "u9", entry: "undo" }, state: null, target: "e6" },
    ],
  };
  const names = new Map([["cav-a", "Vehicle 1"]]);
  const lines = historyLines(steps);
  assert.deepEqual(
    lines.map((line) => [line.text, line.state, lineWhere(line, names), line.note]),
    [
      ["Edits e1 to e2, one step: added 2 boxes of class car with track id 7", "applied", "cav-b, rsu at 0 µs", "copied"],
      ["Edit e3: removed the keyframe mark of the box with track id 7", "applied", "Vehicle 1 at 0 µs", null],
      ["Edit e4: added a box of class car with track id 7", "applied", "Vehicle 1 at 5 µs", null],
      ["Edits e6 to e8, one step: added 3 boxes of class car with track id 7", "undone", "Vehicle 1 at 100000 to 300000 µs", null],
      ["Undo u9 of e6 to e8", "", null, null],
    ],
  );
  assert.equal(stepText(steps, "redo"), "Redo edits e6 to e8, one step: added 3 boxes of class car with track id 7");
  assert.equal(stepText(steps, "undo"), "Undo edit e4: added a box of class car with track id 7");
  // A step someone wrote by hand may hold different changes.
  const mixed = { ...steps, history: [steps.history[0], { ...add("e2", "rsu", 0, { group: "e1", op: "delete" }) }] } as PatchHistory;
  assert.equal(historyLines(mixed)[0]?.text, "Edits e1 to e2, one step: 2 changes");
});

test("a box accepted from a run names the run in its line, and a step names it once", () => {
  const add = (id: string, category: string, run_id: string, group?: string) => ({
    entry: {
      id,
      entry: "edit",
      op: "add",
      agent_id: "cav-a",
      time_us: 0,
      category,
      track_id: null,
      prediction: { run_id, model: null, agent_id: "cav-a", source: "fused", boxes_sha256: "a".repeat(64), row: 1, score: 0.83456 },
      ...(group ? { group } : {}),
    },
    state: "applied" as const,
    target: null,
  });
  const text = (history: PatchHistory["history"]) => historyLines({ ...HISTORY, history }).map((line) => line.text);
  assert.deepEqual(text([add("e1", "car", "det-v1")]), ["Edit e1: added a box of class car from run det-v1 (score 0.8346)"]);
  const mixed = [add("e1", "car", "det-v1", "e1"), add("e2", "van", "det-v1", "e1")];
  assert.deepEqual(text(mixed), ["Edits e1 to e2, one step: added 2 boxes from run det-v1"]);
  const alike = [add("e1", "car", "det-v1", "e1"), add("e2", "car", "det-v2", "e1")];
  assert.deepEqual(text(alike), ["Edits e1 to e2, one step: added 2 boxes of class car"]);
});

test("a review reads as what it marked, and undo names it", () => {
  const review = (id: string, reviewed: boolean) => ({
    entry: { id, entry: "review", reviewed, kind: "geometry", time_us: 0, agent_a: "cav-a", agent_b: "rsu", boxes: [{ row: ROW }, { added_by: "e3" }], note: "late" },
    state: "applied" as const,
    target: null,
  });
  const undo = { entry: { id: "u3", entry: "undo" }, state: null, target: "m2" };
  const history: PatchHistory = { ...HISTORY, undo_target: "m1", history: [review("m1", true), review("m2", false), undo] };
  const what = `the geometry entry of the box of row ${ROW.slice(0, 8)} and the box added by e3`;
  assert.deepEqual(
    historyLines(history).map((line) => line.text),
    [`Review m1: marked ${what} as reviewed`, `Review m2: took back the mark of ${what}`, "Undo u3 of m2"],
  );
  assert.deepEqual([historyLines(history)[0]?.agentId, historyLines(history)[0]?.timeUs, historyLines(history)[0]?.note], ["cav-a", 0, "late"]);
  assert.equal(stepText(history, "undo"), `Undo review m1: marked ${what} as reviewed`);
});

test("a 409 keeps the server's reason and says what the viewer did", () => {
  const reason = "patch review-1 changed after it was read. Nothing was written.";
  const text = conflictText(reason);
  assert.ok(text.startsWith(`${reason} `));
  assert.match(text, /The viewer read the patch again: the history below is the file as it is now/);
  assert.match(text, /make the change again/);
  // Reading it again failed too: the history is not called current, and the way out is said.
  const failed = conflictText(reason, "The app's server did not answer.");
  assert.ok(failed.startsWith(`${reason} `));
  assert.doesNotMatch(failed, /the file as it is now/);
  assert.match(failed, /could not read the patch again \(The app's server did not answer\.\)/);
  assert.match(failed, /may be out of date: close the patch and open it again/);
});

test("a listed patch that cannot be opened says why", () => {
  const entry = { patch_id: "p", problem: null, entries: 2, edits_in_effect: 1, matches_scene: true };
  assert.equal(unusableReason(entry), null);
  assert.match(unusableReason({ ...entry, matches_scene: false }) ?? "", /no longer applies/);
  assert.equal(unusableReason({ ...entry, problem: "p.json is a link", matches_scene: null }), "p.json is a link");
});
