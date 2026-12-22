import { formatClock } from "./playback";
import { cameraKey, isPose, type FrameDocument, type FrameFrustum, type Pose } from "./types";
import { birdGoal, cameraGoal, chaseGoal, droneGoal, type CameraGoal, type Viewpoint } from "./viewpoints";

/** A pose of one agent the viewer has seen, and the sample time it belongs to. */
export type KnownPose = { pose: Pose; time_us: number };

const NO_POSES: ReadonlyMap<number, Pose> = new Map();
const NO_TIMES: ReadonlySet<number> = new Set();

/**
 * Every agent pose of one scene that the viewer has loaded or drawn, by sample time.
 *
 * Chase uses it when the chased agent has no pose at the current sample: it
 * follows that agent's last known pose instead of keeping whatever camera the
 * previous view left (after bird's-eye, a camera 48 m straight down). Frames
 * of another scene start a new log, so nothing carries over between scenes.
 */
export class PoseLog {
  private sceneId = "";
  private readonly byAgent = new Map<string, Map<number, Pose>>();
  /** The sample time of every frame recorded, whether or not an agent had a pose in it. */
  private readonly loaded = new Set<number>();
  private readonly listeners = new Set<() => void>();
  private changes = 0;

  /** Grows each time a new sample is recorded or the log is emptied. */
  get version(): number {
    return this.changes;
  }

  /** Call `listener` after each such change; the returned function stops it. */
  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  /** Forget every pose (a new scene is loading). */
  clear(): void {
    const hadData = this.loaded.size > 0;
    this.sceneId = "";
    this.byAgent.clear();
    this.loaded.clear();
    if (hadData) this.changed();
  }

  /** Keep each agent pose of a loaded or drawn frame. */
  record(frame: FrameDocument): void {
    if (frame.scene_id !== this.sceneId) {
      this.clear();
      this.sceneId = frame.scene_id;
    }
    for (const agent of frame.agents) {
      if (!isPose(agent.pose)) continue;
      let poses = this.byAgent.get(agent.agent_id);
      if (!poses) {
        poses = new Map();
        this.byAgent.set(agent.agent_id, poses);
      }
      poses.set(frame.time_us, agent.pose);
    }
    if (!this.loaded.has(frame.time_us)) {
      this.loaded.add(frame.time_us);
      this.changed();
    }
  }

  /**
   * The sample times recorded for this scene. A time in this set without a pose
   * in {@link poses} means "no pose at that sample"; a time outside it means
   * "not loaded yet".
   */
  loadedTimes(sceneId: string): ReadonlySet<number> {
    return sceneId === this.sceneId ? this.loaded : NO_TIMES;
  }

  /** Every pose recorded for one agent of this scene, by sample time. */
  poses(sceneId: string, agentId: string): ReadonlyMap<number, Pose> {
    return (sceneId === this.sceneId ? this.byAgent.get(agentId) : undefined) ?? NO_POSES;
  }

  private changed(): void {
    this.changes += 1;
    for (const listener of [...this.listeners]) listener();
  }

  /**
   * The agent's pose at `timeUs` if known; else its latest pose before it; else
   * the earliest one after it. Null when no pose of this agent in this scene
   * has been loaded.
   */
  lookup(sceneId: string, agentId: string, timeUs: number): KnownPose | null {
    if (sceneId !== this.sceneId) return null;
    const poses = this.byAgent.get(agentId);
    if (!poses || poses.size === 0) return null;
    let before: number | null = null;
    let after: number | null = null;
    for (const time of poses.keys()) {
      if (time === timeUs) return { pose: poses.get(time) as Pose, time_us: time };
      if (time < timeUs) {
        if (before === null || time > before) before = time;
      } else if (after === null || time < after) {
        after = time;
      }
    }
    const time = before ?? after;
    return time === null ? null : { pose: poses.get(time) as Pose, time_us: time };
  }
}

/**
 * The agent chase follows: the scene's first vehicle, in the scene's agent
 * order (`types` is built from the summary's agents, in order). The same agent
 * for every sample, whether or not this sample has its pose.
 */
export function chasedAgent(types: Map<string, string>): string | null {
  for (const [agentId, agentType] of types) {
    if (agentType === "vehicle") return agentId;
  }
  return null;
}

/** The first agent of `agentType` that has a pose in this frame. */
export function agentPose(frame: FrameDocument, types: Map<string, string>, agentType: string): Pose | null {
  for (const agent of frame.agents) {
    if (types.get(agent.agent_id) === agentType && isPose(agent.pose)) {
      return agent.pose;
    }
  }
  return null;
}

