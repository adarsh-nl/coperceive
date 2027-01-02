// SPDX-License-Identifier: Apache-2.0
import type {
  ConnectionSession,
  ExecutionTarget,
  HealthStatus,
  LocalConnectOptions,
  TargetStatus,
} from "./types";
import type {
  DetectionReport,
  ScanDocument,
  ServerEntry,
  SshHostSettings,
} from "./hpc";
import type {
  ImportedPredictions,
  JobCancelResult,
  JobLogTail,
  JobSubmitOutcome,
  JobWatchStatus,
  EvaluationRecord,
  EvalPresetChoices,
  MetricsReport,
  PipelineEntry,
  PredictionTail,
  RunHistoryEntry,
  RunPlan,
  RunPlanRequest,
  SubmissionPreview,
  SubmitOptions,
} from "./runPlan";
import type { ExperimentInput, ExperimentPlan, OverridesCheck } from "./experimentBuilder";
import { apiBase, authHeaders, errorDetail } from "../api/client";
import type { components } from "../api/schema";
import { formatViewLocation } from "../viewer/viewLocation";
import { cancelClusterCommand, invokeTauri, listenTauri, newRequestId } from "./clusterDatasets";

interface SessionPayload {
  origin: string;
  token: string;
  server_version: string;
  data_root: string;
  target_type: string;
}

interface HealthPayload {
  healthy: boolean;
  latency_ms: number;
  server_version?: string;
}

declare global {
  interface Window {
    __TAURI_INTERNALS__?: unknown;
    __COPERCEIVE_CTRL_PORT__?: number;
    __COPERCEIVE_VIEWER_WINDOW__?: boolean;
    /** "overlay": no native title bar; the traffic lights sit in the app's top bar. */
    __COPERCEIVE_TITLEBAR__?: string;
    __COPERCEIVE_CTRL_SECRET__?: string;
    __COPERCEIVE_TEST_REPRO__?: boolean;
  }
}

export function isTauriEnvironment(): boolean {
  return typeof window !== "undefined" && Boolean(window.__TAURI_INTERNALS__);
}

export interface AppPersistentState {
  /** After a prepare, open the viewer when the first scene is ready (default on). */
  open_first_ready_scene?: boolean;
  /** At the end of a scene, move on to the next prepared one. */
  auto_next_scene?: boolean;
  /** Reopen last session on launch. */
  reopen_last_session?: boolean;
  /** A native notification when a watched cluster job ends (default off). */
  notify_job_finished?: boolean;
  /** User's loop toggle choice. */
  last_loop?: boolean;
  /** Dataset view "Group scenes": "none" (default), "state" or "day". */
  dataset_grouping?: string;
  /** Viewer "Camera strip": "all" (filmstrip, default) or "agent". */
  camera_strip?: string;
  /** Viewer "Style": "classic" (default), "studio", "instrument" or "cinema". */
  viewer_style?: string;
  /** Cinema camera drift. Off while the OS asks for reduced motion. */
  cinema_drift?: boolean;
  last_data_root?: string;
  library_root?: string;
  auto_download_updates?: boolean;
  pending_download?: { dataset_id: string; preset_id: string } | null;
  last_scene_id?: string;
  last_sample_index?: number;
  last_timestamp_ns?: number;
  last_viewpoint?: string;
  theme_override?: string;
  last_theme?: string;
  recent_roots: string[];
  welcome_card_dismissed?: boolean;
  /** Settings → Viewer → Point size: 1–4 px a view starts with (default 2). */
  viewer_point_size?: number;
  /** Settings → Viewer → Camera view; absent = the last used view. */
  default_viewpoint?: string | null;
  /** Settings → Viewer → Edit boxes, main window only (default on). */
  annotation_editing?: boolean;
  /** Settings → Viewer → Fault studio, main window only (default on). */
  fault_studio?: boolean;
}

export interface ViewerPreferences {
  dataset_grouping?: string;
  camera_strip?: string;
  viewer_style?: string;
  cinema_drift?: boolean;
  theme_override?: string | null;
  last_loop?: boolean | null;
  /** Streaming settings (Settings → Viewer); the viewer window only reads them. */
  buffer_target_seconds?: number;
  client_memory_limit_bytes?: number;
  show_stream_stats?: boolean;
  /** Settings → Viewer display defaults; Settings in the viewer window may write them. */
  viewer_point_size?: number;
  default_viewpoint?: string | null;
  /** Edit boxes; the viewer window only reads it. */
  annotation_editing?: boolean;
  /** Fault studio; the viewer window only reads it. */
  fault_studio?: boolean;
}

export function hasDesktopController(): boolean {
  return typeof window !== "undefined" && Boolean(window.__COPERCEIVE_CTRL_PORT__);
}

export function isDesktopUpdateBridgeAvailable(): boolean {
  return isTauriEnvironment() || hasDesktopController();
}

async function viewerInvoke<T>(command: string, args?: Record<string, unknown>): Promise<T> {
  const { invoke } = await import("@tauri-apps/api/core");
  return await invoke<T>(`plugin:viewer-bridge|${command}`, args);
}

export async function getPersistentState(): Promise<AppPersistentState | null> {
  if (isTauriEnvironment() && !isViewerWindow()) {
    try {
      const { invoke } = await import("@tauri-apps/api/core");
      return await invoke<AppPersistentState>("get_persistent_state");
    } catch {
      return null;
    }
  }
  if (hasDesktopController()) {
    try {
      return await controllerGet<AppPersistentState>("/state");
    } catch {
      return null;
    }
  }
  return null;
}

export async function getViewerPreferences(): Promise<ViewerPreferences | null> {
  if (isTauriEnvironment()) {
    try {
      if (isViewerWindow()) {
        return await viewerInvoke<ViewerPreferences>("viewer_get_preferences");
      }
      const { invoke } = await import("@tauri-apps/api/core");
      return await invoke<AppPersistentState>("get_persistent_state");
    } catch {
      // Fall through to controller in test mode if available.
    }
  }
  if (hasDesktopController()) {
    try {
      return await controllerGet<ViewerPreferences>("/state");
    } catch {
      return null;
    }
  }
  return null;
}

export async function updatePersistentState(patch: Record<string, unknown>): Promise<void> {
  if (isTauriEnvironment()) {
    if (isViewerWindow()) {
      await viewerInvoke("viewer_update_preferences", { patch });
      return;
    }
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("update_persistent_state", { patch });
    return;
  }
  if (hasDesktopController()) {
    await controllerPost("/state", patch);
  }
}

/** Hosts from the user's ~/.ssh/config (aliases only, no secrets). */
export async function listSshConfigHosts(): Promise<string[]> {
  if (isTauriEnvironment()) {
    try {
      const { invoke } = await import("@tauri-apps/api/core");
      return await invoke<string[]>("list_ssh_config_hosts");
    } catch {
      return [];
    }
  }
  return [];
}

/** Effective settings for one ssh alias, read with `ssh -G`. */
export async function readSshHostSettings(alias: string): Promise<SshHostSettings | null> {
  if (isTauriEnvironment()) {
    try {
      const { invoke } = await import("@tauri-apps/api/core");
      return await invoke<SshHostSettings>("read_ssh_host_settings", { alias });
    } catch {
      return null;
    }
  }
  return null;
}

export async function listServerProfiles(): Promise<ServerEntry[]> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<ServerEntry[]>("list_server_profiles");
  }
  return [];
}

export async function saveServerProfile(entry: ServerEntry): Promise<ServerEntry> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<ServerEntry>("save_server_profile", { entry });
  }
  throw new Error("Saving server profiles is only available in the desktop app.");
}

