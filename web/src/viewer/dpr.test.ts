import { describe, it } from "node:test";
import assert from "node:assert/strict";
import { capDevicePixelRatio, MAX_VIEWER_DPR } from "./dpr.ts";

describe("capDevicePixelRatio", () => {
  it("preserves standard and HiDPI scaling factors up to MAX_VIEWER_DPR", () => {
    assert.equal(MAX_VIEWER_DPR, 2);
    assert.equal(capDevicePixelRatio(1), 1);
    assert.equal(capDevicePixelRatio(1.25), 1.25);
    assert.equal(capDevicePixelRatio(1.5), 1.5);
    assert.equal(capDevicePixelRatio(2), 2);
  });

  it("caps 3x+ displays at MAX_VIEWER_DPR so frame time stays bounded", () => {
    assert.equal(capDevicePixelRatio(2.5), 2);
    assert.equal(capDevicePixelRatio(3), 2);
    assert.equal(capDevicePixelRatio(4), 2);
  });

  it("falls back to 1 for invalid, sub-1, or missing DPR values", () => {
    assert.equal(capDevicePixelRatio(undefined), 1);
    assert.equal(capDevicePixelRatio(null), 1);
    assert.equal(capDevicePixelRatio(0), 1);
    assert.equal(capDevicePixelRatio(-2), 1);
    assert.equal(capDevicePixelRatio(0.5), 1);
    assert.equal(capDevicePixelRatio(Number.NaN), 1);
    assert.equal(capDevicePixelRatio(Number.POSITIVE_INFINITY), 1);
  });

  it("respects a valid custom maxDpr and ignores invalid caps", () => {
    assert.equal(capDevicePixelRatio(2, 1.5), 1.5);
    assert.equal(capDevicePixelRatio(3, Number.NaN), 2);
    assert.equal(capDevicePixelRatio(3, 0.5), 2);
  });
});
