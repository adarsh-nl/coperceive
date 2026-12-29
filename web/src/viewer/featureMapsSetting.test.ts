// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import { DEFAULT_FEATURE_MAPS, initialFeatureMaps } from "./featureMapsSetting.ts";

test("feature maps are off by default, and the window's initial state wins when it is a boolean", () => {
  assert.equal(DEFAULT_FEATURE_MAPS, false);
  const scope = globalThis as unknown as { window?: { __COPERCEIVE_INITIAL_STATE__?: unknown } };
  const before = scope.window;
  try {
    scope.window = undefined;
    assert.equal(initialFeatureMaps(), false);
    scope.window = {};
    assert.equal(initialFeatureMaps(), false);
    scope.window = { __COPERCEIVE_INITIAL_STATE__: { feature_maps: true } };
    assert.equal(initialFeatureMaps(), true);
    scope.window = { __COPERCEIVE_INITIAL_STATE__: { feature_maps: "yes" } };
    assert.equal(initialFeatureMaps(), false);
  } finally {
    scope.window = before;
  }
});
