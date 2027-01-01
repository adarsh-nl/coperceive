// SPDX-License-Identifier: Apache-2.0
/**
 * Every action of the app that changes something on a server asks first, in the shared
 * confirmation dialog: cancel a job (job watch and run history), remove the camera previews,
 * prepare one scene or a whole split, and import a custom pipeline's predictions. The screens
 * are rendered in jsdom and a fake desktop shell answers every command, so no scheduler and no
 * server is reached. Each test holds that opening the dialog runs nothing, that it shows the
 * shell's own text, that confirming sends exactly that text (or the hash of that script) once,
 * that a failure stays in the dialog, and where the focus goes. Names and paths are made up.
 */
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import test, { afterEach } from "node:test";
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

type Args = Record<string, unknown>;
type Answer = (args: Args) => unknown;
interface Call {
  command: string;
  args: Args;
}
let calls: Call[] = [];
let answers: Record<string, Answer> = {};
// Both wrapper modules (local.ts and clusterDatasets.ts) end in this one fake shell.
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  invoke: async (command: string, args: Args = {}) => {
    calls.push({ command, args });
    const answer = answers[command];
    if (!answer) throw new Error(`unexpected command ${command}`);
    return await answer(args);
  },
};

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { default: JobWatch } = await import("./JobWatch.tsx");
const { default: RunHistory } = await import("./RunHistory.tsx");
const { ClusterDatasetSettings } = await import("./ClusterDatasetSettings.tsx");
const { default: DatasetView } = await import("./hpc/DatasetView.tsx");
const { _setListenForTesting } = await import("./clusterDatasets.ts");
const { emptyProfile } = await import("./hpc.ts");
import type {
  CameraPreviewsUsage,
  ClusterDetectDocument,
  ClusterIndexDocument,
  ClusterSceneStatusEntry,
  DatasetPreparePreview,
} from "./clusterDatasets.ts";
import type { ServerEntry } from "./hpc.ts";
import type { JobWatchStatus, RunHistoryEntry } from "./runPlan.ts";

/** What the page listens to, by event name, to send it an event as the shell does. */
const listeners = new Map<string, (payload: unknown) => void>();
_setListenForTesting(async (event, handler) => {
  listeners.set(event, handler as (payload: unknown) => void);
  return () => {
    listeners.delete(event);
  };
});

// -- helpers ---------------------------------------------------------------------------

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve: (value: T) => void = () => undefined;
  const promise = new Promise<T>((yes) => {
    resolve = yes;
  });
  return { promise, resolve };
}

async function flush(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function until(what: string, ready: () => boolean): Promise<void> {
  for (let round = 0; round < 300; round += 1) {
    if (ready()) return;
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  assert.fail(`timed out waiting for ${what}`);
}

let unmount: (() => Promise<void>) | null = null;
afterEach(async () => {
  // Also after a failed assertion: a screen's poll timer would keep the process alive.
  await unmount?.();
  unmount = null;
});
test.after(() => {
  _setListenForTesting(null);
  dom.window.close();
});

async function render(screen: React.ReactElement): Promise<HTMLElement> {
  calls = [];
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  await act(async () => {
    root.render(screen);
  });
  return host;
}

const dialog = () => document.querySelector<HTMLElement>('[role="alertdialog"]');
const shownText = () => dialog()?.querySelector("pre")?.textContent ?? null;

function buttons(label: string, inside: boolean): HTMLButtonElement[] {
  return Array.from(document.querySelectorAll("button")).filter(
    (item) => item.textContent?.trim() === label && (dialog()?.contains(item) ?? false) === inside,
  );
}
const onPage = (label: string) => buttons(label, false)[0];
function inDialog(label: string): HTMLButtonElement {
  const found = buttons(label, true);
  assert.equal(found.length, 1, `one button labelled ${label} in the dialog`);
  return found[0];
}

async function click(target: HTMLElement | null | undefined): Promise<void> {
  assert.ok(target, "the button is there");
  await act(async () => {
    target.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function press(key: string): Promise<void> {
  await act(async () => {
    (document.activeElement ?? document.body).dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }),
    );
  });
}

async function setValue(target: HTMLInputElement | HTMLSelectElement | null, value: string): Promise<void> {
  assert.ok(target, "the field is there");
  const select = target instanceof dom.window.HTMLSelectElement;
  const prototype = select ? dom.window.HTMLSelectElement.prototype : dom.window.HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(prototype, "value")?.set?.call(target, value);
    target.dispatchEvent(new dom.window.Event(select ? "change" : "input", { bubbles: true }));
  });
}

const sent = (command: string) => calls.filter((call) => call.command === command);
/** Every command so far that changes something on the server. */
const changes = () =>
  calls.filter(
    ({ command, args }) =>
      ["cancel_run_job", "dataset_prepare_submit", "open_predictions"].includes(command) ||
      (command === "dataset_previews" && args.removeCommand !== null),
  );