export async function exportLabProfile(
  entry: ServerEntry,
  pipelines: import("./runPlan").PipelineSpec[] = [],
): Promise<string> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string>("export_lab_profile", { entry, pipelines });
  }
  throw new Error("Sharing a lab profile is only available in the desktop app.");
}

export async function prepareLabImport(
  document: string,
  identity: { sshAlias: string; user: string; home: string; scratch: string },
): Promise<ServerEntry & { shared_pipelines?: import("./runPlan").PipelineSpec[] }> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke("prepare_lab_import", {
      document,
      identity: {
        ssh_alias: identity.sshAlias,
        user: identity.user,
        home: identity.home,
        scratch: identity.scratch,
      },
    });
  }
  throw new Error("Importing a lab profile is only available in the desktop app.");
}

export async function deleteServerProfile(id: string): Promise<void> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("delete_server_profile", { id });
    return;
  }
  throw new Error("Deleting server profiles is only available in the desktop app.");
}

/**
 * Runs the read-only "Test connection" checks (reachable, signed in, scheduler,
 * partitions/GPUs, environment, scratch). Each step is time-bounded in Rust.
 */
/**
 * Describes one folder inside a server's data folder (metadata only, one level),
 * over the same reused SSH connection as the rest of the HPC workspace.
 * `requestId` names the request for `cancel_cluster_command` and its
 * `cluster-command-progress` events. Goes through the cluster datasets invoke
 * seam, so component tests answer it with `_setInvokeForTesting`.
 */
export async function remoteScan(
  profileId: string,
  root: string,
  path: string,
  requestId: string = newRequestId(),
): Promise<ScanDocument> {
  if (!isTauriEnvironment()) {
    throw new Error("Browsing a cluster's folders is only available in the desktop app.");
  }
  return await invokeTauri<ScanDocument>("remote_scan", { profileId, root, path, requestId });
}

export async function testServerConnection(entry: ServerEntry): Promise<DetectionReport> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<DetectionReport>("test_server_connection", { entry });
  }
  throw new Error("Testing a connection is only available in the desktop app.");
}

/** Installed model plugins on the cluster, offered as built-in pipelines. */
export async function listPipelineOptions(profileId: string): Promise<PipelineEntry[]> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<PipelineEntry[]>("list_pipeline_options", { profileId });
  }
  return [];
}

/** The answer outside the desktop app, where no cluster can be asked. */
export const EVAL_PRESETS_OUTSIDE_DESKTOP: EvalPresetChoices = {
  presets: [],
  unavailable: "Evaluation presets are listed from a cluster, in the desktop app.",
};

/**
 * The cluster's built-in evaluation presets (`coperceive eval presets list --json`, read-only
 * over SSH). A coperceive too old to list them answers with none and the reason.
 */
export async function listEvalPresets(profileId: string): Promise<EvalPresetChoices> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<EvalPresetChoices>("list_eval_presets", { profileId });
  }
  return EVAL_PRESETS_OUTSIDE_DESKTOP;
}

/** Reads a custom coperceive-pipeline.json registration over SSH (read-only). */
export async function readCustomPipeline(
  profileId: string,
  scriptPath: string,
): Promise<PipelineEntry> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<PipelineEntry>("read_custom_pipeline", { profileId, scriptPath });
  }
  throw new Error("Reading a pipeline registration is only available in the desktop app.");
}

/** Settings → Model runs: a server's default plugin interpreter (null = none). */
export async function getPluginPythonSetting(profileId: string): Promise<string | null> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string | null>("get_plugin_python_setting", { profileId });
  }
  return null;
}

/** Sets (or, with null, clears) a server's default plugin interpreter. */
export async function setPluginPythonSetting(
  profileId: string,
  path: string | null,
): Promise<string | null> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string | null>("set_plugin_python_setting", { profileId, path });
  }
  throw new Error("Server settings are only available in the desktop app.");
}

/**
 * Builds and checks a run plan (read-only remote checks). Nothing is submitted.
 */
export async function buildRunPlan(
  profileId: string,
  request: RunPlanRequest,
): Promise<RunPlan> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<RunPlan>("build_run_plan", { profileId, request });
  }
  throw new Error("Building a run plan is only available in the desktop app.");
}

/**
 * The experiment builder's experiment as the plan request New evaluation sends (the
 * cluster's model list and presets are read over SSH; nothing is planned, saved or
 * submitted).
 */
export async function experimentPlanRequest(
  profileId: string,
  input: ExperimentInput,
): Promise<ExperimentPlan> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<ExperimentPlan>("experiment_plan_request", { profileId, input });
  }
  throw new Error("Planning an experiment is only available in the desktop app.");
}

/**
 * The exact command that checks an experiment's config overrides against its checkpoint's
 * own config; `manifest` is the chosen model's, from the cluster's list. Runs nothing.
 */
export async function overridesCheckCommand(
  profileId: string,
  input: ExperimentInput,
  manifest: string,
): Promise<string> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string>("overrides_check_command", { profileId, input, manifest });
  }
  throw new Error("Checking config overrides is only available in the desktop app.");
}

/**
 * Runs the confirmed check on the login node (read only). The desktop shell refuses a
 * command that is not the one it made, and keeps a passed check for the plan.
 */
export async function overridesCheckRun(
  profileId: string,
  input: ExperimentInput,
  manifest: string,
  command: string,
): Promise<OverridesCheck> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<OverridesCheck>("overrides_check_run", { profileId, input, manifest, command });
  }
  throw new Error("Checking config overrides is only available in the desktop app.");
}

/** Saves a checked plan under the profile's results_root. Nothing is submitted. */
export async function saveRunPlan(
  profileId: string,
  plan: RunPlan,
  request: RunPlanRequest,
): Promise<RunPlan> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<RunPlan>("save_run_plan", { profileId, plan, request });
  }
  throw new Error("Saving a run plan is only available in the desktop app.");
}

/**
 * Renders the complete job script for a saved plan without submitting anything.
 * The UI shows this text; its preview_hash is sent back with the confirmation.
 */
export async function previewSubmission(
  profileId: string,
  planId: string,
  options: SubmitOptions,
): Promise<SubmissionPreview> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<SubmissionPreview>("preview_submission", {
      profileId,
      planId,
      options,
    });
  }
  throw new Error("Rendering a submission script is only available in the desktop app.");
}

/**
 * Submits a saved plan after the user confirmed the previewed script on screen.
 * The backend refuses when `confirmed` is false or the preview hash changed.
 */
export async function submitRunPlan(
  profileId: string,
  planId: string,
  options: SubmitOptions,
  previewHash: string,
  confirmed: boolean,
): Promise<JobSubmitOutcome> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<JobSubmitOutcome>("submit_run_plan", {
      profileId,
      planId,
      options,
      previewHash,
      confirmed,
    });
  }
  throw new Error("Submitting a run plan is only available in the desktop app.");
}

/** A job that is still queued or running on the server. */
export interface LiveJob {
  job_id: string;
  job_name: string;
  state: "pending" | "running";
}

/** Your queued and running jobs with exactly this name; rejects when the scheduler did not say. */
export async function jobsOfSameRun(profileId: string, jobName: string): Promise<LiveJob[]> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<LiveJob[]>("jobs_of_same_run", { profileId, jobName });
  }
  throw new Error("Looking for a job on a server is only available in the desktop app.");
}

export async function pickDataRoot(): Promise<string | null> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string | null>("pick_data_root");
  }
  return prompt("Enter local dataset folder path:", "/tmp/scenes");
}

export class LocalExecutionTarget implements ExecutionTarget {
  readonly id = "local";
  readonly name = "Local Dataset";
  readonly type = "local" as const;

