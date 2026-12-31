// SPDX-License-Identifier: Apache-2.0
/**
 * The fault studio's faults as the start of a sweep: every number of coperceive's fault text as
 * one field with one value, in the shape the renderer's parity case has, and what cannot be one.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { plainNumber, sweepFaults, sweepScene } from "./studioSweep.ts";
import { requestFromForm, type AgentAxis, type SweepForm } from "./sweepArrayPlan.ts";

const v2 = (agents: Record<string, unknown>, shared: Record<string, number> = {}): string =>
  JSON.stringify({ format: "coperceive-fault-spec", format_version: 2, seed: 7, ...shared, agents });

const FORM: SweepForm = {
  manifest: "/data/code/model.yaml",
  model: "default",
  scenes: "/data/scenes/prepared",
  sceneIds: "coop",
  rawRoot: "",
  options: "",
  pluginPython: "",
  axes: {},
  seeds: "0",
  limit: 1,
  gres: "",
  constraint: "",
};

test("each shared fault becomes one field with its value, and a 0 is kept", () => {
  assert.deepEqual(sweepFaults("latency_frames=2,packet_loss=0,pose_noise_xy=1e-05,max_agents=3,seed=12"), {
    axes: { latency_frames: "2", packet_loss: "0", pose_noise_xy: "0.00001", max_agents: "3" },
    agents: [],
    seed: "12",
  });
});

test("each fault of an agent becomes one row, in coperceive's order", () => {
  const spec = v2(
    {
      uav: { pose_offset_x: -1.5 },
      "car-2": {
        lidar_calibration: {
          top: { drift_per_s: { x: 0.25, yaw: 0.1 }, offset: { z: 0.5 } },
          back: { offset: { roll: 2 } },
        },
        sensor_dropout: { top: 0.5 },
        pose_offset_x: 1,
        pose_offset_y: 2,
        pose_offset_z: 3,
        pose_offset_yaw: 10,
        time_offset_ms: 100,
      },
    },
    { agent_dropout: 0.25 },
  );
  assert.deepEqual(sweepFaults(spec), {
    axes: { agent_dropout: "0.25" },
    agents: [
      { agent: "car-2", path: ["pose_offset_x"], values: "1" },
      { agent: "car-2", path: ["pose_offset_y"], values: "2" },
      { agent: "car-2", path: ["pose_offset_z"], values: "3" },
      { agent: "car-2", path: ["pose_offset_yaw"], values: "10" },
      { agent: "car-2", path: ["time_offset_ms"], values: "100" },
      { agent: "car-2", path: ["sensor_dropout", "top"], values: "0.5" },
      { agent: "car-2", path: ["lidar_calibration", "back", "offset", "roll"], values: "2" },
      { agent: "car-2", path: ["lidar_calibration", "top", "offset", "z"], values: "0.5" },
      { agent: "car-2", path: ["lidar_calibration", "top", "drift_per_s", "x"], values: "0.25" },
      { agent: "car-2", path: ["lidar_calibration", "top", "drift_per_s", "yaw"], values: "0.1" },
      { agent: "uav", path: ["pose_offset_x"], values: "-1.5" },
    ],
    seed: "7",
  });
});

test("the request from the studio is the one of the renderer's parity case, with one value each", () => {
  const file = new URL("../../../tests/fixtures/plan_parity/sweep_array_cases.json", import.meta.url);
  const cases = JSON.parse(readFileSync(file, "utf8")).cases as {
    name: string;
    request: { axes: Record<string, string[]>; agents: AgentAxis[] };
    app_argv: string[];
  }[];
  const wanted = cases.find((item) => item.name === "agents_and_a_repair");
  assert.ok(wanted);
  // The fault spec with the last value of every field, as the studio would have it on screen.
  const last = wanted.request.agents.map((axis) => ({ ...axis, values: axis.values.slice(-1) }));
  const agents: Record<string, any> = {};
  for (const { agent, path, values } of last) {
    let block = (agents[agent] ??= {});
    for (const key of path.slice(0, -1)) block = block[key] ??= {};
    block[path[path.length - 1]] = Number(values[0]);
  }
  const faults = sweepFaults(v2(agents, { pose_noise_xy: 0.2 }));
  assert.ok(!("error" in faults));
  const request = requestFromForm({ ...FORM, axes: faults.axes, agents: faults.agents, seeds: faults.seed }, "sweep-1");
  assert.deepEqual(request.axes, { pose_noise_xy: ["0.2"] });
  assert.deepEqual(request.seeds, ["7"]);
  const text = (rows: AgentAxis[]) => rows.map((row) => JSON.stringify([row.agent, row.path, row.values])).sort();
  assert.deepEqual(text(request.agents ?? []), text(last));
  // The rows are in the order in which the command has them.
  const definition = JSON.parse(wanted.app_argv[5]) as { agents: Record<string, unknown> };
  const paths = (block: unknown, at: string[]): string[][] =>
    Array.isArray(block) ? [at] : Object.entries(block as object).flatMap(([key, inner]) => paths(inner, [...at, key]));
  assert.deepEqual(
    request.agents?.map((row) => [row.agent, ...row.path]),
    paths(definition.agents, []),
  );
});

test("faults that no sweep can hold are refused, with what to change", () => {
  const error = (spec: string): string => {
    const found = sweepFaults(spec);
    assert.ok("error" in found, spec);
    return found.error;
  };
  assert.equal(
    error(v2({ uav: { pose_offset_x: 1 }, "car-2": { drop: true } })),
    "These faults cannot be made a sweep. A sweep varies numbers, so it cannot leave an agent out: clear Leave the " +
      "agent out for car-2, or use Agent dropout or Most agents.",
  );
  assert.equal(
    error(v2({ uav: { pose_offset_x: 1e-10 } })),
    "These faults cannot be made a sweep. uav: Pose offset x (m, world x) is 1e-10: a sweep takes at most 9 digits " +
      "before and 9 after the point. Round it.",
  );
  // Two fields are called Latency: the unit says which one to round.
  assert.match(error("latency_ms=1e+09,seed=0"), /sweep\. Latency \(ms, ≥ 0\) is 1e\+09: a sweep takes at most 9 digits/);
  assert.match(error("latency_frames=1e+09,seed=0"), /sweep\. Latency \(frames, a whole number ≥ 0\) is 1e\+09: /);
  assert.equal(
    error("latency_ms=100,seed=1000000000"),
    "These faults cannot be made a sweep. The seed is 1000000000: a sweep takes a whole number of at most 9 digits. " +
      "Choose a smaller seed.",
  );
  assert.ok(!("error" in sweepFaults("latency_ms=100,seed=999999999")));
  assert.match(error(v2({ uav: { pose_offset_x: "1" } })), /The app could not read them/);
  assert.match(error("not a spec"), /not a fault spec text coperceive wrote/);
});

test("a number is written without an exponent, or not at all when that would change it", () => {
  const written = [0, -0, 100, -1.5, 1e-5, 0.1, 1e-9, 999999999].map(plainNumber);
  assert.deepEqual(written, ["0", "0", "100", "-1.5", "0.00001", "0.1", "0.000000001", "999999999"]);
  assert.deepEqual([1e-10, 0.1 + 0.2, 1e9, -1e9].map(plainNumber), [null, null, null, null]);
});

test("a scene id that --scene-ids would read as another one is refused", () => {
  assert.equal(sweepScene("2021_08_16 (a) 'q'"), "");
  assert.match(sweepScene("a,b"), /^This scene's id has a comma, which --scene-ids reads as two scenes\./);
  for (const id of ["-a", " a", "a "]) {
    assert.match(sweepScene(id), /starts with a dash or has a space at an end\. Prepare the scene under another id\.$/, id);
  }
});
