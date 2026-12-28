export type Pose = {
  qw: number;
  qx: number;
  qy: number;
  qz: number;
  tx: number;
  ty: number;
  tz: number;
};

export type SensorRow = {
  sensor_id: string;
  agent_id: string;
  modality: string;
};

export type SceneSummary = {
  scene_id: string;
  world_frame: string;
  /** `display_name` is the people-facing label ("Vehicle 1"); absent or null on an older
   *  server or an unnamed scene, in which case the page shows `agent_id`. */
  agents: { agent_id: string; agent_type: string; display_name?: string | null }[];
  sensors: SensorRow[];
  times_us: number[];
  /** Lidar sweeps and camera rows the scene carries. `images_staged` says whether the
   *  image files exist (null when there are no rows). Absent on an older server. */
  point_sweeps?: number;
  image_rows?: number;
  images_staged?: boolean | null;
  /** Set when the scene records which agent observed each object. Absent on an older server. */
  seen_by?: { available: boolean; dataset: string; field: string };
  bundle?: import("./BundleBanner").BundleSceneInfo | null;
};

export type FrameBox = {
  agent_id: string;
  lines: number[];
  category?: string;
  track_id?: string | null;
  center?: number[];
  size_lwh?: number[];
  pose?: Pose | null;
  /** The key that names the box in an annotation patch: the digest of its stored row (in a
   *  patched frame, of its row before the edits), or null for a box an `add` created. */
  row_digest?: string | null;
  /** In a patched frame: the id of the `add` edit that created the box, else null. */
  added_by?: string | null;
};
export type FrameFrustum = {
  agent_id: string;
  sensor_id: string;
  pose: Pose;
  fov_y_rad: number;
  aspect: number;
  image_width_px?: number | null;
  image_height_px?: number | null;
  fx?: number | null;
  fy?: number | null;
  cx?: number | null;
  cy?: number | null;
  /** False when this camera recorded no image at this sample (older servers omit it). */
  has_image?: boolean;
};
export type FrameSensor = { agent_id: string; sensor_id: string; count: number };
export type FrameSensorKey = { agent_id: string; sensor_id: string };
/** A box marked as a keyframe by an edit of the open annotation patch; `box` is the key that
 *  names it in an edit. */
export type PatchKeyframe = {
  agent_id: string;
  track_id: string;
  time_us: number;
  box: { row: string } | { added_by: string };
};
export type FrameDocument = {
  scene_id: string;
  time_us: number;
  agents: { agent_id: string; pose: Pose | null }[];
  boxes: FrameBox[];
  frustums: FrameFrustum[];
  point_sensors: FrameSensor[];
  /** A live step only (live.ts): sweeps not drawn, because their agent has no pose at the step… */
  unposed_sensors?: FrameSensorKey[];
  /** …or because their points have left the live buffer. */
  gone_sensors?: FrameSensorKey[];
  /** In a patched frame: what the patch did to the scene (the parts the viewer reads). */
  patch?: { patch_id: string; entries: number; keyframes: PatchKeyframe[] };
};

export function isPose(value: unknown): value is Pose {
  if (!value || typeof value !== "object") {
    return false;
  }
  const row = value as Record<string, unknown>;
  return ["qw", "qx", "qy", "qz", "tx", "ty", "tz"].every((key) => typeof row[key] === "number");
}

function isSensorRow(value: unknown): value is SensorRow {
  if (!value || typeof value !== "object") {
    return false;
  }
  const row = value as Record<string, unknown>;
  return (
    typeof row.sensor_id === "string" &&
    typeof row.agent_id === "string" &&
    typeof row.modality === "string"
  );
}

export function isSummary(value: unknown): value is SceneSummary {
  if (!value || typeof value !== "object") {
    return false;
  }
  const row = value as Record<string, unknown>;
  return (
    typeof row.scene_id === "string" &&
    typeof row.world_frame === "string" &&
    Array.isArray(row.agents) &&
    Array.isArray(row.sensors) &&
    row.sensors.every(isSensorRow) &&
    Array.isArray(row.times_us) &&
    row.times_us.every((item) => typeof item === "number") &&
    row.agents.every(
      (item) =>
        !!item &&
        typeof item === "object" &&
        typeof (item as { agent_id?: unknown }).agent_id === "string" &&
        typeof (item as { agent_type?: unknown }).agent_type === "string" &&
        (["string", "undefined"].includes(typeof (item as { display_name?: unknown }).display_name) ||
          (item as { display_name?: unknown }).display_name === null),
    )
  );
}

/** The label for an agent: its display name when the scene has one, else the raw id. */
export function agentLabel(summary: SceneSummary | null, agentId: string): string {
  const row = summary?.agents.find((agent) => agent.agent_id === agentId);
  return row?.display_name ? row.display_name : agentId;
}

/** `agent_id -> label` for every agent in the summary. */
export function agentLabels(summary: SceneSummary | null): Map<string, string> {
  return new Map((summary?.agents ?? []).map((agent) => [agent.agent_id, agent.display_name || agent.agent_id]));
}

export function isFrame(value: unknown): value is FrameDocument {
  if (!value || typeof value !== "object") {
    return false;
  }
  const row = value as Record<string, unknown>;
  return (
    typeof row.scene_id === "string" &&
    typeof row.time_us === "number" &&
    Array.isArray(row.agents) &&
    Array.isArray(row.boxes) &&
    Array.isArray(row.frustums) &&
    Array.isArray(row.point_sensors)
  );
}

export function cameraKey(agentId: string, sensorId: string): string {
  return `${agentId}/${sensorId}`;
}
