// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import * as THREE from "three";
import type { Pose } from "./types.ts";
import {
  CHASE_PITCH_DEG,
  bodyForward,
  chaseGoal,
  chaseHeading,
  droneGoal,
  type CameraGoal,
} from "./viewpoints.ts";

// Synthetic poses only: each test builds a 4x4 world_from_body matrix, turns it into the
// quaternion pose the server sends, and checks the chase goal.

type Row = readonly [number, number, number];
type Rows = readonly [Row, Row, Row];
type Vec = readonly [number, number, number];

const DEG = Math.PI / 180;
const EXPECTED_PITCH_DEG = Math.atan2(4, 20) / DEG;

/** R = Rz(yaw) · Ry(pitch) · Rx(roll), as coperceive's SE3.from_rpy_deg; pitch > 0 is nose down. */
function rpy(rollDeg: number, pitchDeg: number, yawDeg: number): Rows {
  const cr = Math.cos(rollDeg * DEG);
  const sr = Math.sin(rollDeg * DEG);
  const cp = Math.cos(pitchDeg * DEG);
  const sp = Math.sin(pitchDeg * DEG);
  const cy = Math.cos(yawDeg * DEG);
  const sy = Math.sin(yawDeg * DEG);
  return [
    [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
    [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
    [-sp, cp * sr, cp * cr],
  ];
}

/** M · R · M with M = diag(1, -1, 1): what the adapter's Reflection("y").se3 does. */
function reflectY(r: Rows): Rows {
  return [
    [r[0][0], -r[0][1], r[0][2]],
    [-r[1][0], r[1][1], -r[1][2]],
    [r[2][0], -r[2][1], r[2][2]],
  ];
}

function poseFrom4x4(r: Rows, t: Vec): Pose {
  const matrix = new THREE.Matrix4().set(
    r[0][0], r[0][1], r[0][2], t[0],
    r[1][0], r[1][1], r[1][2], t[1],
    r[2][0], r[2][1], r[2][2], t[2],
    0, 0, 0, 1,
  );
  const q = new THREE.Quaternion().setFromRotationMatrix(matrix);
  const p = new THREE.Vector3().setFromMatrixPosition(matrix);
  return { qw: q.w, qx: q.x, qy: q.y, qz: q.z, tx: p.x, ty: p.y, tz: p.z };
}

/** The chase goal before the heading-only fix: full 3-D body +x. */
function previousChaseGoal(pose: Pose): { position: THREE.Vector3; target: THREE.Vector3 } {
  const forward = bodyForward(pose);
  const origin = new THREE.Vector3(pose.tx, pose.ty, pose.tz);
  const up = new THREE.Vector3(0, 0, 1);
  return {
    position: origin.clone().addScaledVector(forward, -12).addScaledVector(up, 5),
    target: origin.clone().addScaledVector(forward, 8).addScaledVector(up, 1),
  };
}

function near(actual: number, expected: number, tolerance: number, label: string) {
  assert.ok(
    Math.abs(actual - expected) <= tolerance,
    `${label}: ${actual} is not within ${tolerance} of ${expected}`,
  );
}

function nearVector(actual: THREE.Vector3, expected: THREE.Vector3, tolerance: number, label: string) {
  near(actual.x, expected.x, tolerance, `${label}.x`);
  near(actual.y, expected.y, tolerance, `${label}.y`);
  near(actual.z, expected.z, tolerance, `${label}.z`);
}

function pitchBelowHorizontalDeg(goal: CameraGoal): number {
  const look = goal.target.clone().sub(goal.position);
  return Math.atan2(-look.z, Math.hypot(look.x, look.y)) / DEG;
}

function headingOf(yawDeg: number): THREE.Vector3 {
  return new THREE.Vector3(Math.cos(yawDeg * DEG), Math.sin(yawDeg * DEG), 0);
}

/** Behind, above, pitched down atan(4/20), finite, and looking along `heading`. */
function assertChaseFollows(goal: CameraGoal, pose: Pose, heading: THREE.Vector3, label: string) {
  for (const vector of [goal.position, goal.target, goal.up]) {
    assert.ok(
      Number.isFinite(vector.x) && Number.isFinite(vector.y) && Number.isFinite(vector.z),
      `${label}: goal is not finite`,
    );
  }
  const origin = new THREE.Vector3(pose.tx, pose.ty, pose.tz);
  const offset = goal.position.clone().sub(origin);
  assert.ok(offset.dot(heading) < 0, `${label}: camera is not behind the agent`);
  near(goal.position.z, origin.z + 5, 1e-9, `${label}: camera height`);
  near(pitchBelowHorizontalDeg(goal), EXPECTED_PITCH_DEG, 0.01, `${label}: pitch`);
  near(pitchBelowHorizontalDeg(goal), 11.31, 0.01, `${label}: pitch`);
  const look = goal.target.clone().sub(goal.position);
  const flat = new THREE.Vector3(look.x, look.y, 0).normalize();
  near(flat.dot(heading), 1, 1e-9, `${label}: looks along the heading`);
  nearVector(goal.up, new THREE.Vector3(0, 0, 1), 0, `${label}: up`);
  assert.ok(look.clone().normalize().cross(goal.up).length() > 0.1, `${label}: lookAt is degenerate`);
}

const ORIGIN: Vec = [12.5, -40.25, 1.75];

test("CHASE_PITCH_DEG is atan(4/20)", () => {
  near(CHASE_PITCH_DEG, EXPECTED_PITCH_DEG, 1e-12, "CHASE_PITCH_DEG");
});

test("identity pose at the origin gives the fixed chase offsets", () => {
  const goal = chaseGoal({ qw: 1, qx: 0, qy: 0, qz: 0, tx: 0, ty: 0, tz: 0 });
  nearVector(goal.position, new THREE.Vector3(-12, 0, 5), 0, "position");
  nearVector(goal.target, new THREE.Vector3(8, 0, 1), 0, "target");
  nearVector(goal.up, new THREE.Vector3(0, 0, 1), 0, "up");
  assert.equal(goal.fov, 55);
  assert.equal(goal.near, 0.1);
  assert.equal(goal.far, 5000);
});

test("level and yawed 4x4 poses: chase sits behind and above, same numbers as before", () => {
  for (const yaw of [0, 33, -90, 125]) {
    const pose = poseFrom4x4(rpy(0, 0, yaw), ORIGIN);
    const goal = chaseGoal(pose);
    assertChaseFollows(goal, pose, headingOf(yaw), `yaw ${yaw}`);
    const offset = goal.position.clone().sub(new THREE.Vector3(...ORIGIN));
    const expectedOffset = headingOf(yaw).multiplyScalar(-12).add(new THREE.Vector3(0, 0, 5));
    nearVector(offset, expectedOffset, 1e-9, `yaw ${yaw} offset`);
    const previous = previousChaseGoal(pose);
    nearVector(goal.position, previous.position, 0, `yaw ${yaw} position vs previous`);
    nearVector(goal.target, previous.target, 0, `yaw ${yaw} target vs previous`);
  }
});

test("level OPV2V-, V2XSet- and Griffin-style poses (roll, no pitch) match the previous goal", () => {
  for (const [roll, yaw] of [[-7, 125], [3, -40], [0, 179]] as const) {
    const plain = poseFrom4x4(rpy(roll, 0, yaw), ORIGIN);
    const reflected = poseFrom4x4(reflectY(rpy(roll, 0, yaw)), [ORIGIN[0], -ORIGIN[1], ORIGIN[2]]);
    for (const pose of [plain, reflected]) {
      const goal = chaseGoal(pose);
      const previous = previousChaseGoal(pose);
      nearVector(goal.position, previous.position, 1e-12, `roll ${roll} yaw ${yaw} position`);
      nearVector(goal.target, previous.target, 1e-12, `roll ${roll} yaw ${yaw} target`);
    }
  }
});

test("nose-down poses do not give a top-down chase", () => {
  for (const pitch of [30, 80, 89.9, 89.99, 90]) {
    const pose = poseFrom4x4(rpy(0, pitch, 33), ORIGIN);
    assertChaseFollows(chaseGoal(pose), pose, headingOf(33), `nose down ${pitch}`);
  }
  // Before the fix, an 80° nose-down pose made the chase look down about 82°.
  const steep = poseFrom4x4(rpy(0, 80, 33), ORIGIN);
  const previous = previousChaseGoal(steep);
  const look = previous.target.clone().sub(previous.position);
  assert.ok(Math.atan2(-look.z, Math.hypot(look.x, look.y)) / DEG > 60);
});

test("nose-up poses keep the camera behind and above too", () => {
  for (const pitch of [-30, -80, -89.99, -90]) {
    const pose = poseFrom4x4(rpy(0, pitch, 33), ORIGIN);
    assertChaseFollows(chaseGoal(pose), pose, headingOf(33), `nose up ${pitch}`);
  }
});

test("roll does not change the chase goal", () => {
  for (const pitch of [0, 10, -25]) {
    const flat = chaseGoal(poseFrom4x4(rpy(0, pitch, 33), ORIGIN));
    const rolled = chaseGoal(poseFrom4x4(rpy(20, pitch, 33), ORIGIN));
    nearVector(rolled.position, flat.position, 1e-9, `pitch ${pitch} position`);
    nearVector(rolled.target, flat.target, 1e-9, `pitch ${pitch} target`);
  }
});

test("a reflected 4x4 pose (M·R·M) mirrors the heading and keeps the chase pitch", () => {
  const raw = rpy(7, -4, 33);
  const reflected = reflectY(raw);
  // The reflection is a proper rotation and keeps the world-z of body +x.
  const det =
    reflected[0][0] * (reflected[1][1] * reflected[2][2] - reflected[1][2] * reflected[2][1]) -
    reflected[0][1] * (reflected[1][0] * reflected[2][2] - reflected[1][2] * reflected[2][0]) +
    reflected[0][2] * (reflected[1][0] * reflected[2][1] - reflected[1][1] * reflected[2][0]);
  near(det, 1, 1e-12, "det");
  const pose = poseFrom4x4(reflected, [ORIGIN[0], -ORIGIN[1], ORIGIN[2]]);
  near(bodyForward(pose).z, raw[2][0], 1e-12, "world-z of body +x");
  const mirrored = new THREE.Vector3(Math.cos(33 * DEG), -Math.sin(33 * DEG), 0);
  nearVector(chaseHeading(pose), mirrored, 1e-9, "heading");
  assertChaseFollows(chaseGoal(pose), pose, mirrored, "reflected");
  for (const pitch of [30, 90]) {
    const steep = poseFrom4x4(reflectY(rpy(7, pitch, 33)), [ORIGIN[0], -ORIGIN[1], ORIGIN[2]]);
    const expected = pitch === 90
      // At 90° yaw and roll are one angle: the heading is the projected body up.
      ? new THREE.Vector3(Math.cos(26 * DEG), -Math.sin(26 * DEG), 0)
      : mirrored;
    assertChaseFollows(chaseGoal(steep), steep, expected, `reflected nose down ${pitch}`);
  }
});

test("chaseHeading is a unit horizontal vector even for a non-finite pose", () => {
  const heading = chaseHeading({ qw: Number.NaN, qx: 0, qy: 0, qz: 0, tx: 0, ty: 0, tz: 0 });
  nearVector(heading, new THREE.Vector3(1, 0, 0), 0, "fallback");
  const tilted = chaseHeading(poseFrom4x4(rpy(15, 40, -70), ORIGIN));
  near(tilted.z, 0, 0, "z");
  near(tilted.length(), 1, 1e-12, "length");
});

test("droneGoal still follows the full body +x", () => {
  const drone = poseFrom4x4(rpy(0, 35, 60), [3, 4, 40]);
  const vehicle = poseFrom4x4(rpy(0, 0, 10), ORIGIN);
  const goal = droneGoal(drone, vehicle);
  const forward = bodyForward(drone);
  const expected = new THREE.Vector3(3, 4, 40).addScaledVector(forward, -2).add(new THREE.Vector3(0, 0, 1));
  nearVector(goal.position, expected, 0, "drone position");
  nearVector(goal.target, new THREE.Vector3(...ORIGIN), 0, "drone target");
});
