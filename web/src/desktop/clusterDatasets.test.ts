// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert";
import {
  canPrepareWholeDataset,
  clusterIndexRequest,
  datasetSplits,
  detectForSplit,
  emptyIndexExplanation,
  formatDetectBannerTitle,
  formatIndexHeader,
  indexingLabel,
  openableDetectDocument,
  splitLabel,
  wholeDatasetOffer,
  splitErrorText,
  formatDuration,
  formatEstimate,
  prepareEstimateLine,
  formatLicenceInfo,
  formatSensorsSummary,
  formatStorageEstimate,
  datasetDetect,
  datasetIndex,
  datasetStatus,
  datasetPrepare,
  datasetPrepareSubmit,
  datasetOpen,
  recoverFromRefusedPrepareSubmit,
  _resetStubStore,
  _setStubSceneState,
  _setInvokeForTesting,
  _setListenForTesting,
  type ClusterDetectDocument,
  type ClusterIndexDocument,
  type ClusterCommandProgress,
  type ClusterVersionStatus,
  wholeDatasetScenes,
  cancelClusterCommand,
  clusterCoperceiveStatus,
  listenTauri,
  newRequestId,
  progressForRequest,
  splitVersionHint,
  versionHint,
  versionWarning,
  withVersionHint,
  VERSION_HINT_MARKER,
} from "./clusterDatasets.ts";

test("formatDetectBannerTitle formats adapter, split, and scene count plainly", () => {
  const docOpv2v: ClusterDetectDocument = {
    schema: "coperceive-cluster-detect-1",
    path: "/datasets/opv2v/test",
    adapter: "opv2v",
    raw_root: "/datasets/opv2v",
    split: "test",
    params: { split: "test" },
    licence: null,
    scene_count: 16,
    status: "ok",
    reason: null,
  };
  assert.strictEqual(formatDetectBannerTitle(docOpv2v), "OPV2V · test · 16 scenes");

  const docGriffin: ClusterDetectDocument = {
    schema: "coperceive-cluster-detect-1",
    path: "/datasets/griffin",
    adapter: "griffin",
    raw_root: "/datasets/griffin",
    split: null,
    params: {},
    licence: null,
    scene_count: 1,
    status: "ok",
    reason: null,
  };
  assert.strictEqual(formatDetectBannerTitle(docGriffin), "GRIFFIN · 1 scene");
});

test("formatLicenceInfo formats known and unknown licence metadata with links", () => {
  const unknownLicence = {
    status: "unknown",
    spdx: null,
    notice: "No licence published.",
    links: ["https://mobility-lab.seas.ucla.edu/opv2v/"],
  };
  const resUnknown = formatLicenceInfo(unknownLicence);
  assert.strictEqual(
    resUnknown.statusText,
    "licence not published — research use on this cluster only",
  );
  assert.deepStrictEqual(resUnknown.links, ["https://mobility-lab.seas.ucla.edu/opv2v/"]);

  const knownLicence = {
    status: "known",
    spdx: "Apache-2.0",
    notice: "Apache License 2.0",
    links: ["https://example.com/license"],
  };
  const resKnown = formatLicenceInfo(knownLicence);
  assert.strictEqual(resKnown.statusText, "SPDX: Apache-2.0");
  assert.deepStrictEqual(resKnown.links, ["https://example.com/license"]);

  const nullLicence = formatLicenceInfo(null);
  assert.strictEqual(nullLicence.statusText, "Licence not specified.");
  assert.deepStrictEqual(nullLicence.links, []);
});

test("formatDuration and formatSensorsSummary handle missing and populated data", () => {
  assert.strictEqual(formatDuration(null), "—");
  assert.strictEqual(formatDuration(undefined), "—");
  assert.strictEqual(formatDuration(6), "6.0s");
  assert.strictEqual(formatDuration(3.24), "3.2s");

  assert.strictEqual(formatSensorsSummary(null), "—");
  assert.strictEqual(
    formatSensorsSummary({
      sensors: 2,
      camera_samples: 240,
      lidar_samples: 60,
    }),
    "240 cam / 60 lidar (2 sensors)",
  );
});

test("formatStorageEstimate gives sensible bounds from byte sizes or scene counts", () => {
  const mockDoc: ClusterIndexDocument = {
    schema: "coperceive-cluster-index-1",
    adapter: "opv2v",
    raw_root: "/data/opv2v",
    split: "test",
    params: {},
    licence: null,
    fingerprint: { algorithm: "sha1-mtime-size-v1", digest: "abc", entries: 10, truncated: false },
    cache: { relative_path: "coperceive-cache/opv2v/abc/test" },
    scene_count: 16,
    scenes: [],
    errors: [],
    truncated: false,
    elapsed_ms: 100,
    storage_estimate_bytes: 2.5 * 1024 * 1024 * 1024,
  };
  assert.strictEqual(formatStorageEstimate(mockDoc), "~2.5 GB");

  delete mockDoc.storage_estimate_bytes;
  assert.strictEqual(formatStorageEstimate(mockDoc), "~2.3 GB");
});

test("datasetPrepare returns preview matching the backend contract", async () => {
  const preview = await datasetPrepare("profile-1", {
    adapter: "opv2v",
    rawRoot: "/datasets/opv2v",
    split: "test",
    scenes: "all",
  });

  assert.strictEqual(preview.job_name, "coperceive-prepare-opv2v");
  assert.ok(preview.script.includes("# No GPU requested (CPU-only job)."));
  assert.ok(preview.script.includes("--adapter \"opv2v\""));
  assert.ok(preview.script.includes('--scenes "$SCENE"'));
  assert.ok(preview.script.includes("#SBATCH --array=0-2%3"), preview.script);
  assert.ok(preview.preview_hash.length > 0);
  assert.strictEqual(preview.gres, null);
  assert.strictEqual(preview.cpus_per_task, 1);
  assert.ok(preview.cache_root.length > 0);

  // Test optional workers
  const previewWorkers = await datasetPrepare("profile-1", {
    adapter: "opv2v",
    rawRoot: "/datasets/opv2v",
    split: "test",
    scenes: ["scene_0001", "scene_0002"],
    workers: 2,
  });
  assert.strictEqual(previewWorkers.cpus_per_task, 1);
  assert.strictEqual(previewWorkers.array_tasks, 2);
  assert.strictEqual(previewWorkers.throttle, 2);
  assert.ok(previewWorkers.script.includes("#SBATCH --array=0-1%2"));
  assert.ok(previewWorkers.script.includes("SCENES=(scene_0001 scene_0002)"));
});

