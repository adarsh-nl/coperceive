// SPDX-License-Identifier: Apache-2.0
/**
 * The Library's dataset report: its words and choices (datasetReportModel.ts), how the list and
 * a report are asked for (listDatasetStats and makeDatasetReport in local.ts) and the section
 * itself (DatasetReport.tsx), rendered in jsdom with made-up answers. Labels, folders and
 * numbers are invented.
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
const { default: DatasetReport } = await import("./DatasetReport.tsx");
const { listDatasetStats, makeDatasetReport } = await import("./local.ts");
const {
  REPORT_FILE_NAME,
  REPORT_SANDBOX,
  chooseHint,
  documentLine,
  folderName,
  framedPage,
  placeLabel,
  reportSummary,
  toggleFolder,
} = await import("./datasetReportModel.ts");

type Json = Record<string, unknown>;
const source = (path: string) => readFileSync(new URL(`../../../${path}`, import.meta.url), "utf8");

const totals = { scenes: 2, samples: 4, agents: 4, boxes: 7 };
const entryOf = (folder: string, extra: Json = {}) => ({
  folder,
  label: `${folder} set`,
  totals,
  unreadable: 0,
  problem: null,
  ...extra,
});
const BROKEN = "The statistics document of the folder broken is not a statistics document in JSON.";
const LISTED = {
  documents: [
    entryOf("."),
    entryOf("broken", { label: null, totals: null, unreadable: null, problem: BROKEN }),
    entryOf("north"),
    entryOf("south", { unreadable: 1 }),
  ],
};
const PAGE =
  '<!DOCTYPE html>\n<html lang="en"><body><h1>Dataset comparison</h1><a href="#s0">Classes</a>' +
  '<h3 id="s0">Classes</h3></body></html>\n';
/** The same page as its frame shows it: the section link names the frame's own address. */
const FRAMED = PAGE.replace('href="#s0"', 'href="about:srcdoc#s0"');
const reportOf = (extra: Json = {}) => ({
  folders: ["south", "north"],
  labels: ["south set", "north set"],
  differing: ["totals", "classes"],
  html: PAGE,
  error: null,
  ...extra,
});

test("the words of the list and of a report", () => {
  assert.equal(folderName("."), "The library folder");
  assert.equal(folderName("-x"), "-x");
  assert.equal(documentLine(entryOf("a") as never), "2 scenes, 4 samples, 4 agents, 7 boxes");
  assert.equal(
    documentLine(entryOf("a", { totals: { scenes: 1, samples: 1, agents: 1, boxes: 1 }, unreadable: 2 }) as never),
    "1 scene, 1 sample, 1 agent, 1 box, 2 folders left out as unreadable",
  );
  assert.equal(documentLine(LISTED.documents[1] as never), "");
  assert.equal(reportSummary(reportOf() as never), "north set compared with south set, the reference. 2 parts differ.");
  assert.equal(reportSummary(reportOf({ differing: [] }) as never), "north set compared with south set, the reference. No part differs.");
  assert.equal(REPORT_FILE_NAME, "dataset-comparison.html");
  // An empty sandbox grants nothing: no script, no form, no navigation, no same origin.
  assert.equal(REPORT_SANDBOX, "");
});

test("the frame's copy of a report links its sections to the frame's own address", () => {
  assert.equal(framedPage(PAGE), FRAMED);
  // Every section link, and nothing else: an escaped quote from the data is not a link.
  const page = '<a href="#s0">a</a><a href="#s12">b</a><p>label &quot;href=&quot;#x</p>';
  assert.equal(
    framedPage(page),
    '<a href="about:srcdoc#s0">a</a><a href="about:srcdoc#s12">b</a><p>label &quot;href=&quot;#x</p>',
  );
  assert.equal(framedPage("<p>no links</p>"), "<p>no links</p>");
});

test("the first document ticked stays the reference", () => {
  let chosen = toggleFolder([], "south");
  chosen = toggleFolder(chosen, "north");
  chosen = toggleFolder(chosen, ".");
  assert.deepEqual(chosen, ["south", "north", "."]);
  assert.deepEqual(
    chosen.map((folder) => placeLabel(chosen, folder)),
    ["Reference", "Compared, 2 of 3", "Compared, 3 of 3"],
  );
  chosen = toggleFolder(chosen, "north");
  assert.deepEqual(chosen, ["south", "."]);
  assert.equal(placeLabel(chosen, "north"), null);
  const entries = LISTED.documents as never;
  assert.equal(chooseHint(entries, []), "Tick two or more statistics documents. The first one you tick is the reference.");
  assert.equal(chooseHint(entries, ["north", "south"]), null);
  assert.equal(chooseHint([LISTED.documents[0], LISTED.documents[1]] as never, ["."]), "Two usable statistics documents are needed for a report.");
});

