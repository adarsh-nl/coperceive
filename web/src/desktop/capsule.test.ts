// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert";
import { capsuleFileName, capsuleSummary } from "./capsule";

const HEX = (digit: string, length = 64) => digit.repeat(length);

/** A synthetic capsule with every block filled, as `repro export --capsule` writes one. */
function fullCapsule(): Record<string, unknown> {
  return {
    schema: "coperceive-repro-card",
    schema_version: 2,
    id: "card-0123456789ab",
    coperceive: { version: "0.2.0", git_commit: HEX("a", 40) },
    dataset: { id: "v2xset", version: "1.0", manifest_sha256: null },
    metrics: { source: "coperceive eval run", authoritative: true },
    predictions_sha256: null,
    experiment: {
      id: "exp-0123456789ab",
      dataset: { id: "v2xset", version: "1.0", manifest_sha256: null, adapter: null },
      split: {
        name: "test",
        scene_count: 2,
        scene_ids: ["scene-a", "scene-b"],
        scene_ids_sha256: HEX("b"),
        listing_sha256: HEX("c"),
      },
      model: {
        plugin: "opencood",
        plugin_version: "0.1.0",
        key: "fusion-net",
        manifest_sha256: HEX("d"),
        code: { forge: "github", owner: "lab-a", name: "fusion-code", commit: HEX("e", 40) },
      },
      checkpoint: { file_name: "net.pth", sha256: HEX("f"), md5: HEX("1", 32), size_bytes: 3 * 1024 ** 2 },
      config: { base_sha256: null, overrides: [] },
      eval: { preset: { id: "preset-a", sha256: HEX("2") }, protocol: "default", config_sha256: HEX("3") },
      fault: { kind: "pose", seed: 7 },
      seeds: { fault: 7, model: null },
    },
    run: {
      run_id: "plan-1-ab",
      status: "complete",
      scheduler: { kind: "slurm", job_id: "4242", array_task_id: null },
      hardware: { gpu: "one test GPU" },
      code: { coperceive_commit: null, plugin_commit: HEX("4", 40) },
      counts: { scenes: 2, frames_run: 20, cache_hits: 0, boxes_written: 99 },
      outputs: { boxes: [{ scene_id: "scene-a", sha256: HEX("5"), rows: 50 }, { scene_id: "scene-b", sha256: HEX("6"), rows: 49 }] },
    },
    job: { renderer: { name: "cli", coperceive_commit: HEX("7", 40) }, script_sha256: HEX("8") },
    results: {
      summary: {
        source: "coperceive eval run",
        criterion: "iou_bev",
        run_status: "complete",
        scenes_evaluated: 2,
        rows: [
          { agent_id: "ego", source: "fused", scores: [{ threshold: 0.5, map_all: 0.9, map_model: 0.9, classes: [] }] },
          {
            agent_id: null,
            source: null,
            scores: [
              { threshold: 0.5, map_all: 0.61234, map_model: 0.6, classes: [] },
              { threshold: 0.7, map_all: null, map_model: null, classes: [] },
            ],
          },
        ],
      },
    },
    unknown: ["experiment.dataset.adapter", "run.code.coperceive_commit", "dataset.manifest_sha256"],
  };
}

function lines(summary: ReturnType<typeof capsuleSummary>, title: string): string[] {
  return summary.sections.find((section) => section.title === title)?.lines ?? [];
}

