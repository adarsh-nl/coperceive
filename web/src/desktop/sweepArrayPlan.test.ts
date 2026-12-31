// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert";
import { readFileSync } from "node:fs";
import {
  ARRAY_LIMIT_MAX,
  MAX_CELLS,
  SWEEP_AXES,
  agentAxisLabel,
  cellCount,
  changedLimitsNote,
  formProblems,
  newSweepRunId,
  requestFromForm,
  splitValues,
  statusCommand,
  type ArrayLimits,
  type SweepForm,
} from "./sweepArrayPlan";

const FORM: SweepForm = {
  manifest: "/data/code/fake_model_plugin/model.yaml",
  model: "default",
  scenes: " /data/scenes/prepared ",
  sceneIds: "coop, other ,",
  rawRoot: "",
  options: "checkpoint=/data/ckpt/a.pth\n\n trust_checkpoint_pickle=true \n",
  pluginPython: " ",
  axes: { pose_noise_xy: "0, 1.5", latency_frames: "0 1", max_agents: " " },
  seeds: "0",
  limit: 1,
  gres: "",
  constraint: "",
};

test("the form becomes the request the app renders, values split and trimmed", () => {
  const request = requestFromForm(FORM, "sweep-1790000000");
  assert.deepStrictEqual(request.axes, { latency_frames: ["0", "1"], pose_noise_xy: ["0", "1.5"] });
  assert.deepStrictEqual(request.scene_ids, ["coop", "other"]);
  assert.deepStrictEqual(request.options, ["checkpoint=/data/ckpt/a.pth", "trust_checkpoint_pickle=true"]);
  assert.strictEqual(request.scenes, "/data/scenes/prepared");
  assert.strictEqual(request.plugin_python, "");
  assert.strictEqual(requestFromForm({ ...FORM, pluginPython: " /env/bin/python " }, "sweep-1").plugin_python, "/env/bin/python");
  assert.deepStrictEqual(request.seeds, ["0"]);
  assert.strictEqual(cellCount(request), 4);
  assert.deepStrictEqual(formProblems(request), []);
  assert.deepStrictEqual(splitValues(" 0,0.5  1 ,"), ["0", "0.5", "1"]);
});

