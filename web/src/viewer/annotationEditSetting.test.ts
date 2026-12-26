// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import {
  DEFAULT_ANNOTATION_EDITING,
  annotationEditingFrom,
  initialAnnotationEditing,
  loadAnnotationEditing,
} from "./annotationEditSetting.ts";

test("Edit boxes is off unless the state says true", () => {
  assert.equal(DEFAULT_ANNOTATION_EDITING, false);
  assert.equal(annotationEditingFrom({ annotation_editing: true }), true);
  assert.equal(annotationEditingFrom({ annotation_editing: false }), false);
  for (const value of [{}, { annotation_editing: "true" }, { annotation_editing: 1 }, null, undefined, "on"]) {
    assert.equal(annotationEditingFrom(value), null, JSON.stringify(value));
  }
});

test("the window's initial state turns it on; without a desktop the saved value is that state", async () => {
  const scope = globalThis as unknown as { window?: { __COPERCEIVE_INITIAL_STATE__?: unknown } };
  const before = scope.window;
  try {
    scope.window = {};
    assert.equal(initialAnnotationEditing(), false);
    assert.equal(await loadAnnotationEditing(), false);
    scope.window = { __COPERCEIVE_INITIAL_STATE__: { annotation_editing: true } };
    assert.equal(initialAnnotationEditing(), true);
    assert.equal(await loadAnnotationEditing(), true);
    scope.window = { __COPERCEIVE_INITIAL_STATE__: { annotation_editing: "yes" } };
    assert.equal(initialAnnotationEditing(), false);
  } finally {
    scope.window = before;
  }
});