test("datasetDetect and datasetIndex provide typed cluster contract shapes", async () => {
  const detectRes = await datasetDetect("profile-1", "/datasets/opv2v/test");
  assert.strictEqual(detectRes.schema, "coperceive-cluster-detect-1");
  assert.strictEqual(detectRes.status, "ok");
  assert.strictEqual(detectRes.adapter, "opv2v");
  assert.strictEqual(detectRes.scene_count, 16);

  const indexRes = await datasetIndex("profile-1", "opv2v", "/datasets/opv2v", "test");
  assert.strictEqual(indexRes.schema, "coperceive-cluster-index-1");
  assert.strictEqual(indexRes.adapter, "opv2v");
  assert.strictEqual(indexRes.scene_count, 16);
  assert.strictEqual(indexRes.scenes.length, 16);
  assert.strictEqual(indexRes.scenes[0]?.scene_id, "scene_0001");
  assert.strictEqual(indexRes.scenes[0]?.sample_count, 60);
  assert.strictEqual(indexRes.scenes[0]?.sensors.camera_samples, 240);
  assert.strictEqual(indexRes.scenes[0]?.sensors.lidar_samples, 60);
});

test("datasetStatus tracks scene status states plainly", async () => {
  _resetStubStore();
  const ds = { adapter: "opv2v", rawRoot: "/datasets/opv2v", split: "test", cacheRelative: "coperceive-cache/opv2v/3b1e2f0a9c77/test" };

  // Initially empty
  const initialStatus = await datasetStatus("profile-1", ds);
  assert.strictEqual(initialStatus.schema, "coperceive-cluster-scene-status-1");
  assert.strictEqual(initialStatus.scenes.length, 0);

  // Mark scenes in different states
  _setStubSceneState(ds, "scene_0001", "ready");
  _setStubSceneState(ds, "scene_0002", "preparing", null, "651911");
  _setStubSceneState(ds, "scene_0003", "failed", "vehicle-side/pose/000000.json: missing");
  _setStubSceneState(ds, "scene_0004", "stale");

  const statusDoc = await datasetStatus("profile-1", ds);
  assert.strictEqual(statusDoc.scenes.length, 4);

  const s1 = statusDoc.scenes.find((s) => s.scene_id === "scene_0001");
  assert.strictEqual(s1?.state, "ready");
  assert.strictEqual(s1?.reason, null);

  const s2 = statusDoc.scenes.find((s) => s.scene_id === "scene_0002");
  assert.strictEqual(s2?.state, "preparing");
  assert.strictEqual(s2?.job_id, "651911");

  const s3 = statusDoc.scenes.find((s) => s.scene_id === "scene_0003");
  assert.strictEqual(s3?.state, "failed");
  assert.strictEqual(s3?.reason, "vehicle-side/pose/000000.json: missing");

  const s4 = statusDoc.scenes.find((s) => s.scene_id === "scene_0004");
  assert.strictEqual(s4?.state, "stale");
});

test("datasetPrepareSubmit requires a valid preview hash and confirmation", async () => {
  await assert.rejects(
    async () => {
      await datasetPrepareSubmit("profile-1", "", true);
    },
    {
      name: "Error",
      message: /valid preview hash is required/,
    },
  );

  await assert.rejects(
    async () => {
      await datasetPrepareSubmit("profile-1", "hash-123", false);
    },
    {
      name: "Error",
      message: /not confirmed/,
    },
  );

  const submitRes = await datasetPrepareSubmit("profile-1", "hash-123", true);
  assert.strictEqual(submitRes.state, "pending");
  assert.ok(submitRes.job_id.length > 0);
});

test("opening a ready scene completes with contract return shape", async () => {
  const ds = { adapter: "opv2v", rawRoot: "/datasets/opv2v", split: "test", cacheRelative: "coperceive-cache/opv2v/3b1e2f0a9c77/test" };
  const openRes = await datasetOpen("profile-1", "scene_0001", ds);
  assert.strictEqual(openRes.target_type, "remote");
  assert.ok(openRes.origin.length > 0);
  assert.ok(openRes.token.length > 0);
});

test("in Tauri mode, a rejected invoke throws an error and returns no job id (no silent fallback)", async () => {
  // Simulate packaged desktop Tauri environment
  (globalThis as unknown as { window?: { __TAURI_INTERNALS__?: unknown } }).window = {
    __TAURI_INTERNALS__: {},
  };

  _setInvokeForTesting(async (cmd) => {
    throw new Error(`Tauri IPC rejected command '${cmd}': Slurm sbatch error: QOSMaxSubmitJobPerUserLimit`);
  });

  try {
    // datasetPrepareSubmit must reject and never fall back to a random job id
    await assert.rejects(
      async () => {
        await datasetPrepareSubmit("profile-1", "preview-hash-999", true);
      },
      {
        name: "Error",
        message: /Slurm sbatch error: QOSMaxSubmitJobPerUserLimit/,
      },
    );

    // datasetPrepare must reject and never return a client-generated fake script
    await assert.rejects(
      async () => {
        await datasetPrepare("profile-1", {
          adapter: "opv2v",
          rawRoot: "/datasets/opv2v",
          split: "test",
        });
      },
      {
        name: "Error",
        message: /Tauri IPC rejected command 'dataset_prepare'/,
      },
    );

    // datasetStatus must reject and never return stubbed scene entries
    await assert.rejects(
      async () => {
        await datasetStatus("profile-1", {
          adapter: "opv2v",
          rawRoot: "/datasets/opv2v",
          split: "test",
          cacheRelative: "coperceive-cache/opv2v/3b1e2f0a9c77/test",
        });
      },
      {
        name: "Error",
        message: /Tauri IPC rejected command 'dataset_status'/,
      },
    );

    // datasetOpen must reject and never return a mock token
    await assert.rejects(
      async () => {
        await datasetOpen("profile-1", "scene_0001", {
          adapter: "opv2v",
          rawRoot: "/datasets/opv2v",
          split: "test",
          cacheRelative: "coperceive-cache/opv2v/3b1e2f0a9c77/test",
        });
      },
      {
        name: "Error",
        message: /Tauri IPC rejected command 'dataset_open'/,
      },
    );
  } finally {
    _setInvokeForTesting(null);
    delete (globalThis as unknown as { window?: unknown }).window;
  }
});