  private currentStatus: TargetStatus = { state: "disconnected" };
  private statusListeners: Set<(status: TargetStatus) => void> = new Set();
  private logListeners: Set<(line: string) => void> = new Set();
  private activeSession: ConnectionSession | null = null;

  async connect(options: LocalConnectOptions): Promise<ConnectionSession> {
    this.updateStatus({ state: "connecting", message: "Starting local data server..." });

    let session: ConnectionSession;
    if (isTauriEnvironment()) {
      const { invoke } = await import("@tauri-apps/api/core");
      const payload = await invoke<SessionPayload>("start_local", {
        dataRoot: options.dataRoot,
        pythonBinary: options.pythonBinary,
        startFresh: options.startFresh ?? false,
        // The new viewer window opens at this place: the shell appends it to the window's hash.
        viewQuery: options.viewLocation ? formatViewLocation(options.viewLocation) : null,
      });
      session = {
        origin: payload.origin,
        token: payload.token,
        serverVersion: payload.server_version,
        dataRoot: payload.data_root,
        targetType: "local",
      };
    } else {
      // Browser fallback (direct serve)
      const origin = new URL(".", document.baseURI).href.replace(/\/$/, "");
      session = {
        origin,
        token: sessionStorage.getItem("coperceive-token") || "",
        serverVersion: "0.0.0",
        dataRoot: options.dataRoot,
        targetType: "local",
      };
    }

    // Set token and origin in sessionStorage before any API calls per ADR 0007 / ADR 0014
    if (typeof window !== "undefined") {
      sessionStorage.setItem("coperceive-token", session.token);
      sessionStorage.setItem("coperceive-origin", session.origin);
    }

    this.activeSession = session;
    this.updateStatus({
      state: "connected",
      message: `Connected to local server at ${session.origin}`,
    });
    return session;
  }

  async checkHealth(): Promise<HealthStatus> {
    if (isTauriEnvironment()) {
      const { invoke } = await import("@tauri-apps/api/core");
      const payload = await invoke<HealthPayload>("health");
      return {
        healthy: payload.healthy,
        latencyMs: payload.latency_ms,
        serverVersion: payload.server_version,
      };
    }

    if (!this.activeSession) {
      return { healthy: false, latencyMs: 0 };
    }
    const start = performance.now();
    try {
      const res = await fetch(`${this.activeSession.origin}/api/health`, {
        headers: {
          Authorization: `Bearer ${this.activeSession.token}`,
        },
      });
      const latencyMs = Math.round(performance.now() - start);
      if (!res.ok) {
        return { healthy: false, latencyMs };
      }
      const data = (await res.json()) as { version?: string };
      return { healthy: true, latencyMs, serverVersion: data.version };
    } catch {
      return { healthy: false, latencyMs: Math.round(performance.now() - start) };
    }
  }

  async disconnect(): Promise<void> {
    if (isTauriEnvironment()) {
      const { invoke } = await import("@tauri-apps/api/core");
      await invoke("stop_local");
    }
    if (typeof window !== "undefined") {
      sessionStorage.removeItem("coperceive-token");
    }
    this.activeSession = null;
    this.updateStatus({ state: "disconnected" });
  }

  onStatusChange(callback: (status: TargetStatus) => void): () => void {
    this.statusListeners.add(callback);
    callback(this.currentStatus);
    return () => this.statusListeners.delete(callback);
  }

  onLog(callback: (line: string) => void): () => void {
    this.logListeners.add(callback);
    return () => this.logListeners.delete(callback);
  }

  private updateStatus(status: TargetStatus) {
    this.currentStatus = status;
    for (const listener of this.statusListeners) {
      listener(status);
    }
  }
}

export type ImportImages = "full" | "preview" | "none";

export interface ImportProgress {
  event: string;
  path?: string;
  error?: string;
  line?: string;
  done?: number;
  total?: number;
  bytes?: number;
  code?: number;
  skipped?: boolean;
}

export async function startImport(options: {
  source: string;
  dest: string;
  images: ImportImages;
  mediaRoots: string[];
  griffinRoot: string;
}): Promise<void> {
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("import_from_folder", {
    source: options.source,
    dest: options.dest,
    images: options.images,
    mediaRoots: options.mediaRoots,
    griffinRoot: options.griffinRoot || null,
  });
}

export async function cancelImport(): Promise<void> {
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("cancel_import");
}

export async function onImportProgress(
  callback: (event: ImportProgress) => void,
): Promise<() => void> {
  const { listen } = await import("@tauri-apps/api/event");
  return listen<ImportProgress>("import-progress", (event) => {
    callback(event.payload);
  });
}

export async function getStorageInfo(): Promise<import("./types").StorageStats | null> {
  if (isTauriEnvironment()) {
    try {
      const { invoke } = await import("@tauri-apps/api/core");
      return await invoke<import("./types").StorageStats>("get_storage_info");
    } catch {
      return null;
    }
  }
  return {
    library_root: "/scenes",
    total_bytes: 1084227600384,
    free_bytes: 107374182400,
    used_bytes: 1048576,
    scene_count: 1,
    volume_name: "Macintosh HD",
    is_configured: true,
  };
}

export async function setLibraryRoot(newRoot: string): Promise<import("./types").StorageStats | null> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<import("./types").StorageStats>("set_library_root", { newRoot });
  }
  return null;
}

export async function moveLibraryRoot(newRoot: string): Promise<import("./types").StorageStats | null> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<import("./types").StorageStats>("move_library_root", { newRoot });
  }
  return null;
}

export async function getLibraryScenes(): Promise<import("./types").LibrarySceneInfo[]> {
  if (isTauriEnvironment()) {
    try {
      const { invoke } = await import("@tauri-apps/api/core");
      return await invoke<import("./types").LibrarySceneInfo[]>("get_library_scenes");
    } catch {
      return [];
    }
  }
  try {
    const res = await fetch(`${apiBase()}/api/scenes`);
    if (res.ok) {
      const data = (await res.json()) as unknown;
      if (Array.isArray(data)) {
        return data.map((s: { scene_id?: string; has_thumbnail?: boolean }) => ({
          scene_id: s.scene_id ?? "scene",
          path: s.scene_id ?? "scene",
          dataset_name: "Local Scenes",
          size_bytes: 1048576,
          agent_count: 1,
          has_images: "full" as const,
          has_map: true,
          is_complete: true,
          is_valid: true,
          has_thumbnail: Boolean(s.has_thumbnail),
        }));
      }
    }
  } catch {}
  return [];
}

export type SceneSearchAnswer = components["schemas"]["SceneSearchAnswer"];

/**
 * One answer for the Library's search box (docs/guides/search-scenes.md): the state of the
 * scene index, one step of building it, or a search. The desktop app runs
 * `coperceive scenes app` on the library folder; a page served by `coperceive serve` asks
 * that server's scene-search routes. Both give the same document, and nothing else is asked.
 */
export async function askSceneSearch(
  request: "state" | "build" | "search",
  query = "",
): Promise<SceneSearchAnswer> {
  const searching = request === "search";
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<SceneSearchAnswer>("library_scene_search", {
      request,
      query: searching ? query : null,
    });
  }
  const token = typeof sessionStorage !== "undefined" ? sessionStorage.getItem("coperceive-token") || "" : "";
  const headers: Record<string, string> = authHeaders(token);
  if (request !== "state") headers["X-Coperceive-Request"] = "1";
  if (searching) headers["Content-Type"] = "application/json";
  let res: Response;
  try {
    res = await fetch(`${apiBase()}${searching ? "/api/scene-search" : "/api/scene-search/index"}`, {
      method: request === "state" ? "GET" : "POST",
      headers,
      body: searching ? JSON.stringify({ query }) : undefined,
    });
  } catch {
    throw new Error("The local server cannot be reached. Check that it is still running, then try again.");
  }
  if (!res.ok) {
    const detail = await errorDetail(res);
    // A refusal comes with its own sentence; a bare status needs one.
    throw new Error(
      detail.startsWith("HTTP ")
        ? `The local server did not answer the scene search (${detail}). Try again; if it keeps happening, restart the server.`
        : detail,
    );
  }
  return (await res.json()) as SceneSearchAnswer;
}

