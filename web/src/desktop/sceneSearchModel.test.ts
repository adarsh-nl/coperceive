// SPDX-License-Identifier: Apache-2.0
/**
 * The Library's search box: its words and decisions (sceneSearchModel.ts), how an answer is
 * asked for (askSceneSearch in local.ts) and the box itself (SceneSearch.tsx), rendered in
 * jsdom with made-up answers. Scene names, paths and times are invented.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM('<!doctype html><html lang="en"><body><main id="root"></main></body></html>', {
  url: "http://127.0.0.1:41234/#/connect",
  pretendToBeVisual: true,
});
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;
Object.defineProperty(globals, "navigator", { value: dom.window.navigator, configurable: true });
Object.defineProperty(globals, "sessionStorage", { value: dom.window.sessionStorage, configurable: true });
globals.HTMLElement = dom.window.HTMLElement;
globals.IS_REACT_ACT_ENVIRONMENT = true;

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { default: SceneSearch } = await import("./SceneSearch.tsx");
const { askSceneSearch } = await import("./local.ts");
const {
  MAX_HITS_SHOWN,
  NOT_LISTED,
  QUERY_EXAMPLES,
  QUERY_GUIDE_URL,
  buildProgress,
  firstMatchLabel,
  hitTarget,
  indexNotice,
  matchLabel,
  summaryLine,
} = await import("./sceneSearchModel.ts");
const axeMod = await import("axe-core");
const axe = (axeMod as { default?: { run: typeof axeMod.run } }).default ?? axeMod;

type Json = Record<string, unknown>;
const source = (path: string) => readFileSync(new URL(`../../../${path}`, import.meta.url), "utf8");

const indexOf = (state: string, extra: Json = {}) => ({
  state,
  scenes_found: 3,
  scenes_indexed: 3,
  changed: 0,
  new: 0,
  removed: 0,
  detail: null,
  ...extra,
});
const answerOf = (extra: Json = {}) => ({
  index: indexOf("current"),
  build: null,
  result: null,
  notes: [],
  error: null,
  ...extra,
});
const hitOf = (extra: Json = {}) => ({
  scene_id: "junction-a",
  path: "opv2v/junction-a",
  time_us: 4_200_000,
  sample_index: 42,
  samples_matched: 7,
  times_us: [4_200_000],
  ...extra,
});
const resultOf = (hits: unknown[], extra: Json = {}) => ({
  format: "coperceive-scene-search",
  format_version: 1,
  query: "agents >= 3",
  scenes_searched: 3,
  hits,
  no_value: {},
  unknown_classes: [],
  index_check: { changed: [], new: [], removed: [] },
  ...extra,
});
const row = (path: string, sceneId: string) => ({
  scene_id: sceneId,
  path,
  size_bytes: 1,
  has_images: "none",
  has_thumbnail: false,
  has_map: false,
  is_complete: true,
});
const LIBRARY = [row("/lib/opv2v/junction-a", "junction-a"), row("/lib/opv2v/junction-c", "junction-c")];

/** An `ask` that records its calls and answers from a queue per request; the last answer repeats. */
function recorder(replies: Record<string, unknown[]>) {
  const calls: string[][] = [];
  const ask = async (request: string, query?: string) => {
    calls.push(query === undefined ? [request] : [request, query]);
    const queue = replies[request] ?? [];
    const next = queue.length > 1 ? queue.shift() : queue[0];
    if (next === undefined) throw new Error(`no answer prepared for ${request}`);
    const value = await next;
    if (value instanceof Error) throw value;
    return value;
  };
  return { ask: ask as unknown as typeof askSceneSearch, calls };
}

