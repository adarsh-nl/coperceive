// SPDX-License-Identifier: Apache-2.0
/**
 * What Run history shows when the saved servers or the runs of a server cannot be read: the
 * reason and a way to read again, never "Loading" for good, never "no runs", and never the runs
 * of another server. The page is rendered in jsdom and a fake desktop shell answers every
 * command, so no server is reached. Names are made up.
 */
import assert from "node:assert/strict";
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
let calls: { command: string; args: Args }[] = [];
let answers: Record<string, (args: Args) => unknown> = {};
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
const { default: RunHistory } = await import("./RunHistory.tsx");
const { PageHeaderProvider, PublishedActions, createPageHeaderStore } = await import("./components/Page.tsx");
const { emptyProfile } = await import("./hpc.ts");
import type { ServerEntry } from "./hpc.ts";
import type { RunHistoryEntry } from "./runPlan.ts";

// The shell rejects with plain strings, as Tauri does.
const refuse = (reason: string) => () => Promise.reject(reason);

const server = (id: string, name: string) =>
  ({
    id,
    schema_version: 1,
    profile: { ...emptyProfile(name), results_root: "/results", scheduler: "slurm" },
    discovered: null,
    ssh: null,
  }) as ServerEntry;
const A = server("server-a", "Cluster A");
const B = server("server-b", "Cluster B");

const run = (jobId: string): RunHistoryEntry => ({
  job_id: jobId,
  plan_id: `plan-${jobId}`,
  state: "running",
  active: true,
  elapsed: null,
  time_limit: null,
  partition: null,
  started: null,
  ended: null,
  plan_available: true,
});

let unmount: (() => Promise<void>) | null = null;
afterEach(async () => {
  await unmount?.();
  unmount = null;
});
test.after(() => dom.window.close());

/** The page under its header, which holds Refresh. */
async function render(): Promise<void> {
  calls = [];
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  await act(async () => {
    root.render(
      React.createElement(
        PageHeaderProvider,
        { value: createPageHeaderStore() },
        React.createElement(PublishedActions, { page: "history" }),
        React.createElement(RunHistory),
      ),
    );
  });
}

async function until(what: string, ready: () => boolean): Promise<void> {
  for (let round = 0; round < 300; round += 1) {
    if (ready()) return;
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  assert.fail(`timed out waiting for ${what}; the page says: ${shown()}`);
}

const shown = () => document.body.textContent ?? "";
const alerts = () => Array.from(document.querySelectorAll('[role="alert"]'), (item) => item.textContent ?? "");
const button = (label: string) =>
  Array.from(document.querySelectorAll("button")).find((item) => item.textContent?.trim() === label);
const rows = () =>
  Array.from(document.querySelectorAll("[data-row-index]"), (row) => row.querySelector('[role="gridcell"]')?.textContent);
const readsOf = (entry: ServerEntry) =>
  calls.filter(({ command, args }) => command === "list_run_history" && args.profileId === entry.id).length;

async function click(label: string): Promise<void> {
  const target = button(label);
  assert.ok(target, `the button ${label} is there`);
  await act(async () => target.click());
}

async function choose(entry: ServerEntry): Promise<void> {
  const select = document.querySelector<HTMLSelectElement>('select[aria-label="Server profile"]');
  assert.ok(select, "the server list is there");
  await act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLSelectElement.prototype, "value")?.set?.call(select, entry.id);
    select.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  });
}

test("run history: a failed first read says so and stops loading, and Try again reads once more", async () => {
  answers = { list_server_profiles: () => [A], list_run_history: refuse("The server did not answer") };
  await render();
  await until("the reason", () => alerts().length > 0);
  assert.doesNotMatch(shown(), /Loading submitted runs/);
  assert.deepEqual(alerts(), [
    "The runs on Cluster A could not be read. The server did not answer. You can try again, or check the server under Servers.",
  ]);
  assert.doesNotMatch(shown(), /No submitted runs/, "a list that was not read is not an empty one");
  assert.equal(document.querySelector('[aria-label="Filter runs by state"]'), null, "nor does it count no runs");

  await click("Try again");
  await until("the second read", () => readsOf(A) === 2 && button("Try again") !== undefined);
  assert.equal(alerts().length, 1, "it failed again and still says so");

  let answer: (entries: RunHistoryEntry[]) => void = () => undefined;
  const slow = new Promise<RunHistoryEntry[]>((resolve) => {
    answer = resolve;
  });
  answers.list_run_history = () => slow;
  button("Try again")?.focus();
  await click("Try again");
  await until("the third read", () => readsOf(A) === 3);
  await click("Trying again…");
  await act(async () => answer([run("101")]));
  await until("the run", () => rows().length === 1);
  assert.equal(readsOf(A), 3, "a press during a read does not start another one");
  assert.deepEqual(rows(), ["101"]);
  assert.deepEqual(alerts(), []);
  assert.equal(button("Try again"), undefined);
  assert.equal(document.activeElement?.getAttribute("role"), "grid", "the focus is on the runs, not lost");
});

