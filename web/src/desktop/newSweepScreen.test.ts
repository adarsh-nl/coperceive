// SPDX-License-Identifier: Apache-2.0
/**
 * Sweeps, filled in from the viewer's fault studio: the page is rendered in jsdom and every
 * desktop command is answered here, so each call and its arguments are on record. The request
 * arrives as the shell gives it, the scene's folder comes from the app's own scene index and
 * `dataset_status`, the models from the cluster's list. Nothing is written or submitted before
 * the user confirms the exact command. Names, paths and ids are made up.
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
const { default: SweepArray } = await import("./SweepArray.tsx");
const { sweepAsk, useStudioAsks } = await import("./studioJob.ts");
const { emptyProfile } = await import("./hpc.ts");
const { writeCachedIndex } = await import("./indexCache.ts");
import type { ClusterIndexDocument } from "./clusterDatasets.ts";
import type { ServerEntry } from "./hpc.ts";
import type { PipelineEntry } from "./runPlan.ts";
import type { StudioAsk, StudioRequest } from "./studioJob.ts";
import type { SweepArrayPlan, SweepArrayRequest } from "./sweepArrayPlan.ts";

const server: ServerEntry = {
  id: "server-1",
  schema_version: 1,
  profile: { ...emptyProfile("Cluster A"), results_root: "/home/tester/results", scheduler: "slurm" },
  discovered: null,
  ssh: null,
} as ServerEntry;
const otherServer: ServerEntry = { ...server, id: "server-2", profile: { ...server.profile, name: "Cluster B" } };

const MANIFEST = "/opt/plugins/fake/model.yaml";
const listed: PipelineEntry[] = [
  {
    id: "fake",
    name: "Fake detector",
    description: "",
    source: "builtin",
    spec: {} as PipelineEntry["spec"],
    registration_path: null,
    plugin_manifest: MANIFEST,
    builtin: {
      name: "fake",
      manifest: MANIFEST,
      error: null,
      modules: [],
      models: {
        default: { gpu: true, options: ["checkpoint"], raw_inputs: false },
        images: { gpu: true, options: ["checkpoint"], raw_inputs: true },
      },
    },
  },
];

const RELATIVE = "coperceive-cache/v2xset/0123456789ab/test";
const FOLDER = `/home/tester/results/${RELATIVE}`;
const RAW = "/data/v2xset";
const index = (rawRoot: string, relative: string, scenes: string[]): ClusterIndexDocument => ({
  schema: "coperceive-cluster-index-1",
  adapter: "v2xset",
  raw_root: rawRoot,
  split: "test",
  params: { split: "test" },
  licence: null,
  fingerprint: { algorithm: "sha1-mtime-size-v1", digest: "ab", entries: scenes.length, truncated: false },
  cache: { relative_path: relative },
  scene_count: scenes.length,
  scenes: scenes.map((scene_id) => ({
    scene_id,
    sample_count: 72,
    duration_s: 7.2,
    agent_count: 2,
    sensors: { sensors: 2, camera_samples: 0, lidar_samples: 72 },
  })),
  errors: [],
  truncated: false,
  elapsed_ms: 1,
});
writeCachedIndex("server-1", "v2xset", RAW, "test", index(RAW, RELATIVE, ["s1", "s2", "stale"]), 1_700_000_000);
writeCachedIndex("server-2", "v2xset", "/data/two", "test", index("/data/two", "coperceive-cache/two/test", ["far"]), 1_700_000_000);

const RSU = "-rsu 'a' $HOME";
const SPEC = JSON.stringify({
  agents: { [RSU]: { pose_offset_x: 1.5, sensor_dropout: { top: 0.5 } } },
  format: "coperceive-fault-spec",
  format_version: 2,
  pose_noise_xy: 0.2,
  seed: 3,
});
const OFFSET = `${RSU}: Pose offset x (m, world x)`;
const DROPOUT = `${RSU}: Dropout of top (fraction, 0 to 1)`;

const request: StudioRequest = { scene_id: "s2", plugin: "fake", model: "default", spec: SPEC, repair: "bev-grid-search", sweep: true };
const dataset = { profile_id: "server-1", cache: FOLDER, raw_root: RAW };

const written = (runId: string, jobId: string | null): SweepArrayPlan => ({
  command: "coperceive robustness sweep '{}'",
  out: `/home/tester/results/sweeps/${runId}`,
  limits: { lines: ["array job: 2 cells"], job_name: "model-fake", tasks: 2, at_once: 1, time_limit: "00:20:00", bound: "1 GPU hour" },
  script: "#!/bin/bash\n",
  task_map: "coperceive-array-tasks 1\n",
  cells: [
    { index: 0, run_id: `${runId}-0000000000`, argv: ["--perturb=pose_noise_xy=0,seed=3"] },
    { index: 1, run_id: `${runId}-0000000001`, argv: ["--perturb=pose_noise_xy=0.2,seed=3"] },
  ],
  job_id: jobId,
  warnings: [],
});

interface Call {
  command: string;
  args: Record<string, unknown>;
}
const calls: Call[] = [];
let servers = [server, otherServer];
const called = (command: string) => calls.filter((call) => call.command === command);
let studioAsked: StudioAsk | null = null;
let onStudioJob: (() => void) | null = null;
// While set, the next read of that kind waits for it; an error text makes the reads fail.
let holdModels: Promise<void> | null = null;
let holdScenes: Promise<void> | null = null;
let modelsError = "";
let scenesError = "";

Object.assign(dom.window, { __TAURI_EVENT_PLUGIN_INTERNALS__: { unregisterListener: () => undefined } });
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  transformCallback: (callback: unknown) => callback,
  invoke: async (command: string, args: Record<string, unknown> = {}) => {
    calls.push({ command, args });
    switch (command) {
      case "list_server_profiles":
        return servers;
      case "list_pipeline_options": {
        const hold = holdModels;
        holdModels = null;
        if (hold) await hold;
        if (modelsError) throw modelsError;
        return listed;
      }
      case "dataset_status": {
        const hold = holdScenes;
        holdScenes = null;
        if (hold) await hold;
        if (scenesError) throw scenesError;
        return {
          schema: "coperceive-cluster-scene-status-1",
          cache_root: FOLDER,
          adapter: "v2xset",
          raw_root: args.rawRoot,
          split: "test",
          updated_unix: 1,
          scenes: ["s1", "s2", "stale", "far"].map((scene_id) => ({
            scene_id,
            state: scene_id === "stale" ? "stale" : "ready",
            reason: null,
            job_id: null,
            prepared_unix: 1,
            scene_dir: scene_id,
          })),
        };
      }
      case "sweep_array_command":
        return `coperceive robustness sweep ${args.submit ? "--submit" : ""}`.trim();
      case "sweep_array_write":
        return written((args.request as SweepArrayRequest).run_id, null);
      case "sweep_array_submit":
        return written((args.request as SweepArrayRequest).run_id, "4242");
      case "take_studio_request": {
        const taken = studioAsked;
        studioAsked = null;
        return taken;
      }
      case "plugin:event|listen":
        if (args.event === "studio-job") onStudioJob = args.handler as () => void;
        return 1;
      case "plugin:event|unlisten":
        return null;
      default:
        throw new Error(`unexpected command ${command}`);
    }
  },
};

const screens: string[] = [];
// Shows the page or another one in its place; the page stays mounted, as in the HPC workspace.
let showPage: (shown: boolean) => void = () => undefined;
function Shell() {
  const [shown, setShown] = React.useState(true);
  React.useEffect(() => {
    showPage = setShown;
  }, []);
  useStudioAsks((screen) => screens.push(screen));
  return React.createElement(SweepArray, { shown });
}

/**
 * The page with a request waiting, or without one; the returned function takes it down. A new
 * request starts without the one of the test before.
 */
