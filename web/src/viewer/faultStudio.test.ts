// SPDX-License-Identifier: Apache-2.0
// Every scene, agent, run and number below is made up for the test.
import assert from "node:assert/strict";
import test from "node:test";
import {
  ALL_AGENT_FIELDS,
  AGENT_FIELDS,
  EMPTY_AGENT,
  EMPTY_DRAFT,
  SEED_FIELD,
  agentLine,
  buildSpec,
  calibrationField,
  checkField,
  cleanRuns,
  faultedRunsFor,
  firstFaultable,
  hasFaults,
  isFaultModels,
  isFaultPreview,
  lidarsOf,
  modelChoices,
  movePoints,
  noModelTexts,
  poseMarks,
  repairChoices,
  sweepsToDraw,
  unreadablePlugins,
  withAgent,
  withValue,
  type FaultModels,
  type FaultPreview,
  type PreviewAgent,
  type StudioDraft,
} from "./faultStudio.ts";
import type { RunInfo } from "./predictionTypes.ts";

// The scene on screen: car-2 has a LiDAR, car-3 only a camera.
const SCENE = {
  agents: ["car-1", "car-2", "car-3", "__proto__"],
  sensors: [
    { agent_id: "car-2", sensor_id: "lidar", modality: "lidar" },
    { agent_id: "car-3", sensor_id: "cam", modality: "camera" },
  ],
};
const IDENTITY = { qw: 1, qx: 0, qy: 0, qz: 0, tx: 0, ty: 0, tz: 0 };
// A turn of 90 degrees about z: (cos 45°, 0, 0, sin 45°).
const TURN = { qw: Math.SQRT1_2, qx: 0, qy: 0, qz: Math.SQRT1_2, tx: 0, ty: 0, tz: 0 };

function draft(change: (current: StudioDraft) => StudioDraft): StudioDraft {
  return change(EMPTY_DRAFT);
}

test("each field states the unit and bounds of the spec and refuses what the spec refuses", () => {
  const units = Object.fromEntries([...ALL_AGENT_FIELDS, ...AGENT_FIELDS, SEED_FIELD].map((field) => [field.key, field.unit]));
  assert.equal(units.pose_offset_x, "m, world x");
  assert.equal(units.pose_offset_yaw, "deg, about world z");
  assert.equal(units.time_offset_ms, "ms, ≥ 0");
  assert.equal(units.packet_loss, "fraction, 0 to 1");
  assert.equal(units.max_agents, "agents with the ego, a whole number ≥ 1");
  assert.equal(calibrationField("drift_per_s", "yaw").unit, "deg/s, body yaw");
  assert.equal(calibrationField("offset", "x").unit, "m, body x");
  const loss = ALL_AGENT_FIELDS.find((field) => field.key === "packet_loss")!;
  assert.deepEqual(checkField(loss, ""), { value: null, error: "" });
  assert.deepEqual(checkField(loss, " 0.25 "), { value: 0.25, error: "" });
  assert.equal(checkField(loss, "1.5").error, "Packet loss (fraction, 0 to 1) must be a number from 0 to 1.");
  assert.equal(checkField(loss, "a lot").value, null);
  const frames = ALL_AGENT_FIELDS.find((field) => field.key === "latency_frames")!;
  assert.equal(checkField(frames, "1.5").error, "Latency (frames, a whole number ≥ 0) must be a whole number ≥ 0.");
  assert.equal(checkField(SEED_FIELD, "-1").error, "Seed (a whole number ≥ 0) must be a whole number ≥ 0.");
  const offset = AGENT_FIELDS.find((field) => field.key === "pose_offset_x")!;
  assert.deepEqual(checkField(offset, "-12.5"), { value: -12.5, error: "" }); // any finite number
  assert.equal(checkField(offset, "Infinity").error, "Pose offset x (m, world x) must be a number.");
});

