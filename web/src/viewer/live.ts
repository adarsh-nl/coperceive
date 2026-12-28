// SPDX-License-Identifier: Apache-2.0
/**
 * A live ROS 2 session in the viewer (`coperceive ros2 live`, docs/guides/ros2-recordings.md):
 * the paths it is read from, how the timeline grows, and the words the panel shows. The
 * server places every sweep and pose (coperceive/ros2/timeline.py); nothing is placed here.
 */
import type { components } from "../api/schema";
import { isFrame, type FrameDocument, type FrameSensorKey } from "./types.ts";

export type LiveSteps = components["schemas"]["LiveSteps"];
export type LiveAnswer = Omit<LiveSteps, "frames"> & { frames: FrameDocument[] };
export type LiveRecording = components["schemas"]["LiveRecording"];

/** The live session's scene id. No scene folder has it: a scene id cannot hold a colon. */
export const LIVE_SCENE_ID = "live:ros2";
export const LIVE_SCENE_LABEL = "Live ROS 2 session";

export function isLiveScene(sceneId: string): boolean {
  return sceneId === LIVE_SCENE_ID;
}

/** Where a scene's `/frame` and `/points` are read. */
export function scenePath(sceneId: string): string {
  return isLiveScene(sceneId) ? "/api/live" : `/api/scenes/${encodeURIComponent(sceneId)}`;
}

/** Where a scene's summary is read. */
export function summaryPath(sceneId: string): string {
  return isLiveScene(sceneId) ? "/api/live/scene" : scenePath(sceneId);
}

export function isLiveRecording(value: unknown): value is LiveRecording {
  if (!value || typeof value !== "object") return false;
  const row = value as Record<string, unknown>;
  return typeof row.state === "string" && typeof row.messages === "number" && typeof row.held_bytes === "number";
}

/** The answer of `GET /api/live/steps`, its frames checked. */
export function isLiveSteps(value: unknown): value is LiveAnswer {
  if (!value || typeof value !== "object") return false;
  const row = value as Record<string, unknown>;
  return (
    Array.isArray(row.frames) &&
    row.frames.every(isFrame) &&
    ["last_step", "latest_step", "max_steps", "late", "drawn", "undrawn", "unplaced"].every((key) => typeof row[key] === "number") &&
    (row.time_frames_topic === null || typeof row.time_frames_topic === "string") &&
    typeof row.ended === "boolean" &&
    Array.isArray(row.waited_for) &&
    Array.isArray(row.notes) &&
    isLiveRecording(row.recording)
  );
}

/**
 * The timeline after new steps: at most `max` of the newest times, and the playhead. A
 * playhead on the newest step moves on to the new newest one; any other stays on its step
 * (or on the oldest one, when its step has left).
 */
export function growTimes(
  times: readonly number[],
  added: readonly number[],
  index: number,
  max: number,
): { times: number[]; index: number } {
  const newest = times[times.length - 1] ?? Number.NEGATIVE_INFINITY;
  const all = [...times, ...added.filter((time) => time > newest)];
  const dropped = Math.max(0, all.length - max);
  const kept = all.slice(dropped);
  const next = index >= times.length - 1 ? kept.length - 1 : index - dropped;
  return { times: kept, index: Math.max(0, next) };
}

/**
 * How many steps left the server's timeline before a page that has read up to `after` got
 * this answer: steps are numbered one by one, so they are a hole before the first one.
 */
export function stepsSkipped(after: number, answer: { last_step: number; frames: readonly unknown[] }): number {
  return Math.max(0, answer.last_step - answer.frames.length - after);
}

/** Mark one sweep of a step as gone: its points have left the live buffer. */
export function dropSweep(frame: FrameDocument, agentId: string, sensorId: string): void {
  const same = (row: FrameSensorKey) => row.agent_id === agentId && row.sensor_id === sensorId;
  if (!frame.point_sensors.some(same)) return;
  frame.point_sensors = frame.point_sensors.filter((row) => !same(row));
  frame.gone_sensors = [...(frame.gone_sensors ?? []), { agent_id: agentId, sensor_id: sensorId }];
}

