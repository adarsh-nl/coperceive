// SPDX-License-Identifier: Apache-2.0
/**
 * "Fetch feature maps…" on both sides: the viewer's block asks, follows the copy and reads
 * the maps once when they have arrived; the main window shows the exact command and runs it
 * only when it is confirmed. The shell is a stub; names are placeholders.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://127.0.0.1/", pretendToBeVisual: true });
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;
Object.defineProperty(globals, "navigator", { value: dom.window.navigator, configurable: true });
for (const name of ["HTMLElement", "HTMLButtonElement", "Node", "Event", "MouseEvent", "KeyboardEvent", "getComputedStyle"]) {
  globals[name] = (dom.window as unknown as Record<string, unknown>)[name];
}
globals.requestAnimationFrame = (callback: FrameRequestCallback) => setTimeout(() => callback(0), 0);
globals.cancelAnimationFrame = (handle: number) => clearTimeout(handle);
globals.IS_REACT_ACT_ENVIRONMENT = true;
const shellWindow = dom.window as unknown as Record<string, unknown>;

/** The block's own timer: a test fires it, so nothing here waits for time. */
const due: (() => void)[] = [];
shellWindow.setTimeout = (callback: () => void) => due.push(callback);
shellWindow.clearTimeout = (handle: number) => {
  if (due[handle - 1]) due[handle - 1] = () => undefined;
};

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { _setInvokeForTesting, _setListenForTesting } = await import("./clusterDatasets.ts");
const { ANOTHER_QUESTION, FeatureFetchPrompt } = await import("./FeatureFetchPrompt.tsx");
const { default: FeatureFetchControls } = await import("../viewer/FeatureFetchControls.tsx");
import type { FetchStanding } from "./featureFetch.ts";

const QUESTION = { run_id: "plan-1790000000-aabbccddeeff", scene_id: "Town03-000" };
const IDS = { runId: QUESTION.run_id, sceneId: QUESTION.scene_id };
const PLAN = { ...QUESTION, server_name: "cluster-a", command: "sh -c 'the script' sh /store run scene", frames: 72, bytes: 2_202_010 };

type Call = { cmd: string; args?: Record<string, unknown> };
const calls: Call[] = [];
let answer: (cmd: string) => unknown = () => undefined;
_setInvokeForTesting(async <T>(cmd: string, args?: Record<string, unknown>): Promise<T> => {
  calls.push({ cmd: cmd.replace("plugin:viewer-bridge|", ""), args });
  return (await answer(cmd)) as T;
});
let emit: (payload: unknown) => void = () => assert.fail("nobody listens");
_setListenForTesting(async <T>(event: string, handler: (payload: T) => void) => {
  assert.equal(event, "fetch-feature-maps");
  emit = (payload) => handler(payload as T);
  return () => undefined;
});

