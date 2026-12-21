// SPDX-License-Identifier: Apache-2.0
/**
 * Chase never shows another view's camera.
 *
 * When the chased agent has no pose at a sample, chase follows that agent's
 * last known pose (an earlier sample, else the nearest later one), or, with no
 * pose known, a level view from behind the scene centre. Before, chase had no
 * goal there and kept the previous view's camera: after bird's-eye, 48 m
 * straight down. Synthetic poses only; the camera is a real
 * THREE.PerspectiveCamera driven the way the render loop drives it.
 */
import assert from "node:assert/strict";
import test from "node:test";
import * as THREE from "three";
import { formatClock } from "./playback.ts";
import type { FrameDocument, Pose } from "./types.ts";
import { applyGoal, approachGoal, birdGoal, chaseGoal, type CameraGoal } from "./viewpoints.ts";
import { PoseLog, chaseTarget, chasedAgent, goalFor, holdNote } from "./viewGoals.ts";

const DEG = Math.PI / 180;
const CHASE_PITCH_DEG = Math.atan2(4, 20) / DEG;

/** A level pose at (x, y, z) with the given yaw. */
function pose(x: number, y: number, z: number, yawDeg = 0): Pose {
  const half = (yawDeg * DEG) / 2;
  return { qw: Math.cos(half), qx: 0, qy: 0, qz: Math.sin(half), tx: x, ty: y, tz: z };
}

function frame(sceneId: string, timeUs: number, agents: Record<string, Pose | null>): FrameDocument {
  return {
    scene_id: sceneId,
    time_us: timeUs,
    agents: Object.entries(agents).map(([agent_id, p]) => ({ agent_id, pose: p })),
    boxes: [],
    frustums: [],
    point_sensors: [],
  };
}

const TYPES = new Map([
  ["1", "vehicle"],
  ["2", "vehicle"],
  ["9", "uav"],
]);
const LABELS = new Map([
  ["1", "Vehicle 1"],
  ["2", "Vehicle 2"],
  ["9", "Drone 1"],
]);
const HOME: CameraGoal = {
  position: new THREE.Vector3(60, -60, 45),
  target: new THREE.Vector3(5, 6, 7),
  up: new THREE.Vector3(0, 0, 1),
  fov: 55,
  near: 0.1,
  far: 5000,
};

function assertSameGoal(actual: CameraGoal | null, expected: CameraGoal, message?: string): void {
  assert.ok(actual, message ?? "a goal");
  assert.deepEqual(actual.position.toArray(), expected.position.toArray(), message);
  assert.deepEqual(actual.target.toArray(), expected.target.toArray(), message);
  assert.deepEqual(actual.up.toArray(), expected.up.toArray(), message);
}

/** Degrees the camera looks below the horizontal. */
function lookDownDeg(position: THREE.Vector3, target: THREE.Vector3): number {
  const d = target.clone().sub(position);
  return Math.atan2(-d.z, Math.hypot(d.x, d.y)) / DEG;
}

function newCamera(): { camera: THREE.PerspectiveCamera; target: THREE.Vector3 } {
  return { camera: new THREE.PerspectiveCamera(55, 1.5, 0.1, 5000), target: new THREE.Vector3() };
}

test("bird's-eye, then chase on a sample without the vehicle's pose: the chase camera from its last pose", () => {
  const log = new PoseLog();
  const seen = frame("scene-a", 0, { "1": pose(10, 20, 1, 30), "2": pose(40, 20, 1) });
  const missing = frame("scene-a", 100_000, { "1": null, "2": pose(41, 20, 1) });
  log.record(seen);
  log.record(missing);

  const { camera, target } = newCamera();
  const bird = goalFor("bird", seen, TYPES, "", HOME, log);
  assert.ok(bird);
  applyGoal(camera, target, bird);
  assert.ok(lookDownDeg(camera.position, target) > 89, "bird's-eye looks straight down");

  const chase = goalFor("chase", missing, TYPES, "", HOME, log);
  assertSameGoal(chase, chaseGoal(pose(10, 20, 1, 30)), "chase follows vehicle 1's pose from t = 0");
  // The render loop eases towards the goal every frame; it must arrive at chase, not stay at bird's-eye.
  let arrived = false;
  for (let step = 0; step < 400 && !arrived; step += 1) {
    arrived = approachGoal(camera, target, chase as CameraGoal, 0.05);
  }
  assert.ok(arrived, "the camera reaches the chase goal");
  // approachGoal's own arrival test: within 0.08 m of the goal's position and target.
  assert.ok(camera.position.distanceTo((chase as CameraGoal).position) < 0.08);
  assert.ok(Math.abs(lookDownDeg(camera.position, target) - CHASE_PITCH_DEG) < 0.5);
  assert.ok(camera.position.distanceTo(bird.position) > 40, "not the bird's-eye camera");

  assert.equal(
    holdNote("chase", missing, TYPES, "", log, LABELS),
    " No pose for Vehicle 1 at this sample, so chase is holding its pose from 0.0 s.",
  );
});

