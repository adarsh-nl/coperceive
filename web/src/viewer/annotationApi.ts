// SPDX-License-Identifier: Apache-2.0
/**
 * The requests of Edit boxes: the annotation patch routes of the app's server
 * (docs/guides/annotation-patches.md, "In the app's server"). The server is the one writer:
 * every change is a POST that carries the number of log entries the viewer last read, and
 * a patch that has another number is answered 409 with nothing written.
 */
import { apiBase, authHeaders, errorDetail } from "../api/client";
import type { PatchEdit, PatchHistory, PatchList } from "./annotationEdit";
import type { CopySource, KeyframePair, PatchPlan } from "./annotationPropagate";
import type { PatchQueue, QueueAsk, ReviewMark } from "./annotationQueue";
import type { Accepted, SuggestAsk, Suggestions } from "./annotationSuggest";
import type { LibraryBasis, LibraryScene } from "./libraryRanking";

/** An answer: the body, or the HTTP status (0: the server could not be reached) and the reason. */
export type Answer<T> = { ok: true; body: T } | { ok: false; status: number; message: string };

export function patchesPath(sceneId: string, patchId?: string, tail?: string): string {
  const base = `/api/scenes/${encodeURIComponent(sceneId)}/patches`;
  if (patchId === undefined) return base;
  return `${base}/${encodeURIComponent(patchId)}${tail ? `/${tail}` : ""}`;
}

/** The headers of a change: the token, the request mark every POST needs, and JSON. */
export function changeHeaders(token: string): Record<string, string> {
  return { ...authHeaders(token), "X-Coperceive-Request": "1", "Content-Type": "application/json" };
}

function isHistory(value: unknown): value is PatchHistory {
  if (!value || typeof value !== "object") return false;
  const body = value as Record<string, unknown>;
  return (
    typeof body.patch_id === "string" &&
    typeof body.entries === "number" &&
    typeof body.edits_in_effect === "number" &&
    typeof body.undone === "number" &&
    Array.isArray(body.history)
  );
}

function isList(value: unknown): value is PatchList {
  if (!value || typeof value !== "object") return false;
  const body = value as Record<string, unknown>;
  return typeof body.available === "boolean" && Array.isArray(body.patches);
}

function isPlan(value: unknown): value is PatchPlan {
  if (!value || typeof value !== "object") return false;
  const body = value as Record<string, unknown>;
  return typeof body.entries === "number" && typeof body.category === "string" && Array.isArray(body.places);
}

function isSuggestions(value: unknown): value is Suggestions {
  if (!value || typeof value !== "object") return false;
  const body = value as Record<string, unknown>;
  return (
    typeof body.entries === "number" &&
    typeof body.boxes_sha256 === "string" &&
    typeof body.overlap === "number" &&
    Array.isArray(body.notes) &&
    Array.isArray(body.suggestions)
  );
}

function isQueue(value: unknown): value is PatchQueue {
  if (!value || typeof value !== "object") return false;
  const body = value as Record<string, unknown>;
  const counted = typeof body.entries_total === "number" && typeof body.gone_total === "number";
  return counted && typeof body.progress === "object" && body.progress !== null && Array.isArray(body.entries) && Array.isArray(body.gone);
}

function isBasis(value: unknown): value is LibraryBasis {
  if (!value || typeof value !== "object") return false;
  const body = value as Record<string, unknown>;
  return typeof body.scene === "string" && typeof body.thresholds === "string";
}

function isLibraryScene(value: unknown): value is LibraryScene {
  if (!value || typeof value !== "object") return false;
  const body = value as Record<string, unknown>;
  const counted = typeof body.score === "number" && typeof body.progress === "object" && body.progress !== null;
  return isBasis(body.basis) && typeof body.log_entries === "number" && (counted || typeof body.error === "string");
}

export async function ask<T>(path: string, init: RequestInit, valid: (value: unknown) => value is T): Promise<Answer<T>> {
  let response: Response;
  try {
    response = await fetch(`${apiBase()}${path}`, init);
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error);
    return {
      ok: false,
      status: 0,
      message: `The viewer could not reach the app's server (${reason}). Check that Coperceive is still running, then try again.`,
    };
  }
  if (!response.ok) {
    return { ok: false, status: response.status, message: await errorDetail(response) };
  }
  const body = (await response.json().catch(() => null)) as unknown;
  if (!valid(body)) {
    return { ok: false, status: response.status, message: "The server's answer was incomplete. Reload the viewer and try again." };
  }
  return { ok: true, body };
}

export function listPatches(sceneId: string, token: string): Promise<Answer<PatchList>> {
  return ask(patchesPath(sceneId), { headers: authHeaders(token) }, isList);
}

export function readHistory(sceneId: string, patchId: string, token: string): Promise<Answer<PatchHistory>> {
  return ask(patchesPath(sceneId, patchId, "history"), { headers: authHeaders(token) }, isHistory);
}

export function startPatch(sceneId: string, patchId: string, token: string): Promise<Answer<PatchHistory>> {
  const body = JSON.stringify({ patch_id: patchId });
  return ask(patchesPath(sceneId), { method: "POST", headers: changeHeaders(token), body }, isHistory);
}

/** Append one edit for a log of `expected` entries. */
export function appendEdit(
  sceneId: string,
  patchId: string,
  edit: PatchEdit,
  expected: number,
  token: string,
): Promise<Answer<PatchHistory>> {
  const body = JSON.stringify({ expected_entries: expected, ...edit });
  return ask(patchesPath(sceneId, patchId, "entries"), { method: "POST", headers: changeHeaders(token), body }, isHistory);
}

