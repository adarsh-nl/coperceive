// SPDX-License-Identifier: Apache-2.0
/**
 * The job notifier with the notification plugin's JavaScript API replaced by
 * fakes (`isPermissionGranted`, `requestPermission`, `sendNotification`): no
 * test here can raise a real notification. Job numbers and names are made up.
 */
import assert from "node:assert/strict";
import test from "node:test";
import {
  createJobNotifier,
  FALLBACK_JOB_NAME,
  jobOutcome,
  NOTIFICATION_TITLE,
  notificationText,
  PERMISSION_FAILED,
  PERMISSION_REFUSED,
  safeJobName,
  type NotifierDeps,
  type WatchedJob,
} from "./jobNotifications.ts";

interface FakeOptions {
  enabled?: boolean;
  granted?: boolean | Error;
  answer?: string | Error;
  sendFails?: boolean;
  listenFails?: boolean;
  store?: Map<string, string>;
}

function fakePlugin(options: FakeOptions = {}) {
  const calls = { enabled: 0, isPermissionGranted: 0, requestPermission: 0, sendNotification: 0, onClicked: 0 };
  const sent: Array<{ id: number; title: string; body: string }> = [];
  const store = options.store ?? new Map<string, string>();
  let click: ((id: number) => void) | null = null;
  const deps: NotifierDeps = {
    enabled: async () => {
      calls.enabled += 1;
      return options.enabled ?? true;
    },
    isPermissionGranted: async () => {
      calls.isPermissionGranted += 1;
      if (options.granted instanceof Error) throw options.granted;
      return options.granted ?? true;
    },
    requestPermission: async () => {
      calls.requestPermission += 1;
      if (options.answer instanceof Error) throw options.answer;
      return options.answer ?? "granted";
    },
    sendNotification: (notification) => {
      calls.sendNotification += 1;
      if (options.sendFails) throw new Error("no notification service");
      sent.push(notification);
    },
    onClicked: async (handler) => {
      calls.onClicked += 1;
      if (options.listenFails) throw new Error("no event listener");
      click = handler;
    },
    storage: {
      getItem: (key) => store.get(key) ?? null,
      setItem: (key, value) => {
        store.set(key, value);
      },
    },
    firstId: 100,
  };
  return { deps, calls, sent, store, options, click: (id: number) => click?.(id) };
}

const run = (jobId: string, extra: Partial<WatchedJob> = {}): WatchedJob => ({
  profileId: "cluster-a",
  jobId,
  name: `Job ${jobId}`,
  failureSummary: "Open the job in Coperceive to see its error output.",
  ...extra,
});

const pluginCalls = (calls: ReturnType<typeof fakePlugin>["calls"]) =>
  calls.isPermissionGranted + calls.requestPermission + calls.sendNotification + calls.onClicked;

test("off: a job that ends calls nothing of the notification plugin, also after the setting is turned on", async () => {
  const fake = fakePlugin({ enabled: false });
  const notifier = createJobNotifier(fake.deps);
  await notifier.observe(run("700001"), "pending");
  await notifier.observe(run("700001"), "running");
  assert.equal(fake.calls.enabled, 0, "the setting is not even read while the job is pending or running");
  await notifier.observe(run("700001"), "completed");
  assert.equal(fake.calls.enabled, 1);
  assert.equal(pluginCalls(fake.calls), 0);

  fake.options.enabled = true;
  await notifier.observe(run("700001"), "completed");
  assert.equal(pluginCalls(fake.calls), 0, "an end that passed while the setting was off is not announced later");
});

test("on: one notification with the job's name and state for finished, failed and cancelled", async () => {
  const fake = fakePlugin();
  const notifier = createJobNotifier(fake.deps);
  const prepare = run("700002", {
    name: "Preparation of OPV2V · test (job 700002)",
    failureSummary: "Check the job log on the cluster, then prepare again.",
  });
  for (const [job, state] of [
    [run("700001"), "completed"],
    [prepare, "failed"],
    [run("700003"), "cancelled"],
  ] as const) {
    await notifier.observe(job, "pending");
    await notifier.observe(job, "running");
    await notifier.observe(job, state);
  }
  assert.deepEqual(fake.sent, [
    { id: 100, title: "Coperceive", body: "Job 700001: finished" },
    {
      id: 101,
      title: "Coperceive",
      body: "Preparation of OPV2V · test (job 700002): failed. Check the job log on the cluster, then prepare again.",
    },
    { id: 102, title: "Coperceive", body: "Job 700003: cancelled" },
  ]);
  assert.equal(NOTIFICATION_TITLE, "Coperceive");
  assert.equal(fake.calls.requestPermission, 0, "sending never asks for permission");
  assert.equal(fake.calls.onClicked, 1, "one click listener for the session");
});