async function open(ask: StudioAsk | null): Promise<() => Promise<void>> {
  if (ask) sweepAsk.finish();
  studioAsked = ask;
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(Shell));
  });
  return async () => {
    await act(async () => {
      root.unmount();
    });
    host.remove();
  };
}

async function until(what: string, ready: () => boolean): Promise<void> {
  for (let waited = 0; waited < 3000; waited += 10) {
    if (ready()) return;
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  assert.fail(`timed out waiting for ${what}`);
}

/** Time for an answer that must change nothing to do so. */
async function settle(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 50));
  });
}

/** The shell's event: a new request is there while the page is open. */
async function send(ask: StudioAsk): Promise<void> {
  studioAsked = ask;
  await act(async () => onStudioJob?.());
  await until("the request taken", () => studioAsked === null);
}

type Control = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

function control(label: string): Control {
  const found = Array.from(document.querySelectorAll("label")).filter((item) => item.textContent === label);
  assert.equal(found.length, 1, `one field labelled ${label}`);
  const input = document.getElementById(found[0].htmlFor);
  assert.ok(input, label);
  return input as Control;
}
const value = (label: string): string => control(label).value;

async function change(label: string, text: string): Promise<void> {
  const element = control(label);
  const prototype =
    element instanceof dom.window.HTMLSelectElement
      ? dom.window.HTMLSelectElement.prototype
      : element instanceof dom.window.HTMLTextAreaElement
        ? dom.window.HTMLTextAreaElement.prototype
        : dom.window.HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(prototype, "value")?.set?.call(element, text);
    element.dispatchEvent(new dom.window.Event(element instanceof dom.window.HTMLSelectElement ? "change" : "input", { bubbles: true }));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function button(label: string): HTMLButtonElement {
  const found = Array.from(document.querySelectorAll("button")).filter(
    (item) => (item.getAttribute("aria-label") ?? item.textContent) === label,
  );
  assert.equal(found.length, 1, `one button labelled ${label}`);
  return found[0];
}

async function click(label: string): Promise<void> {
  await act(async () => {
    button(label).click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const dialog = () => document.querySelector<HTMLElement>('[role="alertdialog"]');
const banner = () => document.querySelector('[aria-label="From the fault studio"]')?.textContent ?? "";
const page = () => document.body.textContent ?? "";
const read = () => banner() !== "" && !banner().includes("Reading the scene's folder");

test.after(() => {
  dom.window.close();
});

test("a sweep from the fault studio fills every field in, and runs only what is confirmed", async () => {
  const close = await open({ request, dataset });
  try {
    await until("the filled form", read);
    assert.deepEqual(screens, ["sweeps"], "Sweeps is shown, once, and not New experiment");
    assert.match(banner(), /^Sweep from the fault studio, scene s2\. .* Nothing is submitted until you confirm each command\.Close this note$/);
    assert.equal(value("Server"), "server-1");
    assert.deepEqual([value("Plugin"), value("Model")], [MANIFEST, "default"]);
    assert.deepEqual([value("Prepared scenes folder"), value("Scene ids (optional)")], [FOLDER, "s2"]);
    assert.equal(value("Raw data folder (optional)"), "", "this model reads no raw files");
    assert.equal(value("Pose noise (x, y) (m)"), "0.2");
    assert.equal(value("Latency (ms)"), "", "a fault that is off stays empty");
    assert.deepEqual([value(OFFSET), value(DROPOUT), value("Seeds")], ["1.5", "0.5", "3"]);
    assert.equal(value("Repair method (optional)"), "bev-grid-search");
    assert.ok(page().includes("1 cells, run id sweep-"));

    // The user adds values to the field to compare; the count says what that makes.
    await change(OFFSET, "0, 0.5, 1.5");
    await click(`Remove ${DROPOUT}`);
    assert.ok(!page().includes(DROPOUT));
    await change("Repair options (optional)", "cell_m=0.5");
    assert.ok(page().includes("3 cells, run id sweep-"));

    await click("Write job array…");
    await until("the dialog", () => dialog() !== null);
    assert.equal(document.activeElement?.textContent, "Cancel", "Cancel has the focus");
    const asked = called("sweep_array_command").at(-1)?.args.request as SweepArrayRequest;
    assert.deepEqual(asked.agents, [{ agent: RSU, path: ["pose_offset_x"], values: ["0", "0.5", "1.5"] }]);
    assert.deepEqual(asked.repair, { name: "bev-grid-search", options: ["cell_m=0.5"] });
    assert.deepEqual([asked.axes, asked.scene_ids, asked.seeds], [{ pose_noise_xy: ["0.2"] }, ["s2"], ["3"]]);
    await click("Cancel");
    assert.deepEqual([called("sweep_array_write").length, called("sweep_array_submit").length], [0, 0]);

    await click("Write job array…");
    await until("the dialog again", () => dialog() !== null);
    await click("Write job array");
    await until("the written array", () => page().includes("Job array, written and not submitted"));
    assert.deepEqual(called("sweep_array_write").at(-1)?.args.request, asked, "what was shown is written");
    assert.equal(called("sweep_array_submit").length, 0);
    assert.ok(banner() !== "", "written is not submitted");
    await click("Submit job array…");
    await until("the second dialog", () => dialog() !== null);
    await click("Submit job array");
    await until("the submitted array", () => page().includes("Job array 4242"));
    assert.equal(banner(), "", "submitted: the request is done");
  } finally {
    await close();
  }
});

test("model options stay for the same model only, and the GPU request for the same server", async () => {
  const close = await open({ request, dataset });
  try {
    await until("the filled form", read);
    const options = "checkpoint=/data/a.pth\ntrust_checkpoint_pickle=true";
    await change("Model options (optional)", options);
    await change("GPU request (optional)", "gpu:1");
    await change("Repair options (optional)", "cell_m=0.5");

    await send({ request: { ...request, scene_id: "s1", repair: null }, dataset });
    await until("the other scene", () => read() && value("Scene ids (optional)") === "s1");
    assert.deepEqual([value("Model options (optional)"), value("GPU request (optional)")], [options, "gpu:1"]);
    assert.deepEqual([value("Repair method (optional)"), value("Repair options (optional)")], ["", ""]);
    assert.ok(!banner().includes("were removed"));

    // The consent in these options was given for one model.
    await send({ request: { ...request, model: "images" }, dataset });
    await until("the other model", () => read() && value("Model") === "images");
    assert.deepEqual([value("Model options (optional)"), value("GPU request (optional)")], ["", "gpu:1"]);
    assert.ok(banner().includes("The model options of the sweep before were removed, because this is another model or server."));
    assert.ok(!banner().includes("GPU request"));
    assert.equal(value("Raw data folder (optional)"), RAW, "this model reads the raw files");

    await change("Model options (optional)", options);
    const far = { profile_id: "server-2", cache: "/home/tester/results/coperceive-cache/two/test", raw_root: "/data/two" };
    await send({ request: { ...request, scene_id: "far", model: "images" }, dataset: far });
    await until("the other server", () => read() && value("Server") === "server-2");
    await until("its model", () => value("Model") === "images");
    assert.deepEqual([value("Model options (optional)"), value("GPU request (optional)")], ["", ""]);
    assert.ok(banner().includes("The GPU request and node features of the sweep before were removed"));
    assert.equal(value("Raw data folder (optional)"), "/data/two");
    assert.equal(value("Prepared scenes folder"), "/home/tester/results/coperceive-cache/two/test");
  } finally {
    await close();
  }
});

test("a late answer never fills in another request or another server", async () => {
  let freeModels = () => undefined as void;
  holdModels = new Promise((resolve) => (freeModels = resolve));
  const close = await open({ request: { ...request, model: "images" }, dataset });
  try {
    await until("the first request", () => banner().includes("Reading the scene's folder and the cluster's models…"));
    assert.ok(button("Reading the cluster's models…").disabled);
    await send({ request: { ...request, scene_id: "s1" }, dataset });
    await until("the second request", () => read() && value("Model") === "default");
    freeModels();
    await settle();
    assert.deepEqual([value("Model"), value("Raw data folder (optional)")], ["default", ""]);

    // The user goes to another server while the scene's folder is read.
    let freeScenes = () => undefined as void;
    holdScenes = new Promise((resolve) => (freeScenes = resolve));
    await send({ request, dataset });
    await until("the third request", () => value("Scene ids (optional)") === "s2");
    await change("Server", "server-2");
    assert.equal(banner(), "", "the user goes on alone");
    freeScenes();
    await settle();
    assert.deepEqual([value("Server"), value("Prepared scenes folder"), value("Model")], ["server-2", "", ""]);
    assert.ok(!button("Read the cluster's models").disabled);
  } finally {
    await close();
  }
});

test("a request waits while a confirmation is open, and what is confirmed does not change", async () => {
  const close = await open({ request, dataset });
  try {
    await until("the filled form", read);
    await click("Write job array…");
    await until("the dialog", () => dialog() !== null);
    await send({ request: { ...request, scene_id: "s1" }, dataset });
    await settle();
    assert.equal(value("Scene ids (optional)"), "s2");
    const before = called("sweep_array_write").length;
    await click("Write job array");
    await until("the next request", () => read() && value("Scene ids (optional)") === "s1");
    const sent = called("sweep_array_write");
    assert.equal(sent.length, before + 1);
    assert.deepEqual((sent.at(-1)?.args.request as SweepArrayRequest | undefined)?.scene_ids, ["s2"]);
    // The array written for the request before is not offered for submission any more.
    assert.ok(!page().includes("Job array, written and not submitted"));
  } finally {
    await close();
  }
});

test("a request that comes while the submission is confirmed is filled in after it", async () => {
  const close = await open({ request, dataset });
  try {
    await until("the filled form", read);
    await click("Write job array…");
    await until("the dialog", () => dialog() !== null);
    await click("Write job array");
    await until("the written array", () => page().includes("Job array, written and not submitted"));
    await click("Submit job array…");
    await until("the second dialog", () => dialog() !== null);
    await send({ request: { ...request, scene_id: "s1" }, dataset });
    await settle();
    assert.equal(value("Scene ids (optional)"), "s2");
    const before = called("sweep_array_submit").length;
    await click("Submit job array");
    await until("the next request", () => read() && value("Scene ids (optional)") === "s1");
    assert.match(banner(), /^Sweep from the fault studio, scene s1\./);
    const sent = called("sweep_array_submit");
    assert.equal(sent.length, before + 1);
    assert.deepEqual((sent.at(-1)?.args.request as SweepArrayRequest | undefined)?.scene_ids, ["s2"]);
    assert.ok(page().includes("Job array 4242"), "the submitted sweep is followed");

    // Nor does another server, chosen while the request waits for the list of models, close it.
    let freeModels = () => undefined as void;
    holdModels = new Promise((resolve) => (freeModels = resolve));
    await click("Read the cluster's models");
    await send({ request, dataset });
    await change("Server", "server-2");
    assert.equal(value("Scene ids (optional)"), "s1", "it still waits");
    freeModels();
    await until("the request that waited", () => read() && value("Scene ids (optional)") === "s2");
    assert.equal(value("Server"), "server-1");
  } finally {
    await close();
  }
});

test("without a saved server the page says so, and the server saved meanwhile is found", async () => {
  servers = [];
  const close = await open({ request, dataset });
  try {
    await until("the missing server", () => banner() !== "");
    assert.equal(
      banner(),
      "A sweep from the fault studio needs a saved server, and this app has none. Add one under Servers, then start " +
        "again from the fault studio.",
    );
    assert.equal(value("Scene ids (optional)"), "");
    const before = called("list_pipeline_options").length;
    await act(async () => showPage(false));
    servers = [server];
    await act(async () => showPage(true));
    await until("the filled form", () => read() && value("Model") === "default");
    assert.deepEqual([value("Server"), value("Scene ids (optional)")], ["server-1", "s2"]);
    assert.match(banner(), /^Sweep from the fault studio, scene s2\./);
    assert.equal(called("list_pipeline_options").length, before + 1);
  } finally {
    servers = [server, otherServer];
    await close();
  }
});

test("a repair that a comparison of models does not use is said, and it stays for one model", async () => {
  const close = await open({ request, dataset });
  const compare = async () => {
    const labels = Array.from(document.querySelectorAll("label"));
    const box = labels.find((item) => item.textContent?.trim() === "Compare several models")?.querySelector("input");
    assert.ok(box);
    await act(async () => box.click());
  };
  const unused =
    "The repair bev-grid-search is not used while several models are compared. Make one sweep per model to use it.";
  try {
    await until("the filled form", read);
    assert.ok(!page().includes(unused));
    await compare();
    assert.ok(page().includes(unused));
    assert.ok(!page().includes("Repair method (optional)"));
    await compare();
    assert.ok(!page().includes(unused));
    assert.equal(value("Repair method (optional)"), "bev-grid-search");
  } finally {
    await close();
  }
});

test("what could not be filled in is said, and nothing is guessed", async () => {
  const close = await open({ request: { ...request, scene_id: "elsewhere" }, dataset });
  const next = async (change: Partial<StudioRequest>, from: StudioAsk["dataset"], says: string) => {
    await send({ request: { ...request, ...change }, dataset: from });
    await until(says, () => read() && banner().includes(says));
  };
  try {
    await until("the unknown scene", () => read() && banner().includes("is not indexed in this app with this scene"));
    assert.ok(banner().includes("start again from the fault studio."));
    assert.equal(value("Prepared scenes folder"), "");
    assert.equal(value(OFFSET), "1.5", "the faults are filled in all the same");
    await next({ scene_id: "elsewhere" }, null, "No dataset indexed in this app has this scene.");
    await next({ scene_id: "stale" }, dataset, "This scene is not prepared on the cluster: prepare it in the dataset view");
    assert.equal(value("Prepared scenes folder"), "");
    await next({ model: "gone" }, dataset, "The cluster's list has no model fake/gone: choose another below, or install it there.");
    assert.deepEqual([value("Plugin"), value("Model")], ["", ""]);
    await next({ plugin: null, model: null, repair: null }, dataset, "Choose the plugin and the model below.");
    await next(
      { scene_id: "elsewhere", model: "images" },
      { ...dataset, raw_root: "" },
      "This model reads the raw files, and the raw data folder of this dataset is not known: type it below.",
    );
    scenesError = "ssh: connection refused.";
    modelsError = "ssh: timed out";
    await next({}, dataset, "The scene's folder was not read: ssh: connection refused. Type the prepared scenes folder below.");
    assert.ok(banner().includes("The cluster's models were not read: ssh: timed out. Choose Read the cluster's models to try again."));
    assert.ok(!button("Read the cluster's models").disabled);

    // A scene that is not indexed still says its server; its raw folder belongs to that one only.
    scenesError = "";
    modelsError = "";
    await change("GPU request (optional)", "gpu:1");
    const away = { profile_id: "server-2", cache: "/home/tester/results/new/test", raw_root: "/data/new" };
    await next({ scene_id: "elsewhere", model: "images" }, away, "is not indexed in this app with this scene");
    assert.deepEqual([value("Server"), value("Model")], ["server-2", "images"]);
    assert.equal(called("list_pipeline_options").at(-1)?.args.profileId, "server-2");
    assert.equal(value("Raw data folder (optional)"), "/data/new");
    assert.equal(value("GPU request (optional)"), "", "it was for the server before");
    await next(
      { scene_id: "elsewhere", model: "images" },
      { ...away, profile_id: "removed" },
      "the raw data folder of this dataset is not known",
    );
    assert.deepEqual([value("Server"), value("Raw data folder (optional)")], ["server-2", ""]);
  } finally {
    scenesError = "";
    modelsError = "";
    await close();
  }
});

test("the note closes, and a page opened again is filled in again only while the request is open", async () => {
  let close = await open({ request, dataset });
  try {
    await until("the filled form", read);
    await change(OFFSET, "0, 1.5");
    await close();
    // The form went with the page, and the request is still open.
    close = await open(null);
    await until("the form again", () => read() && value(OFFSET) === "1.5");
    assert.equal(value("Model"), "default");
    await change(OFFSET, "0, 1.5");
    await click("Close this note");
    assert.equal(banner(), "");
    assert.equal(value(OFFSET), "0, 1.5", "the form stays");
    assert.equal(document.activeElement?.getAttribute("aria-label"), "Sweep", "the focus is not lost");
    assert.equal(sweepAsk.isOpen(), false);
    await close();
    close = await open(null);
    await settle();
    assert.equal(banner(), "");
    assert.ok(!page().includes(OFFSET));
    assert.ok(page().includes("To vary a fault of one agent, set it in the viewer's Fault studio"));
  } finally {
    await close();
  }
});