/** Inside `act`: do something, then let every answer that is ready arrive and be drawn. */
async function settled(work: () => void) {
  await act(async () => {
    work();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const button = (host: Element, label: string) =>
  [...host.querySelectorAll("button")].find((item) => item.textContent === label) as HTMLButtonElement;
const boxes = (host: Element) => [...host.querySelectorAll<HTMLInputElement>('input[type="checkbox"]')];
const click = (element: HTMLElement) => settled(() => element.click());

test("the section lists the documents, shows a report in a frame that may run nothing, and exports it", async () => {
  const calls: unknown[] = [];
  const saved: string[] = [];
  let next: unknown = reportOf();
  const props = {
    list: async () => {
      calls.push("list");
      return LISTED;
    },
    report: async (folders: readonly string[]) => {
      calls.push([...folders]);
      return next;
    },
    save: async (html: string) => {
      saved.push(html);
      return "Saved the report to /made/up/dataset-comparison.html.";
    },
  };
  const host = document.getElementById("root")!;
  const root = createRoot(host);
  await settled(() => root.render(React.createElement(DatasetReport as never, props as never)));
  // Nothing is asked until the section is opened.
  assert.deepEqual(calls, []);
  const toggle = button(host, "Show");
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  await click(toggle);
  assert.equal(button(host, "Hide").getAttribute("aria-expanded"), "true");
  assert.deepEqual(calls, ["list"]);
  const rows = [...host.querySelectorAll("li")].map((item) => item.textContent);
  assert.deepEqual(rows, [
    "The library folder. set2 scenes, 4 samples, 4 agents, 7 boxes",
    `broken${BROKEN}`,
    "northnorth set2 scenes, 4 samples, 4 agents, 7 boxes",
    "southsouth set2 scenes, 4 samples, 4 agents, 7 boxes, 1 folder left out as unreadable",
  ]);
  assert.deepEqual(
    boxes(host).map((box) => box.disabled),
    [false, true, false, false],
  );
  assert.equal(button(host, "Show report").disabled, true);
  assert.equal(button(host, "Export report…").disabled, true);

  await click(boxes(host)[3]);
  await click(boxes(host)[2]);
  assert.match(host.textContent ?? "", /Reference/);
  assert.match(host.textContent ?? "", /Compared, 2 of 2/);
  await click(button(host, "Show report"));
  assert.deepEqual(calls[calls.length - 1], ["south", "north"]);
  const frame = host.querySelector("iframe")!;
  assert.equal(frame.getAttribute("sandbox"), "");
  // The frame shows the page with its section links on the frame's own address; the export below is the page itself.
  assert.equal(frame.getAttribute("srcdoc"), FRAMED);
  assert.equal(frame.getAttribute("title"), "Dataset comparison report");
  assert.equal(frame.getAttribute("src"), null);
  assert.match(host.textContent ?? "", /north set compared with south set, the reference\. 2 parts differ\./);

  await click(button(host, "Export report…"));
  assert.deepEqual(saved, [PAGE]);
  assert.match(host.textContent ?? "", /Saved the report to \/made\/up\/dataset-comparison\.html\./);

  // A changed choice takes the report away: what is shown always matches the ticks.
  await click(boxes(host)[0]);
  assert.equal(host.querySelector("iframe"), null);
  assert.equal(button(host, "Export report…").disabled, true);

  // A report that cannot be made says why, and nothing is framed.
  next = reportOf({ html: null, labels: [], differing: [], error: "Statistics document 2 was computed with other timing limits." });
  await click(button(host, "Show report"));
  assert.equal(host.querySelector("iframe"), null);
  assert.equal(host.querySelector('[role="alert"]')?.textContent, "Statistics document 2 was computed with other timing limits.");

  // A failed request is shown in its own words.
  props.report = async () => {
    throw new Error("The dataset report stopped: broken. Try again.");
  };
  await settled(() => root.render(React.createElement(DatasetReport as never, props as never)));
  await click(button(host, "Show report"));
  assert.equal(host.querySelector('[role="alert"]')?.textContent, "The dataset report stopped: broken. Try again.");
  await settled(() => root.unmount());

  // The Library shows the section, with a new one for each library folder.
  assert.match(source("web/src/desktop/LibraryScreen.tsx"), /<DatasetReport key=\{storage\.library_root\} \/>/);
});

test("an empty list says what to run", async () => {
  const host = document.getElementById("root")!;
  const root = createRoot(host);
  const props = { list: async () => ({ documents: [] }) };
  await settled(() => root.render(React.createElement(DatasetReport as never, props as never)));
  await click(button(host, "Show"));
  assert.match(host.textContent ?? "", /No statistics in this folder yet\. Run coperceive dataset stats on each dataset folder/);
  assert.equal(button(host, "Show report").disabled, true);
  await settled(() => root.unmount());
});

test("in the desktop app the list and a report come from the library_dataset_report command", async () => {
  const calls: { cmd: string; args: Json }[] = [];
  (dom.window as unknown as Json).__TAURI_INTERNALS__ = {
    invoke: async (cmd: string, args?: Json) => {
      calls.push({ cmd, args: args ?? {} });
      return LISTED;
    },
  };
  try {
    assert.deepEqual(await listDatasetStats(), LISTED);
    await makeDatasetReport(["south", "-x", "a b $HOME `x` é"]);
    assert.deepEqual(calls, [
      { cmd: "library_dataset_report", args: { folders: null } },
      { cmd: "library_dataset_report", args: { folders: ["south", "-x", "a b $HOME `x` é"] } },
    ]);
  } finally {
    delete (dom.window as unknown as Json).__TAURI_INTERNALS__;
  }
  const rust = source("src-tauri/src/main.rs");
  const command = /#\[tauri::command\]\s*async fn library_dataset_report\(([^)]*)\)/.exec(rust);
  assert.ok(command, "library_dataset_report is a plain #[tauri::command]");
  const parameters = command[1].split(",").map((item) => item.trim()).filter(Boolean);
  assert.deepEqual(parameters, ["app: tauri::AppHandle", "window: tauri::WebviewWindow", "folders: Option<Vec<String>>"]);
  assert.match(rust, /generate_handler!\[[^\]]*\blibrary_dataset_report,/);
});

test("on a served page the list and a report come from the server's dataset-stats routes", async () => {
  const realFetch = globals.fetch;
  const sent: { url: string; init: RequestInit }[] = [];
  let reply: () => Promise<unknown> = async () => ({ ok: true, status: 200, json: async () => LISTED });
  globals.fetch = async (url: string, init: RequestInit) => {
    sent.push({ url, init });
    return reply();
  };
  sessionStorage.setItem("coperceive-token", "made-up-token");
  sessionStorage.setItem("coperceive-origin", "http://127.0.0.1:41234");
  try {
    assert.deepEqual(await listDatasetStats(), LISTED);
    await makeDatasetReport(["south", "north"]);
    assert.deepEqual(
      sent.map(({ url, init }) => [init.method, url, init.body]),
      [
        ["GET", "http://127.0.0.1:41234/api/dataset-stats", undefined],
        ["POST", "http://127.0.0.1:41234/api/dataset-stats/report", '{"folders":["south","north"]}'],
      ],
    );
    const [listed, made] = sent.map(({ init }) => init.headers as Record<string, string>);
    assert.deepEqual(listed, { Authorization: "Bearer made-up-token" });
    assert.deepEqual(made, {
      Authorization: "Bearer made-up-token",
      "X-Coperceive-Request": "1",
      "Content-Type": "application/json",
    });
    reply = async () => ({ ok: false, status: 400, json: async () => ({ detail: "The dataset report reads a folder." }) });
    await assert.rejects(listDatasetStats(), { message: "The dataset report reads a folder." });
    reply = async () => ({ ok: false, status: 500, json: async () => ({}) });
    await assert.rejects(makeDatasetReport(["a", "b"]), {
      message:
        "The local server did not answer the dataset report (HTTP 500). Try again; if it keeps happening, restart the server.",
    });
    reply = async () => {
      throw new TypeError("network down");
    };
    await assert.rejects(listDatasetStats(), {
      message: "The local server cannot be reached. Check that it is still running, then try again.",
    });
  } finally {
    globals.fetch = realFetch;
    sessionStorage.clear();
  }
});
