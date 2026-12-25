// SPDX-License-Identifier: Apache-2.0
/**
 * The optional plain-English part of the Library's search box: its setting and words
 * (plainEnglish.ts), how a translation is asked for (askQueryTranslation in local.ts) and the
 * part itself in SceneSearch.tsx, rendered in jsdom with made-up answers. No model is asked.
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
const { askQueryTranslation, askSceneSearch } = await import("./local.ts");
const {
  MODEL_SERVER_EXAMPLE,
  PLAIN_ENGLISH_GUIDE_URL,
  PLAIN_ENGLISH_KEY,
  PLAIN_ENGLISH_OFF,
  loadPlainEnglish,
  savePlainEnglish,
  translationNotice,
} = await import("./plainEnglish.ts");
const axeMod = await import("axe-core");
const axe = (axeMod as { default?: { run: typeof axeMod.run } }).default ?? axeMod;

type Json = Record<string, unknown>;
const source = (path: string) => readFileSync(new URL(`../../../${path}`, import.meta.url), "utf8");
const TRICKY = '-3 cars, "two" pedestrians, $HOME `id` straße 日本';

/** A storage of its own for each test, as the window's would be. */
function memoryStore(initial: Record<string, string> = {}) {
  const items = new Map(Object.entries(initial));
  return {
    items,
    getItem: (key: string) => items.get(key) ?? null,
    setItem: (key: string, value: string) => void items.set(key, value),
  };
}

const answerOf = (extra: Json = {}) => ({
  index: { state: "current", scenes_found: 3, scenes_indexed: 3, changed: 0, new: 0, removed: 0, detail: null },
  build: null,
  result: null,
  notes: [],
  error: null,
  ...extra,
});
const translated = (extra: Json = {}) => ({ query: "agents >= 3", error: null, problem: null, ...extra });
const queryError = {
  code: "value",
  message: 'Query error at column 11: Expected a number for agents, found "three".',
  position: 10,
  pointer: "  agents >= three\n            ^",
};

