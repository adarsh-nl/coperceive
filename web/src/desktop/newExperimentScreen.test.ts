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
import type { BuiltinPlugin, CodeFacts, PipelineEntry, RunPlan } from "./runPlan.ts";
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

/** The line of a run without a job spec: shown beside the script and in the dialog. */
const JOB_SPEC_NOTE = "no plan-7.job.json written: a <b>value</b> does not fit.";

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

const COMMIT = "0123456789abcdef0123456789abcdef01234567";
const CODE_URL = "https://github.com/example-lab/example-model.git";
const CODE_FOLDER = `/home/tester/results/coperceive-models/github.com/example-lab/example-model/${COMMIT}`;
const RECORDED = "/opt/envs/model/bin/python";
/** The registered code "Bring your own model" lists, cloned and built. */
const ownModel = {
  key: `github.com/example-lab/example-model/${COMMIT}`,
  url: CODE_URL,
  commit: COMMIT,
  package: "example_pkg",
  python: RECORDED,
  setup: "example_pkg/setup.py",
  state: "built",
  report: null,
  folder: CODE_FOLDER,
  cloneCommand: "clone",
  buildCommand: "build",
  problem: null,
  running: null,
};
/** What the desktop shell plans for it: the run line and the code it read on the server. */
const ownCodePlan: Partial<RunPlan> = {
  argv: ["model", "run", "--option", `code_dir=${CODE_FOLDER}`, "--option", "code_package=example_pkg", "--no-recorded-python"],
  plugin_python: "",
  code: { url: CODE_URL, commit: COMMIT, package: "example_pkg", folder: CODE_FOLDER, build: false, interpreter: "manifest" },
};
/**
 * What it returns with the job script. The plan file on the server was changed after the page
 * read it: the script is of that file, so the dialog must say this and not what the page holds.
 */
const ownCodeFacts: CodeFacts = {
  url: CODE_URL,
  commit: COMMIT,
  package: "example_pkg",
  folder: CODE_FOLDER,
  build: true,
  interpreter: "recorded",
  plugin_python: RECORDED,
  allow_partial_weights: false,
  trust_checkpoint_pickle: true,
};
// A test's own plan and server default; the plain ones otherwise.
let planned = plan;
let pythonSetting: string | null = null;
// The job spec the shell renders with the script; none, and the line that says why, otherwise.
let jobSpec: string | null = null;
// While set, get_plugin_python_setting waits for it: code can be chosen before the answer is in.
let holdPython: Promise<void> | null = null;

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
const CHECK_COMMAND = "coperceive model overrides --option 'config_overrides=[...]' --json";
// While set, overrides_check_command waits for it: the dialog can be left before its answer.
let holdCommand: Promise<void> | null = null;
// While set, overrides_check_run waits for it: the steps can be filled in while the check runs.
let holdCheck: Promise<void> | null = null;
// While set, dataset_status waits for it, and with it the filling in of a fault studio request.
let holdScenes: Promise<void> | null = null;
// What the cluster answers to the check; null refuses it.
let overridesAnswer: string | null = null;
// The sha256 of the config in the checkpoint, as that answer states it.
let checkedConfig: string | null = null;

Object.assign(dom.window, { __TAURI_EVENT_PLUGIN_INTERNALS__: { unregisterListener: () => undefined } });
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  transformCallback: (callback: unknown) => callback,
  invoke: async (command: string, args: Record<string, unknown> = {}) => {
    calls.push({ command, args });
    switch (command) {
      case "list_server_profiles":
        return [server, otherServer];
      case "get_plugin_python_setting":
        if (holdPython) await holdPython;
        return pythonSetting;
      case "model_code_list":
        return [ownModel];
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
        if (holdScenes) await holdScenes;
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
        return {
          request: { model: "cobevt-lidar-v2xset", scene_ids: ["s3", "s2"] },
          gres: "gpu:typea:1",
          constraint: null,
          notes: [NOTE],
          overrides_check: overridesAnswer === null ? null : { answer: overridesAnswer, base_sha256: checkedConfig },
        };
      case "overrides_check_command":
        if (holdCommand) await holdCommand;
        return CHECK_COMMAND;
      case "overrides_check_run":
        if (holdCheck) await holdCheck;
        if (overridesAnswer === null) throw "The plugin refused the config overrides: post.score is not a key.";
        return { answer: overridesAnswer, base_sha256: checkedConfig };
      case "build_run_plan":
        return planned;
      case "save_run_plan":
        return { ...planned, saved_path: "/home/tester/results/plans/plan-7.json" };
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
          job_spec: jobSpec,
          job_spec_path: jobSpec ? "/data/results/runs/plan-7/.slurm/plan-7.job.json" : null,
          job_spec_note: jobSpec ? "" : JOB_SPEC_NOTE,
          ...(planned.code ? { code: ownCodeFacts } : {}),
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
    assert.ok((document.body.textContent ?? "").includes(JOB_SPEC_NOTE), "the job spec's line is beside the script");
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
    assert.ok(shown.querySelector('[aria-label="Details"]')?.textContent?.includes(JOB_SPEC_NOTE), text);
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
    assert.ok(text.includes(JOB_SPEC_NOTE) && !text.includes("the run's capsule records them"), text);
    assert.equal(document.activeElement?.textContent, "Cancel");
    const pressEscape = () =>
      act(async () => {
        document.activeElement?.dispatchEvent(
          new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
        );
      });
    await pressEscape();

    // With a job spec the run has a capsule, and the dialog says what it records.
    jobSpec = '{"repair": {"name": "bev-grid-search"}}';
    await change(field("#experiment-walltime"), "00:30:00");
    assert.equal(document.querySelector('pre[aria-label="Experiment job script"]'), null, "another walltime, another script");
    await click(button("Save plan and show the job script"));
    await until("the job script", () => document.querySelector('pre[aria-label="Experiment job script"]') !== null);
    await click(button("Submit job…"));
    const withSpec = dialog()?.textContent ?? "";
    assert.ok(withSpec.includes(jobSpec) && withSpec.includes("the run's capsule records them"), withSpec);

    // Without the faults there is nothing to repair: the fields go, and no repair is sent.
    await pressEscape();
    await click(box("Inject the faults of a recorded fault spec"));
    await checkAgain();
    assert.deepEqual([sent().repair, sent().perturbation], [null, null]);
  } finally {
    jobSpec = null;
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
});

