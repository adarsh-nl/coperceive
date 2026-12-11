// SPDX-License-Identifier: Apache-2.0
/**
 * The cluster version banner: Copy copies only the runnable update command and
 * is hidden when there is none; the update note is plain text beside it.
 * Paths and names are placeholders.
 */
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});
const copied: string[] = [];
Object.defineProperty(dom.window.navigator, "clipboard", {
  value: {
    writeText: async (text: string) => {
      copied.push(text);
    },
  },
  configurable: true,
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
globals.getComputedStyle = dom.window.getComputedStyle;
globals.requestAnimationFrame = (callback: FrameRequestCallback) => dom.window.setTimeout(() => callback(0), 0);
globals.cancelAnimationFrame = (handle: number) => dom.window.clearTimeout(handle);
globals.IS_REACT_ACT_ENVIRONMENT = true;

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { ClusterVersionBanner } = await import("./DatasetView.tsx");
import type { ClusterVersionStatus } from "../hpc.ts";

const COMMAND = "<python> -m pip install --upgrade 'git+<repo-url>@v0.1.3'";

function older(overrides: Partial<ClusterVersionStatus>): ClusterVersionStatus {
  return {
    verdict: "older",
    found: "0.1.1",
    appVersion: "0.1.3",
    install: { kind: "bare_command", location: null, gitCommit: null, gitRef: null },
    update: COMMAND,
    updateNote: null,
    message: "The cluster's coperceive is 0.1.1, older than this app (0.1.3).",
    ...overrides,
  };
}

async function render(status: ClusterVersionStatus): Promise<{ host: HTMLElement; unmount: () => Promise<void> }> {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(ClusterVersionBanner, { status }));
  });
  return {
    host,
    unmount: async () => {
      await act(async () => {
        root.unmount();
      });
      host.remove();
    },
  };
}

function copyButton(host: HTMLElement): HTMLButtonElement | undefined {
  return Array.from(host.querySelectorAll("button")).find((button) => /Copy/.test(button.textContent ?? ""));
}

test("Copy copies only the command; the note is shown as plain text beside it", async () => {
  copied.length = 0;
  const note = "in the environment that provides <cluster-command>";
  const { host, unmount } = await render(older({ updateNote: note }));
  try {
    assert.equal(host.querySelector("code")?.textContent, COMMAND, "the code block holds only the command");
    assert.match(host.textContent ?? "", /in the environment that provides <cluster-command>/);
    const button = copyButton(host);
    assert.ok(button, "a runnable command can be copied");
    await act(async () => {
      button.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    assert.deepEqual(copied, [COMMAND], "the note is never copied with the command");
  } finally {
    await unmount();
  }
});

test("without a command (a container) there is no Copy, only the note", async () => {
  const note = "Rebuild the image <image> with coperceive 0.1.3.";
  const { host, unmount } = await render(older({ update: "", updateNote: note }));
  try {
    assert.equal(copyButton(host), undefined, "nothing runnable to copy");
    assert.equal(host.querySelector("code"), null);
    assert.match(host.textContent ?? "", /Rebuild the image <image> with coperceive 0\.1\.3\./);
  } finally {
    await unmount();
  }
});
