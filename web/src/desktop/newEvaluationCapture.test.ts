// SPDX-License-Identifier: Apache-2.0
/**
 * New evaluation: "Save feature maps" and its budget. The plan request carries
 * `capture_features`, and `capture_max_bytes` (MiB x 1,048,576) only when a budget is typed;
 * a budget that is not a whole number of MiB above 0 is refused before any plan is asked
 * for. The panel is rendered in jsdom and every desktop command is answered here.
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
  presets: [] as EvalPresetChoices["presets"],
  unavailable: null,
};

interface Call {
  command: string;
  args: Record<string, unknown>;
}
const calls: Call[] = [];
const servers: ServerEntry[] = [server];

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
        return PRESETS;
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

const box = () => document.querySelector<HTMLInputElement>("#plan-capture-features");
const budget = () => document.querySelector<HTMLInputElement>("#plan-capture-budget");
const budgetNote = () => document.querySelector("#plan-capture-budget-note")?.textContent ?? "";

test("feature maps are off by default, and the request says so", async () => {
  const unmount = await mount();
  try {
    await until("the Save feature maps box", () => box() !== null);
    assert.equal(box()?.checked, false);
    assert.equal(budget()?.disabled, true);
    const request = await checkedRequest();
    assert.equal(request.capture_features, false);
    assert.equal(Object.hasOwn(request, "capture_max_bytes"), false, JSON.stringify(request));
    assert.match(document.body.textContent ?? "", /Feature mapsNot saved/);
  } finally {
    await unmount();
  }
});

test("on, the request carries the capture and the budget in bytes; a bad budget asks for nothing", async () => {
  const unmount = await mount();
  try {
    await until("the Save feature maps box", () => box() !== null);
    await clickOn(box()!);
    assert.equal(budget()?.disabled, false);
    let request = await checkedRequest();
    assert.equal(request.capture_features, true);
    assert.equal(Object.hasOwn(request, "capture_max_bytes"), false, "empty: the default budget");
    await change(budget()!, "64", "input");
    request = await checkedRequest();
    assert.equal(request.capture_max_bytes, 64 * 1024 * 1024);
    assert.match(document.body.textContent ?? "", /Saved, at most 64 MiB \(67108864 bytes\) for the run/);
    await change(budget()!, "1.5", "input");
    assert.equal(budget()?.getAttribute("aria-invalid"), "true");
    assert.match(budgetNote(), /^Give the feature-map budget as a whole number of MiB above 0/);
    const before = calls.filter((call) => call.command === "build_run_plan").length;
    await clickOn(checkButton());
    assert.equal(calls.filter((call) => call.command === "build_run_plan").length, before, "no plan asked for");
    assert.match(document.body.textContent ?? "", /Give the feature-map budget as a whole number of MiB above 0/);
  } finally {
    await unmount();
  }
});
