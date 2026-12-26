// SPDX-License-Identifier: Apache-2.0
/**
 * Settings → General → "Experiment builder (preview)", rendered in jsdom with a fake load and
 * save. Off by default; a change is saved first and only then announced to the sidebar, a
 * failed save puts the switch back with a note, and Reset to defaults turns it off.
 */
import assert from "node:assert/strict";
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
globals.CustomEvent = dom.window.CustomEvent;
globals.IS_REACT_ACT_ENVIRONMENT = true;

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { ExperimentBuilderSetting } = await import("./ExperimentBuilderSetting.tsx");
const { EXPERIMENT_BUILDER_EVENT } = await import("./experimentBuilderFlag.ts");

async function mount(options: { saved?: boolean; saveFails?: boolean } = {}) {
  const host = dom.window.document.createElement("div");
  dom.window.document.body.appendChild(host);
  const root = createRoot(host);
  const saves: boolean[] = [];
  const announced: boolean[] = [];
  const listen = (event: Event) => announced.push((event as CustomEvent<boolean>).detail);
  dom.window.addEventListener(EXPERIMENT_BUILDER_EVENT, listen);
  const props = {
    load: async () => options.saved ?? false,
    save: async (on: boolean) => {
      saves.push(on);
      if (options.saveFails) throw new Error("disk full");
    },
  };
  const render = async (resetCount: number) => {
    await act(async () => {
      root.render(React.createElement(ExperimentBuilderSetting, { ...props, resetCount }));
    });
  };
  await render(0);
  const box = () => host.querySelector("input[type=checkbox]") as HTMLInputElement;
  return {
    box,
    render,
    saves,
    announced,
    label: () => box().closest("label")?.textContent ?? "",
    alert: () => host.querySelector("[role=alert]")?.textContent ?? null,
    click: async () => {
      await act(async () => {
        box().click();
      });
    },
    unmount: async () => {
      dom.window.removeEventListener(EXPERIMENT_BUILDER_EVENT, listen);
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

test.after(() => {
  dom.window.close();
});

test("off by default; turning it on saves it, then tells the sidebar", async () => {
  const row = await mount();
  assert.equal(row.box().checked, false);
  assert.match(row.label(), /^Experiment builder \(preview\)/);
  assert.match(row.label(), /Adds New experiment to the HPC workspace/);
  assert.match(row.label(), /Still being finished\. Default: off\.$/);
  await row.click();
  assert.equal(row.box().checked, true);
  assert.deepEqual(row.saves, [true]);
  assert.deepEqual(row.announced, [true]);
  await row.click();
  assert.deepEqual(row.saves, [true, false]);
  assert.deepEqual(row.announced, [true, false]);
  await row.unmount();
});

test("a saved on is shown on; Reset to defaults turns it off and says so", async () => {
  const row = await mount({ saved: true });
  assert.equal(row.box().checked, true);
  await row.render(1);
  assert.equal(row.box().checked, false);
  assert.deepEqual(row.saves, [false]);
  assert.deepEqual(row.announced, [false]);
  await row.unmount();
});

test("a failed save puts the switch back, says what to do and tells the sidebar nothing", async () => {
  const row = await mount({ saveFails: true });
  await row.click();
  assert.equal(row.box().checked, false);
  assert.deepEqual(row.announced, []);
  assert.match(row.alert() ?? "", /^Coperceive could not save this setting, so it did not change\. Try again/);
  await row.unmount();
});
