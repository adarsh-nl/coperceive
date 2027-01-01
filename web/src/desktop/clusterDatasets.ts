// SPDX-License-Identifier: Apache-2.0
/**
 * Cluster datasets client, types, and pure helpers.
 *
 * Implements the contract defined in `docs/datasets/cluster-datasets.md`
 * (schemas: `coperceive-cluster-detect-1`, `coperceive-cluster-index-1`,
 * `coperceive-cluster-scene-status-1`, `coperceive-cluster-dataset-cache-1`).
 */

import { errorDetails } from "./errors.ts";
import type { ClusterVersionStatus } from "./hpc.ts";

export type { ClusterVersionStatus };

export function isTauriEnvironment(): boolean {
  return (
    typeof window !== "undefined" &&
    Boolean((window as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__)
  );
}

type InvokeFn = <T>(cmd: string, args?: Record<string, unknown>) => Promise<T>;

let testInvokeMock: InvokeFn | null = null;

export function _setInvokeForTesting(fn: InvokeFn | null): void {
  testInvokeMock = fn;
}

async function tauriInvoke<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  if (testInvokeMock) {
    return await testInvokeMock<T>(cmd, args);
  }
  const { invoke } = await import("@tauri-apps/api/core");
  return await invoke<T>(cmd, args);
}

/**
 * Invoke a Tauri command through the same seam as this module's own calls, so
 * other wrappers (`remoteScan` in local.ts) answer to `_setInvokeForTesting` too.
 */
export async function invokeTauri<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  return await tauriInvoke<T>(cmd, args);
}

type ListenFn = <T>(event: string, handler: (payload: T) => void) => Promise<() => void>;

let testListenMock: ListenFn | null = null;

/** Test seam for `listenTauri`: the tests' bare `__TAURI_INTERNALS__` cannot listen. */
export function _setListenForTesting(fn: ListenFn | null): void {
  testListenMock = fn;
}

let requestCounter = 0;

/**
 * A fresh id for one cancellable cluster command (`remote_scan`, `dataset_index`,
 * `dataset_detect`):
 * its progress events carry it, `cancel_cluster_command` names it, and a reply
 * for an id that is no longer the latest is ignored. `crypto.randomUUID` where
 * the page has it, else a time, counter and random suffix.
 */
export function newRequestId(): string {
  const cryptoApi = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto;
  if (cryptoApi && typeof cryptoApi.randomUUID === "function") {
    try {
      return cryptoApi.randomUUID();
    } catch {
      // Not a secure context: fall through to the local id.
    }
  }
  requestCounter += 1;
  return `req-${Date.now().toString(36)}-${requestCounter.toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

/**
 * Stop a running cluster command: the app kills its local ssh. Idempotent; an
 * id that already finished (or never existed) is fine.
 */
export async function cancelClusterCommand(requestId: string): Promise<void> {
  if (isTauriEnvironment()) {
    await tauriInvoke<void>("cancel_cluster_command", { requestId });
  }
}

/**
 * How the cluster's coperceive compares with this app. Cached per server for
 * the app session; `refresh` reads it again. Null outside the desktop app.
 * Callers never wait on it before doing anything else: it only adds a warning.
 */
export async function clusterCoperceiveStatus(
  profileId: string,
  refresh: boolean,
): Promise<ClusterVersionStatus | null> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<ClusterVersionStatus>("cluster_coperceive_status", { profileId, refresh });
  }
  return null;
}

/**
 * The fixed start of the paragraph that says an error may come from the
 * cluster's (older) coperceive. The app's Rust side appends it to errors from
 * the cluster and sends the same paragraph as the status's `hint`; this module
 * appends that `hint` to per-scene index errors, so both read the same.
 * Matching on it keeps the hint from being added twice and lets the view show
 * it visibly.
 */
export const VERSION_HINT_MARKER = "This may come from the cluster's coperceive";

function fallbackVersionMessage(status: ClusterVersionStatus): string {
  if (status.verdict === "older") {
    return `The cluster's coperceive is ${status.found ?? "an older version"}, older than this app (${status.appVersion}).`;
  }
  if (status.verdict === "unversioned") {
    return `The cluster's coperceive reports no release version${status.found ? ` (${status.found})` : ""}; this app is ${status.appVersion}.`;
  }
  return `The cluster's coperceive version could not be read; this app is ${status.appVersion}.`;
}

/**
 * The warning to show for the cluster's coperceive, or null when it is the
 * same as or newer than this app. `command` is only the runnable update
 * command (what Copy copies; empty when there is none, so no Copy is shown);
 * `note` is the plain text that goes with it (where to run it, or what to do
 * for a container), never copied.
 */
export function versionWarning(
  status: ClusterVersionStatus | null | undefined,
): { message: string; command: string; note: string } | null {
  if (!status) return null;
  if (status.verdict !== "older" && status.verdict !== "unversioned" && status.verdict !== "unreadable") {
    return null;
  }
  const message = status.message?.trim() || fallbackVersionMessage(status);
  const note = typeof status.updateNote === "string" ? status.updateNote.trim() : "";
  return { message, command: (status.update ?? "").trim(), note };
}

/**
 * Whether the warning offers "Update on the cluster…": the copy is a git checkout in a
 * known folder, the profile runs it as `<python> -m coperceive` (its update command has
 * no note), and this app is a final release such as 0.2.0. A pre-release, development or
 * local build (0.2.0-rc.1, 0.2.0.dev0, 0.2.0+abc) is not offered: the project's release
 * tags name final releases. The app's read-only check decides the rest, including
 * whether the tag is published, before anything can run.
 */
