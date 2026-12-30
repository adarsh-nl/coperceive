// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert";
import { readFileSync } from "node:fs";
import type { JobWatchStatus } from "./runPlan";
import {
  SAVED_TRAININGS_KEY,
  SAVED_TRAININGS_MAX,
  changeText,
  checkpointNote,
  experimentText,
  formProblems,
  jobStateText,
  newTrainingRunId,
  readExperiment,
  rememberEnded,
  rememberTraining,
  requestFromForm,
  resumeOptions,
  savedTrainings,
  slurmLog,
  trainedModel,
  type CheckpointListing,
  type SavedTraining,
  type TrainingForm,
} from "./trainingRuns";

const FORM: TrainingForm = {
  file: null,
  manifest: "/plugins/faketrain/model.yaml",
  plugin: "faketrain",
  model: "default",
  epochs: " 2 ",
  seed: "",
  changes: "schedule.rate=2.0\n\n schedule.warm_up = true ",
  config: " /configs/train.cfg ",
  train_root: "/data/train",
  validate_root: "/data/validate",
  resume_from: "",
  options: "mode=x y\n\n",
  plugin_python: " ",
  time_limit: " 02:00:00",
  stage_data: true,
  gres: "",
  constraint: "",
};

test("the form becomes the request the app renders, its numbers as typed", () => {
  const request = requestFromForm(FORM, "train-1790000000");
  assert.deepStrictEqual(Object.keys(request).sort(), [
    "config", "constraint", "experiment", "gres", "manifest", "options", "plugin_python", "resume_from",
    "run_id", "stage_data", "time_limit", "train_root", "validate_root",
  ]);
  assert.strictEqual(request.config, "/configs/train.cfg");
  assert.strictEqual(request.time_limit, "02:00:00");
  assert.strictEqual(request.plugin_python, "");
  assert.strictEqual(request.stage_data, true);
  assert.deepStrictEqual(request.options, ["mode=x y"]);
  // 2.0 stays 2.0: JavaScript would write the number as 2, another value for a config.
  assert.ok(request.experiment.includes('"overrides":[{"path":["schedule","rate"],"value":2.0},{"path":["schedule","warm_up"],"value":true}]'));
  assert.deepStrictEqual(formProblems(FORM), []);
});

test("the form's experiment has every block the committed parity cases have", () => {
  const fixture = readFileSync(new URL("../../../tests/fixtures/plan_parity/train_cases.json", import.meta.url), "utf8");
  const cases = JSON.parse(fixture).cases as { name: string; app: { experiment: string } }[];
  const plain = cases.find((item) => item.name === "plain");
  assert.deepStrictEqual(JSON.parse(experimentText({ ...FORM, changes: "" })), JSON.parse(plain?.app.experiment ?? ""));
});

test("a config change is a dotted key and a number, true or false", () => {
  assert.strictEqual(changeText("a.b=1e-05"), '{"path":["a","b"],"value":1e-05}');
  for (const bad of ["a=1", "a.b", "a.b=fast", "a.b=[1]", "a..b=1", "a.b=01", "a.b=NaN", 'a.b=1,"x":2', "a.b=.5"]) {
    assert.strictEqual(changeText(bad), null, bad);
  }
});

test("an unfinished form says what it still needs", () => {
  assert.deepStrictEqual(formProblems({ ...FORM, manifest: "", time_limit: "" }), [
    "Choose a plugin from the cluster's list.",
    "Give the job's time limit: a training has no estimate.",
  ]);
  assert.deepStrictEqual(formProblems({ ...FORM, model: "", epochs: "0", seed: "4294967296", changes: "x=1" }), [
    "Choose a model.",
    "Epochs are a whole number of at least 1, or empty.",
    "The seed is a whole number from 0 to 4294967295, or empty.",
    'The config change "x=1" is not section.key=value with a number, true or false.',
  ]);
});

