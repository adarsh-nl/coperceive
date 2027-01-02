// SPDX-License-Identifier: Apache-2.0
/**
 * Which columns a table keeps when it is too narrow for all of them. The widths are
 * the Library's; the page itself is measured in tests/test_viewer_browser.py.
 */
import assert from "node:assert/strict";
import test from "node:test";
import { fittingColumns } from "./gridColumns.ts";

const LIBRARY = [
  { key: "scene", min: 130 },
  { key: "dataset", min: 150 },
  { key: "duration", min: 110, drop: 4 },
  { key: "agents", min: 64, drop: 2 },
  { key: "modalities", min: 150, drop: 1 },
  { key: "size", min: 72, drop: 3 },
  { key: "check", min: 96 },
  { key: "open", min: 64 },
];
const ALL = LIBRARY.map((column) => column.key);

const keys = (width: number | null) => fittingColumns(LIBRARY, width).map((column) => column.key);
const without = (...gone: string[]) => ALL.filter((key) => !gone.includes(key));

test("columns leave in their drop order, and only as many as needed", () => {
  // 836 px of columns, 7 gaps of 12 px and 48 px of padding: 968 px.
  assert.deepEqual(keys(968), ALL);
  assert.deepEqual(keys(967), without("modalities"));
  assert.deepEqual(keys(806), without("modalities"));
  // 744 px: a 1280 px window with the sidebar and the inspector.
  assert.deepEqual(keys(744), without("modalities", "agents"));
  assert.deepEqual(keys(700), without("modalities", "agents", "size"));
  assert.deepEqual(keys(600), without("modalities", "agents", "size", "duration"));
});

test("a column without a drop number never leaves, and no width keeps every column", () => {
  assert.deepEqual(keys(1), ["scene", "dataset", "check", "open"]);
  assert.deepEqual(keys(null), ALL);
  const fixed = [{ min: 300 }, { min: 300 }];
  assert.equal(fittingColumns(fixed, 100), fixed);
});
