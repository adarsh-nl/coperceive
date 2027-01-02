// SPDX-License-Identifier: Apache-2.0
/**
 * A checkpoint handed from the Training page to New evaluation, in jsdom: the form opens with
 * its server, plugin, model, archive and interpreter filled in, and nothing is checked, saved
 * or submitted. Every desktop command is answered here; names and paths are made up.
 */
import assert from "node:assert/strict";
import test, { after } from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://127.0.0.1/", pretendToBeVisual: true });
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;
globals.localStorage = dom.window.localStorage;
Object.defineProperty(globals, "navigator", { value: dom.window.navigator, configurable: true });
globals.HTMLElement = dom.window.HTMLElement;
globals.Node = dom.window.Node;
globals.Event = dom.window.Event;
globals.CustomEvent = dom.window.CustomEvent;
globals.MouseEvent = dom.window.MouseEvent;
globals.KeyboardEvent = dom.window.KeyboardEvent;
globals.getComputedStyle = dom.window.getComputedStyle;
globals.requestAnimationFrame = (callback: FrameRequestCallback) => dom.window.setTimeout(() => callback(0), 0);
globals.cancelAnimationFrame = (handle: number) => dom.window.clearTimeout(handle);
globals.IS_REACT_ACT_ENVIRONMENT = true;

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { default: NewEvaluation } = await import("./NewEvaluation.tsx");
const { handOver } = await import("./evaluationHandover.ts");
const { emptyProfile } = await import("./hpc.ts");
const { emptyEnvironmentOverride } = await import("./runPlan.ts");
import type { PipelineEntry } from "./runPlan.ts";

const server = (id: string, name: string) => ({
  id, schema_version: 1, profile: { ...emptyProfile(name), results_root: "/data/results", scheduler: "slurm" }, discovered: null, ssh: null,
});
const plugin = (name: string): PipelineEntry => ({
  id: name, name, description: "", source: "builtin", registration_path: null, plugin_manifest: `/plugins/${name}/model.yaml`,
  spec: {
    name, script: `/plugins/${name}/model.yaml`, interpreter: ["coperceive"], environment: emptyEnvironmentOverride(), arguments: [],
    output_contract: "coperceive-pipeline-1", description: "",
  },
  builtin: { name, manifest: `/plugins/${name}/model.yaml`, error: null, modules: [], models: { default: { gpu: true, options: ["checkpoint"], raw_inputs: false } } },
});

const calls: string[] = [];
let defaultPython: () => Promise<string | null> = async () => "/envs/default/bin/python";
let listFails = false;
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  invoke: async (command: string) => {
    calls.push(command);
    if (command === "get_persistent_state") return {};
    if (command === "list_server_profiles") return [server("server-1", "Cluster A"), server("server-2", "Cluster B")];
    if (command === "get_plugin_python_setting") return await defaultPython();
    if (command === "list_pipeline_options") {
      if (listFails) throw "The cluster did not answer within 8 seconds.";
      return [plugin("other"), plugin("faketrain")];
    }
    if (command === "list_eval_presets") return { presets: [], unavailable: null };
    return null;
  },
};

const ARCHIVE = "/data/results/training-packages/train-1790000001-ckpt-2.zip";
const WANTED = {
  profileId: "server-2", plugin: "faketrain", model: "default", checkpoint: ARCHIVE, pluginPython: "/envs/train/bin/python",
  source: "epoch 2 of training train-1790000001", ownCode: false,
};
const value = (selector: string) => document.querySelector<HTMLInputElement | HTMLSelectElement>(selector)?.value;

async function until(what: string, ready: () => boolean) {
  for (let round = 0; round < 300 && !ready(); round += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  assert.ok(ready(), what);
}

async function mount() {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => root.render(React.createElement(NewEvaluation)));
  const unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  return unmount;
}
const filledIn = () => document.body.textContent?.includes("are filled in.") ?? false;
const never = ["build_run_plan", "save_run_plan", "preview_submission", "submit_run_plan"];