test("once per job: two views, repeated reads, a failed poll and a changed state do not repeat it", async () => {
  const fake = fakePlugin();
  const notifier = createJobNotifier(fake.deps);
  const first = run("700010");
  const second = run("700010", { name: "Preparation of V2XSET · train (job 700010)" });
  await notifier.observe(first, "pending");
  await notifier.observe(second, "pending");
  // Both views read the end in the same turn, before either delivery has finished.
  await Promise.all([notifier.observe(first, "completed"), notifier.observe(second, "completed")]);
  assert.equal(fake.sent.length, 1);
  assert.equal(fake.sent[0]?.body, "Job 700010: finished");
  // A poll that failed hands nothing over; the next good one repeats the state.
  await notifier.observe(first, "completed");
  await notifier.observe(second, "completed");
  await notifier.observe(first, "running");
  await notifier.observe(first, "failed");
  assert.equal(fake.sent.length, 1);
  // Another job on another server with the same number is another job.
  const other = run("700010", { profileId: "cluster-b" });
  await notifier.observe(other, "running");
  await notifier.observe(other, "cancelled");
  assert.deepEqual(fake.sent.map((item) => item.body), ["Job 700010: finished", "Job 700010: cancelled"]);
});

test("a job that had already ended when the app first saw it is never announced", async () => {
  const fake = fakePlugin();
  const notifier = createJobNotifier(fake.deps);
  for (const state of ["completed", "failed", "cancelled"]) {
    const job = run(`7001-${state}`, { name: "Job 7001" });
    await notifier.observe(job, state);
    await notifier.observe(job, state);
    await notifier.observe(job, "completed");
    // Not even a scheduler that lists it as running afterwards reopens it.
    await notifier.observe(job, "running");
    await notifier.observe(job, "failed");
  }
  assert.equal(fake.calls.enabled, 0);
  assert.equal(pluginCalls(fake.calls), 0);
});

test("an unknown state at submit decides nothing: the first known state does", async () => {
  const fake = fakePlugin();
  const notifier = createJobNotifier(fake.deps);
  // The scheduler had not listed the job yet when the submit returned; the watch then sees it run.
  const submitted = run("700015");
  for (const state of ["unknown", "unknown", "pending", "running", "completed", "completed"]) {
    await notifier.observe(submitted, state);
  }
  assert.deepEqual(fake.sent.map((item) => item.body), ["Job 700015: finished"], "announced once");

  // Unknown, then already ended at the first known state: the app never saw it pending or running.
  const ended = run("700016");
  for (const state of ["unknown", "completed", "running", "failed"]) await notifier.observe(ended, state);
  assert.equal(fake.sent.length, 1, "not announced");

  // Unknown at first sight does not hide a job that was announced before a restart.
  const store = new Map([["coperceive-job-notified", JSON.stringify(["cluster-a|700017"])]]);
  const later = fakePlugin({ store });
  const restarted = createJobNotifier(later.deps);
  for (const state of ["unknown", "running", "completed"]) await restarted.observe(run("700017"), state);
  assert.equal(pluginCalls(later.calls), 0);
});

test("a job seen running whose state is unknown for a while is announced when its end is known", async () => {
  const fake = fakePlugin();
  const notifier = createJobNotifier(fake.deps);
  await notifier.observe(run("700020"), "running");
  await notifier.observe(run("700020"), "unknown");
  assert.equal(fake.sent.length, 0);
  await notifier.observe(run("700020"), "completed");
  assert.deepEqual(fake.sent.map((item) => item.body), ["Job 700020: finished"]);
  assert.equal(jobOutcome("completed"), "finished");
  assert.equal(jobOutcome("failed"), "failed");
  assert.equal(jobOutcome("cancelled"), "cancelled");
  for (const state of ["pending", "running", "unknown", "", "COMPLETED"]) assert.equal(jobOutcome(state), null);
});

