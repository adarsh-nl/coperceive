// SPDX-License-Identifier: Apache-2.0
/**
 * Copy and fill of Edit boxes: the wording and the small choices around a plan. Pure: no
 * React, no DOM, no fetch.
 *
 * Which boxes a copy or a fill adds, and why a place gets none, is always the server's
 * answer (coperceive/patches/plan.py, on propagate_to_agent and interpolate_track): nothing
 * here computes a box. Times are microseconds, spans are also given in seconds.
 */
import type { components } from "../api/schema";
import { editKeyOf, plural, withNote, type EditKey, type PatchEdit, type PatchHistory } from "./annotationEdit";
import type { FrameBox, FrameDocument, PatchKeyframe } from "./types";

export type PatchPlan = components["schemas"]["PatchPlan"];
/** The box a copy starts from, as the routes name it. */
export type CopySource = { agent_id: string; time_us: number; box: EditKey };
/** Two neighbouring keyframes of one agent's track, as the routes name them. */
export type KeyframePair = { agent_id: string; track_id: string; start_us: number; end_us: number };

type Names = ReadonlyMap<string, string>;
const named = (names: Names, agentId: string) => names.get(agentId) ?? agentId;

/**
 * Whether the frame shows the open patch with every entry the card has read. After an append
 * it does not until the sample is drawn again: its keyframes and boxes are the old ones. A
 * frame with more entries counts as drawn: someone else changed the patch, and the server's
 * answer to the next request says so.
 */
export function isDrawn(frame: FrameDocument | null, open: Pick<PatchHistory, "patch_id" | "entries">): boolean {
  const patch = frame?.patch;
  return patch !== undefined && patch.patch_id === open.patch_id && patch.entries >= open.entries;
}

/** Every two keyframes that follow each other on one agent's track, in the order given. Two
 *  marked boxes that share a track id at one sample are no pair: nothing lies between them. */
export function keyframePairs(marks: readonly PatchKeyframe[]): KeyframePair[] {
  const tracks = new Map<string, PatchKeyframe[]>();
  for (const mark of marks) {
    const key = JSON.stringify([mark.agent_id, mark.track_id]);
    tracks.set(key, [...(tracks.get(key) ?? []), mark]);
  }
  return [...tracks.values()].flatMap((track) => {
    const sorted = [...track]
      .sort((a, b) => a.time_us - b.time_us)
      .filter((mark, index, all) => mark.time_us !== all[index - 1]?.time_us);
    return sorted.slice(1).map((mark, index) => ({
      agent_id: mark.agent_id,
      track_id: mark.track_id,
      start_us: sorted[index]?.time_us ?? mark.time_us,
      end_us: mark.time_us,
    }));
  });
}

/** The pair to offer first: around the sample on screen, of the selected box's track if it can be. */
export function likelyPair(pairs: readonly KeyframePair[], selected: FrameBox | null, timeUs: number): number {
  const around = (pair: KeyframePair) => pair.start_us <= timeUs && timeUs <= pair.end_us;
  const own = (pair: KeyframePair) => pair.agent_id === selected?.agent_id && pair.track_id === selected.track_id;
  for (const fits of [(pair: KeyframePair) => own(pair) && around(pair), own, around]) {
    const index = pairs.findIndex(fits);
    if (index >= 0) return index;
  }
  return 0;
}

export function spanText(pair: KeyframePair): string {
  return `${pair.start_us} to ${pair.end_us} µs (${((pair.end_us - pair.start_us) / 1e6).toFixed(3)} s apart)`;
}

export function pairLabel(pair: KeyframePair, names: Names): string {
  return `Track ${pair.track_id} · ${named(names, pair.agent_id)} · ${spanText(pair)}`;
}

/** Whether the drawn box is a keyframe of the open patch: by its edit key, because two boxes of
 *  one agent and sample can share a track id. */
export function isKeyframe(frame: FrameDocument, box: FrameBox): boolean {
  const key = JSON.stringify(editKeyOf(box));
  return (frame.patch?.keyframes ?? []).some((mark) => JSON.stringify(mark.box) === key);
}

/** The edit that marks the box as a keyframe, or removes its mark. */
export function markEdit(frame: FrameDocument, box: FrameBox, note: string): PatchEdit | null {
  const key = editKeyOf(box);
  if (!key || !box.track_id) return null;
  const op = isKeyframe(frame, box) ? "clear_keyframe" : "keyframe";
  return withNote({ op, agent_id: box.agent_id, time_us: frame.time_us, box: key }, note);
}

export function copyTitle(source: CopySource, box: FrameBox, names: Names): string {
  const track = box.track_id ? ` ${box.track_id}` : "";
  return `Copy ${box.category || "box"}${track} of ${named(names, source.agent_id)} at ${source.time_us} µs to the other agents`;
}

export function fillTitle(pair: KeyframePair, names: Names): string {
  return `Fill track ${pair.track_id} of ${named(names, pair.agent_id)} from ${spanText(pair)}`;
}

/** The agents that get a box: those the plan can give one, without the ones left out. */
export function chosenPlaces(plan: PatchPlan, left: ReadonlySet<string>): PatchPlan["places"] {
  return plan.places.filter((place) => place.reason === null && !left.has(place.agent_id));
}

/** What will change, in one paragraph: how many boxes, of what, and how many places get none.
 *  A copy without a track id is not recognised as an object that the other agent already has. */
export function planSummary(plan: PatchPlan, count: number): string {
  const track = plan.track_id === null ? "without a track id" : `with track id ${plan.track_id}`;
  const adds =
    count === 0
      ? "Adds no box."
      : `Adds ${plural(count, "box", "boxes")} of class ${plan.category} ${track}, in one step of undo.`;
  const refused = plan.places.filter((place) => place.reason !== null).length;
  const none = refused === 0 ? "" : ` ${plural(refused, "place gets", "places get")} none, for the reason given.`;
  const second =
    plan.action === "copy" && plan.track_id === null && count > 0
      ? " An agent that already has this object under another id gets a second box: check the 3D view."
      : "";
  return `${adds}${none}${second} Nothing is written yet.`;
}
