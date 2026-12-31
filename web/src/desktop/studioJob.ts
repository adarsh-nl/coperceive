// SPDX-License-Identifier: Apache-2.0
/**
 * A job the viewer's fault studio asks New experiment for, or a sweep it asks Sweeps for
 * (docs/viewer.md, "Fault studio"), and the notes the viewer reads of the jobs submitted from
 * such a request. The desktop shell checks a request, keeps it until this window takes it, and
 * keeps the notes (src-tauri/src/studio_job.rs). A request only fills the screen in: the
 * commands, their confirmation, the submission and the states are that screen's own. A sweep
 * has no note: Sweeps follows it.
 */
import { useEffect } from "react";
import type { BuilderChoices } from "./experimentBuilder.ts";
import { indexedDatasets, type IndexedDataset } from "./experimentChoices.ts";
import { cachedIndexesOf } from "./indexCache.ts";
import { isTauriEnvironment } from "./local";

/** `spec` is coperceive's own text for the faults, null for the clean run beside them. */
export interface StudioRequest {
  scene_id: string;
  plugin: string | null;
  model: string | null;
  spec: string | null;
  repair: string | null;
  /** True for a sweep that starts from these faults; absent for one job. */
  sweep?: boolean;
}

/** A submitted job: what was submitted, and the state its job watch last read. */
export interface StudioJob {
  request: StudioRequest;
  /** The repair's options as `K=V`; empty for the method's defaults. */
  repair_options: string[];
  job_id: string;
  /** The saved plan, which is also the id of the run the job writes. */
  plan_id: string;
  server_name: string;
  state: string;
  queue_reason: string | null;
  exit_code: number | null;
  /** When that state was read, in milliseconds since 1970. */
  read_at: number;
  /** False once the job watch that read it was closed, or its last read failed. */
  followed: boolean;
}

/** That job as this window notes it: with the scenes it reads, which the shell does not send on. */
export interface NotedJob extends StudioJob {
  dataset: Pick<OpenDataset, "profile_id" | "cache">;
}

/** The cluster dataset the viewer reads: the folder of its prepared scenes and its raw root. */
export interface OpenDataset {
  profile_id: string;
  cache: string;
  raw_root: string;
}

/** What the shell hands over: without a request, only the screen is to be shown. */
export type StudioAsk = { request: StudioRequest | null; dataset: OpenDataset | null };

// The newest request of one screen, kept here so that the screen finds it when it opens, and
// whether the screen still shows it: `finish` once its job or sweep is submitted or the user has
// gone another way.
function askStore() {
  let asked: (StudioAsk & { request: StudioRequest }) | null = null;
  let shown = false;
  const listeners = new Set<() => void>();
  const tell = () => {
    for (const listener of listeners) listener();
  };
  return {
    current: () => asked,
    isOpen: () => shown,
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => void listeners.delete(listener);
    },
    put: (ask: StudioAsk) => {
      if (ask.request === null) return;
      asked = { ...ask, request: ask.request };
      shown = true;
      tell();
    },
    finish: () => {
      shown = false;
      tell();
    },
  };
}
/** What New experiment is asked for. */
export const studioAsk = askStore();
/** What Sweeps is asked for. */
export const sweepAsk = askStore();