export type SceneQueryTranslation = components["schemas"]["SceneQueryTranslation"];

/**
 * The optional plain-English part of the search box (docs/guides/search-scenes.md): the query
 * the user's language model server writes for `sentence`. The desktop app runs
 * `coperceive scenes translate`; a page served by `coperceive serve` asks that server's
 * translate route. Both check the address where the request is sent and give the same
 * document. The query comes back to be shown and edited; nothing is searched.
 */
export async function askQueryTranslation(
  sentence: string,
  endpoint: string,
  model: string,
): Promise<SceneQueryTranslation> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<SceneQueryTranslation>("library_query_translate", {
      sentence,
      endpoint,
      model: model || null,
    });
  }
  const token = typeof sessionStorage !== "undefined" ? sessionStorage.getItem("coperceive-token") || "" : "";
  const headers: Record<string, string> = {
    ...authHeaders(token),
    "X-Coperceive-Request": "1",
    "Content-Type": "application/json",
  };
  let res: Response;
  try {
    res = await fetch(`${apiBase()}/api/scene-search/translate`, {
      method: "POST",
      headers,
      body: JSON.stringify({ sentence, endpoint, model }),
    });
  } catch {
    throw new Error("The local server cannot be reached. Check that it is still running, then try again.");
  }
  if (!res.ok) {
    const detail = await errorDetail(res);
    throw new Error(
      detail.startsWith("HTTP ")
        ? `The local server did not answer the translation (${detail}). Try again; if it keeps happening, restart the server.`
        : detail,
    );
  }
  return (await res.json()) as SceneQueryTranslation;
}

export type DatasetStatsList = components["schemas"]["DatasetStatsList"];
export type DatasetReport = components["schemas"]["DatasetReport"];

/**
 * One answer for the Library's dataset report (docs/guides/compare-datasets.md): with `folders`
 * null, the statistics documents of the library folder and of each folder directly in it; with
 * folders, the report of those documents in that order. The desktop app runs
 * `coperceive dataset app` on the library folder; a page served by `coperceive serve` asks that
 * server's dataset-stats routes. Both give the same document.
 */
async function datasetReportAnswer(folders: readonly string[] | null): Promise<unknown> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke("library_dataset_report", { folders: folders === null ? null : [...folders] });
  }
  const token = typeof sessionStorage !== "undefined" ? sessionStorage.getItem("coperceive-token") || "" : "";
  const headers: Record<string, string> = authHeaders(token);
  if (folders !== null) {
    headers["X-Coperceive-Request"] = "1";
    headers["Content-Type"] = "application/json";
  }
  let res: Response;
  try {
    res = await fetch(`${apiBase()}/api/dataset-stats${folders === null ? "" : "/report"}`, {
      method: folders === null ? "GET" : "POST",
      headers,
      body: folders === null ? undefined : JSON.stringify({ folders }),
    });
  } catch {
    throw new Error("The local server cannot be reached. Check that it is still running, then try again.");
  }
  if (!res.ok) {
    const detail = await errorDetail(res);
    throw new Error(
      detail.startsWith("HTTP ")
        ? `The local server did not answer the dataset report (${detail}). Try again; if it keeps happening, restart the server.`
        : detail,
    );
  }
  return (await res.json()) as unknown;
}

/** The statistics documents the Library's folder holds. */
export async function listDatasetStats(): Promise<DatasetStatsList> {
  return (await datasetReportAnswer(null)) as DatasetStatsList;
}

/** The report of the documents of `folders`, in that order (the first is the reference). */
export async function makeDatasetReport(folders: readonly string[]): Promise<DatasetReport> {
  return (await datasetReportAnswer(folders)) as DatasetReport;
}

/**
 * What the desktop shell hands over for a shared link (`coperceive://open?…`): the query of
 * the place a link names, or the bare fact that a link was refused.
 */
export type ViewLinkDelivery = { kind: "open"; query: string } | { kind: "refused" };

/** A delivery as the shell hands it over, with whether a viewer window is open at that moment. */
export type ViewLinkTaken = { delivery: ViewLinkDelivery; scene_open: boolean };

/** The shared link that waits in the desktop shell, once; null when none does. */
export async function takeViewLink(): Promise<ViewLinkTaken | null> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return (await invoke<ViewLinkTaken | null>("take_view_link")) ?? null;
  }
  return null;
}

/** Calls back when a shared link arrives while the app runs: it then waits for `takeViewLink`. */
export async function onViewLink(callback: () => void): Promise<() => void> {
  if (isTauriEnvironment()) {
    const { listen } = await import("@tauri-apps/api/event");
    return listen("view-link", () => callback());
  }
  return () => {};
}

/** Reads the small import-time preview for a library card (null when absent). */
export async function libraryThumbnail(scenePath: string): Promise<number[] | null> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<number[] | null>("library_thumbnail", { scenePath });
  }
  return null;
}

export async function deleteLibraryScene(scenePath: string): Promise<void> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("delete_library_scene", { scenePath });
  }
}

