// SPDX-License-Identifier: Apache-2.0
/**
 * Agent contribution in the viewer (docs/viewer.md, "Agent contribution"): the answers of
 * `GET /api/scenes/{id}/contribution` and `.../contribution/frame`, the marks the second puts
 * in the 3D view and how each change reads in the list. The numbers are those of the document
 * `coperceive eval contribution report` wrote beside the clean run; nothing here computes one.
 */
import * as THREE from "three";
import { enableBloom } from "./bloom";
import type { Pose } from "./types";

export type ChangeKind = "kept" | "moved" | "lost" | "gained";
export type ContributionMetrics = {
  tp: number | null;
  fp: number | null;
  miss: number | null;
  precision: number | null;
  recall: number | null;
  ap: Record<string, number | null>;
};
type Counts = Record<ChangeKind | "changed_without_agent", number>;
type Terms = {
  frames_with_agent: number;
  net_detections: number;
  measure: number | null;
  counts: Counts;
  all: ContributionMetrics;
  without: ContributionMetrics;
  difference: ContributionMetrics;
};
export type ContributionOutput = Terms & { agent_id: string; source: string; ego_result: boolean; frames: number };
export type ContributionAgent = Terms & {
  agent_id: string;
  run: string;
  scene: { ego: string; outputs: ContributionOutput[] } | null;
  not_run: "ego" | "agent type" | "model ego" | null;
  change_times_us: number[];
};
export type ContributionView = {
  clean_run: string;
  scene_id: string;
  evaluation: { protocol: string; preset: { id: string; sha256: string } | null; thresholds: number[]; display_threshold: number };
  moved_m: number;
  difference: string;
  measure: { name: string; unit: string; formula: string };
  agents: ContributionAgent[];
};
export type ContributionBox = { center: number[]; size_lwh: number[]; pose: Pose; lines: number[] };
export type ContributionChange = {
  output_agent_id: string;
  source: string;
  time_us: number;
  category: string;
  change: ChangeKind;
  agent_present: boolean;
  row_all: number | null;
  row_without: number | null;
  score_all: number | null;
  score_without: number | null;
  status_all: "tp" | "fp" | null;
  status_without: "tp" | "fp" | null;
  shift_m: number | null;
  box_all: ContributionBox | null;
  box_without: ContributionBox | null;
};
export type ContributionFrame = { clean_run: string; agent_id: string; run: string; scene_id: string; time_us: number; changes: ContributionChange[] };

const CHANGES: readonly string[] = ["kept", "moved", "lost", "gained"];

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
const isNumber = (value: unknown) => typeof value === "number" && Number.isFinite(value);
const isMaybe = (value: unknown) => value === null || isNumber(value);

function isMetrics(value: unknown): boolean {
  return isObject(value) && ["tp", "fp", "miss", "precision", "recall"].every((key) => isMaybe(value[key])) && isObject(value.ap) && Object.values(value.ap).every(isMaybe);
}

function isTerms(value: Record<string, unknown>): boolean {
  const counts = value.counts;
  return (
    isNumber(value.frames_with_agent) &&
    isNumber(value.net_detections) &&
    isMaybe(value.measure) &&
    isObject(counts) &&
    [...CHANGES, "changed_without_agent"].every((key) => isNumber(counts[key])) &&
    ["all", "without", "difference"].every((side) => isMetrics(value[side]))
  );
}

function isOutput(value: unknown): boolean {
  return isObject(value) && typeof value.agent_id === "string" && typeof value.source === "string" && typeof value.ego_result === "boolean" && isNumber(value.frames) && isTerms(value);
}

function isAgent(value: unknown): boolean {
  if (!isObject(value) || typeof value.agent_id !== "string" || typeof value.run !== "string" || !isTerms(value)) return false;
  const scene = value.scene;
  const sceneOk = scene === null || (isObject(scene) && typeof scene.ego === "string" && Array.isArray(scene.outputs) && scene.outputs.every(isOutput));
  return sceneOk && (value.not_run === null || typeof value.not_run === "string") && Array.isArray(value.change_times_us) && value.change_times_us.every(isNumber);
}

