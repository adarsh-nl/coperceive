// SPDX-License-Identifier: Apache-2.0
/**
 * Agent disagreement in the viewer (docs/viewer.md, "Agent disagreement"): the answer of
 * `GET /api/scenes/{id}/disagreement`, the marks it puts in the 3D view and on the timeline,
 * and how each record reads in the list. The analysis is `coperceive disagreement`'s, on the
 * server; nothing here decides what disagrees.
 */
import * as THREE from "three";
import { enableBloom } from "./bloom";
import type { FrameBox, FrameDocument } from "./types";

export type DisagreementKind = "presence" | "geometry" | "class" | "timing";
type Point = [number, number, number];
type Head = { time_us: number; agent_a: string; agent_b: string; score: number };
type BoxA = Head & { row_a: number; track_id_a: string | null; category_a: string; center_a: Point };
type Pair = BoxA & { match: "shared_track" | "same_id" | "computed"; row_b: number; track_id_b: string | null; category_b: string };
export type Listed = "both" | "before" | "after" | "neither" | "unknown";

/** One record as `coperceive disagreement --json` lists it. */
export type DisagreementRecord =
  | (BoxA & { kind: "presence"; listed_adjacent: Listed; adjacent_time_us: [number | null, number | null]; visibility_a: number | null })
  | (Pair & { kind: "geometry"; center_m: number; yaw_deg: number; size_m: Point; exceeded: string[] })
  | (Pair & { kind: "class" })
  | (Head & { kind: "timing"; other_time_us: number; gap_ms: number; agent_b_has_pose: boolean });

/** A record, the index of its boxes in the sample's frame document, and its pair's gate in metres. */
export type DisagreementEntry = { record: DisagreementRecord; box_a: number | null; box_b: number | null; pair_gate_m: number | null };

export type DisagreementView = {
  scene_id: string;
  thresholds: Record<string, number>;
  seen_by: { available: boolean; dataset: string; field: string };
  score: number;
  counts: Record<string, number>;
  id_pairs_beyond_gate: number;
  samples: { time_us: number; score: number }[];
  time_us: number;
  sample: { time_us: number; score: number; counts: Record<string, number> } | null;
  records: DisagreementEntry[];
  records_total: number;
  records_omitted: number;
  /** The most records one answer lists (the server's cap). */
  max_records: number;
};

const KINDS: readonly DisagreementKind[] = ["presence", "geometry", "class", "timing"];

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isEntry(value: unknown): value is DisagreementEntry {
  if (!isObject(value) || !isObject(value.record)) return false;
  const record = value.record;
  const kind = record.kind;
  const boxed = kind !== "timing";
  return (
    typeof kind === "string" &&
    (KINDS as readonly string[]).includes(kind) &&
    typeof record.time_us === "number" &&
    typeof record.agent_a === "string" &&
    typeof record.agent_b === "string" &&
    (!boxed || (Array.isArray(record.center_a) && record.center_a.length === 3 && typeof value.box_a === "number"))
  );
}

function isSample(value: unknown): boolean {
  return value === null || (isObject(value) && typeof value.time_us === "number" && typeof value.score === "number" && isObject(value.counts));
}

/** A well-formed answer of the route; a partial body is refused, never drawn in part. */
export function isDisagreementView(value: unknown): value is DisagreementView {
  return (
    isObject(value) &&
    typeof value.scene_id === "string" &&
    typeof value.time_us === "number" &&
    typeof value.score === "number" &&
    typeof value.id_pairs_beyond_gate === "number" &&
    typeof value.records_total === "number" &&
    typeof value.records_omitted === "number" &&
    typeof value.max_records === "number" &&
    isObject(value.counts) &&
    isSample(value.sample) &&
    isObject(value.thresholds) &&
    isObject(value.seen_by) &&
    Array.isArray(value.samples) &&
    value.samples.every((item) => isObject(item) && typeof item.time_us === "number" && typeof item.score === "number") &&
    Array.isArray(value.records) &&
    value.records.every(isEntry)
  );
}

/**
 * The answer to show for the frame on screen: the one asked for that scene and time, or null.
 * A late answer for a scene or sample left since (its request not yet cancelled) is dropped.
 */
export function answerForFrame<T extends { sceneId: string; timeUs: number }>(answer: T | null, sceneId: string, timeUs: number | null): T | null {
  return answer !== null && timeUs !== null && answer.sceneId === sceneId && answer.timeUs === timeUs ? answer : null;
}

/** The note for a failed request: what happened, and what the user can do about it. */
export function disagreementFailure(detail: string): string {
  const said = detail.trim().replace(/[.\s]*$/, "") || "the request failed";
  return `Could not read the disagreement records: ${said}. Turn Show disagreement off and on again to retry; if it fails again, reopen the scene (it may have been removed, or the connection to the server lost).`;
}