async function controllerPost<T>(endpoint: string, body: unknown): Promise<T> {
  const port = window.__COPERCEIVE_CTRL_PORT__;
  const secret = window.__COPERCEIVE_CTRL_SECRET__ || "";
  const res = await fetch(`http://127.0.0.1:${port}${endpoint}`, {
    method: "POST",
    headers: {
      "Authorization": `Bearer ${secret}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`Controller request failed (${res.status}): ${text}`);
  }
  return res.json() as Promise<T>;
}

/**
 * True in the viewer window: a desktop page served by the scene server. Tauri
 * injects its IPC object there too, but no backend command is permitted for
 * that window, so screens that need them (Library, Get data, HPC) must never
 * render here; it reaches the app through the loopback controller instead.
 */
export function isViewerWindow(): boolean {
  return typeof window !== "undefined" && Boolean(window.__COPERCEIVE_VIEWER_WINDOW__);
}

async function controllerGet<T>(endpoint: string): Promise<T> {
  const port = window.__COPERCEIVE_CTRL_PORT__;
  const secret = window.__COPERCEIVE_CTRL_SECRET__ || "";
  const res = await fetch(`http://127.0.0.1:${port}${endpoint}`, {
    headers: { Authorization: `Bearer ${secret}` },
  });
  if (!res.ok) {
    throw new Error(`Controller request failed (${res.status})`);
  }
  return res.json() as Promise<T>;
}

/** Every scene of the open cluster dataset and its state, as the main window last saw it. */
export interface DatasetSceneList {
  scenes: { scene_id: string; state: string }[];
  /** The dataset's name ("V2XSET train") and its server; absent from an older main window. */
  label?: string;
  server?: string;
}

export async function getDatasetScenes(): Promise<DatasetSceneList | null> {
  if (isTauriEnvironment() && isViewerWindow()) {
    const body = await viewerInvoke<{ dataset: DatasetSceneList | null }>("viewer_get_dataset_scenes");
    return body.dataset && Array.isArray(body.dataset.scenes) ? body.dataset : null;
  }
  if (!hasDesktopController()) {
    return null;
  }
  const body = await controllerGet<{ dataset: DatasetSceneList | null }>("/dataset-scenes");
  return body.dataset && Array.isArray(body.dataset.scenes) ? body.dataset : null;
}

/** Name the viewer window after the scene it shows. */
export async function setViewerTitle(scene: string): Promise<void> {
  if (!isViewerWindow()) return;
  if (isTauriEnvironment()) {
    await viewerInvoke("viewer_set_title", { scene });
    return;
  }
  if (hasDesktopController()) {
    await controllerPost("/viewer-title", { scene });
  }
}

/** Ask the main window to show the prepare preview for one scene (confirmed there). */
export async function prepareSceneInMainWindow(sceneId: string): Promise<boolean> {
  if (isTauriEnvironment() && isViewerWindow()) {
    return await viewerInvoke<boolean>("viewer_prepare_scene", { sceneId });
  }
  if (hasDesktopController()) {
    const resp = await controllerPost<{ shown?: boolean }>("/prepare-scene", { scene_id: sceneId });
    return Boolean(resp.shown);
  }
  return false;
}

/** Whether this page can hand a fault studio job to the main window: the app's viewer window. */
export function canAskStudioJob(): boolean {
  return isTauriEnvironment() && isViewerWindow();
}

/** Ask New experiment in the main window for a job (null: only show it); true when it is shown. */
export async function askStudioJob(request: import("./studioJob").StudioRequest | null): Promise<boolean> {
  return await viewerInvoke<boolean>("viewer_studio_job", { request });
}

/** The fault studio's planned request and submitted jobs, as the app last read them. */
export async function studioJobs(): Promise<{
  planned: import("./studioJob").StudioRequest | null;
  jobs: import("./studioJob").StudioJob[];
}> {
  return await viewerInvoke("viewer_studio_jobs");
}

/** Bring the main window forward on its Library (from the viewer window). */
export async function showLibrary(): Promise<boolean> {
  if (isTauriEnvironment() && isViewerWindow()) {
    return await viewerInvoke<boolean>("viewer_show_library");
  }
  if (hasDesktopController()) {
    const resp = await controllerPost<{ shown?: boolean }>("/show-library", {});
    return Boolean(resp.shown);
  }
  return false;
}

/** Open the native dataset picker dialog from the viewer window. */
export async function openFolderDialog(): Promise<void> {
  if (isTauriEnvironment() && isViewerWindow()) {
    await viewerInvoke("viewer_open_folder_dialog");
    return;
  }
  if (hasDesktopController()) {
    await controllerPost("/open-dialog", {});
  }
}

export async function revealInFinder(path?: string): Promise<void> {
  if (isTauriEnvironment()) {
    if (isViewerWindow()) {
      await viewerInvoke("viewer_reveal_last_export");
      return;
    }
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("reveal_in_finder", { path: path || "" });
    return;
  }
  if (hasDesktopController()) {
    await controllerPost("/reveal-in-finder", {});
  }
}

export async function pickSavePath(
  defaultName: string,
  extension: string,
): Promise<string | null> {
  if (isTauriEnvironment()) {
    try {
      if (isViewerWindow()) {
        return await viewerInvoke<string | null>("viewer_pick_save_path", {
          defaultName,
          extension,
        });
      }
      const { invoke } = await import("@tauri-apps/api/core");
      return await invoke<string | null>("pick_save_path", {
        defaultName,
        extension,
      });
    } catch {
      return null;
    }
  }
  if (hasDesktopController()) {
    try {
      const resp = await controllerPost<{ status: string; path?: string | null }>("/export-pick", {
        default_name: defaultName,
        extension,
      });
      return resp.path ?? null;
    } catch {
      return null;
    }
  }
  return null;
}

export async function pickBundleFile(): Promise<string | null> {
  if (typeof window === "undefined" || !window.__TAURI_INTERNALS__) return null;
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string | null>("pick_bundle_file");
  } catch {
    return null;
  }
}

export interface BundleFileRow {
  path: string;
  sha256: string;
  size: number;
  kind: string;
}

export interface BundleManifest {
  schema: string;
  schema_version: number;
  title: string;
  run_id: string;
  app_version: string;
  contents: BundleFileRow[];
  total_bytes?: number;
  licences?: Array<Record<string, string>>;
  privacy?: Record<string, unknown>;
  /** The export's sensor decision: included only for demo scenes the exporter opted in for. */
  sensor_data?: { status: "included" | "omitted"; reason: string; licence?: string | null; bytes?: number };
  /** Links left out of the bundle by their path in it (a prepared scene's raw camera link). */
  omitted_links?: string[];
}

export async function bundlePreview(
  runId: string,
  scenesRoot: string,
  predictionsRoot: string,
  frames = "worst:6",
  title = "",
  datasetId = "",
  includeSensorData = false,
  sensorMaxBytes: number | null = null,
  includeFullPredictions = false,
  markers: string[] = [],
): Promise<BundleManifest> {
  if (typeof window === "undefined" || !window.__TAURI_INTERNALS__) {
    throw new Error("Bundle export needs the desktop app.");
  }
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke<BundleManifest>("bundle_preview", {
    runId, scenesRoot, predictionsRoot, frames, title,
    datasetId: datasetId || null, includeSensorData, sensorMaxBytes,
    includeFullPredictions, markers,
  });
}

export async function bundleExport(
  runId: string,
  scenesRoot: string,
  predictionsRoot: string,
  out: string,
  frames = "worst:6",
  title = "",
  datasetId = "",
  includeSensorData = false,
  sensorMaxBytes: number | null = null,
  includeFullPredictions = false,
  markers: string[] = [],
): Promise<string> {
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke<string>("bundle_export", {
    runId, scenesRoot, predictionsRoot, out, frames, title,
    datasetId: datasetId || null, includeSensorData, sensorMaxBytes,
    includeFullPredictions, markers,
  });
}

export async function openBundle(file: string): Promise<{ root: string; manifest: BundleManifest }> {
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke<{ root: string; manifest: BundleManifest }>("bundle_open", { file });
}


export async function openBundleViewer(file: string): Promise<{ root: string; manifest: BundleManifest }> {
  const { invoke } = await import("@tauri-apps/api/core");
  return invoke<{ root: string; manifest: BundleManifest }>("bundle_open_viewer", { file });
}

export async function saveExportedFile(
  sourceRelative?: string,
  bytes?: Uint8Array,
): Promise<string> {
  if (isTauriEnvironment()) {
    if (isViewerWindow()) {
      return await viewerInvoke<string>("viewer_save_exported_file", {
        sourceRelative,
        bytes: bytes ? Array.from(bytes) : undefined,
      });
    }
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string>("save_exported_file", {
      sourceRelative,
      bytes: bytes ? Array.from(bytes) : undefined,
    });
  }
  if (hasDesktopController()) {
    const resp = await controllerPost<{ status: string; path: string }>("/export-save", {
      source_relative: sourceRelative,
      bytes: bytes ? Array.from(bytes) : undefined,
    });
    return resp.path;
  }
  throw new Error("Desktop export only available in desktop environment");
}

export async function datasetDryRun(
  datasetId: string,
  presetId: string,
): Promise<import("./types").DryRunResult> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<import("./types").DryRunResult>("dataset_dry_run", {
      datasetId,
      presetId,
    });
  }
  throw new Error("Tauri environment required for dry-run");
}

export async function startDatasetJob(
  datasetId: string,
  presetId: string,
  acceptTerms: boolean,
): Promise<void> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("start_dataset_job", {
      datasetId,
      presetId,
      acceptTerms,
    });
  }
}