test("a full capsule says what ran, on what data, which code, its fingerprints and scores", () => {
  const summary = capsuleSummary(fullCapsule());
  assert.strictEqual(summary.version, 2);
  assert.deepStrictEqual(
    summary.sections.map((section) => section.title),
    ["What ran", "On what data", "Which code", "Fingerprints", "Results"],
  );
  assert.deepStrictEqual(lines(summary, "What ran"), [
    "Model fusion-net of the opencood plugin, version 0.1.0.",
    "Checkpoint net.pth, 3.0 MiB.",
    "With injected faults, seed 7.",
    "The run is complete: 2 scenes, 20 frames run.",
    "Slurm job 4242 on one test GPU.",
  ]);
  assert.deepStrictEqual(lines(summary, "On what data"), [
    "Dataset v2xset 1.0.",
    "Split test, 2 scenes.",
    "Scored with the evaluation preset preset-a.",
  ]);
  assert.deepStrictEqual(lines(summary, "Which code"), [
    `Written by coperceive 0.2.0 at commit ${HEX("a", 12)}.`,
    `The plugin reported commit ${HEX("4", 12)}.`,
    `Model code lab-a/fusion-code on github, commit ${HEX("e", 12)}.`,
    `The job script was written by the command line at commit ${HEX("7", 12)}.`,
  ]);
  assert.deepStrictEqual(lines(summary, "Fingerprints"), [
    `Checkpoint sha256 ${HEX("f", 12)}.`,
    "2 box files fingerprinted, one for each scene with detections.",
    `Staged scene files sha256 ${HEX("c", 12)}.`,
    `Job script sha256 ${HEX("8", 12)}.`,
  ]);
  // The pooled row (no agent, no source), not the first row; a null AP says so.
  assert.deepStrictEqual(lines(summary, "Results"), [
    "2 scenes scored by coperceive (complete).",
    "Mean AP over all classes and outputs: 0.612 at BEV IoU 0.5, no value at BEV IoU 0.7.",
  ]);
  assert.match(summary.rerun, /records the planned job/);
  assert.deepStrictEqual(summary.unknown, [
    "Which dataset adapter read the scenes is not recorded by a run.",
    "The coperceive commit the job ran with is not recorded.",
    "The dataset manifest hash was not recorded.",
  ]);
});

test("a capsule of a repaired run names the repair, its version and its options after the faults", () => {
  const capsule = fullCapsule();
  const job = capsule.job as Record<string, unknown>;
  const options = [{ name: "cell_m", value: "0.4" }, { name: "window_m", value: "<b>2</b>" }];
  job.repair = { name: "bev-grid-search", version: "1", options, given: [] };
  assert.deepStrictEqual(lines(capsuleSummary(capsule), "What ran").slice(2, 4), [
    "With injected faults, seed 7.",
    "The faulted poses went through the repair bev-grid-search, version 1, before the model, with cell_m=0.4, window_m=<b>2</b>.",
  ]);
  job.repair = { name: "m", version: "0", options: [], given: [] };
  assert.ok(
    lines(capsuleSummary(capsule), "What ran").includes(
      "The faulted poses went through the repair m, version 0, before the model.",
    ),
  );
});

test("a run that records its coperceive commit says it, and whether that code had changes", () => {
  const capsule = fullCapsule();
  const run = capsule.run as Record<string, unknown>;
  capsule.unknown = ["run.code.coperceive_changed"];
  const code = { coperceive_commit: HEX("9", 40), plugin_commit: HEX("4", 40) };
  const said = `The run used coperceive at commit ${HEX("9", 12)}`;
  for (const [changed, line] of [
    [undefined, `${said}.`],
    [false, `${said}.`],
    [true, `${said}, with changes that are not in that commit.`],
  ] as const) {
    run.code = changed === undefined ? code : { ...code, coperceive_changed: changed };
    assert.strictEqual(lines(capsuleSummary(capsule), "Which code")[1], line);
  }
  assert.deepStrictEqual(capsuleSummary(capsule).unknown, [
    "Whether the coperceive code of the run had changes that are not in its commit is not recorded.",
  ]);
});

test("the commit of a job the app wrote is the cluster's, never the app's", () => {
  for (const [commit, said] of [
    [HEX("7", 40), `The cluster's coperceive was at commit ${HEX("7", 12)} when the run was planned.`],
    [null, "The commit of the cluster's coperceive was not recorded."],
  ]) {
    const capsule = fullCapsule();
    capsule.job = { renderer: { name: "app", coperceive_commit: commit }, script_sha256: HEX("8") };
    const code = lines(capsuleSummary(capsule), "Which code");
    assert.deepStrictEqual(code.slice(-2), ["The job script was written by the desktop app.", said]);
  }
});