export function disagreementPath(sceneId: string, timeUs: number): string {
  return `/api/scenes/${encodeURIComponent(sceneId)}/disagreement?time_us=${timeUs}`;
}

/**
 * Line style per drawn kind. The style tells the kinds apart; the colour is a second cue.
 * Dash and gap are in metres, as for the prediction wires. Timing records have no box.
 */
export type MarkStyle = { color: string; dash: readonly [number, number] | null; scale: number };
export const MARK_STYLES: Record<Exclude<DisagreementKind, "timing">, MarkStyle> = {
  geometry: { color: "#4FC3F7", dash: null, scale: 1.12 },
  class: { color: "#F48FB1", dash: [0.6, 0.3], scale: 1.22 },
  presence: { color: "#FFB74D", dash: [0.1, 0.2], scale: 1.12 },
};
/** The line joining the two boxes of a pair that is further apart than its pairing gate. */
export const FAR_LINK_DASH: readonly [number, number] = [1.0, 0.5];
const PLACE_RADIUS_M = 1.5;

export const KIND_WORDS: Record<DisagreementKind, string> = {
  presence: "Only one agent",
  geometry: "Pose or size",
  class: "Class",
  timing: "Label time",
};

/** A pair taken as one object by a shared track id alone, further apart than the pairing gate. */
export function beyondGate(entry: DisagreementEntry): boolean {
  const { record, pair_gate_m: gate } = entry;
  return record.kind === "geometry" && gate !== null && record.center_m > gate;
}

export type DisagreementMarks = {
  outlines: { kind: Exclude<DisagreementKind, "timing">; box: FrameBox }[];
  /** Where agent A has a box and agent B none: the centre of A's box. */
  places: Point[];
  links: { from: Point; to: Point; far: boolean }[];
};

function centre(box: FrameBox): Point | null {
  const [x, y, z] = box.center ?? [];
  return typeof x === "number" && typeof y === "number" && typeof z === "number" ? [x, y, z] : null;
}

/**
 * What to draw for the records of the sample on screen. Null when the answer is for another
 * scene or sample than `frame`: marks are only ever drawn on the boxes they describe.
 * Outlines go on boxes `shown` lets through; places and links are drawn regardless.
 */
export function disagreementMarks(
  view: DisagreementView,
  frame: FrameDocument,
  shown: (box: FrameBox) => boolean,
): DisagreementMarks | null {
  if (view.scene_id !== frame.scene_id || view.time_us !== frame.time_us) return null;
  const marks: DisagreementMarks = { outlines: [], places: [], links: [] };
  const boxOf = (index: number | null, agent: string): FrameBox | null => {
    const box = index === null ? undefined : frame.boxes[index];
    return box && box.agent_id === agent && Array.isArray(box.lines) ? box : null;
  };
  for (const entry of view.records) {
    const record = entry.record;
    if (record.kind === "timing") continue;
    const a = boxOf(entry.box_a, record.agent_a);
    if (a && shown(a)) marks.outlines.push({ kind: record.kind, box: a });
    if (record.kind === "presence") {
      marks.places.push(record.center_a);
      continue;
    }
    const b = boxOf(entry.box_b, record.agent_b);
    if (b && shown(b)) marks.outlines.push({ kind: record.kind, box: b });
    const to = b ? centre(b) : null;
    if (record.kind === "geometry" && to) marks.links.push({ from: record.center_a, to, far: beyondGate(entry) });
  }
  return marks;
}

function grown(box: FrameBox, scale: number): number[] {
  const middle = centre(box);
  if (!middle) return box.lines;
  return box.lines.map((value, index) => middle[index % 3] + (value - middle[index % 3]) * scale);
}

function ring([x, y, z]: Point): number[] {
  const steps = 32;
  const out: number[] = [];
  for (let step = 0; step < steps; step += 1) {
    for (const at of [step, step + 1]) {
      const angle = (at / steps) * 2 * Math.PI;
      out.push(x + PLACE_RADIUS_M * Math.cos(angle), y + PLACE_RADIUS_M * Math.sin(angle), z);
    }
  }
  return out;
}

function segments(positions: number[], color: string, dash: readonly [number, number] | null, userData: object): THREE.LineSegments {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(positions), 3));
  geometry.computeBoundingSphere();
  const material = dash
    ? new THREE.LineDashedMaterial({ color, dashSize: dash[0], gapSize: dash[1] })
    : new THREE.LineBasicMaterial({ color });
  const line = new THREE.LineSegments(geometry, material);
  if (dash) line.computeLineDistances();
  line.renderOrder = 3;
  line.frustumCulled = false;
  Object.assign(line.userData, userData);
  enableBloom(line);
  return line;
}

