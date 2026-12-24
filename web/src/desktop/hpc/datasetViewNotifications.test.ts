// SPDX-License-Identifier: Apache-2.0
/**
 * Prepare jobs → notifier → the notification plugin's JavaScript API, end to
 * end in jsdom. The dataset view is rendered with one prepare job it already
 * holds; the cluster is the test seam in `clusterDatasets.ts`, the desktop
 * shell is a fake `invoke`, and `window.Notification` is a fake class that
 * only records what it is given: no real notification can appear, and no
 * scheduler is reached. Job numbers, names and paths are placeholders.
 */
import assert from "node:assert/strict";
import test, { after } from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://localhost/",
  pretendToBeVisual: true,
});
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;
globals.localStorage = dom.window.localStorage;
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

const shown: Array<{ title: string; options: Record<string, unknown> }> = [];
let permissionRequests = 0;
class FakeNotification {
  static get permission() {
    return "granted";
  }
  static async requestPermission() {
    permissionRequests += 1;
    return "granted";
  }
  constructor(title: string, options: Record<string, unknown>) {
    shown.push({ title, options });
  }
}
(dom.window as unknown as { Notification: unknown }).Notification = FakeNotification;

/** The fake desktop shell: the saved setting and every command sent straight to it. */
const shell = {
  setting: false,
  commands: [] as string[],
  listeners: [] as Array<(event: { payload: number }) => void>,
};
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  transformCallback: (callback: (event: { payload: number }) => void) => {
    shell.listeners.push(callback);
    return shell.listeners.length;
  },
  invoke: async (command: string) => {
    shell.commands.push(command);
    if (command === "get_persistent_state") return { notify_job_finished: shell.setting };
    if (command === "plugin:event|listen") return shell.listeners.length;
    if (command.startsWith("plugin:notification|")) throw new Error(`unexpected plugin command ${command}`);
    return null;
  },
};

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { default: DatasetView } = await import("./DatasetView.tsx");
const { _setInvokeForTesting, _setListenForTesting } = await import("../clusterDatasets.ts");
import type { ClusterDetectDocument, ClusterIndexDocument } from "../clusterDatasets.ts";
import type { ServerEntry } from "../hpc.ts";

const profile = {
  id: "profile-1",
  profile: { name: "Fake cluster", data_roots: ["/datasets"], results_root: "/results" },
} as unknown as ServerEntry;

