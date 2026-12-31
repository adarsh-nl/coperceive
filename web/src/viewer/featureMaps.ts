// SPDX-License-Identifier: Apache-2.0
/**
 * Feature maps in the viewer (docs/viewer.md, "Feature maps"): the answer of
 * `GET /api/scenes/{id}/predictions/{run}/features`, where maps exist on the timeline and
 * why they stop, and the plane drawn under the scene for the sample on screen. The files
 * are checked by the server against what wrote them; nothing here reads a file.
 */
import * as THREE from "three";
import { WEIGHT_PREFIX, isFusionWeights, type FusionWeights } from "./fusionWeights.ts";

export type FeaturePlane = {
  /** `weight`: the agent's share in the fusion, from 0 to 1. */
  kind: "agent" | "fused" | "weight";
  agent_id: string | null;
  rows: number;
  cols: number;
  /** A cell's value is about scale × its byte. */
  scale: number;
  non_finite: number;
  /** Where the plane starts in the frame's bytes. */
  offset: number;
};

export type FeatureFrame = {
  time_us: number;
  agent_id: string;
  /** World [x, y, z] of row 0 col 0, row 0 last col, last row col 0, last row last col. */
  corners: number[][];
  planes: FeaturePlane[];
  bytes: number;
  /** What the `weight` planes hold, or why there are none; null for maps saved without them. */
  weights?: FusionWeights | null;
};

export type FeatureStatus = "complete" | "partial" | "unavailable" | "not_captured";
/**
 * Why maps stop: the byte budget, another stop, a model that cannot be captured, a run made
 * without capture (`not_captured`), a run that captured but lists nothing for this scene
 * (`not_in_capture`: the scene did not complete, or it was skipped or not selected), or maps
 * the run saved that this copy of it does not have (`not_here`).
 */
export type FeatureStopKind = "budget" | "stopped" | "unavailable" | "not_captured" | "not_in_capture" | "not_here";
const STOP_KINDS: readonly string[] = ["budget", "stopped", "unavailable", "not_captured", "not_in_capture", "not_here"];

export type FeatureIndex = {
  format: "coperceive-feature-view";
  format_version: 1;
  run_id: string;
  scene_id: string;
  status: FeatureStatus;
  stop: FeatureStopKind | null;
  reason: string | null;
  /** Samples the run saved maps for in this scene, and the size of their files. */
  saved_frames: number;
  saved_bytes: number;
  max_bytes: number | null;
  model_class: string | null;
  agent_layer: string | null;
  fused_layer: string | null;
  frames: FeatureFrame[];
};

/** "fused", "agent:<id>" for one agent's map before fusion, or "weight:<id>" for its share in the fusion. */
export type PlaneChoice = string;
export const FUSED: PlaneChoice = "fused";

const finite = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const textOrNull = (value: unknown) => value === null || typeof value === "string";

function isPlane(value: unknown): value is FeaturePlane {
  const plane = value as Partial<FeaturePlane> | null;
  return (
    !!plane &&
    (plane.kind === "agent" || plane.kind === "fused" || plane.kind === "weight") &&
    textOrNull(plane.agent_id) &&
    [plane.rows, plane.cols, plane.offset, plane.non_finite].every((n) => Number.isInteger(n) && (n as number) >= 0) &&
    (plane.rows as number) > 0 &&
    (plane.cols as number) > 0 &&
    finite(plane.scale)
  );
}

function isFrame(value: unknown): value is FeatureFrame {
  const frame = value as Partial<FeatureFrame> | null;
  return (
    !!frame &&
    Number.isInteger(frame.time_us) &&
    typeof frame.agent_id === "string" &&
    Array.isArray(frame.corners) &&
    frame.corners.length === 4 &&
    frame.corners.every((corner) => Array.isArray(corner) && corner.length === 3 && corner.every(finite)) &&
    Array.isArray(frame.planes) &&
    frame.planes.length >= 2 &&
    frame.planes.every(isPlane) &&
    Number.isInteger(frame.bytes) &&
    isFusionWeights(frame.weights) &&
    frame.planes.every((plane) => plane.offset + plane.rows * plane.cols <= (frame.bytes as number))
  );
}

