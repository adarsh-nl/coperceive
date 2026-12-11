// SPDX-License-Identifier: Apache-2.0
/**
 * Component tests for the Servers browser: the folder-check line and Open
 * action, and the one-level, cancellable folder listing.
 *
 * The browser is rendered in jsdom (no React test renderer): `remote_scan`,
 * `cancel_cluster_command` and `dataset_detect` are all answered by the test
 * seam in `clusterDatasets.ts`. That covers the reported states end to end: a
 * Checkpoints folder, a folder the cluster reports as "none", an error, a
 * successful detection, a typed path, a slow folder and its Cancel, a failing
 * folder that leaves the rest usable, a late reply, nested data folders
 * that name the same full path, a cut-short listing and its Retry, and folder
 * checks that wait for the selection to rest and are cancelled when the user
 * moves on. Paths are placeholders.
 */
import test from "node:test";
import assert from "node:assert";
import { JSDOM } from "jsdom";

// React and HpcBrowse need a DOM before they are imported.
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
globals.MouseEvent = dom.window.MouseEvent;
globals.getComputedStyle = dom.window.getComputedStyle;
globals.requestAnimationFrame = (callback: FrameRequestCallback) => dom.window.setTimeout(() => callback(0), 0);
globals.cancelAnimationFrame = (handle: number) => dom.window.clearTimeout(handle);
globals.IS_REACT_ACT_ENVIRONMENT = true;

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { default: HpcBrowse } = await import("./HpcBrowse.tsx");
const { _setInvokeForTesting } = await import("./clusterDatasets.ts");
import type { ClusterDetectDocument } from "./clusterDatasets.ts";
import type { FolderInfo, ScanDocument, ServerEntry } from "./hpc.ts";

const profile = {
  id: "profile-1",
  profile: {
    name: "Fake cluster",
    data_roots: ["/datasets"],
  },
} as unknown as ServerEntry;

function folder(overrides: Partial<FolderInfo> & Pick<FolderInfo, "path">): FolderInfo {
  return {
    depth: 1,
    is_scene: false,
    scene_id: null,
    dataset: false,
    scene_count: 0,
    has_manifest: false,
    has_complete: false,
    subfolder_count: 1,
    file_count: 0,
    recognised: null,
    ...overrides,
  } as FolderInfo;
}

const dataProfile = {
  id: "profile-2",
  profile: {
    name: "Placeholder cluster",
    data_roots: ["/data", "/data/cv"],
  },
} as unknown as ServerEntry;

function scan(folders: FolderInfo[]): ScanDocument {
  return {
    status: "ok",
    root: "/datasets",
    path: "/datasets",
    relative_path: ".",
    depth: 2,
    timeout_s: 10,
    max_entries: 200,
    max_total: 2000,
    elapsed_ms: 5,
    truncated: false,
    truncated_reason: null,
    folder_count: folders.length,
    scene_count: 0,
    dataset_count: 0,
    folders: [folder({ path: "." }), ...folders],
    scenes: [],
    datasets: [],
    skipped: [],
  } as unknown as ScanDocument;
}

function detectDocument(overrides: Partial<ClusterDetectDocument>): ClusterDetectDocument {
  return {
    schema: "coperceive-cluster-detect-1",
    path: "/datasets/v2v4real",
    adapter: "v2v4real",
    raw_root: "/datasets/v2v4real",
    split: "test",
    params: { split: "test" },
    licence: null,
    scene_count: 9,
    status: "ok",
    reason: null,
    ...overrides,
  };
}

/** A one-level listing of `relative` under `rootPath`; child paths are relative to the root. */
function scanAt(rootPath: string, relative: string, folders: FolderInfo[]): ScanDocument {
  return {
    ...scan(folders),
    root: rootPath,
    path: relative ? `${rootPath}/${relative}` : rootPath,
    relative_path: relative || ".",
    depth: 0,
    folders: [folder({ path: relative || "." }), ...folders],
  } as ScanDocument;
}

type DetectAnswer = ClusterDetectDocument | { status: "none" | "error"; reason?: string | null };
type ScanAnswer = (root: string, path: string) => ScanDocument | Promise<ScanDocument>;

