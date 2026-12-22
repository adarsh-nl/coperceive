// SPDX-License-Identifier: Apache-2.0
/**
 * Measure tool: geometry, state and wording. Pure: no three.js, no DOM.
 *
 * Every position is in the scene's world frame, in metres, with +Z up, so the numbers
 * are the same in every viewpoint. The screen is used only to decide which lidar point a
 * click meant (`nearestPointWithin`) and which boxes Tab offers (`tabOrder`).
 */
import { compareAgentIds } from "./agentPalette";
import { boxCenter, type PickRecord } from "./inspect";
import type { PredictionRow } from "./predictionTypes";
import type { FrameDocument } from "./types";

export type Vec3 = [number, number, number];

/** A click picks the lidar point drawn within this many CSS pixels of the pointer. */
export const PICK_TOLERANCE_PX = 8;

export type MeasureEnd = {
  kind: "box" | "prediction" | "point";
  /** World position when it was picked: a box's centre, or the lidar point. */
  world: Vec3;
  /** The agent that annotated the box, owns the prediction output, or recorded the point. */
  agentId: string | null;
  /** What was picked, for the card: "car 42", "car (prediction)", "lidar point". */
  what: string;
  /** Set only for a ground-truth box with a track id. Only such an end can follow time. */
  trackId: string | null;
};

/** The box Tab last offered, as the card announces it, and the sample it was offered at. */
export type Cursor = { key: string; what: string; agentId: string; at: number; of: number; timeUs: number | null };

export type MeasureState = {
  active: boolean;
  a: MeasureEnd | null;
  b: MeasureEnd | null;
  /** The sample the last end was picked at. An end without a track is only valid there. */
  timeUs: number | null;
  cursor: Cursor | null;
  /** Why the last measurement went away by itself; empty otherwise. */
  note: string;
  /** True from the pick of end B until the time changes: the result is then read out once, not at every sample. */
  announce: boolean;
};

export const MEASURE_OFF: MeasureState = { active: false, a: null, b: null, timeUs: null, cursor: null, note: "", announce: false };

export type Measurement = { distance3d: number; ground: number; height: number };

/** 3D distance, ground (XY) distance and height difference (B − A), in the units of the inputs. */
export function measure(a: Vec3, b: Vec3): Measurement {
  const [dx, dy, dz] = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
  return { distance3d: Math.hypot(dx, dy, dz), ground: Math.hypot(dx, dy), height: dz };
}

export function formatMetres2(value: number): string {
  return `${value.toFixed(2)} m`;
}

/** Two decimals with an explicit sign; a value that rounds to zero has none. */
export function formatSignedMetres2(value: number): string {
  const digits = Math.abs(value).toFixed(2);
  return Number(digits) === 0 ? "0.00 m" : `${value > 0 ? "+" : "−"}${digits} m`;
}

/** The three numbers as one sentence: read out once when end B is picked, and shown on the stage in full screen. */
export function resultText(result: Measurement): string {
  const [distance, ground] = [formatMetres2(result.distance3d), formatMetres2(result.ground)];
  return `3D distance ${distance}, ground distance ${ground}, height difference ${formatSignedMetres2(result.height)}.`;
}

export function boxEnd(pick: PickRecord): MeasureEnd {
  const what = pick.trackId ? `${pick.category} ${pick.trackId}` : pick.category;
  return { kind: "box", world: [...pick.center], agentId: pick.agentId, what, trackId: pick.trackId };
}

/** A drawn evaluation row (a prediction, or the run's copy of a ground-truth box). It never follows time. */
export function predictionEnd(row: Pick<PredictionRow, "kind" | "agent_id" | "category" | "cx" | "cy" | "cz">): MeasureEnd {
  const what = `${row.category} (${row.kind === "gt" ? "ground truth of the run" : "prediction"})`;
  return { kind: "prediction", world: [row.cx, row.cy, row.cz], agentId: row.agent_id, what, trackId: null };
}

export function pointEnd(world: Vec3, agentId: string | null): MeasureEnd {
  return { kind: "point", world, agentId, what: "lidar point", trackId: null };
}

