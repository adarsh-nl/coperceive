// SPDX-License-Identifier: Apache-2.0
/**
 * "Fetch feature maps…": the calls of the two windows (docs/viewer.md, "Feature maps").
 * The viewer window asks for one scene's maps and reads how its request stands; it cannot
 * start the copy. The main window shows the command and, once confirmed, runs it.
 */
import { invokeTauri, isTauriEnvironment, listenTauri } from "./clusterDatasets";
import { errorText } from "./errors";
import { isViewerWindow } from "./local";

/** How the fetch of one scene stands, as the shell knows it. */
export interface FetchStanding {
  /** Whether the open run came from a cluster this app can fetch the maps from. */
  available: boolean;
  phase: "idle" | "asked" | "copying" | "done" | "failed";
  /** Why it failed, or why this cluster run's maps cannot be fetched, and what to do. */
  message: string;
}

export interface FetchQuestion {
  run_id: string;
  scene_id: string;
}

export interface FetchPlan extends FetchQuestion {
  server_name: string;
  /** The exact command the main window runs once it is confirmed. */
  command: string;
  frames: number;
  bytes: number;
}

const NOT_AVAILABLE: FetchStanding = { available: false, phase: "idle", message: "" };

/** For the viewer window; anywhere else (a browser) no fetch is available. */
export async function readFeatureFetch(runId: string, sceneId: string): Promise<FetchStanding> {
  if (!isTauriEnvironment() || !isViewerWindow()) return NOT_AVAILABLE;
  try {
    return await invokeTauri<FetchStanding>("plugin:viewer-bridge|viewer_feature_fetch_state", { runId, sceneId });
  } catch (error) {
    const why = errorText(error).replace(/[.\s]*$/, "");
    const message = `The app could not say how the fetch of these maps stands: ${why}. Turn Show feature maps off and on again.`;
    return { ...NOT_AVAILABLE, message };
  }
}

/** Ask the main window to put the question; rejects with the reason when it cannot be put. */
export async function requestFeatureFetch(runId: string, sceneId: string): Promise<void> {
  await invokeTauri("plugin:viewer-bridge|viewer_request_feature_fetch", { runId, sceneId });
}

export const onFeatureFetchAsked = (handler: (question: FetchQuestion) => void): Promise<() => void> =>
  listenTauri<FetchQuestion>("fetch-feature-maps", handler);

export const planFeatureFetch = ({ run_id, scene_id }: FetchQuestion): Promise<FetchPlan> =>
  invokeTauri<FetchPlan>("feature_fetch_plan", { runId: run_id, sceneId: scene_id });

/** Runs the confirmed command; how it ended is shown in the viewer's block. */
export const runFeatureFetch = ({ run_id, scene_id }: FetchQuestion, command: string): Promise<void> =>
  invokeTauri("feature_fetch_run", { runId: run_id, sceneId: scene_id, command });

/** The question was cancelled, or, with a message, could not be put. */
export const dismissFeatureFetch = ({ run_id, scene_id }: FetchQuestion, message = ""): Promise<void> =>
  invokeTauri("feature_fetch_dismiss", { runId: run_id, sceneId: scene_id, message });
