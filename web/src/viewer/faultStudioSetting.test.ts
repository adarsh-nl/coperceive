// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import { DEFAULT_FAULT_STUDIO, faultStudioFrom, initialFaultStudio, loadFaultStudio } from "./faultStudioSetting.ts";

test("the fault studio is off unless the state says true", () => {
  assert.equal(DEFAULT_FAULT_STUDIO, false);
  assert.equal(faultStudioFrom({ fault_studio: true }), true);
  assert.equal(faultStudioFrom({ fault_studio: false }), false);
  for (const value of [{}, { fault_studio: "true" }, { fault_studio: 1 }, null, undefined, "on"]) {
    assert.equal(faultStudioFrom(value), null, JSON.stringify(value));
  }
});

test("the window's initial state turns it on; without a desktop the saved value is that state", async () => {
  const scope = globalThis as unknown as { window?: { __COPERCEIVE_INITIAL_STATE__?: unknown } };
  const before = scope.window;
  try {
    scope.window = {};
    assert.equal(initialFaultStudio(), false);
    assert.equal(await loadFaultStudio(), false);
    scope.window = { __COPERCEIVE_INITIAL_STATE__: { fault_studio: true } };
    assert.equal(initialFaultStudio(), true);
    assert.equal(await loadFaultStudio(), true);
    scope.window = { __COPERCEIVE_INITIAL_STATE__: { fault_studio: "yes" } };
    assert.equal(initialFaultStudio(), false);
  } finally {
    scope.window = before;
  }
});