/** Inside `act`: do something, then let every answer that is ready arrive and be drawn. */
async function settled(work: () => void) {
  await act(async () => {
    work();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

async function mount(props: Json) {
  const host = document.getElementById("root")!;
  const root = createRoot(host);
  // The Library gives the box a new key with the folder (asserted on its source below).
  const render = (next: Json) =>
    settled(() =>
      root.render(React.createElement(SceneSearch as never, { key: String(next.libraryRoot), ...next } as never)),
    );
  await render(props);
  return { host, root, render };
}

const box = (host: Element) => host.querySelector("input") as HTMLInputElement;
const button = (host: Element, label: string) =>
  [...host.querySelectorAll("button")].find((item) => item.textContent === label) as HTMLButtonElement | undefined;

async function type(host: Element, text: string) {
  const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
  await settled(() => {
    setter.call(box(host), text);
    box(host).dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

async function press(target: HTMLElement | undefined) {
  assert.ok(target, "the button is there");
  await settled(() => target.click());
}

async function searchFor(host: Element, text: string) {
  await type(host, text);
  await press(button(host, "Search"));
}

test("the index is described in words for every state, with the button that fits", () => {
  assert.equal(indexNotice(indexOf("current") as never), null);
  const missing = indexNotice(indexOf("missing") as never)!;
  assert.match(missing.text, /^The scene index has not been built yet\. /);
  assert.deepEqual(missing.button, { label: "Build index", request: "build" });
  const unreadable = indexNotice(indexOf("unreadable") as never)!;
  assert.match(unreadable.text, /^The scene index cannot be read\. .* Build it again to search\.$/);
  assert.deepEqual(unreadable.button, { label: "Build index", request: "build" });
  const stale = indexNotice(indexOf("out_of_date", { changed: 1, new: 2, removed: 4 }) as never)!;
  assert.equal(
    stale.text,
    "The scene index is out of date (changed: 1, new or unreadable: 2, removed: 4). Results come from the index as it is.",
  );
  assert.deepEqual(stale.button, { label: "Update index", request: "build" });
  const building = indexNotice(indexOf("building") as never)!;
  assert.match(building.text, /^The scene index is being built\. /);
  assert.deepEqual(building.button, { label: "Check again", request: "state" });
  const refused = indexNotice(indexOf("unavailable", { detail: "This folder is one scene. Open another." }) as never)!;
  assert.deepEqual(refused, { text: "This folder is one scene. Open another.", button: null });
  // Without the server's sentence there is still one that says what to do.
  assert.match(indexNotice(indexOf("unavailable") as never)!.text, /not available for this folder\. Open a folder/);
});

test("progress counts the scenes that are in the index and up to date", () => {
  assert.deepEqual(buildProgress(indexOf("missing", { scenes_found: 40, new: 40 }) as never, 0), { done: 0, total: 40 });
  assert.deepEqual(
    buildProgress(indexOf("out_of_date", { scenes_found: 40, changed: 3, new: 9 }) as never, 0),
    { done: 28, total: 40 },
  );
  // A scene that cannot be indexed stays "new" for ever; it is not work that is left.
  assert.deepEqual(buildProgress(indexOf("out_of_date", { scenes_found: 40, new: 2 }) as never, 2), { done: 40, total: 40 });
  assert.deepEqual(buildProgress(indexOf("out_of_date", { scenes_found: 1, new: 1 }) as never, 5), { done: 1, total: 1 });
});

test("the lines of a result: how many match, how much of a scene, and where it opens", () => {
  assert.equal(summaryLine(resultOf([]) as never), "No scene matches this query. 3 scenes searched.");
  assert.equal(
    summaryLine(resultOf([], { scenes_searched: 1 }) as never),
    "No scene matches this query. 1 scene searched.",
  );
  assert.equal(summaryLine(resultOf([hitOf()]) as never), "1 of 3 scenes matches.");
  assert.equal(summaryLine(resultOf([hitOf(), hitOf()], { scenes_searched: 12 }) as never), "2 of 12 scenes match.");
  const many = Array.from({ length: MAX_HITS_SHOWN + 1 }, (_, at) => hitOf({ path: `d/s${at}` }));
  assert.equal(
    summaryLine(resultOf(many, { scenes_searched: 500 }) as never),
    `${MAX_HITS_SHOWN + 1} of 500 scenes match. The first ${MAX_HITS_SHOWN} are listed; narrow the query to see the rest.`,
  );
  assert.equal(matchLabel(hitOf() as never), "7 matching samples");
  assert.equal(matchLabel(hitOf({ samples_matched: 1 }) as never), "1 matching sample");
  assert.equal(matchLabel(hitOf({ samples_matched: null }) as never), "Whole scene");
  assert.equal(firstMatchLabel(hitOf() as never), "First match at sample 42, 4200000 µs");
  assert.equal(
    firstMatchLabel(hitOf({ samples_matched: null, sample_index: 0, time_us: 1_000 }) as never),
    "Opens at the first sample, 1000 µs",
  );
  assert.equal(firstMatchLabel(hitOf({ samples_matched: null, sample_index: null, time_us: null }) as never), "No samples");
});

test("a hit opens the library row it names, and only a row the Library lists", () => {
  const hit = hitOf();
  assert.deepEqual(hitTarget(hit as never, LIBRARY as never, "/lib"), {
    path: "/lib/opv2v/junction-a",
    location: { timeUs: 4_200_000 },
  });
  assert.deepEqual(hitTarget(hit as never, LIBRARY as never, "/lib/")?.path, "/lib/opv2v/junction-a");
  // Windows paths: the row keeps its own spelling, which is what the app opens.
  const windows = [row("C:\\Users\\a user\\scenes\\opv2v\\junction-a", "junction-a")];
  assert.deepEqual(hitTarget(hit as never, windows as never, "C:\\Users\\a user\\scenes"), {
    path: "C:\\Users\\a user\\scenes\\opv2v\\junction-a",
    location: { timeUs: 4_200_000 },
  });
  // A scene without samples opens with no place at all.
  assert.deepEqual(hitTarget(hitOf({ time_us: null, sample_index: null }) as never, LIBRARY as never, "/lib"), {
    path: "/lib/opv2v/junction-a",
    location: undefined,
  });
  // A page served by `coperceive serve` lists scenes by folder name: the place names the scene.
  const served = [row("junction-a", "junction-a")];
  assert.deepEqual(hitTarget(hitOf({ path: "junction-a" }) as never, served as never, "/scenes"), {
    path: "junction-a",
    location: { scene: "junction-a", timeUs: 4_200_000 },
  });
  // Not listed: a removed scene, a scene two folders down on a served page, or a path that climbs.
  assert.equal(hitTarget(hitOf({ path: "opv2v/gone" }) as never, LIBRARY as never, "/lib"), null);
  assert.equal(hitTarget(hit as never, served as never, "/scenes"), null);
  for (const path of ["../lib/opv2v/junction-a", "..", "/lib/opv2v/junction-a", ""]) {
    const climbing = [row(path, "x"), ...LIBRARY];
    assert.equal(hitTarget(hitOf({ path }) as never, climbing as never, "/other"), null, path);
  }
});

test("in the desktop app an answer comes from the library_scene_search command", async () => {
  const calls: { cmd: string; args: Json }[] = [];
  (dom.window as unknown as Json).__TAURI_INTERNALS__ = {
    invoke: async (cmd: string, args?: Json) => {
      calls.push({ cmd, args: args ?? {} });
      return answerOf();
    },
  };
  try {
    assert.deepEqual(await askSceneSearch("state"), answerOf());
    await askSceneSearch("build");
    await askSceneSearch("search", "-agents >= 3 and id contains \"a b $HOME `x` é\"");
    assert.deepEqual(calls, [
      { cmd: "library_scene_search", args: { request: "state", query: null } },
      { cmd: "library_scene_search", args: { request: "build", query: null } },
      {
        cmd: "library_scene_search",
        args: { request: "search", query: "-agents >= 3 and id contains \"a b $HOME `x` é\"" },
      },
    ]);
  } finally {
    delete (dom.window as unknown as Json).__TAURI_INTERNALS__;
  }
  // The Rust command takes exactly these two arguments from the page (the shell adds the app
  // and the calling window, whose label it checks) and is registered with the app.
  const rust = source("src-tauri/src/main.rs");
  const command = /#\[tauri::command\]\s*async fn library_scene_search\(([^)]*)\)/.exec(rust);
  assert.ok(command, "library_scene_search is a plain #[tauri::command]");
  const parameters = command[1].split(",").map((item) => item.trim()).filter(Boolean);
  assert.deepEqual(parameters, [
    "app: tauri::AppHandle",
    "window: tauri::WebviewWindow",
    "request: String",
    "query: Option<String>",
  ]);
  assert.match(rust, /generate_handler!\[[^\]]*\blibrary_scene_search,/);
});

test("on a served page an answer comes from the server's scene-search routes", async () => {
  const realFetch = globals.fetch;
  const sent: { url: string; init: RequestInit }[] = [];
  let reply: () => Promise<unknown> = async () => ({ ok: true, status: 200, json: async () => answerOf() });
  globals.fetch = async (url: string, init: RequestInit) => {
    sent.push({ url, init });
    return reply();
  };
  sessionStorage.setItem("coperceive-token", "made-up-token");
  sessionStorage.setItem("coperceive-origin", "http://127.0.0.1:41234");
  try {
    assert.deepEqual(await askSceneSearch("state"), answerOf());
    await askSceneSearch("build");
    await askSceneSearch("search", "agents >= 3");
    assert.deepEqual(
      sent.map(({ url, init }) => [init.method, url, init.body]),
      [
        ["GET", "http://127.0.0.1:41234/api/scene-search/index", undefined],
        ["POST", "http://127.0.0.1:41234/api/scene-search/index", undefined],
        ["POST", "http://127.0.0.1:41234/api/scene-search", '{"query":"agents >= 3"}'],
      ],
    );
    const [state, build, search] = sent.map(({ init }) => init.headers as Record<string, string>);
    assert.deepEqual(state, { Authorization: "Bearer made-up-token" });
    assert.deepEqual(build, { Authorization: "Bearer made-up-token", "X-Coperceive-Request": "1" });
    assert.deepEqual(search, {
      Authorization: "Bearer made-up-token",
      "X-Coperceive-Request": "1",
      "Content-Type": "application/json",
    });

    // A refusal is shown in the server's own sentence; a bare status gets one.
    reply = async () => ({ ok: false, status: 400, json: async () => ({ detail: "Scene search reads a folder." }) });
    await assert.rejects(askSceneSearch("state"), { message: "Scene search reads a folder." });
    reply = async () => ({ ok: false, status: 500, json: async () => ({}) });
    await assert.rejects(askSceneSearch("state"), {
      message:
        "The local server did not answer the scene search (HTTP 500). Try again; if it keeps happening, restart the server.",
    });
    reply = async () => {
      throw new TypeError("Failed to fetch");
    };
    await assert.rejects(askSceneSearch("search", "agents >= 3"), {
      message: "The local server cannot be reached. Check that it is still running, then try again.",
    });
  } finally {
    sessionStorage.clear();
    globals.fetch = realFetch;
  }
});

test("the box has a label, help with two examples and the guide, and says when the index is missing", async () => {
  const { ask, calls } = recorder({ state: [answerOf({ index: indexOf("missing", { scenes_indexed: 0, new: 3 }) })] });
  const { host, root } = await mount({ libraryRoot: "/lib", scenes: LIBRARY, onOpenScene: () => {}, ask });
  assert.deepEqual(calls, [["state"]]);
  const input = box(host);
  const label = host.querySelector("label")!;
  assert.equal(label.textContent, "Search scenes");
  assert.equal(label.getAttribute("for"), input.id);
  const form = input.closest("form")!;
  assert.equal(form.getAttribute("role"), "search");
  assert.equal(form.getAttribute("aria-labelledby"), label.id);
  // Enter in the box submits its form, because the Search button is that form's submit button.
  assert.equal(button(host, "Search")!.type, "submit");
  assert.equal(button(host, "Search")!.closest("form"), form);
  const help = host.ownerDocument.getElementById(input.getAttribute("aria-describedby")!)!;
  assert.deepEqual(
    [...help.querySelectorAll("code")].map((item) => item.textContent),
    [...QUERY_EXAMPLES],
  );
  const link = help.querySelector("a")!;
  assert.equal(link.textContent, "How to write a query");
  assert.equal(link.getAttribute("href"), QUERY_GUIDE_URL);
  assert.match(QUERY_GUIDE_URL, /\/guides\/search-scenes\/$/);
  assert.equal(input.getAttribute("aria-invalid"), null);
  // A query is a formal text: the platform must not capitalise, correct or complete it.
  assert.deepEqual(
    ["autocapitalize", "autocorrect", "autocomplete", "spellcheck"].map((name) => input.getAttribute(name)),
    ["off", "off", "off", "false"],
  );
  assert.match(host.textContent ?? "", /The scene index has not been built yet\./);
  assert.ok(button(host, "Build index"));
  const audit = await axe.run(host);
  assert.equal(audit.violations.length, 0, JSON.stringify(audit.violations, null, 2));
  await settled(() => root.unmount());
});

test("a search lists its hits with name, match count and first time, and a hit opens the scene there", async () => {
  const note = "no value: weather in 2 of 3 scenes (not recorded, or nothing to measure)";
  const hits = [hitOf(), hitOf({ scene_id: "gone-b", path: "opv2v/gone-b", samples_matched: null, time_us: 0, sample_index: 0 })];
  const { ask, calls } = recorder({
    state: [answerOf()],
    search: [answerOf({ result: resultOf(hits), notes: [note] })],
  });
  const opened: unknown[][] = [];
  const onOpenScene = (...args: unknown[]) => opened.push(args);
  const { host, root } = await mount({ libraryRoot: "/lib", scenes: LIBRARY, onOpenScene, ask });
  assert.equal(host.querySelector(".c-scene-search-notice"), null, "a current index needs no words");
  await searchFor(host, "agents >= 3 and sample.boxes[pedestrian] >= 2");
  assert.deepEqual(calls, [["state"], ["search", "agents >= 3 and sample.boxes[pedestrian] >= 2"]]);
  assert.match(host.textContent ?? "", /2 of 3 scenes match\./);
  assert.deepEqual(
    [...host.querySelectorAll('[aria-label="Notes on this result"] li')].map((item) => item.textContent),
    [note],
  );
  const items = [...host.querySelectorAll('[aria-label="Matching scenes"] > li')];
  assert.equal(items.length, 2);
  const open = items[0].querySelector("button")!;
  assert.deepEqual(
    [...open.querySelectorAll("span")].map((item) => item.textContent),
    ["junction-a", "opv2v/junction-a", "7 matching samples", "First match at sample 42, 4200000 µs", "Open"],
  );
  await press(open);
  assert.deepEqual(opened, [["/lib/opv2v/junction-a", { timeUs: 4_200_000 }]]);
  // A scene the Library does not list cannot be opened. The row says so, and advises an
  // update of the index only for the case it cures (a removed scene).
  assert.equal(items[1].querySelector("button"), null);
  assert.match(items[1].textContent ?? "", /gone-b.*Whole scene/);
  assert.equal(items[1].querySelector(".c-scene-hit > span:last-child")!.textContent, NOT_LISTED);
  assert.equal(
    NOT_LISTED,
    "This scene is not in the Library's list, so it cannot be opened from here. If it was removed, update the index.",
  );
  const audit = await axe.run(host);
  assert.equal(audit.violations.length, 0, JSON.stringify(audit.violations, null, 2));

  // Submitting the form is what Enter does; it searches what the box holds now.
  await type(host, "agents >= 2");
  await settled(() => {
    box(host).closest("form")!.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
  });
  assert.deepEqual(calls[2], ["search", "agents >= 2"]);
  await settled(() => root.unmount());
});

test("a wrong query shows the message and the caret under the problem, and marks the box", async () => {
  const error = {
    code: "unknown_field",
    message: 'Query error at column 17: Unknown field "agent". Fields: id, dataset.',
    position: 16,
    pointer: "  agents >= 3 and agent = 2\n                  ^",
  };
  const { ask } = recorder({ state: [answerOf()], search: [answerOf({ error }), answerOf({ result: resultOf([]) })] });
  const { host, root } = await mount({ libraryRoot: "/lib", scenes: LIBRARY, onOpenScene: () => {}, ask });
  await searchFor(host, "agents >= 3 and agent = 2");
  const alert = host.querySelector('[role="alert"]')!;
  assert.equal(alert.querySelector("p")!.textContent, error.message);
  // The position is text (a column number and a caret line), not a colour.
  assert.equal(alert.querySelector("pre")!.textContent, error.pointer);
  assert.equal(box(host).getAttribute("aria-invalid"), "true");
  assert.ok(box(host).getAttribute("aria-describedby")!.split(" ").includes(alert.id));
  assert.equal(host.querySelector('[aria-label="Matching scenes"]'), null);
  const audit = await axe.run(host);
  assert.equal(audit.violations.length, 0, JSON.stringify(audit.violations, null, 2));

  // The corrected query clears the error; an empty result says so.
  await searchFor(host, "agents >= 30");
  assert.equal(host.querySelector('[role="alert"]'), null);
  assert.equal(box(host).getAttribute("aria-invalid"), null);
  assert.match(host.textContent ?? "", /No scene matches this query\. 3 scenes searched\./);
  await settled(() => root.unmount());
});

test("a build runs step by step with its progress, then the last search is asked again", async () => {
  let finish: (value: unknown) => void = () => {};
  const lastStep = new Promise((resolve) => {
    finish = resolve;
  });
  const missing = indexOf("missing", { scenes_indexed: 0, new: 3 });
  const failed = [{ path: "opv2v/broken", reason: "ValueError: not a table" }];
  const { ask, calls } = recorder({
    state: [answerOf({ index: missing })],
    search: [answerOf({ index: missing }), answerOf({ result: resultOf([hitOf()]) })],
    build: [
      answerOf({
        index: indexOf("out_of_date", { scenes_indexed: 1, new: 2 }),
        build: { indexed: 1, reused: 0, removed: 0, failed: [], more: true },
      }),
      lastStep,
    ],
  });
  const { host, root } = await mount({ libraryRoot: "/lib", scenes: LIBRARY, onOpenScene: () => {}, ask });
  await searchFor(host, "agents >= 3");
  // No index: nothing was searched, nothing was built, and the words say so.
  assert.deepEqual(calls, [["state"], ["search", "agents >= 3"]]);
  assert.match(host.textContent ?? "", /Nothing was searched, because the scene index cannot be used yet\./);
  await press(button(host, "Build index"));
  assert.deepEqual(calls.slice(2), [["build"], ["build"]]);
  assert.match(host.textContent ?? "", /Building the scene index: 1 of 3 scenes read\./);
  const bar = host.querySelector("progress")!;
  assert.deepEqual([bar.getAttribute("max"), bar.getAttribute("value")], ["3", "1"]);
  assert.equal(bar.getAttribute("aria-label"), "Scene index build");
  assert.equal(button(host, "Building…")!.disabled, true);
  assert.equal(button(host, "Search")!.disabled, true);
  await settled(() =>
    finish(
      answerOf({
        index: indexOf("out_of_date", { scenes_indexed: 2, new: 1 }),
        build: { indexed: 1, reused: 1, removed: 0, failed, more: false },
      }),
    ),
  );
  // The build ended; the search of before ran again and its hit is listed.
  assert.deepEqual(calls.slice(4), [["search", "agents >= 3"]]);
  assert.equal(host.querySelector("progress"), null);
  assert.equal(host.querySelectorAll('[aria-label="Matching scenes"] > li').length, 1);
  assert.match(host.textContent ?? "", /1 scene could not be indexed and cannot be found by a search\./);
  assert.match(host.textContent ?? "", /opv2v\/broken: ValueError: not a table/);
  assert.equal(document.activeElement, box(host), "the keyboard is back in the box");
  await settled(() => root.unmount());
});

test("a build that reads nothing more ends, and a failure to ask is said in words", async () => {
  const stuck = answerOf({
    index: indexOf("out_of_date", { new: 1 }),
    build: { indexed: 0, reused: 3, removed: 0, failed: [], more: true },
  });
  const { ask, calls } = recorder({
    state: [answerOf({ index: indexOf("out_of_date", { new: 1 }) })],
    build: [stuck],
    search: [new Error("Scene search stopped: no message. Try again.")],
  });
  const { host, root } = await mount({ libraryRoot: "/lib", scenes: LIBRARY, onOpenScene: () => {}, ask });
  await press(button(host, "Update index"));
  assert.deepEqual(calls, [["state"], ["build"]]);
  assert.ok(button(host, "Update index"), "the button is offered again");
  await searchFor(host, "agents >= 3");
  assert.equal(host.querySelector('[role="alert"]')!.textContent, "Scene search stopped: no message. Try again.");
  assert.equal(button(host, "Search")!.disabled, false);
  await settled(() => root.unmount());
});

test("a search that fails leaves nothing of the search before it under the problem", async () => {
  const note = "no value: weather in 2 of 3 scenes (not recorded, or nothing to measure)";
  const unreachable = "The local server cannot be reached. Check that it is still running, then try again.";
  const { ask, calls } = recorder({
    state: [answerOf()],
    search: [
      answerOf({ result: resultOf([hitOf()]), notes: [note] }),
      new Error(unreachable),
      answerOf({ result: resultOf([hitOf(), hitOf({ scene_id: "junction-c", path: "opv2v/junction-c" })]) }),
    ],
  });
  const { host, root } = await mount({ libraryRoot: "/lib", scenes: LIBRARY, onOpenScene: () => {}, ask });
  await searchFor(host, "agents >= 3");
  assert.equal(host.querySelectorAll('[aria-label="Matching scenes"] > li').length, 1);
  assert.match(host.textContent ?? "", /1 of 3 scenes matches\./);
  await searchFor(host, "agents >= 4");
  assert.deepEqual(calls.slice(1), [
    ["search", "agents >= 3"],
    ["search", "agents >= 4"],
  ]);
  assert.equal(host.querySelector('[role="alert"]')!.textContent, unreachable);
  // The hits, the notes and the count of the earlier query are gone: the box holds another query now.
  assert.equal(box(host).value, "agents >= 4");
  assert.equal(host.querySelector('[aria-label="Matching scenes"]'), null);
  assert.equal(host.querySelector('[aria-label="Notes on this result"]'), null);
  assert.doesNotMatch(host.textContent ?? "", /scenes? match|No scene matches|Nothing was searched/);
  assert.equal(button(host, "Search")!.disabled, false);
  // The next search that is answered is listed as usual, and the problem is gone.
  await searchFor(host, "agents >= 2");
  assert.equal(host.querySelector('[role="alert"]'), null);
  assert.equal(host.querySelectorAll('[aria-label="Matching scenes"] > li').length, 2);
  await settled(() => root.unmount());
});

test("nothing found in one library folder is kept for another", async () => {
  const { ask, calls } = recorder({ state: [answerOf()], search: [answerOf({ result: resultOf([hitOf()]) })] });
  const props = { libraryRoot: "/lib", scenes: LIBRARY, onOpenScene: () => {}, ask };
  const { host, root, render } = await mount(props);
  await searchFor(host, "agents >= 3");
  assert.equal(host.querySelectorAll('[aria-label="Matching scenes"] > li').length, 1);
  await render({ ...props, libraryRoot: "/elsewhere" });
  assert.equal(host.querySelector('[aria-label="Matching scenes"]'), null);
  assert.doesNotMatch(host.textContent ?? "", /scenes? match/);
  assert.equal(box(host).value, "");
  assert.deepEqual(calls, [["state"], ["search", "agents >= 3"], ["state"]]);
  // The Library is what gives the box a new key with the folder.
  assert.match(source("web/src/desktop/LibraryScreen.tsx"), /<SceneSearch\s+key=\{storage\.library_root\}\s+libraryRoot=\{storage\.library_root\}/);

  // An answer that arrives after the box is gone changes nothing and raises nothing.
  let late: (value: unknown) => void = () => {};
  const { ask: slow } = recorder({ state: [answerOf()], search: [new Promise((resolve) => (late = resolve))] });
  await render({ ...props, libraryRoot: "/slow", ask: slow });
  await searchFor(host, "agents >= 3");
  await settled(() => root.unmount());
  late(answerOf({ result: resultOf([hitOf()]) }));
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(host.textContent, "");
});