test("the draft becomes the spec's JSON object, without the ego, with zero off only in an agent's own faults", () => {
  const filled = draft((current) => {
    const next = { ...current, seed: "7", all: withValue(withValue(current.all, "packet_loss", "0.25"), "latency_ms", "0") };
    return withAgent(next, "car-2", (agent) => ({
      ...agent,
      fields: withValue(withValue(withValue(agent.fields, "pose_offset_x", "0.5"), "pose_offset_yaw", "10"), "time_offset_ms", "150"),
      dropout: withValue(agent.dropout, "lidar", "0.5"),
      calibration: new Map([["lidar", new Map([["offset.x", "0.5"], ["drift_per_s.x", "1"], ["drift_per_s.yaw", "10"], ["offset.y", "0"]])]]),
    }));
  });
  const built = buildSpec(filled, "car-1", SCENE);
  assert.deepEqual(built.errors, []);
  assert.deepEqual(built.withheld, []);
  assert.deepEqual(built.absent, []);
  // latency_ms 0 is sent: a version 1 field keeps a 0 (and makes its draws); offset.y 0 is off.
  assert.deepEqual(JSON.parse(built.text!), {
    seed: 7,
    latency_ms: 0,
    packet_loss: 0.25,
    agents: {
      "car-2": {
        pose_offset_x: 0.5,
        pose_offset_yaw: 10,
        time_offset_ms: 150,
        sensor_dropout: { lidar: 0.5 },
        lidar_calibration: { lidar: { offset: { x: 0.5 }, drift_per_s: { x: 1, yaw: 10 } } },
      },
    },
  });
  // The ego not known yet: no block is sent, so no block can name the ego.
  assert.deepEqual(buildSpec(filled, undefined, SCENE), {
    text: '{"seed":7,"latency_ms":0,"packet_loss":0.25}',
    errors: [],
    withheld: ["car-2"],
    absent: [],
  });
  // The ego is car-2 itself: its faults are kept in the draft but not sent.
  assert.deepEqual(buildSpec(filled, "car-2", SCENE).withheld, ["car-2"]);
  assert.equal(buildSpec(EMPTY_DRAFT, "car-1", SCENE).text, '{"seed":0}');
  const zeros = { ...EMPTY_DRAFT, all: withValue(withValue(EMPTY_DRAFT.all, "packet_loss", "0"), "pose_noise_xy", "0.2") };
  assert.equal(buildSpec(zeros, "car-1", SCENE).text, '{"seed":0,"packet_loss":0,"pose_noise_xy":0.2}');
});

test("a draft names only agents and sensors of the scene on screen", () => {
  // Faults typed for an agent of another scene: never sent, and named as not sent.
  const elsewhere = withAgent(EMPTY_DRAFT, "car-9", (agent) => ({ ...agent, fields: withValue(agent.fields, "pose_offset_x", "1") }));
  assert.deepEqual(buildSpec(elsewhere, "car-1", SCENE), { text: '{"seed":0}', errors: [], withheld: [], absent: ["car-9"] });
  assert.deepEqual(buildSpec(elsewhere, undefined, SCENE).absent, ["car-9"]);
  // A sensor id car-2 does not have in this scene is never named.
  const radar = withAgent(EMPTY_DRAFT, "car-2", (agent) => ({ ...agent, dropout: withValue(withValue(agent.dropout, "radar", "0.5"), "lidar", "0.25") }));
  assert.equal(buildSpec(radar, "car-1", SCENE).text, '{"seed":0,"agents":{"car-2":{"sensor_dropout":{"lidar":0.25}}}}');
  assert.equal(buildSpec(radar, "car-1", { agents: ["car-1", "car-2"], sensors: [] }).text, '{"seed":0}');
});