export function canUpdateOnCluster(status: ClusterVersionStatus | null | undefined): boolean {
  const warning = versionWarning(status);
  return Boolean(
    warning &&
      status?.install.kind === "git_checkout" &&
      status.install.location &&
      warning.command &&
      !warning.note &&
      /^\d+(\.\d+)*$/.test(status.appVersion.trim()),
  );
}

/** Why the check refuses an update, or "ready" (`cluster_update::PrecheckOutcome`). */
export type ClusterUpdateOutcome =
  | "ready"
  | "no_answer"
  | "not_a_checkout"
  | "status_unreadable"
  | "changes"
  | "unknown_commit"
  | "no_origin"
  | "tag_missing"
  | "remote_unreachable";

/** What the read-only check found (`cluster_update_check`); camelCase, as Rust sends it. */
export interface ClusterUpdateCheck {
  outcome: ClusterUpdateOutcome;
  /** Why nothing may run, with what to do; empty when ready. */
  message: string;
  installKind: ClusterVersionStatus["install"]["kind"];
  location: string;
  /** Where the checkout is now ("on branch main at 0123abc"); empty when not known. */
  current: string;
  found: string | null;
  appVersion: string;
  tag: string;
  /** The exact command the dialog shows and the update runs. */
  command: string;
}

/** How an update ended (`cluster_update_run`): the version read again, and what to say. */
export interface ClusterUpdateDone {
  status: ClusterVersionStatus | null;
  message: string;
}

/**
 * The read-only check of the server's checkout and the exact update command, for the
 * confirmation dialog. Changes nothing; `cancelClusterCommand(requestId)` stops it.
 */
export async function clusterUpdateCheck(profileId: string, requestId: string): Promise<ClusterUpdateCheck> {
  if (!isTauriEnvironment()) throw new Error("The cluster copy can be updated only from the desktop app.");
  return await tauriInvoke<ClusterUpdateCheck>("cluster_update_check", { profileId, requestId });
}

/**
 * Run the update the user confirmed: `command` is the text the dialog showed, and the
 * app refuses anything else. Output lines arrive as progress events of kind "update";
 * `cancelClusterCommand(requestId)` stops it. Call it only from the dialog's confirm.
 */
export async function clusterUpdateRun(
  profileId: string,
  command: string,
  requestId: string,
): Promise<ClusterUpdateDone> {
  if (!isTauriEnvironment()) throw new Error("The cluster copy can be updated only from the desktop app.");
  return await tauriInvoke<ClusterUpdateDone>("cluster_update_run", { profileId, command, requestId });
}

/**
 * The hint paragraph for errors from the cluster, or null when the version
 * gives no reason for one. It is the status's own `hint` (the paragraph the
 * Rust side appends to errors, word for word) when that starts with the
 * marker; the web words it itself only when the status carries no usable
 * `hint` (an app build that does not send one).
 */
export function versionHint(status: ClusterVersionStatus | null | undefined): string | null {
  const warning = versionWarning(status);
  if (!warning || !status) return null;
  const fromApp = typeof status.hint === "string" ? status.hint.trim() : "";
  if (fromApp.startsWith(VERSION_HINT_MARKER)) return fromApp;
  const note = warning.note ? ` (${warning.note})` : "";
  const update = warning.command
    ? ` Update it with: ${warning.command}${note}`
    : warning.note
      ? ` To update it: ${warning.note}`
      : "";
  return `${VERSION_HINT_MARKER}, not from the data: ${warning.message}${update}`;
}

/** `text` with the version hint as its final paragraph; never added twice. */
export function withVersionHint(text: string, status: ClusterVersionStatus | null | undefined): string {
  const hint = versionHint(status);
  if (!hint || text.includes(VERSION_HINT_MARKER)) return text;
  return text.trim() ? `${text.trimEnd()}\n\n${hint}` : hint;
}

/**
 * Split an error into its own text and the version hint paragraph, so the
 * hint is shown in full and not folded under a "Details" toggle.
 */
export function splitVersionHint(text: string): { error: string; hint: string | null } {
  const at = text.indexOf(VERSION_HINT_MARKER);
  if (at < 0) return { error: text, hint: null };
  return { error: text.slice(0, at).trim(), hint: text.slice(at).trim() };
}

/** The Tauri event that carries one progress line of a running cluster command. */
export const CLUSTER_PROGRESS_EVENT = "cluster-command-progress";

/**
 * One progress line of a running cluster command (`coperceive-progress-1`),
 * as the app forwards it: the request it belongs to, the command kind, the
 * event name, the app's elapsed time, and the line's own fields.
 */
export interface ClusterCommandProgress {
  requestId: string;
  kind: "scan" | "index" | string;
  /**
   * "started", "loading", "listing", "scenes", "scene", "checking" (or "result");
   * "plain" is the app's own event when it reran an index without progress for
   * an older cluster build.
   */
  event: string;
  elapsedMs?: number;
  /** loading: seconds spent importing the command's modules. */
  elapsed_s?: number;
  /** scenes / scene: how many scenes the split holds. */
  total?: number;
  /** scene: how many scenes have been read. */
  done?: number;
  scene_id?: string;
  /** checking: files the raw-file check has walked so far. */
  entries?: number;
  /** scan listing: the folder being read. */
  path?: string;
  /** update output: one line the update command printed (stdout or stderr). */
  line?: string;
}

/**
 * The payload as progress for `requestId`, or null when it belongs to another
 * request, is malformed, or is the final result (the command's reply carries that).
 */
export function progressForRequest(payload: unknown, requestId: string): ClusterCommandProgress | null {
  if (!payload || typeof payload !== "object") return null;
  const record = payload as Partial<ClusterCommandProgress>;
  if (record.requestId !== requestId || typeof record.event !== "string" || record.event === "result") {
    return null;
  }
  return record as ClusterCommandProgress;
}