const dataset: ClusterDetectDocument = {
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

const indexDocument: ClusterIndexDocument = {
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

/** The fake cluster: every command the dataset client sent, and what each job's next reads say. */
const cluster = {
  commands: [] as string[],
  jobStates: new Map<string, string[]>(),
  statusReads: 0,
};
const sceneStatus = (sceneId: string, state: string) => ({
  scene_id: sceneId,
  state,
  reason: null,
  job_id: null,
  prepared_unix: null,
  scene_dir: null,
});

_setListenForTesting(async () => () => undefined);
_setInvokeForTesting(async (command, args) => {
  cluster.commands.push(command);
  if (command === "dataset_status") {
    // The first read shows a scene still preparing, which is what makes the view poll again at once.
    cluster.statusReads += 1;
    return {
      schema: "coperceive-cluster-scene-status-1",
      cache_root: "",
      adapter: "v2v4real",
      raw_root: "/datasets/v2v4real",
      split: "test",
      updated_unix: 0,
      scenes: [sceneStatus("scene-a", cluster.statusReads === 1 ? "preparing" : "ready"), sceneStatus("scene-b", "ready")],
    } as never;
  }
  if (command === "dataset_prepare_job_status") {
    const states = cluster.jobStates.get(String(args?.jobId)) ?? ["unknown"];
    const state = states.length > 1 ? states.shift() : states[0];
    return { state, queue_reason: null } as never;
  }
  return null as never;
});

let toasts = 0;
dom.window.addEventListener("coperceive-dataset-finished", () => {
  toasts += 1;
});

after(() => {
  _setInvokeForTesting(null);
  _setListenForTesting(null);
  dom.window.close();
});

async function until(done: () => boolean, what: string) {
  for (let round = 0; round < 300 && !done(); round += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  assert.ok(done(), what);
}

/** A few more turns, for something that must not happen. */
async function settle() {
  for (let round = 0; round < 20; round += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
}

const tally = (commands: string[]) => {
  const counts: Record<string, number> = {};
  for (const command of commands) counts[command] = (counts[command] ?? 0) + 1;
  return counts;
};

/**
 * The dataset view with one prepare job it holds in state `held` (a job it
 * submitted is held as pending), whose status reads then answer `reads` in
 * order. The view reads its scenes twice (on opening, and at once again while
 * a scene is preparing) and each held job once per read; then it is closed.
 * Returns what was sent to the cluster, to the shell, and the in-app
 * "preparation finished" signals.
 */
async function watchPrepareJob(jobId: string, held: string, reads: string[]) {
  const clusterFrom = cluster.commands.length;
  const shellFrom = shell.commands.length;
  const toastsBefore = toasts;
  cluster.jobStates.set(jobId, [...reads]);
  cluster.statusReads = 0;
  const jobReads = () =>
    cluster.commands.slice(clusterFrom).filter((command) => command === "dataset_prepare_job_status").length;
  const container = dom.window.document.createElement("div");
  dom.window.document.body.appendChild(container);
  const root = createRoot(container);
  try {
    await act(async () => {
      root.render(
        React.createElement(DatasetView, {
          profile,
          dataset,
          onBack: () => undefined,
          onClose: () => undefined,
          initialIndexDoc: indexDocument,
          initialSubmittedJobs: [
            { jobId, planId: "plan-p", jobName: "prepare-a", scenes: ["scene-a"], state: held, reason: null },
          ],
        }),
      );
    });
    await until(
      () => cluster.statusReads >= 2 && jobReads() >= reads.length,
      `the view read its scenes twice and job ${jobId} ${reads.length} time(s)`,
    );
    await settle();
  } finally {
    // Unmount also when an assertion fails: the view's 5 s poll timer would keep the process alive.
    await act(async () => {
      root.unmount();
    });
    container.remove();
  }
  return {
    cluster: cluster.commands.slice(clusterFrom),
    shell: shell.commands.slice(shellFrom),
    toasts: toasts - toastsBefore,
  };
}

const NAME = "Preparation of V2V4REAL · test";

test("setting on: a prepare job seen pending, then running, then finished is announced once, and a click opens its dataset", async () => {
  shell.setting = true;
  const life = await watchPrepareJob("700101", "pending", ["running", "completed"]);
  assert.deepEqual(
    shown.map((item) => [item.title, item.options.body]),
    [["Coperceive", `${NAME} (job 700101): finished`]],
  );
  assert.equal(tally(life.cluster).dataset_prepare_job_status, 2, "one read of the job per read of the scenes");
  assert.equal(life.toasts, 1, "the in-app \"preparation finished\" signal is raised as before");
  assert.equal(permissionRequests, 0, "sending never asks for permission");

  const opened: Array<{ profile: unknown; dataset: unknown }> = [];
  const onOpen = (event: Event) => {
    opened.push((event as CustomEvent<{ profile: unknown; dataset: unknown }>).detail);
  };
  dom.window.addEventListener("coperceive-open-dataset", onOpen);
  try {
    const click = shell.listeners[0];
    assert.ok(click, "the page listens for clicks");
    const id = shown[0]?.options.id as number;
    click({ payload: id });
    click({ payload: id });
    click({ payload: id + 1000 });
    assert.equal(opened.length, 1, "the dataset is asked for once");
    assert.equal(opened[0]?.profile, profile);
    assert.equal(opened[0]?.dataset, dataset);
  } finally {
    dom.window.removeEventListener("coperceive-open-dataset", onOpen);
  }
});

test("a prepare job that fails or is cancelled at its first read after the submit is announced with that state", async () => {
  shell.setting = true;
  const before = shown.length;
  const failed = await watchPrepareJob("700102", "pending", ["failed"]);
  const cancelled = await watchPrepareJob("700103", "pending", ["cancelled"]);
  assert.deepEqual(
    shown.slice(before).map((item) => item.options.body),
    [
      `${NAME} (job 700102): failed. Check the job log on the cluster, then prepare again.`,
      `${NAME} (job 700103): cancelled`,
    ],
  );
  for (const life of [failed, cancelled]) {
    assert.equal(tally(life.cluster).dataset_prepare_job_status, 1, "a job that ended is not read again");
  }
});

test("a prepare job the view already held as ended is not announced", async () => {
  shell.setting = true;
  const before = shown.length;
  for (const [jobId, state] of [
    ["700104", "completed"],
    ["700105", "failed"],
    ["700106", "cancelled"],
  ] as const) {
    await watchPrepareJob(jobId, state, [state]);
  }
  assert.equal(shown.length, before);
});

test("no extra cluster reads: the dataset view sends the same commands with the setting off and on", async () => {
  shell.setting = false;
  const before = shown.length;
  const off = await watchPrepareJob("700107", "pending", ["running", "completed"]);
  assert.equal(shown.length, before, "off: nothing is announced");
  assert.equal(off.shell.includes("plugin:event|listen"), false, "off: no click listener is asked for");

  shell.setting = true;
  const on = await watchPrepareJob("700108", "pending", ["running", "completed"]);
  assert.equal(shown.length, before + 1);
  assert.equal(shown.at(-1)?.options.body, `${NAME} (job 700108): finished`);

  // Every command the dataset client sent, counted by name: the same with the setting on.
  assert.deepEqual(tally(on.cluster), tally(off.cluster));
  assert.equal(tally(on.cluster).dataset_status, 2);
  assert.equal(tally(on.cluster).dataset_prepare_job_status, 2);
  assert.equal(on.toasts, off.toasts, "the in-app signal is the same");
  for (const life of [off, on]) {
    assert.equal(life.shell.filter((command) => command.startsWith("plugin:notification|")).length, 0);
  }
});
