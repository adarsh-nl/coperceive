// SPDX-License-Identifier: Apache-2.0
/**
 * New evaluation: the evaluation preset chooser. The ids come from the cluster's
 * `coperceive eval presets list --json` (the `list_eval_presets` command); only those, and
 * only the ones the AP protocol allows, can be chosen, and the plan request carries
 * `eval_preset` only when one is chosen for a scored run. Also the server's plugin list: one
 * that was not read is told apart from an empty one. The panel is rendered in jsdom and every
 * desktop command is answered here. Names, paths and hashes are made up.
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
let catalogAnswer: (profileId: unknown) => Promise<PipelineEntry[]> = async () => [pipeline];
// The page needs no plan to be shown for most checks: a refusal keeps it simple.
const refusePlan = async (): Promise<unknown> => Promise.reject(new Error("plan not built in this test"));
let planAnswer = refusePlan;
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
        return await catalogAnswer(args.profileId);
      case "read_custom_pipeline":
        return { ...pipeline, id: "mine", name: "mine", source: "custom", builtin: null, plugin_manifest: null };
      case "list_eval_presets":
        return await presetAnswer();
      case "build_run_plan":
        return await planAnswer();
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

/** Opens the page; with `split`, its test split is filled in once a plugin is chosen. */
async function mount(split = true): Promise<() => Promise<void>> {
  calls.length = 0;
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(NewEvaluation));
  });
  if (split) {
    await until("the test split field", () => document.querySelector("#plan-split") !== null);
    await change(document.querySelector<HTMLInputElement>("#plan-split")!, "/data/scenes", "input");
  }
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
    "Check the profile's coperceive command, then try again.";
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

const NOT_READ =
  "The cluster did not answer within 8 seconds, so its model plugins were not read. " +
  "The login node may be busy; try again in a minute.";
const NONE = "No installed plugins found";
const shows = (text: string) => (document.body.textContent ?? "").includes(text);
const catalogReads = () => calls.filter((call) => call.command === "list_pipeline_options").map((call) => call.args.profileId);
const chosen = () => document.querySelector<HTMLSelectElement>("#plan-pipeline")?.value;
const buttonNamed = (label: string) => Array.from(document.querySelectorAll("button")).find((item) => item.textContent === label);

test("a plugin list that was not read says why, and Look again reads it again", async () => {
  // Tauri rejects with the command's error text.
  catalogAnswer = async () => Promise.reject(NOT_READ);
  const unmount = await mount(false);
  try {
    await until("the reason", () => shows(`The installed plugins could not be read: ${NOT_READ} This does not mean that there are none.`));
    assert.equal(shows(NONE), false);

    // A custom script loaded instead stays chosen when the list is read after all.
    await change(document.querySelector<HTMLInputElement>("#plan-custom")!, "/data/code/mine.py", "input");
    await clickOn(buttonNamed("Load pipeline")!);
    await until("the custom pipeline", () => chosen() === "mine");
    assert.ok(shows(NOT_READ), "the list is still not read");
    catalogAnswer = async () => [pipeline];
    await clickOn(buttonNamed("Look again")!);
    await until("the plugins", () => document.querySelectorAll("#plan-pipeline option").length === 2);
    assert.deepEqual(catalogReads(), ["server-1", "server-1"]);
    assert.equal(chosen(), "mine");
    assert.equal(shows(NOT_READ), false);
    assert.equal(buttonNamed("Look again"), undefined);
  } finally {
    catalogAnswer = async () => [pipeline];
    await unmount();
  }
});