test("a mock submit error → preview regenerated → confirm unchecked → Submit disabled", async () => {
  const profileId = "profile-mock-submit";
  const params = {
    adapter: "opv2v",
    rawRoot: "/datasets/opv2v",
    split: "test",
    scenes: "all" as const,
  };

  // 1. Initial preview generation
  const initialPreview = await datasetPrepare(profileId, params);
  assert.ok(initialPreview.preview_hash.length > 0);
  assert.ok(initialPreview.script.length > 0);

  // User confirms preview
  let confirmed = true;
  let submitDisabled = !confirmed || !initialPreview;
  assert.strictEqual(submitDisabled, false, "Submit should be enabled once confirmed");

  // 2. Mock submit error (refused submit from backend e.g. stale hash or unconfirmed)
  const submitError = new Error("dataset_prepare_submit refused: stale preview hash; pending preview discarded");

  // Small delay to ensure timestamp in fallback preview_hash differs
  await new Promise((r) => setTimeout(r, 2));

  // 3. Recovery flow runs
  const recovery = await recoverFromRefusedPrepareSubmit(profileId, params, submitError);

  // 4. Assertions:
  // - Error shown in plain words
  assert.strictEqual(
    recovery.error,
    "dataset_prepare_submit refused: stale preview hash; pending preview discarded",
  );
  // - Confirm unchecked
  assert.strictEqual(recovery.confirmed, false);
  confirmed = recovery.confirmed;
  // - Preview regenerated with new script and new preview hash
  assert.ok(recovery.newPreview !== null);
  assert.ok(recovery.newPreview!.script.length > 0);
  assert.notStrictEqual(recovery.newPreview!.preview_hash, initialPreview.preview_hash);
  // - Submit disabled
  submitDisabled = !confirmed || !recovery.newPreview;
  assert.strictEqual(submitDisabled, true, "Submit must be disabled until user confirms new preview");
  assert.strictEqual(recovery.submitDisabled, true);
});

test("in Tauri mode: refused submit regenerates preview and keeps submit disabled until re-confirmed", async () => {
  (globalThis as unknown as { window?: { __TAURI_INTERNALS__?: unknown } }).window = {
    __TAURI_INTERNALS__: {},
  };

  let prepareCalls = 0;
  _setInvokeForTesting(async (cmd) => {
    if (cmd === "dataset_prepare") {
      prepareCalls++;
      return {
        plan_id: `plan-call-${prepareCalls}`,
        job_name: "coperceive-dataset-prepare",
        partition: "ps",
        walltime: "04:00:00",
        cpus_per_task: 1,
        array_tasks: 4,
        throttle: 4,
        estimated_seconds: 120,
        estimate_note: "6816 raw files; the shared filesystem is the limit",
        gres: null,
        cache_root: "/results/cache/opv2v",
        estimated_cache_bytes: 52428800,
        script: `#!/bin/bash\n# regenerated script v${prepareCalls}`,
        preview_hash: `hash-v${prepareCalls}`,
      };
    }
    if (cmd === "dataset_prepare_submit") {
      throw new Error("Tauri IPC: sbatch refused submit for stale hash");
    }
    throw new Error(`Unexpected command: ${cmd}`);
  });

  try {
    const profileId = "profile-tauri-recovery";
    const params = { adapter: "opv2v", rawRoot: "/raw", split: "test", scenes: "all" as const };

    const firstPreview = await datasetPrepare(profileId, params);
    assert.strictEqual(firstPreview.preview_hash, "hash-v1");

    let confirmed = true;
    let submitDisabled = !confirmed || !firstPreview;
    assert.strictEqual(submitDisabled, false);

    let caughtError: unknown = null;
    try {
      await datasetPrepareSubmit(profileId, firstPreview.preview_hash, true);
    } catch (e) {
      caughtError = e;
    }
    assert.ok(caughtError !== null);

    const recovery = await recoverFromRefusedPrepareSubmit(profileId, params, caughtError);
    assert.strictEqual(recovery.error, "Tauri IPC: sbatch refused submit for stale hash");
    assert.strictEqual(recovery.confirmed, false);
    assert.strictEqual(recovery.newPreview?.preview_hash, "hash-v2");
    assert.strictEqual(recovery.newPreview?.script, "#!/bin/bash\n# regenerated script v2");
    assert.strictEqual(recovery.submitDisabled, true);
  } finally {
    _setInvokeForTesting(null);
    delete (globalThis as unknown as { window?: unknown }).window;
  }
});

test("Prepare whole dataset waits for at least one indexed scene", () => {
  const index = (count: number) =>
    ({ scenes: Array.from({ length: count }, (_, i) => ({ scene_id: `s${i}` })) }) as unknown as ClusterIndexDocument;
  assert.equal(canPrepareWholeDataset(null, true), false);
  assert.equal(canPrepareWholeDataset(null, false), false);
  assert.equal(canPrepareWholeDataset(index(0), false), false);
  assert.equal(canPrepareWholeDataset(index(3), true), false);
  assert.equal(canPrepareWholeDataset(index(3), false), true);
});

