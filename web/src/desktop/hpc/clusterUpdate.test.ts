// SPDX-License-Identifier: Apache-2.0
/**
 * "Update on the cluster…" in the cluster version warning, rendered in jsdom: when it
 * is offered, what the confirmation dialog says, that the focus starts on Cancel and
 * Esc cancels, that only the dialog's Update runs, and only the command it showed, the
 * streamed output, Stop, and what the warning says afterwards. Every app command is
 * answered by the test seam of clusterDatasets.ts; names and paths are made up.
 */
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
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
// Only marks the page as the desktop app; every command goes through the seam below.
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {};

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { ClusterVersionBanner } = await import("./DatasetView.tsx");
const { _setInvokeForTesting, _setListenForTesting } = await import("../clusterDatasets.ts");
import type { ClusterUpdateCheck, ClusterUpdateDone } from "../clusterDatasets.ts";
import type { ClusterVersionStatus } from "../hpc.ts";

const FOLDER = "/home/u/my copy";
const COMMAND =
  "git -C '/home/u/my copy' fetch --tags origin && git -C '/home/u/my copy' checkout v0.2.0 && " +
  "/home/u/venv/bin/python -m pip install -e '/home/u/my copy'";
const SERVER = { id: "profile-1", name: "Cluster A", hostAlias: "cluster-a" };

function older(overrides: Partial<ClusterVersionStatus> = {}): ClusterVersionStatus {
  return {
    verdict: "older",
    found: "0.1.3",
    appVersion: "0.2.0",
    install: { kind: "git_checkout", location: FOLDER, gitCommit: "0123456789abcdef", gitRef: "main" },
    update: COMMAND,
    updateNote: null,
    message: "The cluster's coperceive is 0.1.3 (a git checkout of main), older than this app (0.2.0).",
    ...overrides,
  };
}

function ready(overrides: Partial<ClusterUpdateCheck> = {}): ClusterUpdateCheck {
  return {
    outcome: "ready",
    message: "",
    installKind: "git_checkout",
    location: FOLDER,
    current: "on branch main at 0123456",
    found: "0.1.3",
    appVersion: "0.2.0",
    tag: "v0.2.0",
    command: COMMAND,
    ...overrides,
  };
}

interface Call {
  command: string;
  args: Record<string, unknown>;
}
let calls: Call[] = [];
type Answer = (args: Record<string, unknown>) => Promise<unknown>;
let answers: Record<string, Answer> = {};
let listeners: Array<(payload: unknown) => void> = [];

_setListenForTesting(async (_event, handler) => {
  const listener = handler as (payload: unknown) => void;
  listeners.push(listener);
  return () => {
    listeners = listeners.filter((item) => item !== listener);
  };
});
_setInvokeForTesting(async (command, args) => {
  calls.push({ command, args: args ?? {} });
  const answer = answers[command];
  if (!answer) throw new Error(`unexpected command ${command}`);
  return (await answer(args ?? {})) as never;
});

