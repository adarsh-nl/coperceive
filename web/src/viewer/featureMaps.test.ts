// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import * as THREE from "three";
import {
  FUSED,
  RAMP,
  buildFeatureMesh,
  createPlanesCache,
  disposeFeatureGroup,
  featureFailure,
  featureIndexPath,
  featureNote,
  featurePlanesPath,
  featureRanges,
  featureSamples,
  featureStop,
  isFeatureIndex,
  legendText,
  pickPlane,
  planeChoices,
  planeTexels,
  rampColour,
  sizeText,
  type FeatureFrame,
  type FeatureIndex,
} from "./featureMaps.ts";

const TIMES = [100, 200, 300, 400, 500];

function frame(time_us: number): FeatureFrame {
  return {
    time_us,
    agent_id: "ego",
    corners: [
      [0, 3, -1],
      [16, 3, -1],
      [0, -3, -1],
      [16, -3, -1],
    ],
    planes: [
      { kind: "agent", agent_id: "ego", rows: 2, cols: 3, scale: 0.5, non_finite: 0, offset: 0 },
      { kind: "agent", agent_id: "rsu", rows: 2, cols: 3, scale: 0.25, non_finite: 1, offset: 6 },
      { kind: "fused", agent_id: null, rows: 2, cols: 3, scale: 0, non_finite: 0, offset: 12 },
    ],
    bytes: 18,
  };
}

function index(changes: Partial<FeatureIndex> = {}): FeatureIndex {
  return {
    format: "coperceive-feature-view",
    format_version: 1,
    run_id: "run a",
    scene_id: "scene/1",
    status: "complete",
    stop: null,
    reason: null,
    saved_frames: 3,
    saved_bytes: 54,
    max_bytes: 268435456,
    model_class: "PointPillarCoBEVT",
    agent_layer: "backbone",
    fused_layer: "fusion_net",
    frames: [frame(100), frame(200), frame(400)],
    ...changes,
  };
}

test("the answer is checked whole before anything is drawn", () => {
  assert.ok(isFeatureIndex(index()));
  assert.ok(isFeatureIndex(index({ status: "not_captured", stop: "not_captured", frames: [] })));
  assert.ok(isFeatureIndex(index({ status: "not_captured", stop: "not_in_capture", frames: [] })));
  const broken: unknown[] = [
    null,
    { ...index(), format: "other" },
    { ...index(), status: "done" },
    { ...index(), stop: "later" },
    { ...index(), saved_frames: -1 },
    { ...index(), saved_bytes: null },
    { ...index(), frames: [{ ...frame(100), corners: [[0, 0, 0]] }] },
    { ...index(), frames: [{ ...frame(100), planes: [frame(100).planes[0]] }] },
    { ...index(), frames: [{ ...frame(100), bytes: 17 }] }, // a plane would end past the bytes
    { ...index(), frames: [{ ...frame(100), planes: [{ ...frame(100).planes[0], scale: Number.NaN }, frame(100).planes[2]] }] },
  ];
  for (const value of broken) assert.equal(isFeatureIndex(value), false, JSON.stringify(value));
});

test("the routes quote the scene and the run", () => {
  assert.equal(featureIndexPath("scene/1", "run a"), "/api/scenes/scene%2F1/predictions/run%20a/features");
  assert.equal(featurePlanesPath("s", "r", 42), "/api/scenes/s/predictions/r/features/42");
  assert.match(featureFailure("409 changed."), /^Could not read the feature maps: 409 changed\. Turn Show feature maps off and on/);
  assert.match(featureFailure("  "), /the request failed/);
});

test("the timeline marks the samples that have a map, in runs of neighbours", () => {
  const samples = featureSamples(index(), TIMES);
  assert.deepEqual(samples, [0, 1, 3]);
  assert.deepEqual(featureRanges(samples), [
    { start: 0, end: 1 },
    { start: 3, end: 3 },
  ]);
  assert.deepEqual(featureRanges([]), []);
});