/** Presses the button that asks, and waits for the text. */
async function ask(opener: string, text: string): Promise<void> {
  await until(`a usable button ${opener}`, () => onPage(opener)?.disabled === false);
  await click(onPage(opener));
  await until("the text in the dialog", () => shownText() !== null);
  assert.equal(shownText(), text, "the text exactly as the shell gave it");
}

/**
 * What holds for every dialog here: opening it runs nothing and starts on Cancel, Esc runs
 * nothing and gives the focus back, and neither does the second click of a double click. Ends
 * with the dialog open and nothing confirmed.
 */
async function asksFirst(opener: string, text: string, confirm: string): Promise<void> {
  await ask(opener, text);
  assert.equal(document.activeElement, inDialog("Cancel"), "the focus starts on Cancel");
  assert.deepEqual(changes(), [], "opening the dialog runs nothing");
  await press("Escape");
  assert.equal(dialog(), null, "Esc closes the dialog");
  assert.equal(document.activeElement, onPage(opener), "the focus is back on the button that opened it");
  await ask(opener, text);
  await act(async () => {
    inDialog(confirm).dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, cancelable: true, detail: 2 }));
  });
  assert.ok(dialog(), "the dialog still asks");
  assert.deepEqual(changes(), [], "nothing ran");
}

/** Confirms, by a button that is pressed twice at once. */
async function confirmTwice(label: string): Promise<void> {
  const confirm = inDialog(label);
  await act(async () => {
    confirm.click();
    confirm.click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

/** After a failed action: the reason is in the dialog, the focus is on Cancel, nothing can be confirmed again. */
async function staysFailed(label: string, text: string, reason: RegExp): Promise<void> {
  await until("the reason", () => dialog()?.querySelector('[role="alert"]') !== null);
  assert.match(dialog()?.querySelector('[role="alert"]')?.textContent ?? "", reason);
  assert.equal(shownText(), text, "the dialog keeps the text it asked about");
  assert.equal(document.activeElement, inDialog("Cancel"));
  assert.equal(inDialog(label).disabled, true);
  await click(inDialog(label));
  assert.equal(changes().length, 1, "it ran once");
}

// The shell rejects with plain strings, as Tauri does.
const refuse = (reason: string) => () => Promise.reject(reason);

const SERVER = {
  id: "server-1",
  schema_version: 1,
  profile: { ...emptyProfile("Cluster A"), results_root: "/results", scheduler: "slurm" },
  discovered: null,
  ssh: null,
} as ServerEntry;

// -- A. cancel a job -------------------------------------------------------------------

const SCANCEL = "scancel 4242";
const PLAN = "plan-9";
const watchStatus = (state: string): JobWatchStatus =>
  ({
    job_id: "4242",
    plan_id: PLAN,
    job_name: "name",
    state,
    queue_reason: null,
    elapsed: null,
    time_left: null,
    node: null,
  }) as JobWatchStatus;

function watchAnswers(state: string): void {
  answers = {
    job_watch_status: () => watchStatus(state),
    prediction_stream: () => ({ offset: 0, size: 0, boxes: 0, sources: [], progress: null, idle: true, latest: null }),
    run_metrics: () => null,
    get_persistent_state: () => ({}),
    cancel_run_job_command: ({ jobId }) => `scancel ${String(jobId)}`,
    cancel_run_job: () => ({ job_id: "4242", state: "cancelled", queue_reason: null }),
  };
}

const jobWatch = (builtin = true, state = "running") =>
  React.createElement(JobWatch, {
    profileId: "server-1",
    planId: PLAN,
    initialOutcome: { job_id: "4242", state, queue_reason: null, plan_id: PLAN },
    builtin,
    serverName: "Cluster A",
  });
const watchPanel = () => document.querySelector<HTMLElement>('[aria-label="Job watch"]');

test("job watch: Cancel job asks with the command, sends exactly that text once and moves the focus to the panel", async () => {
  watchAnswers("running");
  await render(jobWatch());
  await flush();
  assert.equal(sent("cancel_run_job_command").length, 0, "the text is asked for when the dialog opens, not before");
  assert.equal(document.querySelectorAll('input[type="checkbox"]').length, 0, "no tick box beside the dialog");
  await asksFirst("Cancel job…", SCANCEL, "Stop job");
  const shown = dialog()?.textContent ?? "";
  assert.match(shown, /Stop job 4242\?/);
  assert.match(shown, /On Cluster A, /);
  assert.match(shown, /Plan: plan-9/);
  assert.match(shown, /State: RUNNING/);
  await confirmTwice("Stop job");
  await until("the dialog to close", () => dialog() === null);
  assert.deepEqual(changes(), [
    { command: "cancel_run_job", args: { profileId: "server-1", planId: PLAN, jobId: "4242", command: SCANCEL } },
  ]);
  assert.match(watchPanel()?.textContent ?? "", /CANCELLED/);
  assert.equal(onPage("Cancel job…"), undefined);
  assert.equal(document.activeElement, watchPanel(), "the button is gone, so the panel has the focus");
});

test("job watch: nothing can be confirmed before the command is there, or when it cannot be made", async () => {
  watchAnswers("running");
  const text = deferred<string>();
  answers.cancel_run_job_command = () => text.promise;
  await render(jobWatch());
  await click(onPage("Cancel job…"));
  assert.equal(shownText(), null);
  assert.equal(inDialog("Stop job").disabled, true);
  await act(async () => text.resolve(SCANCEL));
  assert.equal(shownText(), SCANCEL);
  assert.equal(inDialog("Stop job").disabled, false);
  await press("Escape");

  answers.cancel_run_job_command = refuse("The job number is not one Slurm gives");
  await click(onPage("Cancel job…"));
  await until("the reason", () => dialog()?.querySelector('[role="alert"]') !== null);
  assert.match(dialog()?.textContent ?? "", /The job number is not one Slurm gives\. Choose Cancel/);
  assert.equal(inDialog("Stop job").disabled, true);
  assert.deepEqual(changes(), []);
});

test("job watch: a refused cancel stays in the dialog", async () => {
  watchAnswers("running");
  answers.cancel_run_job = refuse("Slurm refused the cancellation: access denied");
  await render(jobWatch());
  await ask("Cancel job…", SCANCEL);
  await click(inDialog("Stop job"));
  await staysFailed("Stop job", SCANCEL, /Slurm refused the cancellation: access denied\. Nothing more runs/);
  await click(inDialog("Cancel"));
  assert.equal(document.activeElement, onPage("Cancel job…"));
});

test("job watch: the job ends while the dialog is open", async () => {
  watchAnswers("running");
  const read = deferred<JobWatchStatus>();
  answers.job_watch_status = () => read.promise;
  await render(jobWatch());
  await ask("Cancel job…", SCANCEL);
  await act(async () => read.resolve(watchStatus("completed")));
  await until("the end of the job", () => onPage("Cancel job…") === undefined);
  assert.equal(shownText(), SCANCEL, "the dialog is still there");
  assert.match(dialog()?.textContent ?? "", /State: COMPLETED/, "and says that the job has ended");
  await press("Escape");
  assert.equal(dialog(), null);
  assert.equal(document.activeElement, watchPanel(), "not left on the page body");
  assert.deepEqual(changes(), []);
});

const runEntry = (changed: Partial<RunHistoryEntry> = {}): RunHistoryEntry => ({
  job_id: "4242",
  plan_id: PLAN,
  state: "running",
  active: true,
  elapsed: "00:03:00",
  time_limit: "00:20:00",
  partition: null,
  started: null,
  ended: null,
  plan_available: true,
  ...changed,
});

function historyAnswers(entry: RunHistoryEntry): void {
  answers = {
    list_server_profiles: () => [SERVER],
    list_run_history: () => [entry],
    cancel_run_job_command: ({ jobId }) => `scancel ${String(jobId)}`,
    cancel_run_job: () => ({ job_id: "4242", state: "cancelled", queue_reason: null }),
  };
}

test("run history: Cancel job asks, sends the text once, and a failed reload does not look like a failed cancel", async () => {
  historyAnswers(runEntry());
  await render(React.createElement(RunHistory));
  await asksFirst("Cancel job…", SCANCEL, "Stop job");
  assert.match(dialog()?.textContent ?? "", /On Cluster A, /);
  answers.list_run_history = refuse("The server did not answer");
  await confirmTwice("Stop job");
  await until("the dialog to close", () => dialog() === null);
  assert.deepEqual(changes(), [
    { command: "cancel_run_job", args: { profileId: "server-1", planId: PLAN, jobId: "4242", command: SCANCEL } },
  ]);
  await until("the reload", () => sent("list_run_history").length === 2);
  await flush();
  assert.match(document.querySelector('[role="alert"]')?.textContent ?? "", /The server did not answer/);
  assert.equal(document.activeElement?.textContent, "Job 4242 was cancelled.", "the outcome has the focus");
  assert.equal(document.activeElement?.getAttribute("role"), "status");
});

test("run history: the focus stays on the outcome when the reload takes the button away", async () => {
  historyAnswers(runEntry());
  await render(React.createElement(RunHistory));
  await ask("Cancel job…", SCANCEL);
  answers.list_run_history = () => [runEntry({ state: "cancelled", active: false })];
  await click(inDialog("Stop job"));
  await until("the reloaded row", () => onPage("Cancel job…") === undefined);
  assert.equal(document.activeElement?.textContent, "Job 4242 was cancelled.");
});

test("run history: a refused cancel stays in the dialog", async () => {
  historyAnswers(runEntry());
  answers.cancel_run_job = refuse("Job 4242 is Completed, so there is nothing to cancel.");
  await render(React.createElement(RunHistory));
  await ask("Cancel job…", SCANCEL);
  await click(inDialog("Stop job"));
  await staysFailed("Stop job", SCANCEL, /so there is nothing to cancel\. Nothing more runs/);
  assert.equal(sent("list_run_history").length, 1, "no reload");
});

test("run history: the job's row goes away while the dialog is open", async () => {
  historyAnswers(runEntry());
  await render(React.createElement(RunHistory));
  await ask("Cancel job…", SCANCEL);
  await act(async () => {
    dom.window.dispatchEvent(
      new dom.window.CustomEvent("coperceive-test-run-history-seed", {
        detail: { profiles: [SERVER], entries: [runEntry({ job_id: "5151", plan_id: "plan-10", state: "completed", active: false })] },
      }),
    );
  });
  assert.equal(onPage("Cancel job…"), undefined);
  assert.equal(shownText(), SCANCEL, "the dialog still asks about the same job");
  assert.match(dialog()?.textContent ?? "", /Stop job 4242\?/);
  await press("Escape");
  assert.equal(document.activeElement?.getAttribute("aria-label"), "Runs", "the list has the focus");
  assert.deepEqual(changes(), []);
});

// -- B. remove the camera previews -------------------------------------------------------

const REMOVE = "/envs/app/bin/coperceive dataset previews --cache-root '/results/it'\\''s here/coperceive-cache' --remove";
const usage = (scenes: number): CameraPreviewsUsage => ({
  schema: "coperceive-cluster-previews-1",
  bytes: scenes * 1024 ** 2,
  files: scenes * 10,
  scenes,
});

/** Opens the settings on the one server, whose previews are read. */
async function openSettings(): Promise<void> {
  let left = 2;
  answers = {
    remote_view_cache: () => null,
    list_server_profiles: () => [SERVER],
    get_camera_images_setting: () => ({ default: "originals", profile: null, effective: "originals" }),
    dataset_previews_command: () => REMOVE,
    dataset_previews: ({ removeCommand }) => {
      if (removeCommand === null) return usage(left);
      const removed = usage(left);
      left = 0;
      return { ...usage(0), removed };
    },
  };
  await render(React.createElement(ClusterDatasetSettings));
  const scope = document.querySelector<HTMLSelectElement>('select[aria-label="Server"]');
  await until("the saved server", () => scope?.options.length === 2);
  await setValue(scope, "server-1");
}
const usageBlock = () => document.querySelector<HTMLElement>(".previews-usage");

test("settings: Remove previews asks with the command and sends exactly that text once", async () => {
  await openSettings();
  await asksFirst("Remove previews…", REMOVE, "Remove previews");
  assert.ok(
    sent("dataset_previews").every((call) => call.args.removeCommand === null && !("remove" in call.args)),
    "reading the disk used asks for no removal",
  );
  const shown = dialog()?.textContent ?? "";
  assert.match(shown, /On Cluster A, /);
  assert.match(shown, /Previews on this server: 2 MB in 2 scenes/);
  assert.match(shown, /the scenes stay viewable/);
  await confirmTwice("Remove previews");
  await until("the dialog to close", () => dialog() === null);
  assert.deepEqual(changes(), [
    { command: "dataset_previews", args: { profileId: "server-1", removeCommand: REMOVE } },
  ]);
  await until("the new reading", () => /Previews on this server: none/.test(usageBlock()?.textContent ?? ""));
  assert.match(usageBlock()?.textContent ?? "", /Removed 2 MB in 2 scenes\./);
  assert.equal(document.activeElement, usageBlock(), "the button is gone, so the block has the focus");
});

test("settings: a refused removal stays in the dialog", async () => {
  await openSettings();
  await ask("Remove previews…", REMOVE);
  answers.dataset_previews = refuse("The command changed after it was shown. Nothing was removed.");
  await click(inDialog("Remove previews"));
  await staysFailed("Remove previews", REMOVE, /Nothing was removed\. Nothing more runs/);
  await click(inDialog("Cancel"));
  assert.equal(document.activeElement, onPage("Remove previews…"));
});

// -- C and D. prepare one scene, or a whole split ------------------------------------------

const DATASET: ClusterDetectDocument = {
  schema: "coperceive-cluster-detect-1",
  path: "/datasets/v2v4real/test",
  adapter: "v2v4real",
  raw_root: "/datasets/v2v4real",
  split: "test",
  params: {},
  licence: null,
  scene_count: 2,
  status: "ok",
  reason: null,
};
const SENSORS = { sensors: 1, camera_samples: 0, lidar_samples: 10 };
const INDEX: ClusterIndexDocument = {
  schema: "coperceive-cluster-index-1",
  adapter: "v2v4real",
  raw_root: "/datasets/v2v4real",
  split: "test",
  params: {},
  licence: null,
  fingerprint: { algorithm: "sha256", digest: "0".repeat(64), entries: 2, truncated: false },
  cache: { relative_path: "v2v4real/test" },
  scene_count: 2,
  scenes: [
    { scene_id: "scene-a", sample_count: 10, duration_s: 1, agent_count: 2, sensors: SENSORS },
    { scene_id: "scene-b", sample_count: 12, duration_s: 1.2, agent_count: 2, sensors: SENSORS },
  ],
  errors: [],
  truncated: false,
  elapsed_ms: 5,
};
const sceneStatus = (sceneId: string, state: ClusterSceneStatusEntry["state"]): ClusterSceneStatusEntry =>
  ({ scene_id: sceneId, state, reason: null, job_id: null, prepared_unix: null, scene_dir: null }) as ClusterSceneStatusEntry;

const scriptOf = (made: number) => `#!/bin/bash\n#SBATCH --array=0-1%2\n# script ${made}\n`;

/**
 * A fake shell whose every prepare makes the next script, with its own hash. As the app does,
 * it holds one script at a time: the next prepare replaces it, and a submit uses it up and
 * refuses any other hash.
 */
function prepareAnswers(): { made: () => number } {
  let made = 0;
  let held: string | null = null;
  answers = {
    cluster_coperceive_status: () => null,
    get_persistent_state: () => ({}),
    set_viewer_dataset_scenes: () => null,
    dataset_prepare: (args): DatasetPreparePreview => {
      made += 1;
      held = `hash-${made}`;
      return {
        plan_id: `prepare-${made}`,
        job_name: `prepare-${made}`,
        partition: "cpu-a",
        walltime: "02:00:00",
        cpus_per_task: 1,
        array_tasks: Array.isArray(args.scenes) ? 1 : 2,
        throttle: Number(args.workers ?? 2),
        estimated_seconds: 120,
        estimate_note: "20 raw files",
        gres: null,
        cache_root: "/results/coperceive-cache/v2v4real/test",
        estimated_cache_bytes: 1024,
        images: "originals",
        estimated_preview_bytes: 1024,
        script: scriptOf(made),
        preview_hash: held,
      };
    },
    dataset_prepare_submit: ({ previewHash }) => {
      const hash = held;
      held = null;
      if (hash === null) return Promise.reject("Generate the dataset preparation preview first. Nothing was submitted.");
      if (hash !== previewHash) {
        return Promise.reject("The preparation preview changed. Generate it again and confirm the new script.");
      }
      return { job_id: "7100", state: "pending", queue_reason: null, plan_id: "prepare" };
    },
    dataset_prepare_job_status: () => ({ state: "running", queue_reason: null }),
  };
  return { made: () => made };
}

/** `polls`: the view reads the scenes' status from the shell instead of being given it. */
const datasetView = (polls = false) =>
  React.createElement(DatasetView, {
    profile: SERVER,
    dataset: DATASET,
    onBack: () => undefined,
    onClose: () => undefined,
    initialIndexDoc: INDEX,
    ...(polls ? {} : { initialStatuses: [sceneStatus("scene-a", "not_prepared"), sceneStatus("scene-b", "not_prepared")] }),
  });
const view = () => document.querySelector<HTMLElement>('section[aria-label="Dataset view"]');
const panelScript = (label = "Prepare job script") => document.querySelector(`pre[aria-label="${label}"]`)?.textContent ?? null;

async function openWholePanel(): Promise<void> {
  await render(datasetView());
  await click(document.querySelector<HTMLButtonElement>("button.dv-prepare"));
  await until("the script in the panel", () => panelScript() !== null);
}

async function openScenePanel(polls = false): Promise<void> {
  await render(datasetView(polls));
  await until("the scene's row", () => document.querySelector('button[aria-label="Prepare scene-a"]') !== null);
  await click(document.querySelector<HTMLButtonElement>('button[aria-label="Prepare scene-a"]'));
  await until("the script in the panel", () => panelScript("Prepare scene script") !== null);
}

test("dataset view: the whole split asks with the script, sends its hash once and moves the focus to the outcome", async () => {
  prepareAnswers();
  await openWholePanel();
  assert.equal(document.querySelectorAll('input[type="checkbox"]').length, 0, "no tick box beside the dialog");
  await asksFirst("Submit prepare job…", scriptOf(1), "Submit prepare job");
  const shown = dialog()?.textContent ?? "";
  assert.match(shown, /On Cluster A, /);
  assert.match(shown, /2 tasks of 1 CPU, at most 2 at once · no GPU · partition cpu-a · walltime 02:00:00/);
  assert.match(shown, /Cache root: \/results\/coperceive-cache\/v2v4real\/test/);
  assert.match(shown, /Camera images: Read originals from the dataset/);
  await confirmTwice("Submit prepare job");
  await until("the dialog to close", () => dialog() === null);
  assert.deepEqual(changes(), [
    { command: "dataset_prepare_submit", args: { profileId: "server-1", previewHash: "hash-1", confirmed: true } },
  ]);
  assert.equal(panelScript(), null, "the panel is closed");
  assert.match(document.activeElement?.textContent ?? "", /^✓ Submitted preparation job 7100\./, "the outcome has the focus");
});

test("dataset view: one scene asks with its script, and the viewer opens once it is ready", async () => {
  prepareAnswers();
  let state: ClusterSceneStatusEntry["state"] = "not_prepared";
  answers.dataset_status = () => ({
    schema: "coperceive-cluster-scene-status-1",
    cache_root: "",
    scenes: [sceneStatus("scene-a", state), sceneStatus("scene-b", "not_prepared")],
  });
  answers.dataset_open = () => ({});
  await openScenePanel(true);
  await asksFirst("Prepare and view…", scriptOf(1), "Prepare and view");
  assert.match(dialog()?.textContent ?? "", /Prepare scene scene-a\?/);
  state = "ready";
  await confirmTwice("Prepare and view");
  await until("the dialog to close", () => dialog() === null);
  assert.deepEqual(changes(), [
    { command: "dataset_prepare_submit", args: { profileId: "server-1", previewHash: "hash-1", confirmed: true } },
  ]);
  assert.equal(panelScript("Prepare scene script"), null, "the panel is closed");
  assert.equal(document.activeElement, view(), "the view has the focus");
  await until("the viewer", () => sent("dataset_open").length === 1);
  assert.equal(sent("dataset_open")[0]?.args.sceneId, "scene-a");
});

test("dataset view: the viewer asks for another scene while the dialog is open, so the script shown is refused and made again", async () => {
  const shell = prepareAnswers();
  answers.dataset_status = () => ({
    schema: "coperceive-cluster-scene-status-1",
    cache_root: "",
    scenes: [sceneStatus("scene-a", "not_prepared"), sceneStatus("scene-b", "not_prepared")],
  });
  await openScenePanel(true);
  await ask("Prepare and view…", scriptOf(1));
  await act(async () => {
    listeners.get("prepare-scene")?.({ scene_id: "scene-b" });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  await until("the other scene's script in the panel", () => panelScript("Prepare scene script") === scriptOf(2));
  assert.equal(shownText(), scriptOf(1));
  assert.match(dialog()?.textContent ?? "", /Prepare scene scene-a\?/);
  // The shell holds the other scene's script by now: it must not run for this confirmation.
  await click(inDialog("Prepare and view"));
  await staysFailed(
    "Prepare and view",
    scriptOf(1),
    /The preparation preview changed\..* The script was made again; read it in the page\./,
  );
  assert.equal(shell.made(), 3);
  assert.equal(panelScript("Prepare scene script"), scriptOf(3), "the panel shows the new script");
  assert.match(document.querySelector(".dv-prepare-panel h2")?.textContent ?? "", /^Prepare scene: scene-a$/);
  await click(inDialog("Cancel"));
  await ask("Prepare and view…", scriptOf(3));
  assert.match(dialog()?.textContent ?? "", /Prepare scene scene-a\?/);
  await click(inDialog("Prepare and view"));
  await until("the dialog to close", () => dialog() === null);
  assert.deepEqual(
    changes().map((call) => call.args.previewHash),
    ["hash-1", "hash-3"],
    "each time the hash of the script that was shown",
  );
});

test("dataset view: a whole-split script that cannot be made says why, and its panel can be closed", async () => {
  prepareAnswers();
  const gate = deferred<void>();
  answers.dataset_prepare = async () => {
    await gate.promise;
    return Promise.reject("Every scene is prepared or being prepared. Nothing to submit.");
  };
  await render(datasetView());
  await click(document.querySelector<HTMLButtonElement>("button.dv-prepare"));
  const panel = () => document.querySelector<HTMLElement>(".dv-prepare-panel");
  assert.match(panel()?.textContent ?? "", /Generating submission script preview…/);
  assert.ok(onPage("Cancel"), "it can be closed while the script is being made");
  await act(async () => gate.resolve());
  await until("the reason", () => /Nothing to submit\./.test(panel()?.querySelector('[role="alert"]')?.textContent ?? ""));
  assert.doesNotMatch(panel()?.textContent ?? "", /Generating/, "nothing is being made any more");
  await click(onPage("Cancel"));
  assert.equal(panel(), null);
  assert.deepEqual(changes(), []);
});

test("dataset view: refused prepare, the script is made again and needs a new confirmation", async () => {
  for (const [openPanel, opener, confirm, script] of [
    [openWholePanel, "Submit prepare job…", "Submit prepare job", "Prepare job script"],
    [openScenePanel, "Prepare and view…", "Prepare and view", "Prepare scene script"],
  ] as const) {
    const shell = prepareAnswers();
    const accepted = answers.dataset_prepare_submit;
    answers.dataset_prepare_submit = refuse("sbatch: error: QOSMaxSubmitJobPerUserLimit");
    await openPanel();
    await ask(opener, scriptOf(1));
    await click(inDialog(confirm));
    await staysFailed(
      confirm,
      scriptOf(1),
      /QOSMaxSubmitJobPerUserLimit\. The script was made again; read it in the page\. Nothing more runs/,
    );
    assert.equal(shell.made(), 2);
    assert.equal(panelScript(script), scriptOf(2), "the panel shows the new script");
    assert.match(document.querySelector('.dv-prepare-panel [role="alert"]')?.textContent ?? "", /QOSMaxSubmitJobPerUserLimit/);
    await click(inDialog("Cancel"));
    assert.equal(document.activeElement, onPage(opener));
    answers.dataset_prepare_submit = accepted;
    await ask(opener, scriptOf(2));
    await click(inDialog(confirm));
    await until("the dialog to close", () => dialog() === null);
    assert.deepEqual(
      changes().map((call) => call.args.previewHash),
      ["hash-1", "hash-2"],
      "each hash was sent once, by its own confirmation",
    );
    await unmount?.();
    unmount = null;
  }
});

test("dataset view: refused prepare whose script cannot be made again closes the panel and says so", async () => {
  prepareAnswers();
  answers.dataset_prepare_submit = refuse("The server did not answer");
  await openWholePanel();
  answers.dataset_prepare = refuse("The server did not answer");
  await ask("Submit prepare job…", scriptOf(1));
  await click(inDialog("Submit prepare job"));
  await staysFailed("Submit prepare job", scriptOf(1), /The script could not be made again, so its panel was closed\./);
  assert.equal(panelScript(), null, "the used-up script is not offered again");
  await click(inDialog("Cancel"));
  assert.equal(document.activeElement, view(), "the button is gone, so the view has the focus");
  assert.match(document.querySelector('.dv-panels [role="alert"]')?.textContent ?? "", /Start the preparation again/);
});

test("dataset view: no dialog while a change of Scenes at once is pending", async () => {
  prepareAnswers();
  await openWholePanel();
  const make = answers.dataset_prepare;
  const gate = deferred<void>();
  answers.dataset_prepare = async (args) => {
    await gate.promise;
    return make(args);
  };
  await setValue(document.querySelector<HTMLInputElement>('input[aria-label="Scenes at once"]'), "1");
  await click(onPage("Submit prepare job…"));
  assert.equal(dialog(), null, "the typed number has no script yet");
  assert.deepEqual(
    sent("dataset_prepare").map((call) => call.args.workers),
    [undefined, 1],
    "its script is asked for, once",
  );
  assert.equal(onPage("Submit prepare job…").disabled, true);
  await click(onPage("Submit prepare job…"));
  assert.equal(dialog(), null);
  await act(async () => gate.resolve());
  await ask("Submit prepare job…", scriptOf(2));
  assert.match(dialog()?.textContent ?? "", /at most 1 at once/);
  assert.deepEqual(changes(), []);
});

// -- E. open predictions -------------------------------------------------------------------

const IMPORT = "/envs/app/bin/coperceive predictions import '/results/run 9/predictions.jsonl' --run plan-9 --force";
const imported = { run_id: PLAN, scenes: [], predictions_root: "", url: "" };
const finished = () => runEntry({ state: "completed", active: false });

test("open predictions of a custom pipeline: both screens ask with the import and send exactly that text once", async () => {
  for (const [screen, prepare] of [
    [() => jobWatch(false, "completed"), () => watchAnswers("completed")],
    [() => React.createElement(RunHistory), () => historyAnswers(finished())],
  ] as const) {
    prepare();
    answers.open_predictions_command = () => IMPORT;
    answers.open_predictions = () => imported;
    await render(screen());
    await asksFirst("Open predictions", IMPORT, "Import and open");
    const shown = dialog()?.textContent ?? "";
    assert.match(shown, /On Cluster A, /);
    assert.match(shown, /It replaces an earlier import of this run \(--force\)\./);
    await confirmTwice("Import and open");
    await until("the dialog to close", () => dialog() === null);
    assert.deepEqual(changes(), [
      { command: "open_predictions", args: { profileId: "server-1", planId: PLAN, command: IMPORT } },
    ]);
    assert.match(document.body.textContent ?? "", /Opened the viewer on run plan-9\./);
    assert.equal(document.activeElement, onPage("Open predictions"));
    await unmount?.();
    unmount = null;
  }
});

test("open predictions of a custom pipeline: a failed import stays in the dialog", async () => {
  historyAnswers(finished());
  answers.open_predictions_command = () => IMPORT;
  answers.open_predictions = refuse("coperceive predictions import failed: no such scene");
  await render(React.createElement(RunHistory));
  await ask("Open predictions", IMPORT);
  await click(inDialog("Import and open"));
  await staysFailed("Import and open", IMPORT, /import failed: no such scene\. Nothing more runs/);
});

test("open predictions of a built-in run only reads, so it opens at once; a second click is dropped", async () => {
  historyAnswers(finished());
  const command = deferred<string | null>();
  answers.open_predictions_command = () => command.promise;
  answers.open_predictions = () => imported;
  await render(React.createElement(RunHistory));
  await until("the button", () => onPage("Open predictions")?.disabled === false);
  await click(onPage("Open predictions"));
  await click(onPage("Open predictions"));
  await act(async () => command.resolve(null));
  await until("the viewer", () => /Opened the viewer on run plan-9\./.test(document.body.textContent ?? ""));
  assert.equal(dialog(), null);
  assert.equal(sent("open_predictions_command").length, 1);
  assert.deepEqual(changes(), [
    { command: "open_predictions", args: { profileId: "server-1", planId: PLAN, command: null } },
  ]);
});

test("open predictions whose import cannot be made says why in the page and asks nothing", async () => {
  watchAnswers("completed");
  answers.open_predictions_command = refuse("Open that dataset in Datasets first, then Open predictions again.");
  await render(jobWatch(false, "completed"));
  await until("the button", () => onPage("Open predictions") !== undefined);
  await click(onPage("Open predictions"));
  await until("the reason", () => /Open that dataset in Datasets first/.test(watchPanel()?.textContent ?? ""));
  assert.equal(dialog(), null);
  assert.deepEqual(changes(), []);
});

test("open predictions whose import is ready while another dialog is open asks nothing and says so", async () => {
  watchAnswers("completed");
  const command = deferred<string>();
  answers.open_predictions_command = () => command.promise;
  await render(jobWatch(false, "completed"));
  await until("the button", () => onPage("Open predictions") !== undefined);
  await click(onPage("Open predictions"));
  // Another panel of the same page asks its own question meanwhile.
  const other = document.createElement("div");
  other.setAttribute("role", "alertdialog");
  document.body.appendChild(other);
  try {
    await act(async () => command.resolve(IMPORT));
    await until("the reason", () => /Another dialog was open/.test(watchPanel()?.textContent ?? ""));
    assert.match(watchPanel()?.textContent ?? "", /Answer it, then choose Open predictions again\./);
    assert.equal(document.querySelectorAll('[role="alertdialog"]').length, 1, "no second dialog over the first");
    assert.deepEqual(changes(), []);
  } finally {
    other.remove();
  }
  await ask("Open predictions", IMPORT);
  assert.deepEqual(changes(), []);
});

// -- the source: who may ask the shell for a change ------------------------------------------

test("each command that changes something on a server is called only from a dialog's onConfirm", () => {
  const sources = new URL("../", import.meta.url);
  const files = readdirSync(sources, { recursive: true, encoding: "utf8" })
    .filter((name) => /\.tsx?$/.test(name) && !name.endsWith(".test.ts"))
    .map((name) => ({ name: name.replaceAll("\\", "/"), text: readFileSync(new URL(name, sources), "utf8") }));
  const callsOf = (wrapper: string) =>
    files.flatMap(({ name, text }) =>
      Array.from(text.matchAll(new RegExp(`(?<!function )\\b${wrapper}\\(([^()]*)\\)`, "g")), (match) => `${name}: ${match[1]}`),
    );
  assert.deepEqual(callsOf("cancelRunJob"), ["desktop/CancelJobDialog.tsx: job.profileId, job.planId, job.jobId, text"]);
  assert.deepEqual(callsOf("datasetPrepareSubmit"), ["desktop/hpc/DatasetView.tsx: profile.id, preview.preview_hash, true"]);
  // null only reads; the other call removes.
  assert.deepEqual(callsOf("datasetPreviews"), [
    "desktop/ClusterDatasetSettings.tsx: id, null",
    "desktop/ClusterDatasetSettings.tsx: asked.profileId, text",
  ]);
  // null opens a built-in run, which the shell refuses for any other.
  assert.deepEqual(callsOf("openPredictions"), [
    "desktop/useOpenPredictions.tsx: run.profileId, run.planId, null",
    "desktop/useOpenPredictions.tsx: run.profileId, run.planId, text",
  ]);

  const uses = (file: string, handler: string) =>
    files
      .find(({ name }) => name === file)
      ?.text.split("\n")
      .map((line) => line.trim())
      .filter((line) => new RegExp(`\\b${handler}\\b(?! = async)`).test(line) && !line.startsWith("//"));
  assert.deepEqual(uses("desktop/CancelJobDialog.tsx", "stop"), ["onConfirm={stop}"]);
  assert.deepEqual(uses("desktop/hpc/DatasetView.tsx", "submitPrepare"), ["onConfirm={() => submitPrepare(confirming)}"]);
  assert.deepEqual(uses("desktop/ClusterDatasetSettings.tsx", "removePreviews"), [
    "onConfirm={(text) => removePreviews(confirming, text)}",
  ]);
  assert.deepEqual(uses("desktop/useOpenPredictions.tsx", "confirm\\("), ["onConfirm={(text) => confirm(asked, text)}"]);
});