async function settled(work: () => void) {
  await act(async () => {
    work();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

/** The search box with recorders for both kinds of request. */
async function mount(storage: ReturnType<typeof memoryStore>, translations: unknown[] = [translated()]) {
  const asked: string[][] = [];
  const ask = async (request: string, query?: string) => {
    asked.push(query === undefined ? [request] : [request, query]);
    return answerOf();
  };
  const sent: string[][] = [];
  const translate = async (sentence: string, endpoint: string, model: string) => {
    sent.push([sentence, endpoint, model]);
    const next = translations.length > 1 ? translations.shift() : translations[0];
    if (next instanceof Error) throw next;
    return next;
  };
  const host = document.getElementById("root")!;
  const root = createRoot(host);
  const props = {
    libraryRoot: "/lib",
    scenes: [],
    onOpenScene: () => {},
    ask: ask as unknown as typeof askSceneSearch,
    translate: translate as unknown as typeof askQueryTranslation,
    storage,
  };
  await settled(() => root.render(React.createElement(SceneSearch as never, props as never)));
  return { host, root, asked, sent };
}

const byLabel = (host: Element, text: string) => {
  const label = [...host.querySelectorAll("label")].find((item) => item.textContent === text);
  return label ? (host.ownerDocument.getElementById(label.htmlFor) as HTMLInputElement) : undefined;
};
const button = (host: Element, label: string) =>
  [...host.querySelectorAll("button")].find((item) => item.textContent === label) as HTMLButtonElement | undefined;
const searchBox = (host: Element) => host.querySelector('form[role="search"] input') as HTMLInputElement;

async function type(input: HTMLInputElement | undefined, text: string) {
  assert.ok(input, "the field is there");
  const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!;
  await settled(() => {
    setter.call(input, text);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

async function press(target: HTMLElement | undefined) {
  assert.ok(target, "the button is there");
  await settled(() => target.click());
}

test("the setting is off with no address unless the user saved one", () => {
  assert.deepEqual(PLAIN_ENGLISH_OFF, { on: false, endpoint: "", model: "" });
  assert.deepEqual(loadPlainEnglish(null), PLAIN_ENGLISH_OFF);
  assert.deepEqual(loadPlainEnglish(memoryStore()), PLAIN_ENGLISH_OFF);
  for (const saved of ["not json", "null", "[1]", '"on"', '{"on": "yes", "endpoint": 8080}']) {
    assert.deepEqual(loadPlainEnglish(memoryStore({ [PLAIN_ENGLISH_KEY]: saved })), PLAIN_ENGLISH_OFF, saved);
  }
  const store = memoryStore();
  const setting = { on: true, endpoint: MODEL_SERVER_EXAMPLE, model: "a-model:7b" };
  savePlainEnglish(store, setting);
  assert.deepEqual(loadPlainEnglish(store), setting);
  // A storage that refuses to keep it is not an error.
  const refusing = { getItem: () => null, setItem: () => { throw new Error("quota"); } };
  savePlainEnglish(refusing, setting);
  assert.match(PLAIN_ENGLISH_GUIDE_URL, /\/guides\/search-scenes\/#plain-english-with-a-local-model$/);
});

test("the words after a translation say where the query went, or why there is none", () => {
  assert.deepEqual(translationNotice(translated() as never), {
    text: "The model's query is in the search box. Check it, change it if needed, then choose Search.",
    problem: false,
    pointer: null,
  });
  const wrong = translationNotice(translated({ query: "agents >= three", error: queryError }) as never);
  assert.equal(wrong.problem, true);
  assert.equal(wrong.pointer, queryError.pointer);
  assert.ok(wrong.text.startsWith("The model's query is in the search box, but it has a mistake. Correct it"), wrong.text);
  assert.ok(wrong.text.endsWith(queryError.message), wrong.text);
  const refused = "Nothing answered at http://127.0.0.1:8080 (refused). Start the model server, or check the port.";
  assert.deepEqual(translationNotice(translated({ query: null, problem: refused }) as never), {
    text: refused,
    problem: true,
    pointer: null,
  });
});

test("in the desktop app a translation comes from the library_query_translate command", async () => {
  const calls: { cmd: string; args: Json }[] = [];
  (dom.window as unknown as Json).__TAURI_INTERNALS__ = {
    invoke: async (cmd: string, args?: Json) => {
      calls.push({ cmd, args: args ?? {} });
      return translated();
    },
  };
  try {
    assert.deepEqual(await askQueryTranslation(TRICKY, MODEL_SERVER_EXAMPLE, ""), translated());
    await askQueryTranslation("three agents", MODEL_SERVER_EXAMPLE, "a-model:7b");
    assert.deepEqual(calls, [
      { cmd: "library_query_translate", args: { sentence: TRICKY, endpoint: MODEL_SERVER_EXAMPLE, model: null } },
      {
        cmd: "library_query_translate",
        args: { sentence: "three agents", endpoint: MODEL_SERVER_EXAMPLE, model: "a-model:7b" },
      },
    ]);
  } finally {
    delete (dom.window as unknown as Json).__TAURI_INTERNALS__;
  }
  const rust = source("src-tauri/src/main.rs");
  const command = /#\[tauri::command\]\s*async fn library_query_translate\(([^)]*)\)/.exec(rust);
  assert.ok(command, "library_query_translate is a plain #[tauri::command]");
  const parameters = command[1].split(",").map((item) => item.trim()).filter(Boolean);
  assert.deepEqual(parameters, [
    "app: tauri::AppHandle",
    "window: tauri::WebviewWindow",
    "sentence: String",
    "endpoint: String",
    "model: Option<String>",
  ]);
  assert.match(rust, /generate_handler!\[[^\]]*\blibrary_query_translate,/);
});

test("on a served page a translation comes from the server's translate route", async () => {
  const realFetch = globals.fetch;
  const sent: { url: string; init: RequestInit }[] = [];
  let reply: () => Promise<unknown> = async () => ({ ok: true, status: 200, json: async () => translated() });
  globals.fetch = async (url: string, init: RequestInit) => {
    sent.push({ url, init });
    return reply();
  };
  sessionStorage.setItem("coperceive-origin", "http://127.0.0.1:41234");
  try {
    assert.deepEqual(await askQueryTranslation(TRICKY, MODEL_SERVER_EXAMPLE, "a-model:7b"), translated());
    assert.deepEqual(
      sent.map(({ url, init }) => [init.method, url, init.body, init.headers]),
      [
        [
          "POST",
          "http://127.0.0.1:41234/api/scene-search/translate",
          JSON.stringify({ sentence: TRICKY, endpoint: MODEL_SERVER_EXAMPLE, model: "a-model:7b" }),
          { "X-Coperceive-Request": "1", "Content-Type": "application/json" },
        ],
      ],
    );
    reply = async () => ({ ok: false, status: 400, json: async () => ({ detail: "Plain English is translated only by…" }) });
    await assert.rejects(askQueryTranslation("x", MODEL_SERVER_EXAMPLE, ""), {
      message: "Plain English is translated only by…",
    });
    reply = async () => ({ ok: false, status: 502, json: async () => ({}) });
    await assert.rejects(askQueryTranslation("x", MODEL_SERVER_EXAMPLE, ""), {
      message:
        "The local server did not answer the translation (HTTP 502). Try again; if it keeps happening, restart the server.",
    });
    reply = async () => {
      throw new TypeError("Failed to fetch");
    };
    await assert.rejects(askQueryTranslation("x", MODEL_SERVER_EXAMPLE, ""), {
      message: "The local server cannot be reached. Check that it is still running, then try again.",
    });
  } finally {
    sessionStorage.clear();
    globals.fetch = realFetch;
  }
});

test("it is off by default: one button, no fields, and nothing is asked", async () => {
  const store = memoryStore();
  const { host, root, asked, sent } = await mount(store);
  const toggle = button(host, "Describe in plain English")!;
  assert.equal(toggle.getAttribute("aria-pressed"), "false");
  assert.equal(toggle.type, "button");
  // The only text field is the query box, and the toggle comes before it, so the keys that
  // move from the query box to its button, the guide and the results are as they were.
  assert.equal(host.querySelectorAll("input").length, 1);
  assert.equal(host.querySelector("input"), searchBox(host));
  assert.ok(toggle.compareDocumentPosition(searchBox(host)) & dom.window.Node.DOCUMENT_POSITION_FOLLOWING);
  assert.equal(byLabel(host, "Describe the scenes"), undefined);
  assert.deepEqual(asked, [["state"]]);
  assert.deepEqual(sent, []);
  assert.equal(store.items.size, 0, "nothing is saved before the user turns it on");
  const audit = await axe.run(host);
  assert.equal(audit.violations.length, 0, JSON.stringify(audit.violations, null, 2));
  await settled(() => root.unmount());
});

test("a translation is put into the query box, shown and editable, and not run", async () => {
  const store = memoryStore();
  const query = "sample.boxes[pedestrian] >= 2 and sample.range.min < 10m";
  const { host, root, asked, sent } = await mount(store, [translated({ query })]);
  await press(button(host, "Describe in plain English"));
  assert.equal(button(host, "Describe in plain English")!.getAttribute("aria-pressed"), "true");
  assert.deepEqual(JSON.parse(store.items.get(PLAIN_ENGLISH_KEY)!), { on: true, endpoint: "", model: "" });
  const form = host.querySelector('form[aria-label="Describe in plain English"]')!;
  assert.ok(form, "the plain-English fields show");
  const help = host.ownerDocument.getElementById(byLabel(host, "Describe the scenes")!.getAttribute("aria-describedby")!)!;
  assert.match(help.textContent ?? "", /nothing about your scenes/);
  assert.match(help.textContent ?? "", /nothing is searched until you choose Search\./);
  assert.equal(help.querySelector("a")!.getAttribute("href"), PLAIN_ENGLISH_GUIDE_URL);
  // The address and the name are formal text: no corrections or capitals from the platform.
  const server = byLabel(host, "Model server")!;
  assert.deepEqual(
    ["autocapitalize", "autocorrect", "spellcheck"].map((name) => server.getAttribute(name)),
    ["off", "off", "false"],
  );
  await type(byLabel(host, "Describe the scenes"), TRICKY);
  await type(server, ` ${MODEL_SERVER_EXAMPLE} `);
  await type(byLabel(host, "Model name, if the server needs one"), "a-model:7b");
  await settled(() => {
    form.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
  });
  assert.deepEqual(sent, [[TRICKY, MODEL_SERVER_EXAMPLE, "a-model:7b"]]);
  // Shown in the query box with the keyboard there, and nothing was searched.
  assert.equal(searchBox(host).value, query);
  assert.equal(document.activeElement, searchBox(host));
  assert.deepEqual(asked, [["state"]]);
  assert.equal(
    host.querySelector('form[aria-label="Describe in plain English"] [role="status"]')!.textContent,
    "The model's query is in the search box. Check it, change it if needed, then choose Search.",
  );
  assert.deepEqual(JSON.parse(store.items.get(PLAIN_ENGLISH_KEY)!), {
    on: true,
    endpoint: ` ${MODEL_SERVER_EXAMPLE} `,
    model: "a-model:7b",
  });
  const audit = await axe.run(host);
  assert.equal(audit.violations.length, 0, JSON.stringify(audit.violations, null, 2));

  // The user changes it and runs it.
  await type(searchBox(host), `${query} and agents >= 2`);
  await press(button(host, "Search"));
  assert.deepEqual(asked, [["state"], ["search", `${query} and agents >= 2`]]);
  await settled(() => root.unmount());
});

test("a query with a mistake is shown with it, and a refusal leaves the box as it was", async () => {
  const store = memoryStore({ [PLAIN_ENGLISH_KEY]: JSON.stringify({ on: true, endpoint: MODEL_SERVER_EXAMPLE }) });
  const refused = 'The model server address "http://localhost:8080" cannot be used: the host must be exactly 127.0.0.1.';
  const { host, root, asked, sent } = await mount(store, [
    translated({ query: "agents >= three", error: queryError }),
    translated({ query: null, problem: refused }),
    new Error("The translation did not finish within 120 seconds, so it was stopped."),
  ]);
  // Saved on: the fields show at once, with the saved address.
  assert.equal(byLabel(host, "Model server")!.value, MODEL_SERVER_EXAMPLE);
  assert.equal(byLabel(host, "Model name, if the server needs one")!.value, "");
  await type(byLabel(host, "Describe the scenes"), "three agents");
  await press(button(host, "Translate"));
  assert.equal(searchBox(host).value, "agents >= three");
  const alert = host.querySelector('form[aria-label="Describe in plain English"] [role="alert"]')!;
  assert.match(alert.querySelector("p")!.textContent ?? "", /but it has a mistake\. Correct it, then choose Search\. Query error at column 11/);
  assert.equal(alert.querySelector("pre")!.textContent, queryError.pointer);

  await type(searchBox(host), "agents >= 2");
  await press(button(host, "Translate"));
  assert.equal(searchBox(host).value, "agents >= 2", "a refusal does not touch the box");
  assert.equal(host.querySelector('form[aria-label="Describe in plain English"] [role="alert"]')!.textContent, refused);
  await press(button(host, "Translate"));
  assert.equal(
    host.querySelector('form[aria-label="Describe in plain English"] [role="alert"]')!.textContent,
    "The translation did not finish within 120 seconds, so it was stopped.",
  );
  assert.equal(button(host, "Translate")!.disabled, false);
  assert.equal(sent.length, 3);
  assert.deepEqual(asked, [["state"]], "no translation ran a search");

  // Turned off, the fields go and nothing more is sent; the address stays saved.
  await press(button(host, "Describe in plain English"));
  assert.equal(byLabel(host, "Describe the scenes"), undefined);
  assert.deepEqual(JSON.parse(store.items.get(PLAIN_ENGLISH_KEY)!), {
    on: false,
    endpoint: MODEL_SERVER_EXAMPLE,
    model: "",
  });
  await settled(() => root.unmount());
});

test("an answer that arrives after the part was turned off is dropped", async () => {
  const store = memoryStore({ [PLAIN_ENGLISH_KEY]: JSON.stringify({ on: true, endpoint: MODEL_SERVER_EXAMPLE }) });
  let deliver: (value: unknown) => void = () => {};
  const pending = new Promise((resolve) => {
    deliver = resolve;
  });
  const { host, root, asked, sent } = await mount(store, [pending]);
  await type(byLabel(host, "Describe the scenes"), "three agents");
  await press(button(host, "Translate"));
  assert.equal(button(host, "Translating…")!.disabled, true);
  assert.equal(sent.length, 1);
  // The user moves on: types a query and turns the part off while the model is still busy.
  await type(searchBox(host), "agents >= 2");
  const toggle = button(host, "Describe in plain English")!;
  toggle.focus();
  await press(toggle);
  assert.equal(byLabel(host, "Describe the scenes"), undefined);
  await settled(() => deliver(translated({ query: "agents >= 3" })));
  assert.equal(searchBox(host).value, "agents >= 2", "the late answer does not touch the query box");
  assert.equal(document.activeElement, toggle, "nor does it move the keyboard");
  assert.deepEqual(asked, [["state"]]);
  // Turned on again: no words from the dropped answer, and Translate can be chosen again.
  await press(toggle);
  const form = host.querySelector('form[aria-label="Describe in plain English"]')!;
  assert.equal(form.querySelector('[role="status"], [role="alert"]'), null);
  assert.equal(button(host, "Translate")!.disabled, false);
  assert.equal(sent.length, 1);
  await settled(() => root.unmount());
});
