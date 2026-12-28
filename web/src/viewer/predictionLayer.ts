import * as THREE from "three";
import { enableBloom } from "./bloom";
import {
  rowKey,
  type CooperativeView,
  type EvalPick,
  type PredictionRow,
  type RunTag,
} from "./predictionTypes";

/**
 * Prediction wires on the data layer, docs/spec/predictions.md §Colours and styles.
 * Style is the primary cue, colour the second; `below_threshold` shares the `ignored` style.
 */

/** The statuses of an evaluated run, each with its own toggle. */
export type StatusChip = "tp" | "fp" | "miss" | "ignored";

/** What a box is drawn as: its status, or `unscored` when it was compared with nothing. */
export type LineKind = StatusChip | "unscored";

export const STATUS_COLORS: Record<LineKind, number> = {
  tp: 0x1fa3a3,
  fp: 0xe0a431,
  miss: 0x8e6cef,
  ignored: 0x6b6b6b,
  unscored: 0x3e8ede,
};

export const STATUS_CHIPS: readonly StatusChip[] = ["tp", "fp", "miss", "ignored"];

/** The status word each chip and legend row shows; `ignored` also covers `below_threshold`. */
export const STATUS_WORDS: Record<LineKind, string> = {
  tp: "TP",
  fp: "FP",
  miss: "Miss",
  ignored: "Ignored",
  unscored: "Prediction, not evaluated",
};

export const COOPERATIVE_VIEWS: readonly CooperativeView[] = [
  "recovered",
  "lost_by_fusion",
  "only_other_agent",
  "nobody",
];

/** Dash and gap in metres (null is solid), line width relative to a ground-truth wire, opacity. */
export type LineStyle = { dash: readonly [number, number] | null; width: number; opacity: number };

export const STATUS_STYLES: Record<LineKind, LineStyle> = {
  tp: { dash: null, width: 1, opacity: 1 },
  fp: { dash: [0.6, 0.3], width: 1, opacity: 1 },
  miss: { dash: [0.15, 0.3], width: 1.5, opacity: 1 },
  ignored: { dash: null, width: 1, opacity: 0.5 },
  unscored: { dash: [1.2, 0.2], width: 1, opacity: 1 },
};

export function chipFor(status: string): StatusChip {
  if (status === "tp" || status === "fp" || status === "miss") {
    return status;
  }
  return "ignored";
}

/** The four named cooperative views a ground-truth row belongs to, docs/eval-spec.md §A.9. */
export function cooperativeViews(row: PredictionRow): CooperativeView[] {
  const single = row.status_single;
  const fused = row.status_fused;
  // Connected-agent additions under `connected_union` have no `(X, single)` status.
  const added = single === null && row.seen_by_other_gt === true && row.other_kind === null;
  if (typeof fused !== "string" || (typeof single !== "string" && !added)) {
    return [];
  }
  if (single === "ignored" || fused === "ignored") {
    return [];
  }
  const views: CooperativeView[] = [];
  const missedAlone = single === "miss" || added;
  if (missedAlone && fused === "tp") {
    views.push("recovered");
  }
  if (single === "tp" && fused === "miss") {
    views.push("lost_by_fusion");
  }
  if (missedAlone && row.other_agent_tp === true) {
    views.push("only_other_agent");
  }
  if (missedAlone && fused === "miss" && row.other_agent_tp !== true) {
    views.push("nobody");
  }
  return views;
}

export type LayerOptions = {
  showStatuses: ReadonlySet<StatusChip>;
  showSources: ReadonlySet<string>;
  cooperative: ReadonlySet<CooperativeView>;
  minScore: number;
  runTag: RunTag;
  runId: string;
};

export type LayerResult = {
  /** One `LineSegments` per status that has rows. */
  group: THREE.Group;
  /** Invisible pick meshes for the prediction rows drawn; `userData.evalPick` is the `EvalPick`. */
  picks: THREE.Group;
  /** Ground-truth rows with `pair_id` set, by `rowKey`: the frame draws those wires at 40% opacity. */
  dimmedGtKeys: Set<string>;
  /** Rows drawn per chip after the filters. */
  counts: Record<StatusChip, number>;
  /** Rows drawn that were compared with nothing. */
  unscored: number;
  /** Rows the filters kept, prediction and ground truth. */
  shown: number;
};

const PICK_MATERIAL = new THREE.MeshBasicMaterial({
  transparent: true,
  opacity: 0,
  depthWrite: false,
  colorWrite: false,
});
PICK_MATERIAL.userData.shared = true;

function emptyCounts(): Record<StatusChip, number> {
  return { tp: 0, fp: 0, miss: 0, ignored: 0 };
}

function materialFor(chip: LineKind): THREE.LineBasicMaterial {
  const style = STATUS_STYLES[chip];
  const color = STATUS_COLORS[chip];
  if (style.dash) {
    return new THREE.LineDashedMaterial({
      color,
      dashSize: style.dash[0],
      gapSize: style.dash[1],
      linewidth: style.width,
      transparent: style.opacity < 1,
      opacity: style.opacity,
    });
  }
  return new THREE.LineBasicMaterial({
    color,
    linewidth: style.width,
    transparent: style.opacity < 1,
    opacity: style.opacity,
  });
}

