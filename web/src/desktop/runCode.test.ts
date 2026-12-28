// SPDX-License-Identifier: Apache-2.0
/**
 * A run of a registered model codebase: the choice a request carries, the experiment's
 * `model.code`, and the confirmation's facts, which come with the job script. Names and paths
 * are made up.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { confirmationFacts, type BuilderChoices } from "./experimentBuilder.ts";
import type { OwnModel } from "./ownModelData.ts";
import { codeChoice, experimentCode, isChosen, runCodeFacts, takesOwnCode } from "./runCode.ts";
import type { CodeFacts } from "./runPlan.ts";

const COMMIT = "0123456789abcdef0123456789abcdef01234567";
const FOLDER = `/data/lab/runs/coperceive-models/github.com/example-lab/example-model/${COMMIT}`;
const URL_ = "https://github.com/example-lab/example-model.git";

/** What the shell returns with a job script that runs a clone folder. */
function rendered(changes: Partial<CodeFacts> = {}): CodeFacts {
  return {
    url: URL_,
    commit: COMMIT,
    package: "example_pkg",
    folder: FOLDER,
    build: false,
    interpreter: "manifest",
    plugin_python: "",
    allow_partial_weights: false,
    trust_checkpoint_pickle: false,
    ...changes,
  };
}

test("a model takes registered code only when it declares all three options", () => {
  assert.equal(takesOwnCode(["checkpoint", "code_dir", "code_package", "code_build"]), true);
  assert.equal(takesOwnCode(["checkpoint", "code_dir"]), false);
  assert.equal(takesOwnCode(undefined), false);
  const source = readFileSync(new URL("../../../src-tauri/src/model_code_plan.rs", import.meta.url), "utf8");
  assert.ok(source.includes('const OPTIONS: [&str; 3] = ["code_dir", "code_package", "code_build"];'), "the shell's rule");
});

test("a listed codebase becomes the request's choice and the experiment's model.code", () => {
  const model = { url: URL_, commit: COMMIT, package: "example_pkg", python: null } as OwnModel;
  const choice = codeChoice(model, true);
  assert.deepEqual(choice, { url: URL_, commit: COMMIT, package: "example_pkg", build: true });
  assert.equal(codeChoice({ ...model, python: "/opt/a/python" }, false).python, "/opt/a/python");
  assert.equal(isChosen(choice, model), true);
  assert.equal(isChosen(choice, { ...model, commit: "f".repeat(40) }), false);
  assert.equal(isChosen(null, model), false);
  const code = { forge: "github", owner: "example-lab", name: "example-model", commit: COMMIT, package: "example_pkg" };
  assert.deepEqual(experimentCode(choice), code);
  assert.deepEqual(experimentCode({ ...choice, url: URL_.replace(/\.git$/, "") }), code);
});

test("the facts say what the script runs, with both trust settings in words", () => {
  assert.deepEqual(runCodeFacts(rendered()), [
    `Model code: ${URL_} at commit ${COMMIT}. The job runs this repository's code under your account.`,
    "Package: example_pkg.",
    "Interpreter: the plugin manifest's own; none is taken from the clone's record.",
    "Compiled modules: not used; only the files of the clone are imported.",
    "Weights: strict; a checkpoint whose weights do not all fit the model stops the run.",
    "Pickle: not allowed; a checkpoint that could run code while it is loaded is refused.",
  ]);
  const built = runCodeFacts(
    rendered({
      build: true,
      interpreter: "recorded",
      plugin_python: "/opt/a/python",
      allow_partial_weights: true,
      trust_checkpoint_pickle: true,
    }),
  );
  assert.equal(built[2], "Interpreter: /opt/a/python, recorded with the clone.");
  assert.equal(built[3], `Compiled modules: used, from the build folder ${FOLDER}.build.`);
  assert.match(built[4], /^Weights: not strict \(allow_partial_weights=true\)/);
  assert.match(built[5], /^Pickle: allowed .* can run code stored in it\. Only for a checkpoint you trust\.$/);
  assert.equal(
    runCodeFacts(rendered({ interpreter: "given", plugin_python: "/opt/b/python" }))[2],
    "Interpreter: /opt/b/python, given for this run.",
  );
  assert.equal(runCodeFacts(rendered({ package: "" }))[1], "Package: the model manifest's default.");
  assert.deepEqual([runCodeFacts(null), runCodeFacts(undefined)], [[], []]);
});

test("an experiment's dialog takes the trust settings from the script's facts, not from the form", () => {
  const choices = {
    adapter: "v2xset",
    split: "test",
    sceneIds: ["s1"],
    model: { key: "m", plugin: "p", zoo: { title: "M" }, pipeline: { builtin: { models: { m: { options: ["trust_checkpoint_pickle"] } } } } },
    checkpoint: "",
    trustCheckpointPickle: false,
    preset: null,
    faultText: null,
  } as unknown as BuilderChoices;
  const facts = confirmationFacts(choices, [], null, rendered({ trust_checkpoint_pickle: true })).join("\n");
  assert.match(facts, /Pickle: allowed/);
  assert.doesNotMatch(facts, /loaded without trust_checkpoint_pickle/);
  assert.match(confirmationFacts(choices, []).join("\n"), /loaded without trust_checkpoint_pickle/);
});