test("indexing shows elapsed whole seconds", () => {
  assert.equal(indexingLabel(0), "Indexing scenes on the cluster (metadata only)… 0 s");
  assert.equal(indexingLabel(40_900), "Indexing scenes on the cluster (metadata only)… 40 s");
});

test("a backend error splits into its first line and details", () => {
  assert.deepEqual(splitErrorText("\ncould not read 000068.yaml: bad tag\n  line 152\n"), {
    line: "could not read 000068.yaml: bad tag",
    details: "line 152",
  });
  assert.deepEqual(splitErrorText("one line"), { line: "one line", details: "" });
});

test("datasetIndex sends the detected split to the backend", async () => {
  const globals = globalThis as unknown as { window?: { __TAURI_INTERNALS__?: unknown } };
  const previous = globals.window;
  globals.window = { __TAURI_INTERNALS__: {} };
  const calls: Array<{ cmd: string; args: Record<string, unknown> | undefined }> = [];
  _setInvokeForTesting(async <T,>(cmd: string, args?: Record<string, unknown>) => {
    calls.push({ cmd, args });
    return { schema: "coperceive-cluster-index-1", adapter: "opv2v", split: "test" } as T;
  });
  try {
    await datasetIndex("profile-1", "opv2v", "/datasets/opencood/opv2v", "test", "request-1");
    await datasetIndex("profile-1", "griffin", "/datasets/griffin", null, "request-2");
    // Without an id from the caller, one is made: the backend always gets one.
    await datasetIndex("profile-1", "griffin", "/datasets/griffin", null);
  } finally {
    _setInvokeForTesting(null);
    globals.window = previous;
  }
  assert.deepStrictEqual(calls.slice(0, 2), [
    {
      cmd: "dataset_index",
      args: {
        profileId: "profile-1",
        adapter: "opv2v",
        rawRoot: "/datasets/opencood/opv2v",
        split: "test",
        requestId: "request-1",
      },
    },
    {
      cmd: "dataset_index",
      args: { profileId: "profile-1", adapter: "griffin", rawRoot: "/datasets/griffin", split: null, requestId: "request-2" },
    },
  ]);
  const generated = calls[2]?.args?.requestId;
  assert.ok(typeof generated === "string" && generated.length > 0);
});

test("formatIndexHeader titles the view from the index document, not detect", () => {
  assert.strictEqual(formatIndexHeader(null, "opv2v"), "OPV2V");
  assert.strictEqual(formatIndexHeader(null, null), "Dataset");
  const index = {
    schema: "coperceive-cluster-index-1",
    adapter: "opv2v",
    raw_root: "/datasets/opencood/opv2v",
    split: "test",
    params: { split: "test" },
    licence: null,
    fingerprint: { algorithm: "sha1-mtime-size-v1", digest: "abc", entries: 1, truncated: false },
    cache: { relative_path: "coperceive-cache/opv2v/abc/test" },
    scene_count: 16,
    scenes: [],
    errors: [],
    truncated: false,
    elapsed_ms: 1,
  } as ClusterIndexDocument;
  assert.strictEqual(formatIndexHeader(index, "opv2v"), "OPV2V · test · 16 scenes");
  assert.strictEqual(formatIndexHeader({ ...index, split: null, scene_count: 1 }, "x"), "OPV2V · 1 scene");
});

test("wholeDatasetOffer leads with the whole dataset while nothing is prepared", () => {
  const index = {
    schema: "coperceive-cluster-index-1",
    adapter: "opv2v",
    raw_root: "/d/opv2v",
    split: "test",
    params: {},
    licence: null,
    fingerprint: { algorithm: "sha1-mtime-size-v1", digest: "x", entries: 1, truncated: false },
    cache: { relative_path: "coperceive-cache/opv2v/x/test" },
    scene_count: 16,
    estimated_cache_bytes: 21 * 1024 ** 3,
    scenes: [],
    errors: [],
    truncated: false,
    elapsed_ms: 1,
  } as unknown as ClusterIndexDocument;
  const offer = wholeDatasetOffer(index, 0);
  assert.ok(offer && offer.kind === "offer");
  assert.strictEqual(offer.button, "Prepare whole dataset (~21.0 GB, 16 one-CPU tasks)");
  assert.match(offer.detail, /all 16 scenes once/);
  assert.strictEqual(wholeDatasetOffer(index, 3), null);
  const done = wholeDatasetOffer(index, 16);
  assert.ok(done && done.kind === "done");
  assert.match(done.detail, /no further preparation/);
  assert.strictEqual(wholeDatasetOffer(null, 0), null);
});

test("prepareEstimateLine states the time, its basis and that queueing is extra", () => {
  assert.strictEqual(formatEstimate(42), "~42 s");
  assert.strictEqual(formatEstimate(12 * 60 + 10), "~12 min");
  assert.strictEqual(formatEstimate(100 * 60), "~1 h 40 min");
  assert.strictEqual(formatEstimate(0), "under a minute");
  assert.strictEqual(
    prepareEstimateLine({ estimated_seconds: 720, estimate_note: "from the last run's timing on this cluster (3 scenes, 100 ms per raw file)" }),
    "Estimated time once running: ~12 min (from the last run's timing on this cluster (3 scenes, 100 ms per raw file)). Queue time comes on top.",
  );
});


function detect(overrides: Partial<ClusterDetectDocument> = {}): ClusterDetectDocument {
  return {
    schema: "coperceive-cluster-detect-1",
    path: "/datasets/opencood/v2v4real",
    adapter: "v2v4real",
    raw_root: "/datasets/opencood/v2v4real",
    split: "test",
    params: { split: "test" },
    licence: null,
    scene_count: 9,
    status: "ok",
    reason: null,
    ...overrides,
  };
}

