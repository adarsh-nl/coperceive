// SPDX-License-Identifier: Apache-2.0
/**
 * The failure miner in the viewer (docs/viewer.md, "Failures"): the request the Failures
 * section sends to `GET /api/predictions/{run}/failures`, the rows it lists and where a row
 * opens. The ranking, the groups and the lists are those of
 * `coperceive eval failures --from-scores`, made on the server; nothing here scores a frame.
 */
import { outputKey } from "./predictionTypes";
import type { ViewLocation } from "./viewLocation";

export const CAUSES = ["distance", "occlusion", "agents", "class", "pose_disagreement", "timing_gap"] as const;
export type Cause = (typeof CAUSES)[number];

/** Measured on each evaluated scene's pose and box tables, which the server then reads (never its points). */
export const SCENE_CAUSES: readonly Cause[] = ["pose_disagreement", "timing_gap"];

export const CAUSE_LABELS: Readonly<Record<Cause, string>> = {
  distance: "Distance",
  occlusion: "Occlusion",
  agents: "Agents labelling the object",
  class: "Class",
  pose_disagreement: "Pose disagreement",
  timing_gap: "Timing gap",
};

/** The rule tags of `eval failures`, in its order. */
export const TAGS = [
  "missed_vru",
  "ghost_box",
  "duplicate_boxes",
  "localisation_error",
  "far_range_miss",
  "occluded_miss",
  "fusion_disagreement",
  "latency_sensitive",
] as const;

/** The `--<word>-bins` flags, the cause each one bins, and its default edges. */
export const BINS = {
  distance: { cause: "distance", unit: "m", defaults: "0,30,50" },
  visibility: { cause: "occlusion", unit: "visibility fraction", defaults: "0.2,0.6" },
  pose: { cause: "pose_disagreement", unit: "m", defaults: "0,0.1,1" },
  timing: { cause: "timing_gap", unit: "ms", defaults: "0,1,50" },
} as const satisfies Record<string, { cause: Cause; unit: string; defaults: string }>;
export type BinWord = keyof typeof BINS;
const BIN_WORDS = Object.keys(BINS) as BinWord[];

export type ListChoice =
  | { kind: "ranking" }
  | { kind: "tag"; tag: string }
  | { kind: "bucket"; cause: Cause; bucket: string }
  | { kind: "fusion-worse" }
  | { kind: "run-delta"; against: string };

export type FailuresRequest = {
  runId: string;
  causes: readonly Cause[];
  list: ListChoice;
  top: number;
  /** Edges as typed, by flag word; "" or absent keeps the default. */
  bins: Partial<Record<BinWord, string>>;
  /** The JSON text of a weights file; "" for the documented defaults. */
  weights: string;
};

/** The first request of a run: the four stored-score causes and the 20 worst frames. */
export function defaultRequest(runId: string): FailuresRequest {
  return { runId, causes: ["distance", "occlusion", "agents", "class"], list: { kind: "ranking" }, top: 20, bins: {}, weights: "" };
}

/**
 * The request as the server takes it: causes once each in their order; a bucket list
 * whose cause is not grouped becomes the plain ranking (the server would refuse it); bins
 * of a cause that is not grouped, and blank bins, are left out; weights trimmed.
 */
export function cleanRequest(request: FailuresRequest): FailuresRequest {
  const causes = CAUSES.filter((cause) => request.causes.includes(cause));
  const list: ListChoice = request.list.kind === "bucket" && !causes.includes(request.list.cause) ? { kind: "ranking" } : request.list;
  const bins: Partial<Record<BinWord, string>> = {};
  for (const word of BIN_WORDS) {
    const value = request.bins[word]?.trim() ?? "";
    if (value !== "" && causes.includes(BINS[word].cause)) bins[word] = value;
  }
  return { ...request, causes, list, bins, weights: request.weights.trim() };
}

/** The `--list` value of a list, null for the ranking and for the two-run list (`--against`). */
export function listFlag(list: ListChoice): string | null {
  if (list.kind === "tag") return `tag:${list.tag}`;
  if (list.kind === "bucket") return `bucket:${list.cause}=${list.bucket}`;
  return list.kind === "fusion-worse" ? "fusion-worse" : null;
}

/** The flags of a request by their names in the route's query, in the command's order. */
function flagPairs(request: FailuresRequest): [string, string][] {
  const clean = cleanRequest(request);
  const pairs: [string, string][] = [["top", String(clean.top)]];
  if (clean.causes.length > 0) pairs.push(["group_by", clean.causes.join(",")]);
  const named = listFlag(clean.list);
  if (named !== null) pairs.push(["named_list", named]);
  if (clean.list.kind === "run-delta") pairs.push(["against", clean.list.against]);
  for (const word of BIN_WORDS) {
    const value = clean.bins[word];
    if (value !== undefined) pairs.push([`${word}_bins`, value]);
  }
  if (clean.weights !== "") pairs.push(["weights", clean.weights]);
  return pairs;
}

export function failuresPath(request: FailuresRequest): string {
  return `/api/predictions/${encodeURIComponent(request.runId)}/failures?${new URLSearchParams(flagPairs(request)).toString()}`;
}