function segmentsFor(chip: LineKind, rows: readonly PredictionRow[], tag: RunTag): THREE.LineSegments {
  let floats = 0;
  for (const row of rows) {
    floats += row.lines.length - (row.lines.length % 6);
  }
  const positions = new Float32Array(floats);
  let cursor = 0;
  for (const row of rows) {
    const usable = row.lines.length - (row.lines.length % 6);
    positions.set(row.lines.slice(0, usable), cursor);
    cursor += usable;
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  geometry.computeBoundingSphere();
  const segments = new THREE.LineSegments(geometry, materialFor(chip));
  const style = STATUS_STYLES[chip];
  if (style.dash) {
    segments.computeLineDistances();
    if (tag === "B") {
      // Run B: the same colours with the dash pattern shifted by half a period.
      const half = (style.dash[0] + style.dash[1]) / 2;
      const distances = geometry.getAttribute("lineDistance");
      if (distances instanceof THREE.BufferAttribute) {
        for (let index = 0; index < distances.count; index += 1) {
          distances.setX(index, distances.getX(index) + half);
        }
        distances.needsUpdate = true;
      }
    }
  }
  segments.renderOrder = 2;
  segments.frustumCulled = false;
  segments.userData.chip = chip;
  segments.userData.runTag = tag;
  enableBloom(segments);
  return segments;
}

function pickFor(row: PredictionRow, pick: EvalPick): THREE.Mesh {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), PICK_MATERIAL);
  const [length, width, height] = row.size_lwh;
  mesh.scale.set(length ?? 1, width ?? 1, height ?? 1);
  const [x, y, z] = row.center;
  mesh.position.set(x ?? 0, y ?? 0, z ?? 0);
  mesh.quaternion.set(row.pose.qx, row.pose.qy, row.pose.qz, row.pose.qw);
  mesh.userData.evalPick = pick;
  return mesh;
}

/**
 * Builds the wires for one run's rows at one sample. A ground-truth row with `pair_id` set is not
 * drawn here (the frame already draws that wire) and comes back in `dimmedGtKeys`.
 */
export function buildPredictionObjects(rows: readonly PredictionRow[], options: LayerOptions): LayerResult {
  const group = new THREE.Group();
  const picks = new THREE.Group();
  const dimmedGtKeys = new Set<string>();
  const counts = emptyCounts();
  const buckets: Record<LineKind, PredictionRow[]> = { tp: [], fp: [], miss: [], ignored: [], unscored: [] };
  const gtByPair = new Map<number, PredictionRow>();
  for (const row of rows) {
    if (row.kind === "gt" && row.pair_id !== null) {
      gtByPair.set(row.pair_id, row);
    }
  }
  const cooperativeOk = (row: PredictionRow) =>
    options.cooperative.size === 0 || cooperativeViews(row).some((view) => options.cooperative.has(view));
  let shown = 0;
  for (const row of rows) {
    if (!options.showSources.has(row.source)) {
      continue;
    }
    if (row.kind === "gt") {
      if (!cooperativeOk(row)) {
        continue;
      }
      if (row.pair_id !== null) {
        dimmedGtKeys.add(rowKey(row));
        shown += 1;
        continue;
      }
      const chip = chipFor(row.status);
      if (!options.showStatuses.has(chip)) {
        continue;
      }
      buckets[chip].push(row);
      counts[chip] += 1;
      shown += 1;
      continue;
    }
    if (row.score !== null && row.score < options.minScore) {
      continue;
    }
    const chip = row.status === "unscored" ? row.status : chipFor(row.status);
    if (chip !== "unscored" && !options.showStatuses.has(chip)) {
      continue;
    }
    const gt = row.pair_id === null ? null : (gtByPair.get(row.pair_id) ?? null);
    if (options.cooperative.size > 0 && (!gt || !cooperativeOk(gt))) {
      continue;
    }
    buckets[chip].push(row);
    if (chip !== "unscored") {
      counts[chip] += 1;
    }
    shown += 1;
    picks.add(pickFor(row, { tag: options.runTag, runId: options.runId, row, gt }));
  }
  for (const chip of [...STATUS_CHIPS, "unscored"] as const) {
    if (buckets[chip].length > 0) {
      group.add(segmentsFor(chip, buckets[chip], options.runTag));
    }
  }
  return { group, picks, dimmedGtKeys, counts, unscored: buckets.unscored.length, shown };
}

/**
 * The score slider's range and step: 0 to 1, made wider in whole numbers when a prediction
 * of the sample or the score in use lies outside, because a detector's scores may be on
 * another scale (docs/spec/predictions.md, `score_note`).
 */
export function scoreRange(rows: readonly PredictionRow[], inUse: number): { min: number; max: number; step: number } {
  let min = 0;
  let max = 1;
  for (const score of [inUse, ...rows.map((row) => row.score)]) {
    if (score !== null && Number.isFinite(score)) {
      min = Math.min(min, Math.floor(score));
      max = Math.max(max, Math.ceil(score));
    }
  }
  return { min, max, step: 10 ** Math.max(-2, Math.floor(Math.log10(max - min)) - 2) };
}

function disposeObject(object: THREE.Object3D): void {
  if (object instanceof THREE.LineSegments || object instanceof THREE.Mesh) {
    object.geometry.dispose();
    const material: unknown = object.material;
    if (material instanceof THREE.Material && material.userData.shared !== true) {
      material.dispose();
    }
  }
}

/**
 * Detaches every child of `group` and frees its GPU resources; the shared pick material is kept.
 * A detached layer group keeps its own children, so adding it back re-uploads them.
 */
export function disposePredictionGroup(group: THREE.Group): void {
  for (const child of [...group.children]) {
    group.remove(child);
    child.traverse(disposeObject);
  }
}