test("drop stands alone, a wrong field stops the request and says which, and any agent id is kept", () => {
  const dropped = withAgent(EMPTY_DRAFT, "car-2", (agent) => ({ ...agent, drop: true, fields: withValue(agent.fields, "pose_offset_x", "3") }));
  assert.equal(buildSpec(dropped, "car-1", SCENE).text, '{"seed":0,"agents":{"car-2":{"drop":true}}}');
  const wrong = withAgent(EMPTY_DRAFT, "car-2", (agent) => ({ ...agent, dropout: withValue(agent.dropout, "lidar", "2") }));
  const built = buildSpec(wrong, "car-1", SCENE);
  assert.equal(built.text, null);
  assert.deepEqual(built.errors, ["car-2: Dropout of lidar (fraction, 0 to 1) must be a number from 0 to 1."]);
  const odd = withAgent(EMPTY_DRAFT, "__proto__", (agent) => ({ ...agent, fields: withValue(agent.fields, "pose_offset_y", "1") }));
  assert.equal(buildSpec(odd, "car-1", SCENE).text, '{"seed":0,"agents":{"__proto__":{"pose_offset_y":1}}}');
  // A calibration is sent only for a LiDAR the agent has.
  const camera = withAgent(EMPTY_DRAFT, "car-3", (agent) => ({ ...agent, calibration: new Map([["cam", new Map([["offset.x", "1"]])]]) }));
  assert.equal(buildSpec(camera, "car-1", SCENE).text, '{"seed":0}');
  assert.equal(hasFaults(EMPTY_AGENT), false);
  assert.equal(hasFaults({ ...EMPTY_AGENT, drop: true }), true);
  assert.deepEqual(
    lidarsOf([{ agent_id: "car-2", sensor_id: "lidar", modality: "lidar" }, { agent_id: "car-2", sensor_id: "cam", modality: "camera" }], "car-2"),
    ["lidar"],
  );
  assert.equal(firstFaultable(["car-1", "car-2"], "car-1"), "car-2");
  assert.equal(firstFaultable(["car-1"], "car-1"), "");
});

const MODELS: FaultModels = {
  plugins: [
    {
      name: "opencood",
      error: null,
      models: [{ key: "a", title: "Model A", faults: "applied", reason: null, summary: "Runs as a cluster job", repairs: ["bev-grid-search", "pkg-fix"] }],
    },
    {
      name: "griffin",
      error: null,
      models: [{ key: "b", title: null, faults: "refused", reason: "reads raw files", summary: "Faults cannot be applied to this model", repairs: [] }],
    },
  ],
  repairs: [{ name: "bev-grid-search", source: "builtin", version: "1", modalities: ["lidar"], options: { cell_m: "0.4" } }],
};

test("the model and repair pickers list what the model route says", () => {
  const choices = modelChoices(MODELS);
  assert.deepEqual(
    choices.map((item) => [item.value, item.label, item.disabled]),
    [
      ['["opencood","a"]', "Model A (opencood a)", false],
      ['["griffin","b"]', "b (griffin b): faults cannot be applied", true],
    ],
  );
  assert.deepEqual(repairChoices(MODELS, choices[0]!), [
    { name: "bev-grid-search", source: "builtin", version: "1", modalities: ["lidar"], options: { cell_m: "0.4" } },
    { name: "pkg-fix", source: "package", version: null, modalities: null, options: null },
  ]);
  assert.deepEqual(repairChoices(MODELS, null), []);
  assert.equal(isFaultModels({ format: "coperceive-fault-models", format_version: 1, ...MODELS }), true);
  assert.equal(isFaultModels({ format: "coperceive-fault-models", plugins: [] }), false);
  // A list without what the pickers read (a model's repairs, a repair's source) is refused.
  const [plugin] = MODELS.plugins;
  const bare = { ...plugin!, models: [{ ...plugin!.models[0]!, repairs: undefined }] };
  assert.equal(isFaultModels({ format: "coperceive-fault-models", ...MODELS, plugins: [bare] }), false);
  const unsourced = [{ ...MODELS.repairs[0]!, source: undefined }];
  assert.equal(isFaultModels({ format: "coperceive-fault-models", ...MODELS, repairs: unsourced }), false);
  const unlisted = [{ ...MODELS.repairs[0]!, options: undefined }];
  assert.equal(isFaultModels({ format: "coperceive-fault-models", ...MODELS, repairs: unlisted }), false);
});

test("without a model plugin the panel says so, and names the main window only in the app", () => {
  const ego = "so there is no model to choose here. The preview needs none: it takes the first agent of the scene as the ego.";
  assert.deepEqual(noModelTexts(true), {
    list:
      `This app has no model plugin installed beside it, ${ego} ` +
      "Choose the model of a job or a sweep in the main window, from the cluster's list.",
    repair: "Without a model there is no repair to choose here. Type its name in the main window.",
  });
  assert.deepEqual(noModelTexts(false), {
    list: `The server of this page has no model plugin installed, ${ego}`,
    repair: "Without a model there is no repair to choose here.",
  });
});

