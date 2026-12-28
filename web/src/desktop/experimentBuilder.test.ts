// SPDX-License-Identifier: Apache-2.0
/**
 * The experiment builder's choices as an experiment. The experiment cases of the plan
 * parity fixture (which src-tauri/tests/plan_parity.rs maps with the app's mapping and
 * tests/test_plan_parity.py plans with `coperceive experiment plan`, or, for the case with a
 * repair, with `coperceive model run --slurm`, because `experiment plan` takes none) are
 * rebuilt here from the screen's choices: the screen's experiment, bindings, options, fault
 * text and resources are the case's in every field the mapping reads, so the job the screen
 * submits is a parity case's job. Names and paths are placeholders.
 */
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  BUILTIN_REPAIR,
  confirmationFacts,
  experimentInput,
  faultSummary,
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
    ...overrides,
  };
}

function input(overrides: Partial<BuilderChoices> = {}): ExperimentInput {
  const made = experimentInput(choices(overrides));
  assert.ok(!("error" in made), "error" in made ? made.error : "");
  return made;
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

for (const name of ["experiment_preset_own_request", "experiment_fault_v2"]) {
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
    });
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

test("the repair fields for the parity case with a repair are that case's repair, beside the same experiment", () => {
  const repaired = parity.cases.find((item: any) => item.name === "experiment_fault_repair");
  assert.equal(BUILTIN_REPAIR, parity.builtin_repair.name, "the name the CLI has");
  const rows = repaired.repair.options.map((option: string) => {
    const at = option.indexOf("=");
    return { name: option.slice(0, at), value: option.slice(at + 1) };
  });
  const faulted = { faultText: repaired.perturbation as string };
  const made = input({ ...faulted, repair: { name: ` ${repaired.repair.name} `, options: [...rows, { name: "", value: "" }] } });
  assert.deepEqual(made.repair, repaired.repair);
  // Nothing else of the input changes, and empty fields are no repair.
  const plain = input(faulted);
  assert.deepEqual({ ...made, repair: null }, plain);
  assert.equal(plain.repair, null);
  assert.deepEqual(input({ ...faulted, repair: { name: " ", options: [{ name: "", value: "" }] } }), plain);
});

test("a repair that cannot be passed is refused with what to do", () => {
  const faultText = "latency_ms=100.0,seed=3";
  const options = (...rows: [string, string][]) => rows.map(([name, value]) => ({ name, value }));
  const refusals: [Partial<BuilderChoices>, RegExp][] = [
    [{ faultText, repair: { name: "", options: options(["cell_m", "1"]) } }, /^Enter the repair method the options are for/],
    [{ faultText, repair: { name: "m", options: options(["", "0.5"]) } }, /^Name the repair option with the value 0\.5/],
    [{ faultText, repair: { name: "m", options: options(["a=b", "c"]) } }, /in their own fields\.$/],
    [{ faultText, repair: { name: "m", options: options(["a", "1"], ["b", ""], ["a", "2"]) } }, /^The repair option a is given twice/],
    [{ faultText: null, repair: { name: "m", options: [] } }, /^A repair corrects faulted poses: add a fault spec/],
  ];
  for (const [overrides, expected] of refusals) {
    const made = experimentInput(choices(overrides));
    assert.ok("error" in made, String(expected));
    assert.match(made.error, expected);
  }
});

test("the confirmation says in words what a repair does, and that the run has no capsule", () => {
  const faultText = "latency_ms=100.0,seed=3";
  const plain = confirmationFacts(choices({ faultText }), []).join("\n");
  assert.ok(!/repair/i.test(plain) && plain.includes("the run's capsule records them"), plain);
  const repair = { name: BUILTIN_REPAIR, options: [{ name: "cell_m", value: "0.5" }, { name: "window_m", value: "1" }] };
  const facts = confirmationFacts(choices({ faultText, repair }), []);
  assert.ok(facts.includes("Repair: bev-grid-search corrects the faulted poses before the model sees them, with cell_m=0.5, window_m=1."));
  assert.ok(facts.includes("A repaired run has no capsule: the capsule format has no field for a repair."));
  assert.ok(!facts.join("\n").includes("the run's capsule records them"));
  const bare = confirmationFacts(choices({ faultText, repair: { name: "m", options: [] } }), []);
  assert.ok(bare.includes("Repair: m corrects the faulted poses before the model sees them, with its default options."));
});

test("faults that name agents warn before a job over several scenes", () => {
  const named: string = parity.cases.find((item: any) => item.name === "experiment_fault_v2").perturbation;
  const warned = (overrides: Partial<BuilderChoices>) =>
    confirmationFacts(choices(overrides), []).some((fact) => fact.includes("(-rsu 'a' $HOME `id`)") && fact.includes("refuses the whole job"));
  assert.equal(warned({ faultText: named }), true);
  assert.equal(warned({ faultText: named, sceneIds: ["s1"] }), false);
  assert.equal(warned({ faultText: "latency_ms=100,seed=0" }), false);
  assert.equal(warned({}), false);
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
