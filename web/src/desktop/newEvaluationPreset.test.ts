// SPDX-License-Identifier: Apache-2.0
/**
 * New evaluation: the evaluation preset chooser. The ids come from the cluster's
 * `coperceive eval presets list --json` (the `list_eval_presets` command); only those, and
 * only the ones the AP protocol allows, can be chosen, and the plan request carries
 * `eval_preset` only when one is chosen for a scored run. The panel is rendered in jsdom and
 * every desktop command is answered here. Names, paths and hashes are made up.
 */
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});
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
const { emptyProfile } = await import("./hpc.ts");
const { emptyEnvironmentOverride } = await import("./runPlan.ts");
import type { ServerEntry } from "./hpc.ts";
import type { EvalPresetChoices, PipelineEntry } from "./runPlan.ts";

const server: ServerEntry = {
  id: "server-1",
  schema_version: 1,
  profile: { ...emptyProfile("Cluster A"), results_root: "/data/results", scheduler: "slurm" },
  discovered: null,
  ssh: null,
} as ServerEntry;

const MANIFEST = "/data/code/plugins/example/model.yaml";
const pipeline: PipelineEntry = {
  id: "example",
  name: "example",
  description: "Installed model plugin.",
  source: "builtin",
  spec: {
    name: "example",
    script: MANIFEST,
    interpreter: ["coperceive"],
    environment: emptyEnvironmentOverride(),
    arguments: [],
    output_contract: "coperceive-pipeline-1",
    description: "",
  },
  registration_path: null,
  plugin_manifest: MANIFEST,
  builtin: {
    name: "example",
    manifest: MANIFEST,
    error: null,
    modules: [],
    models: { "vehicle-side": { gpu: false, options: [], raw_inputs: false } },
  },
};

const PRESETS: EvalPresetChoices = {
  presets: [
    {
      id: "own-rules-v1",
      title: "Own rules",
      summary: "",
      sha256: "1".repeat(64),
      approximates: null,
      ranking_scope: "per_frame",
      gt_scope: "connected_union",
    },
    {
      id: "older-rules-v2",
      title: "Older rules",
      summary: "",
      sha256: "2".repeat(64),
      approximates: "Another toolkit's protocol",
      ranking_scope: "pooled",
      gt_scope: "ego_only",
    },
  ],
  unavailable: null,
};

interface Call {
  command: string;
  args: Record<string, unknown>;
}
const calls: Call[] = [];
let presetAnswer: () => Promise<EvalPresetChoices> = async () => PRESETS;
let servers: ServerEntry[] = [server];

(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  invoke: async (command: string, args: Record<string, unknown> = {}) => {
    calls.push({ command, args });
    switch (command) {
      case "list_server_profiles":
        return servers;
      case "get_plugin_python_setting":
        return null;
      case "list_pipeline_options":
        return [pipeline];
      case "list_eval_presets":
        return await presetAnswer();
      case "build_run_plan":
        // The page needs no plan to be shown for these checks: a refusal keeps it simple.
        throw new Error("plan not built in this test");
      default:
        throw new Error(`unexpected command ${command}`);
    }
  },
};