export async function loadDatasetCatalog(): Promise<import("./types").CatalogDataset[]> {
  if (!isTauriEnvironment()) {
    throw new Error("Open the desktop app to see the dataset list.");
  }
  const { invoke } = await import("@tauri-apps/api/core");
  return await invoke<import("./types").CatalogDataset[]>("dataset_catalog");
}

export async function setAutoDownloadUpdates(enabled: boolean): Promise<void> {
  if (!isTauriEnvironment()) return;
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("set_auto_download_updates", { enabled });
}

export async function pauseDatasetJob(): Promise<void> {
  if (!isTauriEnvironment()) return;
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("pause_dataset_job");
}

export async function resumeDatasetJob(): Promise<void> {
  if (!isTauriEnvironment()) return;
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("resume_dataset_job");
}

export async function cancelDatasetJob(): Promise<void> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("cancel_dataset_job");
  }
}

export async function onDatasetProgress(
  callback: (event: import("./types").DatasetProgressEvent) => void,
): Promise<() => void> {
  if (isTauriEnvironment()) {
    const { listen } = await import("@tauri-apps/api/event");
    return listen<import("./types").DatasetProgressEvent>("dataset-progress", (event) => {
      callback(event.payload);
    });
  }
  return () => {};
}

/** One finding of a scene check: a row the validate report itself calls a finding. */
export interface SceneFinding {
  /** "read" (the scene could not be read), or one of the document's `checks`. */
  check: string;
  /** The report's own word: "hard_failure", or a pose warning's severity ("warning"). */
  level: string;
  kind: string;
  scene_id: string;
  /** One line, ready to show. */
  message: string;
  /** Present only where the report names an agent. */
  agent_id?: string;
  /** Scene time in microseconds. Present only where the report has one (pose warnings). */
  time_us?: number;
}

/** What `coperceive validate --progress-json` prints last (`coperceive-validate-findings-1`). */
export interface SceneCheckDocument {
  schema: string;
  /** The six checks, in the order they run. */
  checks: string[];
  summary: {
    scenes_read: number | null;
    scenes_failed: number | null;
    missing_frames: number | null;
    /** Every pose warning; the report lists at most 20 per scene (`warnings_listed`). */
    warning_count: number;
    warnings_listed: number;
    hard_failure_count: number | null;
  };
  findings: SceneFinding[];
}

/** A kept scene check (`coperceive-scene-check-1`), from the run that set the Library's flag. */
export interface SceneCheck {
  schema: string;
  scene_path: string;
  manifest_mtime_ms: number;
  valid: boolean;
  document: SceneCheckDocument;
}

/** The Tauri event that carries one progress line of a running scene check. */
export const SCENE_CHECK_PROGRESS_EVENT = "scene-check-progress";

/**
 * One progress line of `check_scene`: the line's own fields plus the app's. The CLI's
 * `written` and `result` lines are not sent: the first names files in a working folder
 * that is gone when the check returns, and the second is the check's return value.
 */
export interface SceneCheckProgress {
  requestId: string;
  /** "started", "loading", "scenes", "reading", "check", "scene" or "working". */
  event: string;
  elapsedMs?: number;
  /** The scene folder's name. Not the scene's id, which a finding has as `scene_id`. */
  folder?: string;
  /** check: the check that is starting, its place (from 1) and how many there are. */
  check?: string;
  index?: number;
  total?: number;
}

/** The status line for a progress event, or null for an event that changes nothing on screen. */
export function sceneCheckProgressText(progress: SceneCheckProgress): string | null {
  if (progress.event === "check" && progress.index !== undefined && progress.total !== undefined) {
    return `Checking ${progress.index} of ${progress.total} checks…`;
  }
  if (progress.event === "reading") return "Reading the scene…";
  if (progress.event === "started" || progress.event === "loading") return "Starting the check…";
  return null;
}

/**
 * Checks one local scene off the UI thread and returns the kept result. Progress arrives
 * through `onSceneCheckProgress(requestId, …)`; `cancelSceneCheck(requestId)` stops it,
 * and the promise then rejects with "The check was stopped. Nothing was saved.".
 */
export async function checkScene(
  scenePath: string,
  requestId: string = newRequestId(),
): Promise<SceneCheck> {
  if (!isTauriEnvironment()) {
    throw new Error("Checking a scene is only available in the desktop app.");
  }
  return await invokeTauri<SceneCheck>("check_scene", { scenePath, requestId });
}

/**
 * Stops a running `checkScene`. Harmless for an id that finished or never started. Scene
 * checks are stopped by the command that stops cluster commands, so the two share one
 * space of request ids: use a fresh id (`newRequestId`) for each check.
 */
export async function cancelSceneCheck(requestId: string): Promise<void> {
  await cancelClusterCommand(requestId);
}

/** The kept check of a scene, or null when it was never checked or changed on disk since. */
export async function readSceneCheck(scenePath: string): Promise<SceneCheck | null> {
  if (!isTauriEnvironment()) return null;
  return await invokeTauri<SceneCheck | null>("read_scene_check", { scenePath });
}

/** Where "Save report" wrote the kept report of a scene: the CLI's two files, by full path. */
export interface SavedSceneReport {
  folder: string;
  json: string;
  markdown: string;
}

/**
 * "Save report": the app asks for a folder (its own dialog, so the page never names one)
 * and copies the scene's kept report there as `coperceive-validate.json` and
 * `coperceive-validate.md`, the bytes the CLI wrote. It refuses a folder inside the scene
 * and never overwrites a file. Resolves to null when the dialog was closed without a choice.
 */
export async function saveSceneCheckReport(scenePath: string): Promise<SavedSceneReport | null> {
  if (!isTauriEnvironment()) {
    throw new Error("Saving a check report is only available in the desktop app.");
  }
  return await invokeTauri<SavedSceneReport | null>("save_scene_check_report", { scenePath });
}

/** Calls `callback` for each progress event of one `checkScene`; returns the unsubscribe. */
export async function onSceneCheckProgress(
  requestId: string,
  callback: (progress: SceneCheckProgress) => void,
): Promise<() => void> {
  return await listenTauri<unknown>(SCENE_CHECK_PROGRESS_EVENT, (payload) => {
    const progress = payload as Partial<SceneCheckProgress> | null;
    if (progress && progress.requestId === requestId && typeof progress.event === "string") {
      callback(progress as SceneCheckProgress);
    }
  });
}

/** Live state of a run submitted from this app. */
export async function jobWatchStatus(
  profileId: string,
  planId: string,
  jobId: string,
): Promise<JobWatchStatus> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<JobWatchStatus>("job_watch_status", { profileId, planId, jobId });
  }
  throw new Error("Watching a run is only available in the desktop app.");
}

/** A bounded tail of the run's stdout or stderr log. */
export async function jobWatchLogs(
  profileId: string,
  planId: string,
  jobId: string,
  stream: "stdout" | "stderr",
  lines = 50,
): Promise<JobLogTail> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<JobLogTail>("job_watch_logs", { profileId, planId, jobId, stream, lines });
  }
  throw new Error("Reading a job log is only available in the desktop app.");
}

/** The command that cancels this job, as the app would run it. Asking contacts no server. */
export async function cancelRunJobCommand(jobId: string): Promise<string> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string>("cancel_run_job_command", { jobId });
  }
  throw new Error("Cancelling a run is only available in the desktop app.");
}

/** Cancels a pending/running job with the command the user confirmed; any other text is refused. */
export async function cancelRunJob(
  profileId: string,
  planId: string,
  jobId: string,
  command: string,
): Promise<JobCancelResult> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<JobCancelResult>("cancel_run_job", { profileId, planId, jobId, command });
  }
  throw new Error("Cancelling a run is only available in the desktop app.");
}