test("an experiment file is passed on as it is, and read only to show it", () => {
  const resumed = { model: { plugin: "faketrain", key: "default" }, config: { overrides: [{}] }, train: { epochs: 4, seed: null, resume: true } };
  const text = JSON.stringify(resumed, null, 2);
  assert.deepStrictEqual(readExperiment(text), {
    plugin: "faketrain",
    resume: true,
    words: "faketrain default, epochs 4, seed none, config changes 1",
  });
  assert.deepStrictEqual(readExperiment(JSON.stringify({ schema: "coperceive-repro-card", experiment: resumed })), readExperiment(text));
  const form = { ...FORM, file: { name: "e.json", text }, model: "", epochs: "x" };
  assert.strictEqual(requestFromForm(form, "train-1").experiment, text);
  assert.deepStrictEqual(formProblems(form), ["Give the checkpoint this experiment continues from."]);
  assert.match(formProblems({ ...form, manifest: "" })[0], /trains plugin faketrain, which must be on its list/);
  for (const [bad, needle] of [["{", /not JSON/], ["[]", /no experiment/], [JSON.stringify({ model: resumed.model }), /no experiment with a model and a train block/]] as const) {
    const [problem, ...others] = formProblems({ ...form, file: { name: "e.json", text: bad } });
    assert.match(problem, needle);
    assert.deepStrictEqual(others, []);
  }
});

test("each start and each resume gets a run id of its own", () => {
  assert.strictEqual(newTrainingRunId("", 1_790_000_000_999), "train-1790000000");
  assert.strictEqual(newTrainingRunId("train-1790000000", 1_790_000_000_999), "train-1790000001");
});

test("a resume starts with the earlier options, never with the consent to unpickle", () => {
  const request = requestFromForm({ ...FORM, options: "mode=x y\ntrust_checkpoint_pickle=true\nother=trust_checkpoint_pickle=true" }, "train-1");
  assert.deepStrictEqual(resumeOptions(request), ["mode=x y", "other=trust_checkpoint_pickle=true"]);
});

test("the job's own log is the one its script names", () => {
  const plan = { out: "/x", job_name: "train-x-train-1", script_sha256: "", lines: [], script: "#!/bin/bash\n#SBATCH --output=/logs/%x-%j.out\n#SBATCH --error=/logs/%x-%j.err\ntrue\n" };
  assert.strictEqual(slurmLog(plan, "4242"), "/logs/train-x-train-1-4242.err");
  assert.match(slurmLog({ ...plan, script: "true\n" }, "4242"), /its script names after #SBATCH --error=/);
});

test("a failed job says where its logs are, and no checkpoint is said as such", () => {
  const status: JobWatchStatus = {
    job_id: "1", plan_id: "train-1", job_name: "train-x-train-1", state: "failed", queue_reason: null, elapsed: "00:01:00",
    time_left: null, node: null, exit_code: 3,
  };
  const listing: CheckpointListing = { metric: "score", better: "higher", checkpoints: [], best: null, reason: "none yet" };
  const said = (listed: CheckpointListing | null | undefined, state = "failed") =>
    jobStateText({ ...status, state }, listed, "/results/training/train-1", "/logs/x-1.err");
  assert.match(said(listing), /^FAILED · 00:01:00 elapsed, exit code 3\. Its logs on the server are \/results\/training\/train-1\/train\.log \(the training\) and \/logs\/x-1\.err/);
  // Without a run folder there is no train.log: only the job's own log is named.
  assert.match(said(null), /exit code 3\. It ended before the training started\. .* \/logs\/x-1\.err /);
  assert.match(said(undefined, "cancelled"), /^CANCELLED .*exit code 3\. What stopped it is in the job's log on the server, \/logs\/x-1\.err/);
  for (const text of [said(null), said(undefined)]) assert.ok(!text.includes("train.log"), text);
  assert.strictEqual(said(listing, "completed"), "COMPLETED · 00:01:00 elapsed");

  const running = { ...status, state: "running" };
  for (const live of [null, running, { ...status, state: "unknown" }]) {
    assert.strictEqual(checkpointNote(null, live), "No checkpoint yet: the job has not made its run folder.");
    assert.strictEqual(checkpointNote(listing, live), "No checkpoint yet: one is written at the end of an epoch.");
  }
  for (const state of ["failed", "cancelled", "completed"]) {
    assert.strictEqual(checkpointNote(null, { ...status, state }), "No checkpoint: the job made no run folder.");
    assert.strictEqual(checkpointNote(listing, { ...status, state }), "No checkpoint: the job finished no epoch.");
  }
  const one = { epoch: 1, name: "ckpt-1.bin", size_bytes: 1, modified_utc: "", validation: null };
  assert.strictEqual(checkpointNote({ ...listing, checkpoints: [one] }, status), "No checkpoint is called best: none yet.");
  assert.strictEqual(checkpointNote({ ...listing, checkpoints: [one], best: "ckpt-1.bin", reason: "r" }, null), "Best checkpoint: ckpt-1.bin (r).");
});

function entry(profileId: string, runId: string): SavedTraining {
  return {
    profileId, serverName: "Cluster A", request: requestFromForm(FORM, runId), out: "/results/training", jobId: "4242",
    jobName: `train-faketrain-${runId}`, log: `/logs/train-faketrain-${runId}-4242.err`,
  };
}

test("submitted trainings are kept on this computer, newest first, and damaged ones left out", () => {
  const kept = new Map<string, string>();
  const storage = { full: false };
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    value: {
      getItem: (key: string) => kept.get(key) ?? null,
      setItem: (key: string, value: string) => {
        if (storage.full) throw new Error("full");
        kept.set(key, value);
      },
    },
  });
  assert.deepStrictEqual(savedTrainings(), []);
  for (let index = 0; index < SAVED_TRAININGS_MAX + 2; index += 1) rememberTraining(entry("a", `train-${index}`));
  assert.strictEqual(savedTrainings().length, SAVED_TRAININGS_MAX);
  assert.strictEqual(savedTrainings()[0].request.run_id, "train-21");
  rememberTraining(entry("a", "train-20"));
  assert.deepStrictEqual(savedTrainings().slice(0, 2).map((item) => item.request.run_id), ["train-20", "train-21"]);
  assert.strictEqual(savedTrainings().length, SAVED_TRAININGS_MAX);

  storage.full = true;
  const full = rememberTraining(entry("a", "train-99"));
  assert.deepStrictEqual([full.kept, full.saved[0].request.run_id], [false, "train-99"]);

  const good = entry("a", "train-1");
  const damaged: unknown[] = [null, 3, {}, { ...good, jobId: 4 }, { ...good, log: null }, { ...good, request: {} }, { ...good, request: { ...good.request, options: "x" } }];
  // An object in any text of the request would stop the page when it is drawn.
  for (const name of ["config", "train_root", "validate_root", "resume_from", "plugin_python", "gres", "constraint", "time_limit"]) {
    damaged.push({ ...good, request: { ...good.request, [name]: { a: 1 } } });
  }
  kept.set(SAVED_TRAININGS_KEY, JSON.stringify([...damaged, good]));
  assert.deepStrictEqual(savedTrainings(), [good]);
  kept.set(SAVED_TRAININGS_KEY, "{");
  assert.deepStrictEqual(savedTrainings(), []);

  // An ended training is marked, and only that one; a mark of another kind is damage.
  storage.full = false;
  kept.set(SAVED_TRAININGS_KEY, JSON.stringify([{ ...good, jobId: "8" }, good, { ...good, ended: "yes" }]));
  rememberEnded(good);
  assert.deepStrictEqual(savedTrainings(), [{ ...good, jobId: "8" }, { ...good, ended: true }]);
});