test("a plugin that cannot be read is named with its reason, once per plugin", () => {
  const broken = { name: "broken", error: "No module named 'missing'", models: [] };
  const other = { name: "other", error: "The manifest has no models.", models: [] };
  const after = "Reinstall it beside the server of this page. The preview works without a model.";
  assert.deepEqual(unreadablePlugins({ ...MODELS, plugins: [...MODELS.plugins, broken, other] }), [
    `The model plugin broken cannot be read: No module named 'missing'. ${after}`,
    `The model plugin other cannot be read: The manifest has no models. ${after}`,
  ]);
  assert.deepEqual(unreadablePlugins(MODELS), []);
  assert.deepEqual(unreadablePlugins(null), []);
  // The reason is read, so a list whose plugin does not say whether it has one is refused.
  const silent = { ...broken, error: undefined };
  assert.equal(isFaultModels({ format: "coperceive-fault-models", ...MODELS, plugins: [broken] }), true);
  assert.equal(isFaultModels({ format: "coperceive-fault-models", ...MODELS, plugins: [silent] }), false);
});

function agent(id: string, change: Partial<PreviewAgent> = {}): PreviewAgent {
  return {
    agent_id: id,
    ego: false,
    state: "sent",
    delay_us: 0,
    true_pose: IDENTITY,
    sent_pose: IDENTITY,
    pose_error: { x_m: 0, y_m: 0, z_m: 0, xy_m: 0, yaw_deg: 0 },
    sensors: [
      { sensor_id: "lidar", modality: "lidar", dropped: false, data_time_us: 100_000, points: 3, recorded: true, sent: true, read_by_model: null, move: IDENTITY },
    ],
    ...change,
  };
}

const PREVIEW: FaultPreview = {
  scene_id: "s",
  time_us: 200_000,
  spec: '{"agents":{"car-2":{"pose_offset_yaw":90.0,"time_offset_ms":100.0}},"seed":0}',
  ego_agent_id: "car-1",
  ego_rule: "the first agent of the scene",
  warnings: [],
  agents: [
    agent("car-1", { ego: true, state: "ego" }),
    agent("car-2", { delay_us: 100_000, sent_pose: { ...TURN, tx: 1, ty: 2 }, pose_error: { x_m: 1, y_m: 2, z_m: 0, xy_m: Math.sqrt(5), yaw_deg: 90 } }),
    agent("car-3", { state: "packet_lost", sent_pose: null, sensors: [] }),
  ],
};

test("the overlay draws each sent sweep at its own sample, by mode, and never a dropped or empty one", () => {
  assert.equal(isFaultPreview({ format: "coperceive-fault-preview", format_version: 1, ...PREVIEW }), true);
  assert.equal(isFaultPreview({ ...PREVIEW, format: "coperceive-fault-preview", agents: [{ agent_id: "x" }] }), false);
  // A partial answer is refused, never drawn: a pose error without yaw, a sensor without its modality.
  const partial = (change: Record<string, unknown>) => ({ ...PREVIEW, format: "coperceive-fault-preview", agents: [{ ...PREVIEW.agents[1]!, ...change }] });
  assert.equal(isFaultPreview(partial({ pose_error: { x_m: 1, y_m: 2, z_m: 0, xy_m: 2 } })), false);
  assert.equal(isFaultPreview(partial({ sensors: [{ ...PREVIEW.agents[1]!.sensors[0]!, modality: undefined }] })), false);
  assert.equal(isFaultPreview(partial({ delay_us: "100" })), false);
  assert.equal(isFaultPreview(partial({ ego: undefined })), false);
  assert.equal(isFaultPreview(partial({ pose_error: null, delay_us: null })), true);
  const both = sweepsToDraw(PREVIEW, "both", {});
  assert.deepEqual(both.map((sweep) => [sweep.agentId, sweep.sensorId, sweep.timeUs]), [["car-2", "lidar", 100_000]]);
  assert.deepEqual(sweepsToDraw(PREVIEW, "sent", {}).map((sweep) => sweep.agentId), ["car-1", "car-2"]);
  assert.deepEqual(sweepsToDraw(PREVIEW, "sent", { "car-2": true }).map((sweep) => sweep.agentId), ["car-1"]);
  assert.deepEqual(sweepsToDraw(PREVIEW, "recorded", {}), []);
  const dropped = { ...PREVIEW, agents: [agent("car-2", { sensors: [{ ...PREVIEW.agents[1]!.sensors[0]!, dropped: true, sent: false, move: null }] })] };
  assert.deepEqual(sweepsToDraw(dropped, "sent", {}), []);
  const empty = { ...PREVIEW, agents: [agent("car-2", { sensors: [{ ...PREVIEW.agents[1]!.sensors[0]!, points: 0 }] })] };
  assert.deepEqual(sweepsToDraw(empty, "sent", {}), []);
});

