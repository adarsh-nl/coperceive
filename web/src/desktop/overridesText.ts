// SPDX-License-Identifier: Apache-2.0
/**
 * Config overrides as the experiment builder edits them (v0.2,
 * docs/design/v02-a3-experiment-builder.md, part a3f2).
 *
 * A run carries its overrides as one canonical text, `config_overrides=<JSON>`: the list of
 * `{path, value}` sorted by path, sorted keys, no spaces, non-ASCII letters as themselves
 * (`coperceive/models/overrides.py`). This module is the app's one writer of that text;
 * `tests/fixtures/config_overrides/vectors.json`, which the Python tests read too, holds the
 * two to the same bytes. JavaScript has one kind of number and Python two (`1` is not `1.0`:
 * a config's whole number takes only a whole number), so a number is kept as its text from
 * the field to the job, never as a JavaScript number.
 */

/** A number of a JSON text, as written there. */
export class JsonNumber {
  readonly text: string;
  constructor(text: string) {
    this.text = text;
  }
}

export type JsonValue = null | boolean | string | JsonNumber | JsonValue[] | { [key: string]: JsonValue };

/** The kinds of value the form offers. */
export type OverrideKind = "number" | "text" | "boolean" | "null" | "list";

/** One row of the form: the keys of the path, each its own field, and the value as typed. */
export interface OverrideRow {
  path: string[];
  kind: OverrideKind;
  text: string;
}

export const MAX_OVERRIDES = 64;
export const MAX_TEXT = 2048;
export const MAX_DEPTH = 16;

/** The rules `name` and `value` of docs/spec/repro-card-v2.schema.json (a test holds them equal). */
export const NAME_PATTERN = String.raw`^(?![\s~])(?!\.{1,2}$)(?!.*\s$)[^/\\@\x00-\x1f\x7f-\x9f\u2028\u2029]+$(?!\n)`;
export const TEXT_PATTERN = String.raw`^(?!.*(?:^|[^A-Za-z0-9])[/~])(?!.*[0-9]{1,3}(?:\.[0-9]{1,3}){3}:[0-9])[^@\\\x00-\x1f\x7f-\x9f\u2028\u2029]*$(?!\n)`;
const NAME = new RegExp(NAME_PATTERN, "u");
const TEXT = new RegExp(TEXT_PATTERN, "u");
const HALF_CHARACTER = /\p{Surrogate}/u;
const NUMBER = /^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?$/;

// A key no config file can give (a control character), so a marked number is never a value read.
const MARK = "\u0000number";
const TOKEN = /"(?:[^"\\]|\\.)*"|-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?/g;

export function isObject(value: unknown): value is { [key: string]: JsonValue } {
  return typeof value === "object" && value !== null && !Array.isArray(value) && !(value instanceof JsonNumber);
}

/** `JSON.parse` that keeps every number as its text; throws as `JSON.parse` does. */
export function readJson(text: string): JsonValue {
  JSON.parse(text); // It is JSON: from here every number outside a string is a token of its own.
  const marked = text.replace(TOKEN, (token) =>
    token.startsWith('"') ? token : `{${JSON.stringify(MARK)}:"${token}"}`,
  );
  return JSON.parse(marked, (_key, value: unknown) =>
    isObject(value) && MARK in value ? new JsonNumber(String(value[MARK])) : value,
  ) as JsonValue;
}

/**
 * A JSON number as Python writes it back: a whole number as it is, any other as the shortest
 * text of its value, with an exponent below 1e-4 and from 1e16. Null for one no float holds;
 * that includes a whole number beyond about 1.8e308, which coperceive itself would take.
 */
export function numberText(text: string): string | null {
  const value = Number(text);
  if (!Number.isFinite(value)) return null;
  if (/^-?[0-9]+$/.test(text)) return text === "-0" ? "0" : text;
  const sign = value < 0 || Object.is(value, -0) ? "-" : "";
  if (value === 0) return `${sign}0.0`;
  const [mantissa, power] = Math.abs(value).toExponential().split("e");
  const exponent = Number(power);
  if (exponent < -4 || exponent >= 16) {
    return `${sign}${mantissa}e${exponent < 0 ? "-" : "+"}${String(Math.abs(exponent)).padStart(2, "0")}`;
  }
  const digits = mantissa.replace(".", "");
  if (exponent < 0) return `${sign}0.${"0".repeat(-exponent - 1)}${digits}`;
  return `${sign}${digits.slice(0, exponent + 1).padEnd(exponent + 1, "0")}.${digits.slice(exponent + 1) || "0"}`;
}

/** `value` as Python's `json.dumps` writes it; `space` is what follows each `,` and `:`. */
export function jsonText(value: JsonValue, space = ""): string {
  if (value instanceof JsonNumber) return numberText(value.text) ?? value.text;
  if (Array.isArray(value)) return `[${value.map((item) => jsonText(item, space)).join(`,${space}`)}]`;
  if (isObject(value)) {
    const keys = Object.keys(value).sort(compareText);
    return `{${keys.map((key) => `${JSON.stringify(key)}:${space}${jsonText(value[key], space)}`).join(`,${space}`)}}`;
  }
  return JSON.stringify(value);
}

/** Python's order of two texts: by code point, not by UTF-16 unit. */
function compareText(one: string, other: string): number {
  const [a, b] = [Array.from(one), Array.from(other)];
  for (let at = 0; at < Math.min(a.length, b.length); at += 1) {
    if (a[at] !== b[at]) return (a[at].codePointAt(0) ?? 0) - (b[at].codePointAt(0) ?? 0);
  }
  return a.length - b.length;
}

function comparePaths(one: readonly string[], other: readonly string[]): number {
  for (let at = 0; at < Math.min(one.length, other.length); at += 1) {
    if (one[at] !== other[at]) return compareText(one[at], other[at]);
  }
  return one.length - other.length;
}

