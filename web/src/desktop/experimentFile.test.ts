// SPDX-License-Identifier: Apache-2.0
/**
 * Reading an experiment file for New experiment: what fills the form, what is listed as not
 * taken, and every kind of file that is refused. The experiments are the plan parity cases',
 * as their JSON text; the field names are held to the format's own schema. Values are made up.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {
  CAPSULE_BLOCKS,
  EXPERIMENT_FIELDS,
  MAX_EXPERIMENT_BYTES,
  openExperimentFile,
  readExperimentFile,
  type ExperimentFile,
} from "./experimentFile.ts";
import { jsonText, readJson, readOverrides, type JsonValue } from "./overridesText.ts";

const read = (path: string) => readFileSync(new URL(`../../../${path}`, import.meta.url), "utf8");
const parity = readJson(read("tests/fixtures/plan_parity/cases.json")) as unknown as {
  cases: { name: string; config_overrides: string; experiment: { [key: string]: JsonValue } }[];
};
const parityCase = parity.cases.find((item) => item.name === "experiment_config_base_sha256");
assert.ok(parityCase);
const experiment = parityCase.experiment;

function taken(source: string): ExperimentFile {
  const found = readExperimentFile(source);
  assert.ok(!("error" in found), "error" in found ? found.error : "");
  return found;
}

function refusal(source: string): string {
  const found = readExperimentFile(source);
  assert.ok("error" in found, `not refused: ${source.slice(0, 200)}`);
  return found.error;
}

/** The case's experiment with one block changed. */
const changed = (name: string, fields: { [key: string]: unknown }) =>
  JSON.stringify({ ...JSON.parse(jsonText(experiment)), [name]: { ...JSON.parse(jsonText(experiment[name])), ...fields } });

test("the overrides become rows that write the case's own text, and the config's hash is kept", () => {
  const found = taken(jsonText(experiment));
  assert.equal(found.baseSha256, "ab".repeat(32));
  assert.equal(found.capsule, false);
  // Byte for byte what the CLI writes from the file: 1.0 stays 1.0, 1e-05 stays 1e-05.
  assert.equal(readOverrides(found.rows).text, parityCase.config_overrides);
  assert.deepEqual(found.rows[0], {
    path: ["model", "args", "voxel_size"],
    kind: "list",
    text: "[0.8, 0.8, 4]",
  });
  assert.deepEqual(
    taken(changed("config", { overrides: [{ path: ["a"], value: null }, { path: ["b"], value: false }], base_sha256: null })),
    { ...found, baseSha256: null, rows: [{ path: ["a"], kind: "null", text: "" }, { path: ["b"], kind: "boolean", text: "false" }] },
  );
});