test("a capsule of an app run without a job says it cannot run again and lists what is unknown", () => {
  const capsule = fullCapsule();
  const experiment = capsule.experiment as Record<string, unknown>;
  capsule.job = null;
  capsule.results = { summary: null };
  capsule.metrics = null;
  experiment.fault = null;
  experiment.eval = { preset: null, protocol: "legacy", config_sha256: null };
  experiment.checkpoint = { file_name: null, sha256: null, md5: null, size_bytes: null };
  experiment.split = { name: null, scene_count: 3, scene_ids: null, scene_ids_sha256: null, listing_sha256: null };
  const run = capsule.run as Record<string, unknown>;
  run.scheduler = { kind: "local", job_id: null, array_task_id: null };
  run.hardware = { gpu: null };
  run.code = { coperceive_commit: null, plugin_commit: null };
  run.outputs = { boxes: [] };
  capsule.unknown = [
    "experiment.split.listing_sha256",
    "job",
    "resources.gpus",
    "checkpoint.sha256",
    "a.new.field",
    "a.new.field",
  ];
  const summary = capsuleSummary(capsule);
  assert.match(summary.rerun, /cannot run it again \(a run an earlier version of the desktop app submitted has no job spec\)\.$/);
  assert.ok(lines(summary, "What ran").includes("The checkpoint file name was not recorded."));
  assert.ok(lines(summary, "What ran").includes("No faults were injected."));
  assert.ok(lines(summary, "What ran").includes("Run without a scheduler job id."));
  assert.ok(lines(summary, "On what data").includes("The split name was not recorded; 3 scenes are listed."));
  assert.ok(lines(summary, "On what data").includes("Scored with the legacy protocol and no named preset."));
  assert.ok(lines(summary, "Which code").includes("The plugin did not report a commit."));
  assert.deepStrictEqual(lines(summary, "Fingerprints"), ["No box files were fingerprinted."]);
  assert.deepStrictEqual(lines(summary, "Results"), [
    "coperceive has not scored this run, so the capsule has no score.",
  ]);
  assert.deepStrictEqual(summary.unknown, [
    "The list of scene files the job staged was not recorded, so the scenes are known by name only.",
    "The job the run was submitted with was not recorded.",
    "The requested GPUs were not recorded.",
    "The checkpoint hash was not recorded.",
    "a.new.field was not recorded.",
  ]);
});

test("a capsule of a task of a job array says which task it was and that a rerun is one job", () => {
  const capsule = fullCapsule();
  const job = capsule.job as Record<string, unknown>;
  const run = capsule.run as Record<string, unknown>;
  run.scheduler = { kind: "slurm", job_id: "4245", array_task_id: 3 };
  job.script_sha256 = null;
  job.array = { kind: "grid", run_id: "grid-1", task_index: 3, tasks: 4, job_id: "4242", script_sha256: HEX("9") };
  let summary = capsuleSummary(capsule);
  assert.ok(
    lines(summary, "What ran").includes("It was task 3 of the 4 tasks, counted from 0, of the job array 4242 of the grid grid-1."),
  );
  assert.ok(lines(summary, "Fingerprints").includes("Job array script sha256 999999999999."));
  assert.match(summary.rerun, /as a single job/);
  assert.match(summary.rerun, /its other tasks are not run/);
  // Exported without its job: the run still says that it was a task.
  capsule.job = null;
  summary = capsuleSummary(capsule);
  assert.ok(lines(summary, "What ran").includes("It was task 3 of a job array, counted from 0."));
  // A run with a job of its own says nothing about arrays.
  assert.ok(!lines(capsuleSummary(fullCapsule()), "What ran").some((line) => line.includes("array")));
});

test("a capsule with missing blocks still gives a summary instead of failing", () => {
  const summary = capsuleSummary({ schema: "coperceive-repro-card", schema_version: 2 });
  assert.strictEqual(summary.version, 2);
  assert.ok(lines(summary, "What ran").includes("The model was not recorded."));
  assert.ok(lines(summary, "On what data").includes("The split was not recorded."));
  assert.deepStrictEqual(summary.unknown, []);
});

test("a version 1 card keeps the repro card's preview lines", () => {
  const summary = capsuleSummary({
    schema: "coperceive-repro-card",
    schema_version: 1,
    pipeline: { name: "synthetic" },
    metrics: null,
    unknown: ["metrics", "checkpoint.sha256"],
  });
  assert.strictEqual(summary.version, 1);
  assert.strictEqual(summary.sections.length, 1);
  assert.ok(summary.sections[0]?.lines.includes("Pipeline synthetic."));
  assert.match(summary.rerun, /no job to run again/);
  assert.ok(summary.unknown.includes("The checkpoint hash was not recorded."));
  assert.ok(summary.unknown.some((line) => line.includes("has not scored")));
});

test("Save offers the capsule's id as its file name, and a version 1 card its old name", () => {
  assert.strictEqual(capsuleFileName(fullCapsule(), "plan-1-ab"), "capsule-card-0123456789ab.json");
  assert.strictEqual(
    capsuleFileName({ schema_version: 1, id: "card-aaaaaaaaaaaa" }, "plan-1-ab"),
    "repro-card-aaaaaaaaaaaa.json",
  );
  assert.strictEqual(capsuleFileName({ schema_version: 1 }, "plan-1-ab"), "repro-plan-1-ab.json");
});