export function frustumFor(frame: FrameDocument, key: string): FrameFrustum | null {
  for (const frustum of frame.frustums) {
    if (cameraKey(frustum.agent_id, frustum.sensor_id) === key && isPose(frustum.pose)) {
      return frustum;
    }
  }
  return null;
}

/** How chase is placed at one sample. */
export type ChaseTarget =
  /** The chased agent's pose at this sample. */
  | { kind: "live"; agentId: string; goal: CameraGoal }
  /** The chased agent's last known pose, from the sample at `heldTimeUs`. */
  | { kind: "held"; agentId: string; heldTimeUs: number; goal: CameraGoal }
  /** No pose of the chased agent is known (or the scene has no vehicle): behind
   *  and above the scene centre, heading along world +X. */
  | { kind: "centre"; agentId: string | null; goal: CameraGoal };

/** A level pose at the scene centre (the orbit home's target), heading +X. */
function centrePose(home: CameraGoal | null): Pose {
  const target = home?.target;
  return { qw: 1, qx: 0, qy: 0, qz: 0, tx: target?.x ?? 0, ty: target?.y ?? 0, tz: target?.z ?? 0 };
}

/** Where chase looks from at this frame. Never null: chase never keeps another view's camera. */
export function chaseTarget(
  frame: FrameDocument,
  types: Map<string, string>,
  log: PoseLog,
  home: CameraGoal | null,
): ChaseTarget {
  const agentId = chasedAgent(types);
  if (agentId !== null) {
    const here = frame.agents.find((agent) => agent.agent_id === agentId)?.pose;
    if (isPose(here)) {
      return { kind: "live", agentId, goal: chaseGoal(here) };
    }
    const known = log.lookup(frame.scene_id, agentId, frame.time_us);
    if (known) {
      return { kind: "held", agentId, heldTimeUs: known.time_us, goal: chaseGoal(known.pose) };
    }
  }
  return { kind: "centre", agentId, goal: chaseGoal(centrePose(home)) };
}

/** The status-line note for a view that is not following live data at this sample. */
export function holdNote(
  mode: Viewpoint,
  frame: FrameDocument,
  types: Map<string, string>,
  key: string,
  log: PoseLog,
  labels: Map<string, string>,
): string {
  if (mode === "chase") {
    const target = chaseTarget(frame, types, log, null);
    const name = target.agentId === null ? null : labels.get(target.agentId) ?? target.agentId;
    if (target.kind === "held") {
      return ` No pose for ${name} at this sample, so chase is holding its pose from ${formatClock(target.heldTimeUs)}.`;
    }
    if (target.kind === "centre") {
      return name === null
        ? " This scene has no vehicle, so chase looks from behind the scene centre."
        : ` No pose for ${name} in the samples loaded so far, so chase looks from behind the scene centre.`;
    }
    return "";
  }
  if (mode === "bird" && !agentPose(frame, types, "vehicle")) {
    return " No vehicle pose at this sample, so bird's-eye is holding.";
  }
  if (mode === "drone" && (!agentPose(frame, types, "uav") || !agentPose(frame, types, "vehicle"))) {
    return " No UAV pose at this sample, so the drone view is holding.";
  }
  if (mode === "camera" && !frustumFor(frame, key)) {
    return " That camera has no frustum at this sample.";
  }
  return "";
}

/**
 * The camera goal of a view at this frame, or null to keep the camera where it
 * is (bird's-eye, drone and camera views without the data they need). Chase is
 * never null for a frame: see {@link chaseTarget}.
 */
export function goalFor(
  mode: Viewpoint,
  frame: FrameDocument | null,
  types: Map<string, string>,
  key: string,
  home: CameraGoal | null,
  log: PoseLog,
): CameraGoal | null {
  if (!frame || mode === "orbit") {
    return home;
  }
  if (mode === "chase") {
    return chaseTarget(frame, types, log, home).goal;
  }
  const vehicle = agentPose(frame, types, "vehicle");
  if (mode === "bird") {
    return vehicle ? birdGoal(vehicle) : null;
  }
  if (mode === "drone") {
    const drone = agentPose(frame, types, "uav");
    return drone && vehicle ? droneGoal(drone, vehicle) : null;
  }
  const frustum = frustumFor(frame, key);
  return frustum && isPose(frustum.pose) ? cameraGoal(frustum.pose, frustum.fov_y_rad) : null;
}
