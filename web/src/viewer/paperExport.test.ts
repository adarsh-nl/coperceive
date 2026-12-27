import assert from "node:assert/strict";
import test from "node:test";
import {
  bothRunsNote,
  checkRadius,
  clampDecimals,
  defaultPaperOptions,
  paperRequestBody,
  paperSavedNote,
  toggleMetric,
} from "./paperExport.ts";

test("paper options default to fixtures and three metrics", () => {
  const options = defaultPaperOptions();
  assert.deepEqual(options.metrics, ["precision", "recall", "ap"]);
  assert.equal(options.qualitative, false);
  assert.equal(options.allowGriffin, false);
  assert.equal(options.allowCarla, false);
  assert.equal(options.boldBest, true);
  assert.equal(options.includeCounts, true);
  const body = paperRequestBody(options, "det-a", {
    scene_id: "synth_001",
    time_us: 0,
  });
  assert.equal(body.run_id, "det-a");
  assert.deepEqual(body.allow_datasets, []);
  assert.deepEqual(body.frames, []);
  assert.equal(options.agentColours, "agent");
  assert.equal(body.agent_colors, "agent");
  assert.equal(paperSavedNote("scene-paper.zip"), "Ready for Overleaf. Saved to scene-paper.zip.");
});

test("qualitative frames and dataset opt-in follow the checkboxes", () => {
  const options = {
    ...defaultPaperOptions(),
    qualitative: true,
    allowGriffin: true,
    decimals: 9,
  };
  const body = paperRequestBody(options, null, {
    scene_id: "synth_001",
    time_us: 100000,
    agent_id: "vehicle",
    sensor_id: "cam_front",
  });
  assert.equal(body.run_id, null);
  assert.equal(body.decimals, 6);
  assert.deepEqual(body.allow_datasets, ["griffin"]);
  assert.equal(body.frames.length, 1);
  assert.equal(body.frames[0]?.scene_id, "synth_001");
  assert.equal(clampDecimals(Number.NaN), 3);
});

test("the qualitative frames' agent colours follow the panel, and a toggle keeps them", () => {
  const byType = { ...defaultPaperOptions(), agentColours: "type" as const };
  assert.equal(paperRequestBody(byType, null, null).agent_colors, "type");
  assert.equal(toggleMetric(byType, "recall").agentColours, "type");
});

test("metric toggles keep a stable order", () => {
  const without = toggleMetric(defaultPaperOptions(), "recall");
  assert.deepEqual(without.metrics, ["precision", "ap"]);
  const restored = toggleMetric(without, "recall");
  assert.deepEqual(restored.metrics, ["precision", "recall", "ap"]);
});

test("run A beside run B is sent only for a qualitative frame of two evaluated runs", () => {
  const frame = { scene_id: "synth_001", time_us: 0 };
  const comparison = { against: "det-b", agentId: "vehicle", source: "fused" };
  const options = { ...defaultPaperOptions(), qualitative: true, bothRuns: true };
  assert.equal(defaultPaperOptions().bothRuns, false);
  const body = paperRequestBody(options, "det-a", frame, comparison);
  assert.deepEqual([body.against, body.agent_id, body.source], ["det-b", "vehicle", "fused"]);
  const without = [
    paperRequestBody({ ...options, bothRuns: false }, "det-a", frame, comparison),
    paperRequestBody({ ...options, qualitative: false }, "det-a", frame, comparison),
    paperRequestBody(options, "det-a", frame, null),
    paperRequestBody(options, "det-a", null, comparison),
    paperRequestBody(options, null, frame, comparison),
  ];
  for (const item of without) {
    // The request of one run is the one sent before two-run figures existed.
    assert.deepEqual(Object.keys(item).filter((key) => ["against", "agent_id", "source", "radius_m"].includes(key)), []);
  }
});

test("a radius is sent with the two-run figures only, and an empty field sends none", () => {
  const frame = { scene_id: "synth_001", time_us: 0 };
  const comparison = { against: "det-b", agentId: "vehicle", source: "fused" };
  const options = { ...defaultPaperOptions(), qualitative: true, bothRuns: true };
  assert.equal(options.bothRunsRadius, "");
  assert.equal("radius_m" in paperRequestBody(options, "det-a", frame, comparison), false);
  const near = { ...options, bothRunsRadius: "40" };
  assert.equal(paperRequestBody(near, "det-a", frame, comparison).radius_m, 40);
  assert.equal("radius_m" in paperRequestBody({ ...near, bothRuns: false }, "det-a", frame, comparison), false);
});

test("a radius is judged as it is typed, and what is no distance is never sent", () => {
  const frame = { scene_id: "synth_001", time_us: 0 };
  const comparison = { against: "det-b", agentId: "vehicle", source: "fused" };
  const options = { ...defaultPaperOptions(), qualitative: true, bothRuns: true };
  // On the way to 0.5 the field holds two texts that are not a radius yet.
  const typed = ["0", "0.", "0.5"].map((text) => checkRadius(text));
  assert.deepEqual(typed.map((found) => found.radiusM), [null, null, 0.5]);
  assert.deepEqual(typed.map((found) => found.error === null), [false, false, true]);
  assert.deepEqual(checkRadius(" 52.5 "), { radiusM: 52.5, error: null });
  assert.deepEqual(checkRadius("  "), { radiusM: null, error: null });
  for (const bad of ["0", "-3", "abc", "12,5", "1e", "1e999", "NaN"]) {
    assert.match(checkRadius(bad).error ?? "", /must be a number above 0/, bad);
    const asked = { ...options, bothRunsRadius: bad };
    assert.throws(() => paperRequestBody(asked, "det-a", frame, comparison), /must be a number above 0/, bad);
    // Without the two-run figures nobody asked for a radius.
    assert.equal("radius_m" in paperRequestBody({ ...asked, bothRuns: false }, "det-a", frame, comparison), false);
  }
});

test("the two-run note names both runs, the output and the dataset rule, or says how to choose run B", () => {
  const comparison = { against: "det-b", agentId: "vehicle", source: "fused" };
  const note = bothRunsNote("det-a", comparison);
  assert.match(note, /adds the AP of det-a and det-b .* output vehicle fused\./);
  // The bars are always added; the figure is not promised for a dataset whose frames are refused.
  assert.match(note, /figure of both at this sample follows the rule for the qualitative frames/);
  assert.match(note, /for Griffin and CARLA once allowed here, and for no other dataset\. /);
  assert.match(note, /counts the boxes farther away; without one it shows every box the evaluations judged\.$/);
  assert.match(bothRunsNote("det-a", null), /choose Run and Compare in the Predictions block/);
  assert.match(bothRunsNote("", comparison), /needs two evaluated runs/);
});
