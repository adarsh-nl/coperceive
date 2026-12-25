// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { isPresetRef, presetLabel, presetWarning, pythonRepr, type PresetRef } from "./presetWarning.ts";

type VectorCase = {
  name: string;
  a: string;
  a_presets: (PresetRef | null)[];
  b: string;
  b_presets: (PresetRef | null)[];
  difference: string | null;
  message: string | null;
};

// The file tests/test_preset_warning_vectors.py holds `coperceive eval compare` to.
const VECTORS_FILE = "../../../tests/fixtures/preset_warning/vectors.json";

function cases(): VectorCase[] {
  const text = readFileSync(new URL(VECTORS_FILE, import.meta.url), "utf8");
  return (JSON.parse(text) as { cases: VectorCase[] }).cases;
}

test("shared vectors: the viewer's warning is the line eval compare prints", () => {
  const all = cases();
  assert.ok(all.length >= 15, "the vector file is the one the Python test reads");
  assert.deepEqual(
    [...new Set(all.map((item) => item.difference))].sort(),
    [null, "id", "missing", "mixed", "sha256"].sort(),
  );
  for (const item of all) {
    const warning = presetWarning(item.a, item.a_presets, item.b, item.b_presets);
    if (item.message === null) {
      assert.equal(warning, null, item.name);
    } else {
      assert.deepEqual(warning, { difference: item.difference, message: item.message }, item.name);
    }
  }
});

test("run ids are quoted as Python's repr quotes them", () => {
  assert.equal(pythonRepr("det-a"), "'det-a'");
  assert.equal(pythonRepr("it's"), `"it's"`);
  assert.equal(pythonRepr(`a'b"c`), `'a\\'b"c'`);
  assert.equal(pythonRepr("back\\slash"), "'back\\\\slash'");
  assert.equal(pythonRepr("tab\there\nnew\rline"), "'tab\\there\\nnew\\rline'");
  assert.equal(pythonRepr("bell\u0007del\u007f"), "'bell\\x07del\\x7f'");
  assert.equal(pythonRepr("über-läufer and space"), "'über-läufer and space'");
  assert.equal(pythonRepr("nbsp\u00a0zwsp\u200bls\u2028"), "'nbsp\\xa0zwsp\\u200bls\\u2028'");
  assert.equal(pythonRepr("car-\u{1F697}"), "'car-\u{1F697}'");
  assert.equal(pythonRepr("tag\u{E0041}"), "'tag\\U000e0041'");
  assert.equal(pythonRepr("-run $HOME `id`"), "'-run $HOME `id`'");
});

test("a recorded preset is an id and a hash; anything else is no preset", () => {
  const ref = { id: "preset-one-v1", sha256: "ab".repeat(32) };
  assert.equal(isPresetRef(ref), true);
  assert.equal(presetLabel(ref), "preset-one-v1");
  for (const bad of [null, undefined, "preset-one-v1", [], { id: "x" }, { id: 1, sha256: "y" }]) {
    assert.equal(isPresetRef(bad), false, JSON.stringify(bad));
  }
  assert.equal(presetLabel(null), null);
  assert.equal(presetLabel(undefined), null);
});

test("one scene per run, as the viewer passes them: agreement is silent, a difference warns", () => {
  const one = { id: "preset-one-v1", sha256: "1".repeat(64) };
  const two = { id: "preset-two-v1", sha256: "2".repeat(64) };
  assert.equal(presetWarning("a", [one], "b", [{ ...one }]), null);
  assert.equal(presetWarning("a", [null], "b", [null]), null);
  assert.equal(presetWarning("a", [one], "b", [two])?.difference, "id");
  assert.equal(presetWarning("a", [one], "b", [{ ...one, sha256: "3".repeat(64) }])?.difference, "sha256");
  assert.equal(presetWarning("a", [null], "b", [two])?.difference, "missing");
  assert.match(presetWarning("a", [one], "b", [null])?.message ?? "", /^warning: runs 'a' and 'b' do not both record/);
});