/** One bounded read of the run's streamed predictions.jsonl. */
export async function predictionStream(
  profileId: string,
  planId: string,
  offset: number,
  maxBytes = 65536,
): Promise<PredictionTail> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<PredictionTail>("prediction_stream", { profileId, planId, offset, maxBytes });
  }
  throw new Error("Following a run's predictions is only available in the desktop app.");
}

/** The pipeline's final metrics.json, or null while it does not exist. */
export async function runMetrics(profileId: string, planId: string): Promise<MetricsReport | null> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<MetricsReport | null>("run_metrics", { profileId, planId });
  }
  throw new Error("The run report is only available in the desktop app.");
}

/** A scored built-in run's evaluation.json, or null when it was not scored (yet). */
export async function runEvaluation(profileId: string, planId: string): Promise<EvaluationRecord | null> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<EvaluationRecord | null>("run_evaluation", { profileId, planId });
  }
  throw new Error("The scoring record is only available in the desktop app.");
}

/**
 * The import that opening this run's predictions runs on the server, or null for a built-in
 * run, whose predictions are only read. Asking reads small files there and changes nothing.
 */
export async function openPredictionsCommand(profileId: string, planId: string): Promise<string | null> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string | null>("open_predictions_command", { profileId, planId });
  }
  throw new Error("Opening predictions is only available in the desktop app.");
}

/**
 * Opens the viewer on the run's predictions. `command` is the import the user confirmed, for
 * a run that needs one; such a run is refused without exactly that text.
 */
export async function openPredictions(
  profileId: string,
  planId: string,
  command: string | null,
): Promise<ImportedPredictions> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<ImportedPredictions>("open_predictions", { profileId, planId, command });
  }
  throw new Error("Opening predictions is only available in the desktop app.");
}

/** The repro card for one finished run, built by `coperceive repro export`. */
export async function previewReproCard(
  profileId: string,
  planId: string,
  timeLimit: string | null,
): Promise<Record<string, unknown>> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<Record<string, unknown>>("preview_repro_card", {
      profileId,
      planId,
      timeLimit,
      gpus: null,
      memory: null,
    });
  }
  throw new Error("Exporting a repro card is only available in the desktop app.");
}

/** What "Show capsule" will do for a run; nothing runs on the cluster yet. */
export interface CapsuleCommand {
  /** A built-in model run: its capsule is built on the cluster by `command`. */
  builtin: boolean;
  /** The exact SSH command, shown for confirmation; null for a custom pipeline. */
  command: string | null;
}

/** A capsule exactly as the cluster's `coperceive repro export --capsule` printed it. */
export interface CapsulePreview {
  text: string;
  schema_version: number;
}

export async function capsuleCommand(
  profileId: string,
  planId: string,
  timeLimit: string | null,
): Promise<CapsuleCommand> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<CapsuleCommand>("capsule_command", { profileId, planId, timeLimit });
  }
  throw new Error("A run's capsule is only available in the desktop app.");
}

/** Runs the confirmed `command` on the cluster; the app checks it is still the same command. */
export async function previewCapsule(
  profileId: string,
  planId: string,
  timeLimit: string | null,
  command: string,
): Promise<CapsulePreview> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<CapsulePreview>("preview_capsule", { profileId, planId, timeLimit, command });
  }
  throw new Error("A run's capsule is only available in the desktop app.");
}

/** One name of a capsule's job, and where a rerun in the app takes its path from. */
export interface RerunBinding {
  name: string;
  /** `file`, `dir` or `interpreter`, as the job records it. */
  kind: string;
  /** The last part of the path when the job was planned: a hint, never a path. */
  file_name: string | null;
  /** What gives the path when the server profile does; null for a path you give. */
  from_profile: string | null;
}

/** A capsule file the app's own coperceive checked, and what its rerun needs. */
export interface CapsuleImport {
  path: string;
  text: string;
  rerun: {
    capsule_id: string;
    rerun_of: string;
    plugin: string;
    model: string;
    bindings: RerunBinding[];
  };
}

/** A capsule's job planned again under a new plan id; nothing was submitted. */
export interface CapsuleRerun {
  capsule_id: string;
  rerun_of: string;
  plan_id: string;
  /** The options that render `preview`: send them back unchanged with its hash. */
  options: SubmitOptions;
  preview: SubmissionPreview;
  /** Facts of the capsule the app does not check, one sentence each. */
  notes: string[];
  /** For a job the app wrote: whether the script is the recorded one but for the plan id. */
  script_note?: string | null;
}

export async function pickCapsuleFile(): Promise<string | null> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<string | null>("pick_capsule_file");
  }
  throw new Error("Running a capsule again is only available in the desktop app.");
}

/** Reads and checks a capsule file on this computer; runs nothing on a server. */
export async function importCapsule(path: string): Promise<CapsuleImport> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<CapsuleImport>("import_capsule", { path });
  }
  throw new Error("Running a capsule again is only available in the desktop app.");
}

/** Plans the capsule's job again with these paths, saves the plan and renders its script. */
export async function planCapsuleRerun(
  profileId: string,
  path: string,
  bindings: Record<string, string>,
): Promise<CapsuleRerun> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<CapsuleRerun>("plan_capsule_rerun", { profileId, path, bindings });
  }
  throw new Error("Running a capsule again is only available in the desktop app.");
}

/** The app's submitted runs from Slurm accounting, newest first. */
export async function listRunHistory(profileId: string, limit = 50): Promise<RunHistoryEntry[]> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<RunHistoryEntry[]>("list_run_history", { profileId, limit });
  }
  throw new Error("The run history is only available in the desktop app.");
}

export interface TownMapProgress {
  event?: string;
  stage?: string;
  percent?: number;
  message?: string;
}

export interface TownMapResult {
  map_name: string;
  maps_root: string;
  directory: string;
  source: string;
  licence: string;
  licence_url: string;
  sha256: string;
  alignment: { measured: boolean; chosen?: string; residual_median_m?: number | null };
}

/** Download, ingest and align the official Town03 map for a library scene. */
export async function downloadTownMap(scenePath: string): Promise<TownMapResult> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<TownMapResult>("download_town_map", { scenePath });
  }
  throw new Error("Map download is only available in the desktop app.");
}

/** Progress events emitted while the map is downloaded, parsed and aligned. */
export async function onTownMapProgress(
  callback: (event: TownMapProgress) => void,
): Promise<() => void> {
  if (isTauriEnvironment()) {
    const { listen } = await import("@tauri-apps/api/event");
    return listen<TownMapProgress>("town-map-progress", (event) => callback(event.payload));
  }
  return () => {};
}

export interface DesktopUpdateCheckResult {
  status: "available" | "uptodate" | "unsupported" | "error";
  version?: string;
  notes?: string;
  pub_date?: string;
  message?: string;
  error?: string;
  is_network?: boolean;
}

/** Checks for application updates via Tauri IPC (or the test controller in non-Tauri tests). */
export async function checkDesktopUpdate(isManual = false, updateUrl?: string): Promise<DesktopUpdateCheckResult> {
  const override = updateUrl || (typeof window !== "undefined" ? window.__COPERCEIVE_UPDATE_URL__ : undefined);
  if (isTauriEnvironment()) {
    if (isViewerWindow()) {
      return await viewerInvoke<DesktopUpdateCheckResult>("viewer_check_update", {
        isManual,
        updateUrl: override,
      });
    }
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<DesktopUpdateCheckResult>("check_desktop_update", {
      isManual,
      updateUrl: override,
    });
  }
  if (hasDesktopController()) {
    return await controllerPost<DesktopUpdateCheckResult>("/updater-check", {
      is_manual: isManual,
      update_url: override,
    });
  }
  throw new Error("Desktop updater bridge not available");
}