test("the sidebar lists every recognised split, and only those", () => {
  const doc = detect({
    splits: [
      { name: "train", scene_count: 9, adapter: "v2v4real" },
      { name: "test", scene_count: 9, adapter: "v2v4real" },
    ],
  });
  assert.deepStrictEqual(datasetSplits(doc).map((split) => split.name), ["train", "test"]);
  assert.deepStrictEqual(
    datasetSplits(detect()).map((split) => [split.name, split.scene_count]),
    [["test", 9]],
  );
  // An older server build has no `splits`: the opened split is still listed.
  assert.deepStrictEqual(datasetSplits(detect({ split: null, adapter: "griffin" })), [
    { name: "all", scene_count: 9, adapter: "griffin" },
  ]);
  assert.strictEqual(splitLabel({ name: "all" }), "all");
  assert.strictEqual(splitLabel({ name: "test" }), "test");
});

test("opening another split reuses detect's adapter and count, with no second check", () => {
  const doc = detect({
    splits: [
      { name: "train", scene_count: 48, adapter: "v2v4real" },
      { name: "test", scene_count: 9, adapter: "v2v4real" },
    ],
  });
  const train = detectForSplit(doc, { name: "train", scene_count: 48, adapter: "v2v4real" });
  assert.strictEqual(train.adapter, "v2v4real");
  assert.strictEqual(train.split, "train");
  assert.deepStrictEqual(train.params, { split: "train" });
  assert.strictEqual(train.scene_count, 48);
  assert.strictEqual(train.status, "ok");
  const all = detectForSplit(detect({ split: null, adapter: "griffin" }), { name: "all", scene_count: 1, adapter: "griffin" });
  assert.strictEqual(all.split, null);
});

test("only an ok detection may open a dataset", () => {
  assert.strictEqual(openableDetectDocument(detect()), true);
  assert.strictEqual(openableDetectDocument(null), false);
  assert.strictEqual(openableDetectDocument(undefined), false);
  assert.strictEqual(openableDetectDocument(detect({ status: "none", adapter: null })), false);
  assert.strictEqual(openableDetectDocument(detect({ status: "error", reason: "nope" })), false);
  assert.strictEqual(openableDetectDocument(detect({ adapter: null })), false);
});

function indexDoc(overrides: Partial<ClusterIndexDocument> = {}): ClusterIndexDocument {
  return {
    schema: "coperceive-cluster-index-1",
    adapter: "v2v4real",
    raw_root: "/datasets/opencood/v2v4real",
    split: "test",
    params: { split: "test" },
    licence: null,
    fingerprint: { algorithm: "sha1-mtime-size-v1", digest: "abc", entries: 1, truncated: false },
    cache: { relative_path: "coperceive-cache/v2v4real/abc/test" },
    scene_count: 0,
    scenes: [],
    errors: [],
    truncated: false,
    elapsed_ms: 1_000,
    ...overrides,
  };
}

test("an empty index says why, never a bare 'no scenes' that contradicts the browser", () => {
  const unreadable = emptyIndexExplanation(
    indexDoc({ errors: ["testoutput_CAV_data_1: no samples found with streams.poses"] }),
    9,
  );
  assert.match(unreadable.title, /9 scenes/);
  assert.deepStrictEqual(unreadable.details, ["testoutput_CAV_data_1: no samples found with streams.poses"]);
  assert.strictEqual(unreadable.retry, true);

  const mismatch = emptyIndexExplanation(indexDoc(), 9);
  assert.match(mismatch.title, /reported 9 scenes/);
  assert.match(mismatch.title, /found none in test/);
  assert.strictEqual(mismatch.retry, true);

  const empty = emptyIndexExplanation(indexDoc(), 0);
  assert.strictEqual(empty.title, "No scenes in this split.");
  assert.deepStrictEqual(empty.details, []);
  assert.strictEqual(empty.retry, false);
});


test("the view indexes detect's raw root and split, not the browsed path", () => {
  // The browser shows a folder that is itself a dataset root.
  const fromRoot = detect();
  assert.deepStrictEqual(clusterIndexRequest(fromRoot), {
    adapter: "v2v4real",
    rawRoot: "/datasets/opencood/v2v4real",
    split: "test",
  });
  // The browser shows the split directory itself: detect returned its parent
  // as the raw root, so index must receive the parent, not the split path.
  const fromSplitDir = detect({ path: "/datasets/opencood/v2v4real/test" });
  assert.deepStrictEqual(clusterIndexRequest(fromSplitDir), {
    adapter: "v2v4real",
    rawRoot: "/datasets/opencood/v2v4real",
    split: "test",
  });
  // No split (Griffin) stays null, and a missing adapter falls back to OPV2V.
  assert.deepStrictEqual(clusterIndexRequest(detect({ adapter: "griffin", split: null, raw_root: "/datasets/griffin" })), {
    adapter: "griffin",
    rawRoot: "/datasets/griffin",
    split: null,
  });
  assert.deepStrictEqual(clusterIndexRequest(detect({ adapter: null, split: null, raw_root: "" })), {
    adapter: "opv2v",
    rawRoot: "/datasets/opencood/v2v4real",
    split: null,
  });
});

test("the browser-test index mock keeps the requested null split, so the cache key matches", async () => {
  const globals = globalThis as unknown as { window?: unknown };
  const previous = globals.window;
  delete globals.window;
  try {
    const griffin = await datasetIndex("profile-1", "griffin", "/datasets/griffin", null);
    assert.strictEqual(griffin.split, null);
    assert.deepStrictEqual(griffin.params, {});
    const opv2v = await datasetIndex("profile-1", "opv2v", "/datasets/opencood/opv2v", "test");
    assert.strictEqual(opv2v.split, "test");
    assert.deepStrictEqual(opv2v.params, { split: "test" });
  } finally {
    globals.window = previous;
  }
});