/** What the step on screen lacks, one sentence each. */
export function stepNotes(frame: FrameDocument | null, name: (agentId: string) => string): string[] {
  if (!frame) return [];
  const notes: string[] = [];
  for (const agent of frame.agents) {
    if (agent.pose) continue;
    const sweeps = (frame.unposed_sensors ?? []).filter((row) => row.agent_id === agent.agent_id).map((row) => row.sensor_id);
    const left = sweeps.length > 0 ? `, so its sweep (${sweeps.join(", ")}) is not drawn` : "";
    notes.push(`${name(agent.agent_id)} has no pose at this step${left}.`);
  }
  for (const row of frame.gone_sensors ?? []) {
    notes.push(`The points of the sweep of ${name(row.agent_id)} (${row.sensor_id}) are gone: they have left the live buffer, and this page does not hold them.`);
  }
  return notes;
}

function some(count: number, one: string, many: string): string {
  return `${count.toLocaleString("en-US")} ${count === 1 ? one : many}`;
}

/** What this page did not get, counted since it began to read the session. */
export type PageCounts = {
  /** Steps that left the server's timeline before the page read them. */
  skipped: number;
  /** Sweeps whose points left the live buffer before the page read them. */
  gone: number;
  /** Steps that join the timeline once their sweeps are read. */
  reading: number;
};
export type LiveCounts = Pick<LiveSteps, "time_frames_topic" | "late" | "drawn" | "undrawn" | "unplaced" | "waited_for"> & PageCounts;

/** Fewer steps than this are on their way at any moment: about one second at ten steps a second. */
const MANY_READING = 10;

/** Why sweeps are on no step, and what helps. */
function undrawnNote({ time_frames_topic: topic, drawn, undrawn }: LiveCounts): string {
  if (topic !== null) {
    return `${some(undrawn, "sweep is", "sweeps are")} on no step: no step is within tolerance_ms of the sweep, or its agent has no pose there (max_pose_gap_ms). Both are set under time.frames in the topic configuration.`;
  }
  const what =
    drawn === 0
      ? `No lidar is drawn: ${some(undrawn, "sweep", "sweeps")} came, and no agent has a pose at exactly the time of its sweep.`
      : `${some(undrawn, "sweep is", "sweeps are")} not drawn: the agent has no pose at exactly the time of the sweep.`;
  return `${what} Topics that are stamped independently share a time only by chance. Set time.frames in the topic configuration, then start the session again.`;
}

/** What is not on the timeline, one sentence or two each. */
export function countNotes(counts: LiveCounts): string[] {
  const notes: string[] = [];
  if (counts.undrawn > 0) notes.push(undrawnNote(counts));
  if (counts.reading >= MANY_READING) {
    notes.push(`The points of ${some(counts.reading, "step", "steps")} are still being read: the steps join the timeline after that.`);
  }
  if (counts.gone > 0) {
    notes.push(`The points of ${some(counts.gone, "sweep", "sweeps")} left the live buffer before this page read them: their steps are shown without them.`);
  }
  if (counts.skipped > 0) {
    notes.push(`This page fell behind: ${some(counts.skipped, "step", "steps")} left the live timeline before it read them.`);
  }
  if (counts.unplaced > 0) {
    const waited = counts.waited_for.length > 0 ? ` while the timeline waited for ${counts.waited_for.join(", ")}` : "";
    notes.push(
      `${some(counts.unplaced, "message", "messages")} left the live buffer before the step was final${waited}, and what they carry is missing from the timeline. A topic that sends much less often than the others, or a robot whose clock is behind, holds every step back.`,
    );
  }
  if (counts.late > 0) {
    notes.push(
      `${some(counts.late, "message", "messages")} came with a time the timeline had already passed. If a replay started again, stop the session and start it again too.`,
    );
  }
  return notes;
}

/** `live-20261226-153012`, from the local clock. */
export function defaultRecordingName(now: Date): string {
  const two = (value: number) => String(value).padStart(2, "0");
  const day = `${now.getFullYear()}${two(now.getMonth() + 1)}${two(now.getDate())}`;
  return `live-${day}-${two(now.getHours())}${two(now.getMinutes())}${two(now.getSeconds())}`;
}
