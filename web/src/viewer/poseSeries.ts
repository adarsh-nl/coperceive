// SPDX-License-Identifier: Apache-2.0
/**
 * The data behind "Pose over time": one agent's roll, pitch, yaw and speed at
 * every sample of the scene, built from the poses the viewer has loaded
 * (`PoseLog`, viewGoals.ts). Each sample is in one of three states, and only
 * the first has values:
 *
 * - `pose`: the frame is loaded and the agent has a pose in it;
 * - `missing`: the frame is loaded and the agent has no pose in it;
 * - `unloaded`: the frame has not been loaded, so nothing is known.
 *
 * A line joins an agent's consecutive poses across `missing` samples (the
 * timeline is every agent's sample times together, so a slower agent has no
 * pose at most of them) and is broken at `unloaded` ones: nothing is drawn
 * for a part of the scene that is not loaded.
 */
import { extentOf, type ChartPoint, type ChartRun, type Extent } from "./charts";
import { DEG_PER_RAD, poseRpyRad, unwrapDeg, wrapDeg } from "./poseEuler";
import { speedMps } from "./telemetry";
import type { Pose } from "./types";

export type SampleState = "pose" | "missing" | "unloaded";
export type PoseChannel = "roll" | "pitch" | "yaw" | "speed";

export type PoseSeries = {
  /** The scene's sample times, in microseconds, ascending. */
  times: readonly number[];
  state: readonly SampleState[];
  /** Degrees for the angles (yaw unwrapped), metres per second for speed; null where there is no value. */
  values: Readonly<Record<PoseChannel, readonly (number | null)[]>>;
  /** Indices of the loaded samples where the agent has no pose. */
  missing: readonly number[];
  loadedCount: number;
};

type ChannelInfo = { label: string; unit: string; minSpan: number; help: string };

/** Labels, units and the convention shown as each chart's tooltip. */
export const POSE_CHANNELS: Readonly<Record<PoseChannel, ChannelInfo>> = {
  roll: {
    label: "Roll",
    unit: "°",
    minSpan: 1,
    help: "Roll: rotation about the body x axis (forward), in degrees. Positive roll lifts the left side.",
  },
  pitch: {
    label: "Pitch",
    unit: "°",
    minSpan: 1,
    help: "Pitch: rotation about the y axis (left) after yaw and before roll, in degrees. Positive pitch is nose down.",
  },
  yaw: {
    label: "Yaw",
    unit: "°",
    minSpan: 1,
    help:
      "Yaw: rotation about the world z axis (up), in degrees, counter-clockwise seen from above; 0 points along world +X. " +
      "The curve is unwrapped, so it passes ±180° without a jump; after a part that is not loaded it starts again " +
      "from the pose's own angle.",
  },
  speed: {
    label: "Speed",
    unit: " m/s",
    minSpan: 1,
    help:
      "Speed: the straight-line distance from the agent's previous pose to this one, divided by the time between them, " +
      "in metres per second.",
  },
};

export const POSE_CHANNEL_ORDER: readonly PoseChannel[] = ["roll", "pitch", "yaw", "speed"];

/** The convention behind the three angles, shown under the charts and in the docs. */
export const POSE_CONVENTION =
  "Angles are in degrees and are read from the pose as R = Rz(yaw) · Ry(pitch) · Rx(roll): roll is applied first, then " +
  "pitch, then yaw. Body axes are x forward, y left, z up, right-handed. Yaw here is not the compass heading in " +
  "Telemetry, which is clockwise from world +Y.";

export function buildPoseSeries(
  times: readonly number[],
  poses: ReadonlyMap<number, Pose>,
  loaded: ReadonlySet<number>,
): PoseSeries {
  const state: SampleState[] = [];
  const roll: (number | null)[] = [];
  const pitch: (number | null)[] = [];
  const yaw: (number | null)[] = [];
  const speed: (number | null)[] = [];
  const missing: number[] = [];
  let loadedCount = 0;
  let previous: { pose: Pose; timeUs: number } | null = null;
  times.forEach((timeUs, index) => {
    const pose = poses.get(timeUs);
    const angles = pose ? poseRpyRad(pose) : null;
    roll.push(angles ? angles.roll * DEG_PER_RAD : null);
    pitch.push(angles ? angles.pitch * DEG_PER_RAD : null);
    yaw.push(angles ? angles.yaw * DEG_PER_RAD : null);
    if (!pose) {
      const known = loaded.has(timeUs);
      state.push(known ? "missing" : "unloaded");
      speed.push(null);
      if (known) {
        missing.push(index);
        loadedCount += 1;
      } else {
        previous = null;
      }
      return;
    }
    state.push("pose");
    loadedCount += 1;
    speed.push(previous ? speedMps(previous.pose, pose, timeUs - previous.timeUs) : null);
    previous = { pose, timeUs };
  });
  // Yaw is unwrapped within each loaded stretch. After a stretch that is not loaded the turns
  // made in it are unknown, so the curve starts again from the pose's own angle.
  const unwrapped = unwrapDeg(yaw, (index) => state[index] === "unloaded");
  return { times, state, values: { roll, pitch, yaw: unwrapped, speed }, missing, loadedCount };
}