function deferred<T>(): { promise: Promise<T>; resolve: (value: T) => void; reject: (error: Error) => void } {
  let resolve: (value: T) => void = () => undefined;
  let reject: (error: Error) => void = () => undefined;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

async function flush(): Promise<void> {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const updates: ClusterVersionStatus[] = [];

function Harness({ initial, withServer }: { initial: ClusterVersionStatus; withServer: boolean }) {
  const [status, setStatus] = React.useState(initial);
  return React.createElement(ClusterVersionBanner, {
    status,
    server: withServer ? SERVER : undefined,
    onUpdated: (next: ClusterVersionStatus) => {
      updates.push(next);
      setStatus(next);
    },
  });
}

async function render(status: ClusterVersionStatus, withServer = true) {
  calls = [];
  answers = {};
  listeners = [];
  updates.length = 0;
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(Harness, { initial: status, withServer }));
  });
  return {
    host,
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

function button(label: string): HTMLButtonElement | undefined {
  return Array.from(document.querySelectorAll("button")).find((item) => item.textContent?.trim() === label);
}

function dialog(): HTMLElement | null {
  return document.querySelector<HTMLElement>('[role="alertdialog"]');
}

async function click(target: HTMLButtonElement | undefined): Promise<void> {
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

function emit(requestId: unknown, line: string): void {
  act(() => {
    for (const listener of listeners) listener({ requestId, kind: "update", event: "output", line, elapsedMs: 5 });
  });
}

test("only a git checkout of a server gets the button", async () => {
  for (const [status, withServer, offered] of [
    [older(), true, true],
    [older(), false, false],
    [older({ updateNote: "in the environment that provides coperceive" }), true, false],
    [older({ install: { kind: "wheel", location: "/env/site-packages", gitCommit: null, gitRef: null } }), true, false],
    [older({ update: "", updateNote: "Rebuild the image with coperceive 0.2.0." }), true, false],
    [older({ verdict: "same", message: null }), true, false],
    // Only a final release of the app has a release tag to move to.
    [older({ appVersion: " 0.2.0 " }), true, true],
    [older({ appVersion: "0.2.0-rc.1" }), true, false],
    [older({ appVersion: "0.2.0.dev0" }), true, false],
    [older({ appVersion: "0.2.0+abc" }), true, false],
  ] as const) {
    const { unmount } = await render(status, withServer);
    try {
      assert.equal(Boolean(button("Update on the cluster…")), offered, JSON.stringify(status));
    } finally {
      await unmount();
    }
  }
});

test("the dialog shows the check's facts and the exact command, starts on Cancel, and Esc cancels", async () => {
  const { unmount } = await render(older());
  try {
    const checked = deferred<ClusterUpdateCheck>();
    answers.cluster_update_check = () => checked.promise;
    answers.cancel_cluster_command = async () => undefined;
    await click(button("Update on the cluster…"));
    const opened = dialog();
    assert.ok(opened, "the dialog is open");
    assert.equal(document.activeElement?.textContent, "Cancel", "the focus starts on Cancel");
    assert.equal(button("Update")?.disabled, true, "nothing to confirm while the check runs");
    assert.equal(calls[0]?.command, "cluster_update_check");
    assert.equal(calls[0]?.args.profileId, "profile-1");
    await act(async () => checked.resolve(ready()));
    const text = opened.textContent ?? "";
    assert.match(text, /Update coperceive on the cluster\?/);
    assert.match(text, /Server: Cluster A \(cluster-a\)/);
    assert.match(text, /Checkout folder: \/home\/u\/my copy/);
    assert.match(text, /Now: on branch main at 0123456, coperceive 0\.1\.3/);
    assert.match(text, /Moves to: release v0\.2\.0/);
    assert.match(text, /This changes files in that folder on the cluster\. It does not submit any job\./);
    assert.equal(opened.querySelector("pre")?.textContent, COMMAND, "the command exactly as it will run");
    assert.equal(opened.querySelectorAll("input").length, 0, "no choice to remember");
    assert.doesNotMatch(text, /remember|don.t ask/i);
    assert.equal(button("Update")?.disabled, false);
    assert.equal(document.activeElement?.textContent, "Cancel", "still on Cancel once the command is shown");
    await press("Escape");
    assert.equal(dialog(), null, "Esc closes the dialog");
    assert.ok(!calls.some((call) => call.command === "cluster_update_run"), "nothing ran");
    assert.deepEqual(
      calls.find((call) => call.command === "cancel_cluster_command")?.args,
      { requestId: calls[0]?.args.requestId },
      "the check is stopped",
    );
  } finally {
    await unmount();
  }
});

test("a refused check offers nothing to confirm and says why", async () => {
  const { unmount } = await render(older());
  try {
    const why = `The checkout ${FOLDER} has 2 changed or untracked files, so nothing was run.`;
    answers.cluster_update_check = async () => ready({ outcome: "changes", message: why });
    await click(button("Update on the cluster…"));
    assert.match(dialog()?.textContent ?? "", /has 2 changed or untracked files, so nothing was run\./);
    assert.equal(dialog()?.querySelector("pre"), null, "no command is shown");
    assert.equal(button("Update")?.disabled, true);
    await click(button("Cancel"));
    assert.equal(dialog(), null);
    assert.ok(!calls.some((call) => call.command === "cluster_update_run"));
  } finally {
    await unmount();
  }
});

test("Update runs the shown command once, streams its output, and Stop stops it", async () => {
  const { unmount } = await render(older());
  try {
    const run = deferred<ClusterUpdateDone>();
    answers.cluster_update_check = async () => ready();
    answers.cluster_update_run = () => run.promise;
    answers.cancel_cluster_command = async () => undefined;
    await click(button("Update on the cluster…"));
    await click(button("Update"));
    assert.equal(dialog(), null, "the dialog closes when the update starts");
    const runs = calls.filter((call) => call.command === "cluster_update_run");
    assert.equal(runs.length, 1);
    assert.equal(runs[0]?.args.command, COMMAND);
    assert.equal(runs[0]?.args.profileId, "profile-1");
    const requestId = runs[0]?.args.requestId;
    assert.equal(document.activeElement?.textContent, "Stop update", "the focus moves to Stop");
    emit(requestId, "From /srv/origin");
    emit("another request", "not this one");
    emit(requestId, "Obtaining file:///home/u/my%20copy");
    assert.equal(
      document.querySelector('[role="log"]')?.textContent,
      "From /srv/origin\nObtaining file:///home/u/my%20copy",
    );
    await click(button("Stop update"));
    assert.deepEqual(calls.at(-1), { command: "cancel_cluster_command", args: { requestId } });
    assert.equal(button("Stopping…")?.disabled, true);
    const stopped = `Stopped. The folder ${FOLDER} may be half-updated. To finish, run this on the cluster: ${COMMAND}`;
    await act(async () => run.reject(new Error(stopped)));
    await flush();
    assert.equal(document.querySelector('[role="alert"]')?.textContent, stopped);
    assert.ok(button("Update on the cluster…"), "it can be tried again, with a new confirmation");
    assert.equal(updates.length, 0, "the status is unchanged");
  } finally {
    await unmount();
  }
});

test("a successful update replaces the status and the warning says the copy is now current", async () => {
  const { host, unmount } = await render(older());
  try {
    answers.cluster_update_check = async () => ready();
    const same = older({ verdict: "same", found: "0.2.0", message: null });
    const message = "coperceive on the cluster is now 0.2.0, the same as this app.";
    answers.cluster_update_run = async () => ({ status: same, message });
    await click(button("Update on the cluster…"));
    await click(button("Update"));
    await flush();
    assert.deepEqual(updates, [same]);
    assert.equal(host.textContent, message);
    assert.equal(button("Update on the cluster…"), undefined);
  } finally {
    await unmount();
  }
});

test("the result stays when the status read afterwards no longer offers the update", async () => {
  const { host, unmount } = await render(older());
  try {
    answers.cluster_update_check = async () => ready();
    const unreadable = older({
      verdict: "unreadable",
      found: null,
      install: { kind: "unknown", location: null, gitCommit: null, gitRef: null },
      update: "",
      message: null,
    });
    const message =
      "The update finished, but the cluster's coperceive now reports no version, not 0.2.0. Read the output " +
      `above, then check the copy in ${FOLDER} on the cluster.`;
    answers.cluster_update_run = async () => ({ status: unreadable, message });
    await click(button("Update on the cluster…"));
    await click(button("Update"));
    await flush();
    assert.deepEqual(updates, [unreadable]);
    assert.equal(button("Update on the cluster…"), undefined, "this copy is no longer offered");
    assert.equal(host.querySelector('[role="alert"]')?.textContent, message, "the result is still shown");
    assert.match(host.textContent ?? "", /could not be read/, "under the new warning");
  } finally {
    await unmount();
  }
});

test("only the update component asks the app to run the update", () => {
  const sources = new URL("../../", import.meta.url);
  const callers: string[] = [];
  for (const name of readdirSync(sources, { recursive: true, encoding: "utf8" })) {
    if (!/\.tsx?$/.test(name) || name.endsWith(".test.ts")) continue;
    const text = readFileSync(new URL(name, sources), "utf8");
    if (text.includes("cluster_update_run")) callers.push(`invoke:${name}`);
    if (/clusterUpdateRun\(/.test(text) && !text.includes("export async function clusterUpdateRun")) {
      callers.push(`call:${name}`);
    }
  }
  assert.deepEqual(callers.sort(), ["call:desktop/hpc/ClusterUpdate.tsx", "invoke:desktop/clusterDatasets.ts"]);
});