/** Which agent's sweep holds point `index` of the merged cloud (the sweeps are concatenated in order). */
export function sweepOwner(sweeps: readonly { agentId: string; points: number }[] | undefined, index: number): string | null {
  let first = 0;
  for (const sweep of sweeps ?? []) {
    if (index < first + sweep.points) {
      return index >= first ? sweep.agentId : null;
    }
    first += sweep.points;
  }
  return null;
}

/** The first end that has no track, with its letter. */
function untracked(state: MeasureState): { letter: "A" | "B"; end: MeasureEnd } | null {
  if (state.a && state.a.trackId === null) return { letter: "A", end: state.a };
  return state.b && state.b.trackId === null ? { letter: "B", end: state.b } : null;
}

/** Nothing picked and nothing offered; measure mode itself stays as it is. */
export function cleared(state: MeasureState): MeasureState {
  if (!state.a && !state.b && !state.cursor && !state.note) return state;
  return { ...state, a: null, b: null, timeUs: null, cursor: null, note: "", announce: false };
}

/** The Measure button and the M key: on, or off with everything cleared. */
export function toggled(state: MeasureState): MeasureState {
  return state.active ? MEASURE_OFF : { ...MEASURE_OFF, active: true };
}

/**
 * The sample `timeUs` was drawn. Ends that are tracked boxes stay (their positions are
 * looked up per sample by `liveMeasure`). If any end has no track, the measurement only
 * described the sample it was made at, so it is cleared and the note says why. A box Tab
 * offered at another sample is no longer on offer: without a track id its key would name
 * whatever box now has that place. The same object comes back when nothing changes.
 */
export function advance(state: MeasureState, timeUs: number): MeasureState {
  const cursor = state.cursor && state.cursor.timeUs !== timeUs ? null : state.cursor;
  const moved = state.timeUs !== null && state.timeUs !== timeUs;
  const loose = moved ? untracked(state) : null;
  if (loose) {
    const note = `Measurement cleared because the time changed: end ${loose.letter} (${loose.end.what}) has no track to follow.`;
    return { ...state, a: null, b: null, timeUs: null, cursor, note, announce: false };
  }
  const announce = state.announce && !moved;
  return cursor === state.cursor && announce === state.announce ? state : { ...state, cursor, announce };
}

/** A pick at sample `timeUs`: end A, then end B; a third pick starts a new measurement. */
export function addEnd(state: MeasureState, end: MeasureEnd, timeUs: number | null): MeasureState {
  if (!state.active) return state;
  const now = timeUs === null ? state : advance(state, timeUs);
  const second = now.a !== null && now.b === null;
  return second ? { ...now, b: end, timeUs, note: "", announce: true } : { ...now, a: end, b: null, timeUs, note: "", announce: false };
}

/**
 * Enter on the box Tab offered: it becomes the next end if it is still one of `order`, the
 * boxes shown and in view now. An offer that went stale (the camera moved, a layer was
 * hidden) is dropped instead of picking a box the user cannot see outlined.
 */
export function pickOffered(state: MeasureState, order: readonly PickRecord[], timeUs: number | null): MeasureState {
  const key = state.cursor?.key;
  const pick = key === undefined ? undefined : order.find((item) => candidateKey(item) === key);
  if (pick) return addEnd(state, boxEnd(pick), timeUs);
  return state.cursor ? { ...state, cursor: null } : state;
}

/**
 * One press of Esc, after full screen has had its turn: a measurement (or the box Tab
 * offered) is cleared first; with nothing to clear, measure mode ends. Null means measure
 * mode is off and Esc belongs to whatever comes next (the split camera view).
 */
export function escaped(state: MeasureState): MeasureState | null {
  if (!state.active) return null;
  return state.a || state.b || state.cursor ? cleared(state) : MEASURE_OFF;
}

/** A tracked end is where its track's box is at `frame` (null without one); any other end stays put. */
function endAt(end: MeasureEnd, frame: FrameDocument | null): Vec3 | null {
  if (end.trackId === null || frame === null) return end.world;
  const box = frame.boxes.find((item) => item.agent_id === end.agentId && item.track_id === end.trackId);
  return box ? boxCenter(box) : null;
}

export type MeasureView = {
  a: Vec3 | null;
  b: Vec3 | null;
  result: Measurement | null;
  /** Says which tracked end has no box at this sample; empty when none is missing. */
  missing: string;
};

