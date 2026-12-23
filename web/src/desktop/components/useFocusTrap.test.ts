// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import React, { useRef } from "react";
import { createRoot } from "react-dom/client";
import { JSDOM } from "jsdom";
import { getFocusableElements, useFocusTrap } from "./useFocusTrap.ts";

describe("getFocusableElements", () => {
  it("returns enabled buttons and inputs in DOM order and skips disabled or tabindex=-1", () => {
    const dom = new JSDOM(
      `<div id="dialog">
        <button id="b1">First</button>
        <button id="b2" disabled>Disabled</button>
        <input id="i1" type="text" />
        <span id="s1" tabindex="-1">Not tabbable</span>
        <a id="a1" href="#about">Link</a>
        <button id="b3" aria-hidden="true">Hidden</button>
      </div>`,
    );
    const prevWindow = globalThis.window;
    // @ts-expect-error minimal jsdom window binding for getComputedStyle
    globalThis.window = dom.window;
    try {
      const dialog = dom.window.document.getElementById("dialog");
      assert.ok(dialog);
      const ids = getFocusableElements(dialog).map((el) => el.id);
      assert.deepEqual(ids, ["b1", "i1", "a1"]);
    } finally {
      globalThis.window = prevWindow;
    }
  });
});

describe("useFocusTrap", () => {
  it("keeps focus on the current control when parent re-renders with a new onEscape and restores focus only on close", async () => {
    const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>");
    const prevWindow = globalThis.window;
    const prevDocument = globalThis.document;
    const prevHTMLElement = globalThis.HTMLElement;
    const prevKeyboardEvent = globalThis.KeyboardEvent;
    const prevActEnv = (globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT;

    // @ts-expect-error jsdom globals for React DOM test
    globalThis.window = dom.window;
    globalThis.document = dom.window.document;
    globalThis.HTMLElement = dom.window.HTMLElement;
    globalThis.KeyboardEvent = dom.window.KeyboardEvent;
    (globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

    function ModalHarness({
      open,
      onEscape,
      tick,
    }: {
      open: boolean;
      onEscape: () => void;
      tick: number;
    }) {
      const dialogRef = useRef<HTMLDivElement>(null);
      useFocusTrap(dialogRef, open, onEscape);
      return React.createElement(
        "div",
        null,
        React.createElement("button", { id: "trigger", type: "button" }, "Open"),
        open
          ? React.createElement(
              "div",
              { ref: dialogRef, role: "dialog", "aria-modal": "true", "data-tick": String(tick) },
              React.createElement("button", { id: "first", type: "button" }, "First"),
              React.createElement("input", { id: "second", type: "text" }),
            )
          : null,
      );
    }

    const host = dom.window.document.getElementById("root");
    assert.ok(host);
    const root = createRoot(host);

    try {
      let escapes1 = 0;
      let escapes2 = 0;

      // Render closed and focus the trigger button.
      await React.act(async () => {
        root.render(
          React.createElement(ModalHarness, { open: false, onEscape: () => { escapes1 += 1; }, tick: 0 }),
        );
      });
      const trigger = dom.window.document.getElementById("trigger") as HTMLElement;
      assert.ok(trigger);
      trigger.focus();
      assert.equal(dom.window.document.activeElement, trigger);

      // Open dialog -> focus moves to first control.
      await React.act(async () => {
        root.render(
          React.createElement(ModalHarness, { open: true, onEscape: () => { escapes1 += 1; }, tick: 1 }),
        );
      });
      const first = dom.window.document.getElementById("first") as HTMLElement;
      const second = dom.window.document.getElementById("second") as HTMLElement;
      assert.equal(dom.window.document.activeElement, first);

      // User moves focus to the second control.
      second.focus();
      assert.equal(dom.window.document.activeElement, second);

      // Parent re-renders with a brand-new inline onEscape arrow -> focus MUST stay on second control!
      await React.act(async () => {
        root.render(
          React.createElement(ModalHarness, { open: true, onEscape: () => { escapes2 += 1; }, tick: 2 }),
        );
      });
      assert.equal(
        dom.window.document.activeElement,
        second,
        "re-rendering with a new onEscape callback must not yank focus off the current control",
      );

      // Escape invokes the latest onEscape ref (escapes2, not stale escapes1).
      await React.act(async () => {
        dom.window.document.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
      });
      assert.equal(escapes1, 0);
      assert.equal(escapes2, 1);

      // Closing the dialog restores focus to the trigger button.
      await React.act(async () => {
        root.render(
          React.createElement(ModalHarness, { open: false, onEscape: () => { escapes2 += 1; }, tick: 3 }),
        );
      });
      assert.equal(
        dom.window.document.activeElement,
        trigger,
        "closing the dialog must restore focus to the previously focused trigger",
      );
    } finally {
      await React.act(async () => {
        root.unmount();
      });
      globalThis.window = prevWindow;
      globalThis.document = prevDocument;
      globalThis.HTMLElement = prevHTMLElement;
      globalThis.KeyboardEvent = prevKeyboardEvent;
      (globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = prevActEnv;
    }
  });
});
