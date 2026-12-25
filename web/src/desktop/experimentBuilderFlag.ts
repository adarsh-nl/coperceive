// SPDX-License-Identifier: Apache-2.0
/**
 * Settings → General → "Experiment builder (preview)": off until the builder is complete. It
 * is not in the Settings defaults table, which lists the lasting settings; this one goes when
 * the builder is finished. The desktop shell refuses to plan an experiment while it is off.
 */
import { getPersistentState } from "./local";

export const EXPERIMENT_BUILDER_DEFAULT = false;

/** Sent on `window` when the setting changes, so the sidebar shows or hides New experiment. */
export const EXPERIMENT_BUILDER_EVENT = "coperceive-experiment-builder";

/** The saved setting, or off when there is none (outside the desktop app, an older state file). */
export async function loadExperimentBuilder(): Promise<boolean> {
  const saved = (await getPersistentState())?.experiment_builder;
  return typeof saved === "boolean" ? saved : EXPERIMENT_BUILDER_DEFAULT;
}
