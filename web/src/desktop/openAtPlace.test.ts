// SPDX-License-Identifier: Apache-2.0
/**
 * The desktop path that opens a scene at a place, held together end to end: the Library's
 * `onOpenScene(path, location)` reaches `LocalExecutionTarget.connect`, which sends the
 * formatted place as `viewQuery` on the `start_local` command, the argument the Rust
 * command declares as `view_query`. A renamed key on either side would drop the place
 * without any error, so each link of the chain is asserted here.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1:41234/#/connect",
});
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;
Object.defineProperty(globals, "navigator", { value: dom.window.navigator, configurable: true });
Object.defineProperty(globals, "sessionStorage", { value: dom.window.sessionStorage, configurable: true });

const calls: { cmd: string; args: Record<string, unknown> }[] = [];
(dom.window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
  invoke: async (cmd: string, args?: Record<string, unknown>) => {
    calls.push({ cmd, args: args ?? {} });
    if (cmd !== "start_local") {
      throw new Error(`unexpected command ${cmd}`);
    }
    return {
      origin: "http://127.0.0.1:41234",
      token: "test-token",
      server_version: "0.0.0",
      data_root: args?.dataRoot,
      target_type: "local",
    };
  },
};

const { LocalExecutionTarget } = await import("./local.ts");
const { formatViewLocation, parseViewLocation } = await import("../viewer/viewLocation.ts");

const source = (path: string) => readFileSync(new URL(`../../../${path}`, import.meta.url), "utf8");

test("connect sends the formatted place as viewQuery on start_local, and null without one", async () => {
  const place = { scene: "Town03-000", timeUs: 200_000, predictions: "run a", output: "vehicle|fused", compare: "run-b" };
  calls.length = 0;
  const session = await new LocalExecutionTarget().connect({ type: "local", dataRoot: "/tmp/scenes", viewLocation: place });
  assert.equal(session.dataRoot, "/tmp/scenes");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].cmd, "start_local");
  const sent = calls[0].args.viewQuery;
  assert.equal(sent, "scene=Town03-000&time_us=200000&predictions=run%20a&output=vehicle%7Cfused&compare=run-b");
  assert.equal(sent, formatViewLocation(place));
  // What the shell appends to `#/viewer?` reads back as the same place in the viewer.
  assert.deepEqual(parseViewLocation(`#/viewer?${String(sent)}`), place);
  // The shell lets a query through only when every byte is in this set (checked_view_query).
  assert.match(String(sent), /^[A-Za-z0-9\-_.~%&=]+$/);
  assert.equal(calls[0].args.dataRoot, "/tmp/scenes");
  assert.equal(calls[0].args.startFresh, false);

  calls.length = 0;
  await new LocalExecutionTarget().connect({ type: "local", dataRoot: "/tmp/scenes", startFresh: true });
  assert.ok("viewQuery" in calls[0].args);
  assert.equal(calls[0].args.viewQuery, null);
  assert.equal(calls[0].args.startFresh, true);

  // A place with nothing valid in it is sent as the empty text, which the shell ignores.
  calls.length = 0;
  await new LocalExecutionTarget().connect({ type: "local", dataRoot: "/tmp/scenes", viewLocation: { scene: "a/b", timeUs: -1 } });
  assert.equal(calls[0].args.viewQuery, "");
});

test("the Rust command declares the argument that viewQuery maps to", () => {
  const rust = source("src-tauri/src/main.rs");
  const command = /#\[tauri::command\]\s*async fn start_local\(([^)]*)\)/.exec(rust);
  assert.ok(command, "start_local is a plain #[tauri::command] (no rename_all)");
  const parameters = command[1].split(",").map((item) => item.trim());
  // Tauri reads camelCase argument names for snake_case parameters: dataRoot is data_root.
  const snake = (name: string) => name.replace(/[A-Z]/g, (letter) => `_${letter.toLowerCase()}`);
  assert.ok(parameters.includes(`${snake("dataRoot")}: String`), parameters.join(" | "));
  assert.ok(parameters.includes(`${snake("startFresh")}: Option<bool>`), parameters.join(" | "));
  assert.ok(parameters.includes(`${snake("viewQuery")}: Option<String>`), parameters.join(" | "));
  // The value goes through the character check before it reaches the window's address.
  assert.match(rust, /let view_query = checked_view_query\(view_query\);/);
});

test("the Library's open-scene call forwards its place to connect", () => {
  const screen = source("web/src/desktop/ConnectScreen.tsx");
  assert.match(
    screen,
    /onOpenScene=\{\(scenePath, viewLocation\) => void handleConnectLocal\(scenePath, false, viewLocation\)\}/,
  );
  const handler = /const handleConnectLocal = async \(([^)]*)\) => \{([\s\S]*?)\n  \};/.exec(screen);
  assert.ok(handler, "handleConnectLocal");
  assert.match(handler[1], /viewLocation\?: ViewLocation$/);
  assert.match(handler[2], /target\.connect\(\{[^}]*\bviewLocation,[^}]*\}\)/);
  const library = source("web/src/desktop/LibraryScreen.tsx");
  assert.match(library, /onOpenScene: \(scenePath: string, viewLocation\?: ViewLocation\) => void;/);
});