test("an experiment with registered code names it, and the dialog says what its script runs", async () => {
  planned = { ...plan, ...ownCodePlan };
  pythonSetting = "/opt/envs/default/bin/python";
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
    await click(button("Bring your own model…"));
    await until("the registered code", () => (document.body.textContent ?? "").includes(CODE_FOLDER));
    assert.ok(
      !Array.from(document.querySelectorAll("button")).some((item) => item.textContent === "Use this code"),
      "no model is chosen yet, so nothing could take the code",
    );
    await change(field('select[aria-label="Model"]'), "opencood/cobevt-lidar-v2xset");
    await change(field("#experiment-checkpoint"), "/data/checkpoints/cobevt.zip");
    const interpreter = () => field<HTMLInputElement>("#experiment-plugin-python").value;
    assert.equal(interpreter(), pythonSetting);
    await click(button("Use this code"));
    assert.equal(interpreter(), "", "the interpreter recorded with the clone runs it, not the server's default");
    await click(button("Use this code"));
    assert.equal(interpreter(), pythonSetting);
    await click(button("Use this code"));
    await click(box("Use the compiled modules of its build folder"));

    await click(button("Check plan"));
    await until("the checked plan", () => document.querySelector('[aria-label="Plan"]') !== null);
    const input = called("experiment_plan_request").at(-1)?.args.input as {
      experiment: { model: { code: unknown } };
      bindings: Record<string, string>;
      options: string[];
      code: unknown;
    };
    assert.deepEqual(input.code, { url: CODE_URL, commit: COMMIT, package: "example_pkg", python: RECORDED, build: true });
    assert.deepEqual(input.experiment.model.code, {
      forge: "github",
      owner: "example-lab",
      name: "example-model",
      commit: COMMIT,
      package: "example_pkg",
    });
    assert.equal(input.bindings.plugin_python, undefined);
    assert.deepEqual(input.options, [], "pickled objects are never trusted by themselves");

    await click(button("Save plan and show the job script"));
    await until("the job script", () => document.querySelector('pre[aria-label="Experiment job script"]') !== null);
    await click(button("Submit job…"));
    const text = dialog()?.textContent ?? "";
    for (const fact of [
      `Model code: ${CODE_URL} at commit ${COMMIT}.`,
      "Package: example_pkg.",
      `Interpreter: ${RECORDED}, recorded with the clone.`,
      `Compiled modules: used, from the build folder ${CODE_FOLDER}.build.`,
      "Weights: strict;",
      // The form's box is off and the plan file says yes: the dialog shows what the script runs.
      "Pickle: allowed (trust_checkpoint_pickle=true)",
    ]) {
      assert.ok(text.includes(fact), `${fact} in ${text}`);
    }
    assert.ok(!text.includes("loaded without trust_checkpoint_pickle"), text);
    assert.equal(document.activeElement?.textContent, "Cancel");
  } finally {
    planned = plan;
    pythonSetting = null;
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
});

