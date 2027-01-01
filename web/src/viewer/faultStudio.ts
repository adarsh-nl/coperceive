// SPDX-License-Identifier: Apache-2.0
/**
 * The fault studio's state (docs/viewer.md, "Fault studio"): the controls of the fault spec
 * (docs/spec/perturbations.md and docs/robustness.md give every unit and bound used here),
 * the spec they make, and what the answers of `POST /api/scenes/{id}/fault-preview` and
 * `GET /api/fault-studio/models` put in the panel and the 3D view. The preview is the
 * server's `decide()`; nothing here computes a fault. The spec is sent as JSON and the server
 * returns its canonical text: this file never writes that text.
 */
import { sameEvalProtocol } from "../desktop/runPlan";
import type { RunInfo } from "./predictionTypes";
import type { Pose, SensorRow } from "./types";

export type AgentState = "ego" | "sent" | "packet_lost" | "left_out" | "no_pose";
export type PoseError = { x_m: number; y_m: number; z_m: number; xy_m: number; yaw_deg: number };
export type PreviewSensor = {
  sensor_id: string;
  modality: string;
  dropped: boolean;
  data_time_us: number | null;
  points: number | null;
  recorded: boolean;
  sent: boolean;
  read_by_model: boolean | null;
  move: Pose | null;
};
export type PreviewAgent = {
  agent_id: string;
  ego: boolean;
  state: AgentState;
  delay_us: number | null;
  true_pose: Pose | null;
  sent_pose: Pose | null;
  pose_error: PoseError | null;
  sensors: PreviewSensor[];
};
export type FaultPreview = {
  scene_id: string;
  time_us: number;
  spec: string;
  ego_agent_id: string;
  ego_rule: string;
  warnings: string[];
  agents: PreviewAgent[];
};
export type FaultModel = {
  key: string;
  title: string | null;
  faults: "applied" | "refused" | "not_declared";
  reason: string | null;
  summary: string;
  repairs: string[];
};
export type FaultRepair = { name: string; source: "builtin" | "package"; version: string | null; modalities: string[] | null; options: Record<string, string> | null };
export type FaultModels = { plugins: { name: string; error: string | null; models: FaultModel[] }[]; repairs: FaultRepair[] };

