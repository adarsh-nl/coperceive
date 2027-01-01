// SPDX-License-Identifier: Apache-2.0
/**
 * Job watch → notifier → the notification plugin's JavaScript API, end to end
 * in jsdom. The desktop shell is a fake `invoke`, and `window.Notification` (the
 * object the plugin's page script installs, which the plugin's functions use)
 * is a fake class that only records what it is given: no real notification
 * can appear. Job numbers and names are made up.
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
globals.IS_REACT_ACT_ENVIRONMENT = true;

const shown: Array<{ title: string; options: Record<string, unknown> }> = [];
let permissionReads = 0;
let permissionRequests = 0;
class FakeNotification {
  static get permission() {
    permissionReads += 1;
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

let scrolled = 0;
dom.window.HTMLElement.prototype.scrollIntoView = () => {
  scrolled += 1;
};

/** The fake desktop shell: the saved setting, each job's state, and every command it was sent. */
const shell = {
  // undefined: a saved state written before the setting existed, which has no such key.
  setting: false as boolean | undefined,
  states: new Map<string, string>(),
  commands: [] as string[],
  listeners: [] as Array<(event: { payload: number }) => void>,
};
const count = (command: string) => shell.commands.filter((item) => item === command).length;
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  transformCallback: (callback: (event: { payload: number }) => void) => {
    shell.listeners.push(callback);
    return shell.listeners.length;
  },
  invoke: async (command: string, args: { jobId?: string } = {}) => {
    shell.commands.push(command);
    if (command === "get_persistent_state") return { notify_job_finished: shell.setting };
    if (command === "job_watch_status") {
      const jobId = args.jobId ?? "";
      return {
        job_id: jobId,
        plan_id: "plan-a",
        job_name: "name",
        state: shell.states.get(jobId) ?? "unknown",
        queue_reason: null,
        elapsed: null,
        time_left: null,
        node: null,
      };
    }
    if (command === "prediction_stream") {
      return { offset: 0, size: 0, boxes: 0, sources: [], progress: null, idle: true, latest: null };
    }
    if (command === "plugin:event|listen") return shell.listeners.length;
    if (command.startsWith("plugin:notification|")) throw new Error(`unexpected plugin command ${command}`);
    return null;
  },
};

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { default: JobWatch } = await import("./JobWatch.tsx");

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

const unmounts: Array<() => Promise<void>> = [];

/**
 * Mounts one job watch as New evaluation does after a submit. `resubmit` gives
 * the same panel another job, as a second Submit job on the same plan does.
 * `more` is what another page gives the watch besides.
 */
async function watch(jobId: string, stateAtSubmit = "pending", more: { section?: "experiment" } = {}) {
  const host = dom.window.document.createElement("div");
  dom.window.document.body.appendChild(host);
  const root = createRoot(host);
  const show = async (id: string, state: string) => {
    const reads = count("job_watch_status");
    await act(async () => {
      root.render(
        React.createElement(JobWatch, {
          profileId: "cluster-a",
          planId: "plan-a",
          initialOutcome: { job_id: id, state, queue_reason: null, plan_id: "plan-a" },
          builtin: true,
          ...more,
        }),
      );
    });
    await until(() => count("job_watch_status") > reads, "the watch read the job's state once when it was shown");
  };
  let mounted = true;
  const unmount = async () => {
    if (!mounted) return;
    mounted = false;
    await act(async () => root.unmount());
    host.remove();
  };
  unmounts.push(unmount);
  await show(jobId, stateAtSubmit);
  return {
    resubmit: show,
    unmount,
    refresh: async () => {
      const before = count("job_watch_status");
      const button = [...host.querySelectorAll("button")].find((item) => item.textContent?.includes("Refresh"));
      assert.ok(button, "the Refresh now button");
      await act(async () => {
        (button as HTMLButtonElement).click();
      });
      await until(() => count("job_watch_status") > before, "Refresh now read the job's state");
    },
  };
}

after(async () => {
  for (const unmount of unmounts) await unmount();
  dom.window.close();
});

test("setting off: a watched job ends and the plugin is not touched at all", async () => {
  shell.setting = false;
  shell.states.set("700001", "running");
  const job = await watch("700001");
  shell.states.set("700001", "completed");
  const settingReads = count("get_persistent_state");
  await job.refresh();
  await until(() => count("get_persistent_state") > settingReads, "the setting was read when the job ended");
  await settle();
  assert.deepEqual(shown, []);
  assert.equal(permissionReads + permissionRequests, 0);
  assert.equal(count("plugin:event|listen"), 0);
});

