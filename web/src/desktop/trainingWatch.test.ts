// SPDX-License-Identifier: Apache-2.0
/**
 * Following a submitted training on the Training page, in jsdom: what is read by itself and
 * when, and the one notification of its end. The desktop shell is a fake `invoke`, the timer
 * fires only when the test says so, and `window.Notification` only records what it is given.
 * Names and numbers are made up.
 */
import assert from "node:assert/strict";
import test, { after } from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://localhost/", pretendToBeVisual: true });
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;
globals.localStorage = dom.window.localStorage;
globals.HTMLElement = dom.window.HTMLElement;
globals.Node = dom.window.Node;
globals.Event = dom.window.Event;
globals.CustomEvent = dom.window.CustomEvent;
globals.IS_REACT_ACT_ENVIRONMENT = true;

const shown: string[] = [];
const ids: number[] = [];
class FakeNotification {
  static permission = "granted";
  static async requestPermission() {
    return "granted";
  }
  constructor(_title: string, options: { body: string; id: number }) {
    shown.push(options.body);
    ids.push(options.id);
  }
}
(dom.window as unknown as { Notification: unknown }).Notification = FakeNotification;

let scrolledTo = "";
dom.window.HTMLElement.prototype.scrollIntoView = function scroll(this: HTMLElement) {
  scrolledTo = this.id;
};
/** Whether the page is in front: a hidden section has no box. */
let inFront = true;
dom.window.HTMLElement.prototype.getClientRects = (() => (inFront ? [{}] : [])) as never;

/** The page's timers, fired by hand. */
const timers = new Map<number, () => void>();
let nextTimer = 1;
dom.window.setInterval = ((callback: () => void, ms: number) => {
  assert.equal(ms, 60_000);
  timers.set(nextTimer, callback);
  return nextTimer++;
}) as never;
dom.window.clearInterval = ((id: number) => timers.delete(id)) as never;

/** What the run folder holds: no checkpoint yet; null stands for a job without a run folder. */
const noCheckpoint = { metric: "score", better: "higher", checkpoints: [] as object[], best: null, reason: "none" };
const oneCheckpoint = {
  ...noCheckpoint, checkpoints: [{ epoch: 1, name: "ckpt-1.bin", size_bytes: 20, modified_utc: "2026-01-02T03:04:05Z", validation: null }],
};
const shell = {
  notify: true, state: "running", commands: [] as string[], clicks: [] as ((event: { payload: number }) => void)[],
  checkpoints: async (): Promise<object | null> => noCheckpoint,
};
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  transformCallback: (callback: (event: { payload: number }) => void) => shell.clicks.push(callback),
  invoke: async (command: string, args: { jobId?: string; jobName?: string; runId?: string } = {}) => {
    if (command.startsWith("training_")) shell.commands.push(command.slice("training_".length));
    if (command === "get_persistent_state") return { notify_job_finished: shell.notify };
    if (command === "training_status") {
      if (shell.state === "forgotten") throw new Error(`Slurm has no record of job ${args.jobId}.`);
      if (shell.state === "lost") throw new Error("Could not read the job's state: ssh timed out.");
      return { job_id: args.jobId, plan_id: args.runId, job_name: args.jobName, state: shell.state, queue_reason: null, elapsed: null, time_left: null, node: null };
    }
    if (command === "training_checkpoints") return await shell.checkpoints();
    if (command === "training_curve") {
      return {
        curve_file: true, value: "loss", metric: "score", better: "higher", has_validation: true, train_points: 1, validation_points: 0,
        train: [{ position: 0.5, epoch: 1, iteration: 1, values: { loss: 2.5 } }], validation: [], best_epoch: null, train_not_finite: 0, validation_not_finite: 0, names_left_out: 0, skipped: 0, truncated: false,
      };
    }
    if (command === "list_server_profiles") return [];
    if (command === "plugin:event|listen") return shell.clicks.length;
    return null;
  },
};

const React = await import("react");
const { act } = React;
await import("@tauri-apps/api/core"); // so that the first command does not wait for its module
const { createRoot } = await import("react-dom/client");
const { default: Training } = await import("./Training.tsx");
const { SAVED_TRAININGS_KEY, savedTrainings } = await import("./trainingRuns.ts");
import type { SavedTraining } from "./trainingRuns.ts";

