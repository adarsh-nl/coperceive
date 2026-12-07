// SPDX-License-Identifier: Apache-2.0
/**
 * The cluster version probe never blocks the dataset view.
 *
 * `cluster_coperceive_status` can take up to 90 s on a busy login node (or not
 * answer at all). The dataset view asks for it on mount and must not wait on
 * it: the index is requested at once, its scenes render and stay usable while
 * the probe is still pending, and the warning appears only when the probe
 * answers. The view is rendered in jsdom and every command is answered by the
 * test seam in `clusterDatasets.ts`. Paths and names are placeholders.
 */
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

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
globals.KeyboardEvent = dom.window.KeyboardEvent;
globals.getComputedStyle = dom.window.getComputedStyle;
globals.requestAnimationFrame = (callback: FrameRequestCallback) => dom.window.setTimeout(() => callback(0), 0);
globals.cancelAnimationFrame = (handle: number) => dom.window.clearTimeout(handle);
globals.IS_REACT_ACT_ENVIRONMENT = true;

const React = (await import("react")).default;
const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
const { default: DatasetView } = await import("./DatasetView.tsx");
const { _setInvokeForTesting, _setListenForTesting } = await import("../clusterDatasets.ts");
import type { ClusterDetectDocument, ClusterIndexDocument } from "../clusterDatasets.ts";
import type { ClusterVersionStatus, ServerEntry } from "../hpc.ts";

// Only marks the page as the desktop app; every command goes through the seam below.
(dom.window as unknown as { __TAURI_INTERNALS__: unknown }).__TAURI_INTERNALS__ = {
  invoke: async (command: string) => {
    throw new Error(`unexpected command ${command}`);
  },
};

const profile = {
  id: "profile-1",
  profile: { name: "Fake cluster", data_roots: ["/datasets"], results_root: "/results" },
} as unknown as ServerEntry;

const dataset: ClusterDetectDocument = {
  schema: "coperceive-cluster-detect-1",
  path: "/datasets/v2v4real/test",
  adapter: "v2v4real",
  raw_root: "/datasets/v2v4real",
  split: "test",
  params: {},
  licence: null,
  scene_count: 2,
  status: "ok",
  reason: null,
};

const SENSORS = { sensors: 1, camera_samples: 0, lidar_samples: 10 };

const indexDocument: ClusterIndexDocument = {
  schema: "coperceive-cluster-index-1",
  adapter: "v2v4real",
  raw_root: "/datasets/v2v4real",
  split: "test",
  params: {},
  licence: null,
  fingerprint: { algorithm: "sha256", digest: "0".repeat(64), entries: 2, truncated: false },
  cache: { relative_path: "v2v4real/test" },
  scene_count: 2,
  scenes: [
    { scene_id: "scene-a", sample_count: 10, duration_s: 1, agent_count: 2, sensors: SENSORS },
    { scene_id: "scene-b", sample_count: 12, duration_s: 1.2, agent_count: 2, sensors: SENSORS },
  ],
  errors: [],
  truncated: false,
  elapsed_ms: 5,
};

const older: ClusterVersionStatus = {
  verdict: "older",
  found: "0.1.1",
  appVersion: "0.1.3",
  install: { kind: "bare_command", location: null, gitCommit: null, gitRef: null },
  update: "<python> -m pip install --upgrade 'git+<repo-url>@v0.1.3'",
  updateNote: null,
  message: "The cluster's coperceive is 0.1.1, older than this app (0.1.3).",
} as ClusterVersionStatus;

const calls: string[] = [];
let answerProbe: (status: ClusterVersionStatus) => void = () => undefined;

_setListenForTesting(async () => () => undefined);
_setInvokeForTesting(async (command) => {
  calls.push(command);
  if (command === "cluster_coperceive_status") {
    // Pending until the test answers it (a slow or silent login node).
    return (await new Promise<ClusterVersionStatus>((resolve) => {
      answerProbe = resolve;
    })) as never;
  }
  if (command === "dataset_index") return indexDocument as never;
  throw new Error(`unexpected command ${command}`);
});

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

test("the index loads and its scenes stay usable while the version probe has not answered", async () => {
  const container = dom.window.document.createElement("div");
  dom.window.document.body.appendChild(container);
  const root = createRoot(container);
  try {
    await act(async () => {
      root.render(
        React.createElement(DatasetView, {
          profile,
          dataset,
          onBack: () => undefined,
          onClose: () => undefined,
          initialStatuses: [],
        }),
      );
    });
    await act(async () => {
      await delay(50);
    });

    // Both were asked for on mount; only the index has answered.
    assert.ok(calls.includes("cluster_coperceive_status"), calls.join(", "));
    assert.ok(calls.includes("dataset_index"), calls.join(", "));
    const rows = () => Array.from(container.querySelectorAll<HTMLElement>("[data-scene-id]"));
    assert.deepEqual(
      rows().map((row) => row.dataset.sceneId),
      ["scene-a", "scene-b"],
    );
    assert.equal(container.querySelector('[aria-label="Cluster coperceive version"]'), null);
    assert.doesNotMatch(container.textContent ?? "", /Loading the dataset reader|Listing scenes|Reading scenes/);

    // A scene row still takes a click while the probe is pending.
    await act(async () => {
      rows()[1].click();
      await delay(20);
    });
    assert.equal(rows()[1].getAttribute("aria-selected"), "true");

    // The probe answers late: the warning appears and the scenes stay.
    await act(async () => {
      answerProbe(older);
      await delay(20);
    });
    const banner = container.querySelector('[aria-label="Cluster coperceive version"]');
    assert.ok(banner, "the warning appears once the probe answers");
    assert.match(banner.textContent ?? "", /older than this app/);
    assert.equal(rows().length, 2);
  } finally {
    // Unmount even when an assertion fails: a stuck index keeps DatasetView's 1 s timer alive.
    await act(async () => {
      root.unmount();
    });
    container.remove();
    _setInvokeForTesting(null);
    _setListenForTesting(null);
  }
});