export interface ClusterDatasetLicence {
  status: "known" | "unknown" | string;
  spdx: string | null;
  notice: string;
  links: string[];
}

export interface ClusterDetectSplit {
  name: string;
  scene_count: number;
  /** The adapter that recognises this split; absent in an older server build. */
  adapter?: string | null;
}

export interface ClusterDetectDocument {
  schema: "coperceive-cluster-detect-1" | string;
  path: string;
  adapter: "griffin" | "opv2v" | "v2xset" | string | null;
  raw_root: string;
  split: string | null;
  params: Record<string, unknown>;
  licence: ClusterDatasetLicence | null;
  scene_count: number;
  /** Every split directory the folder holds (additive; absent from older builds). */
  splits?: ClusterDetectSplit[] | null;
  status: "ok" | "none" | "error";
  reason: string | null;
}

/** Every split the browser can recognise in this folder, opened split first when detecting. */
export function datasetSplits(doc: ClusterDetectDocument): ClusterDetectSplit[] {
  const listed = (doc.splits ?? []).filter((split) => Boolean(split?.name));
  if (listed.length > 0) return listed;
  if (!doc.adapter) return [];
  return [{ name: doc.split ?? "all", scene_count: doc.scene_count ?? 0, adapter: doc.adapter }];
}

/** The sidebar label for a split: its directory name, or "all" without splits. */
export function splitLabel(split: Pick<ClusterDetectSplit, "name">): string {
  return split.name === "all" ? "all" : split.name;
}

/**
 * A detect document for another split of the same folder, without a second
 * detect: the server's `splits` entries already name each split's adapter and
 * scene count, and the side bar opens one directly.
 */
export function detectForSplit(
  doc: ClusterDetectDocument,
  split: ClusterDetectSplit,
): ClusterDetectDocument {
  const name = split.name === "all" ? null : split.name;
  return {
    ...doc,
    adapter: split.adapter ?? doc.adapter,
    split: name,
    params: name ? { split: name } : {},
    scene_count: split.scene_count,
    status: "ok",
    reason: null,
  };
}

/**
 * The exact read-only index request the Dataset view sends for a detect
 * document: the detected adapter, the dataset root detect returned (not the
 * folder the user browsed through, which may be a split directory), and the
 * detected split. One place, so the arguments cannot drift between the view
 * and its retry.
 */
export function clusterIndexRequest(dataset: ClusterDetectDocument): {
  adapter: string;
  rawRoot: string;
  split: string | null;
} {
  return {
    adapter: dataset.adapter || "opv2v",
    rawRoot: dataset.raw_root || dataset.path,
    split: dataset.split ?? null,
  };
}

/**
 * Only a folder the check identified can be opened. A pending or failed check
 * must not open a dataset (its scene list would contradict the browser's).
 */
export function openableDetectDocument(
  doc: ClusterDetectDocument | null | undefined,
): doc is ClusterDetectDocument {
  if (!doc || doc.status !== "ok") return false;
  if (!doc.adapter) return false;
  return Boolean(doc.raw_root || doc.path);
}

/**
 * What an empty scene list means, in plain words: the per-scene errors if the
 * index had any, a detect/index disagreement (a bad state the view must name,
 * not hide as an empty split), or a genuinely empty split.
 */
export function emptyIndexExplanation(
  index: ClusterIndexDocument | null,
  detectSceneCount: number | null | undefined,
  versionStatus?: ClusterVersionStatus | null,
): { title: string; details: string[]; retry: boolean } {
  const errors = index?.errors ?? [];
  const expected = detectSceneCount ?? 0;
  const indexed = index?.scene_count ?? 0;
  if (errors.length > 0) {
    // Per-scene errors arrive inside a successful index document, so no app
    // error path annotated them: an older cluster copy may be the cause.
    const details = errors.slice(0, 5);
    const hint = versionHint(versionStatus);
    if (hint && !details.some((line) => line.includes(VERSION_HINT_MARKER))) details.push(hint);
    return {
      title: `The cluster listed ${Math.max(expected, indexed)} scene${Math.max(expected, indexed) === 1 ? "" : "s"} here but could not read ${errors.length === 1 ? "one" : `${errors.length}`}.`,
      details,
      retry: true,
    };
  }
  if (expected > 0 && indexed === 0) {
    return {
      title: `The cluster reported ${expected} scene${expected === 1 ? "" : "s"} in this folder, but the index found none in ${index?.split ?? "this split"}.`,
      details: ["Re-run the index; if it still finds none, the split may have moved on the cluster."],
      retry: true,
    };
  }
  return { title: "No scenes in this split.", details: [], retry: false };
}

export interface ClusterIndexSensors {
  sensors: number;
  camera_samples: number;
  lidar_samples: number;
}

export interface ClusterIndexScene {
  scene_id: string;
  sample_count: number;
  duration_s: number | null;
  agent_count: number;
  sensors: ClusterIndexSensors;
}

export interface ClusterIndexFingerprint {
  algorithm: string;
  digest: string;
  entries: number;
  truncated: boolean;
}

export interface ClusterIndexDocument {
  schema: "coperceive-cluster-index-1" | string;
  adapter: string;
  raw_root: string;
  split: string | null;
  params: Record<string, unknown>;
  licence: ClusterDatasetLicence | null;
  fingerprint: ClusterIndexFingerprint;
  cache: { relative_path: string };
  scene_count: number;
  scenes: ClusterIndexScene[];
  errors: string[];
  truncated: boolean;
  elapsed_ms: number;
  /** Sum of raw scene file sizes, metadata only (docs/datasets/cluster-datasets.md). */
  estimated_cache_bytes?: number;
  storage_estimate_bytes?: number | null;
  storage_estimate_label?: string | null;
}