const saved = (runId: string, jobId: string): SavedTraining => ({
  profileId: "server-1", serverName: "Cluster A", out: "/results/training", jobId, jobName: `train-faketrain-${runId}`, log: "/logs/x.err",
  request: {
    run_id: runId, manifest: "/plugins/faketrain/model.yaml", experiment: "{}", config: "", train_root: "", validate_root: "", resume_from: "",
    options: [], plugin_python: "", time_limit: "01:00:00", stage_data: false, gres: "", constraint: "",
  },
});

async function settle() {
  await act(async () => {
    for (let round = 0; round < 30; round += 1) await new Promise((resolve) => setTimeout(resolve, 5));
  });
}

/** Lets a minute pass for the page: every timer fires once. Returns the commands it sent. */
async function minute(): Promise<string[]> {
  const from = shell.commands.length;
  await act(async () => {
    for (const fire of [...timers.values()]) fire();
  });
  await settle();
  return shell.commands.slice(from);
}

let unmount: (() => Promise<void>) | null = null;
/** Opens the Training page as after a start of the app, with these trainings kept. */
async function open(entries: SavedTraining[] | null) {
  await unmount?.();
  if (entries) localStorage.setItem(SAVED_TRAININGS_KEY, JSON.stringify(entries));
  shell.commands.length = 0;
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => root.render(React.createElement(Training)));
  await settle();
  unmount = async () => {
    unmount = null;
    await act(async () => root.unmount());
    host.remove();
  };
}

after(async () => {
  await unmount?.();
  dom.window.close();
});

test("a running training is read once a minute, its curve only while the page is in front, and not after its end", async () => {
  shell.notify = false;
  shell.state = "pending";
  inFront = true;
  await open([saved("train-1790000001", "700001")]);
  assert.deepEqual(shell.commands, [], "nothing is read when the page opens");
  assert.deepEqual(await minute(), ["status"], "a waiting job has no curve");
  shell.state = "running";
  assert.deepEqual(await minute(), ["status", "checkpoints", "curve"]);
  assert.match(document.body.textContent ?? "", /Training loss per step \(solid line\)/);
  const state = document.querySelector('[role="status"][aria-label="State of train-1790000001"]');
  assert.equal(state?.getAttribute("aria-live"), "polite", "a new state is announced");
  await minute();
  assert.equal(state?.getAttribute("aria-live"), "off", "the same state read again is not");
  inFront = false;
  assert.deepEqual(await minute(), ["status"], "behind another page only the state is read");
  inFront = true;
  shell.state = "completed";
  assert.deepEqual(await minute(), ["status", "checkpoints", "curve"], "the end is read with its last points");
  assert.equal(timers.size, 0);
  assert.equal(savedTrainings()[0].ended, true);
  await open(null);
  assert.equal(timers.size, 0, "after a restart an ended training is not asked for by itself");
});

const page = () => document.body.textContent ?? "";
/** What the page says of a job that ended without writing anything. */
const NOTHING = /No checkpoint: |No curve: |It ended before the training started/;

test("a training that ends behind another page is read whole, and nothing older is said beside its end", async () => {
  shell.notify = false;
  shell.state = "running";
  shell.checkpoints = async () => null;
  inFront = true;
  await open([saved("train-1790000005", "700005")]);
  assert.deepEqual(await minute(), ["status", "checkpoints"], "without a run folder there is no curve to ask for");
  assert.match(page(), /No checkpoint yet: the job has not made its run folder\./);
  inFront = false;
  shell.checkpoints = async () => oneCheckpoint;
  assert.deepEqual(await minute(), ["status"]);
  assert.doesNotMatch(page(), /has not made its run folder/, "the job may have made it since");
  shell.state = "failed";
  assert.deepEqual(await minute(), ["status", "checkpoints", "curve"], "the last read, wherever the user is");
  inFront = true;
  assert.doesNotMatch(page(), NOTHING);
  assert.match(page(), /ckpt-1\.bin/);
  assert.match(page(), /Training loss per step \(solid line\)/);
  assert.equal(timers.size, 0);
});

test("an end whose run folder could not be read, or is not read yet, is not said to have written nothing", async () => {
  for (const before of [null, noCheckpoint]) {
    shell.state = "running";
    shell.checkpoints = async () => before;
    await open([saved("train-1790000006", "700006")]);
    await minute();
    assert.match(page(), /No checkpoint yet: /);
    // The job ends, and the answer about its run folder is on its way: the page still says the
    // state it read together with the sentences beside it.
    let fail: (reason: Error) => void = () => {};
    shell.checkpoints = () => new Promise((_resolve, reject) => (fail = reject));
    shell.state = "failed";
    await minute();
    assert.doesNotMatch(page(), NOTHING);
    await act(async () => fail(new Error("Could not read the checkpoint list: ssh timed out.")));
    await settle();
    assert.match(page(), /Could not read the checkpoint list: ssh timed out\./);
    assert.doesNotMatch(page(), /No checkpoint|has not made its run folder/);
    assert.doesNotMatch(page(), NOTHING);
  }
});