after(async () => {
  dom.window.close();
});

test("a page that was never opened shows the handed checkpoint on its server, and runs nothing", async () => {
  // The server's default interpreter arrives last: it does not take the training's place.
  let answer: (value: string) => void = () => {};
  defaultPython = () => new Promise((resolve) => (answer = resolve));
  handOver("evaluation", WANTED);
  const unmount = await mount();
  await until("the form is filled in", filledIn);
  await act(async () => answer("/envs/default/bin/python"));
  assert.equal(value("#plan-profile"), "server-2");
  assert.equal(value("#plan-pipeline"), "faketrain");
  assert.equal(value("#plan-model"), "default");
  assert.equal(value("#plan-checkpoint"), ARCHIVE);
  assert.equal(value("#plan-plugin-python"), "/envs/train/bin/python");
  const note = document.querySelector('[aria-label="Checkpoint from a training"]');
  assert.match(note?.textContent ?? "", /^Evaluate epoch 2 of training train-1790000001: faketrain model default/);
  assert.equal(document.activeElement, note, "the focus is on what was filled in");
  assert.deepEqual(calls.filter((command) => never.includes(command)), []);
  await unmount();
});

test("an open page takes it too, and the user's own later choice of a server ends it", async () => {
  defaultPython = async () => "/envs/default/bin/python";
  const unmount = await mount();
  await until("the first server's plugins", () => value("#plan-pipeline") === "other");
  await act(async () => handOver("evaluation", { ...WANTED, profileId: "server-1" }));
  await until("the form is filled in", filledIn);
  assert.equal(value("#plan-plugin-python"), "/envs/train/bin/python");
  // The next training named no interpreter: the one of the training before it does not stay.
  await act(async () => handOver("evaluation", { ...WANTED, profileId: "server-1", pluginPython: "" }));
  await until("the form is filled in again", filledIn);
  assert.equal(value("#plan-pipeline"), "faketrain");
  assert.equal(value("#plan-checkpoint"), ARCHIVE);
  assert.equal(value("#plan-plugin-python"), "/envs/default/bin/python", "no interpreter of its own: the server's default");

  const choice = document.querySelector<HTMLSelectElement>("#plan-profile")!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLSelectElement.prototype, "value")?.set?.call(choice, "server-2");
    choice.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  });
  await until("the other server's plugins", () => value("#plan-pipeline") === "other");
  assert.equal(value("#plan-profile"), "server-2", "the handed server is not chosen again");
  assert.equal(filledIn(), false);
  await unmount();
});

test("a server without the training's plugin says so, and no other plugin is given its checkpoint", async () => {
  const unmount = await mount();
  await until("the first server's plugins", () => value("#plan-pipeline") === "other");
  await act(async () => handOver("evaluation", { ...WANTED, profileId: "server-1", plugin: "gone" }));
  await until("it is said", () => document.body.textContent?.includes("This server lists no plugin gone") ?? false);
  assert.equal(filledIn(), false);
  assert.equal(value("#plan-pipeline"), "other");
  assert.notEqual(value("#plan-checkpoint"), ARCHIVE);
  await unmount();
});

test("a plugin list that was not read is said, and Look again then fills the form in", async () => {
  listFails = true;
  handOver("evaluation", WANTED);
  const unmount = await mount();
  const note = () => document.querySelector('[aria-label="Checkpoint from a training"]')?.textContent ?? "";
  await until("it is said", () => note().includes("could not be read, so nothing is filled in. Choose Look again in the Pipeline step."));
  listFails = false;
  const again = Array.from(document.querySelectorAll("button")).find((item) => item.textContent === "Look again");
  await act(async () => again?.click());
  await until("the form is filled in", filledIn);
  assert.equal(value("#plan-pipeline"), "faketrain");
  await unmount();
});