export type ClusterSceneState =
  | "not_prepared"
  | "preparing"
  | "ready"
  | "failed"
  | "stale";

export interface ClusterSceneStatusEntry {
  scene_id: string;
  state: ClusterSceneState;
  reason: string | null;
  job_id: string | null;
  prepared_unix: number | null;
  scene_dir: string | null;
  progress_percent?: number | null;
  /** Camera-image mode the scene was prepared with; null before modes existed. */
  images?: CameraImagesMode | null;
}

/** How a cluster scene's camera images are read (docs/datasets/cluster-datasets.md). */
export type CameraImagesMode = "originals" | "previews";

/** Whether status could check the raw files for changes (docs/datasets/cluster-datasets.md). */
export interface ClusterRawCheck {
  state: "complete" | "incomplete" | "not_run";
  reason: string | null;
}

export interface ClusterSceneStatusDocument {
  schema: "coperceive-cluster-scene-status-1" | string;
  cache_root: string;
  adapter: string;
  raw_root: string;
  split: string | null;
  updated_unix: number;
  /** Absent when the cluster runs an older Coperceive. */
  raw_check?: ClusterRawCheck;
  scenes: ClusterSceneStatusEntry[];
}

export interface DatasetPreparePreview {
  plan_id: string;
  job_name: string;
  partition: string;
  walltime: string;
  cpus_per_task: number;
  /** One Slurm array task (1 CPU) per scene. */
  array_tasks: number;
  /** At most this many tasks run at once; editable in the preview. */
  throttle: number;
  /** Expected wall time once the tasks run (queue time not included). */
  estimated_seconds: number;
  /** How the estimate was made: the last run's timing, or the raw file count. */
  estimate_note: string;
  gres: string | null;
  cache_root: string;
  estimated_cache_bytes: number;
  /** The camera-image mode this script prepares with. */
  images: CameraImagesMode;
  /** Extra disk the previews mode would use for the selected scenes. */
  estimated_preview_bytes: number;
  script: string;
  preview_hash: string;
}

/** Settings → Cluster datasets → "Camera images when preparing". */
export interface CameraImagesSetting {
  default: CameraImagesMode;
  profile: CameraImagesMode | null;
  effective: CameraImagesMode;
}

export interface CameraPreviewsUsage {
  schema: "coperceive-cluster-previews-1" | string;
  bytes: number;
  files: number;
  scenes: number;
  removed?: { bytes: number; files: number; scenes: number };
}

export interface DatasetPrepareSubmitResult {
  job_id: string;
  state: "pending" | "running" | "completed" | "failed" | "cancelled" | "unknown" | string;
  queue_reason: string | null;
  plan_id: string;
}

export interface DatasetOpenResult {
  origin: string;
  token: string;
  server_version: string;
  data_root: string;
  target_type: "remote" | string;
}

// ---------------------------------------------------------------------------
// Pure helper formatting functions
// ---------------------------------------------------------------------------

/** Format the detect banner title, e.g. "OPV2V · test · 16 scenes" */
export function formatDetectBannerTitle(doc: ClusterDetectDocument): string {
  const parts: string[] = [];
  if (doc.adapter) {
    parts.push(doc.adapter.toUpperCase());
  }
  if (doc.split) {
    parts.push(doc.split);
  }
  const count = doc.scene_count ?? 0;
  parts.push(`${count} ${count === 1 ? "scene" : "scenes"}`);
  return parts.join(" · ");
}

/**
 * The Dataset view header, e.g. "OPV2V · test · 16 scenes", from the index
 * document: the split and count index actually used, not what detect guessed.
 * Before the index answers it names only the adapter.
 */
export function formatIndexHeader(
  index: ClusterIndexDocument | null,
  adapter: string | null,
): string {
  if (!index) {
    return adapter ? adapter.toUpperCase() : "Dataset";
  }
  const parts: string[] = [index.adapter.toUpperCase()];
  if (index.split) {
    parts.push(index.split);
  }
  const count = index.scene_count ?? 0;
  parts.push(`${count} ${count === 1 ? "scene" : "scenes"}`);
  return parts.join(" · ");
}

/** Format licence information plainly. */
export function formatLicenceInfo(licence: ClusterDatasetLicence | null): {
  statusText: string;
  links: string[];
} {
  if (!licence) {
    return {
      statusText: "Licence not specified.",
      links: [],
    };
  }
  if (licence.status === "unknown") {
    return {
      statusText: "licence not published — research use on this cluster only",
      links: licence.links || [],
    };
  }
  const prefix = licence.spdx ? `SPDX: ${licence.spdx}` : licence.notice || "Known licence";
  return {
    statusText: prefix,
    links: licence.links || [],
  };
}

/** Format scene duration in seconds cleanly. */
/** "Prepare whole dataset" needs at least one indexed scene (not "0 of 0 scenes"). */
export function canPrepareWholeDataset(
  index: ClusterIndexDocument | null,
  loading: boolean,
): boolean {
  return !loading && index !== null && index.scenes.length > 0;
}

/**
 * The indexing line with elapsed whole seconds.
 *
 * A caller that listens for progress passes the latest event for its request,
 * or null before the first one; a known event names the phase. Everything else
 * is the plain "Indexing scenes on the cluster (metadata only)… 40 s": no
 * argument, no event yet (start-up, or an older cluster build that never sends
 * one), the app's own `plain` event (it reran the command without progress for
 * an older build), and any event this app does not know. Saying "starting"
 * there could be false for the whole run and invite a needless Cancel.
 */