/** One channel as lines to draw: x is the sample time, broken where samples are not loaded. */
export function channelRuns(series: PoseSeries, channel: PoseChannel): ChartRun[] {
  const runs: ChartPoint[][] = [];
  let open: ChartPoint[] | null = null;
  const values = series.values[channel];
  for (let index = 0; index < series.times.length; index += 1) {
    if (series.state[index] === "unloaded") {
      open = null;
      continue;
    }
    const value = values[index];
    const timeUs = series.times[index];
    if (typeof value !== "number" || typeof timeUs !== "number") continue;
    if (!open) {
      open = [];
      runs.push(open);
    }
    open.push([timeUs, value]);
  }
  return runs;
}

/**
 * The parts of the time axis that are not loaded, as spans to shade. A span
 * reaches halfway to the loaded sample on each side.
 */
export function unloadedSpans(series: PoseSeries): Extent[] {
  const { times, state } = series;
  const spans: Extent[] = [];
  const at = (index: number) => times[index] ?? 0;
  for (let index = 0; index < times.length; index += 1) {
    if (state[index] !== "unloaded") continue;
    const start = index;
    while (index + 1 < times.length && state[index + 1] === "unloaded") index += 1;
    spans.push({
      min: start > 0 ? (at(start - 1) + at(start)) / 2 : at(start),
      max: index + 1 < times.length ? (at(index) + at(index + 1)) / 2 : at(index),
    });
  }
  return spans;
}

/** "12 samples without a pose", the count beside the markers. */
export function missingText(count: number): string {
  if (count === 0) return "No samples without a pose";
  return count === 1 ? "1 sample without a pose" : `${count} samples without a pose`;
}

export function loadedText(loaded: number, total: number): string {
  if (total === 0) return "This scene has no samples.";
  return loaded >= total ? `All ${total} samples loaded.` : `Loaded ${loaded} of ${total} samples.`;
}

/** One decimal with the unit: "-1.2°", "3.4 m/s". A value that rounds to zero has no sign. */
export function formatChannel(channel: PoseChannel, value: number): string {
  const text = value.toFixed(1);
  return `${text === "-0.0" ? "0.0" : text}${POSE_CHANNELS[channel].unit}`;
}

export type ChannelSummary = {
  /** The value at the current sample, or why there is none. */
  now: string;
  /** "min −0.4° · max 3.0°", or "" when nothing is loaded. */
  range: string;
  /** One sentence with the current value, minimum and maximum: the chart's text alternative. */
  text: string;
};

/** The text alternative of one chart at the sample `index`. */
export function channelSummary(series: PoseSeries, channel: PoseChannel, index: number): ChannelSummary {
  const { label } = POSE_CHANNELS[channel];
  const extent = extentOf(series.values[channel]);
  const value = series.values[channel][index];
  const state = series.state[index];
  let now: string;
  if (typeof value === "number") {
    now = `now ${formatChannel(channel, value)}`;
    const wrapped = wrapDeg(value);
    if (channel === "yaw" && Math.abs(wrapped - value) > 1e-6) {
      now = `now ${formatChannel(channel, wrapped)} (${formatChannel(channel, value)} unwrapped)`;
    }
  } else if (state === "pose") {
    now = channel === "speed" ? "no speed here: it needs the pose before this one" : "no value at this sample";
  } else {
    now = state === "missing" ? "no pose at this sample" : "this sample is not loaded yet";
  }
  if (!extent) {
    return { now, range: "", text: `${label}: ${now}. Nothing to draw yet.` };
  }
  const min = formatChannel(channel, extent.min);
  const max = formatChannel(channel, extent.max);
  return { now, range: `min ${min} · max ${max}`, text: `${label}: ${now}. Minimum ${min}, maximum ${max}.` };
}