/** A complete answer of the scene route; a partial body is refused, never shown in part. */
export function isContributionView(value: unknown): value is ContributionView {
  if (!isObject(value) || !isObject(value.evaluation) || !isObject(value.measure)) return false;
  const thresholds = value.evaluation.thresholds;
  return (
    typeof value.clean_run === "string" &&
    typeof value.scene_id === "string" &&
    Array.isArray(thresholds) &&
    thresholds.every(isNumber) &&
    isNumber(value.moved_m) &&
    ["name", "unit", "formula"].every((key) => typeof (value.measure as Record<string, unknown>)[key] === "string") &&
    Array.isArray(value.agents) &&
    value.agents.every(isAgent)
  );
}

function isBox(value: unknown): boolean {
  return value === null || (isObject(value) && Array.isArray(value.center) && value.center.length === 3 && Array.isArray(value.lines) && isObject(value.pose));
}

/** A complete answer of the frame route. */
export function isContributionFrame(value: unknown): value is ContributionFrame {
  return (
    isObject(value) &&
    typeof value.scene_id === "string" &&
    typeof value.agent_id === "string" &&
    isNumber(value.time_us) &&
    Array.isArray(value.changes) &&
    value.changes.every(
      (item) => isObject(item) && CHANGES.includes(String(item.change)) && typeof item.agent_present === "boolean" && isBox(item.box_all) && isBox(item.box_without),
    )
  );
}

export function contributionPath(sceneId: string, runId: string): string {
  return `/api/scenes/${encodeURIComponent(sceneId)}/contribution?run_id=${encodeURIComponent(runId)}`;
}

export function contributionFramePath(sceneId: string, runId: string, agentId: string, timeUs: number): string {
  const query = `run_id=${encodeURIComponent(runId)}&agent_id=${encodeURIComponent(agentId)}&time_us=${timeUs}`;
  return `/api/scenes/${encodeURIComponent(sceneId)}/contribution/frame?${query}`;
}

export function contributionCsvPath(runId: string): string {
  return `/api/runs/${encodeURIComponent(runId)}/contribution.csv`;
}

/** The saved table's name: the clean run's id, made safe for a file name. */
export function contributionCsvName(runId: string): string {
  return `contribution-${runId.replace(/[^A-Za-z0-9._-]+/g, "_")}.csv`;
}

/** The note for a failed request: what happened, and what the user can do about it. */
export function contributionFailure(detail: string): string {
  const said = detail.trim().replace(/[.\s]*$/, "") || "the request failed";
  return `Could not read the agent contribution: ${said}. Then turn Show agent contribution off and on again.`;
}

/**
 * Line style per change. Every change is drawn as a double outline, two copies of the box wire
 * grown about its centre to `scale` and `scale + DOUBLE_STEP`: no other mark of the 3D view (the
 * prediction wires, the ground-truth wires, the disagreement marks) has two. The dash pattern
 * then tells the four changes apart, and a moved box also gets an arrow from its place with
 * every agent to its place without the agent. The colour is a third cue. Dash and gap in
 * metres, as for the prediction wires; no dash here is one of the other marks' dashes.
 */
export type ChangeStyle = { color: string; dash: readonly [number, number] | null; scale: number };
export const CHANGE_STYLES: Record<ChangeKind, ChangeStyle> = {
  kept: { color: "#E0E0E0", dash: [0.3, 0.3], scale: 1.18 },
  moved: { color: "#AED581", dash: null, scale: 1.1 },
  lost: { color: "#FF8A65", dash: [0.9, 0.3], scale: 1.1 },
  gained: { color: "#4DD0E1", dash: [0.08, 0.24], scale: 1.1 },
};
/** How much larger the second outline of a change is than the first. */
export const DOUBLE_STEP = 0.14;
/** The arrow head of a moved box's link: length in metres and half-angle in radians. */
const HEAD_M = 0.6;
const HEAD_ANGLE = Math.PI / 6;

export const CHANGE_WORDS: Record<ChangeKind, string> = {
  kept: "Kept, other status",
  moved: "Moved",
  lost: "Lost without the agent",
  gained: "Gained without the agent",
};

/** The box a change points at: the clean run's, or for a gained box the other run's. */
export function changeBox(change: ContributionChange): ContributionBox | null {
  return change.box_all ?? change.box_without;
}