export function indexingLabel(elapsedMs: number, progress?: ClusterCommandProgress | null): string {
  const seconds = Math.max(0, Math.floor(elapsedMs / 1000));
  const event = progress?.event;
  const total = typeof progress?.total === "number" ? progress.total : null;
  if (event === "started" || event === "loading") {
    return `Loading the dataset reader… ${seconds} s`;
  }
  if (event === "listing") {
    return `Listing scenes… ${seconds} s`;
  }
  if (event === "scenes") {
    return total !== null ? `Reading scenes: 0 of ${total} · ${seconds} s` : `Listing scenes… ${seconds} s`;
  }
  if (event === "scene") {
    const done = typeof progress?.done === "number" ? progress.done : 0;
    return total !== null
      ? `Reading scenes: ${done} of ${total} · ${seconds} s`
      : `Reading scenes: ${done} · ${seconds} s`;
  }
  if (event === "checking") {
    const entries = typeof progress?.entries === "number" ? progress.entries : null;
    return entries !== null
      ? `Checking files (${entries.toLocaleString("en-US")}) · ${seconds} s`
      : `Checking files · ${seconds} s`;
  }
  return `Indexing scenes on the cluster (metadata only)… ${seconds} s`;
}

/** Split a backend error into its first line and the rest (for a Details toggle). */
export function splitErrorText(text: string): { line: string; details: string } {
  const lines = text.split("\n").map((l) => l.trimEnd());
  const first = lines.findIndex((l) => l.trim() !== "");
  if (first < 0) return { line: "", details: "" };
  const rest = lines.slice(first + 1).join("\n").trim();
  return { line: lines[first].trim(), details: rest };
}

export function formatDuration(durationS: number | null | undefined): string {
  if (durationS == null || isNaN(durationS)) {
    return "—";
  }
  return `${durationS.toFixed(1)}s`;
}

/** Format coarse sensor summary. */
export function formatSensorsSummary(sensors: ClusterIndexSensors | null | undefined): string {
  if (!sensors) return "—";
  const cam = `${sensors.camera_samples ?? 0} cam`;
  const lidar = `${sensors.lidar_samples ?? 0} lidar`;
  const count = sensors.sensors ? ` (${sensors.sensors} sensors)` : "";
  return `${cam} / ${lidar}${count}`;
}

/** Construct an estimated storage label from scene counts if not provided by backend. */
/** "1.2 GB", "340 MB", "12 KB": disk sizes in plain words. */
/** "~40 s", "~12 min", "~1 h 40 min" for a prepare estimate. */
export function formatEstimate(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) {
    return "under a minute";
  }
  if (seconds < 60) {
    return `~${Math.round(seconds)} s`;
  }
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) {
    return `~${minutes} min`;
  }
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `~${hours} h ${rest} min` : `~${hours} h`;
}

/** The preview's time line: the estimate, what it rests on, and what it leaves out. */
export function prepareEstimateLine(preview: Pick<DatasetPreparePreview, "estimated_seconds" | "estimate_note">): string {
  return `Estimated time once running: ${formatEstimate(preview.estimated_seconds)} (${preview.estimate_note}). Queue time comes on top.`;
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return "0 MB";
  }
  const gb = bytes / 1024 ** 3;
  if (gb >= 1) {
    return `${gb.toFixed(1)} GB`;
  }
  const mb = bytes / 1024 ** 2;
  if (mb >= 1) {
    return `${Math.round(mb)} MB`;
  }
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

/**
 * What the dataset view leads with: the whole-dataset offer while nothing is
 * prepared, a "nothing more to prepare" line once every scene is ready, and
 * nothing in between (the scene list shows progress).
 */
export function wholeDatasetOffer(
  index: ClusterIndexDocument | null,
  readyCount: number,
): { kind: "offer"; button: string; detail: string } | { kind: "done"; detail: string } | null {
  if (!index || index.scene_count === 0) {
    return null;
  }
  if (readyCount === 0) {
    const size = index.estimated_cache_bytes ? `~${formatBytes(index.estimated_cache_bytes)}, ` : "";
    return {
      kind: "offer",
      button: `Prepare whole dataset (${size}${index.scene_count} one-CPU tasks)`,
      detail: `Prepares all ${index.scene_count} scenes once, in your results folder, one CPU task per scene so they run side by side. Afterwards every scene opens without another preparation job. Or prepare single scenes below with Prepare & open.`,
    };
  }
  if (readyCount >= index.scene_count) {
    return {
      kind: "done",
      detail: `All ${index.scene_count} scenes are prepared. Opening any of them needs no further preparation.`,
    };
  }
  return null;
}

/** The two camera-image choices with their cost, as the prepare preview shows them. */
export function cameraImageChoices(previewBytes: number): { mode: CameraImagesMode; label: string; detail: string }[] {
  return [
    {
      mode: "originals",
      label: "Read originals from the dataset",
      detail: "No extra disk. Each image is read from the dataset when you view it.",
    },
    {
      mode: "previews",
      label: "Save previews in my results folder",
      detail: `~${formatBytes(previewBytes)} extra, smoother playback over the connection. Full resolution still loads when you open one camera.`,
    },
  ];
}

export function formatStorageEstimate(
  doc: ClusterIndexDocument,
): string {
  if (doc.storage_estimate_label) {
    return doc.storage_estimate_label;
  }
  if (doc.storage_estimate_bytes != null) {
    const gb = doc.storage_estimate_bytes / (1024 * 1024 * 1024);
    return `~${gb.toFixed(1)} GB`;
  }
  // Coarse default estimate: ~150 MB per schema-1 scene for multi-agent camera/lidar
  const estMb = doc.scene_count * 150;
  if (estMb >= 1024) {
    return `~${(estMb / 1024).toFixed(1)} GB`;
  }
  return `~${estMb} MB`;
}

// ---------------------------------------------------------------------------
// In-memory stub store for PR 2 stubs during development / testing (outside Tauri)
// ---------------------------------------------------------------------------

