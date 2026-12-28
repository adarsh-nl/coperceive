// SPDX-License-Identifier: Apache-2.0
/**
 * New experiment: the chooser chain from a dataset the app has indexed to a submitted job.
 *
 * The screen is rendered in jsdom and every desktop command is answered here, so each call
 * and its arguments are on record: the datasets come from the app's own scene index cache,
 * the scenes from `dataset_status`, the models from the cluster's model list (the plan parity
 * fixture's real OpenCOOD listing), the presets from `list_eval_presets`. The experiment the
 * screen sends to `experiment_plan_request` is checked field by field, the mapping's notes
 * are shown before submit and in the shared confirmation dialog, which opens on Cancel, and
 * the job is submitted only from that dialog. Names, paths and hashes are made up.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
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
const { default: NewExperiment } = await import("./NewExperiment.tsx");
const { useStudioAsks } = await import("./studioJob.ts");
const { emptyProfile } = await import("./hpc.ts");
const { writeCachedIndex } = await import("./indexCache.ts");
import type { ClusterIndexDocument } from "./clusterDatasets.ts";
import type { ServerEntry } from "./hpc.ts";
import type { BuiltinPlugin, PipelineEntry, RunPlan } from "./runPlan.ts";
import type { NotedJob, StudioAsk } from "./studioJob.ts";

const fixtures = new URL("../../../tests/fixtures/plan_parity/", import.meta.url);
const listing = JSON.parse(readFileSync(new URL("model_list_no_raw.json", fixtures), "utf8")) as {
  plugins: BuiltinPlugin[];
};
const FAULT_TEXT = (
  JSON.parse(readFileSync(new URL("cases.json", fixtures), "utf8")) as {
    cases: { name: string; perturbation?: string }[];
  }
).cases.find((item) => item.name === "experiment_fault_v2")?.perturbation as string;

const server: ServerEntry = {
  id: "server-1",
  schema_version: 1,
  profile: { ...emptyProfile("Cluster A"), results_root: "/home/tester/results", scheduler: "slurm" },
  discovered: null,
  ssh: null,
} as ServerEntry;

const otherServer: ServerEntry = { ...server, id: "server-2", profile: { ...server.profile, name: "Cluster B" } };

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

const RELATIVE = "coperceive-cache/v2xset/0123456789ab/test";
const index: ClusterIndexDocument = {
  schema: "coperceive-cluster-index-1",
  adapter: "v2xset",
  raw_root: "/data/v2xset",
  split: "test",
  params: { split: "test" },
  licence: null,
  fingerprint: { algorithm: "sha1-mtime-size-v1", digest: "ab", entries: 4, truncated: false },
  cache: { relative_path: RELATIVE },
  scene_count: 4,
  scenes: ["s3", "s1", "s2", "s4"].map((scene_id) => ({
    scene_id,
    sample_count: 72,
    duration_s: 7.2,
    agent_count: 2,
    sensors: { sensors: 2, camera_samples: 0, lidar_samples: 72 },
  })),
  errors: [],
  truncated: false,
  elapsed_ms: 1,
};

// A note only an experiment taken from a capsule would carry (one that states the checkpoint's
// md5); an experiment built on the screen states no hash, so the real mapping notes nothing for
// it. Answered here so that the test sees a note shown before submit and in the dialog.
const NOTE = "checkpoint.md5 is not checked when the app plans the run; coperceive experiment plan on the cluster checks or notes it";
const plan = {
  schema: "coperceive-run-plan-1",
  id: "plan-7",
  profile_id: "server-1",
  profile_name: "Cluster A",
  eval_protocol: "default",
  eval_preset: "coperceive-default-v1",
  evaluate: true,
  time_estimate: "00:20:00",
  partition_max_time: null,
  checks: [{ name: "split", label: "Scenes", ok: true, detail: "2 scenes found", hint: null, duration_ms: 1 }],
  saved_path: null,
} as unknown as RunPlan;
const SCRIPT = "#!/bin/bash\n#SBATCH --job-name=coperceive-run-plan-7\necho '<b>model run</b>'\n";

interface Call {
  command: string;
  args: Record<string, unknown>;
}
const calls: Call[] = [];
// While set, experiment_plan_request waits for it: a choice can change while the mapping runs.
let holdMapping: Promise<void> | null = null;
// What the viewer's fault studio asks for (the shell gives it once), the shell's event for it,
// and the state the job watch reads.
let studioAsked: StudioAsk | null = null;
let onStudioJob: (() => void) | null = null;
let watched: Record<string, unknown> = { state: "pending", queue_reason: "Priority" };
let unreachable = "";
let nextJob = "4242";

Object.assign(dom.window, { __TAURI_EVENT_PLUGIN_INTERNALS__: { unregisterListener: () => undefined } });
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  transformCallback: (callback: unknown) => callback,
  invoke: async (command: string, args: Record<string, unknown> = {}) => {
    calls.push({ command, args });
    switch (command) {
      case "list_server_profiles":
        return [server, otherServer];
      case "get_plugin_python_setting":
        return null;
      case "list_pipeline_options":
        return [pipeline];
      case "list_eval_presets":
        return {
          presets: [
            {
              id: "coperceive-default-v1",
              title: "Coperceive default",
              summary: "",
              sha256: "f".repeat(64),
              approximates: null,
              ranking_scope: "per_frame",
              gt_scope: "connected_union",
              config_sha256: "c".repeat(64),
            },
          ],
          unavailable: null,
        };
      case "dataset_status":
        return {
          schema: "coperceive-cluster-scene-status-1",
          cache_root: `/home/tester/results/${RELATIVE}`,
          adapter: "v2xset",
          raw_root: "/data/v2xset",
          split: "test",
          updated_unix: 1,
          scenes: [
            { scene_id: "s1", state: "ready", reason: null, job_id: null, prepared_unix: 1, scene_dir: "s1" },
            { scene_id: "s2", state: "ready", reason: null, job_id: null, prepared_unix: 1, scene_dir: "s2" },
            { scene_id: "s3", state: "ready", reason: null, job_id: null, prepared_unix: 1, scene_dir: "s3" },
            { scene_id: "s4", state: "stale", reason: "raw changed", job_id: null, prepared_unix: 1, scene_dir: "s4" },
          ],
        };
      case "experiment_plan_request":
        if (holdMapping) await holdMapping;
        return { request: { model: "cobevt-lidar-v2xset", scene_ids: ["s3", "s2"] }, gres: "gpu:typea:1", constraint: null, notes: [NOTE] };
      case "build_run_plan":
        return plan;
      case "save_run_plan":
        return { ...plan, saved_path: "/home/tester/results/plans/plan-7.json" };
      case "preview_submission":
        return {
          plan_id: "plan-7",
          job_name: "coperceive-run-plan-7",
          partition: "gpu-typea",
          walltime: "00:20:00",
          cpus_per_task: 8,
          gres: "gpu:typea:1",
          constraint: null,
          script: SCRIPT,
          preview_hash: "hash-of-render-1",
        };
      case "submit_run_plan":
        return { job_id: nextJob, state: "pending", queue_reason: "Priority", plan_id: "plan-7" };
      case "job_watch_status":
        if (unreachable) throw unreachable;
        return {
          job_id: args.jobId,
          plan_id: "plan-7",
          job_name: "coperceive-run-plan-7",
          elapsed: null,
          time_left: null,
          node: null,
          ...watched,
        };
      case "take_studio_request": {
        const taken = studioAsked;
        studioAsked = null;
        return taken;
      }
      case "record_studio_job":
        return null;
      case "run_evaluation":
        return null;
      case "job_watch_logs":
        return { text: "", truncated: false };
      case "plugin:event|listen":
        if (args.event === "studio-job") onStudioJob = args.handler as () => void;
        return 1;
      case "plugin:event|unlisten":
        return null;
      case "prediction_stream":
        return { offset: 0, size: 0, boxes: 0, sources: [], progress: null, idle: true, latest: null };
      default:
        throw new Error(`unexpected command ${command}`);
    }
  },
};

const called = (command: string) => calls.filter((call) => call.command === command);

function button(label: string): HTMLButtonElement {
  const found = Array.from(document.querySelectorAll("button")).filter((item) => item.textContent === label);
  assert.equal(found.length, 1, `one button labelled ${label}`);
  return found[0];
}

function field<T extends HTMLElement>(selector: string): T {
  const found = document.querySelector<T>(selector);
  assert.ok(found, selector);
  return found;
}

const dialog = () => document.querySelector<HTMLElement>('[role="alertdialog"]');

async function until(what: string, ready: () => boolean): Promise<void> {
  for (let waited = 0; waited < 3000; waited += 10) {
    if (ready()) return;
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  assert.fail(`timed out waiting for ${what}`);
}

async function change(element: HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement, value: string): Promise<void> {
  const prototype =
    element instanceof dom.window.HTMLSelectElement
      ? dom.window.HTMLSelectElement.prototype
      : element instanceof dom.window.HTMLTextAreaElement
        ? dom.window.HTMLTextAreaElement.prototype
        : dom.window.HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(prototype, "value")?.set?.call(element, value);
    element.dispatchEvent(new dom.window.Event(element instanceof dom.window.HTMLSelectElement ? "change" : "input", { bubbles: true }));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function click(target: HTMLElement, times = 1): Promise<void> {
  await act(async () => {
    for (let count = 0; count < times; count += 1) target.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function box(text: string, within = "body"): HTMLInputElement {
  const labels = Array.from(document.querySelectorAll(`${within} label`));
  const label = labels.find((item) => (within === "body" ? (item.textContent ?? "").includes(text) : item.textContent === text));
  const input = label?.querySelector<HTMLInputElement>('input[type="checkbox"]');
  assert.ok(input, `a checkbox labelled ${text}`);
  return input;
}

test.after(() => {
  dom.window.close();
});

test("the chooser chain builds the experiment, shows its notes and submits only from the dialog", async () => {
  writeCachedIndex("server-1", "v2xset", "/data/v2xset", "test", index, 1_700_000_000);
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(NewExperiment));
  });
  try {
    await until("the dataset chooser", () => document.querySelector('select[aria-label="Dataset"]') !== null);
    const datasetChoices = Array.from(field<HTMLSelectElement>('select[aria-label="Dataset"]').options).map((item) => item.textContent);
    assert.deepEqual(datasetChoices, ["Choose a dataset…", "v2xset · /data/v2xset"]);
    await change(field('select[aria-label="Dataset"]'), "v2xset|/data/v2xset");
    // One split indexed: it is chosen, and its prepared scenes are read from the cluster.
    await until("the scenes", () => document.querySelectorAll("fieldset input[type=checkbox]").length === 3);
    assert.deepEqual(called("dataset_status")[0].args, {
      profileId: "server-1",
      adapter: "v2xset",
      rawRoot: "/data/v2xset",
      split: "test",
      cacheRelative: RELATIVE,
    });
    // The ready scenes in the index's order; the stale one is not offered.
    const offered = Array.from(document.querySelectorAll("fieldset label")).map((item) => item.textContent);
    assert.deepEqual(offered, ["s3", "s1", "s2"]);
    await click(box("s1", "fieldset"));

    // The models of the cluster's list, the scenes' own dataset first.
    const model = field<HTMLSelectElement>('select[aria-label="Model"]');
    assert.deepEqual(
      Array.from(model.querySelectorAll("optgroup")).map((group) => group.label),
      ["Trained on v2xset (the scenes' dataset)", "Trained on opv2v"],
    );
    assert.equal(button("Check plan").disabled, true, "no model chosen yet");
    const modelStep = field('[aria-label="Step 4: Model"]');
    assert.ok((modelStep.textContent ?? "").includes("Not done yet."), "a step says in words that it is not done");
    await change(model, "opencood/cobevt-lidar-v2xset");
    assert.ok((modelStep.textContent ?? "").includes("Done."), "and that it is done");
    await change(field("#experiment-checkpoint"), "/data/checkpoints/cobevt.zip");
    assert.equal(box("trust_checkpoint_pickle=true").checked, false, "off by default");
    await click(box("trust_checkpoint_pickle=true"));
    await until("the presets", () => field<HTMLSelectElement>("#experiment-preset").options.length === 2);
    await change(field("#experiment-preset"), "coperceive-default-v1");
    await click(box("Inject the faults of a recorded fault spec"));
    await change(field("#experiment-faults"), FAULT_TEXT);
    assert.match(field("#experiment-faults-help").textContent ?? "", /Faults for one agent: seed=7; agent .*: pose offset \(x 0\.5 m, yaw 10°\)\./);

    await click(button("Check plan"));
    await until("the checked plan", () => document.querySelector('[aria-label="Plan notes"]') !== null);
    const [mapping] = called("experiment_plan_request");
    const input = mapping.args.input as {
      experiment: Record<string, Record<string, unknown>>;
      perturbation: string;
      bindings: Record<string, string>;
      options: string[];
      gres: string | null;
    };
    assert.equal(mapping.args.profileId, "server-1");
    assert.deepEqual(input.experiment.split.scene_ids, ["s3", "s2"]);
    assert.deepEqual(input.experiment.model.key, "cobevt-lidar-v2xset");
    assert.deepEqual(input.experiment.eval, {
      preset: { id: "coperceive-default-v1", sha256: "f".repeat(64) },
      protocol: "default",
      config_sha256: null,
    });
    assert.equal(input.perturbation, FAULT_TEXT, "the recorded text, unchanged");
    assert.deepEqual(input.bindings, {
      scenes: `/home/tester/results/${RELATIVE}`,
      "option-checkpoint": "/data/checkpoints/cobevt.zip",
    });
    assert.deepEqual(input.options, ["trust_checkpoint_pickle=true"]);
    assert.equal(input.gres, null);
    // The mapping's request is what is checked, unchanged.
    assert.deepEqual(called("build_run_plan")[0].args.request, { model: "cobevt-lidar-v2xset", scene_ids: ["s3", "s2"] });
    assert.equal(field('[aria-label="Plan notes"]').textContent, `${NOTE}.`);
    assert.match(field('[aria-label="Plan"]').textContent ?? "", /Passed: Scenes: 2 scenes found/);

    await click(button("Save plan and show the job script"));
    await until("the job script", () => document.querySelector('pre[aria-label="Experiment job script"]') !== null);
    assert.equal(field('pre[aria-label="Experiment job script"]').textContent, SCRIPT);
    const [render] = called("preview_submission");
    assert.deepEqual(render.args, {
      profileId: "server-1",
      planId: "plan-7",
      options: { walltime: "00:20:00", cpus_per_task: null, account: null, qos: null, gres: "gpu:typea:1", constraint: null },
    });
    assert.equal(dialog(), null, "showing the script opens no dialog");
    assert.deepEqual(called("submit_run_plan"), [], "and submits nothing");

    // The dialog: the exact script, the facts and notes, the focus on Cancel; Esc submits nothing.
    const opener = button("Submit job…");
    opener.focus();
    await click(opener);
    let shown = dialog();
    assert.ok(shown);
    assert.equal(shown.querySelector("pre")?.textContent, SCRIPT);
    assert.equal(shown.querySelector("b"), null, "markup in the script is text");
    const text = shown.textContent ?? "";
    assert.ok(text.includes("trust_checkpoint_pickle=true: its pickled objects run as code"), text);
    assert.ok(text.includes(`Note: ${NOTE}.`), text);
    assert.ok(text.includes("Faults for one agent: seed=7; agent"), text);
    assert.ok(text.includes("pose offset (x 0.5 m, yaw 10°)"), "what the fault injects, in words");
    assert.ok(text.includes("Checkpoint: cobevt.zip. Its size and hashes are not checked"), text);
    assert.equal(document.activeElement?.textContent, "Cancel");
    await act(async () => {
      document.activeElement?.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
      );
    });
    assert.equal(dialog(), null);
    assert.deepEqual(called("submit_run_plan"), []);
    assert.equal(document.activeElement, opener);

    await click(button("Submit job…"));
    shown = dialog();
    assert.ok(shown);
    const confirm = Array.from(shown.querySelectorAll("button")).find((item) => item.textContent === "Submit job");
    assert.ok(confirm);
    await click(confirm, 2);
    await until("the dialog to close", () => dialog() === null);
    assert.equal(called("submit_run_plan").length, 1, "a double click submits one job");
    assert.deepEqual(called("submit_run_plan")[0].args, {
      profileId: "server-1",
      planId: "plan-7",
      options: { walltime: "00:20:00", cpus_per_task: null, account: null, qos: null, gres: "gpu:typea:1", constraint: null },
      previewHash: "hash-of-render-1",
      confirmed: true,
    });
    await until("Job watch", () => document.querySelector('[aria-label="Job watch"]') !== null);
    assert.match(document.body.textContent ?? "", /Submitted as job 4242/);

    // A changed choice drops the plan and its script, so nothing stale can be submitted; Job
    // watch keeps following the job that was submitted.
    await click(box("s3", "fieldset"));
    assert.equal(document.querySelector('pre[aria-label="Experiment job script"]'), null);
    assert.equal(document.querySelector('[aria-label="Plan notes"]'), null);
    assert.ok(document.querySelector('[aria-label="Job watch"]'));

    // Another server chosen: Job watch still follows the job on the server it was sent to.
    await change(field('select[aria-label="Server"]'), "server-2");
    await until("the other server's model list", () => called("list_pipeline_options").length === 2);
    assert.ok(document.querySelector('[aria-label="Job watch"]'));
    const watched = called("job_watch_status");
    assert.ok(watched.length > 0);
    assert.deepEqual([...new Set(watched.map((call) => call.args.profileId))], ["server-1"]);
  } finally {
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
});

test("a repair method and its options are sent beside the experiment and said in the dialog", async () => {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(NewExperiment));
  });
  const sent = () => called("experiment_plan_request").at(-1)?.args.input as { perturbation: string | null; repair: unknown };
  const checkAgain = async () => {
    const before = called("experiment_plan_request").length;
    await click(button("Check plan"));
    await until("the checked plan", () => document.querySelector('[aria-label="Plan"]') !== null);
    assert.equal(called("experiment_plan_request").length, before + 1);
  };
  try {
    await until("the dataset chooser", () => document.querySelector('select[aria-label="Dataset"]') !== null);
    await change(field('select[aria-label="Dataset"]'), "v2xset|/data/v2xset");
    await until("the scenes", () => document.querySelectorAll("fieldset input[type=checkbox]").length === 3);
    await change(field('select[aria-label="Model"]'), "opencood/cobevt-lidar-v2xset");
    await change(field("#experiment-checkpoint"), "/data/checkpoints/cobevt.zip");
    const summary = () => [...document.querySelectorAll("dl.c-pairs dt")].map((term) => term.textContent);
    assert.equal(document.querySelector("#experiment-repair"), null, "no repair without a fault spec");
    assert.ok(summary().includes("Faults") && !summary().includes("Repair"), String(summary()));
    await click(box("Inject the faults of a recorded fault spec"));
    await change(field("#experiment-faults"), FAULT_TEXT);
    assert.ok(summary().includes("Repair"), "the summary names the repair beside the faults");

    // Left empty: no repair. The built-in method is offered by name.
    assert.equal(field<HTMLOptionElement>("#experiment-repair-names option").value, "bev-grid-search");
    await checkAgain();
    assert.equal(sent().repair, null);

    // An option without the method is refused before anything is sent, and a change drops the plan.
    await click(button("Add repair option"));
    assert.equal(document.querySelector('[aria-label="Plan"]'), null);
    await change(field('[aria-label="Repair option 1 name"]'), "cell_m");
    await change(field('[aria-label="Repair option 1 value"]'), "-0.5 $HOME");
    const asked = called("experiment_plan_request").length;
    await click(button("Check plan"));
    assert.match(field('[role="alert"]').textContent ?? "", /^Enter the repair method the options are for/);
    assert.equal(called("experiment_plan_request").length, asked);

    await change(field("#experiment-repair"), "bev-grid-search");
    await click(button("Add repair option"));
    await change(field('[aria-label="Repair option 2 name"]'), "window_m");
    await click(field('[aria-label="Remove repair option 2"]'));
    assert.equal(document.querySelector('[aria-label="Repair option 2"]'), null);
    await checkAgain();
    assert.deepEqual(sent().repair, { name: "bev-grid-search", options: ["cell_m=-0.5 $HOME"] });
    assert.equal(sent().perturbation, FAULT_TEXT);

    await click(button("Save plan and show the job script"));
    await until("the job script", () => document.querySelector('pre[aria-label="Experiment job script"]') !== null);
    await click(button("Submit job…"));
    const text = dialog()?.textContent ?? "";
    assert.ok(text.includes("Repair: bev-grid-search corrects the faulted poses before the model sees them, with cell_m=-0.5 $HOME."), text);
    assert.ok(text.includes("A repaired run has no capsule"), text);
    assert.equal(document.activeElement?.textContent, "Cancel");

    // Without the faults there is nothing to repair: the fields go, and no repair is sent.
    await act(async () => {
      document.activeElement?.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
      );
    });
    await click(box("Inject the faults of a recorded fault spec"));
    await checkAgain();
    assert.deepEqual([sent().repair, sent().perturbation], [null, null]);
  } finally {
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
});

test("a choice changed while the plan is being checked drops the result of the earlier choices", async () => {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(NewExperiment));
  });
  try {
    await until("the dataset chooser", () => document.querySelector('select[aria-label="Dataset"]') !== null);
    await change(field('select[aria-label="Dataset"]'), "v2xset|/data/v2xset");
    await until("the scenes", () => document.querySelectorAll("fieldset input[type=checkbox]").length === 3);
    await change(field('select[aria-label="Model"]'), "opencood/cobevt-lidar-v2xset");
    await change(field("#experiment-checkpoint"), "/data/checkpoints/cobevt.zip");
    const mapped = called("experiment_plan_request").length;
    const built = called("build_run_plan").length;
    let release = () => {};
    holdMapping = new Promise<void>((resolve) => {
      release = resolve;
    });
    await click(button("Check plan"));
    await until("the mapping to be asked", () => called("experiment_plan_request").length === mapped + 1);
    // The user unticks a scene while the mapping still runs; then its answer arrives.
    await click(box("s1", "fieldset"));
    holdMapping = null;
    release();
    await until("the earlier plan to be built", () => called("build_run_plan").length === built + 1);
    await until("Check plan to be free again", () => button("Check plan").disabled === false);
    assert.equal(document.querySelector('[aria-label="Plan"]'), null, "no plan of the earlier choices");
    assert.equal(document.querySelector('pre[aria-label="Experiment job script"]'), null);

    // Checked again, the plan is the current choices'.
    await click(button("Check plan"));
    await until("the checked plan", () => document.querySelector('[aria-label="Plan"]') !== null);
    const last = called("experiment_plan_request").at(-1)?.args.input as { experiment: { split: { scene_ids: string[] } } };
    assert.deepEqual(last.experiment.split.scene_ids, ["s3", "s2"]);
  } finally {
    holdMapping = null;
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
});

test("a fault studio request fills the steps in; its job is noted only once the user confirms it", async () => {
  const shown: number[] = [];
  function Shell() {
    useStudioAsks(() => shown.push(1));
    return React.createElement(NewExperiment);
  }
  const request = { scene_id: "s2", plugin: "opencood", model: "cobevt-lidar-v2xset", spec: FAULT_TEXT, repair: "bev-grid-search" };
  const dataset = { profile_id: "server-1", cache: `/home/tester/results/${RELATIVE}`, raw_root: "/data/v2xset" };
  studioAsked = { request, dataset };
  const started = Date.now();
  // Every note says when its state was read; that time is checked here and then left out.
  const noted = () =>
    called("record_studio_job").map((call) => {
      const { read_at, ...note } = call.args.job as NotedJob;
      assert.ok(read_at >= started && read_at <= Date.now(), String(read_at));
      return note;
    });
  const submits = called("submit_run_plan").length;
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(Shell));
  });
  const ticked = () => ["s3", "s1", "s2"].filter((id) => box(id, "fieldset").checked);
  const submitFromDialog = async () => {
    await click(button("Check plan"));
    await until("the checked plan", () => document.querySelector('[aria-label="Plan"]') !== null);
    await click(button("Save plan and show the job script"));
    await until("the script", () => document.querySelector('pre[aria-label="Experiment job script"]') !== null);
    await click(button("Submit job…"));
    const open = dialog();
    assert.ok(open);
    assert.equal(document.activeElement?.textContent, "Cancel", "Cancel has the focus");
    assert.ok((open.textContent ?? "").includes(SCRIPT), "the exact script is in the dialog");
    return open;
  };
  try {
    await until("the model", () => document.querySelector<HTMLSelectElement>('select[aria-label="Model"]')?.value === "opencood/cobevt-lidar-v2xset");
    assert.deepEqual(shown, [1], "the screen is brought forward once");
    assert.equal(field<HTMLSelectElement>('select[aria-label="Dataset"]').value, "v2xset|/data/v2xset");
    assert.deepEqual(ticked(), ["s2"], "only the scene on screen");
    assert.equal(field<HTMLTextAreaElement>("#experiment-faults").value, FAULT_TEXT);
    assert.equal(field<HTMLInputElement>("#experiment-repair").value, "bev-grid-search");
    const banner = () => document.querySelector('[aria-label="From the fault studio"]')?.textContent ?? "";
    assert.match(banner(), /^Faulted run from the fault studio, scene s2\. .* Nothing is submitted until you confirm the job script\.$/);

    // Agents belong to a scene: with a second scene the step says what coperceive will refuse.
    const refusal = "coperceive refuses the whole job before the model starts";
    assert.ok(!(document.body.textContent ?? "").includes(refusal));
    await click(box("s1", "fieldset"));
    assert.ok((field('[aria-label="Step 3: Scenes"]').textContent ?? "").includes(refusal));
    assert.equal(banner(), "", "with other scenes the steps are no longer the request's");
    await click(box("s1", "fieldset"));

    await change(field("#experiment-checkpoint"), "/data/checkpoints/cobevt.zip");
    const open = await submitFromDialog();
    const input = called("experiment_plan_request").at(-1)?.args.input as Record<string, any>;
    assert.deepEqual([input.experiment.split.scene_ids, input.perturbation, input.repair], [["s2"], FAULT_TEXT, { name: "bev-grid-search", options: [] }]);
    // Nothing is submitted or noted before the confirmation, and nothing after Cancel.
    await click(Array.from(open.querySelectorAll("button")).find((item) => item.textContent === "Cancel")!);
    assert.equal(dialog(), null);
    assert.deepEqual([called("submit_run_plan").length, noted().length], [submits, 0]);

    await click(button("Submit job…"));
    await click(Array.from(dialog()!.querySelectorAll("button")).find((item) => item.textContent === "Submit job")!);
    await until("the first note", () => noted().length > 0);
    assert.equal(called("submit_run_plan").length, submits + 1);
    // The dataset is the one the viewer has open: the shell compares the two word for word.
    const read = { profile_id: dataset.profile_id, cache: dataset.cache };
    const note = { request, dataset: read, repair_options: [], job_id: "4242", plan_id: "plan-7", server_name: "Cluster A", followed: true };
    assert.deepEqual(noted()[0], { ...note, state: "pending", queue_reason: "Priority", exit_code: null });

    // A read that fails is noted as such, with the last state, until one works again.
    unreachable = "ssh: connection refused";
    await click(button("Refresh now"));
    await until("the failed read", () => noted().at(-1)?.followed === false);
    assert.deepEqual(noted().at(-1), { ...note, state: "pending", queue_reason: "Priority", exit_code: null, followed: false });
    unreachable = "";
    await click(button("Refresh now"));
    await until("the next read", () => noted().at(-1)?.followed === true);

    // Every state the job watch reads is noted; no second poller asks for it.
    watched = { state: "failed", queue_reason: null, exit_code: 5 };
    await click(button("Refresh now"));
    await until("the failed state", () => noted().at(-1)?.state === "failed");
    assert.deepEqual(noted().at(-1), { ...note, state: "failed", queue_reason: null, exit_code: 5 });

    // The clean run next: the same screen, the checkpoint kept, no faults; the first job stays watched.
    studioAsked = { request: { ...request, spec: null, repair: null }, dataset };
    await act(async () => onStudioJob?.());
    await until("the clean request", () => banner().startsWith("Clean run from the fault studio, scene s2."));
    await until("the model again", () => field<HTMLSelectElement>('select[aria-label="Model"]').value === "opencood/cobevt-lidar-v2xset");
    assert.equal(box("Inject the faults of a recorded fault spec").checked, false);
    assert.equal(field<HTMLInputElement>("#experiment-checkpoint").value, "/data/checkpoints/cobevt.zip");
    nextJob = "4243";
    watched = { state: "running", queue_reason: null };
    assert.match(banner(), /The steps below are filled in from it\./);
    const again = await submitFromDialog();
    await click(Array.from(again.querySelectorAll("button")).find((item) => item.textContent === "Submit job")!);
    await until("the clean job's note", () => noted().at(-1)?.job_id === "4243" && noted().at(-1)?.state === "running");
    assert.deepEqual(noted().at(-1)?.request, { ...request, spec: null, repair: null });
    assert.equal(document.querySelectorAll('[aria-label="Job watch"]').length, 2);
    assert.equal(banner(), "", "submitted: the request is done");

    // What the app cannot fill in is said, and nothing is guessed.
    studioAsked = { request: { ...request, scene_id: "elsewhere" }, dataset };
    await act(async () => onStudioJob?.());
    await until("the unknown scene", () => banner().includes("The dataset the viewer shows is not indexed in this app with this scene"));
    assert.ok(!banner().includes("The steps below are filled in from it."));
    studioAsked = { request: { ...request, scene_id: "elsewhere" }, dataset: null };
    await act(async () => onStudioJob?.());
    await until("the unknown scene again", () => banner().includes("No dataset indexed in this app has this scene."));
    studioAsked = { request: { ...request, scene_id: "s4", model: "gone" }, dataset };
    await act(async () => onStudioJob?.());
    await until("the stale scene", () => banner().includes("This scene is not prepared on the cluster"));
    assert.ok(banner().includes("The cluster's list has no model opencood/gone"));
    assert.deepEqual(ticked(), []);
  } finally {
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
  // The screen closed over a running job: its last note says that nothing follows it any more.
  const last = noted().filter((note) => note.job_id === "4243").at(-1);
  assert.deepEqual([last?.state, last?.followed], ["running", false]);
});

test("the consent to load pickled objects never passes to a model it was not given for", async () => {
  function Shell() {
    useStudioAsks(() => undefined);
    return React.createElement(NewExperiment);
  }
  const dataset = { profile_id: "server-1", cache: `/home/tester/results/${RELATIVE}`, raw_root: "/data/v2xset" };
  const request = { scene_id: "s2", plugin: "opencood", model: "cobevt-lidar-v2xset", spec: FAULT_TEXT, repair: null };
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  studioAsked = { request, dataset };
  await act(async () => {
    root.render(React.createElement(Shell));
  });
  const banner = () => document.querySelector('[aria-label="From the fault studio"]')?.textContent ?? "";
  const chosen = () => document.querySelector<HTMLSelectElement>('select[aria-label="Model"]')?.value;
  const trust = () => box("trust_checkpoint_pickle=true");
  const ask = async (change: object, model: string) => {
    studioAsked = { request: { ...request, ...change }, dataset };
    await act(async () => onStudioJob?.());
    await until(`the model ${model}`, () => studioAsked === null && banner() !== "" && chosen() === `opencood/${model}` && box("s2", "fieldset").checked);
  };
  try {
    await until("the model", () => chosen() === "opencood/cobevt-lidar-v2xset");
    assert.equal(trust().checked, false);
    await click(trust());
    // The clean job of the same model on the same server keeps it, as it keeps the checkpoint.
    await ask({ spec: null }, "cobevt-lidar-v2xset");
    assert.equal(trust().checked, true);
    // Another model does not get it, and neither does the first one when it is asked for again.
    await ask({ model: "fcooper-lidar-opv2v" }, "fcooper-lidar-opv2v");
    assert.equal(trust().checked, false);
    await change(field("#experiment-checkpoint"), "/data/checkpoints/fcooper.zip");
    await click(button("Check plan"));
    await until("the checked plan", () => document.querySelector('[aria-label="Plan"]') !== null);
    const input = called("experiment_plan_request").at(-1)?.args.input as { experiment: any; options: string[] };
    assert.deepEqual([input.experiment.model.key, input.options], ["fcooper-lidar-opv2v", []]);
    await ask({}, "cobevt-lidar-v2xset");
    assert.equal(trust().checked, false);
    // A request without a model leaves the choice to the user, and the consent with it.
    await click(trust());
    studioAsked = { request: { ...request, plugin: null, model: null }, dataset };
    await act(async () => onStudioJob?.());
    await until("no model", () => banner() !== "" && chosen() === "");
    await change(field('select[aria-label="Model"]'), "opencood/cobevt-lidar-v2xset");
    assert.equal(trust().checked, false);
  } finally {
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
});