test("config overrides of a run of registered code are checked with that code, and another choice of it needs a new check", async () => {
  planned = { ...plan, ...ownCodePlan };
  overridesAnswer = JSON.stringify({
    format: "coperceive-config-overrides",
    format_version: 1,
    config: "cobevt.zip: config.yaml",
    base_sha256: null,
    overrides: [{ path: ["post"], base: 0.25, value: 0.5 }],
  });
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(NewExperiment));
  });
  const checkedDiff = () => document.querySelector('[aria-label="Checked config overrides"]')?.textContent ?? null;
  const checkOverrides = async () => {
    await click(button("Check overrides on the cluster…"));
    await until("the command", () => dialog()?.querySelector("pre")?.textContent === CHECK_COMMAND);
    const said = dialog()?.textContent ?? "";
    const confirm = Array.from(dialog()?.querySelectorAll("button") ?? []).find(
      (item) => item.textContent === "Check overrides",
    );
    assert.ok(confirm);
    await click(confirm);
    await until("the diff", () => checkedDiff() !== null && dialog() === null);
    return said;
  };
  try {
    calls.length = 0;
    await until("the dataset chooser", () => document.querySelector('select[aria-label="Dataset"]') !== null);
    await change(field('select[aria-label="Dataset"]'), "v2xset|/data/v2xset");
    await until("the scenes", () => document.querySelectorAll("fieldset input[type=checkbox]").length === 3);
    await change(field('select[aria-label="Model"]'), "opencood/cobevt-lidar-v2xset");
    await change(field("#experiment-checkpoint"), "/data/checkpoints/cobevt.zip");
    await click(button("Add override"));
    await change(field('[aria-label="Override 1, key 1 of the path"]'), "post");
    await change(field('[aria-label="Override 1, value"]'), "0.5");
    const words = "The command names the code chosen for this run";
    assert.ok(!(await checkOverrides()).includes(words), "the plugin's own code");

    // The passed check was of the plugin's own code: not of the registered one.
    await click(button("Bring your own model…"));
    await until("the registered code", () => (document.body.textContent ?? "").includes(CODE_FOLDER));
    await click(button("Use this code"));
    assert.equal(checkedDiff(), null);
    assert.ok((await checkOverrides()).includes(words));
    const code = { url: CODE_URL, commit: COMMIT, package: "example_pkg", python: RECORDED, build: false };
    for (const command of ["overrides_check_command", "overrides_check_run"]) {
      assert.deepEqual((called(command).at(-1)?.args.input as { code: unknown } | undefined)?.code, code, command);
    }
    await click(box("Use the compiled modules of its build folder"));
    assert.equal(checkedDiff(), null, "the check ran without the compiled modules");
    await click(button("Check plan"));
    assert.match(field('[role="alert"].is-danger').textContent ?? "", /Check the config overrides on the cluster first/);
    await checkOverrides();

    // Both go into one plan, and the dialog of its job says both.
    await click(button("Check plan"));
    await until("the checked plan", () => document.querySelector('[aria-label="Plan"]') !== null);
    const input = called("experiment_plan_request").at(-1)?.args.input as { code: unknown; config_overrides: string };
    assert.deepEqual(input.code, { ...code, build: true });
    assert.equal(input.config_overrides, '[{"path":["post"],"value":0.5}]');
    await click(button("Save plan and show the job script"));
    await until("the job script", () => document.querySelector('pre[aria-label="Experiment job script"]') !== null);
    await click(button("Submit job…"));
    const text = dialog()?.textContent ?? "";
    for (const fact of [
      `Model code: ${CODE_URL} at commit ${COMMIT}.`,
      `Interpreter: ${RECORDED}, recorded with the clone.`,
      "post: 0.25 -> 0.5",
    ]) {
      assert.ok(text.includes(fact), `${fact} in ${text}`);
    }
  } finally {
    planned = plan;
    overridesAnswer = null;
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
});

