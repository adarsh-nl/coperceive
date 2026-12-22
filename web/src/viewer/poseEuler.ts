// SPDX-License-Identifier: Apache-2.0
/**
 * Roll, pitch and yaw of a pose, in the convention of `SE3.from_rpy_deg`
 * (coperceive/se3.py): `R = Rz(yaw) · Ry(pitch) · Rx(roll)`, right-handed, body
 * x forward, y left, z up (docs/geometry/conventions.md). Roll is applied
 * first, then pitch, then yaw.
 *
 * Every term is a product of two quaternion components, so `q` and `−q` (the
 * same rotation) give the same angles, and a quaternion that is not exactly
 * unit length is normalised on the way.
 */
import type { Pose } from "./types";

export const DEG_PER_RAD = 180 / Math.PI;

/** Angles in radians: roll and yaw in (−π, π], pitch in [−π/2, π/2]. */
export type Rpy = { roll: number; pitch: number; yaw: number };

/** Below this cosine of pitch the nose points straight up or down (gimbal lock). */
const GIMBAL_COS = 1e-9;

/**
 * The angles of a pose's rotation, or null when the quaternion has no length.
 * At gimbal lock roll and yaw are not separate; roll is reported as 0 and yaw
 * carries the whole turn about the vertical.
 */
export function poseRpyRad(pose: Pose): Rpy | null {
  const { qw: w, qx: x, qy: y, qz: z } = pose;
  const norm = w * w + x * x + y * y + z * z;
  if (!Number.isFinite(norm) || norm <= 0) {
    return null;
  }
  const s = 2 / norm;
  const r00 = 1 - s * (y * y + z * z);
  const r10 = s * (x * y + w * z);
  const r20 = s * (x * z - w * y);
  const cosPitch = Math.hypot(r00, r10);
  const pitch = Math.atan2(-r20, cosPitch);
  if (cosPitch < GIMBAL_COS) {
    const r01 = s * (x * y - w * z);
    const r11 = 1 - s * (x * x + z * z);
    return { roll: 0, pitch, yaw: Math.atan2(-r01, r11) };
  }
  const r21 = s * (y * z + w * x);
  const r22 = 1 - s * (x * x + y * y);
  return { roll: Math.atan2(r21, r22), pitch, yaw: Math.atan2(r10, r00) };
}

/**
 * Degrees moved by whole turns so that no value is more than 180° from the
 * known value before it. A null (no value at that sample) stays null and does
 * not reset the count of turns. Where `restartAt(index)` is true the count
 * starts again: the next value is left as it is. A caller uses that for a
 * stretch it knows nothing about, where the turns made cannot be counted.
 */
export function unwrapDeg(
  values: readonly (number | null)[],
  restartAt?: (index: number) => boolean,
): (number | null)[] {
  let turns = 0;
  let previous: number | null = null;
  return values.map((value, index) => {
    if (restartAt?.(index)) {
      turns = 0;
      previous = null;
    }
    if (value === null || !Number.isFinite(value)) {
      return null;
    }
    if (previous !== null) {
      turns -= Math.round((value + turns * 360 - previous) / 360);
    }
    previous = value + turns * 360;
    return previous;
  });
}

/** The same angle in (−180°, 180°]. */
export function wrapDeg(value: number): number {
  const wrapped = value - 360 * Math.round(value / 360);
  return wrapped <= -180 ? wrapped + 360 : wrapped;
}