test("run history: a failed read of the saved servers is not shown as loading and can be tried again", async () => {
  answers = { list_server_profiles: refuse("The app did not answer"), list_run_history: () => [run("101")] };
  await render();
  await until("the reason", () => alerts().length > 0);
  assert.doesNotMatch(shown(), /Loading submitted runs/);
  assert.deepEqual(alerts(), [
    "The saved servers could not be read. The app did not answer. Nothing was changed.",
  ]);
  assert.doesNotMatch(shown(), /Add a server in Servers/, "servers that were not read are not missing ones");
  const serverReads = () => calls.filter(({ command }) => command === "list_server_profiles").length;
  let answer: (servers: ServerEntry[]) => void = () => undefined;
  const slow = new Promise<ServerEntry[]>((resolve) => {
    answer = resolve;
  });
  answers.list_server_profiles = () => slow;
  button("Try again")?.focus();
  await click("Try again");
  await until("the second read", () => serverReads() === 2);
  await click("Trying again…");
  await act(async () => answer([A]));
  await until("the run", () => rows().length === 1);
  assert.equal(serverReads(), 2, "a press during a read does not start another one");
  assert.deepEqual(alerts(), []);
  assert.equal(document.activeElement?.getAttribute("role"), "grid", "the focus is on the runs, not lost");
});

test("run history: another server's runs are never shown, also when that server cannot be read", async () => {
  answers = {
    list_server_profiles: () => [A, B],
    list_run_history: ({ profileId }) => (profileId === A.id ? [run("101")] : Promise.reject("No route to host")),
  };
  await render();
  await until("the run on A", () => rows().length === 1 && button("Cancel job…") !== undefined);
  await choose(B);
  await until("the reason", () => alerts().length > 0);
  assert.deepEqual(rows(), []);
  assert.equal(button("Cancel job…"), undefined, "no action on A's job under B's name");
  assert.match(alerts()[0], /^The runs on Cluster B could not be read\. No route to host\. /);
  // Back on A: B's problem is not A's.
  await choose(A);
  await until("the run on A again", () => rows().length === 1 && readsOf(A) === 2);
  assert.deepEqual(alerts(), []);
});

test("run history: the late answer of an earlier read is dropped", async () => {
  let answerA: (entries: RunHistoryEntry[]) => void = () => undefined;
  const late = new Promise<RunHistoryEntry[]>((resolve) => {
    answerA = resolve;
  });
  answers = {
    list_server_profiles: () => [A, B],
    list_run_history: ({ profileId }) => (profileId === A.id ? late : [run("202")]),
  };
  await render();
  await until("the read of A", () => readsOf(A) === 1);
  await choose(B);
  await until("the run on B", () => rows().length === 1);
  await act(async () => {
    answerA([run("101")]);
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  assert.deepEqual(rows(), ["202"]);
});

test("run history: a failed refresh keeps the runs and says that they are the ones last read", async () => {
  answers = { list_server_profiles: () => [A], list_run_history: () => [run("101")] };
  await render();
  await until("the run", () => rows().length === 1 && button("Refresh")?.disabled === false);
  answers.list_run_history = refuse("The server did not answer");
  await click("Refresh");
  await until("the reason", () => alerts().length > 0);
  assert.deepEqual(alerts(), [
    "The list could not be refreshed. The server did not answer. The runs below are shown as they were last read.",
  ]);
  assert.deepEqual(rows(), ["101"]);
  answers.list_run_history = () => [run("101"), run("102")];
  await until("Refresh again", () => button("Refresh")?.disabled === false);
  await click("Refresh");
  await until("both runs", () => rows().length === 2);
  assert.deepEqual(alerts(), []);
});
