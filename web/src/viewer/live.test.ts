// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import { createFrameCache } from "./cache.ts";
import {
  LIVE_SCENE_ID,
  countNotes,
  defaultRecordingName,
  growTimes,
  isLiveSteps,
  scenePath,
  stepNotes,
  stepsSkipped,
  summaryPath,
} from "./live.ts";
import type { FrameDocument } from "./types.ts";

const POSE = { qw: 1, qx: 0, qy: 0, qz: 0, tx: 0, ty: 0, tz: 0 };

function step(timeUs: number): FrameDocument {
  return {
    scene_id: LIVE_SCENE_ID,
    time_us: timeUs,
    agents: [
      { agent_id: "car1", pose: POSE },
      { agent_id: "car2", pose: null },
    ],
    boxes: [],
    frustums: [],
    point_sensors: [{ agent_id: "car1", sensor_id: "lidar", count: 2 }],
    unposed_sensors: [{ agent_id: "car2", sensor_id: "lidar" }],
    gone_sensors: [],
  };
}

test("a playhead on the newest step follows the timeline as it grows", () => {
  assert.deepEqual(growTimes([], [10, 20], 0, 100), { times: [10, 20], index: 1 });
  assert.deepEqual(growTimes([10, 20], [30], 1, 100), { times: [10, 20, 30], index: 2 });
  assert.deepEqual(growTimes([10, 20], [], 1, 100), { times: [10, 20], index: 1 });
});

test("a playhead on an earlier step stays on it, also when old steps leave", () => {
  assert.deepEqual(growTimes([10, 20, 30], [40], 1, 100), { times: [10, 20, 30, 40], index: 1 });
  assert.deepEqual(growTimes([10, 20, 30], [40], 1, 3), { times: [20, 30, 40], index: 0 });
  assert.deepEqual(growTimes([10, 20, 30], [40, 50], 0, 3), { times: [30, 40, 50], index: 0 });
});

test("a step that is already on the timeline is not added twice", () => {
  assert.deepEqual(growTimes([10, 20], [10, 20, 30], 0, 100).times, [10, 20, 30]);
});

test("the live scene is read from the live routes, every other scene from its own", () => {
  assert.equal(scenePath(LIVE_SCENE_ID), "/api/live");
  assert.equal(summaryPath(LIVE_SCENE_ID), "/api/live/scene");
  assert.equal(scenePath("live run"), "/api/scenes/live%20run");
  assert.equal(summaryPath("live run"), "/api/scenes/live%20run");
});

test("a missing pose and a sweep that has left are said in words", () => {
  const frame = step(10);
  frame.gone_sensors = [{ agent_id: "car1", sensor_id: "lidar" }];
  assert.deepEqual(stepNotes(frame, (id) => id.toUpperCase()), [
    "CAR2 has no pose at this step, so its sweep (lidar) is not drawn.",
    "The sweep of CAR1 (lidar) has left the live buffer: its points are gone.",
  ]);
  assert.deepEqual(stepNotes(null, (id) => id), []);
});

test("counts are said only when there is something to say", () => {
  const none = { missed: 0, late: 0, undrawn: 0, unplaced: 0, waited_for: [], skipped: 0 };
  assert.deepEqual(countNotes(none), []);
  const all = { missed: 1234, late: 1, undrawn: 2, unplaced: 14, waited_for: ["/rsu1/points"], skipped: 3 };
  const [missed, skipped, unplaced, late, undrawn] = countNotes(all);
  assert.match(missed ?? "", /fell behind: it missed 1,234 messages/);
  assert.match(skipped ?? "", /fell behind: 3 steps left the live timeline before it read them/);
  assert.match(unplaced ?? "", /^14 messages left the live buffer .* while the timeline waited for \/rsu1\/points,/);
  assert.match(late ?? "", /^1 message came with a time/);
  assert.match(undrawn ?? "", /^2 sweeps are on no step/);
});

test("steps that left before the page read them are the gap in the step numbers", () => {
  assert.equal(stepsSkipped(5, { last_step: 7, frames: [step(1), step(2)] }), 0);
  assert.equal(stepsSkipped(5, { last_step: 5, frames: [] }), 0);
  assert.equal(stepsSkipped(5, { last_step: 210, frames: [step(1), step(2)] }), 203);
});

test("a recording's default name is a scene name", () => {
  assert.equal(defaultRecordingName(new Date(2026, 0, 2, 3, 4, 5)), "live-20260102-030405");
});

test("an answer with a broken frame is refused", () => {
  const recording = { state: "idle", scene_id: null, messages: 0, held_bytes: 0, problem: null, summary: null };
  const counts = { last_step: 1, latest_step: 1, max_steps: 9, missed: 0, late: 0, undrawn: 0, unplaced: 0, waited_for: [] };
  const answer = { ...counts, frames: [step(1)], provider: "running", provider_problem: null, ended: false, notes: [], recording };
  assert.equal(isLiveSteps(answer), true);
  assert.equal(isLiveSteps({ ...answer, frames: [{}] }), false);
  assert.equal(isLiveSteps({ ...answer, recording: null }), false);
  assert.equal(isLiveSteps({ ...answer, waited_for: null }), false);
});

test("a live sweep that has left the buffer is an empty sweep, and its step says so", async () => {
  const scope = globalThis as unknown as { document?: { baseURI: string }; fetch?: typeof fetch };
  scope.document = { baseURI: "http://127.0.0.1:8000/" };
  const asked: string[] = [];
  scope.fetch = ((input: RequestInfo | URL) => {
    asked.push(String(input));
    return Promise.resolve(new Response(JSON.stringify({ detail: "left" }), { status: 410 }));
  }) as typeof fetch;
  const recorded: number[] = [];
  const cache = createFrameCache(undefined, (frame) => recorded.push(frame.time_us));
  const frame = step(10);
  cache.putFrame(frame);
  assert.deepEqual(recorded, [10]);
  assert.equal(await cache.loadFrame(LIVE_SCENE_ID, 10, ""), frame); // no request
  const points = await cache.loadPoints(LIVE_SCENE_ID, 10, "car1", "lidar", "");
  assert.equal(points.byteLength, 0);
  assert.deepEqual(asked, ["http://127.0.0.1:8000/api/live/points?time_us=10&agent_id=car1&sensor_id=lidar"]);
  assert.deepEqual(frame.point_sensors, []);
  assert.deepEqual(frame.gone_sensors, [{ agent_id: "car1", sensor_id: "lidar" }]);
});