const stubSceneStatuses = new Map<string, Map<string, ClusterSceneStatusEntry>>();

function datasetStubKey(adapter: string, rawRoot: string, split: string | null): string {
  return `${adapter}::${rawRoot}::${split ?? ""}`;
}

export function _resetStubStore(): void {
  stubSceneStatuses.clear();
}

export function _setStubSceneState(
  dataset: { adapter: string; rawRoot: string; split: string | null } | string,
  sceneId: string,
  state: ClusterSceneState,
  reason: string | null = null,
  jobId: string | null = null,
): void {
  const key =
    typeof dataset === "string"
      ? dataset
      : datasetStubKey(dataset.adapter, dataset.rawRoot, dataset.split);
  let cacheMap = stubSceneStatuses.get(key);
  if (!cacheMap) {
    cacheMap = new Map();
    stubSceneStatuses.set(key, cacheMap);
  }
  cacheMap.set(sceneId, {
    scene_id: sceneId,
    state,
    reason,
    job_id: jobId,
    prepared_unix: state === "ready" ? Date.now() / 1000 : null,
    scene_dir: sceneId,
  });
}

// ---------------------------------------------------------------------------
// Tauri IPC commands & PR 2 stubs
// ---------------------------------------------------------------------------

/**
 * Run read-only detection on the server for a folder path.
 * Invokes Tauri command `dataset_detect({ profileId, path, requestId })`.
 * With a `requestId`, `cancelClusterCommand(requestId)` stops the detect on
 * the login node (the Browse view does when the user moves to another row);
 * without one it runs to its end.
 */
export async function datasetDetect(
  profileId: string,
  path: string,
  requestId?: string,
): Promise<ClusterDetectDocument> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<ClusterDetectDocument>("dataset_detect", {
      profileId,
      path,
      ...(requestId ? { requestId } : {}),
    });
  }

  // Web / browser test fallback outside Tauri
  return {
    schema: "coperceive-cluster-detect-1",
    path,
    adapter: "opv2v",
    raw_root: path,
    split: "test",
    params: { split: "test" },
    licence: {
      status: "unknown",
      spdx: null,
      notice: "No licence published.",
      links: ["https://mobility-lab.seas.ucla.edu/opv2v/"],
    },
    scene_count: 16,
    status: "ok",
    reason: null,
  };
}

/**
 * Run read-only scene indexing on the server for one split of a detected dataset.
 * Invokes Tauri command `dataset_index({ profileId, adapter, rawRoot, split, requestId })`.
 * Pass the `split` detect returned: without it a root holding several splits is
 * refused instead of guessed. Progress arrives as `cluster-command-progress`
 * events carrying `requestId`, and `cancelClusterCommand(requestId)` stops it;
 * a fresh id is made when the caller does not need either.
 */
export async function datasetIndex(
  profileId: string,
  adapter: string,
  rawRoot: string,
  split: string | null,
  requestId: string = newRequestId(),
): Promise<ClusterIndexDocument> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<ClusterIndexDocument>("dataset_index", {
      profileId,
      adapter,
      rawRoot,
      split,
      requestId,
    });
  }

  // Web / browser test fallback outside Tauri. The document's split must be
  // the request's split (null included), or the view's cache key would never
  // match: the cache is keyed by adapter/raw root/split.
  const mockSplit = split ?? null;
  return {
    schema: "coperceive-cluster-index-1",
    adapter,
    raw_root: rawRoot,
    split: mockSplit,
    params: mockSplit ? { split: mockSplit } : {},
    licence: {
      status: "unknown",
      spdx: null,
      notice: "No licence published.",
      links: ["https://mobility-lab.seas.ucla.edu/opv2v/"],
    },
    fingerprint: {
      algorithm: "sha1-mtime-size-v1",
      digest: "9f1c2b3a4e5d",
      entries: 1600,
      truncated: false,
    },
    cache: {
      relative_path: `coperceive-cache/${adapter}/mockdigest/${mockSplit ?? "all"}`,
    },
    scene_count: 16,
    scenes: Array.from({ length: 16 }, (_, i) => ({
      scene_id: `scene_${String(i + 1).padStart(4, "0")}`,
      sample_count: 60,
      duration_s: 6.0,
      agent_count: 3,
      sensors: {
        sensors: 2,
        camera_samples: 240,
        lidar_samples: 60,
      },
    })),
    errors: [],
    truncated: false,
    elapsed_ms: 120.5,
  };
}

/**
 * Retrieve per-scene status from the dataset cache on the cluster.
 * Invokes Tauri command `dataset_status({ profileId, adapter, rawRoot, split, cacheRelative })`.
 * `cacheRelative` is the index's `cache.relative_path`: the app reads the cache split the
 * index named, which is where the prepare job writes.
 */
export async function datasetStatus(
  profileId: string,
  params: {
    adapter: string;
    rawRoot: string;
    split: string | null;
    cacheRelative: string;
  },
): Promise<ClusterSceneStatusDocument> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<ClusterSceneStatusDocument>("dataset_status", {
      profileId,
      adapter: params.adapter,
      rawRoot: params.rawRoot,
      split: params.split,
      cacheRelative: params.cacheRelative,
    });
  }

  // Web / browser test fallback outside Tauri
  const key = datasetStubKey(params.adapter, params.rawRoot, params.split);
  const entries: ClusterSceneStatusEntry[] = [];
  const cacheMap = stubSceneStatuses.get(key);
  if (cacheMap) {
    for (const entry of cacheMap.values()) {
      entries.push({ ...entry });
    }
  }

  return {
    schema: "coperceive-cluster-scene-status-1",
    cache_root: `<results_root>/coperceive-cache/${params.adapter}/mockdigest/${params.split ?? "all"}`,
    adapter: params.adapter,
    raw_root: params.rawRoot,
    split: params.split,
    updated_unix: Math.floor(Date.now() / 1000),
    scenes: entries,
  };
}