/** Main window: take what the fault studio asks for, now and on every event, and show its screen. */
export function useStudioAsks(show: (screen: "experiment" | "sweeps") => void): void {
  useEffect(() => {
    if (!isTauriEnvironment()) return;
    let stop: (() => void) | undefined;
    let disposed = false;
    const check = async () => {
      const { invoke } = await import("@tauri-apps/api/core");
      const ask = await invoke<StudioAsk | null>("take_studio_request");
      if (!ask) return;
      const sweep = ask.request?.sweep === true;
      (sweep ? sweepAsk : studioAsk).put(ask);
      show(sweep ? "sweeps" : "experiment");
    };
    void (async () => {
      const { listen } = await import("@tauri-apps/api/event");
      // First listen, then ask: a request made before this page was there is waiting.
      const unlisten = await listen("studio-job", () => void check().catch(() => undefined));
      if (disposed) unlisten();
      else stop = unlisten;
      await check();
    })().catch(() => undefined);
    return () => {
      disposed = true;
      stop?.();
    };
    // Set up once: show only sets state of the shell around this page.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}

export async function recordStudioJob(job: NotedJob): Promise<void> {
  const { invoke } = await import("@tauri-apps/api/core");
  await invoke("record_studio_job", { job });
}

/** Where a scene is on a server: the values of New experiment's Server, Dataset and Split. */
export type ScenePlace = { profileId: string; datasetKey: string; splitName: string };

const placeOf = (profileId: string, dataset: IndexedDataset, split: string | null): ScenePlace => ({
  profileId,
  datasetKey: `${dataset.adapter}|${dataset.rawRoot}`,
  splitName: split ?? "all",
});

const bare = (path: string) => path.replace(/^\/+|\/+$/g, "");

/**
 * The one indexed dataset split that holds the scene. When the viewer reads a cluster dataset,
 * only that one counts: another dataset can have a scene of the same id. Its folder of prepared
 * scenes names it (the folder is made for one adapter, raw root and split); its raw root is
 * empty after Open predictions of a model that reads no raw files. When the viewer reads none,
 * a scene id found once is taken, and one found twice is left to the user, never guessed:
 * `choose` says what to choose on the screen that asks.
 */
export function findScene(
  servers: readonly { id: string; datasets: readonly IndexedDataset[] }[],
  sceneId: string,
  open: OpenDataset | null,
  choose = "Choose the server, the dataset, the split and the scene below.",
): ScenePlace | { error: string } {
  const found: ScenePlace[] = [];
  for (const { id, datasets } of servers) {
    for (const dataset of datasets) {
      for (const { split, index } of dataset.splits) {
        if (!index.scenes.some((scene) => scene.scene_id === sceneId)) continue;
        const place = placeOf(id, dataset, split);
        if (open === null) found.push(place);
        else if (
          open.profile_id === id &&
          (open.raw_root === "" || bare(open.raw_root) === bare(dataset.rawRoot)) &&
          `/${bare(open.cache)}`.endsWith(`/${bare(index.cache.relative_path)}`)
        ) {
          return place;
        }
      }
    }
  }
  if (open !== null) {
    return {
      error:
        "The dataset the viewer shows is not indexed in this app with this scene, and a scene of another dataset is " +
        "not taken for it. Open its folder under Servers, so that the app indexes it, then start again from the fault " +
        "studio.",
    };
  }
  if (found.length === 1) return found[0];
  return {
    error:
      found.length === 0
        ? "No dataset indexed in this app has this scene. The scene has to be prepared on the cluster: open its " +
          "dataset's folder under Servers, prepare the scene, then start again from the fault studio."
        : `${found.length} indexed dataset splits have a scene with this id. ${choose}`,
  };
}

/** `findScene` over the scene indexes this window keeps for each server. */
export function findIndexedScene(
  profileIds: readonly string[],
  sceneId: string,
  open: OpenDataset | null,
  choose?: string,
) {
  const servers = profileIds.map((id) => ({ id, datasets: indexedDatasets(cachedIndexesOf(id)) }));
  return findScene(servers, sceneId, open, choose);
}

/**
 * What was submitted, for the viewer's notes; null when the job does not run the scene the
 * fault studio asked for. It holds the submitted choices, not the request's.
 */
export function submittedAsk(
  ask: StudioRequest,
  choices: BuilderChoices,
  repair: { name: string; options: string[] } | null,
): Pick<StudioJob, "request" | "repair_options"> | null {
  if (!choices.sceneIds.includes(ask.scene_id)) return null;
  return {
    request: {
      scene_id: ask.scene_id,
      plugin: choices.model.plugin,
      model: choices.model.key,
      spec: choices.faultText === null ? null : choices.faultText.trim(),
      repair: repair?.name ?? null,
    },
    repair_options: repair?.options ?? [],
  };
}