test("move places a world point by R · p + t, and the marks join recorded and sent poses", () => {
  const moved = movePoints(new Float32Array([1, 0, 0, 0, 2, 0.5]), { ...TURN, tx: 10, ty: -1, tz: 0.25 });
  const rounded = [...moved].map((value) => Math.round(value * 1e5) / 1e5);
  assert.deepEqual(rounded, [10, 0, 0.25, 8, -1, 0.75]);
  assert.deepEqual([...movePoints(new Float32Array([3, 4, 5]), IDENTITY)], [3, 4, 5]);
  const marks = poseMarks(PREVIEW, {});
  assert.deepEqual(marks.links, [0, 0, 0, 1, 2, 0]);
  assert.deepEqual(marks.headings.map((value) => Math.round(value * 1e9) / 1e9), [1, 2, 0, 1, 4, 0]); // heading +y after the turn
  assert.deepEqual(poseMarks(PREVIEW, { "car-2": true }), { links: [], headings: [] });
  // An agent that sends its recorded pose gets no mark.
  assert.deepEqual(poseMarks({ ...PREVIEW, agents: [agent("car-4")] }, {}), { links: [], headings: [] });
});

test("each agent's line says its state, delay, pose error and sensors in words", () => {
  assert.equal(
    agentLine(PREVIEW.agents[1]!),
    "Sent; data 100.0 ms old; pose error x 1.00 m, y 2.00 m, z 0.00 m, yaw 90.00°; lidar (lidar): 3 points, sent",
  );
  assert.equal(agentLine(PREVIEW.agents[0]!), "Ego: never faulted; lidar (lidar): 3 points, sent");
  assert.equal(agentLine(PREVIEW.agents[2]!), "Message lost (packet loss)");
});

function run(id: string, model: string, perturbation: Record<string, unknown> | null, evaluated = true, scope = "per_frame"): RunInfo {
  return {
    run_id: id,
    run: { format: "f", format_version: 1, run_id: id, model, created_utc: "", score_note: "", categories: [], sources: {}, provenance: { perturbation } },
    evaluated,
    config: { criterion: "iou", thresholds: [0.5], display_threshold: 0.5, class_thresholds: {}, ignore_gt_visibility_below: null, max_range_m: null, score_threshold: 0, ranking_scope: scope, gt_scope: "ego", comm_range_m: null },
    outputs: [],
  };
}

test("clean against faulted lists only runs the two-run compare accepts side by side", () => {
  const runs = [
    run("clean", "m", null),
    run("clean-unscored", "m", null, false),
    run("faulted", "m", { seed: 0, pose_noise_xy: 0.5 }),
    run("other-model", "n", { seed: 0 }),
    run("other-protocol", "m", { seed: 0 }, true, "all_agents"),
  ];
  assert.deepEqual(cleanRuns(runs).map((item) => item.run_id), ["clean"]);
  assert.deepEqual(faultedRunsFor(runs, cleanRuns(runs)[0]!).map((item) => item.run_id), ["faulted"]);
  assert.deepEqual(faultedRunsFor(runs, null), []);
  assert.deepEqual(cleanRuns(null), []);
});