// --- the answer --------------------------------------------------------------------------

type Place = { scene_id: string; time_us: number; agent_id: string; source: string };
export type FailureFrame = Place & { rank: number; badness: number; tags: string[]; object_ids: string[] };
export type FailureListRow = Place & {
  rank: number;
  frame_id: string;
  value: number;
  badness: number;
  reference: number | null;
  tags: string[];
  object_ids: string[];
};
export type FailureBucket = { bucket: string; misses: number; false_positives: number; badness: number; frames: number };
export type FailureCause = { needs: string; unit: string | null; edges: number[] | null; buckets: FailureBucket[] };
export type FailureListSummary = {
  compared_frames: number;
  worse: number;
  better: number;
  unchanged: number;
  outputs_only_here: number;
  outputs_only_in_reference: number;
};
export type FailureList = {
  name: string;
  selector: string | null;
  description: string;
  against: string | null;
  total: number;
  summary: FailureListSummary | null;
  rows: FailureListRow[];
};
export type FailuresDocument = {
  format: "coperceive-failures";
  format_version: number;
  run_id: string;
  weights: Record<string, unknown>;
  frames: FailureFrame[];
  distance_source?: string | null;
  totals?: { frames: number; failing_frames: number; misses: number; false_positives: number; badness: number };
  groups?: { by: string[]; run_perturbation: Record<string, unknown> | null; causes: Record<string, FailureCause> };
  list?: FailureList;
};
export type FailureMinerView = { failures: FailuresDocument; notes: string[]; against_without_agent: string | null };

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

const isNumber = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const isStrings = (value: unknown): boolean => Array.isArray(value) && value.every((item) => typeof item === "string");

function isPlace(value: unknown): value is Place & Record<string, unknown> {
  return (
    isObject(value) &&
    typeof value.scene_id === "string" &&
    Number.isSafeInteger(value.time_us) &&
    typeof value.agent_id === "string" &&
    typeof value.source === "string" &&
    isNumber(value.rank) &&
    isNumber(value.badness) &&
    isStrings(value.tags) &&
    isStrings(value.object_ids)
  );
}

function isList(value: unknown): value is FailureList {
  return (
    isObject(value) &&
    typeof value.name === "string" &&
    typeof value.description === "string" &&
    isNumber(value.total) &&
    Array.isArray(value.rows) &&
    value.rows.every((row) => isPlace(row) && typeof row.frame_id === "string" && isNumber(row.value))
  );
}

function isCause(value: unknown): value is FailureCause {
  return (
    isObject(value) &&
    Array.isArray(value.buckets) &&
    value.buckets.every(
      (item) => isObject(item) && typeof item.bucket === "string" && isNumber(item.misses) && isNumber(item.false_positives) && isNumber(item.badness) && isNumber(item.frames),
    )
  );
}

/** A well-formed answer of the route; a partial body is refused, never shown in part. */
export function isFailureMinerView(value: unknown): value is FailureMinerView {
  if (!isObject(value) || !isStrings(value.notes) || !isObject(value.failures)) return false;
  const against = value.against_without_agent;
  const doc = value.failures;
  return (
    (against === null || typeof against === "string") &&
    doc.format === "coperceive-failures" &&
    typeof doc.run_id === "string" &&
    Array.isArray(doc.frames) &&
    doc.frames.every(isPlace) &&
    (doc.list === undefined || isList(doc.list)) &&
    (doc.groups === undefined || (isObject(doc.groups) && isObject(doc.groups.causes) && Object.values(doc.groups.causes).every(isCause)))
  );
}

/** `frame:<scene>:<agent>:<source>:<time_us>`, the run-independent id `eval failures` gives a frame. */
export function frameId(place: Place): string {
  return `frame:${place.scene_id}:${place.agent_id}:${place.source}:${place.time_us}`;
}

/** The rows shown: the named list's, else the ranking's, whose value is the frame's badness. */
export function listRows(doc: FailuresDocument): FailureListRow[] {
  if (doc.list) return doc.list.rows;
  return doc.frames.map((frame) => ({ ...frame, frame_id: frameId(frame), value: frame.badness, reference: null }));
}

/**
 * Where a row opens: its scene at its time, this run with the row's output, and for a
 * two-run list the other run as the compared run.
 */
export function rowPlace(doc: FailuresDocument, row: FailureListRow): ViewLocation {
  const place: ViewLocation = { scene: row.scene_id, timeUs: row.time_us, predictions: doc.run_id, output: outputKey(row.agent_id, row.source) };
  if (doc.list?.name === "run-delta" && doc.list.against) place.compare = doc.list.against;
  return place;
}

/** The note for a failed request: what happened, and what the user can do. */
export function failuresFailure(runId: string, detail: string): string {
  const said = detail.trim().replace(/[.\s]*$/, "") || "the request failed";
  return `Could not list the failures of run ${runId}: ${said}. Choose Show list to ask again, or change the request; if it fails again, check that the run is evaluated (coperceive eval run) and that the server is still running.`;
}