/** Where the ends are at `frame`, and the numbers when both are there. */
export function liveMeasure(state: MeasureState, frame: FrameDocument | null): MeasureView {
  const a = state.a ? endAt(state.a, frame) : null;
  const b = state.b ? endAt(state.b, frame) : null;
  const gone = state.a && !a ? `A (${state.a.what})` : state.b && !b ? `B (${state.b.what})` : "";
  const missing = gone ? `End ${gone} has no box at this sample. The numbers return when it does.` : "";
  return { a, b, result: a && b ? measure(a, b) : null, missing };
}

/** What happens to the measurement when the time changes, in words. */
export function followText(state: MeasureState): string {
  if (!state.a) return "";
  const loose = untracked(state);
  if (loose) {
    return `Fixed to this sample: it is cleared when the time changes, because end ${loose.letter} (${loose.end.what}) has no track.`;
  }
  return state.b
    ? "Both ends are tracked boxes, so the measurement follows them as the time changes."
    : "End A is a tracked box and follows its track as the time changes.";
}

export function hintText(state: MeasureState): string {
  const next = !state.a ? "set end A" : state.b ? "start a new measurement" : "set end B";
  return `Click a box or a lidar point to ${next}.`;
}

/** The one sentence of status: a tracked end without a box here, else what a time change does, else why the last measurement went. */
export function statusText(state: MeasureState, view: MeasureView): string {
  return view.missing || followText(state) || state.note;
}

/** The agent behind an end, with its display name. */
export function endAgentText(end: MeasureEnd, names: ReadonlyMap<string, string>): string {
  if (end.agentId === null) return "Agent unknown";
  const name = names.get(end.agentId) ?? end.agentId;
  return end.kind === "point" ? `Lidar of ${name}` : end.kind === "box" ? `Annotated by ${name}` : `Output of ${name}`;
}

/** Identity of a box for the Tab cycle: agent and track id, else agent and position in the frame. */
export function candidateKey(pick: PickRecord): string {
  return pick.trackId ? `${pick.agentId}|id|${pick.trackId}` : `${pick.agentId}|#${pick.index}`;
}

/** True when a world point is inside the view volume of a column-major view-projection matrix. */
export function inView(viewProjection: ArrayLike<number>, point: readonly number[]): boolean {
  const m = viewProjection as number[];
  const [x, y, z] = [point[0] ?? 0, point[1] ?? 0, point[2] ?? 0];
  const w = m[3]! * x + m[7]! * y + m[11]! * z + m[15]!;
  const cx = m[0]! * x + m[4]! * y + m[8]! * z + m[12]!;
  const cy = m[1]! * x + m[5]! * y + m[9]! * z + m[13]!;
  const cz = m[2]! * x + m[6]! * y + m[10]! * z + m[14]!;
  return w > 0 && Math.abs(cx) <= w && Math.abs(cy) <= w && Math.abs(cz) <= w;
}

/**
 * The boxes Tab steps through: those whose centre is in view, ordered by agent (the
 * scene's agent order, unknown agents last), then tracked boxes by track id (whole numbers
 * numerically, then the rest by code point), then untracked boxes by their place in the
 * frame. The order depends on the camera only through which boxes are in view, so a small
 * camera move does not reshuffle it.
 */
export function tabOrder(picks: readonly PickRecord[], agentIds: readonly string[], viewProjection: ArrayLike<number>): PickRecord[] {
  const rank = (agentId: string) => (agentIds.includes(agentId) ? agentIds.indexOf(agentId) : agentIds.length);
  return picks
    .filter((pick) => inView(viewProjection, pick.center))
    .sort((a, b) => {
      const byAgent = rank(a.agentId) - rank(b.agentId) || compareAgentIds(a.agentId, b.agentId);
      if (byAgent !== 0) return byAgent;
      if (a.trackId && b.trackId) return compareAgentIds(a.trackId, b.trackId) || a.index - b.index;
      if (a.trackId || b.trackId) return a.trackId ? -1 : 1;
      return a.index - b.index;
    });
}

/**
 * Tab (`delta` 1) or Shift+Tab (−1) from the box last offered, at sample `timeUs`. The cycle
 * has two ends and does not wrap: null means it is over (Tab after the last box, Shift+Tab
 * before the first or with no box offered, or no box in view), and the key then moves focus
 * to the next control as it does anywhere else, so the keyboard can leave the 3D view.
 */
