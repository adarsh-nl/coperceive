// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import {
  chosenPlaces,
  copyTitle,
  fillTitle,
  isDrawn,
  isKeyframe,
  keyframePairs,
  likelyPair,
  markEdit,
  pairLabel,
  planSummary,
  type PatchPlan,
} from "./annotationPropagate.ts";
import type { FrameBox, FrameDocument, PatchKeyframe } from "./types.ts";

// Every number here is made up for the test.
const ROW = "a".repeat(64);
const NAMES = new Map([["cav-a", "Vehicle 1"]]);

const mark = (agent_id: string, track_id: string, time_us: number, row = ROW): PatchKeyframe => ({
  agent_id,
  track_id,
  time_us,
  box: { row },
});
const box = (extra: Partial<FrameBox> = {}): FrameBox => ({
  agent_id: "cav-a",
  lines: [],
  category: "car",
  track_id: "7",
  row_digest: ROW,
  added_by: null,
  ...extra,
});
const frame = (time_us: number, keyframes: PatchKeyframe[]): FrameDocument => ({
  scene_id: "s",
  time_us,
  agents: [],
  boxes: [],
  frustums: [],
  point_sensors: [],
  patch: { patch_id: "p", entries: 2, keyframes },
});

const MARKS = [mark("cav-a", "7", 900_000), mark("cav-a", "7", 0), mark("cav-b", "7", 0), mark("cav-a", "7", 400_000), mark("cav-a", "8", 0)];
const FIRST = { agent_id: "cav-a", track_id: "7", start_us: 0, end_us: 400_000 };
const SECOND = { agent_id: "cav-a", track_id: "7", start_us: 400_000, end_us: 900_000 };

test("a pair is two neighbouring keyframes of one agent's track", () => {
  assert.deepEqual(keyframePairs(MARKS), [FIRST, SECOND]);
  assert.deepEqual(keyframePairs([]), []);
  assert.deepEqual(keyframePairs([mark("cav-a", "7", 0), mark("cav-b", "7", 5), mark("cav-a", "8", 5)]), []);
  const twin = mark("cav-a", "7", 0, "b".repeat(64));
  assert.deepEqual(keyframePairs([twin, ...MARKS]), [FIRST, SECOND], "two marked boxes of one sample are no pair");
  assert.deepEqual(keyframePairs([twin, mark("cav-a", "7", 0)]), []);
  assert.equal(pairLabel(FIRST, NAMES), "Track 7 · Vehicle 1 · 0 to 400000 µs (0.400 s apart)");
  assert.equal(fillTitle(FIRST, NAMES), "Fill track 7 of Vehicle 1 from 0 to 400000 µs (0.400 s apart)");
});

test("the pair offered first is around the sample, of the selected track where it can be", () => {
  const other = { agent_id: "cav-b", track_id: "9", start_us: 0, end_us: 1_000_000 };
  const pairs = [other, FIRST, SECOND];
  assert.equal(likelyPair(pairs, box(), 500_000), 2);
  assert.equal(likelyPair(pairs, box(), 2_000_000), 1, "its own track, though the sample is outside");
  assert.equal(likelyPair(pairs, null, 100_000), 0);
  assert.equal(likelyPair(pairs, box({ agent_id: "rsu" }), 5_000_000), 0);
});

test("a box is marked with its own key, and a marked one loses its mark", () => {
  const added = { ...mark("cav-a", "7", 400_000), box: { added_by: "e3" } };
  const shown = frame(400_000, [mark("cav-a", "7", 400_000), added]);
  const other = box({ row_digest: "b".repeat(64) });
  assert.equal(isKeyframe(shown, box()), true);
  assert.equal(isKeyframe(shown, other), false, "a second box of the sample with the same track id");
  assert.equal(isKeyframe(shown, box({ row_digest: null, added_by: "e3" })), true);
  assert.equal(isKeyframe(shown, box({ row_digest: null, added_by: "e4" })), false);
  assert.equal(isKeyframe({ ...shown, patch: undefined }, box()), false);
  const base = { agent_id: "cav-a", time_us: 400_000, box: { row: ROW } };
  assert.deepEqual(markEdit(shown, box(), "both ends"), { ...base, op: "clear_keyframe", note: "both ends" });
  assert.deepEqual(markEdit(shown, other, " "), { ...base, box: { row: "b".repeat(64) }, op: "keyframe" });
  assert.equal(markEdit(shown, box({ track_id: null }), ""), null, "a keyframe needs a track id");
});

test("a frame counts as drawn once it holds every entry of the open patch that was read", () => {
  const shown = frame(0, []);
  assert.equal(isDrawn(shown, { patch_id: "p", entries: 2 }), true);
  assert.equal(isDrawn(shown, { patch_id: "p", entries: 3 }), false, "just after an append");
  assert.equal(isDrawn(shown, { patch_id: "q", entries: 2 }), false, "another patch");
  assert.equal(isDrawn({ ...shown, patch: undefined }, { patch_id: "p", entries: 0 }), false, "the scene's own frame");
  assert.equal(isDrawn(null, { patch_id: "p", entries: 0 }), false);
  assert.equal(isDrawn(shown, { patch_id: "p", entries: 1 }), true, "someone else appended: the server says so");
});

test("the plan says how many boxes, of what, and how many places get none", () => {
  const place = (agent_id: string, reason: string | null) => ({ agent_id, time_us: 0, reason });
  const plan: PatchPlan = {
    scene_id: "s",
    patch_id: "p",
    entries: 2,
    action: "copy",
    category: "car",
    track_id: "7",
    note: null,
    places: [place("cav-b", null), place("rsu", "no pose"), place("cav-c", null)],
  };
  assert.deepEqual(chosenPlaces(plan, new Set()).map((item) => item.agent_id), ["cav-b", "cav-c"]);
  assert.deepEqual(chosenPlaces(plan, new Set(["cav-b", "rsu"])).map((item) => item.agent_id), ["cav-c"]);
  assert.equal(
    planSummary(plan, 2),
    "Adds 2 boxes of class car with track id 7, in one step of undo. 1 place gets none, for the reason given. Nothing is written yet.",
  );
  assert.equal(
    planSummary({ ...plan, track_id: null, places: [place("cav-b", null)] }, 1),
    "Adds 1 box of class car without a track id, in one step of undo. An agent that already has this object under " +
      "another id gets a second box: check the 3D view. Nothing is written yet.",
  );
  assert.doesNotMatch(planSummary({ ...plan, track_id: null }, 0), /second box/, "no box is added");
  assert.match(planSummary({ ...plan, places: [place("a", "x"), place("b", "y")] }, 0), /^Adds no box\. 2 places get none/);
  const source = { agent_id: "cav-a", time_us: 0, box: { row: ROW } };
  assert.equal(copyTitle(source, box(), NAMES), "Copy car 7 of Vehicle 1 at 0 µs to the other agents");
  assert.equal(copyTitle(source, box({ track_id: null }), new Map()), "Copy car of cav-a at 0 µs to the other agents");
});
