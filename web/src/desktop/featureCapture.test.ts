// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import { MIB, captureBudgetBytes, captureBudgetProblem, captureLabel } from "./featureCapture.ts";

test("the budget is a whole number of MiB above 0, or empty for the default", () => {
  for (const ok of ["", "  ", "1", "64", " 256 "]) assert.equal(captureBudgetProblem(ok), null, ok);
  for (const bad of ["0", "-1", "1.5", "64MiB", "1e3", "$(touch x)", "６４"]) {
    assert.match(captureBudgetProblem(bad) ?? "", /^Give the feature-map budget as a whole number of MiB above 0/, bad);
  }
  assert.match(captureBudgetProblem("99999999999999") ?? "", /larger than this app can send/);
});

test("the request carries bytes, and nothing for the default or a bad value", () => {
  assert.equal(captureBudgetBytes("64"), 64 * MIB);
  assert.equal(captureBudgetBytes(" 1 "), MIB);
  assert.equal(captureBudgetBytes(""), undefined);
  assert.equal(captureBudgetBytes("0"), undefined);
});

test("the review line says whether maps are saved and within what", () => {
  assert.equal(captureLabel(false, "64"), "Not saved");
  assert.equal(captureLabel(true, ""), "Saved, at most 256 MiB for the run (the default)");
  assert.equal(captureLabel(true, "64"), "Saved, at most 64 MiB (67108864 bytes) for the run");
});