/** Whether `value` is a whole feature index answer (anything else is reported, not drawn). */
export function isFeatureIndex(value: unknown): value is FeatureIndex {
  const index = value as Partial<FeatureIndex> | null;
  return (
    !!index &&
    index.format === "coperceive-feature-view" &&
    index.format_version === 1 &&
    typeof index.run_id === "string" &&
    typeof index.scene_id === "string" &&
    ["complete", "partial", "unavailable", "not_captured"].includes(index.status as string) &&
    (index.stop === null || STOP_KINDS.includes(index.stop as string)) &&
    textOrNull(index.reason) &&
    [index.saved_frames, index.saved_bytes].every((n) => Number.isInteger(n) && (n as number) >= 0) &&
    Array.isArray(index.frames) &&
    index.frames.every(isFrame)
  );
}

export function featureIndexPath(sceneId: string, runId: string): string {
  return `/api/scenes/${encodeURIComponent(sceneId)}/predictions/${encodeURIComponent(runId)}/features`;
}

export function featurePlanesPath(sceneId: string, runId: string, timeUs: number): string {
  return `${featureIndexPath(sceneId, runId)}/${timeUs}`;
}

export function featureFailure(detail: string): string {
  const said = detail.trim().replace(/[.\s]*$/, "") || "the request failed";
  return `Could not read the feature maps: ${said}. Turn Show feature maps off and on again to retry; if it fails again, check the run folder (its files may have changed since the run).`;
}

/** The sample indices of `times` that have a stored map, in order. */
export function featureSamples(index: FeatureIndex, times: readonly number[]): number[] {
  const stored = new Set(index.frames.map((frame) => frame.time_us));
  return times.flatMap((time, sample) => (stored.has(time) ? [sample] : []));
}

/** Runs of consecutive samples with a map, for the timeline's bands. */
export function featureRanges(samples: readonly number[]): { start: number; end: number }[] {
  const ranges: { start: number; end: number }[] = [];
  for (const sample of samples) {
    const last = ranges[ranges.length - 1];
    if (last && sample === last.end + 1) last.end = sample;
    else ranges.push({ start: sample, end: sample });
  }
  return ranges;
}

/** A size in MiB with one decimal, never "0.0 MiB". */
export function sizeText(bytes: number): string {
  return `${Math.max(0.1, bytes / (1024 * 1024)).toFixed(1)} MiB`;
}

/** Why maps stop, in words, without the sample: what stopped capture and what to do. */
export function stopText(index: FeatureIndex): string {
  const reason = (index.reason ?? "").trim().replace(/[.\s]*$/, "");
  switch (index.stop) {
    case "budget":
      return `the run's byte budget (--capture-max-bytes${index.max_bytes ? `, ${index.max_bytes} bytes` : ""}) was reached. To see more, run this scene again with a larger --capture-max-bytes and --force`;
    case "stopped":
      return `capture stopped: ${reason.replace(/^capture stopped:\s*/, "") || "no reason was recorded"}`;
    case "unavailable":
      return `this model cannot be captured: ${reason || "no reason was recorded"}`;
    case "not_captured":
      return "this run was made without --capture-features. To see maps, run this scene again with --capture-features and --force (without --force a scene that already has its boxes is skipped). Boxes that model run did not make, such as the detections of a ROS 2 recording, have no maps: run a model on the scene under another run id";
    case "not_in_capture":
      return "this run saved feature maps, but none for this scene: the scene did not complete, or it was skipped (it already had its boxes, or it was not selected) while the run saved them. To see maps, run this scene again with --capture-features and --force";
    case "not_here":
      return `the run saved maps for ${index.saved_frames} samples of this scene (${sizeText(index.saved_bytes)}), but they are not on this computer`;
    default:
      return "the run saved no map for this scene";
  }
}