test("status and open send the index's cache path, never one the app computed", async () => {
  (globalThis as unknown as { window?: { __TAURI_INTERNALS__?: unknown } }).window = {
    __TAURI_INTERNALS__: {},
  };
  const sent: Array<{ cmd: string; args: unknown }> = [];
  _setInvokeForTesting(async (cmd, args) => {
    sent.push({ cmd, args });
    if (cmd === "dataset_status") {
      return { schema: "coperceive-cluster-scene-status-1", scenes: [] } as never;
    }
    return { target_type: "remote", origin: "http://127.0.0.1:1", token: "t" } as never;
  });
  try {
    const params = {
      adapter: "opv2v",
      rawRoot: "/data/opv2v/",
      split: "test",
      cacheRelative: "coperceive-cache/opv2v/3b1e2f0a9c77/test",
    };
    await datasetStatus("profile-1", params);
    await datasetOpen("profile-1", "scene_0001", params);
    assert.deepStrictEqual(
      sent.map(({ cmd, args }) => [cmd, (args as { cacheRelative?: string }).cacheRelative]),
      [
        ["dataset_status", "coperceive-cache/opv2v/3b1e2f0a9c77/test"],
        ["dataset_open", "coperceive-cache/opv2v/3b1e2f0a9c77/test"],
      ],
    );
  } finally {
    _setInvokeForTesting(null);
    delete (globalThis as unknown as { window?: unknown }).window;
  }
});

test("the whole-dataset button asks for the remaining scenes once a status is known", () => {
  // No cache yet (no status): every indexed scene.
  assert.equal(wholeDatasetScenes(0), "all");
  // The cache knows the split: the app resolves the not prepared, failed and stale scenes,
  // minus live claims, so ready scenes are never submitted again.
  assert.equal(wholeDatasetScenes(1), "remaining");
  assert.equal(wholeDatasetScenes(1500), "remaining");
});

// ---------------------------------------------------------------------------
// Cancellable cluster commands: request ids, progress, cancel
// ---------------------------------------------------------------------------

test("request ids are unique", () => {
  const ids = new Set(Array.from({ length: 50 }, () => newRequestId()));
  assert.strictEqual(ids.size, 50);
});

test("request ids fall back to a local id without crypto.randomUUID", (t) => {
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  if (descriptor && !descriptor.configurable) {
    t.skip("this runtime does not let a test replace crypto");
    return;
  }
  Object.defineProperty(globalThis, "crypto", { value: {}, configurable: true, writable: true });
  try {
    const first = newRequestId();
    const second = newRequestId();
    assert.match(first, /^req-/);
    assert.notStrictEqual(first, second);
  } finally {
    if (descriptor) Object.defineProperty(globalThis, "crypto", descriptor);
    else delete (globalThis as { crypto?: unknown }).crypto;
  }
});

function progress(overrides: Partial<ClusterCommandProgress>): ClusterCommandProgress {
  return { requestId: "request-1", kind: "index", event: "started", ...overrides };
}

test("indexing names the phase once progress is followed", () => {
  // Without a progress argument the line stays as it was.
  assert.equal(indexingLabel(12_400), "Indexing scenes on the cluster (metadata only)… 12 s");
  // No event seen yet (start-up, or an older build that never sends one): the
  // neutral line, never a "starting" claim that may be false for the whole run.
  assert.equal(indexingLabel(12_400, null), "Indexing scenes on the cluster (metadata only)… 12 s");
  assert.equal(indexingLabel(20_000, progress({ event: "started" })), "Loading the dataset reader… 20 s");
  assert.equal(indexingLabel(25_000, progress({ event: "loading", elapsed_s: 5 })), "Loading the dataset reader… 25 s");
  assert.equal(indexingLabel(30_000, progress({ event: "listing" })), "Listing scenes… 30 s");
  assert.equal(indexingLabel(31_000, progress({ event: "scenes", total: 9 })), "Reading scenes: 0 of 9 · 31 s");
  assert.equal(
    indexingLabel(40_500, progress({ event: "scene", done: 4, total: 9, scene_id: "scene_0004" })),
    "Reading scenes: 4 of 9 · 40 s",
  );
  assert.equal(indexingLabel(45_000, progress({ event: "checking", entries: 7999 })), "Checking files (7,999) · 45 s");
  assert.equal(
    indexingLabel(45_000, progress({ event: "something-new" })),
    "Indexing scenes on the cluster (metadata only)… 45 s",
  );
});

test("an index rerun without progress for an older cluster build shows the neutral line", () => {
  // The app's own `plain` event: the command runs without progress lines.
  for (const elapsed of [0, 61_000, 95_500]) {
    const seconds = Math.floor(elapsed / 1000);
    assert.equal(
      indexingLabel(elapsed, progress({ event: "plain" })),
      `Indexing scenes on the cluster (metadata only)… ${seconds} s`,
    );
  }
  assert.doesNotMatch(indexingLabel(95_500, progress({ event: "plain" })), /Starting coperceive/);
  assert.doesNotMatch(indexingLabel(95_500, null), /Starting coperceive/);
});

test("progress is taken only for its own request, and never the result line", () => {
  const scene = { requestId: "request-1", kind: "index", event: "scene", done: 4, total: 9 };
  assert.deepStrictEqual(progressForRequest(scene, "request-1"), scene);
  assert.strictEqual(progressForRequest(scene, "request-2"), null);
  assert.strictEqual(progressForRequest({ ...scene, event: "result" }, "request-1"), null);
  assert.strictEqual(progressForRequest(null, "request-1"), null);
  assert.strictEqual(progressForRequest("scene", "request-1"), null);
  assert.strictEqual(progressForRequest({ requestId: "request-1" }, "request-1"), null);
});

