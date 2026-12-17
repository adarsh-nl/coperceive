// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;
Object.defineProperty(globals, "navigator", { value: dom.window.navigator, configurable: true });
globals.HTMLElement = dom.window.HTMLElement;
globals.IS_REACT_ACT_ENVIRONMENT = true;

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { PrepareOutcome } = await import("./PrepareOutcome.tsx");

async function render(notice: { tone: "ok" | "error"; text: string }): Promise<HTMLElement> {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(PrepareOutcome, { notice }));
  });
  const shown = host.firstElementChild as HTMLElement | null;
  assert.ok(shown, "the outcome is rendered");
  return shown;
}

test("a prepare job that ended failed is an error, with no check mark", async () => {
  const shown = await render({
    tone: "error",
    text: "Preparation job 1234 ended failed. Check the job log on the cluster, then prepare again.",
  });
  assert.equal(shown.getAttribute("role"), "alert");
  assert.ok(shown.classList.contains("dv-outcome"));
  assert.ok(shown.classList.contains("is-error"), "error style");
  assert.ok(!shown.textContent?.includes("✓"), "no check mark on a failure");
  assert.ok(shown.textContent?.startsWith("Preparation job 1234 ended failed."));
});

test("a submitted prepare job keeps the success style and its check mark", async () => {
  const shown = await render({ tone: "ok", text: "Submitted preparation job 1234." });
  assert.equal(shown.getAttribute("role"), "status");
  assert.ok(!shown.classList.contains("is-error"));
  assert.equal(shown.textContent, "✓ Submitted preparation job 1234.");
});

test("DatasetView announces an ended-but-not-completed job with the error tone", () => {
  const source = readFileSync(new URL("./DatasetView.tsx", import.meta.url), "utf8");
  const failure = source.indexOf("ended ${job.state}`).join");
  assert.ok(failure > 0, "the failed-job message is still built in DatasetView");
  const call = source.lastIndexOf("setPrepareOutcome(", failure);
  assert.match(source.slice(call, failure), /tone: "error"/);
  // The outcome is drawn only through PrepareOutcome, never with a hard-coded check mark.
  assert.ok(!source.includes("✓ {prepareOutcome"));
  const css = readFileSync(new URL("../../index.css", import.meta.url), "utf8");
  assert.match(css, /\.dv-outcome\.is-error \{[^}]*color: var\(--danger\)/);
});