function grown(box: ContributionBox, scale: number): number[] {
  const middle = box.center;
  return box.lines.map((value, index) => (middle[index % 3] ?? 0) + (value - (middle[index % 3] ?? 0)) * scale);
}

function segments(positions: number[], style: ChangeStyle, userData: object): THREE.LineSegments {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(positions), 3));
  geometry.computeBoundingSphere();
  const material = style.dash
    ? new THREE.LineDashedMaterial({ color: style.color, dashSize: style.dash[0], gapSize: style.dash[1] })
    : new THREE.LineBasicMaterial({ color: style.color });
  const line = new THREE.LineSegments(geometry, material);
  if (style.dash) line.computeLineDistances();
  line.renderOrder = 3;
  line.frustumCulled = false;
  Object.assign(line.userData, userData);
  enableBloom(line);
  return line;
}

/** The two arrow-head strokes at `to` of the line from `from`, in the ground plane. */
function head(from: readonly number[], to: readonly number[]): number[] {
  const [x0 = 0, y0 = 0] = from;
  const [x1 = 0, y1 = 0, z1 = 0] = to;
  const length = Math.hypot(x1 - x0, y1 - y0);
  if (length < 1e-6) return [];
  const back = Math.atan2(y0 - y1, x0 - x1);
  return [-HEAD_ANGLE, HEAD_ANGLE].flatMap((turn) => [
    x1,
    y1,
    z1,
    x1 + HEAD_M * Math.cos(back + turn),
    y1 + HEAD_M * Math.sin(back + turn),
    z1,
  ]);
}

/**
 * The marks of one sample: one double outline per change kind (both boxes of a paired change,
 * the clean run's box of a lost one, the other run's box of a gained one), and a solid arrow
 * from each moved box's centre in the clean run to its centre without the agent.
 */
export function buildContributionObjects(frame: ContributionFrame): THREE.LineSegments[] {
  const objects: THREE.LineSegments[] = [];
  for (const kind of ["kept", "moved", "lost", "gained"] as const) {
    const style = CHANGE_STYLES[kind];
    const lines = frame.changes
      .filter((item) => item.change === kind)
      .flatMap((item) => [item.box_all, item.box_without])
      .flatMap((box) => (box ? [...grown(box, style.scale), ...grown(box, style.scale + DOUBLE_STEP)] : []));
    if (lines.length > 0) objects.push(segments(lines, style, { change: kind, part: "outline" }));
  }
  const links = frame.changes
    .filter((item) => item.change === "moved" && item.box_all && item.box_without)
    .flatMap((item) => {
      const from = item.box_all?.center ?? [];
      const to = item.box_without?.center ?? [];
      return [...from, ...to, ...head(from, to)];
    });
  if (links.length > 0) objects.push(segments(links, CHANGE_STYLES.moved, { change: "moved", part: "link" }));
  return objects;
}

/** The sample time of a scene with a change before (-1) or after (1) `timeUs`, or null. */
export function neighbourChange(times: readonly number[], timeUs: number | null, direction: 1 | -1): number | null {
  if (timeUs === null) return null;
  const found = times.filter((item) => (direction === 1 ? item > timeUs : item < timeUs));
  if (found.length === 0) return null;
  return direction === 1 ? Math.min(...found) : Math.max(...found);
}

/** A number of the table: an integer as it is, another value to three decimals, — when undefined. */
export function shownNumber(value: number | null): string {
  if (value === null) return "—";
  return Number.isInteger(value) ? String(value) : value.toFixed(3);
}

function side(score: number | null, status: string | null): string {
  return score === null || status === null ? "none" : `${status} (score ${score.toFixed(2)})`;
}

/** One list row: what changed for this box, in words. */
export function changeText(change: ContributionChange, name: (agentId: string) => string): string {
  const output = `${name(change.output_agent_id)} ${change.source}`;
  const statuses = `with every agent: ${side(change.score_all, change.status_all)}; without: ${side(change.score_without, change.status_without)}`;
  const shift = change.shift_m === null ? "" : `, ${change.shift_m.toFixed(2)} m apart`;
  const absent = change.agent_present ? "" : " The agent was not left out at this sample: both runs got the same input here.";
  return `${change.category} of ${output}${shift}, ${statuses}.${absent}`;
}
