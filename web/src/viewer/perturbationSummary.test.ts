// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import { perturbationSummary } from "./perturbationSummary.ts";
import type { RunInfo } from "./predictionTypes.ts";

function runWith(perturbation: unknown): RunInfo {
  const run: Record<string, unknown> = {
    format: "coperceive-predictions",
    format_version: 1,
    run_id: "r",
    model: "m",
    created_utc: "2026-12-22T00:00:00Z",
    score_note: "",
    categories: ["car"],
    sources: { single: "single" },
    provenance: { perturbation },
  };
  return { run_id: "r", run: run as RunInfo["run"], evaluated: true, config: null, outputs: [] };
}

/** The recorded object of a version 1 spec: eight flat fields, off ones null. */
const VERSION_ONE = {
  seed: 7,
  latency_frames: 2,
  latency_ms: null,
  packet_loss: null,
  pose_noise_xy: 0.2,
  pose_noise_yaw: null,
  max_agents: null,
  agent_dropout: null,
};

test("a run without a spec has no summary", () => {
  assert.equal(perturbationSummary(null), "");
  assert.equal(perturbationSummary(undefined), "");
  assert.equal(perturbationSummary(runWith(null)), "");
  assert.equal(perturbationSummary(runWith(undefined)), "");
  const bare = runWith(null);
  delete bare.run.provenance;
  assert.equal(perturbationSummary(bare), "");
});

test("a version 1 spec reads as it always did", () => {
  assert.equal(perturbationSummary(runWith(VERSION_ONE)), "seed=7, latency_frames=2, pose_noise_xy=0.2");
  assert.equal(perturbationSummary(runWith({ ...VERSION_ONE, latency_frames: null, pose_noise_xy: null })), "seed=7");
  // Whatever flat keys an older or newer file has are shown as they are.
  assert.equal(perturbationSummary(runWith({ drop: 0.1, on: true })), "drop=0.1, on=true");
});

test("a version 2 spec names each agent's faults in words, not as JSON", () => {
  const spec = {
    format: "coperceive-fault-spec",
    format_version: 2,
    ...VERSION_ONE,
    latency_frames: null,
    agents: {
      "car-2": {
        pose_offset_x: 0.5,
        pose_offset_yaw: 10,
        time_offset_ms: 150,
        sensor_dropout: { lidar: 0.5, cam: 0.125 },
        lidar_calibration: { lidar: { offset: { x: 0.5 }, drift_per_s: { x: 1, yaw: 10 } } },
      },
      rsu: { pose_offset_z: -0.25 },
    },
  };
  const text = perturbationSummary(runWith(spec));
  assert.equal(
    text,
    "seed=7, pose_noise_xy=0.2; " +
      "agent car-2: pose offset (x 0.5 m, yaw 10°), time offset 150 ms, lidar dropout 50%, cam dropout 12.5%, " +
      "lidar calibration offset (x 0.5 m), lidar calibration drift (x 1 m/s, yaw 10°/s); " +
      "agent rsu: pose offset (z -0.25 m)",
  );
  for (const raw of ["[object Object]", "{", "format", "agents="]) {
    assert.ok(!text.includes(raw), `the summary shows ${raw}`);
  }
});

test("a version 2 spec with only a seed starts with the seed", () => {
  const spec = { format: "coperceive-fault-spec", format_version: 2, seed: 0, agents: { a: { time_offset_ms: 100 } } };
  assert.equal(perturbationSummary(runWith(spec)), "seed=0; agent a: time offset 100 ms");
});

test("a per-agent field this version does not know is named, not dumped", () => {
  const spec = { seed: 1, agents: { a: { pose_offset_y: 2, camera_blur: { cam: 3 }, gain: 0.5, off: null } } };
  assert.equal(perturbationSummary(runWith(spec)), "seed=1; agent a: pose offset (y 2 m), camera_blur, gain=0.5");
});