/**
 * Generate preview script for preparing a dataset or single scene.
 * Invokes Tauri command `dataset_prepare({ profileId, adapter, rawRoot, split, scenes, workers })`.
 */
/** What the whole-dataset button asks the cluster to prepare. */
export type WholeDatasetScenes = "all" | "remaining";

/**
 * "remaining" once the cluster cache knows the split's scenes (a status was read): the app
 * then resolves it, at preview time, to the scenes not prepared, failed or stale, minus the
 * ones a running job still holds. "all" before the first prepare, when there is no cache.
 */
export function wholeDatasetScenes(knownStatuses: number): WholeDatasetScenes {
  return knownStatuses > 0 ? "remaining" : "all";
}

export async function datasetPrepare(
  profileId: string,
  params: {
    adapter: string;
    rawRoot: string;
    split: string | null;
    scenes?: string[] | WholeDatasetScenes;
    workers?: number;
    /** Omitted: the user's setting for this server decides. */
    images?: CameraImagesMode;
  },
): Promise<DatasetPreparePreview> {
  const scenes = params.scenes ?? "all";

  if (isTauriEnvironment()) {
    const args: Record<string, unknown> = {
      profileId,
      adapter: params.adapter,
      rawRoot: params.rawRoot,
      split: params.split,
      scenes,
    };
    if (params.workers != null) {
      args.workers = params.workers;
    }
    if (params.images != null) {
      args.images = params.images;
    }
    return await tauriInvoke<DatasetPreparePreview>("dataset_prepare", args);
  }

  // Web / browser test fallback outside Tauri: the same array shape as the app's.
  const sceneIds = Array.isArray(scenes) ? scenes : ["scene_0000", "scene_0001", "scene_0002"];
  const throttle = Math.max(1, Math.min(params.workers ?? Math.min(sceneIds.length, 8), 16, sceneIds.length));
  const script = `#!/bin/bash
#SBATCH --job-name=coperceive-prepare-${params.adapter}
#SBATCH --time=02:00:00
#SBATCH --array=0-${sceneIds.length - 1}%${throttle}
#SBATCH --cpus-per-task=1
# No GPU requested (CPU-only job).
# One 1-CPU task per scene (${sceneIds.length}), at most ${throttle} at once.

set -euo pipefail

SCENES=(${sceneIds.join(" ")})
SCENE="\${SCENES[$SLURM_ARRAY_TASK_ID]}"
coperceive dataset prepare \\
  --adapter "${params.adapter}" \\
  --raw-root "${params.rawRoot}" \\
  --workers 1 \\
  --images ${params.images ?? "originals"} \\
  --scenes "$SCENE"
`;

  return {
    plan_id: `plan-stub-${Date.now()}`,
    job_name: `coperceive-prepare-${params.adapter}`,
    partition: "cpu",
    walltime: "02:00:00",
    cpus_per_task: 1,
    array_tasks: sceneIds.length,
    throttle,
    estimated_seconds: Math.ceil(sceneIds.length / throttle) * 42,
    estimate_note: `${sceneIds.length * 1704} raw files; the shared filesystem is the limit`,
    gres: null,
    cache_root: `<results_root>/coperceive-cache/${params.adapter}/mockdigest/${params.split ?? "all"}`,
    estimated_cache_bytes: 1024 * 1024 * 50,
    images: params.images ?? "originals",
    estimated_preview_bytes: 40_000 * 240,
    script,
    preview_hash: `hash-stub-${params.images ?? "originals"}-${throttle}-${Date.now()}`,
  };
}

/** Listen to a Tauri event in the main window; returns the unlisten function. */
export async function listenTauri<T>(event: string, handler: (payload: T) => void): Promise<() => void> {
  if (testListenMock) {
    return await testListenMock<T>(event, handler);
  }
  if (!isTauriEnvironment()) {
    return () => undefined;
  }
  const { listen } = await import("@tauri-apps/api/event");
  return await listen<T>(event, (message) => handler(message.payload));
}

/** State of a submitted dataset prepare job (pending, running, completed, …). */
export async function datasetPrepareJobStatus(
  profileId: string,
  job: { plan_id: string; job_id: string; job_name: string },
): Promise<{ state: string; queue_reason?: string | null }> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<{ state: string; queue_reason?: string | null }>("dataset_prepare_job_status", {
      profileId,
      planId: job.plan_id,
      jobId: job.job_id,
      jobName: job.job_name,
    });
  }
  return { state: "completed", queue_reason: null };
}

/** Remember the dataset open in the HPC workspace for this server (null forgets it). */
export async function rememberClusterDataset(profileId: string, dataset: ClusterDetectDocument | null): Promise<void> {
  if (isTauriEnvironment()) {
    await tauriInvoke<void>("remember_cluster_dataset", { profileId, dataset });
  }
}

/** The dataset last open in the HPC workspace, to reopen after a restart. */
export async function lastClusterDataset(): Promise<{ profile_id: string; dataset: ClusterDetectDocument } | null> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<{ profile_id: string; dataset: ClusterDetectDocument } | null>("last_cluster_dataset");
  }
  return null;
}

/** The local cache of sweeps and images read over SSH: its cap and what it uses. */
export interface RemoteViewCache {
  cap_bytes: number;
  used_bytes: number;
}

/** Settings → "Viewing cache": read it, set its cap, or clear it. */
export async function remoteViewCache(change: { capBytes?: number; clear?: boolean } = {}): Promise<RemoteViewCache | null> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<RemoteViewCache>("remote_view_cache", {
      capBytes: change.capBytes ?? null,
      clear: change.clear ?? null,
    });
  }
  return null;
}

