// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import { FUSED, buildFeatureMesh, isFeatureIndex, pickPlane, planeChoices, planeTexels, shownChoice, type FeatureFrame, type FeatureIndex, type FeaturePlane } from "./featureMaps.ts";
import { WEIGHT_CAUTION, isFusionWeights, missingPlaneNote, weightLegend, weightsNote, type FusionWeights } from "./fusionWeights.ts";

const SHARE: FusionWeights = { measure: "fused_share", layer: "backbone.fuse_modules.0.att", reason: null };

function plane(kind: FeaturePlane["kind"], agent_id: string | null, offset: number): FeaturePlane {
  return { kind, agent_id, rows: 1, cols: 2, scale: kind === "weight" ? 1 / 255 : 0.5, non_finite: 0, offset };
}

function frame(time_us: number, weights?: FusionWeights | null): FeatureFrame {
  const planes = [plane("agent", "ego", 0), plane("agent", "rsu", 2), plane("fused", null, 4)];
  if (weights?.measure) planes.push(plane("weight", "ego", 6), plane("weight", "rsu", 8));
  const corners: [number, number, number][] = [
    [0, 3, -1],
    [16, 3, -1],
    [0, -3, -1],
    [16, -3, -1],
  ];
  return { time_us, agent_id: "ego", corners, planes, bytes: planes.length * 2, ...(weights === undefined ? {} : { weights }) };
}

function index(frames: FeatureFrame[]): FeatureIndex {
  return {
    format: "coperceive-feature-view",
    format_version: 1,
    run_id: "r",
    scene_id: "s",
    status: "complete",
    stop: null,
    reason: null,
    saved_frames: frames.length,
    saved_bytes: 1000,
    max_bytes: 1000,
    model_class: "PointPillarIntermediate",
    agent_layer: "backbone.blocks.0",
    fused_layer: "backbone.fuse_modules.0",
    frames,
  };
}

test("the map list offers each agent's share after the maps before fusion", () => {
  const all = index([frame(100, SHARE), frame(200, SHARE)]);
  assert.ok(isFeatureIndex(all));
  assert.deepEqual(
    planeChoices(all).map(({ value, kind }) => [value, kind]),
    [
      [FUSED, "fused"],
      ["agent:ego", "agent"],
      ["agent:rsu", "agent"],
      ["weight:ego", "weight"],
      ["weight:rsu", "weight"],
    ],
  );
  assert.equal(pickPlane(all.frames[0], "weight:rsu")?.offset, 8);
  assert.equal(pickPlane(all.frames[0], "agent:rsu")?.offset, 2);
  assert.equal(pickPlane(frame(100), "weight:rsu"), null);
});

test("a share chosen in one run gives way to the fused map in a run without shares", () => {
  const withShares = index([frame(100), frame(200, SHARE)]);
  const without = index([frame(100, null)]);
  assert.equal(shownChoice(withShares, "weight:rsu"), "weight:rsu"); // one sample with it is enough
  assert.equal(shownChoice(without, "weight:rsu"), FUSED);
  assert.equal(shownChoice(without, "agent:rsu"), "agent:rsu");
  assert.equal(shownChoice(null, "weight:rsu"), "weight:rsu"); // nothing read yet: the choice is kept
});

test("an agent whose id starts like a choice does not mix up its map and its share", () => {
  const odd = { ...frame(100, SHARE), planes: [plane("agent", "weight:a", 0), plane("fused", null, 2), plane("weight", "weight:a", 4)], bytes: 6 };
  assert.equal(pickPlane(odd, "agent:weight:a")?.kind, "agent");
  assert.equal(pickPlane(odd, "weight:weight:a")?.kind, "weight");
});

test("a share is drawn on the same quad, named for its agent", () => {
  const shown = frame(100, SHARE);
  const share = shown.planes[4];
  const mesh = buildFeatureMesh(shown, share, planeTexels(new Uint8Array([0, 0, 0, 0, 0, 0, 0, 0, 255, 0]), share));
  assert.equal(mesh.userData.plane, "weight:rsu");
});

test("the legend says what the share is of, on the fixed range 0 to 1", () => {
  const legend = (measure: FusionWeights["measure"]) => {
    const all = index([frame(100, { ...SHARE, measure })]);
    return weightLegend(all, all.frames[0].planes[3]);
  };
  assert.equal(
    legend("fused_share"),
    "Share of the fused value that comes from this agent: 0 to 1 for every agent and sample; darker is lower and 0 is not drawn. The agents' shares at a cell add up to 1.",
  );
  assert.match(legend("attention_share"), /^Share of each cell's attention that goes to this agent.*later steps also shape the fused value\): 0 to 1/);
  assert.match(legend("channel_share"), /^Share of the channels whose fused value is this agent's/);
});

test("an attention share is not said to be where the fused value comes from", () => {
  const all = index([frame(100, { ...SHARE, measure: "attention_share" })]);
  const shown = `${weightLegend(all, all.frames[0].planes[3])} ${WEIGHT_CAUTION}`; // as the block shows it
  assert.doesNotMatch(shown, /fused value (that )?comes from|takes its values? from/i);
  assert.match(shown, /later steps also shape the fused value/);
  assert.match(shown, /It describes one step inside the model\. It is not a proof that the agent helped:$/);
});

test("a scene without shares says why, or that its maps are older", () => {
  const reason: FusionWeights = { measure: null, layer: null, reason: "Foo is not a model class whose fusion this plugin knows" };
  assert.equal(weightsNote(index([frame(100, reason)])), "Fusion weights not available: Foo is not a model class whose fusion this plugin knows.");
  assert.match(weightsNote(index([frame(100, null)])), /^These maps were saved without fusion weights, by an earlier version/);
  assert.match(weightsNote(index([frame(100)])), /run this scene again with --capture-features and --force\.$/);
  assert.equal(weightsNote(index([frame(100, reason), frame(200, SHARE)])), ""); // some sample has them
  assert.equal(weightsNote(index([])), ""); // no maps at all: the block's own note says why
});

test("a sample without the chosen share gives its reason; another missing map keeps its note", () => {
  const without = frame(100, { measure: null, layer: null, reason: "the attention did not run." });
  assert.equal(missingPlaneNote(without, "weight:ego"), "No fusion weights at this sample: the attention did not run. Choose another map.");
  assert.match(missingPlaneNote(without, "agent:other"), /^This sample's map has no plane for the chosen agent/);
  assert.match(missingPlaneNote(frame(100, SHARE), "weight:other"), /^This sample's map has no plane for the chosen agent/);
});

test("weights that are not whole are refused with the index", () => {
  assert.ok([undefined, null, SHARE].every(isFusionWeights));
  for (const broken of [{ ...SHARE, measure: "toString" }, { measure: null, layer: null, reason: null }, { measure: 1 }, {}, "x"]) {
    assert.equal(isFusionWeights(broken), false, JSON.stringify(broken));
    assert.equal(isFeatureIndex(index([{ ...frame(100), weights: broken as unknown as FusionWeights }])), false);
  }
});