/**
 * Where maps stop on the timeline: the first sample after the last one with a map, when
 * capture stopped there and samples remain; with no map at all, the first sample.
 */
export function featureStop(index: FeatureIndex, times: readonly number[]): { sample: number; text: string } | null {
  if (index.stop === null || times.length === 0) return null;
  const samples = featureSamples(index, times);
  const sample = samples.length ? samples[samples.length - 1] + 1 : 0;
  if (sample >= times.length) return null;
  const what = samples.length ? `Feature maps stop after sample ${sample}` : "No feature maps";
  return { sample, text: `${what}: ${stopText(index)}.` };
}

/** The panel's line for the sample on screen: whether it has a map, and if not, why. */
export function featureNote(index: FeatureIndex, times: readonly number[], timeUs: number | null): string {
  const samples = featureSamples(index, times);
  const count = `Maps for ${samples.length} of ${times.length} samples`;
  if (index.stop === "not_here") return `T${stopText(index).slice(1)}.`;
  if (samples.length === 0) return `No feature maps in this scene: ${stopText(index)}.`;
  const stop = featureStop(index, times);
  const here = timeUs !== null && index.frames.some((frame) => frame.time_us === timeUs);
  if (here) return stop ? `${count}. ${stop.text}` : `${count}.`;
  const sample = timeUs === null ? -1 : times.indexOf(timeUs);
  if (stop && sample >= stop.sample) return `No map at this sample. ${stop.text}`;
  return `No map at this sample: the run saved no map for this time. ${count}.`;
}

/** The choice that shows `plane`. */
function choiceOf(plane: FeaturePlane): PlaneChoice {
  return plane.kind === "fused" ? FUSED : `${plane.kind === "weight" ? WEIGHT_PREFIX : "agent:"}${plane.agent_id ?? ""}`;
}

/**
 * The planes a run's frames offer: fused first, then each agent's map before fusion and then
 * each agent's share in the fusion, each once, in the order seen.
 */
export function planeChoices(index: FeatureIndex): { value: PlaneChoice; kind: FeaturePlane["kind"]; agentId: string | null }[] {
  const planes = index.frames.flatMap((frame) => frame.planes);
  const each = (kind: FeaturePlane["kind"]) => {
    const agents = new Set(planes.flatMap((plane) => (plane.kind === kind && plane.agent_id !== null ? [plane.agent_id] : [])));
    return [...agents].map((agentId) => ({ value: `${kind}:${agentId}`, kind, agentId }));
  };
  return [{ value: FUSED, kind: "fused", agentId: null }, ...each("agent"), ...each("weight")];
}

/**
 * The choice to show for `index`: the user's, or the fused map when no frame has that plane (a
 * share chosen in one run, then a run without shares), so the list never names another map.
 */
export function shownChoice(index: FeatureIndex | null, choice: PlaneChoice): PlaneChoice {
  return index && !planeChoices(index).some((item) => item.value === choice) ? FUSED : choice;
}

/** The plane of `frame` for `choice`; null when the frame has no such agent. */
export function pickPlane(frame: FeatureFrame, choice: PlaneChoice): FeaturePlane | null {
  return frame.planes.find((plane) => choiceOf(plane) === choice) ?? null;
}

/**
 * Stops of the colour ramp, dark to light. Lightness grows with the value at every step, so
 * the map reads in grey as well (colour is never the only cue: the legend states the range).
 */
export const RAMP: readonly (readonly [number, number, number])[] = [
  [48, 18, 59],
  [52, 94, 141],
  [33, 145, 140],
  [94, 201, 98],
  [253, 231, 37],
];

