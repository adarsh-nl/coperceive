// SPDX-License-Identifier: Apache-2.0
/**
 * The overrides form's text and the diff it shows, against the cases that
 * tests/test_config_overrides.py holds coperceive/models/overrides.py to
 * (`tests/fixtures/config_overrides/vectors.json`): the same rows give the same bytes, the
 * same rows are refused, and one answer of `coperceive model overrides --json` shows the
 * same lines.
 */
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  JsonNumber,
  diffLines,
  jsonText,
  numberText,
  readJson,
  readOverrides,
  type OverrideRow,
} from "./overridesText.ts";

interface Case {
  name: string;
  rows: { path: string[]; value: string }[];
  text: string;
  app: string;
}
const vectors = JSON.parse(
  readFileSync(new URL("../../../tests/fixtures/config_overrides/vectors.json", import.meta.url), "utf8"),
) as { texts: Case[]; refused: Case[]; diff: { name: string; answer: string; lines: string[] }[] };

/** The rows as typed into the form. */
function typed(rows: Case["rows"]): OverrideRow[] {
  return rows.map(({ path, value }) => {
    if (value === "null") return { path, kind: "null", text: "" };
    if (value === "true" || value === "false") return { path, kind: "boolean", text: value };
    if (value.startsWith('"')) return { path, kind: "text", text: JSON.parse(value) as string };
    if (value.startsWith("[")) return { path, kind: "list", text: value };
    return { path, kind: "number", text: ` ${value} ` };
  });
}

for (const item of vectors.texts) {
  test(`the text of typed rows is coperceive's: ${item.name}`, () => {
    assert.deepEqual(readOverrides(typed(item.rows)), {
      text: item.text,
      problems: item.rows.map(() => null),
      problem: null,
    });
    assert.equal(jsonText(readJson(item.text)), item.text, "and it reads back as itself");
  });
}

for (const item of vectors.refused) {
  test(`refused as coperceive refuses it: ${item.name}`, () => {
    const read = readOverrides(typed(item.rows));
    assert.equal(read.text, null);
    const said = [...read.problems.map((problem) => problem?.text ?? null), read.problem].filter(
      (problem) => problem !== null,
    );
    assert.ok(said.some((problem) => problem.includes(item.app)), JSON.stringify(said));
    for (const problem of said) assert.ok(problem.endsWith("."), problem);
  });
}

for (const item of vectors.diff) {
  test(`the diff the app shows is the one coperceive prints: ${item.name}`, () => {
    assert.deepEqual(diffLines(item.answer), item.lines);
  });
}

test("a problem is named at its own row, and no row is no text", () => {
  const row = (path: string[], kind: OverrideRow["kind"], text: string): OverrideRow => ({ path, kind, text });
  assert.deepEqual(readOverrides([]), { text: "", problems: [], problem: null });
  const read = readOverrides([
    row(["a"], "number", "0.3"),
    row(["b"], "number", "0,3"),
    row(["c"], "boolean", "yes"),
    row(["d"], "list", "0.4, 0.4"),
    row(["a"], "number", "1"),
    row(["e", " f"], "null", ""),
  ]);
  assert.equal(read.text, null);
  assert.equal(read.problems[0], null);
  const said = read.problems.map((problem) => problem?.text ?? "");
  assert.match(said[1], /with a point/);
  assert.equal(said[2], "Choose true or false.");
  assert.match(said[3], /as JSON/);
  assert.match(said[4], /^a is given twice/);
  assert.match(said[5], /^Key 2 of the path/);
  // Where the fault is: the form marks that field only.
  assert.deepEqual(
    read.problems.map((problem) => problem?.at ?? null),
    [null, "value", "value", "value", "path", 1],
  );
  assert.equal(readOverrides([row(["a"], "text", "a@b")]).problems[0]?.at, "value");
  assert.equal(readOverrides([row(Array<string>(17).fill("k"), "null", "")]).problems[0]?.at, "path");
  // Not JSON numbers, so a job cannot carry them as numbers.
  for (const text of ["", ".5", "1.", "+1", "01", "1_000", "nan", "Infinity", "0x10"]) {
    assert.notEqual(readOverrides([row(["a"], "number", text)]).problems[0], null, text);
  }
  // Half of a character that needs two UTF-16 units is no text.
  assert.notEqual(readOverrides([row(["a"], "text", "\ud83d")]).problems[0], null);
  assert.match(readOverrides([row(["ab ~x"], "null", "")]).problem ?? "", /reads as a path/);
});

test("a JSON text is read with every number as written", () => {
  const read = readJson('{"a": [1, 1.0, -2e3], "b": "1.0 \\" 2", "c": {"3": 4}}') as Record<string, unknown>;
  assert.deepEqual(read, {
    a: [new JsonNumber("1"), new JsonNumber("1.0"), new JsonNumber("-2e3")],
    b: '1.0 " 2',
    c: { 3: new JsonNumber("4") },
  });
  assert.throws(() => readJson("[1,]"), SyntaxError);
  assert.equal(numberText("-0"), "0");
  assert.equal(numberText("1e999"), null);
  // The one difference from coperceive, which takes a whole number that no float holds.
  const [held, beyond] = [`1${"0".repeat(308)}`, `1${"0".repeat(309)}`];
  assert.equal(numberText(held), held);
  assert.equal(numberText(beyond), null);
});
