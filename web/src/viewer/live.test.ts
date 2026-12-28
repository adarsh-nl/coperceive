// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import { createFrameCache } from "./cache.ts";
import {
  LIVE_SCENE_ID,
  countNotes,
  defaultRecordingName,
  detectionNotes,
  growTimes,
  isLiveSteps,
  livePredictions,
  scenePath,
  stepNotes,
  stepsSkipped,
  summaryPath,
  type LiveCounts,
  type LiveDetections,
} from "./live.ts";
import type { FrameDocument } from "./types.ts";

const POSE = { qw: 1, qx: 0, qy: 0, qz: 0, tx: 0, ty: 0, tz: 0 };

const NO_COUNTS: LiveCounts = {
  time_frames_topic: null,
  late: 0,
  drawn: 0,
  undrawn: 0,
  unplaced: 0,
  waited_for: [],
  skipped: 0,
  gone: 0,
  reading: 0,
};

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
    "The points of the sweep of CAR1 (lidar) are gone: they have left the live buffer, and this page does not hold them.",
  ]);
  assert.deepEqual(stepNotes(null, (id) => id), []);
});

test("counts are said only when there is something to say", () => {
  assert.deepEqual(countNotes(NO_COUNTS), []);
  assert.deepEqual(countNotes({ ...NO_COUNTS, reading: 9 }), []); // there are always a few
  const all = {
    ...NO_COUNTS,
    time_frames_topic: "/car1/points",
    late: 1,
    undrawn: 2,
    unplaced: 14,
    waited_for: ["/rsu1/points"],
    skipped: 3,
    gone: 1234,
    reading: 10,
  };
  const [undrawn, reading, gone, skipped, unplaced, late] = countNotes(all);
  assert.match(reading ?? "", /^The points of 10 steps are still being read/);
  assert.match(gone ?? "", /^The points of 1,234 sweeps left the live buffer before this page read them/);
  assert.match(skipped ?? "", /fell behind: 3 steps left the live timeline before it read them/);
  assert.match(unplaced ?? "", /^14 messages left the live buffer .* while the timeline waited for \/rsu1\/points,/);
  assert.match(late ?? "", /^1 message came with a time/);
  assert.match(undrawn ?? "", /^2 sweeps are on no step: no step is within tolerance_ms/);
});

const DETECTOR: LiveDetections = {
  topic: "/car1/boxes",
  agent_id: "car1",
  source: "single",
  messages: 3,
  boxes: 6,
  drawn: 6,
  undrawn: 0,
  late: 0,
  unplaced: 0,
};

test("each detections topic says what came, what is drawn and what helps with the rest", () => {
  const about = { detector_wait_s: 1, time_frames_topic: "/car1/points" };
  const notes = (row: Partial<LiveDetections>, over = about) =>
    detectionNotes({ ...DETECTOR, ...row }, (id) => id.toUpperCase(), over as typeof about);
  assert.deepEqual(notes({}), ["CAR1, detector single (/car1/boxes): 3 messages with 6 boxes. 6 boxes on the timeline."]);
  assert.deepEqual(notes({ messages: 0, boxes: 0, drawn: 0, source: null }), ["CAR1, ground truth (/car1/boxes): no message yet."]);
  const all = notes({ boxes: 1015, drawn: 1000, undrawn: 2, late: 4, unplaced: 8 });
  assert.equal(
    all[0],
    "CAR1, detector single (/car1/boxes): 3 messages with 1,015 boxes. " +
      "1,000 boxes on the timeline, 1 waits for a step, 4 too late, 2 on no step, 8 lost from the live buffer.",
  );
  assert.match(all[1] ?? "", /waits at most 1 s for a detector\. .* A recording keeps them\.$/);
  assert.match(all[2] ?? "", /no step is within tolerance_ms/);
  assert.match(all[3] ?? "", /another topic held the step back\.$/);
  const unframed = notes({ drawn: 0, undrawn: 6 }, { ...about, time_frames_topic: null as unknown as string });
  assert.match(unframed[1] ?? "", /Set time\.frames in the topic configuration, then start the session again\.$/);
});

test("the boxes of a live step are the frame of a run that is not evaluated", () => {
  const row = {
    ...{ kind: "prediction", agent_id: "car1", source: "single", time_us: 10, category: "car", row: 0, score: 0.75 },
    ...{ track_id: null, visibility: null, status: "unscored", pair_id: null, iou_bev: null, centre_error_m: null, yaw_error_deg: null },
    ...{ cx: 1, cy: 2, cz: 3, length: 4, width: 2, height: 1.5, qw: 1, qx: 0, qy: 0, qz: 0 },
    ...{ status_single: null, status_fused: null, other_kind: null, seen_by_other_gt: null, other_agent_tp: null },
    ...{ center: [1, 2, 3], size_lwh: [4, 2, 1.5], pose: POSE, lines: [0, 0, 0, 1, 0, 0] },
  };
  const frame = { ...step(10), predictions: [row, { ...row, status: "?" }] };
  const shown = livePredictions(frame);
  assert.deepEqual(shown?.rows, [row]);
  assert.deepEqual([shown?.time_us, shown?.display_threshold, shown?.compare], [10, null, null]);
  assert.deepEqual(livePredictions(step(10))?.rows, []);
  assert.equal(livePredictions({ ...frame, scene_id: "run-1" }), null);
  assert.equal(livePredictions(null), null);
});

test("a step says when it does not show all its boxes", () => {
  const agents = [{ agent_id: "car1", pose: POSE }]; // an agent without a pose has a note of its own
  const frame = { ...step(10), agents, unposed_sensors: [], boxes_left_out: 1, gone_boxes: 0 };
  const [note, ...rest] = stepNotes(frame, (id) => id);
  assert.match(note ?? "", /^1 box of this step is not shown: .* highest scores\. A recording keeps every box\.$/);
  assert.deepEqual(rest, []);
  assert.deepEqual(stepNotes({ ...frame, boxes_left_out: 0, gone_boxes: 1200 }, (id) => id), [
    "The 1,200 boxes of this step are gone: the live timeline holds only the newest boxes.",
  ]);
});

test("without time.frames, a session that draws no lidar says so, why, and what to set", () => {
  const [none, ...rest] = countNotes({ ...NO_COUNTS, undrawn: 120 });
  assert.deepEqual(rest, []);
  assert.match(none ?? "", /^No lidar is drawn: 120 sweeps came, and no agent has a pose at exactly the time of its sweep\./);
  assert.match(none ?? "", /Set time\.frames in the topic configuration, then start the session again\.$/);
  const [some] = countNotes({ ...NO_COUNTS, drawn: 40, undrawn: 1 });
  assert.match(some ?? "", /^1 sweep is not drawn: .* Set time\.frames in the topic configuration/);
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
  const counts = { last_step: 1, latest_step: 1, max_steps: 9, time_frames_topic: null, late: 0, drawn: 0, undrawn: 0, unplaced: 0, waited_for: [] };
  const answer = { ...counts, frames: [step(1)], provider: "running", provider_problem: null, ended: false, notes: [], recording, detections: [DETECTOR] };
  assert.equal(isLiveSteps(answer), true);
  assert.equal(isLiveSteps({ ...answer, frames: [{}] }), false);
  assert.equal(isLiveSteps({ ...answer, recording: null }), false);
  assert.equal(isLiveSteps({ ...answer, waited_for: null }), false);
  assert.equal(isLiveSteps({ ...answer, detections: undefined }), false);
  assert.equal(isLiveSteps({ ...answer, time_frames_topic: undefined }), false);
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