test("a job that still waits keeps what was found, and a job that wrote nothing says so at its end", async () => {
  shell.state = "pending";
  shell.checkpoints = async () => null;
  await open([saved("train-1790000007", "700007")]);
  const refresh = [...document.querySelectorAll("button")].find((item) => item.textContent === "Refresh train-1790000007");
  await act(async () => refresh?.click());
  await settle();
  assert.match(page(), /No checkpoint yet: the job has not made its run folder\./);
  assert.deepEqual(await minute(), ["status"]);
  assert.match(page(), /No checkpoint yet: the job has not made its run folder\./);
  shell.state = "cancelled";
  assert.deepEqual(await minute(), ["status", "checkpoints"]);
  assert.match(page(), /No checkpoint: the job made no run folder\./);
});

test("a training that does not name its model says so before any command is shown", async () => {
  shell.state = "running";
  shell.checkpoints = async () => oneCheckpoint;
  await open([saved("train-1790000008", "700008")]);
  await minute();
  const sent = shell.commands.length;
  const evaluate = document.querySelector<HTMLButtonElement>('button[aria-label="Evaluate ckpt-1.bin"]');
  assert.ok(evaluate);
  await act(async () => evaluate.click());
  await settle();
  assert.match(document.querySelector('[role="alert"]')?.textContent ?? "", /does not name its model/);
  assert.equal(document.querySelector('[role="alertdialog"]'), null);
  assert.deepEqual(shell.commands.slice(sent), []);
  shell.checkpoints = async () => noCheckpoint;
});

test("a job the scheduler has forgotten is not asked for every minute", async () => {
  shell.state = "forgotten";
  await open([saved("train-1790000002", "700002")]);
  assert.deepEqual(await minute(), ["status"]);
  assert.match(document.body.textContent ?? "", /no record of job 700002/);
  assert.equal(timers.size, 0);
});

test("a lost connection does not end the reads: the job's end is still seen when it is back", async () => {
  shell.state = "running";
  shell.checkpoints = async () => noCheckpoint;
  await open([saved("train-1790000009", "700009")]);
  await minute();
  shell.state = "lost";
  assert.deepEqual(await minute(), ["status"]);
  assert.match(page(), /Could not read the job's state: ssh timed out\./);
  shell.state = "completed";
  assert.deepEqual(await minute(), ["status", "checkpoints", "curve"]);
  assert.equal(savedTrainings()[0].ended, true);
});

test("the end of a training is announced once, in its own words, and a click opens the Training page", async () => {
  shell.notify = true;
  shell.state = "running";
  inFront = false;
  await open([saved("train-1790000003", "700003")]);
  await minute();
  assert.deepEqual(shown, [], "a running training is not news");
  // The app is closed and opened again while the job runs; then the job fails.
  await open(null);
  await minute();
  shell.state = "failed";
  await minute();
  const text = "Training train-1790000003: failed. Open the training in Coperceive to see where its logs are.";
  assert.deepEqual(shown, [text]);

  const asked: string[] = [];
  dom.window.addEventListener("coperceive-open-evaluation", () => asked.push("workspace"));
  dom.window.addEventListener("coperceive-hpc-section", (event) => asked.push((event as CustomEvent<{ tab: string }>).detail.tab));
  shell.clicks[0]({ payload: ids[0] });
  assert.deepEqual(asked, ["workspace", "training"]);
  await settle();
  await new Promise((resolve) => dom.window.requestAnimationFrame(resolve));
  assert.equal(scrolledTo, "training-server-1-train-1790000003");

  // The page opened again, its kept entry without the mark of an end: nothing is said twice.
  await open([saved("train-1790000003", "700003")]);
  await minute();
  assert.deepEqual(shown, [text]);
});

test("with the notification setting off, the end of a training is not announced", async () => {
  shell.notify = false;
  shell.state = "running";
  const before = shown.length;
  await open([saved("train-1790000004", "700004")]);
  await minute();
  shell.state = "completed";
  await minute();
  assert.equal(savedTrainings()[0].ended, true);
  assert.equal(shown.length, before);
});