/** Cap choices for the viewing cache, in bytes (2 GB is the default). */
export const VIEWING_CACHE_CAPS = [1, 2, 5, 10, 20].map((gb) => gb * 1024 ** 3);

/**
 * Tell the viewer every scene of this dataset and its state, for its scene list,
 * with the dataset's name ("V2XSET train") and the server it streams from.
 */
export async function shareDatasetScenesWithViewer(
  scenes: { scene_id: string; state: string }[],
  about: { label?: string; server?: string } = {},
): Promise<void> {
  if (isTauriEnvironment()) {
    await tauriInvoke<void>("set_viewer_dataset_scenes", { dataset: { scenes, ...about } });
  }
}

export async function getCameraImagesSetting(profileId: string | null): Promise<CameraImagesSetting> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<CameraImagesSetting>("get_camera_images_setting", { profileId });
  }
  return { default: "originals", profile: null, effective: "originals" };
}

/** Changes what the next prepare preview starts with; prepared scenes keep their mode. */
export async function setCameraImagesSetting(
  profileId: string | null,
  mode: CameraImagesMode | null,
): Promise<CameraImagesSetting> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<CameraImagesSetting>("set_camera_images_setting", { profileId, mode });
  }
  return { default: "originals", profile: mode, effective: mode ?? "originals" };
}

/** The command that removes the camera previews on this server, as the app would run it. */
export async function datasetPreviewsCommand(profileId: string): Promise<string> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<string>("dataset_previews_command", { profileId });
  }
  throw new Error("Removing previews is only available in the desktop app.");
}

/**
 * Disk used by camera previews in a server's cache. With `removeCommand`, the text the user
 * confirmed, it deletes them (and only them); with null it only reads.
 */
export async function datasetPreviews(profileId: string, removeCommand: string | null): Promise<CameraPreviewsUsage> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<CameraPreviewsUsage>("dataset_previews", { profileId, removeCommand });
  }
  return { schema: "coperceive-cluster-previews-1", bytes: 0, files: 0, scenes: 0 };
}

/**
 * Submit confirmed prepare job to Slurm on the cluster.
 * Invokes Tauri command `dataset_prepare_submit({ profileId, previewHash, confirmed })`.
 */
export async function datasetPrepareSubmit(
  profileId: string,
  previewHash: string,
  confirmed: boolean = true,
): Promise<DatasetPrepareSubmitResult> {
  if (!previewHash) {
    throw new Error("A valid preview hash is required to submit dataset preparation.");
  }

  if (isTauriEnvironment()) {
    return await tauriInvoke<DatasetPrepareSubmitResult>("dataset_prepare_submit", {
      profileId,
      previewHash,
      confirmed,
    });
  }

  // Web / browser test fallback outside Tauri
  if (!confirmed) {
    throw new Error("Preparation submission was not confirmed.");
  }

  const fakeJobId = String(Math.floor(600000 + Math.random() * 100000));
  return {
    job_id: fakeJobId,
    state: "pending",
    queue_reason: null,
    plan_id: `plan-${fakeJobId}`,
  };
}

/**
 * Open a ready scene in the viewer: the app's own viewer server streams it over SSH (no Slurm job).
 * Invokes Tauri command `dataset_open({ profileId, adapter, rawRoot, split, cacheRelative, sceneId })`.
 */
export async function datasetOpen(
  profileId: string,
  sceneId: string,
  params: {
    adapter: string;
    rawRoot: string;
    split: string | null;
    /** The index's `cache.relative_path`, as for `datasetStatus`. */
    cacheRelative: string;
  },
): Promise<DatasetOpenResult> {
  if (isTauriEnvironment()) {
    return await tauriInvoke<DatasetOpenResult>("dataset_open", {
      profileId,
      adapter: params.adapter,
      rawRoot: params.rawRoot,
      split: params.split,
      cacheRelative: params.cacheRelative,
      sceneId,
    });
  }

  // Web / browser test fallback outside Tauri
  if (typeof window !== "undefined") {
    window.dispatchEvent(
      new CustomEvent("coperceive-open-cluster-scene", {
        detail: {
          profileId,
          sceneId,
          adapter: params.adapter,
          rawRoot: params.rawRoot,
          split: params.split,
        },
      }),
    );
  }

  return {
    origin: "http://127.0.0.1:40123",
    token: "mock-token",
    server_version: "0.1.0",
    data_root: `coperceive-cache/${params.adapter}/stub/${params.split ?? "all"}`,
    target_type: "remote",
  };
}

export interface PrepareSubmissionRecovery {
  error: string;
  newPreview: DatasetPreparePreview | null;
}

/**
 * Recovers from a refused prepare submission:
 * When submit returns an error:
 * 1. Shows the error in plain words.
 * 2. Calls datasetPrepare again to regenerate preview and show the new script (null when that fails too).
 * 3. Never resubmits: the user confirms the new preview in a new dialog.
 */
export async function recoverFromRefusedPrepareSubmit(
  profileId: string,
  params: {
    adapter: string;
    rawRoot: string;
    split: string | null;
    scenes: WholeDatasetScenes | string[];
    workers?: number;
    images?: CameraImagesMode;
  },
  submitError: unknown,
): Promise<PrepareSubmissionRecovery> {
  const errorMsg = errorDetails(submitError);
  let newPreview: DatasetPreparePreview | null = null;
  try {
    newPreview = await datasetPrepare(profileId, params);
  } catch (err) {
    console.error("Failed to regenerate prepare preview after submit refusal:", err);
  }
  return {
    error: errorMsg,
    newPreview,
  };
}
