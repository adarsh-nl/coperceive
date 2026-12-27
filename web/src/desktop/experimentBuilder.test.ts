// SPDX-License-Identifier: Apache-2.0
/**
 * The experiment builder's choices as an experiment. The experiment cases of the plan
 * parity fixture (which src-tauri/tests/plan_parity.rs maps with the app's mapping and
 * tests/test_plan_parity.py plans with `coperceive experiment plan`) are rebuilt here from
 * the screen's choices: the screen's experiment, bindings, options, fault text and resources
 * are the case's in every field the mapping reads, so the job the screen submits is a
 * parity case's job. Names and paths are placeholders.
 */
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { jsonText, JsonNumber, readJson, type OverrideRow } from "./overridesText.ts";
import {
  confirmationFacts,
  experimentInput,
  faultSummary,
  needsOverridesCheck,
  overridesCheckKey,
  readFaultText,
  type BuilderChoices,
  type ExperimentInput,
} from "./experimentBuilder.ts";
import { zooModelGroups, type ZooModelChoice } from "./experimentChoices.ts";
import type { BuiltinPlugin, EvalPresetChoice, PipelineEntry } from "./runPlan.ts";

const fixtures = new URL("../../../tests/fixtures/plan_parity/", import.meta.url);
const listing = JSON.parse(readFileSync(new URL("model_list_no_raw.json", fixtures), "utf8")) as {
  plugins: BuiltinPlugin[];
};
const parity = JSON.parse(readFileSync(new URL("cases.json", fixtures), "utf8")) as any;

const pipeline: PipelineEntry = {
  id: "opencood",
  name: "opencood",
  description: "",
  source: "builtin",
  spec: {} as PipelineEntry["spec"],
  registration_path: null,
  plugin_manifest: listing.plugins[0].manifest,
  builtin: listing.plugins[0],
};

function modelOf(key: string): ZooModelChoice {
  const found = zooModelGroups([pipeline])
    .flatMap((group) => group.models)
    .find((model) => model.key === key);
  assert.ok(found, key);
  return found;
}

function presetOf(id: string): EvalPresetChoice {
  const listed = parity.eval_presets.find((preset: any) => preset.id === id);
  return {
    id: listed.id,
    title: listed.id,
    summary: "",
    sha256: listed.sha256,
    approximates: null,
    ranking_scope: "per_frame",
    gt_scope: "connected_union",
    config_sha256: listed.config_sha256,
  };
}

function choices(overrides: Partial<BuilderChoices> = {}): BuilderChoices {
  return {
    adapter: "v2xset",
    split: "test",
    sceneFolder: "/home/tester/results/coperceive-cache/v2xset/0123456789ab/test",
    sceneIds: ["s1", "s2"],
    rawRoot: "/data/v2xset",
    model: modelOf("cobevt-lidar-v2xset"),
    checkpoint: "/data/checkpoints/cobevt.zip",
    trustCheckpointPickle: false,
    pluginPython: "",
    preset: null,
    faultText: null,
    gres: "",
    constraint: "",
    overrides: [],
    ...overrides,
  };
}

function input(overrides: Partial<BuilderChoices> = {}): ExperimentInput {
  const made = experimentInput(choices(overrides));
  assert.ok(!("error" in made), "error" in made ? made.error : "");
  return made;
}

/** The form's rows for a case's `config_overrides` text (numbers, text and lists). */
function rowsOf(text: string): OverrideRow[] {
  return (readJson(text) as unknown as { path: string[]; value: string | JsonNumber | JsonNumber[] }[]).map(
    ({ path, value }) => {
      if (typeof value === "string") return { path, kind: "text", text: value };
      return { path, kind: value instanceof JsonNumber ? "number" : "list", text: jsonText(value) };
    },
  );
}

/** Equal as the app's mapping compares a fault object with its text: null fields left out. */
function withoutNulls(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(withoutNulls);
  if (value && typeof value === "object") {
    return Object.fromEntries(
      Object.entries(value)
        .filter(([, item]) => item !== null)
        .map(([key, item]) => [key, withoutNulls(item)]),
    );
  }
  return value;
}