async function until(what: string, ready: () => boolean): Promise<void> {
  for (let waited = 0; waited < 3000; waited += 10) {
    if (ready()) return;
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  assert.fail(`timed out waiting for ${what}`);
}

async function change(element: HTMLInputElement | HTMLSelectElement, value: string, event: string): Promise<void> {
  const prototype =
    element instanceof dom.window.HTMLSelectElement ? dom.window.HTMLSelectElement.prototype : dom.window.HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(prototype, "value")?.set?.call(element, value);
    element.dispatchEvent(new dom.window.Event(event, { bubbles: true }));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function clickOn(element: HTMLElement): Promise<void> {
  await act(async () => {
    element.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const chooser = () => document.querySelector<HTMLSelectElement>("#plan-eval-preset");
const chooserLabel = () => document.querySelector('label[for="plan-eval-preset"]');
const presetReads = () => calls.filter((call) => call.command === "list_eval_presets");
const note = () => document.querySelector("#plan-eval-preset-note")?.textContent ?? "";
const offered = () => Array.from(chooser()?.options ?? []).map((option) => option.value);

function checkButton(): HTMLButtonElement {
  const found = Array.from(document.querySelectorAll("button")).find((item) => item.textContent === "Check plan");
  assert.ok(found, "the Check plan button");
  return found;
}

/** The request of the last build_run_plan call. */
async function checkedRequest(): Promise<Record<string, unknown>> {
  const before = calls.filter((call) => call.command === "build_run_plan").length;
  await clickOn(checkButton());
  await until("the plan request", () => calls.filter((call) => call.command === "build_run_plan").length > before);
  const last = calls.filter((call) => call.command === "build_run_plan").at(-1);
  return last?.args.request as Record<string, unknown>;
}

async function mount(): Promise<() => Promise<void>> {
  calls.length = 0;
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(NewEvaluation));
  });
  await until("the test split field", () => document.querySelector("#plan-split") !== null);
  await change(document.querySelector<HTMLInputElement>("#plan-split")!, "/data/scenes", "input");
  return async () => {
    await act(async () => {
      root.unmount();
    });
    host.remove();
  };
}

test.after(() => {
  dom.window.close();
});

test("only the cluster's presets are offered, and the request names one only when it is chosen", async () => {
  presetAnswer = async () => PRESETS;
  const unmount = await mount();
  try {
    await until("the chooser", () => chooser() !== null);
    const presetCalls = calls.filter((call) => call.command === "list_eval_presets");
    assert.deepEqual(presetCalls, [{ command: "list_eval_presets", args: { profileId: "server-1" } }]);
    assert.deepEqual(offered(), ["", "own-rules-v1", "older-rules-v2"]);
    assert.equal(chooser()?.value, "", "no preset until one is chosen");
    assert.match(chooser()?.options[2].textContent ?? "", /^older-rules-v2: Older rules \(an approximation\)$/);

    // None chosen: the request has no eval_preset key at all (an empty one is never sent).
    let request = await checkedRequest();
    assert.equal(Object.hasOwn(request, "eval_preset"), false, JSON.stringify(request));
    assert.equal(request.evaluate, true);

    await change(chooser()!, "own-rules-v1", "change");
    request = await checkedRequest();
    assert.equal(request.eval_preset, "own-rules-v1");
    assert.equal(request.eval_protocol, "default");

    // Not scored in the job: the chooser is off and nothing is sent.
    await clickOn(document.querySelector<HTMLInputElement>("#plan-evaluate")!);
    assert.equal(chooser()?.disabled, true);
    assert.match(note(), /applies only when the job scores the run/);
    request = await checkedRequest();
    assert.equal(request.evaluate, false);
    assert.equal(Object.hasOwn(request, "eval_preset"), false);
    await clickOn(document.querySelector<HTMLInputElement>("#plan-evaluate")!);

    // The Legacy protocol: a preset whose rules contradict it is not offered and not sent.
    const legacy = document.querySelector<HTMLInputElement>('input[name="plan-eval-protocol"][value="legacy"]')!;
    await clickOn(legacy);
    assert.deepEqual(offered(), ["", "older-rules-v2"]);
    assert.equal(chooser()?.value, "");
    assert.match(note(), /contradict the Legacy protocol are not offered/);
    request = await checkedRequest();
    assert.equal(request.eval_protocol, "legacy");
    assert.equal(Object.hasOwn(request, "eval_preset"), false);
    await change(chooser()!, "older-rules-v2", "change");
    request = await checkedRequest();
    assert.equal(request.eval_preset, "older-rules-v2");
  } finally {
    await unmount();
  }
});

test("a coperceive too old to list presets gets no chooser and the reason", async () => {
  const reason = "No evaluation preset can be chosen: the cluster's coperceive is too old to list them.";
  presetAnswer = async () => ({ presets: [], unavailable: reason });
  const unmount = await mount();
  try {
    await until("the reason", () => note() === reason);
    assert.equal(chooser(), null);
    assert.equal(chooserLabel(), null, "no label that names a missing control");
    const request = await checkedRequest();
    assert.equal(Object.hasOwn(request, "eval_preset"), false);
  } finally {
    await unmount();
  }
});

test("a list that cannot be read says so, and nothing can be chosen", async () => {
  const said =
    "Could not list the evaluation presets on the cluster: the command failed without printing a message. " +
    "Check the profile's coperceive command, then open New evaluation again.";
  presetAnswer = async () => {
    throw new Error(said);
  };
  const unmount = await mount();
  try {
    // The app's message as it is, once, then what it means for the field.
    await until("the error", () => note() !== "" && !note().startsWith("Reading"));
    assert.equal(note(), `${said} No preset can be chosen until they are read.`);
    assert.equal(chooser(), null);
    assert.equal(chooserLabel(), null);
  } finally {
    await unmount();
  }
});

test("a cluster that lists no presets says the run is scored without one", async () => {
  presetAnswer = async () => ({ presets: [], unavailable: null });
  const unmount = await mount();
  try {
    await until("the note", () => note().startsWith("The cluster's coperceive lists no evaluation presets"));
    assert.equal(note(), "The cluster's coperceive lists no evaluation presets, so the run is scored under the AP protocol alone.");
    assert.equal(chooser(), null);
    assert.equal(chooserLabel(), null);
    const request = await checkedRequest();
    assert.equal(Object.hasOwn(request, "eval_preset"), false);
  } finally {
    await unmount();
  }
});

test("each server's presets are read once, and only that server's list can be chosen from", async () => {
  const second: ServerEntry = { ...server, id: "server-2", profile: { ...server.profile, name: "Cluster B" } } as ServerEntry;
  servers = [server, second];
  presetAnswer = async () => PRESETS;
  const unmount = await mount();
  try {
    await until("the chooser", () => chooser() !== null);
    await change(chooser()!, "own-rules-v1", "change");
    await change(document.querySelector<HTMLSelectElement>("#plan-profile")!, "server-2", "change");
    await until("the second server's list", () => presetReads().length === 2 && chooser() !== null);
    // Give a second read time to start: there must be none.
    await until("a settled page", () => document.querySelector("#plan-split") !== null);
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100));
    });
    assert.deepEqual(
      presetReads().map((call) => call.args),
      [{ profileId: "server-1" }, { profileId: "server-2" }],
    );
    assert.equal(chooser()?.value, "", "a choice made for one server is not carried to another");
  } finally {
    servers = [server];
    await unmount();
  }
});

test("a seeded screen shows a settled preset field, never one that keeps reading", async () => {
  presetAnswer = async () => PRESETS;
  const unmount = await mount();
  try {
    await until("the chooser", () => chooser() !== null);
    const seed = async (detail: Record<string, unknown>) => {
      await act(async () => {
        dom.window.dispatchEvent(new dom.window.CustomEvent("coperceive-test-evaluation-seed", { detail }));
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    };
    await seed({ profiles: [server], pipelines: [pipeline] });
    await until("the seeded note", () => !note().startsWith("Reading"));
    assert.equal(note(), "Evaluation presets are listed from a cluster, in the desktop app.");
    assert.equal(chooser(), null);
    await seed({ profiles: [server], pipelines: [pipeline], evalPresets: PRESETS });
    await until("the seeded chooser", () => chooser() !== null);
    assert.deepEqual(offered(), ["", "own-rules-v1", "older-rules-v2"]);
    assert.equal(presetReads().length, 1, "a seed reads nothing from a cluster");
  } finally {
    await unmount();
  }
});