test("an empty or oversized form says what it still needs", () => {
  const empty = requestFromForm({ ...FORM, manifest: "", scenes: "", axes: {}, seeds: "", limit: 9 }, "sweep-1");
  assert.deepStrictEqual(formProblems(empty), [
    "Choose a model from the cluster's list.",
    "Give the prepared scenes folder on the cluster.",
    "Give values for at least one fault field.",
    "Give at least one seed, for example 0.",
    "Choose 1 to 8 tasks running at once.",
  ]);
  const big = requestFromForm({ ...FORM, axes: { pose_noise_xy: "0 1 2 3 4 5 6 7 8", latency_frames: "0 1 2 3 4 5 6 7" } }, "sweep-1");
  assert.strictEqual(cellCount(big), 72);
  assert.match(formProblems(big)[0], /72 cells, more than coperceive's limit of 64/);
});

test("faults of single agents and a repair are part of the request only when the form has them", () => {
  const plain = requestFromForm({ ...FORM, agents: [], repair: " ", repairOptions: "\n" }, "sweep-1");
  assert.deepStrictEqual(plain, requestFromForm(FORM, "sweep-1"));
  assert.ok(!("agents" in plain) && !("repair" in plain));
  const agents = [
    { agent: "uav", path: ["pose_offset_x"], values: "0, 1 2" },
    { agent: "uav", path: ["sensor_dropout", "top"], values: "0.5" },
  ];
  const full = requestFromForm(
    { ...FORM, axes: { pose_noise_xy: "0 1" }, agents, repair: " bev-grid-search ", repairOptions: " cell_m=0.5 \n\n" },
    "sweep-1",
  );
  assert.deepStrictEqual(full.agents, [
    { agent: "uav", path: ["pose_offset_x"], values: ["0", "1", "2"] },
    { agent: "uav", path: ["sensor_dropout", "top"], values: ["0.5"] },
  ]);
  assert.deepStrictEqual(full.repair, { name: "bev-grid-search", options: ["cell_m=0.5"] });
  assert.strictEqual(cellCount(full), 6);
  assert.deepStrictEqual(formProblems(full), []);
  // A fault of one agent is enough, and a field without a value is said, never dropped.
  const alone = requestFromForm({ ...FORM, axes: {}, agents }, "sweep-1");
  assert.strictEqual(cellCount(alone), 3);
  assert.deepStrictEqual(formProblems(alone), []);
  const emptied = requestFromForm({ ...FORM, agents: [{ ...agents[0], values: " " }] }, "sweep-1");
  assert.deepStrictEqual(formProblems(emptied), [
    "uav: Pose offset x (m, world x) has no value. Give at least one, or remove the field.",
  ]);
  const unnamed = requestFromForm({ ...FORM, repairOptions: "cell_m=0.5" }, "sweep-1");
  assert.deepStrictEqual(formProblems(unnamed), ["Name the repair method the options are for, or remove the options."]);
});

test("a fault of one agent is named with its agent, its sensor and its unit", () => {
  assert.strictEqual(agentAxisLabel("car-2", ["time_offset_ms"]), "car-2: Time offset (ms, ≥ 0)");
  assert.strictEqual(agentAxisLabel("car-2", ["sensor_dropout", "lidar_top"]), "car-2: Dropout of lidar_top (fraction, 0 to 1)");
  assert.strictEqual(
    agentAxisLabel("car-2", ["lidar_calibration", "lidar_top", "drift_per_s", "yaw"]),
    "car-2: Drift yaw of lidar_top (deg/s, body yaw)",
  );
  assert.strictEqual(
    agentAxisLabel("car-2", ["lidar_calibration", "lidar_top", "offset", "x"]),
    "car-2: Offset x of lidar_top (m, body x)",
  );
  assert.strictEqual(agentAxisLabel("car-2", ["lidar_calibration", "lidar_top", "scale", "x"]), "car-2: lidar_calibration lidar_top scale x");
});

test("a sweep's run id is sweep-<seconds>", () => {
  assert.strictEqual(newSweepRunId(1_790_000_000_999), "sweep-1790000000");
});

test("the page names the command that shows each task's state, every word quoted for the shell", () => {
  assert.strictEqual(
    statusCommand({
      command: "coperceive robustness sweep '{}' --out /data/results/sweeps/sweep-1790000000",
      out: "/data/results/sweeps/sweep-1790000000",
    }),
    "coperceive robustness status --out /data/results/sweeps/sweep-1790000000 --run-id sweep-1790000000",
  );
  assert.strictEqual(
    statusCommand({
      command: "'/opt/my env/bin/coperceive' robustness sweep '{}' --out x",
      out: "/data/my results/it's $HOME `x` café/sweeps/sweep-1",
    }),
    "'/opt/my env/bin/coperceive' robustness status --out '/data/my results/it'\\''s $HOME `x` café/sweeps/sweep-1' --run-id sweep-1",
  );
});

test("a submission whose limits moved says so", () => {
  const shown: ArrayLimits = {
    lines: ["array job model-fake-sweep-1: 4 cells, at most 1 running at once", "time limit per task: 00:20:00", "upper bound: 1.34 CPU hours (...)"],
    job_name: "model-fake-sweep-1",
    tasks: 4,
    at_once: 1,
    time_limit: "00:20:00",
    bound: "1.34 CPU hours",
  };
  assert.strictEqual(changedLimitsNote(shown, shown), null);
  const moved = { ...shown, lines: [shown.lines[0], "time limit per task: 00:30:00", shown.lines[2]] };
  assert.match(changedLimitsNote(shown, moved) ?? "", /the limits changed.*00:30:00/);
});

test("the fields and limits are coperceive's own", () => {
  // AXES and DEFAULT_MAX_CELLS in coperceive/robustness/sweep.py, ARRAY_LIMIT_MAX in
  // coperceive/models/slurm.py: a field coperceive adds or renames fails here, not on the form.
  const sweep = readFileSync(new URL("../../../coperceive/robustness/sweep.py", import.meta.url), "utf8");
  const slurm = readFileSync(new URL("../../../coperceive/models/slurm.py", import.meta.url), "utf8");
  const axes = /^AXES: tuple\[str, \.\.\.\] = \(\n([\s\S]*?)\n\)/m.exec(sweep);
  assert.ok(axes, "AXES in sweep.py");
  const names = axes[1].split("\n").map((line) => line.trim().replace(/,$/, "").replace(/^"|"$/g, ""));
  assert.deepStrictEqual(SWEEP_AXES.map((axis) => axis.name), names);
  assert.strictEqual(Number(/^DEFAULT_MAX_CELLS = (\d+)$/m.exec(sweep)?.[1]), MAX_CELLS);
  assert.strictEqual(Number(/^ARRAY_LIMIT_MAX = (\d+)$/m.exec(slurm)?.[1]), ARRAY_LIMIT_MAX);
});