test("setting on: one notification when the job ends, from the watch's own two status reads", async () => {
  shell.setting = true;
  shell.states.set("700002", "running");
  const reads = count("job_watch_status");
  const job = await watch("700002");
  await settle();
  assert.deepEqual(shown, [], "a running job is not news");
  shell.states.set("700002", "completed");
  await job.refresh();
  await until(() => shown.length === 1, "the notification was sent");
  await job.refresh();
  await settle();

  assert.equal(shown.length, 1, "reading the same end again sends nothing");
  assert.equal(shown[0]?.title, "Coperceive");
  assert.equal(shown[0]?.options.title, "Coperceive");
  assert.equal(shown[0]?.options.body, "Job 700002: finished");
  assert.equal(typeof shown[0]?.options.id, "number");
  assert.deepEqual(Object.keys(shown[0]?.options ?? {}).sort(), ["body", "id", "title"]);
  assert.equal(permissionRequests, 0, "sending never asks for permission");
  // Mount, Refresh, Refresh: the notification added no read of the job's state.
  assert.equal(count("job_watch_status") - reads, 3);
});

test("two views of one job, and a job that had ended before it was watched", async () => {
  shell.setting = true;
  const before = shown.length;
  shell.states.set("700003", "running");
  const left = await watch("700003");
  const right = await watch("700003");
  shell.states.set("700003", "cancelled");
  await left.refresh();
  await right.refresh();
  await until(() => shown.length === before + 1, "one view's read announced the job");
  await settle();
  assert.equal(shown.length, before + 1, "the other view's read did not announce it again");
  assert.equal(shown.at(-1)?.options.body, "Job 700003: cancelled");

  const settingReads = count("get_persistent_state");
  shell.states.set("700004", "failed");
  const old = await watch("700004", "failed");
  await old.refresh();
  await settle();
  assert.equal(shown.length, before + 1, "already ended at first sight: nothing");
  assert.equal(count("get_persistent_state"), settingReads, "the setting is not even read for it");
});

test("a failed job says so with the app's own sentence, and a click shows the job once", async () => {
  shell.setting = true;
  shell.states.set("700005", "running");
  const job = await watch("700005");
  shell.states.set("700005", "failed");
  const before = shown.length;
  await job.refresh();
  await until(() => shown.length === before + 1, "the notification was sent");
  assert.equal(shown.at(-1)?.options.body, "Job 700005: failed. Open the job in Coperceive to see its error output.");
  assert.equal(count("plugin:event|listen"), 1, "one click listener for the whole session");

  let opened = 0;
  dom.window.addEventListener("coperceive-open-evaluation", () => {
    opened += 1;
  });
  const click = shell.listeners[0];
  assert.ok(click, "the page listens for clicks");
  const id = shown.at(-1)?.options.id as number;
  click({ payload: id });
  click({ payload: id });
  click({ payload: id + 1000 });
  assert.equal(opened, 1, "the Evaluation tab is asked for once");
  await until(() => scrolled > 0, "the job's panel is scrolled into view on the next frame");
  await settle();
  assert.equal(scrolled, 1, "once");
});

test("the same plan submitted again: the second job is announced, whatever state the first one ended in", async () => {
  shell.setting = true;
  const before = shown.length;
  shell.states.set("700006", "running");
  const job = await watch("700006");
  shell.states.set("700006", "failed");
  await job.refresh();
  await until(() => shown.length === before + 1, "the first job's end was announced");

  // Submit job again on the same plan: the same panel, a new job number. Until
  // its first read the panel still holds the first job's last state.
  shell.states.set("700007", "running");
  await job.resubmit("700007", "pending");
  await settle();
  assert.equal(shown.length, before + 1, "a new job that is running is not news");
  shell.states.set("700007", "completed");
  await job.refresh();
  await until(() => shown.length === before + 2, "the second job's end was announced");
  await job.refresh();
  await settle();
  assert.deepEqual(
    shown.slice(before).map((item) => item.options.body),
    ["Job 700006: failed. Open the job in Coperceive to see its error output.", "Job 700007: finished"],
  );
});

