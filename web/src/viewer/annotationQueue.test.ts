// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import {
  boxKeyText,
  isGone,
  itemKey,
  itemText,
  markNoteProblem,
  nextUnreviewed,
  progressText,
  queueLine,
  reviewMark,
  stateText,
  type PatchQueue,
  type QueueItem,
} from "./annotationQueue.ts";

// Every number here is made up for the test.
const ROW = "a".repeat(64);
const name = (id: string) => (id === "a" ? "Vehicle 1" : "Vehicle 2");
const presence = (time_us: number, state: QueueItem["state"] = "open"): QueueItem => ({
  state,
  stale_because: [],
  replaced_by: [],
  sample_score: 0,
  record: {
    kind: "presence",
    time_us,
    agent_a: "a",
    agent_b: "b",
    score: 0,
    row_a: 1,
    track_id_a: "8",
    category_a: "car",
    center_a: [30, 0, 0.8],
    listed_adjacent: "both",
    adjacent_time_us: [null, 100_000],
    visibility_a: null,
  },
  count: 1,
  pair_gate_m: null,
  boxes: [{ row: ROW }],
  boxes_sha256: "b".repeat(64),
  record_sha256: "c".repeat(64),
  mark: null,
  note: null,
});
const timing: QueueItem = {
  ...presence(0),
  sample_score: 1,
  record: { kind: "timing", time_us: 250_000, agent_a: "b", agent_b: "a", score: 1, other_time_us: 200_000, gap_ms: 50, agent_b_has_pose: false },
  boxes: [],
};

test("an entry reads as its place, time, score, kind, agents, object and state", () => {
  assert.equal(queueLine(presence(0), 4, name), "5. 0 µs · score 0 · Only one agent · Vehicle 1, Vehicle 2 · car 8 · open");
  assert.equal(queueLine(timing, 0, name), "1. 250000 µs · score 1 · Label time · Vehicle 2, Vehicle 1 · open");
  assert.match(itemText(presence(0), name), /^Vehicle 1 has car 8; Vehicle 2 has no box for it here\./);
});

test("the state says what a mark holds for and why it stopped", () => {
  assert.equal(stateText(presence(0), []), "Not reviewed.");
  assert.equal(stateText({ ...presence(0, "reviewed"), mark: "m3", note: "hidden" }, []), "Reviewed (m3). Note: “hidden”");
  assert.equal(
    stateText({ ...presence(0, "stale"), mark: "m3", stale_because: ["boxes", "thresholds"] }, []),
    "Reviewed before (m3), but a box of it changed, and it was made under other thresholds, so it is back.",
  );
  // An edit at the next sample can be the cause, so more than the poses is named.
  assert.match(stateText({ ...presence(0, "stale"), mark: "m3", stale_because: ["record"] }, []), /the other agent's boxes next to this sample/);
  assert.match(stateText(presence(0, "resolved"), []), /^Resolved: /);
  const progress = { entries: 40, reviewed: 12, stale: 1, resolved: 1, replaced: 0, unused_marks: 0 };
  assert.equal(progressText({ progress } as PatchQueue), "12 of 40 reviewed, 1 back after a change, 1 entry resolved by this patch.");
  const more = { ...progress, stale: 0, resolved: 0, replaced: 2, unused_marks: 1 };
  assert.equal(
    progressText({ progress: more } as PatchQueue),
    "12 of 40 reviewed, 0 entries resolved by this patch, 2 replaced by another. 1 mark is for an entry that is gone.",
  );
});

test("a replaced entry points to the entries that took its place, and is not called resolved", () => {
  const key = (time_us: number) => ({ kind: "presence" as const, time_us, agent_a: "a", agent_b: "b", boxes: [{ row: ROW }] });
  const gone: QueueItem = { ...timing, state: "replaced", replaced_by: [key(1), key(9)] };
  const items = [presence(0), presence(1), gone];
  assert.equal(
    stateText(gone, items),
    "Replaced, not resolved: with this patch the agents disagree here in another way: “Only one agent” (entry 2), “Only one agent” (not in this list).",
  );
  assert.match(stateText({ ...gone, replaced_by: [1, 2, 3, 4, 5].map(key) }, items), / and 2 more\.$/);
  assert.deepEqual(items.map(isGone), [false, false, true]);
  assert.equal(isGone(presence(0, "resolved")), true);
});

test("two boxes with the same values are one entry, and the next one follows it", () => {
  const twins: QueueItem = { ...presence(0), record: { ...presence(0).record, track_id_a: null } as QueueItem["record"], count: 2 };
  assert.equal(queueLine(twins, 0, name), "1. 0 µs · score 0 · Only one agent · Vehicle 1, Vehicle 2 · car (2 identical) · open");
  assert.match(itemText(twins, name), /Found 2 times: boxes here have exactly the same values/);
  assert.doesNotMatch(itemText(presence(0), name), /Found/);
  assert.equal(nextUnreviewed([twins, presence(1)], { key: itemKey(twins), at: 0 }, 1), 1);
});

test("next and previous skip the reviewed, go around the end and stop at the last one", () => {
  const items = [presence(0), presence(1, "reviewed"), presence(2, "stale"), presence(3)];
  const at = (index: number) => ({ key: itemKey(items[index] as QueueItem), at: index });
  assert.equal(nextUnreviewed(items, null, 1), 0);
  assert.equal(nextUnreviewed(items, null, -1), 3);
  assert.equal(nextUnreviewed(items, at(0), 1), 2);
  assert.equal(nextUnreviewed(items, at(3), 1), 0);
  assert.equal(nextUnreviewed(items, at(0), -1), 3);
  // The entry at place 2 was resolved or filtered out: the one now at its place comes next.
  assert.equal(nextUnreviewed(items, { key: "gone", at: 2 }, 1), 2);
  assert.equal(nextUnreviewed(items, { key: "gone", at: 2 }, -1), 0);
  assert.equal(nextUnreviewed([presence(0)], at(0), 1), null, "the one it is at is the last");
  assert.equal(nextUnreviewed([presence(1, "reviewed")], null, 1), null);
  assert.equal(nextUnreviewed([], null, 1), null);
});

test("a mark sends the entry as it was shown", () => {
  const shown = { kind: "presence", time_us: 0, agent_a: "a", agent_b: "b", boxes: [{ row: ROW }] };
  const digests = { boxes_sha256: "b".repeat(64), record_sha256: "c".repeat(64) };
  assert.deepEqual(reviewMark(presence(0), true, " "), { reviewed: true, ...shown, ...digests });
  assert.deepEqual(reviewMark(presence(0), false, "again"), { reviewed: false, ...shown, ...digests, note: "again" });
  assert.equal(boxKeyText({ row: ROW }), `row:${ROW}`);
  assert.equal(boxKeyText({ added_by: "e4" }), "added_by:e4");
  assert.equal(markNoteProblem("x".repeat(500)), null);
  assert.match(markNoteProblem("x".repeat(501)) ?? "", /at most 500 characters/);
});
