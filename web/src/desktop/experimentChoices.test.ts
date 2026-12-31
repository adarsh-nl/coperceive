// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import type { ClusterIndexDocument, ClusterSceneStatusEntry } from "./clusterDatasets.ts";
import { experimentScenes, indexedDatasets, zooModelGroups, zooModelGroupsFor } from "./experimentChoices.ts";
import type { BuiltinPlugin, PipelineEntry } from "./runPlan.ts";

/** The OpenCOOD plugin as the cluster lists it: the plan parity fixture, which
 * tests/test_plan_parity.py holds equal to the CLI's real `model list --json`. */
const listing = JSON.parse(
  readFileSync(new URL("../../../tests/fixtures/plan_parity/model_list_no_raw.json", import.meta.url), "utf8"),
) as { plugins: BuiltinPlugin[] };

function entry(plugin: BuiltinPlugin, source: "builtin" | "custom" = "builtin"): PipelineEntry {
  return {
    id: plugin.name,
    name: plugin.name,
    description: "",
    source,
    spec: {} as PipelineEntry["spec"],
    registration_path: null,
    plugin_manifest: plugin.manifest,
    builtin: plugin,
  };
}

const opencood = entry(listing.plugins[0]);

test("zoo models are grouped by training dataset, groups by name, models by title", () => {
  const groups = zooModelGroups([opencood]);
  assert.deepEqual(
    groups.map((group) => [group.dataset, group.models.map((model) => model.zoo.title)]),
    [
      [
        "opv2v",
        [
          "CoBEVT LiDAR with feature compression (OPV2V)",
          "CoBEVT LiDAR without feature compression (OPV2V)",
          "F-Cooper LiDAR (OPV2V)",
          "PointPillar attentive fusion LiDAR (OPV2V)",
          "PointPillar attentive fusion LiDAR with feature compression (OPV2V)",
          "PointPillar early fusion LiDAR (OPV2V)",
          "V2VNet LiDAR (OPV2V)",
          "VoxelNet attentive fusion LiDAR (OPV2V)",
          "VoxelNet attentive fusion LiDAR with feature compression (OPV2V)",
          "VoxelNet early fusion LiDAR (OPV2V)",
        ],
      ],
      [
        "v2xset",
        [
          "CoBEVT LiDAR (V2XSet)",
          "V2X-ViT LiDAR, trained with simulated noise (V2XSet)",
          "Where2comm LiDAR, trained with simulated noise (V2XSet)",
        ],
      ],
    ],
  );
  const [v2xset] = zooModelGroups([opencood], "v2xset");
  assert.equal(v2xset.models.length, 3);
  assert.deepEqual(
    [v2xset.models[0].plugin, v2xset.models[0].key, v2xset.models[0].pipeline],
    ["opencood", "cobevt-lidar-v2xset", opencood],
  );
  assert.deepEqual(zooModelGroups([opencood], "griffin"), []);
});

test("a model without a zoo block, a custom pipeline and an unlisted plugin are not offered", () => {
  const plain: BuiltinPlugin = {
    name: "griffin",
    manifest: "/opt/coperceive/plugins/griffin/model.yaml",
    error: null,
    modules: [],
    models: { "vehicle-side": { gpu: true, options: ["ckpt_root"] } },
  };
  const custom = entry(listing.plugins[0], "custom");
  const unlisted: PipelineEntry = { ...entry(plain), builtin: null };
  assert.deepEqual(zooModelGroups([entry(plain), custom, unlisted]), []);
});

test("titles that sort equal fall back to plugin and key, so the order never depends on input order", () => {
  const twin = structuredClone(listing.plugins[0]);
  twin.name = "another";
  const forward = zooModelGroups([opencood, entry(twin)], "v2xset")[0].models;
  const backward = zooModelGroups([entry(twin), opencood], "v2xset")[0].models;
  assert.deepEqual(
    forward.map((model) => model.plugin),
    ["another", "opencood", "another", "opencood", "another", "opencood"],
  );
  assert.deepEqual(
    backward.map((model) => model.plugin),
    forward.map((model) => model.plugin),
  );
});