/** Downloads, verifies signature and installs the pending update via Tauri IPC (or the test controller in non-Tauri tests). */
export async function installDesktopUpdate(updateUrl?: string): Promise<void> {
  const override = updateUrl || (typeof window !== "undefined" ? window.__COPERCEIVE_UPDATE_URL__ : undefined);
  if (isTauriEnvironment()) {
    if (isViewerWindow()) {
      await viewerInvoke("viewer_install_update", { updateUrl: override });
      return;
    }
    const { invoke } = await import("@tauri-apps/api/core");
    await invoke("install_desktop_update", { updateUrl: override });
    return;
  }
  if (hasDesktopController()) {
    await controllerPost<{ status: string }>("/updater-install", {
      update_url: override,
    });
    return;
  }
  throw new Error("Desktop updater bridge not available");
}


/** What Open Folder's folder check shows; read from the folder's scene manifests. */
export interface FolderCheck {
  path: string;
  kind: "scene" | "library" | "folder" | "none";
  scene_ids: string[];
  modalities: string[];
  has_map: boolean;
  size_bytes: number;
  in_library: boolean;
  problem: string | null;
}

export async function inspectFolder(path: string): Promise<FolderCheck | null> {
  if (!path.trim() || !isTauriEnvironment()) {
    return null;
  }
  const { invoke } = await import("@tauri-apps/api/core");
  return await invoke<FolderCheck>("inspect_folder", { path });
}

/**
 * Call `handler` with the first path dropped anywhere on the window (Tauri's
 * webview drag-drop; a browser drop carries no path, so it is ignored there).
 * `onHover` says whether something is being dragged over the window.
 */
export async function onFolderDrop(
  handler: (path: string) => void,
  onHover?: (hovering: boolean) => void,
): Promise<() => void> {
  if (!isTauriEnvironment()) {
    return () => undefined;
  }
  const { getCurrentWebview } = await import("@tauri-apps/api/webview");
  return await getCurrentWebview().onDragDropEvent((event) => {
    const payload = event.payload;
    if (payload.type === "enter" || payload.type === "over") {
      onHover?.(true);
    } else if (payload.type === "leave") {
      onHover?.(false);
    } else if (payload.type === "drop") {
      onHover?.(false);
      const first = payload.paths[0];
      if (first) handler(first);
    }
  });
}

export type DiagnosticsInvoke = (cmd: string, args?: Record<string, unknown>) => Promise<unknown>;

let diagnosticsInvoke: DiagnosticsInvoke | null = null;

/** Test-only injection for the diagnostics commands; production leaves it null. */
export function _setDiagnosticsInvokeForTesting(fn: DiagnosticsInvoke | null): void {
  diagnosticsInvoke = fn;
}

async function invokeDiagnostics<T>(cmd: string, args?: Record<string, unknown>): Promise<T> {
  if (diagnosticsInvoke) return (await diagnosticsInvoke(cmd, args)) as T;
  const { invoke } = await import("@tauri-apps/api/core");
  return await invoke<T>(cmd, args);
}
export interface DiagnosticsReport {
  preview: string;
  crashes: number;
  bytes: number;
}

export interface StartupCrash {
  schema: string;
  kind: string;
  timestamp_unix: number;
  version: string;
  commit: string;
  message: string;
  location?: string | null;
}

export async function buildDiagnosticsReport(context: Record<string, unknown>): Promise<DiagnosticsReport | null> {
  if (!isTauriEnvironment()) return null;
  try {
    return await invokeDiagnostics<DiagnosticsReport>("diagnostics_build_report", { context });
  } catch {
    return null;
  }
}

export async function copyDiagnosticsText(
  context: Record<string, unknown>,
  note: string,
): Promise<boolean> {
  if (!isTauriEnvironment()) {
    return false;
  }
  try {
    await invokeDiagnostics("diagnostics_copy_text", { context, note });
    return true;
  } catch {
    return false;
  }
}

export async function saveDiagnosticsZip(
  context: Record<string, unknown>,
  note: string,
): Promise<string | null> {
  if (!isTauriEnvironment()) return null;
  try {
    return await invokeDiagnostics<string | null>("diagnostics_save_zip", { context, note });
  } catch {
    return null;
  }
}

export async function startupCrash(): Promise<StartupCrash | null> {
  if (!isTauriEnvironment()) return null;
  try {
    return await invokeDiagnostics<StartupCrash | null>("diagnostics_startup_crash");
  } catch {
    return null;
  }
}

export interface CarlaMapTown {
  town: string;
  map_name: string;
  download_bytes: number;
  sha256: string;
  source_url: string;
  licence: string;
  verified: boolean;
  verification: "carla-0.9.15-package" | "public-mirrors-not-package";
  verification_label: string;
  installed: boolean;
  installed_info: { directory: string; bytes: number; source?: { licence?: string; retrieved_from?: string } } | null;
}

export interface CarlaMapList {
  schema: string;
  towns: CarlaMapTown[];
}

export async function listCarlaMaps(): Promise<CarlaMapList | null> {
  if (!isTauriEnvironment()) return null;
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    return await invoke<CarlaMapList>("list_carla_maps");
  } catch {
    return null;
  }
}

export async function installCarlaMap(town: string): Promise<unknown> {
  const { invoke } = await import("@tauri-apps/api/core");
  return await invoke("install_carla_map", { town });
}

export async function removeCarlaMap(town: string): Promise<void> {
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("remove_carla_map", { town });
}

export async function onCarlaMapProgress(
  handler: (event: { stage?: string; percent?: number; message?: string }) => void,
): Promise<() => void> {
  if (!isTauriEnvironment()) return () => undefined;
  const { listen } = await import("@tauri-apps/api/event");
  return await listen<{ stage?: string; percent?: number; message?: string }>(
    "carla-map-progress",
    (event) => handler(event.payload),
  );
}

export interface DemoOutcome {
  path: string;
  bytes: number;
  cached: boolean;
  elapsed_seconds: number;
  python_path?: string;
}

export async function ensureDemoScene(): Promise<DemoOutcome> {
  if (isTauriEnvironment()) {
    const { invoke } = await import("@tauri-apps/api/core");
    const outcome = await invoke<DemoOutcome>("ensure_demo_scene");
    if (typeof window !== "undefined") {
      (
        window as unknown as { __COPERCEIVE_LAST_DEMO_OUTCOME__?: DemoOutcome }
      ).__COPERCEIVE_LAST_DEMO_OUTCOME__ = outcome;
    }
    return outcome;
  }
  throw new Error("Demo scene is only available in the desktop application.");
}

export async function cancelDemoScene(): Promise<void> {
  if (isTauriEnvironment()) {
    try {
      const { invoke } = await import("@tauri-apps/api/core");
      await invoke("cancel_demo_scene");
    } catch (e) {
      console.error("Failed to cancel demo scene:", e);
    }
  }
}

export async function onDemoProgress(
  handler: (event: { stage: string; elapsed_seconds: number }) => void,
): Promise<() => void> {
  if (!isTauriEnvironment()) return () => undefined;
  const { listen } = await import("@tauri-apps/api/event");
  return await listen<{ stage: string; elapsed_seconds: number }>(
    "coperceive-demo-progress",
    (event) => handler(event.payload),
  );
}

export async function dismissWelcomeCard(): Promise<void> {
  if (isTauriEnvironment()) {
    try {
      const { invoke } = await import("@tauri-apps/api/core");
      await invoke("dismiss_welcome_card");
    } catch (e) {
      console.error("Failed to dismiss welcome card:", e);
    }
  }
}