let documentToScan = scan([folder({ path: "v2v4real", recognised: "V2V4Real · test" })]);
let scanAnswer: ScanAnswer = () => documentToScan;
let detectAnswer: (path: string) => DetectAnswer | Promise<DetectAnswer> = () =>
  detectDocument({ path: "/datasets/v2v4real", raw_root: "/datasets" });
const detectCalls: string[] = [];
// The request id each dataset_detect carried, in the same order as detectCalls.
const detectRequestIds: string[] = [];
const scanCalls: Array<{ root: string; path: string; requestId: string }> = [];
const cancelCalls: string[] = [];

// Only marks the page as the desktop app; every command goes through the seam below.
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  invoke: async (command: string) => {
    throw new Error(`unexpected command ${command}`);
  },
};

function useDetectAnswers(answer: (path: string) => DetectAnswer | Promise<DetectAnswer>): void {
  detectAnswer = answer;
}

function useScanAnswers(answer: ScanAnswer): void {
  scanAnswer = answer;
}

_setInvokeForTesting(async (command, args) => {
  if (command === "remote_scan") {
    const root = String(args?.root ?? "");
    const path = String(args?.path ?? "");
    scanCalls.push({ root, path, requestId: String(args?.requestId ?? "") });
    return (await scanAnswer(root, path)) as never;
  }
  if (command === "cancel_cluster_command") {
    cancelCalls.push(String(args?.requestId ?? ""));
    return undefined as never;
  }
  if (command === "cluster_coperceive_status") return null as never;
  if (command !== "dataset_detect") throw new Error(`unexpected command ${command}`);
  const path = String(args?.path ?? "");
  detectCalls.push(path);
  detectRequestIds.push(String(args?.requestId ?? ""));
  return (await detectAnswer(path)) as never;
});

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

interface Rendered {
  container: HTMLElement;
  root: ReturnType<typeof createRoot>;
  cleanup: () => Promise<void>;
}

async function renderBrowse(
  scanDocument: ScanDocument,
  options: { entry?: ServerEntry; answer?: ScanAnswer } = {},
): Promise<Rendered> {
  documentToScan = scanDocument;
  scanAnswer = options.answer ?? (() => documentToScan);
  detectCalls.length = 0;
  detectRequestIds.length = 0;
  scanCalls.length = 0;
  cancelCalls.length = 0;
  const container = dom.window.document.createElement("div");
  dom.window.document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => {
    root.render(React.createElement(HpcBrowse, { profile: options.entry ?? profile }));
  });
  // The first listing finishes. No folder check runs until a row is selected.
  await act(async () => {
    await delay(150);
  });
  return {
    container,
    root,
    cleanup: async () => {
      await act(async () => {
        root.unmount();
      });
      container.remove();
    },
  };
}

/**
 * Select a row as the user does; the debounced folder check (150 ms, 600 ms
 * for an uncounted row) then finishes within `wait`.
 */
async function selectRow(container: HTMLElement, index: number, wait = 300): Promise<void> {
  const row = container.querySelector(`[data-row-index="${index}"]`);
  assert.ok(row, `row ${index} must render`);
  await act(async () => {
    (row as HTMLElement).click();
    await delay(wait);
  });
}

async function click(element: Element | null | undefined, wait = 50): Promise<void> {
  assert.ok(element, "the element to click must render");
  await act(async () => {
    (element as HTMLElement).click();
    await delay(wait);
  });
}

function buttonNamed(container: HTMLElement, text: string): HTMLButtonElement | undefined {
  return Array.from(container.querySelectorAll("button")).find((button) => button.textContent === text);
}

function crumbButton(container: HTMLElement, label: string): HTMLButtonElement | undefined {
  return Array.from(container.querySelectorAll('nav[aria-label="Folder path"] button')).find(
    (button) => button.textContent === label,
  ) as HTMLButtonElement | undefined;
}

function pathField(container: HTMLElement): HTMLInputElement {
  const field = container.querySelector('input[aria-label="Folder to open"]');
  assert.ok(field, "the editable path field must render");
  return field as HTMLInputElement;
}

