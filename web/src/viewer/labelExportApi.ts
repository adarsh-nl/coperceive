// SPDX-License-Identifier: Apache-2.0
/** The requests of Export labels (docs/guides/annotation-patches.md, "In the app's server"). */
import { authHeaders } from "../api/client";
import { ask, changeHeaders, patchesPath, type Answer } from "./annotationApi";
import type { ExportFields, LabelExportView } from "./labelExport";

function isView(value: unknown): value is LabelExportView {
  if (!value || typeof value !== "object") return false;
  const body = value as Record<string, unknown>;
  return typeof body.entries === "number" && Array.isArray(body.params) && typeof body.run === "object";
}

/** What the format holds and how the last check or export went. */
export function readLabelExport(sceneId: string, patchId: string, token: string): Promise<Answer<LabelExportView>> {
  return ask(patchesPath(sceneId, patchId, "label-export"), { headers: authHeaders(token) }, isView);
}

/** Start a check, which writes nothing, or the export, for a log of `expected` entries. */
export function startLabelExport(
  sceneId: string,
  patchId: string,
  fields: ExportFields,
  what: { write: boolean; leaveOut: boolean },
  expected: number,
  token: string,
): Promise<Answer<LabelExportView>> {
  const body = JSON.stringify({ expected_entries: expected, write: what.write, leave_out: what.leaveOut, ...fields });
  return ask(patchesPath(sceneId, patchId, "label-export"), { method: "POST", headers: changeHeaders(token), body }, isView);
}