/** Append an undo or a redo for a log of `expected` entries. */
export function appendStep(
  sceneId: string,
  patchId: string,
  kind: "undo" | "redo",
  expected: number,
  token: string,
): Promise<Answer<PatchHistory>> {
  const body = JSON.stringify({ expected_entries: expected });
  return ask(patchesPath(sceneId, patchId, kind), { method: "POST", headers: changeHeaders(token), body }, isHistory);
}

/** The review queue of the scene with the patch applied. Nothing is written. */
export function readQueue(sceneId: string, patchId: string, asked: QueueAsk, token: string): Promise<Answer<PatchQueue>> {
  const query = new URLSearchParams({ unreviewed: String(asked.unreviewed), ...(asked.kind ? { kind: asked.kind } : {}) });
  return ask(`${patchesPath(sceneId, patchId, "queue")}?${query}`, { headers: authHeaders(token) }, isQueue);
}

/** Mark an entry of the queue as reviewed, or take its mark back, for a log of `expected` entries. */
export function appendReview(sceneId: string, patchId: string, mark: ReviewMark, expected: number, token: string): Promise<Answer<PatchHistory>> {
  const body = JSON.stringify({ expected_entries: expected, ...mark });
  return ask(patchesPath(sceneId, patchId, "reviews"), { method: "POST", headers: changeHeaders(token), body }, isHistory);
}

/** A route of the list of scenes to review, which can be asked without a patch (""). */
function libraryPath(sceneId: string, tail: string, patchId: string): string {
  const query = patchId === "" ? "" : `?${new URLSearchParams({ patch_id: patchId })}`;
  return `/api/scenes/${encodeURIComponent(sceneId)}/${tail}${query}`;
}

/** The score and the progress of one scene of the library. Nothing is written. */
export function readLibraryScene(sceneId: string, patchId: string, token: string, signal: AbortSignal): Promise<Answer<LibraryScene>> {
  return ask(libraryPath(sceneId, "review-progress", patchId), { headers: authHeaders(token), signal }, isLibraryScene);
}

/** What those numbers depend on now, to tell whether they are out of date. */
export function readLibraryBasis(sceneId: string, patchId: string, token: string, signal: AbortSignal): Promise<Answer<LibraryBasis>> {
  return ask(libraryPath(sceneId, "review-basis", patchId), { headers: authHeaders(token), signal }, isBasis);
}

/** What copying the box to the other agents would add; `keep` null: the server's rule for the
 *  dataset decides whether the copies keep the track id. Nothing is written. */
export function readCopyPlan(
  sceneId: string,
  patchId: string,
  source: CopySource,
  keep: boolean | null,
  token: string,
): Promise<Answer<PatchPlan>> {
  const query = new URLSearchParams({ agent_id: source.agent_id, time_us: String(source.time_us), ...source.box });
  if (keep !== null) query.set("keep_track_id", String(keep));
  return ask(`${patchesPath(sceneId, patchId, "copies")}?${query}`, { headers: authHeaders(token) }, isPlan);
}

/** What filling the track between the two keyframes would add. Nothing is written. */
export function readFillPlan(
  sceneId: string,
  patchId: string,
  pair: KeyframePair,
  token: string,
): Promise<Answer<PatchPlan>> {
  const query = new URLSearchParams({ ...pair, start_us: String(pair.start_us), end_us: String(pair.end_us) });
  return ask(`${patchesPath(sceneId, patchId, "fills")}?${query}`, { headers: authHeaders(token) }, isPlan);
}

/** Append the copies for `agents`, or the boxes of a fill, as one step for a log of `expected` entries. */
export function appendPlan(
  sceneId: string,
  patchId: string,
  what: { copies: CopySource & { agents: string[]; keep_track_id: boolean } } | { fills: KeyframePair },
  note: string,
  expected: number,
  token: string,
): Promise<Answer<PatchHistory>> {
  const [tail, fields] = "copies" in what ? (["copies", what.copies] as const) : (["fills", what.fills] as const);
  const body = JSON.stringify({ expected_entries: expected, ...fields, ...(note.trim() === "" ? {} : { note }) });
  return ask(patchesPath(sceneId, patchId, tail), { method: "POST", headers: changeHeaders(token), body }, isHistory);
}

/** What the run predicted for one output at the sample, and which of its boxes can be added.
 *  Nothing is written. */
export function readSuggestions(
  sceneId: string,
  patchId: string,
  asked: SuggestAsk,
  token: string,
): Promise<Answer<Suggestions>> {
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(asked)) if (value !== null) query.set(name, String(value));
  return ask(`${patchesPath(sceneId, patchId, "suggestions")}?${query}`, { headers: authHeaders(token) }, isSuggestions);
}

/** Append the accepted suggestions as one step for a log of `expected` entries. `digest` is the
 *  one the suggestions came with: a run that changed meanwhile is refused. */
export function acceptSuggestions(
  sceneId: string,
  patchId: string,
  asked: SuggestAsk,
  digest: string,
  accept: Accepted[],
  note: string,
  expected: number,
  token: string,
): Promise<Answer<PatchHistory>> {
  const fields = { ...asked, boxes_sha256: digest, accept, ...(note.trim() === "" ? {} : { note }) };
  const body = JSON.stringify({ expected_entries: expected, ...fields });
  return ask(patchesPath(sceneId, patchId, "suggestions"), { method: "POST", headers: changeHeaders(token), body }, isHistory);
}