function index(ids: string[]): ClusterIndexDocument {
  return {
    schema: "coperceive-cluster-index-1",
    adapter: "v2xset",
    raw_root: "/data/v2xset",
    split: "test",
    params: {},
    licence: null,
    fingerprint: { algorithm: "sha1-mtime-size-v1", digest: "ab", entries: 1, truncated: false },
    cache: { relative_path: "coperceive-cache/v2xset/0123456789ab/test" },
    scene_count: ids.length,
    scenes: ids.map((scene_id) => ({
      scene_id,
      sample_count: 72,
      duration_s: 7.2,
      agent_count: 2,
      sensors: {} as ClusterIndexDocument["scenes"][number]["sensors"],
    })),
    errors: [],
    truncated: false,
    elapsed_ms: 1,
  };
}

function status(scene_id: string, state: ClusterSceneStatusEntry["state"]): ClusterSceneStatusEntry {
  return { scene_id, state, reason: null, job_id: null, prepared_unix: null, scene_dir: scene_id };
}

test("the ready scenes of a dataset view index are the experiment's scenes, in the index's order", () => {
  const chosen = experimentScenes("/home/tester/results/", index(["s3", "s1", "s2", "s4"]), [
    status("s1", "ready"),
    status("s2", "stale"),
    status("s3", "ready"),
    status("s4", "failed"),
    status("other", "ready"),
  ]);
  assert.deepEqual(chosen, {
    folder: "/home/tester/results/coperceive-cache/v2xset/0123456789ab/test",
    sceneIds: ["s3", "s1"],
  });
});

test("the scenes folder is written as the desktop shell's cache_dir writes it", () => {
  const ready = [status("s1", "ready")];
  const relative = "coperceive-cache/v2xset/0123456789ab/test";
  for (const [root, folder] of [
    ["/home//tester/./results/", `/home/tester/results/${relative}`],
    ["~/results//", `~/results/${relative}`],
    ["~", `~/${relative}`],
    ["/", `/${relative}`],
  ]) {
    const chosen = experimentScenes(root, index(["s1"]), ready);
    assert.ok(!("error" in chosen), root);
    assert.equal(chosen.folder, folder, root);
  }
});

test("no ready scene is an error that says what to do", () => {
  const chosen = experimentScenes("/r", index(["s1"]), [status("s1", "preparing")]);
  assert.ok("error" in chosen);
  assert.match(chosen.error, /^No scene of this split is prepared on the cluster yet\. .*prepare the scenes/);
});

test("the scenes' own dataset comes first; a block without a dataset or title is not offered", () => {
  assert.deepEqual(
    zooModelGroupsFor([opencood], "v2xset").map((group) => group.dataset),
    ["v2xset", "opv2v"],
  );
  assert.deepEqual(
    zooModelGroupsFor([opencood], "griffin").map((group) => group.dataset),
    ["opv2v", "v2xset"],
  );
  const odd = structuredClone(listing.plugins[0]);
  odd.models = {
    untitled: { gpu: true, options: [], zoo: { title: "", dataset: "v2xset", fusion: "late", method: "m", modalities: [] } },
    nowhere: { gpu: true, options: [], zoo: { title: "T", dataset: "", fusion: "late", method: "m", modalities: [] } },
  };
  assert.deepEqual(zooModelGroups([entry(odd)]), []);
});

test("cached indexes become datasets by adapter and raw root, each with its splits", () => {
  const train = { ...index(["t1"]), split: "train" };
  const test2 = index(["s1"]);
  const datasets = indexedDatasets([
    { adapter: "v2xset", raw_root: "/data/v2xset", split: "test", document: test2, saved_unix: 2 },
    { adapter: "opv2v", raw_root: "/data/opv2v", split: null, document: index([]), saved_unix: 3 },
    { adapter: "v2xset", raw_root: "/data/v2xset", split: "train", document: train, saved_unix: 1 },
  ]);
  assert.deepEqual(
    datasets.map((dataset) => [dataset.adapter, dataset.rawRoot, dataset.splits.map((split) => split.split)]),
    [
      ["opv2v", "/data/opv2v", [null]],
      ["v2xset", "/data/v2xset", ["test", "train"]],
    ],
  );
  assert.equal(datasets[1].splits[1].index, train);
});