export function stepCursor(order: readonly PickRecord[], cursor: Cursor | null, delta: 1 | -1, timeUs: number | null): Cursor | null {
  const from = cursor ? order.findIndex((pick) => candidateKey(pick) === cursor.key) : -1;
  const at = from < 0 ? (delta > 0 ? 0 : -1) : from + delta;
  const pick = at < 0 ? undefined : order[at];
  if (!pick) return null;
  return { key: candidateKey(pick), what: boxEnd(pick).what, agentId: pick.agentId, at: at + 1, of: order.length, timeUs };
}

export type PointHit = { index: number; world: Vec3; distancePx: number };

/**
 * The lidar point a click at (`x`, `y`) meant: the one drawn nearest to the pointer, no
 * farther than `tolerancePx`. Points within one pixel of that nearest distance count as
 * the same spot, and of those the one closest to the viewer wins (it is the one drawn on
 * top). `positions` holds world xyz triples; `viewProjection` is column-major (projection
 * × view); `width` and `height` are the canvas size in CSS pixels and (`x`, `y`) is
 * measured from its top-left corner. One pass over the cloud, with no allocation and no
 * division for a point that is out of reach.
 */
export function nearestPointWithin(
  positions: ArrayLike<number>,
  viewProjection: ArrayLike<number>,
  width: number,
  height: number,
  x: number,
  y: number,
  tolerancePx: number = PICK_TOLERANCE_PX,
): PointHit | null {
  const m = viewProjection as number[];
  const [m0, m1, m2, m3, m4, m5, m6, m7] = [m[0]!, m[1]!, m[2]!, m[3]!, m[4]!, m[5]!, m[6]!, m[7]!];
  const [m8, m9, m10, m11, m12, m13, m14, m15] = [m[8]!, m[9]!, m[10]!, m[11]!, m[12]!, m[13]!, m[14]!, m[15]!];
  const halfWidth = width / 2;
  const halfHeight = height / 2;
  // The pointer and the tolerance in normalised device coordinates. A point is in reach when
  // |clip − pointer × w| <= tolerance × w, which needs no division, so the points that are
  // nowhere near the pointer (nearly all of them) cost two dot products and a comparison.
  const pointerX = x / halfWidth - 1;
  const pointerY = 1 - y / halfHeight;
  const reachX = tolerancePx / halfWidth;
  const reachY = tolerancePx / halfHeight;
  const near: number[] = []; // index, squared pixel distance, depth: three numbers per point in reach
  for (let index = 0, offset = 0; offset + 2 < positions.length; index += 1, offset += 3) {
    const px = positions[offset]!;
    const py = positions[offset + 1]!;
    const pz = positions[offset + 2]!;
    const w = m3 * px + m7 * py + m11 * pz + m15;
    if (!(w > 0)) continue; // behind the viewer
    const ex = m0 * px + m4 * py + m8 * pz + m12 - pointerX * w;
    if (ex > reachX * w || ex < -reachX * w) continue;
    const ey = m1 * px + m5 * py + m9 * pz + m13 - pointerY * w;
    if (ey > reachY * w || ey < -reachY * w) continue;
    const squared = ((ex / w) * halfWidth) ** 2 + ((ey / w) * halfHeight) ** 2;
    const depth = m2 * px + m6 * py + m10 * pz + m14;
    // Outside the circle, or nearer than the near plane or beyond the far plane: not a drawn point in reach.
    if (!(squared <= tolerancePx * tolerancePx) || depth < -w || depth > w) continue;
    near.push(index, squared, w);
  }
  let nearest = Infinity;
  for (let at = 0; at < near.length; at += 3) {
    nearest = Math.min(nearest, Math.sqrt(near[at + 1]!));
  }
  let best = -1;
  for (let at = 0; at < near.length; at += 3) {
    if (Math.sqrt(near[at + 1]!) <= nearest + 1 && (best < 0 || near[at + 2]! < near[best + 2]!)) best = at;
  }
  if (best < 0) return null;
  const index = near[best]!;
  const world: Vec3 = [positions[index * 3]!, positions[index * 3 + 1]!, positions[index * 3 + 2]!];
  return { index, world, distancePx: Math.sqrt(near[best + 1]!) };
}