test("Look again keeps the keyboard focus while it reads, and hands it to the pipeline field", async () => {
  catalogAnswer = async () => Promise.reject(NOT_READ);
  const unmount = await mount(false);
  let fail: (reason: string) => void = () => {};
  let answer: (list: PipelineEntry[]) => void = () => {};
  const pending = () =>
    new Promise<PipelineEntry[]>((resolve, reject) => {
      answer = resolve;
      fail = reject;
    });
  try {
    await until("the reason", () => shows(NOT_READ));
    await change(document.querySelector<HTMLInputElement>("#plan-custom")!, "/data/code/mine.py", "input");
    await clickOn(buttonNamed("Load pipeline")!);
    await until("the custom pipeline", () => chosen() === "mine");
    catalogAnswer = pending;
    const again = buttonNamed("Look again")!;
    again.focus();
    await clickOn(again);
    assert.equal(document.activeElement, again, "the button stays while it reads");
    assert.equal(again.getAttribute("aria-disabled"), "true");
    assert.ok(shows("Looking for installed plugins"), "said beside a custom pipeline too");
    await until("the second read", () => catalogReads().length === 2);
    await clickOn(again);

    await act(async () => fail(NOT_READ));
    await until("the reason again", () => shows(NOT_READ));
    assert.equal(document.activeElement, again);
    assert.equal(again.getAttribute("aria-disabled"), "false");
    assert.equal(catalogReads().length, 2, "a press while it read asked nothing");

    await clickOn(again);
    await until("the third read", () => catalogReads().length === 3);
    await act(async () => answer([pipeline]));
    await until("the plugins", () => document.querySelectorAll("#plan-pipeline option").length === 2);
    assert.equal(document.activeElement?.id, "plan-pipeline");
  } finally {
    catalogAnswer = async () => [pipeline];
    await unmount();
  }
});

test("a check that ends after the server changed does not pass the new server's list off as empty", async () => {
  servers = [server, { ...server, id: "server-2", profile: { ...server.profile, name: "Cluster B" } } as ServerEntry];
  let endCheck: (reason: Error) => void = () => {};
  let list: (plugins: PipelineEntry[]) => void = () => {};
  planAnswer = () => new Promise((_resolve, reject) => (endCheck = reject));
  catalogAnswer = async (profileId) =>
    profileId === "server-1" ? [pipeline] : new Promise<PipelineEntry[]>((resolve) => (list = resolve));
  const unmount = await mount();
  try {
    await checkedRequest();
    await change(document.querySelector<HTMLInputElement>("#plan-custom")!, "/data/code/mine.py", "input");
    await change(document.querySelector<HTMLSelectElement>("#plan-profile")!, "server-2", "change");
    await act(async () => {
      endCheck(new Error("too late"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.ok(shows("Looking for installed plugins"), "server-2 is still being asked");
    assert.equal(shows(NONE), false);
    // A script loaded now would be dropped when the list arrives.
    assert.equal(buttonNamed("Load pipeline")?.disabled, true);
    await until("the question to server-2", () => catalogReads().at(-1) === "server-2");
    await act(async () => list([]));
    await until("the note", () => shows(NONE));
    assert.equal(buttonNamed("Load pipeline")?.disabled, false);
  } finally {
    planAnswer = refusePlan;
    servers = [server];
    catalogAnswer = async () => [pipeline];
    await unmount();
  }
});

test("a server that answers with no plugins still says that none is installed", async () => {
  catalogAnswer = async () => [];
  const unmount = await mount(false);
  try {
    await until("the note", () => shows(NONE));
    assert.equal(shows("could not be read"), false);
    assert.equal(buttonNamed("Look again"), undefined);
  } finally {
    catalogAnswer = async () => [pipeline];
    await unmount();
  }
});

test("another server clears the reason, and a late answer for the server before it changes nothing", async () => {
  const named = (id: string) => ({ ...server, id, profile: { ...server.profile, name: id } }) as ServerEntry;
  servers = [server, named("server-2"), named("server-3")];
  let late: (list: PipelineEntry[]) => void = () => {};
  let end: (list: PipelineEntry[]) => void = () => {};
  catalogAnswer = (profileId) =>
    profileId === "server-1"
      ? Promise.reject(NOT_READ)
      : new Promise((resolve) => {
          if (profileId === "server-2") late = resolve;
          else end = resolve;
        });
  const unmount = await mount(false);
  const choose = (id: string) => change(document.querySelector<HTMLSelectElement>("#plan-profile")!, id, "change");
  try {
    await until("the reason", () => shows(NOT_READ));
    await choose("server-2");
    assert.equal(shows(NOT_READ), false);
    assert.ok(shows("Looking for installed plugins"));
    await choose("server-3");
    await act(async () => late([pipeline]));
    assert.equal(chosen(), undefined, "server-2's list is not shown for server-3");
    assert.ok(shows("Looking for installed plugins"), "server-3 is still being asked");
    await act(async () => end([{ ...pipeline, id: "third", name: "third" }]));
    await until("server-3's list", () => chosen() === "third");
  } finally {
    servers = [server];
    catalogAnswer = async () => [pipeline];
    await unmount();
  }
});