for (const name of ["experiment_preset_own_request", "experiment_fault_v2", "experiment_config_overrides"]) {
  test(`the screen's choices for the parity case ${name} are that case's experiment`, () => {
    const parityCase = parity.cases.find((item: any) => item.name === name);
    const wanted = parityCase.experiment;
    const extras: string[] = parityCase.extras ?? [];
    const made = input({
      sceneFolder: `${parityCase.root}/scenes`,
      sceneIds: wanted.split.scene_ids,
      split: wanted.split.name,
      model: modelOf(wanted.model.key),
      checkpoint: parityCase.checkpoint,
      trustCheckpointPickle: extras.includes("trust_checkpoint_pickle=true"),
      preset: wanted.eval.preset ? presetOf(wanted.eval.preset.id) : null,
      faultText: parityCase.perturbation ?? null,
      gres: parityCase.slurm.gres,
      constraint: parityCase.slurm.constraint,
      overrides: parityCase.config_overrides ? rowsOf(parityCase.config_overrides) : [],
    });
    // The one text of the overrides, byte for byte the CLI's (1.0 and 1e-05 included).
    assert.equal(made.config_overrides, parityCase.config_overrides ?? null);
    const experiment = made.experiment as Record<string, Record<string, unknown>>;
    // The fields the mapping (src-tauri/src/experiment_plan.rs) turns into the plan request.
    // The written experiment must be one the command line reads: every key of the format's
    // dataset block is there (the parity cases hold them all, as null when unknown).
    assert.deepEqual(Object.keys(experiment.dataset).sort(), Object.keys(wanted.dataset).sort());
    assert.equal(experiment.dataset.id, null);
    assert.equal(experiment.dataset.version, null);
    assert.deepEqual(experiment.split.scene_ids, wanted.split.scene_ids);
    assert.equal(experiment.split.scene_count, wanted.split.scene_count);
    assert.deepEqual(experiment.model, wanted.model);
    assert.equal(experiment.checkpoint.file_name, wanted.checkpoint.file_name);
    assert.deepEqual(experiment.config, wanted.config);
    assert.deepEqual(experiment.eval.preset, wanted.eval.preset);
    assert.equal(experiment.eval.protocol, wanted.eval.protocol);
    assert.deepEqual(withoutNulls(experiment.fault), withoutNulls(wanted.fault));
    assert.deepEqual(experiment.seeds, wanted.seeds);
    // The bindings and flags plan_parity.rs passes with the case.
    assert.deepEqual(made.bindings, {
      scenes: `${parityCase.root}/scenes`,
      "option-checkpoint": parityCase.checkpoint,
    });
    assert.deepEqual(made.options, extras);
    assert.equal(made.perturbation, parityCase.perturbation ?? null);
    assert.deepEqual([made.gres, made.constraint], [parityCase.slurm.gres, parityCase.slurm.constraint]);
    // What the screen does not know stays unstated (a note of the mapping, never a guess).
    assert.equal(experiment.checkpoint.size_bytes, null);
    assert.equal(experiment.eval.config_sha256, null);
  });
}

test("the fault text is passed unchanged; the fault object and seed are read from it", () => {
  const text: string = parity.cases.find((item: any) => item.name === "experiment_fault_v2").perturbation;
  const read = readFaultText(text);
  assert.ok(!("error" in read));
  assert.deepEqual(read.agents, ["-rsu 'a' $HOME `id`"]);
  assert.equal(read.seed, 7);
  // What each agent's fault is, in the words the viewer uses for a run's faults.
  assert.equal(faultSummary(read), "Faults for one agent: seed=7; agent -rsu 'a' $HOME `id`: pose offset (x 0.5 m, yaw 10°).");
  // Pasted with a line end: the same text goes to the job, without it.
  assert.equal(input({ faultText: `${text}\n` }).perturbation, text);

  const v1 = readFaultText("latency_ms=100.0,packet_loss=0.2,seed=3");
  assert.ok(!("error" in v1));
  assert.deepEqual(v1.fault, { latency_ms: 100, packet_loss: 0.2, seed: 3 });
  assert.equal(faultSummary(v1), "Faults for every agent except the ego: latency_ms 100, packet_loss 0.2; seed 3.");
  assert.deepEqual(input({ faultText: "latency_ms=100.0,seed=3" }).experiment.seeds, { fault: 3, model: null });
});

test("a text coperceive did not write is refused with what to do", () => {
  for (const text of [
    '{"agents": {}}',
    '{"format":"coperceive-fault-spec","format_version":2,"seed":1}',
    "[1,2]",
    "{not json",
    "latency_ms=100",
    "latency_ms=1;rm -rf",
    "agents=x,seed=1",
    "seed=1=2",
  ]) {
    const read = readFaultText(text);
    assert.ok("error" in read, text);
    assert.match(read.error, /^This is not a fault spec text coperceive wrote\. Copy the job\.perturbation value/);
    const made = experimentInput(choices({ faultText: text }));
    assert.ok("error" in made, text);
  }
});

test("missing choices are refused, each with what to do", () => {
  const none = experimentInput(choices({ sceneIds: [] }));
  assert.deepEqual(none, { error: "Choose at least one prepared scene for the experiment." });
  const blank = experimentInput(choices({ checkpoint: "  " }));
  assert.ok("error" in blank && blank.error.startsWith("Enter the checkpoint file on the cluster"));
  const relative = experimentInput(choices({ checkpoint: "checkpoints/cobevt.zip" }));
  assert.ok("error" in relative && relative.error.includes("full path"));
  const python = experimentInput(choices({ pluginPython: "python3" }));
  assert.ok("error" in python && python.error.includes("full path"));
  // Faults asked for but no text: refused, never planned as a run without faults.
  for (const faultText of ["", " \n"]) {
    assert.deepEqual(experimentInput(choices({ faultText })), {
      error: "Paste the fault spec text, or untick Inject the faults of a recorded fault spec.",
    });
  }
});