test("after a restart a job announced before is not announced again", async () => {
  const store = new Map<string, string>();
  const before = fakePlugin({ store });
  const first = createJobNotifier(before.deps);
  await first.observe(run("700030"), "running");
  await first.observe(run("700030"), "completed");
  assert.equal(before.sent.length, 1);

  // A new session: a new notifier over the same storage. Even a scheduler that
  // reports the old job as running again cannot make it news twice.
  const after = fakePlugin({ store });
  const second = createJobNotifier(after.deps);
  await second.observe(run("700030"), "running");
  await second.observe(run("700030"), "completed");
  assert.equal(pluginCalls(after.calls), 0);
  await second.observe(run("700031"), "running");
  await second.observe(run("700031"), "failed");
  assert.equal(after.sent.length, 1, "a job that is new in this session is announced");

  // The remembered list is bounded and survives unreadable storage.
  for (let n = 0; n < 230; n += 1) {
    await second.observe(run(`8${n}`), "running");
    await second.observe(run(`8${n}`), "completed");
  }
  const kept = JSON.parse(store.get("coperceive-job-notified") ?? "[]") as string[];
  assert.equal(kept.length, 200);
  assert.equal(kept.at(-1), "cluster-a|8229");
  store.set("coperceive-job-notified", "{not json");
  const third = createJobNotifier(fakePlugin({ store }).deps);
  await third.observe(run("700032"), "running");
  await assert.doesNotReject(third.observe(run("700032"), "completed"));
});

test("without the system's permission nothing is sent and nothing is asked", async () => {
  for (const granted of [false, new Error("the permission check failed")]) {
    const fake = fakePlugin({ granted });
    const notifier = createJobNotifier(fake.deps);
    await notifier.observe(run("700040"), "running");
    await assert.doesNotReject(notifier.observe(run("700040"), "completed"));
    assert.equal(fake.calls.isPermissionGranted, 1);
    assert.equal(fake.calls.requestPermission + fake.calls.sendNotification + fake.calls.onClicked, 0);
  }
});

test("a notification that cannot be sent, or a click listener that cannot start, breaks nothing", async () => {
  const failing = fakePlugin({ sendFails: true });
  const notifier = createJobNotifier(failing.deps);
  await notifier.observe(run("700050"), "running");
  await assert.doesNotReject(notifier.observe(run("700050"), "completed"));
  assert.equal(failing.calls.sendNotification, 1);
  await notifier.observe(run("700050"), "completed");
  assert.equal(failing.calls.sendNotification, 1, "no retry");

  const deaf = fakePlugin({ listenFails: true });
  const other = createJobNotifier(deaf.deps);
  for (const id of ["700051", "700052"]) {
    await other.observe(run(id), "running");
    await other.observe(run(id), "completed");
  }
  assert.equal(deaf.sent.length, 2, "the notifications are still shown");
  assert.equal(deaf.calls.onClicked, 1, "the listener is tried once");
});

test("turning the setting on: asks only when needed, and says why it stays off", async () => {
  const granted = fakePlugin({ granted: true });
  assert.deepEqual(await createJobNotifier(granted.deps).askPermission(), { ok: true });
  assert.equal(granted.calls.requestPermission, 0, "already allowed: no prompt");

  const asked = fakePlugin({ granted: false, answer: "granted" });
  assert.deepEqual(await createJobNotifier(asked.deps).askPermission(), { ok: true });
  assert.equal(asked.calls.requestPermission, 1);

  for (const answer of ["denied", "default", "prompt"]) {
    const refused = fakePlugin({ granted: false, answer });
    assert.deepEqual(await createJobNotifier(refused.deps).askPermission(), { ok: false, message: PERMISSION_REFUSED });
  }
  const throws = fakePlugin({ granted: false, answer: new Error("the request failed") });
  assert.deepEqual(await createJobNotifier(throws.deps).askPermission(), { ok: false, message: PERMISSION_FAILED });
  const broken = fakePlugin({ granted: new Error("the check failed") });
  assert.deepEqual(await createJobNotifier(broken.deps).askPermission(), { ok: false, message: PERMISSION_FAILED });
  assert.equal(broken.calls.requestPermission, 0);

  for (const fake of [granted, asked, throws, broken]) {
    assert.equal(fake.calls.sendNotification + fake.calls.enabled, 0, "asking sends nothing");
  }
  // Each message says what happened and what the user can do.
  assert.match(PERMISSION_REFUSED, /does not allow Coperceive to show notifications.*stays off.*system settings.*turn it on again/);
  assert.match(PERMISSION_FAILED, /could not ask.*stays off.*Restart Coperceive and try again/);
});