test("a submit that returned an unknown state: the job is announced once the watch has seen it run", async () => {
  shell.setting = true;
  const before = shown.length;
  shell.states.set("700008", "running");
  const job = await watch("700008", "unknown");
  await settle();
  shell.states.set("700008", "completed");
  await job.refresh();
  await until(() => shown.length === before + 1, "the notification was sent");
  assert.equal(shown.at(-1)?.options.body, "Job 700008: finished");

  // Unknown at submit and already ended at the first read: never seen pending or running.
  shell.states.set("700009", "completed");
  const ended = await watch("700009", "unknown");
  await ended.refresh();
  await settle();
  assert.equal(shown.length, before + 1, "not announced");
});

/**
 * One fixed life of a watched job (shown while running, Refresh, the job ends,
 * Refresh, Refresh) and every command the page sent the shell during it.
 */
async function watchedLife(jobId: string): Promise<string[]> {
  const from = shell.commands.length;
  shell.states.set(jobId, "running");
  const job = await watch(jobId);
  await settle();
  await job.refresh();
  await settle();
  shell.states.set(jobId, "completed");
  await job.refresh();
  await settle();
  await job.refresh();
  await settle();
  await job.unmount();
  return shell.commands.slice(from);
}

test("no extra cluster reads: the watch sends the shell the same commands with the setting off and on", async () => {
  shell.setting = false;
  const off = await watchedLife("700011");
  shell.setting = true;
  const before = shown.length;
  const on = await watchedLife("700012");
  assert.equal(shown.length, before + 1, "with the setting on, the job's end was announced");
  assert.equal(shown.at(-1)?.options.body, "Job 700012: finished");

  // What the notifier may add: one read of the saved setting when a job ends,
  // and one click listener for the session. Neither goes to the cluster.
  const local = new Set(["get_persistent_state", "plugin:event|listen"]);
  const toCluster = (commands: string[]) => commands.filter((command) => !local.has(command));
  assert.deepEqual(toCluster(on), toCluster(off), "the same commands, in the same order");
  assert.deepEqual([...new Set(toCluster(on))].sort(), ["job_watch_status", "prediction_stream"]);
  assert.equal(toCluster(on).filter((command) => command === "job_watch_status").length, 4);
  for (const commands of [off, on]) {
    assert.equal(commands.filter((command) => command === "get_persistent_state").length, 1);
    assert.equal(commands.filter((command) => command.startsWith("plugin:notification|")).length, 0);
  }
  assert.equal(off.includes("plugin:event|listen"), false, "off: no click listener either");
});

test("a saved state without the setting counts as off: nothing is sent and nothing of the plugin is touched", async () => {
  shell.setting = undefined;
  const before = shown.length;
  const touched = permissionReads + permissionRequests;
  const listeners = count("plugin:event|listen");
  shell.states.set("700013", "running");
  const job = await watch("700013");
  shell.states.set("700013", "completed");
  const settingReads = count("get_persistent_state");
  await job.refresh();
  await until(() => count("get_persistent_state") > settingReads, "the setting was read when the job ended");
  await settle();
  assert.equal(shown.length, before);
  assert.equal(permissionReads + permissionRequests, touched);
  assert.equal(count("plugin:event|listen"), listeners);
});

test("a click leads to the section the job was submitted from: New evaluation, or the one the watch names", async () => {
  shell.setting = true;
  const asked: string[] = [];
  const workspace = () => asked.push("workspace");
  const section = (event: Event) => asked.push((event as CustomEvent<{ tab: string }>).detail.tab);
  dom.window.addEventListener("coperceive-open-evaluation", workspace);
  dom.window.addEventListener("coperceive-hpc-section", section);
  try {
    for (const [jobId, more, tab] of [
      ["700021", {}, "evaluation"],
      ["700022", { section: "experiment" }, "experiment"],
    ] as const) {
      shell.states.set(jobId, "running");
      const job = await watch(jobId, "pending", more);
      shell.states.set(jobId, "completed");
      const before = shown.length;
      await job.refresh();
      await until(() => shown.length === before + 1, "the notification was sent");
      asked.length = 0;
      const scrolls = scrolled;
      shell.listeners[0]?.({ payload: shown.at(-1)?.options.id as number });
      // The workspace first: its own event chooses New evaluation, the section event the page.
      assert.deepEqual(asked, ["workspace", tab]);
      await until(() => scrolled > scrolls, "the job's panel is scrolled into view");
      await settle();
      assert.equal(scrolled, scrolls + 1, "once");
    }
  } finally {
    dom.window.removeEventListener("coperceive-open-evaluation", workspace);
    dom.window.removeEventListener("coperceive-hpc-section", section);
  }
});