test("cancel and version status go through the invoke seam with the backend's argument names", async () => {
  const globals = globalThis as unknown as { window?: { __TAURI_INTERNALS__?: unknown } };
  const previous = globals.window;
  globals.window = { __TAURI_INTERNALS__: {} };
  const calls: Array<{ cmd: string; args: Record<string, unknown> | undefined }> = [];
  _setInvokeForTesting(async <T,>(cmd: string, args?: Record<string, unknown>) => {
    calls.push({ cmd, args });
    return (cmd === "cluster_coperceive_status" ? versionStatus("older") : undefined) as T;
  });
  try {
    await cancelClusterCommand("request-7");
    const status = await clusterCoperceiveStatus("profile-1", true);
    assert.strictEqual(status?.verdict, "older");
  } finally {
    _setInvokeForTesting(null);
    globals.window = previous;
  }
  assert.deepStrictEqual(calls, [
    { cmd: "cancel_cluster_command", args: { requestId: "request-7" } },
    { cmd: "cluster_coperceive_status", args: { profileId: "profile-1", refresh: true } },
  ]);
});

test("dataset_detect carries its request id under the backend's argument name, so it can be cancelled", async () => {
  const globals = globalThis as unknown as { window?: { __TAURI_INTERNALS__?: unknown } };
  const previous = globals.window;
  globals.window = { __TAURI_INTERNALS__: {} };
  const calls: Array<{ cmd: string; args: Record<string, unknown> | undefined }> = [];
  _setInvokeForTesting(async <T,>(cmd: string, args?: Record<string, unknown>) => {
    calls.push({ cmd, args });
    return { schema: "coperceive-cluster-detect-1", status: "none" } as T;
  });
  try {
    await datasetDetect("profile-1", "/data/cv", "request-9");
    await cancelClusterCommand("request-9");
    // Without an id (a caller that never cancels) the argument is left out.
    await datasetDetect("profile-1", "/data/cv");
  } finally {
    _setInvokeForTesting(null);
    globals.window = previous;
  }
  assert.deepStrictEqual(calls, [
    { cmd: "dataset_detect", args: { profileId: "profile-1", path: "/data/cv", requestId: "request-9" } },
    { cmd: "cancel_cluster_command", args: { requestId: "request-9" } },
    { cmd: "dataset_detect", args: { profileId: "profile-1", path: "/data/cv" } },
  ]);
});

test("outside the desktop app there is no version status and nothing to cancel", async () => {
  const globals = globalThis as unknown as { window?: unknown };
  const previous = globals.window;
  delete globals.window;
  try {
    assert.strictEqual(await clusterCoperceiveStatus("profile-1", false), null);
    await cancelClusterCommand("request-1");
  } finally {
    globals.window = previous;
  }
});

test("listenTauri answers to the listen seam", async () => {
  const handlers = new Map<string, (payload: unknown) => void>();
  let stopped = 0;
  _setListenForTesting(async <T,>(event: string, handler: (payload: T) => void) => {
    handlers.set(event, handler as (payload: unknown) => void);
    return () => {
      stopped += 1;
    };
  });
  const seen: unknown[] = [];
  try {
    const stop = await listenTauri<unknown>("cluster-command-progress", (payload) => seen.push(payload));
    handlers.get("cluster-command-progress")?.({ requestId: "request-1", event: "listing" });
    stop();
  } finally {
    _setListenForTesting(null);
  }
  assert.deepStrictEqual(seen, [{ requestId: "request-1", event: "listing" }]);
  assert.strictEqual(stopped, 1);
});

// ---------------------------------------------------------------------------
// Cluster coperceive version: warning, hint
// ---------------------------------------------------------------------------

const UPDATE = "<python> -m pip install --upgrade 'git+<repo-url>@v0.1.3'";

function versionStatus(
  verdict: ClusterVersionStatus["verdict"],
  overrides: Partial<ClusterVersionStatus> = {},
): ClusterVersionStatus {
  const found: Record<ClusterVersionStatus["verdict"], string | null> = {
    same: "0.1.3",
    newer: "0.2.0",
    older: "0.1.1",
    unversioned: "0.0.0",
    unreadable: null,
  };
  const warns = verdict === "older" || verdict === "unversioned" || verdict === "unreadable";
  return {
    verdict,
    found: found[verdict],
    appVersion: "0.1.3",
    install: { kind: "pip_git", location: "<data-root>/env", gitCommit: null, gitRef: null },
    update: UPDATE,
    updateNote: null,
    message: warns ? `The cluster's coperceive is ${found[verdict] ?? "unreadable"}; this app is 0.1.3.` : null,
    ...overrides,
  };
}

test("only an older, unversioned or unreadable cluster copy warns, with its update command", () => {
  assert.strictEqual(versionWarning(versionStatus("same")), null);
  assert.strictEqual(versionWarning(versionStatus("newer")), null);
  assert.strictEqual(versionWarning(null), null);
  assert.strictEqual(versionWarning(undefined), null);
  for (const verdict of ["older", "unversioned", "unreadable"] as const) {
    const warning = versionWarning(versionStatus(verdict));
    assert.ok(warning, `${verdict} warns`);
    assert.strictEqual(warning.command, UPDATE);
    assert.match(warning.message, /this app is 0\.1\.3/);
  }
  assert.match(versionWarning(versionStatus("older"))?.message ?? "", /0\.1\.1/);
});

test("the update command is only what runs; its note is separate and never part of the command", () => {
  const note = "in the environment that provides <cluster-command>";
  const bare = versionWarning(versionStatus("older", { updateNote: note }));
  assert.ok(bare);
  assert.strictEqual(bare.command, UPDATE, "Copy copies only the runnable command");
  assert.strictEqual(bare.note, note);
  assert.doesNotMatch(bare.command, /environment that provides/);
  // A container has no command to run: no Copy, only the note.
  const container = versionWarning(
    versionStatus("older", { update: "", updateNote: "Rebuild the image <image> with coperceive 0.1.3." }),
  );
  assert.ok(container);
  assert.strictEqual(container.command, "");
  assert.strictEqual(container.note, "Rebuild the image <image> with coperceive 0.1.3.");
  // No note (or an app build that does not send one): an empty note.
  assert.strictEqual(versionWarning(versionStatus("older"))?.note, "");
  const withoutNote: Partial<ClusterVersionStatus> = { ...versionStatus("older") };
  delete withoutNote.updateNote;
  assert.strictEqual(versionWarning(withoutNote as ClusterVersionStatus)?.note, "");
});

