// SPDX-License-Identifier: Apache-2.0
import type { RunInfo } from "./predictionTypes";

/**
 * One line under the run menu for a noise-free evaluation of a checkpoint trained with
 * noise: `run.json` provenance says `eval_noise: "none"` and `trained_with_noise` carries
 * `async` (delay) or `loc_err` (location noise) set to true. The checkpoint's setting is
 * recorded, never applied, so the label says the evaluation itself was noise-free.
 *
 * null for every other run: not reported, a checkpoint trained without noise
 * (`trained_with_noise` null or both flags false), or values that are not booleans.
 */
export function noiseLabel(run: RunInfo | null | undefined): string | null {
  const provenance: unknown = run?.run.provenance;
  if (!provenance || typeof provenance !== "object" || Array.isArray(provenance)) {
    return null;
  }
  const { eval_noise: evalNoise, trained_with_noise: trained } = provenance as Record<string, unknown>;
  if (evalNoise !== "none" || !trained || typeof trained !== "object" || Array.isArray(trained)) {
    return null;
  }
  const setting = trained as Record<string, unknown>;
  const delay = setting.async === true;
  const location = setting.loc_err === true;
  if (delay && location) {
    return "noise-free (trained with delay + location noise)";
  }
  if (delay) {
    return "noise-free (trained with delay)";
  }
  if (location) {
    return "noise-free (trained with location noise)";
  }
  return null;
}
