// SPDX-License-Identifier: Apache-2.0
/**
 * The "Notify me when a cluster job finishes" switch, rendered in jsdom with a
 * fake permission answer and a fake save. The page is not marked as the
 * desktop app, so nothing here can reach a real notification service.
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
globals.IS_REACT_ACT_ENVIRONMENT = true;

const React = await import("react");
const { act } = React;
const { createRoot } = await import("react-dom/client");
const { JobNotificationSetting } = await import("./JobNotificationSetting.tsx");
const { PERMISSION_FAILED, PERMISSION_REFUSED, requestJobNotificationPermission } = await import(
  "./jobNotifications.ts"
);
import type { PermissionAnswer } from "./jobNotifications.ts";

interface Fakes {
  saved?: boolean | Promise<boolean>;
  answer?: PermissionAnswer | Promise<PermissionAnswer>;
  /** The request itself fails. */
  askThrows?: boolean;
}

async function mount(fakes: Fakes = {}) {
  const host = dom.window.document.createElement("div");
  dom.window.document.body.appendChild(host);
  const root = createRoot(host);
  const saves: boolean[] = [];
  let asked = 0;
  const props = {
    ask: async () => {
      asked += 1;
      if (fakes.askThrows) throw new Error("the request failed");
      return await (fakes.answer ?? { ok: true });
    },
    load: async () => (await fakes.saved) ?? false,
    save: async (on: boolean) => {
      saves.push(on);
    },
  };
  const render = async (resetCount: number) => {
    await act(async () => {
      root.render(React.createElement(JobNotificationSetting, { ...props, resetCount }));
    });
  };
  await render(0);
  const box = () => host.querySelector("input[type=checkbox]") as HTMLInputElement;
  return {
    box,
    render,
    saves,
    asked: () => asked,
    alert: () => host.querySelector("[role=alert]")?.textContent ?? null,
    alertId: () => host.querySelector("[role=alert]")?.id ?? null,
    label: () => box().closest("label")?.textContent ?? "",
    click: async () => {
      await act(async () => {
        box().click();
      });
    },
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

test("off by default; turning it on with the system's permission keeps it on and saves it", async () => {
  const row = await mount();
  assert.equal(row.box().checked, false);
  assert.match(row.label(), /^Notify me when a cluster job finishes/);
  assert.match(row.label(), /finishes, fails or is cancelled\. Works only while Coperceive is open\. Default: off\.$/);
  assert.equal(row.asked(), 0, "showing the setting asks nothing");

  await row.click();
  assert.equal(row.asked(), 1);
  assert.equal(row.box().checked, true);
  assert.equal(row.box().disabled, false);
  assert.deepEqual(row.saves, [true]);
  assert.equal(row.alert(), null);
  await row.unmount();
});

test("refused, or the request failed: the switch goes back to off and says why and what to do", async () => {
  for (const message of [PERMISSION_REFUSED, PERMISSION_FAILED]) {
    const row = await mount({ answer: { ok: false, message } });
    await row.click();
    assert.equal(row.box().checked, false);
    assert.equal(row.box().disabled, false);
    assert.equal(row.alert(), message);
    assert.deepEqual(row.saves, [], "the setting was never saved as on");
    assert.ok(row.alertId(), "the note has an id");
    assert.equal(row.box().getAttribute("aria-describedby"), row.alertId(), "the note is tied to the switch");

    // Trying again clears the note while the system is asked again.
    await row.click();
    assert.equal(row.asked(), 2);
    assert.equal(row.alert(), message);
    await row.unmount();
  }
});

test("while the system is being asked the switch shows on, ignores clicks and stays reachable by keyboard", async () => {
  let answer: (value: PermissionAnswer) => void = () => undefined;
  const row = await mount({ answer: new Promise<PermissionAnswer>((resolve) => (answer = resolve)) });
  assert.equal(row.box().getAttribute("aria-disabled"), null);
  assert.equal(row.box().getAttribute("aria-describedby"), null, "no note: nothing to point at");
  row.box().focus();
  await row.click();
  assert.equal(row.box().checked, true);
  // Not `disabled`: a disabled control leaves the tab order and can drop the keyboard focus.
  assert.equal(row.box().disabled, false);
  assert.equal(row.box().getAttribute("aria-disabled"), "true");
  assert.equal(dom.window.document.activeElement, row.box());
  assert.deepEqual(row.saves, []);

  await row.click();
  await row.click();
  assert.equal(row.asked(), 1, "a click while asking does not ask again");
  assert.equal(row.box().checked, true, "and does not turn the switch off");
  assert.deepEqual(row.saves, []);

  await act(async () => answer({ ok: true }));
  assert.equal(row.box().getAttribute("aria-disabled"), null);
  assert.equal(dom.window.document.activeElement, row.box());
  assert.deepEqual(row.saves, [true]);
  await row.unmount();
});

test("Reset to defaults while the system is being asked wins: the late answer changes nothing", async () => {
  for (const late of [{ ok: true }, { ok: false, message: PERMISSION_REFUSED }] as PermissionAnswer[]) {
    let answer: (value: PermissionAnswer) => void = () => undefined;
    const row = await mount({ answer: new Promise<PermissionAnswer>((resolve) => (answer = resolve)) });
    await row.click();
    assert.equal(row.box().checked, true);
    await row.render(1);
    assert.equal(row.box().checked, false, "the reset turned it off");
    assert.equal(row.box().getAttribute("aria-disabled"), null, "and the switch can be used again");
    assert.deepEqual(row.saves, [false]);

    await act(async () => answer(late));
    assert.equal(row.box().checked, false);
    assert.deepEqual(row.saves, [false], "the answer to the dropped question saved nothing");
    assert.equal(row.alert(), null, "and left no note");
    await row.unmount();
  }
});

test("a choice made while the saved value was still loading is kept", async () => {
  let loaded: (value: boolean) => void = () => undefined;
  const row = await mount({ saved: new Promise<boolean>((resolve) => (loaded = resolve)) });
  await row.click();
  assert.equal(row.box().checked, true);
  assert.deepEqual(row.saves, [true]);
  await act(async () => loaded(false));
  assert.equal(row.box().checked, true, "the older saved value does not undo it");
  await row.unmount();
});

test("a permission request that throws is treated as a failed request", async () => {
  const row = await mount({ askThrows: true });
  await row.click();
  assert.equal(row.box().checked, false);
  assert.equal(row.alert(), PERMISSION_FAILED);
  assert.deepEqual(row.saves, []);
  await row.unmount();
});

test("turning it off, and resetting the section, never ask the system", async () => {
  const row = await mount({ saved: true });
  assert.equal(row.box().checked, true, "the saved choice is shown");
  await row.click();
  assert.equal(row.box().checked, false);
  assert.deepEqual(row.saves, [false]);

  await row.click();
  assert.deepEqual(row.saves, [false, true]);
  assert.equal(row.asked(), 1);
  await row.render(1);
  assert.equal(row.box().checked, false, "Reset to defaults turns it off");
  assert.deepEqual(row.saves, [false, true, false]);
  assert.equal(row.asked(), 1, "neither turning off nor the reset asked");
  await row.render(1);
  assert.deepEqual(row.saves, [false, true, false], "the same reset is not applied twice");
  await row.unmount();
});

test("outside the desktop app's main window the real permission request refuses without asking anyone", async () => {
  // No fake here: this is the app's own function, in a page that is not the desktop app.
  assert.deepEqual(await requestJobNotificationPermission(), { ok: false, message: PERMISSION_FAILED });
});
