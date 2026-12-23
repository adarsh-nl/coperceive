// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import { noiseLabel } from "./noiseLabel.ts";
import type { RunInfo } from "./predictionTypes.ts";

const BOTH = "noise-free (trained with delay + location noise)";
const DELAY = "noise-free (trained with delay)";
const LOCATION = "noise-free (trained with location noise)";

function runWith(provenance: unknown): RunInfo {
  const run: Record<string, unknown> = {
    format: "coperceive-predictions",
    format_version: 1,
    run_id: "r",
    model: "m",
    created_utc: "2026-11-30T00:00:00Z",
    score_note: "",
    categories: ["car"],
    sources: { single: "single" },
  };
  if (provenance !== undefined) {
    run.provenance = provenance;
  }
  return { run_id: "r", run: run as RunInfo["run"], evaluated: true, config: null, outputs: [] };
}

function noisy(trained: unknown): RunInfo {
  return runWith({ eval_noise: "none", trained_with_noise: trained });
}

test("no run, no provenance, or nothing reported gives no label", () => {
  assert.equal(noiseLabel(null), null);
  assert.equal(noiseLabel(undefined), null);
  assert.equal(noiseLabel(runWith(undefined)), null);
  assert.equal(noiseLabel(runWith(null)), null);
  assert.equal(noiseLabel(runWith({})), null);
  assert.equal(noiseLabel(runWith({ perturbation: { drop: 0.1 } })), null);
});

test("the label needs eval_noise to be exactly none", () => {
  const trained = { async: true, loc_err: true };
  assert.equal(noiseLabel(runWith({ trained_with_noise: trained })), null);
  assert.equal(noiseLabel(runWith({ eval_noise: null, trained_with_noise: trained })), null);
  assert.equal(noiseLabel(runWith({ eval_noise: "delay", trained_with_noise: trained })), null);
  assert.equal(noiseLabel(runWith({ eval_noise: "None", trained_with_noise: trained })), null);
  assert.equal(noiseLabel(runWith({ eval_noise: 0, trained_with_noise: trained })), null);
});

test("a checkpoint without a wild_setting, or with it absent, gets no label", () => {
  assert.equal(noiseLabel(noisy(null)), null);
  assert.equal(noiseLabel(runWith({ eval_noise: "none" })), null);
  assert.equal(noiseLabel(noisy({})), null);
});

test("a checkpoint trained without noise gets no label", () => {
  assert.equal(noiseLabel(noisy({ async: false, loc_err: false })), null);
  assert.equal(noiseLabel(noisy({ async: false })), null);
  assert.equal(noiseLabel(noisy({ loc_err: false, xyz_std: 0.2, ryp_std: 0.2 })), null);
});

test("delay only, location noise only, and both", () => {
  assert.equal(noiseLabel(noisy({ async: true, loc_err: false, async_mode: "sim", async_overhead: 100 })), DELAY);
  assert.equal(noiseLabel(noisy({ async: true })), DELAY);
  assert.equal(noiseLabel(noisy({ async: false, loc_err: true, xyz_std: 0.2, ryp_std: 0.2 })), LOCATION);
  assert.equal(noiseLabel(noisy({ loc_err: true })), LOCATION);
  assert.equal(noiseLabel(noisy({ async: true, loc_err: true, seed: 25 })), BOTH);
});

test("flags that are not the boolean true do not count", () => {
  assert.equal(noiseLabel(noisy({ async: "true", loc_err: "true" })), null);
  assert.equal(noiseLabel(noisy({ async: 1, loc_err: 1 })), null);
  assert.equal(noiseLabel(noisy({ async: [true], loc_err: { value: true } })), null);
  assert.equal(noiseLabel(noisy({ async: "true", loc_err: true })), LOCATION);
  assert.equal(noiseLabel(noisy({ async: true, loc_err: 1 })), DELAY);
});

test("a trained_with_noise that is not an object gives no label", () => {
  assert.equal(noiseLabel(noisy([true, true])), null);
  assert.equal(noiseLabel(noisy("async")), null);
  assert.equal(noiseLabel(noisy(1)), null);
  assert.equal(noiseLabel(noisy(true)), null);
  assert.equal(noiseLabel(runWith([{ eval_noise: "none", trained_with_noise: { async: true } }])), null);
  assert.equal(noiseLabel(runWith("none")), null);
});

test("a run that applied a fault spec keeps the training-noise tag, with its own lead", () => {
  const faulted = (trained: unknown): RunInfo =>
    runWith({
      eval_noise: "coperceive-fault-spec",
      trained_with_noise: trained,
      perturbation: { seed: 7, pose_noise_xy: 0.2 },
    });
  assert.equal(
    noiseLabel(faulted({ async: true, loc_err: true })),
    "fault spec applied (trained with delay + location noise)",
  );
  assert.equal(noiseLabel(faulted({ async: true, loc_err: false })), "fault spec applied (trained with delay)");
  assert.equal(noiseLabel(faulted({ loc_err: true })), "fault spec applied (trained with location noise)");
  // A checkpoint trained without noise gets no line: the Perturbation line already shows the spec.
  assert.equal(noiseLabel(faulted({ async: false, loc_err: false })), null);
  assert.equal(noiseLabel(faulted(null)), null);
  // Only the exact format name counts, and a faulted run is never called noise-free.
  assert.equal(noiseLabel(runWith({ eval_noise: "fault-spec", trained_with_noise: { async: true } })), null);
  assert.notEqual(noiseLabel(faulted({ async: true })), DELAY);
});