export function rampColour(byte: number): [number, number, number] {
  const at = (Math.min(255, Math.max(0, byte)) / 255) * (RAMP.length - 1);
  const low = Math.min(RAMP.length - 2, Math.floor(at));
  const t = at - low;
  const [a, b] = [RAMP[low], RAMP[low + 1]];
  return [0, 1, 2].map((i) => Math.round(a[i] + (b[i] - a[i]) * t)) as [number, number, number];
}

/** RGBA texels of one plane (row 0 first): the ramp colour, transparent where the byte is 0. */
export function planeTexels(bytes: Uint8Array, plane: FeaturePlane): Uint8Array {
  const cells = plane.rows * plane.cols;
  const texels = new Uint8Array(cells * 4);
  for (let cell = 0; cell < cells; cell += 1) {
    const byte = bytes[plane.offset + cell] ?? 0;
    const [r, g, b] = rampColour(byte);
    texels.set([r, g, b, byte === 0 ? 0 : 255], cell * 4);
  }
  return texels;
}

/** The legend's range in the network's own unit: 0 to scale × 255. */
export function legendText(plane: FeaturePlane): string {
  const top = plane.scale * 255;
  const range = top > 0 ? `0 to ${top.toPrecision(3)}` : "0 (no positive value)";
  const where = plane.kind === "fused" ? "the fused features" : "this agent's features before fusion";
  const lost = plane.non_finite > 0 ? ` ${plane.non_finite} cells were not finite and are drawn as 0.` : "";
  return `Mean absolute activation of ${where}, ${range}; darker is lower.${lost}`;
}

/**
 * The plane as a textured quad on the frame's rectangle. Row 0 is the texture's first row
 * (v = 0) and column 0 its first column, so a cell lands where the grid says it lies.
 */
export function buildFeatureMesh(frame: FeatureFrame, plane: FeaturePlane, texels: Uint8Array, opacity = 0.75): THREE.Mesh {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(frame.corners.flat(), 3));
  geometry.setAttribute("uv", new THREE.Float32BufferAttribute([0, 0, 1, 0, 0, 1, 1, 1], 2));
  geometry.setIndex([0, 1, 2, 2, 1, 3]);
  const texture = new THREE.DataTexture(texels, plane.cols, plane.rows, THREE.RGBAFormat);
  texture.magFilter = THREE.NearestFilter;
  texture.minFilter = THREE.NearestFilter;
  texture.needsUpdate = true;
  const material = new THREE.MeshBasicMaterial({
    map: texture,
    transparent: true,
    opacity,
    side: THREE.DoubleSide,
    depthWrite: false,
  });
  const mesh = new THREE.Mesh(geometry, material);
  mesh.name = "feature-map";
  mesh.renderOrder = 1;
  mesh.userData.plane = choiceOf(plane);
  return mesh;
}

/** Detaches every feature quad and frees its geometry, texture and material. */
export function disposeFeatureGroup(group: THREE.Group): void {
  for (const child of [...group.children]) {
    group.remove(child);
    if (child instanceof THREE.Mesh) {
      child.geometry.dispose();
      const material: unknown = child.material;
      if (material instanceof THREE.MeshBasicMaterial) {
        material.map?.dispose();
        material.dispose();
      }
    }
  }
}

/** A small cache of frames' bytes, bounded by bytes; the oldest go first. */
export function createPlanesCache(limitBytes = 32 * 1024 * 1024) {
  const held = new Map<string, Uint8Array>();
  let total = 0;
  return {
    get(key: string): Uint8Array | undefined {
      const found = held.get(key);
      if (found) {
        held.delete(key);
        held.set(key, found);
      }
      return found;
    },
    put(key: string, bytes: Uint8Array): void {
      if (held.has(key) || bytes.byteLength > limitBytes) return;
      held.set(key, bytes);
      total += bytes.byteLength;
      for (const [oldest, value] of held) {
        if (total <= limitBytes) break;
        held.delete(oldest);
        total -= value.byteLength;
      }
    },
    size(): number {
      return total;
    },
  };
}