test("the hold note gives the held pose's time in seconds, as the timeline does", () => {
  const log = new PoseLog();
  log.record(frame("s", 3_500_000, { "1": pose(1, 0, 0) }));
  const later = frame("s", 3_600_000, { "1": null });
  log.record(later);
  assert.equal(
    holdNote("chase", later, TYPES, "", log, LABELS),
    " No pose for Vehicle 1 at this sample, so chase is holding its pose from 3.5 s.",
  );
  assert.equal(formatClock(3_500_000), "3.5 s", "the timeline's own format");
  // A later pose held for an earlier sample is named by its own time, not the sample's.
  const only = new PoseLog();
  only.record(frame("s", 12_300_000, { "1": pose(5, 0, 0) }));
  assert.equal(
    holdNote("chase", frame("s", 100_000, { "1": null }), TYPES, "", only, LABELS),
    " No pose for Vehicle 1 at this sample, so chase is holding its pose from 12.3 s.",
  );
});

test("a live pose gives the live chase goal and no note", () => {
  const log = new PoseLog();
  const here = frame("scene-a", 0, { "1": pose(1, 2, 3, 45) });
  log.record(here);
  const target = chaseTarget(here, TYPES, log, HOME);
  assert.equal(target.kind, "live");
  assertSameGoal(target.goal, chaseGoal(pose(1, 2, 3, 45)));
  assert.equal(holdNote("chase", here, TYPES, "", log, LABELS), "");
});

test("the held pose is the latest earlier one, else the earliest later one", () => {
  const log = new PoseLog();
  log.record(frame("s", 0, { "1": pose(0, 0, 0) }));
  log.record(frame("s", 200_000, { "1": pose(2, 0, 0) }));
  log.record(frame("s", 400_000, { "1": pose(4, 0, 0) }));
  const at = (time: number) => chaseTarget(frame("s", time, { "1": null }), TYPES, log, HOME);
  const between = at(300_000);
  assert.equal(between.kind, "held");
  assert.equal(between.kind === "held" && between.heldTimeUs, 200_000);
  assertSameGoal(between.goal, chaseGoal(pose(2, 0, 0)));

  const only = new PoseLog();
  only.record(frame("s", 500_000, { "1": pose(5, 0, 0) }));
  const early = chaseTarget(frame("s", 100_000, { "1": null }), TYPES, only, HOME);
  assert.equal(early.kind === "held" && early.heldTimeUs, 500_000, "nearest later pose when none is earlier");
  assertSameGoal(early.goal, chaseGoal(pose(5, 0, 0)));
});

test("chase keeps the scene's first vehicle; another vehicle's pose does not take over", () => {
  assert.equal(chasedAgent(TYPES), "1");
  const log = new PoseLog();
  log.record(frame("s", 0, { "1": pose(1, 0, 0), "2": pose(9, 9, 0) }));
  const onlySecond = frame("s", 100_000, { "1": null, "2": pose(9, 9, 0) });
  log.record(onlySecond);
  const target = chaseTarget(onlySecond, TYPES, log, HOME);
  assert.equal(target.kind, "held");
  assert.equal(target.agentId, "1");
  assertSameGoal(target.goal, chaseGoal(pose(1, 0, 0)));
});

test("no pose known: level chase from behind and above the scene centre, and the note says so", () => {
  const log = new PoseLog();
  const blank = frame("s", 0, { "1": null });
  log.record(blank);
  const target = chaseTarget(blank, TYPES, log, HOME);
  assert.equal(target.kind, "centre");
  const goal = goalFor("chase", blank, TYPES, "", HOME, log);
  assertSameGoal(goal, chaseGoal(pose(5, 6, 7)));
  assert.ok(goal);
  assert.ok(goal.position.x < HOME.target.x && goal.position.z > HOME.target.z, "behind (heading +X) and above");
  assert.ok(Math.abs(lookDownDeg(goal.position, goal.target) - CHASE_PITCH_DEG) < 1e-9);
  assert.equal(
    holdNote("chase", blank, TYPES, "", log, LABELS),
    " No pose for Vehicle 1 in the samples loaded so far, so chase looks from behind the scene centre.",
  );

  const droneOnly = new Map([["9", "uav"]]);
  const noVehicle = frame("s", 0, { "9": pose(0, 0, 30) });
  assertSameGoal(goalFor("chase", noVehicle, droneOnly, "", HOME, log), chaseGoal(pose(5, 6, 7)));
  assert.equal(
    holdNote("chase", noVehicle, droneOnly, "", log, LABELS),
    " This scene has no vehicle, so chase looks from behind the scene centre.",
  );
});

