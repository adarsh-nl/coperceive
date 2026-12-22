// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { JSDOM } from "jsdom";
import { getFocusableElements } from "./useFocusTrap.ts";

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