test("bindings, options and resources follow the model and the choices", () => {
  const plain = input();
  assert.deepEqual(plain.bindings, {
    scenes: "/home/tester/results/coperceive-cache/v2xset/0123456789ab/test",
    "option-checkpoint": "/data/checkpoints/cobevt.zip",
  });
  assert.deepEqual([plain.options, plain.gres, plain.constraint, plain.perturbation], [[], null, null, null]);
  const experiment = plain.experiment as Record<string, Record<string, unknown>>;
  assert.deepEqual(experiment.eval, { preset: null, protocol: null, config_sha256: null });
  assert.deepEqual(experiment.dataset, { id: null, version: null, manifest_sha256: null, adapter: "v2xset" });

  const full = input({
    trustCheckpointPickle: true,
    pluginPython: " /opt/env with space/bin/python ",
    gres: " gpu:typea:1 ",
    constraint: "feata|featb",
    preset: presetOf("coperceive-default-v1"),
  });
  assert.deepEqual(full.options, ["trust_checkpoint_pickle=true"]);
  assert.equal(full.bindings.plugin_python, "/opt/env with space/bin/python");
  assert.deepEqual([full.gres, full.constraint], ["gpu:typea:1", "feata|featb"]);
  assert.equal((full.experiment.eval as Record<string, unknown>).protocol, "default");

  // A model that reads raw files gets the dataset's raw root bound; one without the pickle
  // option never gets it, whatever the box says.
  const raw = structuredClone(listing.plugins[0]);
  raw.models["cobevt-lidar-v2xset"].raw_inputs = true;
  raw.models["cobevt-lidar-v2xset"].options = ["checkpoint"];
  const rawModel = zooModelGroups([{ ...pipeline, builtin: raw }], "v2xset")[0].models[0];
  const withRaw = input({ model: rawModel, trustCheckpointPickle: true });
  assert.equal(withRaw.bindings.raw, "/data/v2xset");
  assert.deepEqual(withRaw.options, []);
});

test("config overrides become one text; a wrong row is refused and a change needs a new check", () => {
  const row = { path: ["post", "score"], kind: "number", text: "1.0" } as const;
  const rows = [{ ...row, path: [...row.path] }];
  const made = input({ overrides: rows });
  assert.equal(made.config_overrides, '[{"path":["post","score"],"value":1.0}]');
  assert.deepEqual(made.experiment.config, {
    base_sha256: null,
    overrides: [{ path: ["post", "score"], value: 1 }],
  });
  assert.equal(input().config_overrides, null);
  const wrong = experimentInput(choices({ overrides: [...rows, { ...rows[0], text: "0,5", path: ["b"] }] }));
  assert.ok("error" in wrong && /^Correct the config overrides first\. Override 2: Write a number/.test(wrong.error));

  assert.equal(needsOverridesCheck(choices()), false);
  assert.equal(needsOverridesCheck(choices({ overrides: rows })), true);

  const key = (change: Partial<BuilderChoices> = {}, server = "server-1", manifest = "/opt/model.yaml") =>
    overridesCheckKey(server, manifest, input({ overrides: rows, ...change }));
  assert.equal(key(), key({ sceneIds: ["s1"], gres: "gpu:typea:1", preset: presetOf("coperceive-default-v1") }));
  const stale = [
    key({ overrides: [{ ...rows[0], text: "1" }] }),
    key({ checkpoint: "/data/checkpoints/other.zip" }),
    key({ trustCheckpointPickle: true }),
    key({ pluginPython: "/opt/env/bin/python" }),
    key({}, "server-2"),
    key({}, "server-1", "/opt/other/model.yaml"),
  ];
  assert.equal(new Set([key(), ...stale]).size, 7, "each change is another check");
});

test("the confirmation states the checked diff and the last line of the command line", () => {
  const vectors = JSON.parse(
    readFileSync(new URL("../../../tests/fixtures/config_overrides/vectors.json", import.meta.url), "utf8"),
  ) as { diff: { answer: string; lines: string[] }[] };
  const { answer, lines } = vectors.diff[0];
  const facts = confirmationFacts(choices(), ["n"], { answer, base_sha256: null });
  assert.deepEqual(facts.slice(-lines.length - 1), [...lines.map((line) => line.trim()), "Note: n."]);
});

test("the confirmation lists the model, the scenes, the trust setting, the faults and every note", () => {
  const facts = confirmationFacts(choices({ trustCheckpointPickle: true }), ["model.code is not checked"]);
  assert.deepEqual(facts, [
    "Model: CoBEVT LiDAR (V2XSet) (opencood cobevt-lidar-v2xset).",
    "Checkpoint: cobevt.zip. Its size and hashes are not checked before the run; the run's capsule records them.",
    "Scenes: 2 prepared scenes of v2xset test.",
    "Evaluation preset: none (scored under the AP protocol alone); default AP protocol.",
    "The checkpoint is loaded with trust_checkpoint_pickle=true: its pickled objects run as code. Only for a checkpoint you trust.",
    "No faults are injected.",
    "Note: model.code is not checked.",
  ]);
  const off = confirmationFacts(choices(), []);
  assert.equal(off[4], "The checkpoint is loaded without trust_checkpoint_pickle: pickled objects are refused.");
});