test("a server default that arrives after the code was chosen leaves the recorded interpreter to run it", async () => {
  pythonSetting = "/opt/envs/default/bin/python";
  let release = () => {};
  holdPython = new Promise<void>((resolve) => {
    release = resolve;
  });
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
    await click(button("Bring your own model…"));
    await until("the registered code", () => (document.body.textContent ?? "").includes(CODE_FOLDER));
    await click(button("Use this code"));
    await act(async () => {
      release();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    const interpreter = () => field<HTMLInputElement>("#experiment-plugin-python").value;
    assert.equal(interpreter(), "", "still the interpreter recorded with the clone");
    // The default was kept for a run without the code.
    await click(button("Use this code"));
    assert.equal(interpreter(), pythonSetting);
  } finally {
    holdPython = null;
    pythonSetting = null;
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

test("config overrides are checked from their own dialog before the plan, and any change makes the check stale", async () => {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(NewExperiment));
  });
  const row = (text: string) => field<HTMLInputElement>(`[aria-label="Override 1${text}"]`);
  const check = () => button("Check overrides on the cluster…");
  const checkedDiff = () => document.querySelector('[aria-label="Checked config overrides"]')?.textContent ?? null;
  const inDialog = (label: string) => {
    const found = Array.from(dialog()?.querySelectorAll("button") ?? []).find((item) => item.textContent === label);
    assert.ok(found, label);
    return found;
  };
  try {
    calls.length = 0;
    await until("the dataset chooser", () => document.querySelector('select[aria-label="Dataset"]') !== null);
    await change(field('select[aria-label="Dataset"]'), "v2xset|/data/v2xset");
    await until("the scenes", () => document.querySelectorAll("fieldset input[type=checkbox]").length === 3);
    await change(field('select[aria-label="Model"]'), "opencood/cobevt-lidar-v2xset");
    await change(field("#experiment-checkpoint"), "/data/checkpoints/cobevt.zip");

    // A row is wrong until it is whole: its problem stands beside it and nothing is sent.
    await click(button("Add override"));
    const step = field('[aria-label="Step 6: Config overrides (optional)"]');
    assert.match(step.textContent ?? "", /Key 1 of the path is empty/);
    assert.equal(check().disabled, true);
    await click(button("Check plan"));
    assert.match(field('[role="alert"].is-danger').textContent ?? "", /Correct the config overrides first\. Override 1/);
    await change(row(", key 1 of the path"), "post");
    await click(button("Add key"));
    await change(row(", key 2 of the path"), "score");
    await change(row(", value"), "0,3");
    assert.match(step.textContent ?? "", /Write a number with a point/);
    // Only the field at fault is announced as invalid, and every field names the problem.
    const announced = () =>
      Array.from(step.querySelectorAll("input")).map((input) => input.getAttribute("aria-invalid"));
    assert.deepEqual(announced(), ["false", "false", "true"]);
    assert.equal(row(", key 1 of the path").getAttribute("aria-describedby"), "override-0-problem");
    // A removed key takes its button along: the focus moves to the last key that stays.
    await click(button("Add key"));
    assert.deepEqual(announced(), ["false", "false", "true", "false"]);
    const removeKey = '[aria-label="Remove key from the end of override 1"]';
    await click(field(removeKey));
    assert.equal(document.activeElement, row(", key 2 of the path"));
    await click(field(removeKey));
    assert.equal(document.querySelector(removeKey), null);
    assert.equal(document.activeElement, row(", key 1 of the path"));
    await click(button("Add key"));
    await change(row(", key 2 of the path"), "score");
    await change(row(", value"), "1.0");
    assert.equal(check().disabled, false);
    await click(button("Check plan"));
    assert.match(field('[role="alert"].is-danger').textContent ?? "", /Check the config overrides on the cluster first/);
    assert.deepEqual([called("experiment_plan_request"), called("overrides_check_run")], [[], []]);

    // The exact command first, the focus on Cancel, which runs nothing.
    await click(check());
    await until("the command", () => dialog()?.querySelector("pre")?.textContent === CHECK_COMMAND);
    assert.equal(document.activeElement?.textContent, "Cancel");
    const [asked] = called("overrides_check_command");
    const sent = asked.args.input as { config_overrides: string };
    assert.equal(sent.config_overrides, '[{"path":["post","score"],"value":1.0}]');
    assert.equal(asked.args.manifest, listing.plugins[0].manifest);
    await click(inDialog("Cancel"));
    assert.deepEqual(called("overrides_check_run"), []);

    // A command that arrives after Cancel does not open the dialog again.
    let release = () => {};
    holdCommand = new Promise((resolve) => (release = resolve));
    await click(check());
    await until("the dialog without its command", () => dialog() !== null && !dialog()?.querySelector("pre"));
    await click(inDialog("Cancel"));
    await act(async () => {
      release();
      await holdCommand;
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    holdCommand = null;
    assert.equal(dialog(), null);

    // A refusal keeps the dialog open with the cluster's reason.
    await click(check());
    await until("the command", () => dialog()?.querySelector("pre")?.textContent === CHECK_COMMAND);
    await click(inDialog("Check overrides"));
    await until("the refusal", () => (dialog()?.textContent ?? "").includes("score is not a key"));
    await click(inDialog("Cancel"));
    assert.equal(checkedDiff(), null);

    overridesAnswer = JSON.stringify({
      format: "coperceive-config-overrides",
      format_version: 1,
      config: "cobevt.zip: config.yaml",
      base_sha256: null,
      overrides: [{ path: ["post", "score"], base: 0.25, value: 0.5 }],
    });
    await click(check());
    await until("the command", () => dialog()?.querySelector("pre")?.textContent === CHECK_COMMAND);
    await click(inDialog("Check overrides"));
    await until("the diff", () => checkedDiff() !== null);
    assert.ok(document.querySelector('[role="status"] [aria-label="Checked config overrides"]'), "announced");
    assert.match(checkedDiff() ?? "", /post\.score: 0\.25 -> 0\.5/);
    assert.equal(called("overrides_check_run").at(-1)?.args.command, CHECK_COMMAND);
    assert.deepEqual(called("overrides_check_run").at(-1)?.args.input, sent);

    // Another checkpoint: the check no longer counts; the same one again: it does.
    await change(field("#experiment-checkpoint"), "/data/checkpoints/other.zip");
    assert.equal(checkedDiff(), null);
    assert.match(step.textContent ?? "", /Not checked yet for these choices/);
    await change(field("#experiment-checkpoint"), "/data/checkpoints/cobevt.zip");
    assert.notEqual(checkedDiff(), null);

    // The confirmation of the job states the diff the plan was let through with.
    await click(button("Check plan"));
    await until("the checked plan", () => document.querySelector('[aria-label="Plan"]') !== null);
    await click(button("Save plan and show the job script"));
    await until("the job script", () => document.querySelector('pre[aria-label="Experiment job script"]') !== null);
    await click(button("Submit job…"));
    const facts = dialog()?.textContent ?? "";
    assert.ok(facts.includes("post.score: 0.25 -> 0.5"), facts);
    assert.ok(facts.includes("a value that the config's own parser computes is refused then"), facts);
    await click(inDialog("Cancel"));

    // A changed row drops the plan, its script and the check; a removed one leaves none to check.
    await change(row(", value"), "0.6");
    assert.equal(document.querySelector('[aria-label="Plan"]'), null);
    assert.equal(checkedDiff(), null);
    await click(field('[aria-label="Remove override 1"]'));
    assert.equal(document.querySelector('[aria-label="Override 1"]'), null);
    assert.equal(document.activeElement?.textContent, "Add override");
    assert.equal((step.textContent ?? "").includes("Not checked yet"), false);
  } finally {
    overridesAnswer = null;
    holdCommand = null;
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
});

test("an experiment file fills the overrides, starts nothing, and its config is held against the check", async () => {
  const parityCase = (
    JSON.parse(readFileSync(new URL("cases.json", fixtures), "utf8")) as {
      cases: { name: string; experiment: Record<string, Record<string, unknown>> }[];
    }
  ).cases.find((item) => item.name === "experiment_config_base_sha256");
  assert.ok(parityCase);
  const sha = "ab".repeat(32);
  const overrides = [
    { path: ["post", "score"], value: 0.5 },
    { path: ["name"], value: "own" },
  ];
  const content = { ...parityCase.experiment, config: { base_sha256: sha, overrides } };

  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(NewExperiment));
  });
  const open = async (name: string, text: string) => {
    const input = field<HTMLInputElement>("#experiment-file");
    Object.defineProperty(input, "files", { value: [new File([text], name)], configurable: true });
    await act(async () => {
      input.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    });
  };
  const section = () => field('[aria-label="Open an experiment file"]');
  const refused = () => section().querySelector('[role="alert"]')?.textContent ?? null;
  const values = () =>
    Array.from(document.querySelectorAll<HTMLInputElement>('[aria-label^="Override "][aria-label$=", value"]')).map((input) => input.value);
  const written = () => document.querySelector('[aria-label="Config of the opened file"]')?.textContent ?? null;
  const runCheck = async () => {
    await click(button("Check overrides on the cluster…"));
    await until("the command", () => dialog()?.querySelector("pre")?.textContent === CHECK_COMMAND);
    const confirm = Array.from(dialog()?.querySelectorAll("button") ?? []).find((item) => item.textContent === "Check overrides");
    assert.ok(confirm);
    await click(confirm);
    await until("the diff", () => document.querySelector('[aria-label="Checked config overrides"]') !== null);
  };
  const answer = (rows: typeof overrides) =>
    JSON.stringify({ config: "cobevt.zip: config.yaml", base_sha256: checkedConfig, overrides: rows.map((row) => ({ ...row, base: 0 })) });
  try {
    await until("the dataset chooser", () => document.querySelector('select[aria-label="Dataset"]') !== null);
    await change(field('select[aria-label="Dataset"]'), "v2xset|/data/v2xset");
    await until("the scenes", () => document.querySelectorAll("fieldset input[type=checkbox]").length === 3);
    await change(field('select[aria-label="Model"]'), "opencood/cobevt-lidar-v2xset");
    await change(field("#experiment-checkpoint"), "/data/checkpoints/cobevt.zip");

    // Reading the file asks the desktop shell for nothing at all.
    calls.length = 0;
    await open("experiment.json", JSON.stringify(content));
    await until("the overrides", () => values().length === 2);
    assert.deepEqual(calls, []);
    assert.deepEqual(values(), ["0.5", "own"]);
    assert.match(written() ?? "", new RegExp(`Written for the config with sha256 ${sha}`));
    assert.match(section().querySelector('[role="status"]')?.textContent ?? "", /Took 2 config overrides from experiment\.json/);
    const listed = () =>
      Array.from(document.querySelectorAll('[aria-label="Not taken from the file"] li')).map((item) => item.textContent);
    const left = listed();
    assert.ok(left.includes("checkpoint.file_name: cobevt.zip"), left.join());
    assert.ok(left.includes('split.scene_ids: ["val03", "val07"]'), left.join());
    assert.ok(!left.some((item) => item?.startsWith("config.")), left.join());
    // This file has no fault, and the page says what a field missing in the list means.
    assert.ok(!left.some((item) => item?.startsWith("fault")), left.join());
    assert.match(section().textContent ?? "", /What is not listed is empty in the file: without fault it has no faults/);

    // A file that is no experiment says why; the form keeps the rows and the config, and the
    // page keeps saying which file they are from and what it did not take of it.
    await open("package.json", '{"name": "web"}');
    await until("the refusal", () => refused() !== null);
    assert.match(refused() ?? "", /^package\.json was not used, and nothing on this page was changed\. It has no field dataset/);
    assert.deepEqual([values(), written() !== null, calls], [["0.5", "own"], true, []]);
    assert.deepEqual(listed(), left);
    assert.match(section().querySelector('[role="status"]')?.textContent ?? "", /from experiment\.json into step 6/);
    assert.match(written() ?? "", /, as experiment\.json says\./);

    // The plan needs the check; one that finds another config says so before the plan does.
    await click(button("Check plan"));
    assert.match(field('[role="alert"].is-danger').textContent ?? "", /Check the config overrides on the cluster first/);
    checkedConfig = "cd".repeat(32);
    overridesAnswer = answer(overrides);
    await runCheck();
    const step = field('[aria-label="Step 6: Config overrides (optional)"]');
    assert.match(step.textContent ?? "", /This is another config than the one the overrides were written for/);
    assert.ok(step.classList.contains("is-current"), "not done");

    // Another checkpoint keeps the config the file names and needs a check of its own.
    await change(field("#experiment-checkpoint"), "/data/checkpoints/right.zip");
    assert.match(step.textContent ?? "", /Not checked yet for these choices/);
    assert.ok(written());
    checkedConfig = sha;
    overridesAnswer = answer(overrides);
    await runCheck();
    assert.ok(!(step.textContent ?? "").includes("another config than"));
    assert.ok(step.classList.contains("is-done"));
    await click(button("Check plan"));
    await until("the checked plan", () => document.querySelector('[aria-label="Plan"]') !== null);
    const sent = called("experiment_plan_request").at(-1)?.args.input as {
      experiment: { config: unknown };
      config_overrides: string;
    };
    // In the order of their paths, as the one text of them has it.
    assert.deepEqual(sent.experiment.config, { base_sha256: sha, overrides: [overrides[1], overrides[0]] });
    assert.equal(sent.config_overrides, '[{"path":["name"],"value":"own"},{"path":["post","score"],"value":0.5}]');

    // An edited value keeps the config; the button lets it go, and so does the last override.
    await change(field('[aria-label="Override 1, value"]'), "0.6");
    assert.ok(written());
    await click(button("Allow any config"));
    assert.equal(written(), null);
    assert.equal(document.activeElement?.textContent, "Add override");
    await open("experiment.json", JSON.stringify(content));
    await until("the file's own value again", () => values()[0] === "0.5" && written() !== null);
    assert.equal(refused(), null, "a file that is taken ends the refusal of the one before");
    await click(field('[aria-label="Remove override 2"]'));
    assert.ok(written());
    await click(field('[aria-label="Remove override 1"]'));
    assert.equal(written(), null);

    // A file that names a config and overrides nothing: the check is still to make, and the
    // step and the summary beside the steps say so in the same words.
    const summary = () =>
      Array.from(document.querySelectorAll("dt")).find((item) => item.textContent === "Config overrides")?.nextElementSibling
        ?.textContent;
    const stepValue = () => step.querySelector(".c-step-value")?.textContent;
    assert.deepEqual([stepValue(), summary(), step.classList.contains("is-done")], ["none", "None", true]);
    const none = { ...parityCase.experiment, config: { base_sha256: sha, overrides: [] } };
    await open("named.json", JSON.stringify(none));
    await until("the named config", () => written() !== null);
    assert.match(written() ?? "", /, as named\.json says\./);
    assert.deepEqual(
      [stepValue(), summary(), step.classList.contains("is-done")],
      ["none, for a named config (not checked)", "None, for a named config (not checked)", false],
    );
    overridesAnswer = answer([]);
    await runCheck();
    assert.deepEqual(
      [stepValue(), summary(), step.classList.contains("is-done")],
      ["none, for a named config (checked)", "None, for a named config (checked)", true],
    );
  } finally {
    overridesAnswer = null;
    checkedConfig = null;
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

test("a fault studio request keeps the config overrides for a new check, and registered code only for the same model", async () => {
  function Shell() {
    useStudioAsks(() => undefined);
    return React.createElement(NewExperiment);
  }
  const dataset = { profile_id: "server-1", cache: `/home/tester/results/${RELATIVE}`, raw_root: "/data/v2xset" };
  const request = { scene_id: "s2", plugin: "opencood", model: "cobevt-lidar-v2xset", spec: FAULT_TEXT, repair: null };
  pythonSetting = "/opt/envs/default/bin/python";
  overridesAnswer = JSON.stringify({
    format: "coperceive-config-overrides",
    format_version: 1,
    config: "cobevt.zip: config.yaml",
    base_sha256: null,
    overrides: [{ path: ["post"], base: 0.25, value: 0.5 }],
  });
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  studioAsked = { request, dataset };
  await act(async () => {
    root.render(React.createElement(Shell));
  });
  const banner = () => document.querySelector('[aria-label="From the fault studio"]')?.textContent ?? "";
  const chosen = () => document.querySelector<HTMLSelectElement>('select[aria-label="Model"]')?.value;
  const interpreter = () => field<HTMLInputElement>("#experiment-plugin-python").value;
  const checkedDiff = () => document.querySelector('[aria-label="Checked config overrides"]')?.textContent ?? null;
  const override = () => field<HTMLInputElement>('[aria-label="Override 1, value"]').value;
  const ask = async (change: object) => {
    studioAsked = { request: { ...request, ...change }, dataset };
    await act(async () => onStudioJob?.());
  };
  const filled = (start: string, model: string) =>
    until(`${start} with ${model}`, () => banner().startsWith(start) && chosen() === `opencood/${model}` && box("s2", "fieldset").checked);
  const confirmCheck = async () => {
    await click(button("Check overrides on the cluster…"));
    await until("the command", () => dialog()?.querySelector("pre")?.textContent === CHECK_COMMAND);
    await click(Array.from(dialog()!.querySelectorAll("button")).find((item) => item.textContent === "Check overrides")!);
  };
  const sent = async () => {
    await click(button("Check plan"));
    await until("the checked plan", () => document.querySelector('[aria-label="Plan"]') !== null);
    return called("experiment_plan_request").at(-1)?.args.input as { code?: unknown; config_overrides: string; perturbation: string | null };
  };
  const code = { url: CODE_URL, commit: COMMIT, package: "example_pkg", python: RECORDED, build: false };
  const refusal = /Check the config overrides on the cluster first/;
  try {
    await filled("Faulted run", "cobevt-lidar-v2xset");
    assert.ok(!banner().includes("config overrides") && !banner().includes("registered code"), banner());
    await change(field("#experiment-checkpoint"), "/data/checkpoints/cobevt.zip");
    await click(button("Bring your own model…"));
    await until("the registered code", () => (document.body.textContent ?? "").includes(CODE_FOLDER));
    await click(button("Use this code"));
    await click(button("Add override"));
    await change(field('[aria-label="Override 1, key 1 of the path"]'), "post");
    await change(field('[aria-label="Override 1, value"]'), "0.5");
    await confirmCheck();
    await until("the diff", () => checkedDiff() !== null && dialog() === null);

    // The clean job of the same model keeps both and says so; the check is asked for again.
    await ask({ spec: null });
    await filled("Clean run", "cobevt-lidar-v2xset");
    assert.deepEqual([override(), checkedDiff(), interpreter()], ["0.5", null, ""]);
    assert.ok(banner().includes("The config overrides of step 6 are not from the fault studio"), banner());
    assert.ok(banner().includes(`The job also imports the registered code chosen here, commit ${COMMIT}.`), banner());
    await click(button("Check plan"));
    assert.match(field('[role="alert"].is-danger').textContent ?? "", refusal);
    await confirmCheck();
    await until("the diff again", () => checkedDiff() !== null && dialog() === null);
    const clean = await sent();
    assert.deepEqual([clean.code, clean.config_overrides, clean.perturbation], [code, '[{"path":["post"],"value":0.5}]', null]);

    // Another model, asked for while a check still runs: its answer comes before the scenes are
    // read, and neither stops the filling nor counts. The code stays behind, and that is said;
    // the overrides wait for their own check.
    let endCheck = () => {};
    holdCheck = new Promise<void>((resolve) => {
      endCheck = resolve;
    });
    let endScenes = () => {};
    holdScenes = new Promise<void>((resolve) => {
      endScenes = resolve;
    });
    await confirmCheck();
    await ask({ model: "fcooper-lidar-opv2v" });
    await until("the other model's request", () => banner().startsWith("Faulted run"));
    await act(async () => {
      endCheck();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    holdCheck = null;
    holdScenes = null;
    endScenes();
    await filled("Faulted run", "fcooper-lidar-opv2v");
    assert.deepEqual([override(), checkedDiff(), interpreter()], ["0.5", null, pythonSetting]);
    assert.ok(banner().includes("The registered code chosen before is left out"), banner());
    assert.ok(!banner().includes("The job also imports"), banner());
    await click(button("Check plan"));
    assert.match(field('[role="alert"].is-danger').textContent ?? "", refusal);
    await confirmCheck();
    await until("the other model's diff", () => checkedDiff() !== null && dialog() === null);
    const other = await sent();
    assert.deepEqual([other.code, other.config_overrides, other.perturbation], [undefined, '[{"path":["post"],"value":0.5}]', FAULT_TEXT]);

    // Chosen again, the code is this model's.
    await click(button("Use this code"));
    assert.ok(!banner().includes("is left out"), banner());

    // A panel without a model list names no model: the code is left out, and the reason holds too.
    await ask({ plugin: null, model: null });
    await until("the request without a model", () => banner().includes("is left out") && chosen() === "");
    assert.ok(banner().includes("it stays only for a request that names the same model on the same server"), banner());
  } finally {
    pythonSetting = null;
    overridesAnswer = null;
    holdCheck = null;
    holdScenes = null;
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
});

test("a fault studio request leaves out the config an opened file names, and says so", async () => {
  function Shell() {
    useStudioAsks(() => undefined);
    return React.createElement(NewExperiment);
  }
  const dataset = { profile_id: "server-1", cache: `/home/tester/results/${RELATIVE}`, raw_root: "/data/v2xset" };
  const request = { scene_id: "s2", plugin: "opencood", model: "cobevt-lidar-v2xset", spec: FAULT_TEXT, repair: null };
  const parityCase = (
    JSON.parse(readFileSync(new URL("cases.json", fixtures), "utf8")) as {
      cases: { name: string; experiment: Record<string, unknown> }[];
    }
  ).cases.find((item) => item.name === "experiment_config_base_sha256");
  assert.ok(parityCase);
  const sha = "ab".repeat(32);
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  studioAsked = { request, dataset };
  await act(async () => {
    root.render(React.createElement(Shell));
  });
  const banner = () => document.querySelector('[aria-label="From the fault studio"]')?.textContent ?? "";
  const chosen = () => document.querySelector<HTMLSelectElement>('select[aria-label="Model"]')?.value;
  const ticked = () => document.querySelectorAll("fieldset input[type=checkbox]:checked").length;
  const written = () => document.querySelector('[aria-label="Config of the opened file"]')?.textContent ?? null;
  const open = async (name: string, overrides: object[]) => {
    const text = JSON.stringify({ ...parityCase.experiment, config: { base_sha256: sha, overrides } });
    const input = field<HTMLInputElement>("#experiment-file");
    Object.defineProperty(input, "files", { value: [new File([text], name)], configurable: true });
    await act(async () => {
      input.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    });
    await until(`the config of ${name}`, () => (written() ?? "").includes(`${sha}, as ${name} says.`));
  };
  const ask = async (change: object) => {
    studioAsked = { request: { ...request, ...change }, dataset };
    await act(async () => onStudioJob?.());
  };
  const plannedConfig = async () => {
    await click(button("Check plan"));
    await until("the checked plan", () => document.querySelector('[aria-label="Plan"]') !== null);
    const sent = called("experiment_plan_request").at(-1)?.args.input as { experiment: { config: unknown } };
    return sent.experiment.config;
  };
  try {
    await until("the first request", () => chosen() === "opencood/cobevt-lidar-v2xset" && ticked() === 1);
    await change(field("#experiment-checkpoint"), "/data/checkpoints/cobevt.zip");
    await open("experiment.json", [{ path: ["post"], value: 0.5 }]);
    assert.ok(!banner().includes("is left out"), banner());

    // Another model of the studio: the file's overrides stay, its config does not, and both are said.
    await ask({ model: "fcooper-lidar-opv2v" });
    await until("the other model", () => chosen() === "opencood/fcooper-lidar-opv2v" && ticked() === 1);
    assert.equal(field<HTMLInputElement>('[aria-label="Override 1, value"]').value, "0.5");
    assert.equal(written(), null);
    assert.ok(banner().includes("The config that experiment.json names is left out"), banner());
    assert.ok(banner().includes("The config overrides of step 6 are not from the fault studio"), banner());

    // The model's checkpoint has another config: its check passes, and so does the plan.
    await change(field("#experiment-checkpoint"), "/data/checkpoints/fcooper.zip");
    checkedConfig = "cd".repeat(32);
    overridesAnswer = JSON.stringify({
      config: "fcooper.zip: config.yaml",
      base_sha256: checkedConfig,
      overrides: [{ path: ["post"], base: 0.25, value: 0.5 }],
    });
    await click(button("Check overrides on the cluster…"));
    await until("the command", () => dialog()?.querySelector("pre")?.textContent === CHECK_COMMAND);
    await click(Array.from(dialog()!.querySelectorAll("button")).find((item) => item.textContent === "Check overrides")!);
    await until("the diff", () => document.querySelector('[aria-label="Checked config overrides"]') !== null);
    const step = field('[aria-label="Step 6: Config overrides (optional)"]');
    assert.ok(!(step.textContent ?? "").includes("another config than"), step.textContent ?? "");
    assert.ok(step.classList.contains("is-done"));
    assert.deepEqual(await plannedConfig(), { base_sha256: null, overrides: [{ path: ["post"], value: 0.5 }] });

    // A file opened after the request is the user's own choice again. One without overrides
    // shows no row that would give its config away: the next request names it all the same.
    await open("named.json", []);
    assert.ok(!banner().includes("is left out"), banner());
    await ask({ plugin: null, model: null });
    await until("the request without a model", () => chosen() === "" && ticked() === 1);
    assert.ok(banner().includes("The config that named.json names is left out"), banner());
    assert.ok(!banner().includes("The config overrides of step 6"), banner());
    await change(field('select[aria-label="Model"]'), "opencood/cobevt-lidar-v2xset");
    assert.equal(written(), null);
    const checks = called("overrides_check_run").length;
    overridesAnswer = null;
    assert.deepEqual(await plannedConfig(), { base_sha256: null, overrides: [] });
    assert.equal(called("overrides_check_run").length, checks, "nothing is left to check");
  } finally {
    overridesAnswer = null;
    checkedConfig = null;
    await act(async () => {
      root.unmount();
    });
    host.remove();
  }
});