test("the web's own hint wording carries the update note, also without a command", () => {
  const note = "in the environment that provides <cluster-command>";
  const bare = versionHint(versionStatus("older", { updateNote: note }));
  assert.ok(bare?.includes(`Update it with: ${UPDATE} (${note})`));
  const container = versionHint(
    versionStatus("older", { update: "", updateNote: "Rebuild the image <image> with coperceive 0.1.3." }),
  );
  assert.ok(container?.startsWith(VERSION_HINT_MARKER));
  assert.ok(container?.includes("Rebuild the image <image> with coperceive 0.1.3."));
  assert.doesNotMatch(container ?? "", /Update it with:/, "no empty command is offered");
});

test("a warning without the backend's sentence still says what was found", () => {
  assert.match(versionWarning(versionStatus("older", { message: null }))?.message ?? "", /0\.1\.1, older than this app \(0\.1\.3\)/);
  assert.match(versionWarning(versionStatus("unversioned", { message: null }))?.message ?? "", /no release version \(0\.0\.0\)/);
  assert.match(versionWarning(versionStatus("unreadable", { message: null }))?.message ?? "", /could not be read/);
});

test("the version hint is appended once, only for a warning verdict", () => {
  const error = "scene_0001: no key starts with 'camera'";
  for (const verdict of ["same", "newer"] as const) {
    assert.strictEqual(versionHint(versionStatus(verdict)), null);
    assert.strictEqual(withVersionHint(error, versionStatus(verdict)), error);
  }
  for (const verdict of ["older", "unversioned", "unreadable"] as const) {
    const hinted = withVersionHint(error, versionStatus(verdict));
    assert.ok(hinted.startsWith(`${error}\n\n${VERSION_HINT_MARKER}`), `${verdict} appends the hint paragraph`);
    assert.ok(hinted.includes(UPDATE));
    // Idempotent: a hinted text (from the app or this module) is not hinted again.
    assert.strictEqual(withVersionHint(hinted, versionStatus(verdict)), hinted);
  }
  assert.strictEqual(withVersionHint(error, null), error);
});

test("the version hint is the app's own paragraph when the status carries one", () => {
  // The paragraph Rust appends to errors, sent as the status's `hint`.
  const fromRust = `${VERSION_HINT_MARKER}, which is 0.1.1 (a git checkout in <data-root>/coperceive), older than this app (0.1.3). Update it with: ${UPDATE}`;
  const error = "scene_0001: no key starts with 'camera'";
  const older = versionStatus("older", { hint: fromRust });
  assert.strictEqual(versionHint(older), fromRust, "the web shows Rust's paragraph word for word");
  const hinted = withVersionHint(error, older);
  assert.strictEqual(hinted, `${error}\n\n${fromRust}`);
  assert.strictEqual(withVersionHint(hinted, older), hinted, "still added once");
  assert.deepStrictEqual(splitVersionHint(hinted), { error, hint: fromRust });
  // Per-scene errors of a successful index read the same as an error Rust annotated.
  const explained = emptyIndexExplanation(indexDoc({ errors: [error] }), 9, older);
  assert.deepStrictEqual(explained.details, [error, fromRust]);
  // Same and newer never hint, whatever the status carries.
  for (const verdict of ["same", "newer"] as const) {
    assert.strictEqual(versionHint(versionStatus(verdict, { hint: fromRust })), null);
  }
});

test("a status without a usable hint falls back to the web's own wording", () => {
  for (const hint of [undefined, null, "", "an unrelated paragraph"]) {
    const text = versionHint(versionStatus("older", { hint }));
    assert.ok(text?.startsWith(`${VERSION_HINT_MARKER}, not from the data:`), `hint ${String(hint)} falls back`);
    assert.ok(text?.includes(UPDATE));
  }
});

test("an error splits from its version hint so the hint stays visible", () => {
  const hinted = withVersionHint("could not read scene_0001\nTraceback line", versionStatus("older"));
  const split = splitVersionHint(hinted);
  assert.strictEqual(split.error, "could not read scene_0001\nTraceback line");
  assert.ok(split.hint?.startsWith(VERSION_HINT_MARKER));
  assert.deepStrictEqual(splitVersionHint("plain error"), { error: "plain error", hint: null });
  // The app's own Rust hint uses the same marker.
  const fromApp = `Indexing failed.\n\n${VERSION_HINT_MARKER} 0.1.1 install: update it.`;
  assert.deepStrictEqual(splitVersionHint(fromApp), {
    error: "Indexing failed.",
    hint: `${VERSION_HINT_MARKER} 0.1.1 install: update it.`,
  });
});

test("per-scene errors of a successful index carry the version hint when the copy is older", () => {
  const doc = indexDoc({ errors: ["scene_0001: no key starts with 'camera'"] });
  const older = emptyIndexExplanation(doc, 9, versionStatus("older"));
  assert.strictEqual(older.details.length, 2);
  assert.strictEqual(older.details[0], "scene_0001: no key starts with 'camera'");
  assert.ok(older.details[1]?.startsWith(VERSION_HINT_MARKER));
  for (const verdict of ["same", "newer"] as const) {
    assert.deepStrictEqual(emptyIndexExplanation(doc, 9, versionStatus(verdict)).details, [
      "scene_0001: no key starts with 'camera'",
    ]);
  }
  // No per-scene errors: nothing to explain with the version.
  assert.deepStrictEqual(emptyIndexExplanation(indexDoc(), 0, versionStatus("older")).details, []);
});