test("the text holds the job's name and state; a name shaped like a path, an address, a host or a token is replaced", () => {
  assert.equal(notificationText("Job 700001", "finished"), "Job 700001: finished");
  assert.equal(notificationText("Job 700001", "cancelled", "ignored unless it failed"), "Job 700001: cancelled");
  assert.equal(notificationText("Job 700001", "failed"), "Job 700001: failed");
  assert.equal(notificationText("Job 700001", "failed", "Run failed.\nsecond line"), "Job 700001: failed. Run failed.");
  assert.equal(notificationText("Job 700001", "failed", "   "), "Job 700001: failed");

  const hostile = [
    "/home/<you>/results/run-1",
    "C:\\Users\\someone\\run",
    "someone@login.example.edu",
    "login.example.edu",
    "~someone",
    "../../etc",
    "plan-1790000000-aabbccddeeff",
    "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6",
    "",
    "\u0007\u001b\n",
  ];
  for (const name of hostile) {
    assert.equal(safeJobName(name), FALLBACK_JOB_NAME, JSON.stringify(name));
    assert.equal(notificationText(name, "finished"), "Cluster job: finished");
    assert.equal(notificationText("Job 1", "failed", name), "Job 1: failed", `summary ${JSON.stringify(name)}`);
  }
  assert.equal(safeJobName("  Job\u0000 12\n34\t "), "Job 12 34", "control characters become single spaces");
  const long = safeJobName("word ".repeat(100));
  assert.equal(long.length <= 80, true);
  assert.ok(long.endsWith("…"));
  const summary = notificationText("Job 1", "failed", "word ".repeat(100));
  assert.equal(summary.length <= "Job 1: failed. ".length + 120, true);
  assert.equal(safeJobName("Preparation of V2V4REAL · test (job 700002_3)"), "Preparation of V2V4REAL · test (job 700002_3)");

  // A replaced name keeps the job number, so two such notifications can be told apart.
  const odd = "Preparation of OPV2V · runs/2021 (job 700003)";
  assert.equal(safeJobName(odd, "700003"), "Cluster job 700003");
  assert.equal(notificationText(odd, "cancelled", "", "700003"), "Cluster job 700003: cancelled");
  assert.equal(notificationText(odd, "failed", "Run failed.", "700004"), "Cluster job 700004: failed. Run failed.");
  for (const notANumber of ["", "700003_1", "70 0003", "-1", "plan-17", "/tmp/700003", "1".repeat(21)]) {
    assert.equal(safeJobName(odd, notANumber), FALLBACK_JOB_NAME, JSON.stringify(notANumber));
  }
  assert.equal(safeJobName("Job 700005", "700005"), "Job 700005", "a name that may be shown is shown as it is");

  // What the check cannot see: a bare word has no shape of a path, an address or a host,
  // and a numeric network address or a short token has none it looks for either.
  // Such text stays out because the watchers never put any into a name.
  for (const bare of ["someone", "login", "login.example", "10.0.0.1", "a1b2c3d4e5f6"]) {
    assert.equal(safeJobName(bare), bare);
  }
});

test("a click opens the job once, and only for a notification of this session", async () => {
  const fake = fakePlugin();
  const notifier = createJobNotifier(fake.deps);
  const opened: string[] = [];
  for (const id of ["700060", "700061"]) {
    await notifier.observe(run(id), "running");
    await notifier.observe(run(id, { open: () => opened.push(id) }), "completed");
  }
  await notifier.observe(run("700062", { open: undefined }), "running");
  await notifier.observe(run("700062", { open: undefined }), "completed");
  assert.deepEqual(fake.sent.map((item) => item.id), [100, 101, 102]);

  fake.click(999);
  fake.click(102);
  assert.deepEqual(opened, [], "an unknown notification, or one with nothing to open, does nothing");
  fake.click(101);
  fake.click(101);
  fake.click(100);
  assert.deepEqual(opened, ["700061", "700060"]);

  // Only the latest 20 notifications keep something to open.
  for (let n = 0; n < 21; n += 1) {
    await notifier.observe(run(`9${n}`), "running");
    await notifier.observe(run(`9${n}`, { open: () => opened.push(`9${n}`) }), "completed");
  }
  fake.click(103);
  assert.deepEqual(opened, ["700061", "700060"], "the oldest was dropped");
  fake.click(104);
  assert.equal(opened.at(-1), "91");
});

test("a name that may not be shown is replaced in the notification itself, with the job number kept", async () => {
  const fake = fakePlugin();
  const notifier = createJobNotifier(fake.deps);
  const job = run("700080", { name: "Preparation of OPV2V · ../test (job 700080)", failureSummary: "See /home/<you>/log." });
  await notifier.observe(job, "pending");
  await notifier.observe(job, "failed");
  assert.deepEqual(fake.sent.map((item) => item.body), ["Cluster job 700080: failed"]);
});