test("the model of a training's experiment is what an evaluation of its checkpoint chooses", () => {
  const model = { plugin: "faketrain", key: "default", code: null };
  const experiment = { model, train: { epochs: 1, seed: null, resume: false } };
  const wanted = { plugin: "faketrain", model: "default", ownCode: false };
  assert.deepStrictEqual(trainedModel(JSON.stringify(experiment)), wanted);
  assert.deepStrictEqual(trainedModel(JSON.stringify({ schema: "coperceive-repro-card", experiment })), wanted);
  const own = { ...experiment, model: { ...model, code: { commit: "0" } } };
  assert.strictEqual(trainedModel(JSON.stringify(own))?.ownCode, true);
  assert.strictEqual(trainedModel("{}"), null);
});

test("the page calls the app's commands with the names of their arguments", () => {
  // Tauri passes camelCase arguments to the Rust command's snake_case parameters.
  const rust = readFileSync(new URL("../../../src-tauri/src/main.rs", import.meta.url), "utf8");
  const page = readFileSync(new URL("./trainingRuns.ts", import.meta.url), "utf8");
  const camel = (name: string) => name.replace(/_([a-z])/g, (_, letter: string) => letter.toUpperCase());
  for (const command of [
    "training_command", "training_write", "training_submit", "training_resume_request", "training_checkpoints", "training_status",
    "training_curve", "training_package_command", "training_package_checkpoint",
  ]) {
    const found = new RegExp(`async fn ${command}\\(([^)]*)\\)`).exec(rust);
    assert.ok(found, `${command} is a command of the app`);
    const names = [...found[1].matchAll(/(\w+):\s/g)].map((match) => camel(match[1]));
    assert.ok(page.includes(`("${command}", { ${names.join(", ")} })`), command);
    assert.match(rust, new RegExp(`generate_handler!\\[[^\\]]*\\b${command},`));
  }
});