/** Type into a React-controlled input the way the browser does. */
async function typeInto(field: HTMLInputElement, value: string): Promise<void> {
  const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")?.set;
  assert.ok(setter);
  await act(async () => {
    setter.call(field, value);
    field.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
}

function openButton(container: HTMLElement): HTMLButtonElement {
  const button = container.querySelector("button.c-primary-wide");
  assert.ok(button, "the inspector's primary Open button must render");
  return button as HTMLButtonElement;
}

function inspectorText(container: HTMLElement): string {
  return container.textContent ?? "";
}

test("a Checkpoints folder never says 'Checking what this folder holds…' and cannot open", async () => {
  useDetectAnswers(() => detectDocument({}));
  const rendered = await renderBrowse(
    scan([folder({ path: "checkpoints", recognised: "Checkpoints · 2" })]),
  );
  try {
    await selectRow(rendered.container, 0);
    assert.doesNotMatch(inspectorText(rendered.container), /Checking what this folder holds/);
    assert.strictEqual(openButton(rendered.container).disabled, true);
    assert.deepStrictEqual(detectCalls, [], "a Checkpoints folder is not a dataset to detect");
  } finally {
    await rendered.cleanup();
  }
});

test("a folder the cluster reports as 'none' stops checking and says so", async () => {
  useDetectAnswers(() => ({ status: "none", reason: null }));
  const rendered = await renderBrowse(
    scan([folder({ path: "v2v4real", recognised: "V2V4Real · test" })]),
  );
  try {
    await selectRow(rendered.container, 0);
    assert.doesNotMatch(inspectorText(rendered.container), /Checking what this folder holds/);
    assert.match(inspectorText(rendered.container), /No dataset coperceive recognises in this folder/);
    assert.strictEqual(openButton(rendered.container).disabled, true);
    assert.deepStrictEqual(detectCalls, ["/datasets/v2v4real"]);
  } finally {
    await rendered.cleanup();
  }
});

test("a folder the cluster reports as an error shows the reason and stops checking", async () => {
  useDetectAnswers(() => ({ status: "error", reason: "permission denied" }));
  const rendered = await renderBrowse(
    scan([folder({ path: "v2v4real", recognised: "V2V4Real · test" })]),
  );
  try {
    await selectRow(rendered.container, 0);
    assert.doesNotMatch(inspectorText(rendered.container), /Checking what this folder holds/);
    assert.match(inspectorText(rendered.container), /permission denied/);
    assert.strictEqual(openButton(rendered.container).disabled, true);
  } finally {
    await rendered.cleanup();
  }
});

test("a detected folder shows its split and count, and Open opens that dataset", async () => {
  useDetectAnswers(() => detectDocument({}));
  const rendered = await renderBrowse(
    scan([folder({ path: "v2v4real", recognised: "V2V4Real · test" })]),
  );
  try {
    await selectRow(rendered.container, 0);
    assert.doesNotMatch(inspectorText(rendered.container), /Checking what this folder holds/);
    assert.match(inspectorText(rendered.container), /split test · 9 scenes/);
    const button = openButton(rendered.container);
    assert.strictEqual(button.disabled, false);

    const opened: ClusterDetectDocument[] = [];
    const listener = (event: Event) => {
      opened.push((event as CustomEvent<{ dataset: ClusterDetectDocument }>).detail.dataset);
    };
    dom.window.addEventListener("coperceive-open-dataset", listener);
    try {
      await act(async () => {
        button.click();
      });
    } finally {
      dom.window.removeEventListener("coperceive-open-dataset", listener);
    }
    assert.strictEqual(opened.length, 1);
    assert.strictEqual(opened[0]?.adapter, "v2v4real");
    assert.strictEqual(opened[0]?.split, "test");
  } finally {
    await rendered.cleanup();
  }
});

test("selecting another folder drops the previous detection while its check runs", async () => {
  const pending: Array<(answer: DetectAnswer) => void> = [];
  useDetectAnswers((path) => {
    if (path === "/datasets/opv2v") return detectDocument({ path, raw_root: path, adapter: "opv2v", scene_count: 16 });
    return new Promise<DetectAnswer>((resolve) => pending.push(resolve));
  });
  const rendered = await renderBrowse(
    scan([
      folder({ path: "opv2v", recognised: "OPV2V · test" }),
      folder({ path: "v2v4real", recognised: "V2V4Real · test" }),
    ]),
  );
  try {
    await selectRow(rendered.container, 0);
    assert.match(inspectorText(rendered.container), /split test · 16 scenes/);
    const row = rendered.container.querySelector('[data-row-index="1"]');
    assert.ok(row, "the v2v4real row must render");
    await act(async () => {
      (row as HTMLElement).click();
      await delay(250);
    });
    // The new check is still pending: the previous folder's result must not
    // stay on screen or keep Open enabled.
    assert.match(inspectorText(rendered.container), /Checking what this folder holds/);
    assert.doesNotMatch(inspectorText(rendered.container), /16 scenes/);
    assert.strictEqual(openButton(rendered.container).disabled, true);
    let opened = 0;
    const listener = () => {
      opened += 1;
    };
    dom.window.addEventListener("coperceive-open-dataset", listener);
    try {
      await act(async () => {
        openButton(rendered.container).click();
      });
    } finally {
      dom.window.removeEventListener("coperceive-open-dataset", listener);
    }
    assert.strictEqual(opened, 0, "a pending folder check must not open a dataset");
  } finally {
    await rendered.cleanup();
  }
});

test("listing a folder runs no dataset_detect until the user selects a row", async () => {
  useDetectAnswers(() => detectDocument({}));
  const rendered = await renderBrowse(
    scan([
      folder({ path: "opv2v", recognised: "OPV2V · test" }),
      folder({ path: "v2v4real", recognised: "V2V4Real · test" }),
    ]),
  );
  try {
    await act(async () => {
      await delay(300);
    });
    assert.deepStrictEqual(detectCalls, [], "no row is checked before the user picks one");
    assert.doesNotMatch(inspectorText(rendered.container), /Checking what this folder holds/);
    assert.strictEqual(rendered.container.querySelector('[aria-selected="true"]'), null, "no row is auto-selected");
    await selectRow(rendered.container, 1);
    assert.deepStrictEqual(detectCalls, ["/datasets/v2v4real"]);
  } finally {
    await rendered.cleanup();
  }
});

test("child rows of a one-level listing show no counts, and selecting one checks it", async () => {
  useDetectAnswers(() => ({ status: "none", reason: null }));
  const rendered = await renderBrowse(
    scanAt("/data", "", [folder({ path: "cv", counted: false, subfolder_count: -1, file_count: -1 })]),
    { entry: dataProfile },
  );
  try {
    const row = rendered.container.querySelector('[data-row-index="0"]');
    assert.ok(row);
    assert.doesNotMatch(row.textContent ?? "", /-1/);
    assert.deepStrictEqual(detectCalls, []);
    // An uncounted row waits longer (600 ms) before its check starts.
    await selectRow(rendered.container, 0, 300);
    assert.deepStrictEqual(detectCalls, [], "the check waits for the selection to rest");
    await act(async () => {
      await delay(500);
    });
    assert.deepStrictEqual(detectCalls, ["/data/cv"], "an uncounted folder is checked once the user selects it");
    assert.strictEqual(rendered.container.querySelector(".c-facts"), null, "the inspector shows no counts it does not have");
  } finally {
    await rendered.cleanup();
  }
});

test("a typed absolute path opens under the longest matching data folder", async () => {
  const rendered = await renderBrowse(scanAt("/data", "", [folder({ path: "cv" })]), {
    entry: dataProfile,
    answer: (root, path) => scanAt(root, path, path ? [folder({ path: `${path}/opv2v` })] : [folder({ path: "cv" })]),
  });
  try {
    assert.strictEqual(pathField(rendered.container).value, "/data", "the field shows the full path");
    await typeInto(pathField(rendered.container), "/data/cv/opencood/");
    await click(buttonNamed(rendered.container, "Go"));
    const last = scanCalls[scanCalls.length - 1];
    assert.strictEqual(last?.root, "/data/cv");
    assert.strictEqual(last?.path, "opencood");
    assert.ok(last?.requestId, "every listing carries a request id");
    assert.strictEqual(pathField(rendered.container).value, "/data/cv/opencood");
    assert.match(rendered.container.textContent ?? "", /opv2v/);
  } finally {
    await rendered.cleanup();
  }
});

test("nested data folders never share a listing: /data + cv is not /data/cv + ''", async () => {
  // Rows are relative to the root they were read under: under /data the child
  // of cv is "cv/x", under /data/cv it is "x". Both name the same full path.
  const rendered = await renderBrowse(scanAt("/data", "", [folder({ path: "cv" })]), {
    entry: dataProfile,
    answer: (root, path) => {
      if (root === "/data" && path === "cv") return scanAt(root, path, [folder({ path: "cv/x" })]);
      if (root === "/data/cv" && path === "") return scanAt(root, path, [folder({ path: "x" })]);
      if (root === "/data/cv" && path === "x") return scanAt(root, path, [folder({ path: "x/y" })]);
      return scanAt(root, path, [folder({ path: "cv" })]);
    },
  });
  try {
    await click(rendered.container.querySelector('button[aria-label="Open folder cv"]'));
    assert.deepStrictEqual(
      scanCalls.map(({ root, path }) => ({ root, path })),
      [
        { root: "/data", path: "" },
        { root: "/data", path: "cv" },
      ],
    );
    assert.strictEqual(pathField(rendered.container).value, "/data/cv");

    // The same full path under the nested data folder is read again, under that root.
    await typeInto(pathField(rendered.container), "/data/cv");
    await click(buttonNamed(rendered.container, "Go"));
    const reread = scanCalls[scanCalls.length - 1];
    assert.strictEqual(scanCalls.length, 3, "the listing read under /data is not reused for the root /data/cv");
    assert.deepStrictEqual({ root: reread?.root, path: reread?.path }, { root: "/data/cv", path: "" });
    assert.strictEqual(pathField(rendered.container).value, "/data/cv");

    // Its child opens as /data/cv/x, never /data/cv/cv/x.
    await click(rendered.container.querySelector('button[aria-label="Open folder x"]'));
    const opened = scanCalls[scanCalls.length - 1];
    assert.deepStrictEqual({ root: opened?.root, path: opened?.path }, { root: "/data/cv", path: "x" });
    assert.strictEqual(pathField(rendered.container).value, "/data/cv/x");
    assert.doesNotMatch(rendered.container.textContent ?? "", /cv\/cv/);

    // Each root keeps its own listing: back under /data, cv answers from the cache.
    const before = scanCalls.length;
    const select = rendered.container.querySelector('select[aria-label="Data folder"]') as HTMLSelectElement | null;
    assert.ok(select, "two data folders show the data folder picker");
    const setter = Object.getOwnPropertyDescriptor(dom.window.HTMLSelectElement.prototype, "value")?.set;
    assert.ok(setter);
    await act(async () => {
      setter.call(select, "/data");
      select.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
      await delay(50);
    });
    await click(rendered.container.querySelector('button[aria-label="Open folder cv"]'));
    assert.strictEqual(scanCalls.length, before, "/data + cv was read once and is kept");
    assert.strictEqual(pathField(rendered.container).value, "/data/cv");
  } finally {
    await rendered.cleanup();
  }
});

test("a typed path outside the data folders is refused, naming them", async () => {
  const rendered = await renderBrowse(scanAt("/data", "", [folder({ path: "cv" })]), { entry: dataProfile });
  try {
    const before = scanCalls.length;
    await typeInto(pathField(rendered.container), "/elsewhere/raw");
    await click(buttonNamed(rendered.container, "Go"));
    assert.strictEqual(scanCalls.length, before, "nothing is read for a refused path");
    const alert = rendered.container.querySelector('[role="alert"]');
    assert.match(alert?.textContent ?? "", /\/elsewhere\/raw is not inside this server's data folders \(\/data, \/data\/cv\)/);
    // The listing on screen stays.
    assert.ok(rendered.container.querySelector('[data-row-index="0"]'));
  } finally {
    await rendered.cleanup();
  }
});

test("a slow folder shows 'Reading <path>… n s', and Cancel stops that request", async () => {
  const rendered = await renderBrowse(scanAt("/data", "", [folder({ path: "griffin" })]), {
    entry: dataProfile,
    answer: (root, path) =>
      path === "griffin" ? new Promise<ScanDocument>(() => undefined) : scanAt(root, path, [folder({ path: "griffin" })]),
  });
  try {
    await click(rendered.container.querySelector('button[aria-label="Open folder griffin"]'), 1300);
    assert.match(rendered.container.textContent ?? "", /Reading \/data\/griffin… [1-9]\d* s/);
    assert.strictEqual(pathField(rendered.container).disabled, false, "the path stays editable while reading");
    const griffin = scanCalls.find((call) => call.path === "griffin");
    assert.ok(griffin);
    await click(buttonNamed(rendered.container, "Cancel"));
    assert.deepStrictEqual(cancelCalls, [griffin.requestId], "Cancel names the same request");
    assert.match(rendered.container.textContent ?? "", /Stopped reading \/data\/griffin\./);
    assert.doesNotMatch(rendered.container.textContent ?? "", /Reading \/data\/griffin…/);
    assert.ok(buttonNamed(rendered.container, "Retry"));
    assert.ok(buttonNamed(rendered.container, "Up"));
  } finally {
    await rendered.cleanup();
  }
});

test("an error for one folder leaves the crumbs, the path field and other folders usable", async () => {
  const rendered = await renderBrowse(scanAt("/data", "", [folder({ path: "broken" }), folder({ path: "opencood" })]), {
    entry: dataProfile,
    answer: (root, path) => {
      if (path === "broken") return Promise.reject("Reading /data/broken stopped answering for 30 s.");
      if (path === "opencood") return scanAt(root, path, [folder({ path: "opencood/v2xset" })]);
      return scanAt(root, path, [folder({ path: "broken" }), folder({ path: "opencood" })]);
    },
  });
  try {
    await click(rendered.container.querySelector('button[aria-label="Open folder broken"]'));
    const alert = rendered.container.querySelector('[role="alert"]');
    assert.match(alert?.textContent ?? "", /Reading \/data\/broken stopped answering for 30 s\./);
    assert.ok(buttonNamed(rendered.container, "Retry"));
    assert.strictEqual(pathField(rendered.container).disabled, false);
    assert.strictEqual(pathField(rendered.container).value, "/data/broken");

    // The root crumb answers from the cache: no new listing.
    const callsBefore = scanCalls.length;
    const rootCrumb = crumbButton(rendered.container, "/data");
    assert.ok(rootCrumb);
    assert.strictEqual(rootCrumb.disabled, false);
    await click(rootCrumb);
    assert.strictEqual(scanCalls.length, callsBefore);
    assert.match(rendered.container.textContent ?? "", /opencood/);

    // Another folder still opens.
    await click(rendered.container.querySelector('button[aria-label="Open folder opencood"]'));
    assert.match(rendered.container.textContent ?? "", /v2xset/);
    assert.strictEqual(rendered.container.querySelector('[role="alert"]'), null);
  } finally {
    await rendered.cleanup();
  }
});

test("a late reply for a folder the user left is ignored, and going back reads it again", async () => {
  const pending: Array<(document: ScanDocument) => void> = [];
  const rendered = await renderBrowse(scanAt("/data", "", [folder({ path: "griffin" }), folder({ path: "opencood" })]), {
    entry: dataProfile,
    answer: (root, path) => {
      if (path === "griffin") return new Promise<ScanDocument>((resolve) => pending.push(resolve));
      return scanAt(root, path, [folder({ path: "griffin" }), folder({ path: "opencood" })]);
    },
  });
  try {
    await click(rendered.container.querySelector('button[aria-label="Open folder griffin"]'));
    const first = scanCalls.find((call) => call.path === "griffin");
    assert.ok(first);
    // Moving off the slow folder stops its read.
    await click(crumbButton(rendered.container, "/data"));
    assert.deepStrictEqual(cancelCalls, [first.requestId]);
    // Its reply arrives anyway, late: it must not show up.
    await act(async () => {
      pending[0]?.(scanAt("/data", "griffin", [folder({ path: "griffin/late-row" })]));
      await delay(50);
    });
    assert.doesNotMatch(rendered.container.textContent ?? "", /late-row/);
    assert.match(rendered.container.textContent ?? "", /opencood/);
    // Going back reads it again with a new request id.
    await click(rendered.container.querySelector('button[aria-label="Open folder griffin"]'));
    const griffinCalls = scanCalls.filter((call) => call.path === "griffin");
    assert.strictEqual(griffinCalls.length, 2);
    assert.notStrictEqual(griffinCalls[1]?.requestId, first.requestId);
  } finally {
    await rendered.cleanup();
  }
});

test("stepping through uncounted rows starts one dataset_detect, for the row the user stops on", async () => {
  useDetectAnswers(() => ({ status: "none", reason: null }));
  const uncounted = (path: string) => folder({ path, counted: false, subfolder_count: -1, file_count: -1 });
  const rendered = await renderBrowse(scanAt("/data", "", [uncounted("a"), uncounted("b"), uncounted("c")]), {
    entry: dataProfile,
  });
  try {
    // Reading pace: 200 ms on each row, longer than the 150 ms of a counted row.
    await selectRow(rendered.container, 0, 200);
    await selectRow(rendered.container, 1, 200);
    await selectRow(rendered.container, 2, 800);
    assert.deepStrictEqual(detectCalls, ["/data/c"], "only the row the selection rests on is checked");
    assert.deepStrictEqual(cancelCalls, [], "nothing started, so nothing is cancelled");
    assert.ok(detectRequestIds[0], "the detect carries a request id");
  } finally {
    await rendered.cleanup();
  }
});

test("moving to another row cancels the running dataset_detect before the next one starts", async () => {
  const cancelledBeforeB: string[][] = [];
  useDetectAnswers((path) => {
    if (path === "/data/b") {
      cancelledBeforeB.push([...cancelCalls]);
      return { status: "none", reason: null };
    }
    // The check of a hangs on the login node.
    return new Promise<DetectAnswer>(() => undefined);
  });
  const uncounted = (path: string) => folder({ path, counted: false, subfolder_count: -1, file_count: -1 });
  const rendered = await renderBrowse(scanAt("/data", "", [uncounted("a"), uncounted("b")]), { entry: dataProfile });
  try {
    await selectRow(rendered.container, 0, 800);
    assert.deepStrictEqual(detectCalls, ["/data/a"]);
    const first = detectRequestIds[0];
    assert.ok(first, "the detect of a carries a request id");
    assert.match(inspectorText(rendered.container), /Checking what this folder holds/);

    await selectRow(rendered.container, 1, 800);
    assert.deepStrictEqual(cancelCalls, [first], "the check of a is cancelled by its own request id");
    assert.deepStrictEqual(cancelledBeforeB, [[first]], "a is cancelled before b's check is sent");
    assert.deepStrictEqual(detectCalls, ["/data/a", "/data/b"]);
    assert.notStrictEqual(detectRequestIds[1], first, "each check has its own request id");
    assert.match(inspectorText(rendered.container), /No dataset coperceive recognises in this folder/);
  } finally {
    await rendered.cleanup();
  }
  // b's check had settled: unmounting cancels nothing more.
  assert.deepStrictEqual(cancelCalls, [detectRequestIds[0]]);
});

test("a listing the scan cut short says why and offers Retry, which reads the folder again", async () => {
  let reads = 0;
  const rendered = await renderBrowse(scanAt("/data", "", [folder({ path: "a" })]), {
    entry: dataProfile,
    answer: (root, path) => {
      reads += 1;
      if (reads === 1) {
        return { ...scanAt(root, path, [folder({ path: "a" })]), truncated: true, truncated_reason: "timeout" } as ScanDocument;
      }
      return scanAt(root, path, [folder({ path: "a" }), folder({ path: "b" })]);
    },
  });
  try {
    assert.match(rendered.container.textContent ?? "", /The scan stopped after 10 s/);
    const retry = buttonNamed(rendered.container, "Retry");
    assert.ok(retry, "a cut-short listing is not final: Retry is offered");
    assert.strictEqual(rendered.container.querySelector('[data-row-index="1"]'), null);

    await click(retry);
    assert.strictEqual(scanCalls.length, 2, "Retry reads the folder again instead of answering from the cache");
    assert.deepStrictEqual(
      scanCalls.map(({ root, path }) => ({ root, path })),
      [
        { root: "/data", path: "" },
        { root: "/data", path: "" },
      ],
    );
    assert.notStrictEqual(scanCalls[1]?.requestId, scanCalls[0]?.requestId);
    assert.ok(rendered.container.querySelector('[data-row-index="1"]'), "the full listing shows b");
    assert.doesNotMatch(rendered.container.textContent ?? "", /The scan stopped after/);
    assert.strictEqual(buttonNamed(rendered.container, "Retry"), undefined, "a complete listing offers no Retry");
  } finally {
    await rendered.cleanup();
  }
});
