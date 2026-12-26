// SPDX-License-Identifier: Apache-2.0
/**
 * The requests of Edit boxes: the annotation patch routes of the app's server
 * (docs/guides/annotation-patches.md, "In the app's server"). The server is the one writer:
 * every change is a POST that carries the number of log entries the viewer last read, and
 * a patch that has another number is answered 409 with nothing written.
 */
import { apiBase, authHeaders, errorDetail } from "../api/client";
import type { PatchEdit, PatchHistory, PatchList } from "./annotationEdit";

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

async function ask<T>(path: string, init: RequestInit, valid: (value: unknown) => value is T): Promise<Answer<T>> {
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
