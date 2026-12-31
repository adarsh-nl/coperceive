// SPDX-License-Identifier: Apache-2.0
/**
 * The CSV files of the Failures section (docs/viewer.md, "Failures"): the rows and the
 * groups on screen, with the request they answer. Numbers are written as the route gave
 * them, not as the section rounds them.
 */
import { listRows, type FailureMinerView, type FailuresRequest } from "./failures";
import { csvField } from "./payloadSizes";

export type FailuresTable = "list" | "groups";
type Cells = readonly (string | number | null)[];

/** The run and the request, the same on every line, then the row. */
export const LIST_COLUMNS = [
  "run_id", "list", "against", "against_without_agent", "ranked_by", "edges", "weights", "top", "total",
  "rank", "frame_id", "scene_id", "time_us", "agent_id", "source", "value", "badness", "reference", "tags", "object_ids",
] as const;

export const GROUP_COLUMNS = ["run_id", "cause", "needs", "unit", "edges", "weights", "bucket", "misses", "false_positives", "badness", "frames"] as const;

/** What `value` measures in each list; the plain ranking and a tag list rank by the frame's badness. */
const RANKED_BY: Readonly<Record<string, string>> = {
  bucket: "badness in the bucket",
  "fusion-worse": "fused badness minus single badness",
  "run-delta": "badness minus the other run's badness",
};

const csv = (rows: readonly Cells[]): string => `${rows.map((row) => row.map(csvField).join(",")).join("\r\n")}\r\n`;

/** The list as `--list` names it; `ranking` and `run-delta` for the two lists that flag does not name. */
function listName({ failures: { list } }: FailureMinerView): string {
  if (!list) return "ranking";
  return list.selector === null ? list.name : `${list.name}:${list.selector}`;
}

const edgesOf = (view: FailureMinerView, cause: string): string | null => view.failures.groups?.causes[cause]?.edges?.join(";") ?? null;

/** The weights sent, on one line (JSON has no line break inside a text); empty for the defaults. */
const weightsOf = (request: FailuresRequest): string => request.weights.replace(/\s*[\r\n]\s*/g, " ");

/** The list shown, one line per row in its order. `request` is the one `view` answers. */
export function listCsv(view: FailureMinerView, request: FailuresRequest): string {
  const doc = view.failures;
  const list = doc.list;
  const asked: Cells = [
    doc.run_id,
    listName(view),
    list?.against ?? null,
    view.against_without_agent,
    RANKED_BY[list?.name ?? ""] ?? "badness",
    list?.name === "bucket" ? edgesOf(view, list.selector?.split("=")[0] ?? "") : null,
    weightsOf(request),
    request.top,
    list ? list.total : (doc.totals?.frames ?? null),
  ];
  const rows = listRows(doc).map((row) => {
    const place = [row.rank, row.frame_id, row.scene_id, row.time_us, row.agent_id, row.source];
    return [...asked, ...place, row.value, row.badness, row.reference, row.tags.join(";"), row.object_ids.join(";")];
  });
  return csv([LIST_COLUMNS, ...rows]);
}

/** Every bucket of every table shown, in the order shown. `request` is the one `view` answers. */
export function groupsCsv(view: FailureMinerView, request: FailuresRequest): string {
  const { run_id, groups } = view.failures;
  const rows = Object.entries(groups?.causes ?? {}).flatMap(([cause, { needs, unit, buckets }]) =>
    buckets.map((item) => [run_id, cause, needs, unit, edgesOf(view, cause), weightsOf(request), item.bucket, item.misses, item.false_positives, item.badness, item.frames]),
  );
  return csv([GROUP_COLUMNS, ...rows]);
}

/**
 * `failures-<run>-<list or "groups">.csv`. Every system takes the name: ASCII letters,
 * digits, `.`, `_` and `-` only, at most 60 characters of each part, and the fixed start
 * keeps a run id from making a hidden file or a device name such as `con`.
 */
export function failuresFileName(view: FailureMinerView, table: FailuresTable): string {
  const against = view.failures.list?.against;
  const what = table === "groups" ? "groups" : `${listName(view)}${against ? `-vs-${against}` : ""}`;
  const part = (text: string) => text.replace(/[^A-Za-z0-9._-]+/g, "_").slice(0, 60);
  return `failures-${part(view.failures.run_id)}-${part(what)}.csv`;
}