test("switching views back and forth leaks no state, and a new scene forgets the old poses", () => {
  const log = new PoseLog();
  const seen = frame("scene-a", 0, { "1": pose(3, 4, 0, 90) });
  const missing = frame("scene-a", 100_000, { "1": null });
  log.record(seen);
  log.record(missing);
  const expected = chaseGoal(pose(3, 4, 0, 90));
  const { camera, target } = newCamera();
  for (const mode of ["chase", "bird", "chase", "orbit", "drone", "chase", "camera", "chase"] as const) {
    const goal = goalFor(mode, missing, TYPES, "", HOME, log);
    if (mode === "chase") {
      assertSameGoal(goal, expected, `chase after switching to ${mode}`);
    }
    if (goal) applyGoal(camera, target, goal);
  }
  // The last view applied was chase, so the camera is the chase camera.
  assert.deepEqual(camera.position.toArray(), expected.position.toArray());
  // Bird's-eye on a sample without a vehicle pose still keeps its camera (unchanged).
  assert.equal(goalFor("bird", missing, TYPES, "", HOME, log), null);

  // Another scene: scene A's pose is not used there.
  const other = frame("scene-b", 100_000, { "1": null });
  log.record(other);
  assert.equal(chaseTarget(other, TYPES, log, HOME).kind, "centre");
  assert.equal(log.lookup("scene-a", "1", 100_000), null);

  // clear() (a new scene loading) forgets everything.
  log.record(seen);
  log.clear();
  assert.equal(chaseTarget(missing, TYPES, log, HOME).kind, "centre");
});

test("bird's-eye still follows a live vehicle pose", () => {
  const log = new PoseLog();
  const here = frame("s", 0, { "1": pose(1, 2, 3) });
  assertSameGoal(goalFor("bird", here, TYPES, "", HOME, log), birdGoal(pose(1, 2, 3)));
});

test("the log tells a sample without a pose from a sample that is not loaded", () => {
  const log = new PoseLog();
  log.record(frame("s", 0, { "1": pose(0, 0, 0), "9": null }));
  log.record(frame("s", 100_000, { "1": null, "9": pose(5, 5, 20) }));
  // Loaded: both sample times, whoever had a pose in them. 200000 µs was never loaded.
  assert.deepEqual([...log.loadedTimes("s")].sort((a, b) => a - b), [0, 100_000]);
  assert.equal(log.loadedTimes("s").has(200_000), false);
  assert.deepEqual([...log.poses("s", "1").keys()], [0], "agent 1 has no pose at 100000 µs");
  assert.deepEqual([...log.poses("s", "9").keys()], [100_000], "agent 9 has no pose at 0 µs");
  assert.deepEqual(log.poses("s", "9").get(100_000), pose(5, 5, 20));
  // An agent the frames never named, and another scene: nothing, not an error.
  assert.equal(log.poses("s", "nobody").size, 0);
  assert.equal(log.poses("other", "1").size, 0);
  assert.equal(log.loadedTimes("other").size, 0);
  // Chase's lookup is as before.
  assert.equal(log.lookup("s", "1", 100_000)?.time_us, 0);
});

test("the log's version and listeners move once per new sample, and when it is emptied", () => {
  const log = new PoseLog();
  let calls = 0;
  const stop = log.subscribe(() => {
    calls += 1;
  });
  const first = frame("s", 0, { "1": pose(0, 0, 0) });
  log.record(first);
  assert.deepEqual([log.version, calls], [1, 1]);
  log.record(first); // the cache and the draw both record a frame: no second change
  assert.deepEqual([log.version, calls], [1, 1]);
  log.record(frame("s", 100_000, { "1": null }));
  assert.deepEqual([log.version, calls], [2, 2], "a sample without a pose is still a new sample");
  log.clear();
  assert.deepEqual([log.version, calls], [3, 3]);
  log.clear(); // already empty
  assert.deepEqual([log.version, calls], [3, 3]);
  log.record(first);
  log.record(frame("t", 0, { "1": pose(1, 1, 1) })); // another scene: emptied, then one sample
  assert.equal(log.version, 6);
  assert.deepEqual([...log.loadedTimes("t")], [0]);
  assert.equal(log.loadedTimes("s").size, 0);
  stop();
  log.record(frame("t", 100_000, { "1": null }));
  assert.equal(calls, 6, "a stopped listener is not called");
  assert.equal(log.version, 7);
});
