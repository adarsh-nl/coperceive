// SPDX-License-Identifier: Apache-2.0
/** Where a fault studio request's scene is, which screen it is for, and what is noted of its job. */
import assert from "node:assert/strict";
import test from "node:test";
import type { BuilderChoices } from "./experimentBuilder.ts";
import type { IndexedDataset } from "./experimentChoices.ts";
import { findScene, studioAsk, submittedAsk, sweepAsk, type OpenDataset } from "./studioJob.ts";

function dataset(rawRoot: string, splits: Record<string, string[]>): IndexedDataset {
  return {
    adapter: "v2xset",
    rawRoot,
    splits: Object.entries(splits).map(([split, scenes]) => ({
      split: split === "all" ? null : split,
      index: { scenes: scenes.map((scene_id) => ({ scene_id })), cache: { relative_path: `cache${rawRoot}/${split}` } } as never,
    })),
  };
}

const servers = [
  { id: "one", datasets: [dataset("/a", { test: ["s1", "s2"], train: ["s1"] }), dataset("/b", { all: ["only"] })] },
  { id: "two", datasets: [dataset("/a", { test: ["s1"] })] },
];
const open = (profile_id: string, raw_root: string, split: string): OpenDataset => ({
  profile_id,
  raw_root,
  cache: `/home/tester/results/cache${raw_root}/${split}/`,
});

test("a scene is found by its id; the dataset the viewer reads decides between several", () => {
  assert.deepEqual(findScene(servers, "only", null), { profileId: "one", datasetKey: "v2xset|/b", splitName: "all" });
  assert.deepEqual(findScene(servers, "s2", null), { profileId: "one", datasetKey: "v2xset|/a", splitName: "test" });
  assert.deepEqual(findScene(servers, "s1", open("two", "/a", "test")), { profileId: "two", datasetKey: "v2xset|/a", splitName: "test" });
  assert.deepEqual(findScene(servers, "s1", open("one", "/a", "train")), { profileId: "one", datasetKey: "v2xset|/a", splitName: "train" });
});

test("the folder of prepared scenes names the open dataset, also without a raw root", () => {
  // Open predictions of a model that reads no raw files streams with an empty raw root.
  assert.deepEqual(findScene(servers, "s1", { ...open("two", "/a", "test"), raw_root: "" }), { profileId: "two", datasetKey: "v2xset|/a", splitName: "test" });
  assert.deepEqual(findScene(servers, "s1", { ...open("one", "/a", "train"), raw_root: "/a/" }), { profileId: "one", datasetKey: "v2xset|/a", splitName: "train" });
});

test("a scene found nowhere, or in several places with none open, is never guessed", () => {
  const nowhere = findScene(servers, "s9", null);
  assert.ok("error" in nowhere && nowhere.error.startsWith("No dataset indexed in this app has this scene."));
  const several = findScene(servers, "s1", null);
  assert.ok("error" in several && several.error.startsWith("3 indexed dataset splits have a scene with this id."));
  // Each screen says what can be chosen there.
  assert.ok(several.error.endsWith(" Choose the server, the dataset, the split and the scene below."));
  const sweeps = findScene(servers, "s1", null, "Type the folder below.");
  assert.ok("error" in sweeps && sweeps.error.endsWith(" a scene with this id. Type the folder below."));
});

test("a job and a sweep that are asked for wait for their own screens", () => {
  const request = { scene_id: "s1", plugin: null, model: null, spec: "latency_ms=100,seed=0", repair: null };
  sweepAsk.put({ request: { ...request, sweep: true }, dataset: null });
  assert.deepEqual([sweepAsk.isOpen(), studioAsk.isOpen(), studioAsk.current()], [true, false, null]);
  studioAsk.put({ request, dataset: null });
  sweepAsk.finish();
  assert.deepEqual([sweepAsk.isOpen(), studioAsk.isOpen()], [false, true]);
  assert.deepEqual([sweepAsk.current()?.request.sweep, studioAsk.current()?.request.sweep], [true, undefined]);
  studioAsk.finish();
});

test("a scene of another dataset is never taken for the one the viewer shows", () => {
  // "only" is in exactly one indexed split and "s1" in three; none of them is the open dataset.
  for (const [scene, dataset] of [
    ["only", open("one", "/c", "all")],
    ["only", open("two", "/b", "all")],
    ["only", open("one", "/a", "test")],
    ["only", { ...open("one", "/b", "all"), cache: "/home/tester/other/b/all" }],
    ["only", { ...open("one", "/b", "all"), raw_root: "/moved" }],
    ["s1", open("three", "/a", "test")],
    ["s9", open("one", "/a", "test")],
  ] as const) {
    const found = findScene(servers, scene, dataset);
    assert.ok("error" in found && found.error.startsWith("The dataset the viewer shows is not indexed in this app with this scene"), scene);
  }
});

test("the note holds what was submitted, and only for a job that runs the scene asked for", () => {
  const request = { scene_id: "s1", plugin: null, model: null, spec: "latency_ms=100,seed=0", repair: null };
  const choices = {
    sceneIds: ["s1", "s2"],
    model: { plugin: "opencood", key: "cobevt" },
    faultText: " latency_ms=200,seed=0\n",
  } as unknown as BuilderChoices;
  assert.deepEqual(submittedAsk(request, choices, { name: "bev-grid-search", options: ["cell_m=0.5"] }), {
    request: { scene_id: "s1", plugin: "opencood", model: "cobevt", spec: "latency_ms=200,seed=0", repair: "bev-grid-search" },
    repair_options: ["cell_m=0.5"],
  });
  assert.equal(submittedAsk(request, { ...choices, faultText: null }, null)?.request.spec, null);
  assert.equal(submittedAsk({ ...request, scene_id: "s3" }, choices, null), null);
});
