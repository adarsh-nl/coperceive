// SPDX-License-Identifier: Apache-2.0
import type { RunInfo } from "./predictionTypes";

/** The format name of a recorded fault spec: what a run that applied one reports as `eval_noise`. */
const FAULT_SPEC = "coperceive-fault-spec";

/** How the label starts, by `eval_noise`: what the evaluation itself did to its frames. */
const LEADS: ReadonlyMap<unknown, string> = new Map<unknown, string>([
  ["none", "noise-free"],
  [FAULT_SPEC, "fault spec applied"],
]);

/**
 * One line under the run menu for a run of a checkpoint trained with noise: `run.json`
 * provenance carries `trained_with_noise` with `async` (delay) or `loc_err` (location noise)
 * set to true. The checkpoint's setting is recorded, never applied, so the label first says
 * what the evaluation itself did: "noise-free" for `eval_noise: "none"`, and "fault spec
 * applied" for `eval_noise: "coperceive-fault-spec"` (the run's own spec, shown in the
 * Perturbation line above it).
 *
 * null for every other run: not reported, another `eval_noise`, a checkpoint trained
 * without noise (`trained_with_noise` null or both flags false), or values that are not
 * booleans.
 */
export function noiseLabel(run: RunInfo | null | undefined): string | null {
  const provenance: unknown = run?.run.provenance;
  if (!provenance || typeof provenance !== "object" || Array.isArray(provenance)) {
    return null;
  }
  const { eval_noise: evalNoise, trained_with_noise: trained } = provenance as Record<string, unknown>;
  const evaluated = LEADS.get(evalNoise);
  if (evaluated === undefined || !trained || typeof trained !== "object" || Array.isArray(trained)) {
    return null;
  }
  const setting = trained as Record<string, unknown>;
  const delay = setting.async === true;
  const location = setting.loc_err === true;
  if (delay && location) {
    return `${evaluated} (trained with delay + location noise)`;
  }
  if (delay) {
    return `${evaluated} (trained with delay)`;
  }
  if (location) {
    return `${evaluated} (trained with location noise)`;
  }
  return null;
}