test("where maps stop and why: the budget, another stop, a model that cannot be captured, none", () => {
  assert.equal(featureStop(index(), TIMES), null); // complete: nothing stops
  const budget = index({ status: "partial", stop: "budget", reason: "byte budget reached: a frame of 9 bytes did not fit", frames: [frame(100), frame(200)] });
  const stop = featureStop(budget, TIMES);
  assert.equal(stop?.sample, 2);
  assert.match(stop?.text ?? "", /^Feature maps stop after sample 2: the run's byte budget \(--capture-max-bytes, 268435456 bytes\) was reached\. To see more, run this scene again with a larger --capture-max-bytes and --force\.$/);
  const stopped = index({ status: "partial", stop: "stopped", reason: "capture stopped: the plugin reported 1 feature file name(s) that are not the two of this frame", frames: [frame(100)] });
  assert.equal(featureStop(stopped, TIMES)?.text, "Feature maps stop after sample 1: capture stopped: the plugin reported 1 feature file name(s) that are not the two of this frame.");
  const unavailable = index({ status: "unavailable", stop: "unavailable", reason: "model class Foo is not one the plugin captures", frames: [] });
  assert.deepEqual(featureStop(unavailable, TIMES), {
    sample: 0,
    text: "No feature maps: this model cannot be captured: model class Foo is not one the plugin captures.",
  });
  const none = index({ status: "not_captured", stop: "not_captured", frames: [] });
  assert.equal(
    featureStop(none, TIMES)?.text,
    "No feature maps: this run was made without --capture-features. To see maps, run this scene again with --capture-features and --force (without --force a scene that already has its boxes is skipped). Boxes that model run did not make, such as the detections of a ROS 2 recording, have no maps: run a model on the scene under another run id.",
  );
  // The run captured, but lists nothing for this scene: another sentence, the same remedy.
  const skipped = index({ status: "not_captured", stop: "not_in_capture", frames: [] });
  assert.equal(
    featureStop(skipped, TIMES)?.text,
    "No feature maps: this run saved feature maps, but none for this scene: the scene did not complete, or it was skipped (it already had its boxes, or it was not selected) while the run saved them. To see maps, run this scene again with --capture-features and --force.",
  );
  // A stop after the last sample is not drawn.
  assert.equal(featureStop(index({ status: "partial", stop: "budget", frames: TIMES.map(frame) }), TIMES), null);
});

test("the panel says, for the sample on screen, whether it has a map and if not why", () => {
  assert.equal(featureNote(index(), TIMES, 100), "Maps for 3 of 5 samples.");
  assert.equal(featureNote(index(), TIMES, 300), "No map at this sample: the run saved no map for this time. Maps for 3 of 5 samples.");
  const budget = index({ status: "partial", stop: "budget", reason: "byte budget reached", frames: [frame(100), frame(200)] });
  assert.match(featureNote(budget, TIMES, 200), /^Maps for 2 of 5 samples\. Feature maps stop after sample 2: the run's byte budget/);
  assert.match(featureNote(budget, TIMES, 400), /^No map at this sample\. Feature maps stop after sample 2/);
  const none = index({ status: "not_captured", stop: "not_captured", frames: [] });
  assert.match(featureNote(none, TIMES, 100), /^No feature maps in this scene: this run was made without --capture-features\. /);
  const skipped = index({ status: "not_captured", stop: "not_in_capture", frames: [] });
  assert.match(featureNote(skipped, TIMES, 100), /^No feature maps in this scene: this run saved feature maps, but none for this scene: /);
  // The run saved maps, and its copy on this computer lacks them: how many, and how large.
  const away = index({ stop: "not_here", saved_frames: 72, saved_bytes: 2_202_010, frames: [] });
  assert.ok(isFeatureIndex(away));
  const said = "he run saved maps for 72 samples of this scene (2.1 MiB), but they are not on this computer.";
  assert.equal(featureNote(away, TIMES, 100), `T${said}`);
  assert.deepEqual(featureStop(away, TIMES), { sample: 0, text: `No feature maps: t${said}` });
  assert.equal(sizeText(1), "0.1 MiB");
  // Complete, yet no frame was saved: said plainly, never an empty reason.
  assert.equal(featureNote(index({ frames: [] }), TIMES, 100), "No feature maps in this scene: the run saved no map for this scene.");
});

test("the map choices are the fused map and each agent once, and a choice picks its plane", () => {
  const choices = planeChoices(index());
  assert.deepEqual(
    choices.map((choice) => choice.value),
    [FUSED, "agent:ego", "agent:rsu"],
  );
  assert.equal(pickPlane(frame(100), FUSED)?.kind, "fused");
  assert.equal(pickPlane(frame(100), "agent:rsu")?.offset, 6);
  assert.equal(pickPlane(frame(100), "agent:other"), null);
});

test("the ramp grows lighter with the value, so the map reads without colour too", () => {
  const luminance = ([r, g, b]: readonly number[]) => 0.2126 * r + 0.7152 * g + 0.0722 * b;
  for (let i = 1; i < RAMP.length; i += 1) assert.ok(luminance(RAMP[i]) > luminance(RAMP[i - 1]), `stop ${i}`);
  let previous = -1;
  for (let byte = 0; byte <= 255; byte += 1) {
    const now = luminance(rampColour(byte));
    assert.ok(now >= previous - 0.75, `byte ${byte}`); // rounding to whole channel values only
    previous = now;
  }
  assert.deepEqual(rampColour(0), [...RAMP[0]]);
  assert.deepEqual(rampColour(255), [...RAMP[RAMP.length - 1]]);
});

test("texels are one plane's bytes in order, transparent where the value is 0", () => {
  const bytes = new Uint8Array([0, 255, 10, 20, 30, 40, 1, 2, 3, 4, 5, 6, 0, 0, 0, 0, 0, 0]);
  const plane = frame(100).planes[1];
  const texels = planeTexels(bytes, plane);
  assert.equal(texels.length, 6 * 4);
  assert.deepEqual([...texels.slice(0, 4)], [...rampColour(1), 255]); // row 0, column 0 of the rsu plane
  assert.deepEqual([...texels.slice(20, 24)], [...rampColour(6), 255]);
  const first = planeTexels(bytes, frame(100).planes[0]);
  assert.equal(first[3], 0); // a 0 byte is not drawn
  assert.deepEqual([...first.slice(4, 8)], [...rampColour(255), 255]);
});

test("the legend states the plane's range in the network's unit and what was not finite", () => {
  const [ego, rsu, fused] = frame(100).planes;
  assert.equal(legendText(ego), "Mean absolute activation of this agent's features before fusion, 0 to 128; darker is lower.");
  assert.match(legendText(rsu), /0 to 63\.8; darker is lower\. 1 cells were not finite and are drawn as 0\.$/);
  assert.match(legendText(fused), /^Mean absolute activation of the fused features, 0 \(no positive value\)/);
});

test("the quad lies on the frame's corners with row 0 at the texture's first row", () => {
  const plane = frame(100).planes[0];
  const mesh = buildFeatureMesh(frame(100), plane, planeTexels(new Uint8Array(18).fill(9), plane));
  const position = mesh.geometry.getAttribute("position");
  const uv = mesh.geometry.getAttribute("uv");
  assert.deepEqual([position.getX(1), position.getY(1), position.getZ(1)], [16, 3, -1]);
  assert.deepEqual([uv.getX(0), uv.getY(0), uv.getX(3), uv.getY(3)], [0, 0, 1, 1]);
  assert.deepEqual([...(mesh.geometry.getIndex()?.array ?? [])], [0, 1, 2, 2, 1, 3]);
  const material = mesh.material as THREE.MeshBasicMaterial;
  const texture = material.map as THREE.DataTexture;
  assert.deepEqual([texture.image.width, texture.image.height], [plane.cols, plane.rows]);
  assert.equal(texture.flipY, false);
  assert.equal(material.depthWrite, false);
  const group = new THREE.Group();
  group.add(mesh);
  let disposed = 0;
  texture.addEventListener("dispose", () => (disposed += 1));
  material.addEventListener("dispose", () => (disposed += 1));
  disposeFeatureGroup(group);
  assert.equal(group.children.length, 0);
  assert.equal(disposed, 2);
});

test("the planes cache is bounded by bytes and drops the oldest first", () => {
  const cache = createPlanesCache(10);
  cache.put("a", new Uint8Array(4));
  cache.put("b", new Uint8Array(4));
  assert.ok(cache.get("a")); // a is now the newest
  cache.put("c", new Uint8Array(4));
  assert.equal(cache.get("b"), undefined);
  assert.ok(cache.get("a") && cache.get("c"));
  assert.equal(cache.size(), 8);
  cache.put("big", new Uint8Array(11)); // larger than the whole cache: not kept
  assert.equal(cache.get("big"), undefined);
});