/** One `LineSegments` per kind of outline, one for the places and one per kind of link. */
export function buildDisagreementObjects(marks: DisagreementMarks): THREE.LineSegments[] {
  const objects: THREE.LineSegments[] = [];
  for (const kind of ["geometry", "class", "presence"] as const) {
    const style = MARK_STYLES[kind];
    const lines = marks.outlines.filter((item) => item.kind === kind).flatMap((item) => grown(item.box, style.scale));
    if (lines.length > 0) objects.push(segments(lines, style.color, style.dash, { kind, part: "outline" }));
  }
  if (marks.places.length > 0) {
    const style = MARK_STYLES.presence;
    objects.push(segments(marks.places.flatMap(ring), style.color, style.dash, { kind: "presence", part: "place" }));
  }
  for (const far of [false, true]) {
    const links = marks.links.filter((item) => item.far === far).flatMap((item) => [...item.from, ...item.to]);
    if (links.length > 0) {
      const dash = far ? FAR_LINK_DASH : null;
      objects.push(segments(links, MARK_STYLES.geometry.color, dash, { kind: "geometry", part: far ? "far-link" : "link" }));
    }
  }
  return objects;
}

/** Indexes into the scene's `times_us` of the samples whose score is above 0. */
export function scoredIndices(view: DisagreementView, timesUs: readonly number[]): number[] {
  const at = new Map(timesUs.map((time, index) => [time, index]));
  const found: number[] = [];
  for (const sample of view.samples) {
    const index = at.get(sample.time_us);
    if (sample.score > 0 && index !== undefined) found.push(index);
  }
  return found.sort((a, b) => a - b);
}

/** The next (1) or previous (-1) scored sample after `index`, or null at the end. */
export function neighbourScored(scored: readonly number[], index: number, direction: 1 | -1): number | null {
  const candidates = scored.filter((item) => (direction === 1 ? item > index : item < index));
  if (candidates.length === 0) return null;
  return direction === 1 ? Math.min(...candidates) : Math.max(...candidates);
}

function metres(value: number): string {
  return `${value.toFixed(2)} m`;
}

function object(category: string, trackId: string | null): string {
  return trackId === null ? `a ${category} without a track id` : `${category} ${trackId}`;
}

const LISTED_TEXT: Record<Listed, (other: string) => string> = {
  both: (other) => `${other} lists it at its label time before and at the one after.`,
  before: (other) => `${other} lists it at its label time before only.`,
  after: (other) => `${other} lists it at its label time after only.`,
  neither: (other) => `${other} lists it at neither neighbouring label time.`,
  unknown: (other) => `${other}'s neighbouring lists were not looked up: the dataset records no observer, the box has no track id, or ${other} labels no other time.`,
};

export type RecordText = { text: string; jumps: { label: string; timeUs: number }[]; far: boolean };

/** One list row: what the record says, in words, and the other samples it points to. */
export function recordText(entry: DisagreementEntry, name: (agentId: string) => string): RecordText {
  const record = entry.record;
  const a = name(record.agent_a);
  const b = name(record.agent_b);
  if (record.kind === "timing") {
    return {
      text: `${a} labels this time and ${b} does not. ${b}'s nearest label time is ${record.gap_ms} ms away${
        record.agent_b_has_pose ? `; ${b} has a pose here, so its list may simply be empty.` : "."
      }`,
      jumps: [{ label: `${b}'s nearest label time`, timeUs: record.other_time_us }],
      far: false,
    };
  }
  const thing = object(record.category_a, record.track_id_a);
  if (record.kind === "presence") {
    const [before, after] = record.adjacent_time_us;
    const jumps: RecordText["jumps"] = [];
    if (before !== null) jumps.push({ label: `${b}'s label time before`, timeUs: before });
    if (after !== null) jumps.push({ label: `${b}'s label time after`, timeUs: after });
    return { text: `${a} has ${thing}; ${b} has no box for it here. ${LISTED_TEXT[record.listed_adjacent](b)}`, jumps, far: false };
  }
  if (record.kind === "class") {
    return {
      text: `${a} labels ${thing} as ${record.category_a}; ${b} labels it ${record.category_b}.`,
      jumps: [],
      far: false,
    };
  }
  const far = beyondGate(entry);
  const size = record.size_m.map((value) => value.toFixed(2)).join(" / ");
  const gate = entry.pair_gate_m === null ? "" : ` (${metres(entry.pair_gate_m)})`;
  return {
    text: `${a} and ${b} place ${thing} ${metres(record.center_m)} apart, headings ${record.yaw_deg.toFixed(1)}° apart, size difference ${size} m; above the limit: ${record.exceeded.join(", ")}.${
      far ? ` The two boxes share an id but are further apart than the pairing gate${gate}: they may be two objects.` : ""
    }`,
    jumps: [],
    far,
  };
}