async function settle(change: () => void = () => undefined): Promise<void> {
  await act(async () => {
    change();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

/** Fires the block's timer: the next read of how the fetch stands. */
const nextRead = () => settle(() => due.splice(0).forEach((callback) => callback()));

async function mount(element: React.ReactElement): Promise<{ host: HTMLElement; unmount: () => Promise<void> }> {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await settle(() => root.render(element));
  return {
    host,
    unmount: async () => {
      await settle(() => root.unmount());
      host.remove();
      calls.length = 0;
      due.length = 0;
    },
  };
}

const button = (name: string): HTMLButtonElement => {
  const found = [...document.querySelectorAll("button")].find((item) => item.textContent === name);
  assert.ok(found, `the button ${name}`);
  return found;
};

function inTheViewerWindow(): void {
  shellWindow.__TAURI_INTERNALS__ = {};
  shellWindow.__COPERCEIVE_VIEWER_WINDOW__ = true;
}

async function block(standing: () => FetchStanding) {
  let arrivals = 0;
  answer = (cmd) => (cmd.endsWith("viewer_feature_fetch_state") ? standing() : undefined);
  const view = await mount(React.createElement(FeatureFetchControls, { ...IDS, onArrived: () => (arrivals += 1) }));
  return { ...view, arrivals: () => arrivals };
}

test("in a browser the block says how to copy the maps by hand and asks nobody", async () => {
  delete shellWindow.__TAURI_INTERNALS__;
  delete shellWindow.__COPERCEIVE_VIEWER_WINDOW__;
  const view = await block(() => assert.fail("no shell"));
  assert.equal(view.host.querySelector("button"), null);
  assert.match(view.host.textContent ?? "", /copy the scene's features folder into this copy of the run/);
  assert.deepEqual(calls, []);
  await view.unmount();
});

test("the block asks, follows the copy, and reads the maps once when they have arrived", async () => {
  inTheViewerWindow();
  let phase: FetchStanding["phase"] = "idle";
  const view = await block(() => ({ available: true, phase, message: "" }));
  assert.equal(due.length, 0, "nothing under way: nothing is read again");
  const fetchButton = button("Fetch feature maps…");
  assert.equal(fetchButton.className, "ghost");
  phase = "asked";
  await settle(() => fetchButton.click());
  assert.deepEqual(
    calls.map((call) => call.cmd),
    ["viewer_feature_fetch_state", "viewer_request_feature_fetch", "viewer_feature_fetch_state"],
  );
  assert.deepEqual(calls[1]?.args, IDS);
  assert.match(view.host.querySelector("[role=status]")?.textContent ?? "", /Confirm it there/);
  phase = "copying";
  await nextRead();
  assert.match(view.host.querySelector("[role=status]")?.textContent ?? "", /^Copying them from the cluster/);
  const asked = calls.length;
  await settle(() => button("Fetching feature maps…").click());
  assert.equal(calls.length, asked, "a second press while it copies asks nothing");
  assert.equal(view.arrivals(), 0);
  phase = "done";
  await nextRead();
  assert.equal(view.arrivals(), 1);
  await nextRead();
  assert.equal(view.arrivals(), 1);
  await view.unmount();
  // Opened again on a scene whose copy ended earlier: no arrival, so no endless reading.
  const later = await block(() => ({ available: true, phase: "done", message: "" }));
  assert.equal(later.arrivals(), 0);
  assert.equal(due.length, 0);
  await later.unmount();
});

test("a copy that runs when the scene is opened again is followed to its end", async () => {
  inTheViewerWindow();
  let phase: FetchStanding["phase"] = "copying";
  const view = await block(() => ({ available: true, phase, message: "" }));
  phase = "done";
  await nextRead();
  assert.equal(view.arrivals(), 1);
  await view.unmount();
});

test("a failed copy and a refused request each say why, and can be tried again", async () => {
  inTheViewerWindow();
  const view = await block(() => ({ available: true, phase: "failed", message: "The copy failed. Try again." }));
  assert.equal(view.host.querySelector("[role=alert]")?.textContent, "The copy failed. Try again.");
  answer = () => Promise.reject("Larger than the app fetches.");
  await settle(() => button("Fetch feature maps…").click());
  assert.equal(view.host.querySelector("[role=alert]")?.textContent, "Larger than the app fetches.");
  assert.equal(view.arrivals(), 0);
  await view.unmount();
});

test("a cluster run whose maps cannot be fetched says why, not how to copy them by hand", async () => {
  inTheViewerWindow();
  const why = "This computer does not know where run r1 is on the cluster. Choose Open predictions for the run again, then fetch the maps.";
  let standing: FetchStanding = { available: false, phase: "idle", message: why };
  let view = await block(() => standing);
  assert.equal(view.host.textContent, why);
  assert.equal(view.host.querySelector("[role=alert]")?.textContent, why);
  assert.equal(view.host.querySelector("button"), null);
  await view.unmount();
  // A copy that runs goes on when the server's entry is gone meanwhile, and is still followed.
  standing = { available: false, phase: "copying", message: "" };
  view = await block(() => standing);
  assert.equal(button("Fetching feature maps…").getAttribute("aria-disabled"), "true");
  standing = { available: false, phase: "done", message: "" };
  await nextRead();
  assert.equal(view.arrivals(), 1);
  await view.unmount();
  // The app does not answer: said, and no advice that does not fit.
  view = await block(() => Promise.reject("not allowed.") as unknown as FetchStanding);
  assert.match(view.host.textContent ?? "", /could not say how the fetch of these maps stands: not allowed\. Turn Show/);
  assert.doesNotMatch(view.host.textContent ?? "", /copy the scene's features folder/);
  await view.unmount();
  // A run of a folder on this computer: the shell has no reason to give.
  view = await block(() => ({ available: false, phase: "idle", message: "" }));
  assert.match(view.host.textContent ?? "", /copy the scene's features folder into this copy of the run/);
  assert.equal(view.host.querySelector("[role=alert]"), null);
  await view.unmount();
});

test("the main window shows the exact command with the focus on Cancel and runs it when confirmed", async () => {
  answer = (cmd) => (cmd === "feature_fetch_plan" ? PLAN : undefined);
  const view = await mount(React.createElement(FeatureFetchPrompt));
  assert.equal(document.querySelector("[role=alertdialog]"), null);
  await settle(() => emit(QUESTION));
  const dialog = document.querySelector("[role=alertdialog]");
  assert.equal(dialog?.querySelector("pre")?.textContent, PLAN.command);
  assert.match(dialog?.textContent ?? "", /On cluster-a, this reads the scene's feature maps/);
  assert.match(dialog?.textContent ?? "", /scene Town03-000: maps for 72 samples, 2\.1 MiB\./);
  assert.equal(document.activeElement?.textContent, "Cancel");
  await settle(() => button("Fetch feature maps").click());
  assert.deepEqual(calls, [
    { cmd: "feature_fetch_plan", args: IDS },
    { cmd: "feature_fetch_run", args: { ...IDS, command: PLAN.command } },
  ]);
  assert.equal(document.querySelector("[role=alertdialog]"), null);
  await view.unmount();
});

test("Cancel runs nothing, a plan that fails offers nothing to confirm, and an open dialog stays", async () => {
  answer = () => PLAN;
  const view = await mount(React.createElement(FeatureFetchPrompt));
  await settle(() => emit(QUESTION));
  await settle(() => button("Cancel").click());
  assert.equal(document.querySelector("[role=alertdialog]"), null);
  assert.deepEqual(calls.at(-1), { cmd: "feature_fetch_dismiss", args: { ...IDS, message: "" } });

  answer = (cmd) => (cmd === "feature_fetch_plan" ? Promise.reject("No run of a cluster is open.") : undefined);
  await settle(() => emit(QUESTION));
  assert.equal(button("Fetch feature maps").disabled, true);
  assert.match(document.querySelector("[role=alertdialog]")?.textContent ?? "", /No run of a cluster is open\./);
  await settle(() => button("Cancel").click());

  const other = document.createElement("div");
  other.setAttribute("role", "alertdialog");
  document.body.appendChild(other);
  calls.length = 0;
  await settle(() => emit(QUESTION));
  assert.equal(document.querySelectorAll("[role=alertdialog]").length, 1);
  assert.deepEqual(calls, [{ cmd: "feature_fetch_dismiss", args: { ...IDS, message: ANOTHER_QUESTION } }]);
  other.remove();
  await view.unmount();
});

test("the viewer window may ask and read; only the main window's commands plan and run", () => {
  const file = (path: string) => readFileSync(new URL(`../../../src-tauri/${path}`, import.meta.url), "utf8");
  const shell = file("src/main.rs");
  const bridge = shell.slice(shell.indexOf("fn build_viewer_bridge_plugin"), shell.indexOf("fn start_desktop_controller"));
  const viewerCommands = file("build.rs");
  for (const name of ["viewer_request_feature_fetch", "viewer_feature_fetch_state"]) {
    assert.ok(bridge.includes(`viewer_bridge::${name},`), name);
    assert.ok(viewerCommands.includes(`"${name}"`), name);
  }
  for (const name of ["feature_fetch_plan", "feature_fetch_run", "feature_fetch_dismiss"]) {
    assert.ok(shell.includes(`\n            feature_fetch_commands::${name},\n`), name);
    assert.ok(!bridge.includes(name) && !viewerCommands.includes(name), name);
  }
  assert.ok(file("src/feature_fetch_commands.rs").includes('emit_to("main", "fetch-feature-maps", asked)'));
});