const STATES = new Set<string>(["ego", "sent", "packet_lost", "left_out", "no_pose"]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isPoseOrNull(value: unknown): value is Pose | null {
  return value === null || (isRecord(value) && ["qw", "qx", "qy", "qz", "tx", "ty", "tz"].every((key) => typeof value[key] === "number"));
}

const isNumberOrNull = (value: unknown): boolean => value === null || typeof value === "number";
const isBooleanOrNull = (value: unknown): boolean => value === null || typeof value === "boolean";

function isPoseErrorOrNull(value: unknown): value is PoseError | null {
  return value === null || (isRecord(value) && ["x_m", "y_m", "z_m", "xy_m", "yaw_deg"].every((key) => typeof value[key] === "number"));
}

function isPreviewSensor(value: unknown): value is PreviewSensor {
  return (
    isRecord(value) &&
    typeof value.sensor_id === "string" &&
    typeof value.modality === "string" &&
    typeof value.dropped === "boolean" &&
    isNumberOrNull(value.data_time_us) &&
    isNumberOrNull(value.points) &&
    typeof value.recorded === "boolean" &&
    typeof value.sent === "boolean" &&
    isBooleanOrNull(value.read_by_model) &&
    isPoseOrNull(value.move)
  );
}

/** Every field the panel and the overlay read, so a partial answer is refused, never drawn. */
function isPreviewAgent(value: unknown): value is PreviewAgent {
  if (!isRecord(value) || typeof value.agent_id !== "string" || typeof value.ego !== "boolean" || !STATES.has(String(value.state))) {
    return false;
  }
  if (!isNumberOrNull(value.delay_us) || !isPoseErrorOrNull(value.pose_error)) return false;
  if (!isPoseOrNull(value.true_pose) || !isPoseOrNull(value.sent_pose) || !Array.isArray(value.sensors)) return false;
  return value.sensors.every(isPreviewSensor);
}

export function isFaultPreview(body: unknown): body is FaultPreview {
  return (
    isRecord(body) &&
    body.format === "coperceive-fault-preview" &&
    typeof body.scene_id === "string" &&
    typeof body.spec === "string" &&
    typeof body.ego_agent_id === "string" &&
    typeof body.ego_rule === "string" &&
    typeof body.time_us === "number" &&
    Array.isArray(body.warnings) &&
    Array.isArray(body.agents) &&
    body.agents.every(isPreviewAgent)
  );
}

const FAULTS = new Set<string>(["applied", "refused", "not_declared"]);
const isTextOrNull = (value: unknown): boolean => value === null || typeof value === "string";
const isTexts = (value: unknown): boolean => Array.isArray(value) && value.every((item) => typeof item === "string");

/** Every field the pickers read, so a list without them is refused, never shown. */
function isFaultModel(value: unknown): value is FaultModel {
  return (
    isRecord(value) &&
    typeof value.key === "string" &&
    isTextOrNull(value.title) &&
    FAULTS.has(String(value.faults)) &&
    isTextOrNull(value.reason) &&
    typeof value.summary === "string" &&
    isTexts(value.repairs)
  );
}

function isFaultRepair(value: unknown): value is FaultRepair {
  return (
    isRecord(value) &&
    typeof value.name === "string" &&
    (value.source === "builtin" || value.source === "package") &&
    isTextOrNull(value.version) &&
    (value.modalities === null || isTexts(value.modalities)) &&
    (value.options === null || (isRecord(value.options) && isTexts(Object.values(value.options))))
  );
}

export function isFaultModels(body: unknown): body is FaultModels {
  return (
    isRecord(body) &&
    body.format === "coperceive-fault-models" &&
    Array.isArray(body.repairs) &&
    body.repairs.every(isFaultRepair) &&
    Array.isArray(body.plugins) &&
    body.plugins.every(
      (row) =>
        isRecord(row) &&
        typeof row.name === "string" &&
        isTextOrNull(row.error) &&
        Array.isArray(row.models) &&
        row.models.every(isFaultModel),
    )
  );
}

// -- the controls ---------------------------------------------------------------------------

/** One number of the spec: its label and unit as the spec states them, and its bounds. */
export type Field = { key: string; label: string; unit: string; min?: number; max?: number; integer?: boolean };

const FRACTION = { unit: "fraction, 0 to 1", min: 0, max: 1 } as const;

/**
 * The version 1 fields, for every cooperating agent (docs/robustness.md). A 0 typed here is
 * sent as typed: a version 1 field keeps its value, and a set field makes its random draws
 * even at 0, so `packet_loss=0` and no packet loss can draw other noise.
 */
export const ALL_AGENT_FIELDS: readonly Field[] = [
  { key: "latency_frames", label: "Latency", unit: "frames, a whole number ≥ 0", min: 0, integer: true },
  { key: "latency_ms", label: "Latency", unit: "ms, ≥ 0", min: 0 },
  { key: "packet_loss", label: "Packet loss", ...FRACTION },
  { key: "pose_noise_xy", label: "Pose noise x and y", unit: "m, standard deviation, ≥ 0", min: 0 },
  { key: "pose_noise_yaw", label: "Pose noise yaw", unit: "deg, standard deviation, ≥ 0", min: 0 },
  { key: "max_agents", label: "Most agents", unit: "agents with the ego, a whole number ≥ 1", min: 1, integer: true },
  { key: "agent_dropout", label: "Agent dropout", ...FRACTION },
];

export const SEED_FIELD: Field = { key: "seed", label: "Seed", unit: "a whole number ≥ 0", min: 0, integer: true };

/** The faults of one named agent (docs/spec/perturbations.md, "Per-agent faults"), where zero is off. */
export const AGENT_FIELDS: readonly Field[] = [
  { key: "pose_offset_x", label: "Pose offset x", unit: "m, world x" },
  { key: "pose_offset_y", label: "Pose offset y", unit: "m, world y" },
  { key: "pose_offset_z", label: "Pose offset z", unit: "m, world z" },
  { key: "pose_offset_yaw", label: "Pose offset yaw", unit: "deg, about world z" },
  { key: "time_offset_ms", label: "Time offset", unit: "ms, ≥ 0", min: 0 },
];

export const AXES = ["x", "y", "z", "roll", "pitch", "yaw"] as const;
export type CalibrationPart = "offset" | "drift_per_s";

/** One of the twelve numbers of a LiDAR calibration error; any finite number. */
export function calibrationField(part: CalibrationPart, axis: (typeof AXES)[number]): Field {
  const metres = axis === "x" || axis === "y" || axis === "z";
  const unit = `${metres ? "m" : "deg"}${part === "drift_per_s" ? "/s" : ""}, body ${axis}`;
  return { key: `${part}.${axis}`, label: `${part === "offset" ? "Offset" : "Drift"} ${axis}`, unit };
}

/** What the user typed. An empty text is off; in an agent's own faults zero is off too, as the spec says. */
export type AgentDraft = {
  fields: ReadonlyMap<string, string>;
  drop: boolean;
  dropout: ReadonlyMap<string, string>;
  /** Per LiDAR sensor, keyed `offset.x` ... `drift_per_s.yaw`. */
  calibration: ReadonlyMap<string, ReadonlyMap<string, string>>;
};
export type StudioDraft = { seed: string; all: ReadonlyMap<string, string>; agents: ReadonlyMap<string, AgentDraft> };

export const EMPTY_AGENT: AgentDraft = { fields: new Map(), drop: false, dropout: new Map(), calibration: new Map() };
export const EMPTY_DRAFT: StudioDraft = { seed: "0", all: new Map(), agents: new Map() };

export function withValue(map: ReadonlyMap<string, string>, key: string, text: string): Map<string, string> {
  const next = new Map(map);
  if (text === "") next.delete(key);
  else next.set(key, text);
  return next;
}

export function withAgent(draft: StudioDraft, agentId: string, change: (agent: AgentDraft) => AgentDraft): StudioDraft {
  const agents = new Map(draft.agents);
  agents.set(agentId, change(draft.agents.get(agentId) ?? EMPTY_AGENT));
  return { ...draft, agents };
}

/** The value of one field, null when it is off, or the error that says what to type. */
export function checkField(field: Field, text: string): { value: number | null; error: string } {
  const trimmed = text.trim();
  if (trimmed === "") return { value: null, error: "" };
  const value = Number(trimmed);
  const bounds =
    field.min !== undefined && field.max !== undefined
      ? ` from ${field.min} to ${field.max}`
      : field.min !== undefined
        ? ` ≥ ${field.min}`
        : "";
  const kind = field.integer ? "a whole number" : "a number";
  const ok =
    Number.isFinite(value) &&
    (!field.integer || Number.isInteger(value)) &&
    (field.min === undefined || value >= field.min) &&
    (field.max === undefined || value <= field.max);
  return ok ? { value, error: "" } : { value: null, error: `${field.label} (${field.unit}) must be ${kind}${bounds}.` };
}

export function hasFaults(agent: AgentDraft | undefined): boolean {
  if (!agent) return false;
  const typed = (map: ReadonlyMap<string, string>) => [...map.values()].some((text) => text.trim() !== "");
  return agent.drop || typed(agent.fields) || typed(agent.dropout) || [...agent.calibration.values()].some(typed);
}

export type BuiltSpec = {
  /** The JSON text sent as `spec`, or null while a field is wrong. */
  text: string | null;
  errors: string[];
  /** Agents whose faults are not sent: the ego, or every agent while the ego is not known. */
  withheld: string[];
  /** Agents of the draft that the scene does not have: their faults are never sent. */
  absent: string[];
};

/** The agents and sensors of the scene on screen: only these are named in a spec. */
export type StudioScene = { agents: readonly string[]; sensors: readonly SensorRow[] };

/**
 * The spec of the draft as one JSON object. `ego` is the ego of the scene and model when it
 * is known (the server's answer), else undefined: then no agent block is sent, because a
 * block that names the ego is refused. A block is sent only for an agent of `scene`, and
 * names only sensors that agent has there (the server refuses any other id).
 */
export function buildSpec(draft: StudioDraft, ego: string | undefined, scene: StudioScene): BuiltSpec {
  const errors: string[] = [];
  const take = (field: Field, text: string | undefined, where = "", zeroIsOff = true): number | null => {
    const checked = checkField(field, text ?? "");
    if (checked.error) errors.push(where ? `${where}: ${checked.error}` : checked.error);
    return zeroIsOff && checked.value === 0 ? null : checked.value;
  };
  const seed = take(SEED_FIELD, draft.seed.trim() === "" ? "0" : draft.seed, "", false) ?? 0;
  const spec: [string, unknown][] = [["seed", seed]];
  for (const field of ALL_AGENT_FIELDS) {
    const value = take(field, draft.all.get(field.key), "", false);
    if (value !== null) spec.push([field.key, value]);
  }
  const blocks: [string, unknown][] = [];
  const withheld: string[] = [];
  const absent: string[] = [];
  for (const [agentId, agent] of draft.agents) {
    if (!hasFaults(agent)) continue;
    if (!scene.agents.includes(agentId)) {
      absent.push(agentId);
      continue;
    }
    if (ego === undefined || agentId === ego) {
      withheld.push(agentId);
      continue;
    }
    if (agent.drop) {
      blocks.push([agentId, { drop: true }]);
      continue;
    }
    const block: [string, unknown][] = [];
    for (const field of AGENT_FIELDS) {
      const value = take(field, agent.fields.get(field.key), agentId);
      if (value !== null) block.push([field.key, value]);
    }
    const own = scene.sensors.filter((row) => row.agent_id === agentId).map((row) => row.sensor_id);
    const dropout: [string, number][] = [];
    for (const [sensor, text] of agent.dropout) {
      if (!own.includes(sensor)) continue;
      const value = take({ key: sensor, label: `Dropout of ${sensor}`, ...FRACTION }, text, agentId);
      if (value !== null) dropout.push([sensor, value]);
    }
    if (dropout.length > 0) block.push(["sensor_dropout", Object.fromEntries(dropout)]);
    const calibration: [string, unknown][] = [];
    for (const sensor of lidarsOf(scene.sensors, agentId)) {
      const typed = agent.calibration.get(sensor);
      const parts: [string, unknown][] = [];
      for (const part of ["offset", "drift_per_s"] as const) {
        const values: [string, number][] = [];
        for (const axis of AXES) {
          const value = take(calibrationField(part, axis), typed?.get(`${part}.${axis}`), `${agentId} ${sensor}`);
          if (value !== null) values.push([axis, value]);
        }
        if (values.length > 0) parts.push([part, Object.fromEntries(values)]);
      }
      if (parts.length > 0) calibration.push([sensor, Object.fromEntries(parts)]);
    }
    if (calibration.length > 0) block.push(["lidar_calibration", Object.fromEntries(calibration)]);
    if (block.length > 0) blocks.push([agentId, Object.fromEntries(block)]);
  }
  if (blocks.length > 0) spec.push(["agents", Object.fromEntries(blocks)]);
  // Object.fromEntries keeps every id as an own key, "__proto__" included.
  return { text: errors.length > 0 ? null : JSON.stringify(Object.fromEntries(spec)), errors, withheld, absent };
}

/** The LiDAR sensors of an agent, in scene order. */
export function lidarsOf(sensors: readonly SensorRow[], agentId: string): string[] {
  return sensors.filter((row) => row.agent_id === agentId && row.modality === "lidar").map((row) => row.sensor_id);
}

// -- the pickers ----------------------------------------------------------------------------

export type ModelChoice = { value: string; plugin: string; model: FaultModel; label: string; disabled: boolean };

/** Every model of the list, as `[plugin, key]` JSON values; a model faults cannot reach is disabled. */
export function modelChoices(models: FaultModels | null): ModelChoice[] {
  return (models?.plugins ?? []).flatMap((plugin) =>
    plugin.models.map((model) => ({
      value: JSON.stringify([plugin.name, model.key]),
      plugin: plugin.name,
      model,
      label: `${model.title ?? model.key} (${plugin.name} ${model.key})${model.faults === "refused" ? ": faults cannot be applied" : ""}`,
      disabled: model.faults === "refused",
    })),
  );
}

/**
 * What the panel says under the empty list where the server has no model plugin (the packaged
 * app never has one), and under Repair where the list has no model that can be chosen. A job's
 * or a sweep's model is chosen in the main window, from the cluster's own list; a page without
 * the app has no such window.
 */
export function noModelTexts(inApp: boolean): { list: string; repair: string } {
  const here = "so there is no model to choose here. The preview needs none: it takes the first agent of the scene as the ego.";
  const repair = "Without a model there is no repair to choose here.";
  return inApp
    ? {
        list:
          `This app has no model plugin installed beside it, ${here} ` +
          "Choose the model of a job or a sweep in the main window, from the cluster's list.",
        repair: `${repair} Type its name in the main window.`,
      }
    : { list: `The server of this page has no model plugin installed, ${here}`, repair };
}

/** What the panel says of each plugin the server lists but cannot read: none of its models can be chosen. */
export function unreadablePlugins(models: FaultModels | null): string[] {
  return (models?.plugins ?? []).flatMap(({ name, error }) =>
    error === null
      ? []
      : [
          `The model plugin ${name} cannot be read: ${error.replace(/\.$/, "")}. ` +
            "Reinstall it beside the server of this page. The preview works without a model.",
        ],
  );
}

/** The repairs `model run --repair` accepts for the chosen model, with what the list says of each. */
export function repairChoices(models: FaultModels | null, choice: ModelChoice | null): FaultRepair[] {
  if (!models || !choice) return [];
  return choice.model.repairs.map(
    (name): FaultRepair => models.repairs.find((row) => row.name === name) ?? { name, source: "package", version: null, modalities: null, options: null },
  );
}

export function repairText(repair: FaultRepair): string {
  if (repair.source === "package") return `${repair.name}: from an installed package; what it reads is checked when a run names it`;
  return `${repair.name} (built in, version ${repair.version ?? "?"}): reads ${(repair.modalities ?? []).join(", ") || "any data"}`;
}

/** The first agent that is not the ego: the agent the controls open on. */
export function firstFaultable(agentIds: readonly string[], ego: string | undefined): string {
  return agentIds.find((id) => id !== ego) ?? "";
}

// -- the answer in words --------------------------------------------------------------------

export const STATE_WORDS: Record<AgentState, string> = {
  ego: "Ego: never faulted",
  sent: "Sent",
  packet_lost: "Message lost (packet loss)",
  left_out: "Left out of this frame",
  no_pose: "No pose at this sample",
};

/** One agent's line of the answer: its state, delay, pose error and each sensor. */
export function agentLine(agent: PreviewAgent): string {
  const parts = [STATE_WORDS[agent.state]];
  if (agent.delay_us) parts.push(`data ${(agent.delay_us / 1000).toFixed(1)} ms old`);
  const error = agent.pose_error;
  if (error && (error.xy_m !== 0 || error.z_m !== 0 || error.yaw_deg !== 0)) {
    parts.push(`pose error x ${error.x_m.toFixed(2)} m, y ${error.y_m.toFixed(2)} m, z ${error.z_m.toFixed(2)} m, yaw ${error.yaw_deg.toFixed(2)}°`);
  }
  for (const sensor of agent.sensors) {
    const count = sensor.points === null ? "" : `${sensor.points} points, `;
    const state = sensor.dropped ? "dropped" : sensor.sent ? "sent" : "not sent";
    const read = sensor.read_by_model === false ? ", not read by the model" : "";
    parts.push(`${sensor.sensor_id} (${sensor.modality}): ${count}${state}${read}`);
  }
  return parts.join("; ");
}

// -- the overlay ----------------------------------------------------------------------------

/** Recorded: the scene as it is. Sent: only what the model would receive. Both: sent over recorded. */
export type ShowMode = "recorded" | "sent" | "both";

export type SweepToDraw = { agentId: string; sensorId: string; timeUs: number; move: Pose };

/**
 * The sweeps to draw where the model would see them: each sent sweep with points, at the
 * sample its data is from. "Both" leaves out the ego, whose sweep is sent as recorded.
 */
export function sweepsToDraw(preview: FaultPreview | null, mode: ShowMode, hidden: Record<string, boolean>): SweepToDraw[] {
  if (!preview || mode === "recorded") return [];
  return preview.agents.flatMap((agent) =>
    hidden[agent.agent_id] || (mode === "both" && agent.ego)
      ? []
      : agent.sensors.flatMap((sensor) =>
          sensor.sent && sensor.recorded && sensor.move && sensor.data_time_us !== null && (sensor.points ?? 0) > 0
            ? [{ agentId: agent.agent_id, sensorId: sensor.sensor_id, timeUs: sensor.data_time_us, move: sensor.move }]
            : [],
        ),
  );
}

/** `q · v · q̄` for a unit quaternion, in float64. */
export function rotate(pose: Pose, x: number, y: number, z: number): [number, number, number] {
  const { qw, qx, qy, qz } = pose;
  const tx = 2 * (qy * z - qz * y);
  const ty = 2 * (qz * x - qx * z);
  const tz = 2 * (qx * y - qy * x);
  return [x + qw * tx + (qy * tz - qz * ty), y + qw * ty + (qz * tx - qx * tz), z + qw * tz + (qx * ty - qy * tx)];
}

/** World points (x, y, z float32) moved by the rigid `move` of the preview: `R · p + t`. */
export function movePoints(xyz: Float32Array, move: Pose): Float32Array {
  const out = new Float32Array(xyz.length);
  for (let index = 0; index + 2 < xyz.length; index += 3) {
    const [x, y, z] = rotate(move, xyz[index]!, xyz[index + 1]!, xyz[index + 2]!);
    out[index] = x + move.tx;
    out[index + 1] = y + move.ty;
    out[index + 2] = z + move.tz;
  }
  return out;
}

export const HEADING_M = 2;

const POSE_KEYS = ["qw", "qx", "qy", "qz", "tx", "ty", "tz"] as const;

/**
 * Line segments of the pose marks of every shown agent that sends a pose other than its
 * recorded one at the sample: `links` from the recorded pose to the sent pose (drawn dashed),
 * `headings` from the sent position 2 m along the sent heading (drawn solid).
 */
export function poseMarks(preview: FaultPreview | null, hidden: Record<string, boolean>): { links: number[]; headings: number[] } {
  const links: number[] = [];
  const headings: number[] = [];
  for (const agent of preview?.agents ?? []) {
    const from = agent.true_pose;
    const to = agent.sent_pose;
    if (agent.ego || agent.state !== "sent" || !from || !to || hidden[agent.agent_id]) continue;
    if (POSE_KEYS.every((key) => from[key] === to[key])) continue;
    links.push(from.tx, from.ty, from.tz, to.tx, to.ty, to.tz);
    const [hx, hy, hz] = rotate(to, HEADING_M, 0, 0);
    headings.push(to.tx, to.ty, to.tz, to.tx + hx, to.ty + hy, to.tz + hz);
  }
  return { links, headings };
}

// -- clean against faulted runs ------------------------------------------------------------

function faultSpec(run: RunInfo): unknown {
  return run.run.provenance?.perturbation ?? null;
}

/** Evaluated runs of the scene without a fault spec. */
export function cleanRuns(runs: readonly RunInfo[] | null): RunInfo[] {
  return (runs ?? []).filter((run) => run.evaluated && faultSpec(run) === null);
}

/** Evaluated runs with a fault spec that the two-run compare accepts beside `clean`: the same model and protocol. */
export function faultedRunsFor(runs: readonly RunInfo[] | null, clean: RunInfo | null): RunInfo[] {
  if (!clean) return [];
  return (runs ?? []).filter(
    (run) => run.evaluated && faultSpec(run) !== null && run.run.model === clean.run.model && sameEvalProtocol(clean.config, run.config),
  );
}