/** A path as people read it; never read back (a key may hold a dot). */
export const dotted = (path: readonly string[]): string => path.join(".");

function valueProblem(value: JsonValue): string | null {
  if (value instanceof JsonNumber) {
    return numberText(value.text) === null ? `${value.text} is too large for a number.` : null;
  }
  if (Array.isArray(value)) return value.map(valueProblem).find((problem) => problem !== null) ?? null;
  if (typeof value === "string") {
    if (value.includes('"') || HALF_CHARACTER.test(value) || !TEXT.test(value)) {
      return "Text here holds no path, address, double quote, backslash, @ or line break: a job cannot carry it.";
    }
    return null;
  }
  return isObject(value) ? "A list holds numbers, text, true, false, null or lists, not a section of keys." : null;
}

/** The value a row gives, or what is wrong with it as typed. */
function rowValue(row: OverrideRow): { value: JsonValue } | { error: string } {
  const text = row.text.trim();
  if (row.kind === "null") return { value: null };
  if (row.kind === "text") return { value: row.text };
  if (row.kind === "boolean") {
    return text === "true" || text === "false" ? { value: text === "true" } : { error: "Choose true or false." };
  }
  if (row.kind === "number") {
    return NUMBER.test(text)
      ? { value: new JsonNumber(text) }
      : { error: "Write a number with a point, such as 3, 0.5 or 1e-3. For a whole number of the config write no point." };
  }
  try {
    const value = readJson(text);
    if (Array.isArray(value)) return { value };
  } catch {
    // Said below: it is not a list either way.
  }
  return { error: 'Write a list as JSON, such as [0.4, 0.4, 4] or ["a", "b"].' };
}

/** What is wrong with a row, and where: one key of the path, the whole path, or the value. */
export interface RowProblem {
  text: string;
  at: number | "path" | "value";
}

function pathProblem(path: readonly string[]): RowProblem | null {
  if (path.length === 0 || path.length > MAX_DEPTH) return { text: `A path has 1 to ${MAX_DEPTH} keys.`, at: "path" };
  const at = path.findIndex(
    (key) => key.includes('"') || HALF_CHARACTER.test(key) || Array.from(key).length > 255 || !NAME.test(key),
  );
  if (at < 0) return null;
  const text =
    path[at] === ""
      ? `Key ${at + 1} of the path is empty. Write each key of the config in its own field.`
      : `Key ${at + 1} of the path is not a name a job can carry: no /, \\, @, quote or line break, and no space at its start or end.`;
  return { text, at };
}

/** The rows as the run's one text, or a problem per row (null for a row without one). */
export interface ReadOverrides {
  /** The canonical text; the empty text for no rows; null while anything is wrong. */
  text: string | null;
  problems: (RowProblem | null)[];
  /** What is wrong with the rows together. */
  problem: string | null;
}

export function readOverrides(rows: readonly OverrideRow[]): ReadOverrides {
  const values = rows.map(rowValue);
  const problems = rows.map((row, at): RowProblem | null => {
    const value = values[at];
    const text = "error" in value ? value.error : valueProblem(value.value);
    return pathProblem(row.path) ?? (text === null ? null : { text, at: "value" });
  });
  const order = rows.map((_, at) => at).sort((a, b) => comparePaths(rows[a].path, rows[b].path) || a - b);
  order.forEach((at, rank) => {
    const second = rows[at].path;
    const outer = order.slice(0, rank).find((other) => rows[other].path.every((key, depth) => second[depth] === key));
    const first = outer === undefined ? [] : rows[outer].path;
    if (first.length === 0) return;
    const text =
      first.length === second.length
        ? `${dotted(second)} is given twice. Give each value once.`
        : `${dotted(second)} lies inside ${dotted(first)}, which is overridden too. Override values, not the sections that hold them.`;
    problems[at] ??= { text, at: "path" };
  });
  if (rows.length > MAX_OVERRIDES) {
    return { text: null, problems, problem: `${rows.length} overrides are too many; a run takes at most ${MAX_OVERRIDES}.` };
  }
  if (problems.some((problem) => problem !== null)) return { text: null, problems, problem: null };
  if (rows.length === 0) return { text: "", problems, problem: null };
  const text = jsonText(
    order.map((at) => ({ path: rows[at].path, value: (values[at] as { value: JsonValue }).value })),
  );
  const length = Array.from(text).length;
  if (length > MAX_TEXT || !TEXT.test(text)) {
    return {
      text: null,
      problems,
      problem:
        length > MAX_TEXT
          ? `The overrides together have ${length} characters, over the limit of ${MAX_TEXT} (one option value of a job). Override fewer values, or shorter ones.`
          : "A key of a path reads as a path or an address, which a job cannot carry. Leave that override out.",
    };
  }
  return { text, problems, problem: null };
}

/** `coperceive model overrides --json`'s answer as the lines the command line prints. */
export function diffLines(answer: string): string[] {
  const diff = readJson(answer) as unknown as {
    config: string;
    base_sha256: string | null;
    overrides: { path: string[]; base: JsonValue; value: JsonValue }[];
  };
  const digest = diff.base_sha256 ? `, sha256 ${diff.base_sha256}` : "";
  return [
    `config overrides, checked against the checkpoint's own config (${diff.config}${digest}):`,
    ...diff.overrides.map((row) => `  ${dotted(row.path)}: ${jsonText(row.base, " ")} -> ${jsonText(row.value, " ")}`),
    diff.overrides.length === 0
      ? "  none: the run uses the checkpoint's own config"
      : "  checked again when the job loads the model: a value that the config's own parser computes is refused then",
  ];
}
