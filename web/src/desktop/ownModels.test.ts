// SPDX-License-Identifier: Apache-2.0
/**
 * "Bring your own model" beside the model step, rendered in jsdom: that it asks nothing until
 * it is opened, the problems at their fields, the exact command in the shared confirmation
 * dialog with the focus on Cancel, that only the dialog's button sends it, the output and
 * Stop, the state after each end, a command an earlier screen started, and the removal. Every
 * app command is answered by the test seam of clusterDatasets.ts; names and paths are made up.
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
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {};

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { OwnModels } = await import("./OwnModels.tsx");
const { LIMIT_MINUTES, stateLabel, stateSource } = await import("./ownModelData.ts");
const { _setInvokeForTesting, _setListenForTesting } = await import("./clusterDatasets.ts");
import type { CodeState, OwnModel } from "./ownModelData.ts";

const source = (path: string) => readFileSync(new URL(`../../../${path}`, import.meta.url), "utf8");
const vectors = JSON.parse(source("tests/fixtures/model_code/vectors.json")) as {
  limits: { clone: number };
  messages: Record<string, string>;
};

const COMMIT = "0123456789abcdef0123456789abcdef01234567";
const KEY = `github.com/example-lab/example-model/${COMMIT}`;
const FOLDER = `/data/lab/runs/coperceive-models/${KEY}`;
const CLONE = `sh -c 'the clone script, with "$1" and <b>no</b> markup' sh ${FOLDER}`;

function model(overrides: Partial<OwnModel> = {}): OwnModel {
  return {
    key: KEY,
    url: "https://github.com/example-lab/example-model.git",
    commit: COMMIT,
    package: "example_pkg",
    python: "/opt/envs/a/bin/python",
    state: "not_cloned",
    report: null,
    folder: FOLDER,
    cloneCommand: CLONE,
    problem: null,
    running: null,
    ...overrides,
  };
}

function after(state: CodeState, message: string): OwnModel {
  return model({ state, report: { state, folder: FOLDER, atMs: 1_700_000_000_000, message } });
}

let calls: { command: string; args: Record<string, unknown> }[] = [];
let answers: Record<string, (args: Record<string, unknown>) => unknown> = {};
let listeners: ((payload: unknown) => void)[] = [];
_setListenForTesting(async (_event, handler) => {
  const listener = handler as (payload: unknown) => void;
  listeners.push(listener);
  return () => {
    listeners = listeners.filter((item) => item !== listener);
  };
});
_setInvokeForTesting(async (command, args) => {
  calls.push({ command, args: args ?? {} });
  if (!answers[command]) throw new Error(`unexpected command ${command}`);
  return (await answers[command](args ?? {})) as never;
});

async function settled(work: () => void = () => undefined) {
  await act(async () => {
    work();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function mount(given: typeof answers) {
  calls = [];
  answers = given;
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  const server = { id: "server-1", name: "Cluster A" };
  await settled(() => root.render(React.createElement(OwnModels, { server })));
  return {
    host,
    close: async () => {
      await settled(() => root.unmount());
      host.remove();
    },
  };
}

const button = (label: string, within: ParentNode = document) =>
  [...within.querySelectorAll("button")].find((item) => item.textContent === label);
async function press(label: string, within: ParentNode = document) {
  const found = button(label, within);
  assert.ok(found && !found.disabled, `${label} can be pressed`);
  await settled(() => found.click());
}
const dialog = () => document.querySelector<HTMLElement>('[role="alertdialog"]');
const sent = () => calls.filter(({ command }) => command === "model_code_clone");

async function type(host: Element, label: RegExp, value: string) {
  const found = [...host.querySelectorAll("label")].find((item) => label.test(item.textContent ?? ""));
  const input = document.getElementById(found?.htmlFor ?? "") as HTMLInputElement;
  const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
  await settled(() => {
    setter.call(input, value);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  return input;
}

test("nothing is asked until the panel is opened, and it says how such a model is run", async () => {
  const { host, close } = await mount({ model_code_list: () => [] });
  assert.deepEqual(calls, []);
  assert.equal(button("Bring your own model…", host)?.getAttribute("aria-expanded"), "false");
  await press("Bring your own model…");
  assert.deepEqual(calls, [{ command: "model_code_list", args: { profileId: "server-1" } }]);
  assert.match(host.textContent ?? "", /done with the command line for\s+now: coperceive model build and coperceive model run/);
  assert.match(host.textContent ?? "", /No model code is registered for Cluster A\./);
  await close();
  assert.deepEqual(listeners, []);
});

test("a refused registration shows the shell's own text at each field and keeps the form", async () => {
  let problems = [
    { field: "url", message: vectors.messages.url_credentials },
    { field: "commit", message: vectors.messages.commit },
  ];
  const { host, close } = await mount({
    model_code_list: () => [],
    model_code_register: () => ({ codes: problems.length ? [] : [model()], problems }),
  });
  await press("Bring your own model…");
  const url = await type(host, /^Repository address/, " https://user:token@github.com/o/r ");
  const commit = await type(host, /^Full commit/, "main");
  await type(host, /^Python package/, "example_pkg");
  await press("Register");
  assert.deepEqual(calls.at(-1), {
    command: "model_code_register",
    args: {
      profileId: "server-1",
      code: { url: "https://user:token@github.com/o/r", commit: "main", package: "example_pkg", python: "" },
    },
  });
  for (const [input, text] of [[url, vectors.messages.url_credentials], [commit, vectors.messages.commit]] as const) {
    assert.equal(input.getAttribute("aria-invalid"), "true");
    assert.equal(document.getElementById(input.getAttribute("aria-describedby") ?? "")?.textContent, text);
  }
  assert.equal(commit.value, "main");
  problems = [];
  await press("Register");
  assert.equal(host.querySelectorAll('[aria-invalid="true"]').length, 0);
  assert.equal(commit.value, "", "a saved registration leaves an empty form");
  assert.ok(host.textContent?.includes(`Folder: ${FOLDER}`));
  await close();
});

test("the dialog shows the exact clone command, starts on Cancel, and only Clone sends it", async () => {
  let end: (list: OwnModel[]) => void = () => undefined;
  const { host, close } = await mount({
    model_code_list: () => [model()],
    model_code_clone: () => new Promise((resolve) => (end = resolve)),
    cancel_cluster_command: () => null,
  });
  await press("Bring your own model…");
  await press("Clone…");
  assert.equal(dialog()?.querySelector("pre")?.textContent, CLONE);
  assert.equal(document.activeElement?.textContent, "Cancel");
  const said = dialog()?.textContent ?? "";
  for (const fact of [
    "On Cluster A, this runs the command below on the login node",
    `Commit: ${COMMIT}`,
    "Package: example_pkg",
    "Interpreter: /opt/envs/a/bin/python",
    "no code of the repository",
    "up to 41 minutes",
  ]) {
    assert.ok(said.includes(fact), `${fact} in ${said}`);
  }
  await press("Cancel");
  assert.equal(dialog(), null);
  assert.deepEqual(sent(), []);

  await press("Clone…");
  await press("Clone", dialog()!);
  assert.equal(dialog(), null);
  assert.equal(sent().length, 1);
  const { requestId, ...args } = sent()[0].args;
  assert.deepEqual(args, { profileId: "server-1", key: KEY, command: CLONE });
  assert.ok(button("Clone…", host)?.disabled && button("Remove from list", host)?.disabled, "one at a time");
  await settled(() => {
    for (const listener of listeners) {
      listener({ requestId, kind: "model-code", event: "output", line: "checking" });
      listener({ requestId: "another", kind: "model-code", event: "output", line: "not this one" });
    }
  });
  assert.equal(host.querySelector('[role="log"]')?.textContent, "checking");
  assert.equal(document.activeElement?.textContent, "Stop waiting");
  await press("Stop waiting");
  assert.deepEqual(calls.at(-1), { command: "cancel_cluster_command", args: { requestId } });
  const words = "Stopped. The state on the cluster is not known.";
  await settled(() => end([after("unknown", words)]));
  assert.equal(host.querySelector('[role="alert"]')?.textContent, words);
  assert.match(host.querySelector('[role="group"]')?.textContent ?? "", /Unknown/);
  assert.equal(document.activeElement?.textContent, "Clone…");
  await close();
});

test("a refusal of the shell is an alert, and the list is read again", async () => {
  const { host, close } = await mount({
    model_code_list: () => [model()],
    model_code_clone: () => Promise.reject("The clone command changed since the dialog opened."),
  });
  await press("Bring your own model…");
  await press("Clone…");
  await press("Clone", dialog()!);
  assert.equal(host.querySelector('[role="alert"]')?.textContent, "The clone command changed since the dialog opened.");
  assert.deepEqual(calls.map(({ command }) => command), ["model_code_list", "model_code_clone", "model_code_list"]);
  await close();
});

test("a command of an earlier screen is shown as running, can be stopped, and its end is read", async () => {
  let list = [model({ running: { requestId: "earlier" } })];
  const { host, close } = await mount({ model_code_list: () => list, cancel_cluster_command: () => null });
  await press("Bring your own model…");
  assert.match(host.textContent ?? "", /started earlier is still running/);
  assert.ok(button("Clone…", host)?.disabled);
  await settled(() => {
    for (const listener of listeners) {
      listener({ requestId: "earlier", kind: "model-code", event: "output", line: "still checking" });
    }
  });
  assert.equal(host.querySelector('[role="log"]')?.textContent, "still checking");
  button("Stop waiting", host)?.focus();
  await press("Stop waiting", host);
  assert.deepEqual(calls.at(-1), { command: "cancel_cluster_command", args: { requestId: "earlier" } });
  assert.ok(button("Stopping…", host)?.disabled);
  list = [after("cloned", "at the commit")];
  await settled(() => {
    for (const listener of listeners) listener({ requestId: "earlier", kind: "model-code", event: "ended" });
  });
  assert.match(host.textContent ?? "", /Cloned/);
  assert.equal(button("Clone…", host)?.disabled, false);
  assert.equal(button("Stopping…", host) ?? button("Stop waiting", host), undefined);
  assert.equal(document.activeElement?.textContent, "Bring your own model…", "the focus is not lost with Stop");
  await close();
});

test("closing the panel during a command keeps Stop, and an end elsewhere leaves the focus alone", async () => {
  let requestId = "";
  let end: (list: OwnModel[]) => void = () => undefined;
  const { host, close } = await mount({
    model_code_list: () => [model({ running: requestId ? { requestId } : null })],
    model_code_clone: (args) => {
      requestId = String(args.requestId);
      return new Promise((resolve) => (end = resolve));
    },
    cancel_cluster_command: () => null,
  });
  await press("Bring your own model…");
  await press("Clone…");
  await press("Clone", dialog()!);
  await press("Bring your own model…");
  assert.equal(button("Stop waiting", host), undefined);
  await press("Bring your own model…");
  const field = await type(host, /^Python package/, "example_pkg");
  field.focus();
  await press("Stop waiting", host);
  assert.deepEqual(calls.at(-1), { command: "cancel_cluster_command", args: { requestId } });
  requestId = "";
  await settled(() => {
    end([]);
    for (const listener of listeners) listener({ requestId: "", kind: "model-code", event: "ended" });
  });
  assert.equal(button("Clone…", host)?.disabled, false);
  assert.equal(document.activeElement, field);
  await close();
});

test("removing changes the list only and says so", async () => {
  const { host, close } = await mount({ model_code_list: () => [model()], model_code_remove: () => [] });
  await press("Bring your own model…");
  await press("Remove from list");
  assert.deepEqual(calls.at(-1), { command: "model_code_remove", args: { profileId: "server-1", key: KEY } });
  const said = host.querySelector('[role="status"]')?.textContent ?? "";
  assert.ok(said.includes("Nothing was deleted on Cluster A.") && said.includes(FOLDER), said);
  await close();
});

test("each state has its own words, and the time limit is the shared one", () => {
  const labels = (["not_cloned", "cloned", "attention", "unknown"] as const).map(
    (state) => stateLabel(model({ state })).label,
  );
  assert.equal(new Set(labels).size, 4);
  assert.match(stateSource(model()), /^This app has no result of a command for this folder/);
  assert.match(stateSource(after("cloned", "exact")), /^Last clone command, .*: exact$/);
  assert.deepEqual({ clone: LIMIT_MINUTES * 60 }, vectors.limits);
});

test("the shell has every command the panel calls, with these arguments", () => {
  const rust = source("src-tauri/src/model_code_commands.rs");
  const main = source("src-tauri/src/main.rs");
  const wanted: Record<string, string[]> = {
    model_code_list: ["profile_id: String"],
    model_code_register: ["profile_id: String", "code: SavedCode"],
    model_code_remove: ["profile_id: String", "key: String"],
    model_code_clone: ["profile_id: String", "key: String", "command: String", "request_id: Option<String>"],
  };
  for (const [name, parameters] of Object.entries(wanted)) {
    const found = new RegExp(`#\\[tauri::command\\]\\s*pub async fn ${name}\\(([^)]*)\\)`).exec(rust);
    assert.ok(found, name);
    const own = found[1].split(/,\n/).map((item) => item.trim()).filter((item) => item && !/^(app|state):/.test(item));
    assert.deepEqual(own, parameters, name);
    assert.ok(main.includes(`model_code_commands::${name},`), `${name} is registered`);
  }
});