test("every other value the file states is listed by name, and none of the empty ones", () => {
  assert.deepEqual(taken(jsonText(experiment)).left, [
    { name: "split.name", value: "test" },
    { name: "split.scene_count", value: "2" },
    { name: "split.scene_ids", value: '["val03", "val07"]' },
    { name: "model.plugin", value: "opencood" },
    { name: "model.key", value: "cobevt-lidar-v2xset" },
    { name: "checkpoint.file_name", value: "cobevt.zip" },
    { name: "eval.preset", value: jsonText((experiment.eval as { preset: JsonValue }).preset, " ") },
    { name: "eval.protocol", value: "default" },
    { name: "eval.config_sha256", value: String((experiment.eval as { config_sha256: JsonValue }).config_sha256) },
  ]);
  const more = {
    ...JSON.parse(jsonText(experiment)),
    id: "exp-0123456789ab",
    fault: { format: "coperceive-fault-spec", seed: 7 },
    seeds: { fault: 7, model: null },
  };
  const left = new Map(taken(JSON.stringify(more)).left.map(({ name, value }) => [name, value]));
  assert.equal(left.get("id"), "exp-0123456789ab");
  assert.equal(left.get("fault"), '{"format": "coperceive-fault-spec", "seed": 7}');
  assert.equal(left.get("seeds.fault"), "7");
  // A long value is cut, and says how long it is.
  const ids = Array.from({ length: 500 }, (_, at) => `scene-${at}`);
  const scenes = taken(changed("split", { scene_ids: ids })).left.find(({ name }) => name === "split.scene_ids");
  assert.match(scenes?.value ?? "", /^\["scene-0", .{200,300}… \([0-9]{4} characters\)$/);
});

test("a capsule gives its experiment; another version, schema or block is refused", () => {
  const card = { schema: "coperceive-repro-card", schema_version: 2, experiment: JSON.parse(jsonText(experiment)), job: null };
  const found = taken(JSON.stringify(card));
  assert.equal(found.capsule, true);
  assert.equal(found.baseSha256, "ab".repeat(32));
  for (const [change, why] of [
    [{ schema_version: 1 }, /^It is a repro card with version 1; this app reads version 2/],
    [{ schema_version: 3 }, /version 3; this app reads version 2/],
    [{ schema_version: "2" }, /version "2"; this app reads version 2/],
    [{ schema_version: undefined }, /with no version/],
    [{ schema: "coperceive-cluster-index-1" }, /^Its schema is coperceive-cluster-index-1, not coperceive-repro-card/],
    [{ later: 1 }, /^It has the field later, which this app does not know\. .* Update the app/],
    [{ experiment: null }, /^It holds no experiment\.$/],
  ] as const) {
    assert.match(refusal(JSON.stringify({ ...card, ...change })), why);
  }
});

test("a file that is not an experiment this app knows in every field is refused with the reason", () => {
  const plain = JSON.parse(jsonText(experiment));
  const without = (name: string) => Object.fromEntries(Object.entries(plain).filter(([key]) => key !== name));
  for (const [source, why] of [
    ["", /^It is not a JSON file\./],
    ["{", /^It is not a JSON file\./],
    ["[1]", /^It holds no experiment\.$/],
    ['"text"', /^It holds no experiment\.$/],
    ['{"name": "web", "version": "1.0.0"}', /^It has no field dataset, which every experiment has\. Choose/],
    [JSON.stringify(without("seeds")), /^It has no field seeds,/],
    [JSON.stringify({ ...plain, notes: "x" }), /^It has the field notes, which this app does not know\./],
    [JSON.stringify({ ...plain, train: { epochs: 1, seed: null, resume: false } }), /^It trains a model .* coperceive experiment train\.$/],
    [JSON.stringify({ ...plain, id: "exp-1" }), /^Its field id is not an experiment id/],
    [JSON.stringify({ ...plain, id: null }), /^Its field id is not an experiment id/],
    [JSON.stringify({ ...plain, config: [] }), /^Its field config is not a block of fields\.$/],
    [changed("model", { url: "x" }), /^It has the field model\.url, which this app does not know\./],
    [changed("model", { key: null }), /^Its field model\.key is not one name \(no path\)\.$/],
    [changed("model", { code: { forge: "github" } }), /^Its field model\.code is not a repository/],
    [changed("dataset", { adapter: "/data/sets" }), /^Its field dataset\.adapter is not one name/],
    [changed("split", { scene_ids: ["a", 1] }), /^Its field split\.scene_ids is not a list of scene names or null\.$/],
    [changed("split", { scene_count: -1 }), /^Its field split\.scene_count is not a whole number or null\.$/],
    [changed("checkpoint", { size_bytes: 1.5 }), /^Its field checkpoint\.size_bytes is not a whole number or null\.$/],
    [changed("config", { base_sha256: "AB".repeat(32) }), /^Its field config\.base_sha256 is not a SHA-256 .* or null\.$/],
    [changed("config", { base_sha256: 5 }), /^Its field config\.base_sha256 is not a SHA-256/],
    [changed("config", { overrides: null }), /^Its field config\.overrides is not a list of overrides/],
    [changed("config", { overrides: [{ path: "a.b", value: 1 }] }), /^Its field config\.overrides is not a list/],
    [changed("config", { overrides: [{ path: ["a"], value: 1, note: "" }] }), /^Its field config\.overrides is not a list/],
    [changed("eval", { protocol: "new" }), /^Its field eval\.protocol is not default, legacy or null\.$/],
    [changed("eval", { preset: { id: "p", sha256: null } }), /^Its field eval\.preset is not a preset/],
  ] as const) {
    assert.match(refusal(source), why);
  }
});

test("overrides a job cannot carry are refused as the form's own rows would be", () => {
  const overrides = (...rows: [string[], unknown][]) =>
    refusal(changed("config", { overrides: rows.map(([path, value]) => ({ path, value })) }));
  assert.match(overrides([["a"], 1], [["a"], 2]), /^Its config overrides are not ones a job can carry\. Override 2: a is given twice/);
  assert.match(overrides([["a"], 1], [["a", "b"], 2]), /Override 2: a\.b lies inside a/);
  assert.match(overrides([[], 1]), /Override 1: A path has 1 to 16 keys/);
  assert.match(overrides([["a"], { b: 1 }]), /Override 1: Write a list as JSON/);
  assert.match(overrides([["a"], "/etc/passwd"]), /Override 1: Text here holds no path/);
  // The marker the form's own reader puts around a number is no way to give one.
  assert.match(overrides([["a"], { "\u0000number": "1; x" }]), /^It holds a NUL character/);
  assert.match(overrides(...Array.from({ length: 65 }, (_, at): [string[], unknown] => [[`k${at}`], at])), /65 overrides are too many/);
});

test("a huge, broken or unreadable file is refused before or without being parsed", async () => {
  const open = async (bytes: Uint8Array<ArrayBuffer> | string) => {
    const found = await openExperimentFile(new Blob([bytes]));
    return "error" in found ? found.error : found;
  };
  assert.deepEqual(await open(jsonText(experiment)), taken(jsonText(experiment)));
  let asked = false;
  const huge = await openExperimentFile({
    size: MAX_EXPERIMENT_BYTES + 1,
    arrayBuffer: async () => {
      asked = true;
      return new ArrayBuffer(0);
    },
  });
  assert.ok("error" in huge && huge.error.startsWith("It is larger than 1 MiB"));
  assert.equal(asked, false, "a file that is too large is not even read");
  const spaces = " ".repeat(MAX_EXPERIMENT_BYTES - jsonText(experiment).length * 2);
  assert.equal(typeof (await open(`${spaces}${jsonText(experiment)}`)), "object", "within the limit");
  assert.match(String(await open(new Uint8Array([0x7b, 0xff, 0x7d]))), /^It is not a text file in UTF-8\./);
  assert.match(String(await open(`\ufeff${jsonText(experiment)}`)), /^It is not a JSON file\./);
  const deep = `${"[".repeat(200_000)}${"]".repeat(200_000)}`;
  assert.match(String(await open(deep)), /^It is not a JSON file\.|^It holds no experiment\.$|nested too deeply/);
  const failed = await openExperimentFile({ size: 1, arrayBuffer: () => Promise.reject(new Error("gone")) });
  assert.deepEqual(failed, { error: "It could not be read (gone). Choose it again." });
});

test("the fields this module knows are the format's, block by block", () => {
  const schema = JSON.parse(read("docs/spec/repro-card-v2.schema.json"));
  const blocks = schema.$defs.experiment.properties;
  // The id may be missing in a file, and an experiment that trains is refused.
  const known = Object.keys(blocks).filter((name) => name !== "id" && name !== "train").sort();
  assert.deepEqual(Object.keys(EXPERIMENT_FIELDS).sort(), known);
  for (const name of known.filter((item) => item !== "fault")) {
    const fields = Object.keys(EXPERIMENT_FIELDS[name]).sort();
    assert.deepEqual(fields, Object.keys(blocks[name].properties).sort(), name);
    assert.deepEqual(fields, [...blocks[name].required].sort(), name);
  }
  assert.deepEqual([...CAPSULE_BLOCKS].sort(), Object.keys(schema.properties).sort());
  assert.equal(schema.properties.schema_version.const, 2);
});
