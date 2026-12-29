// SPDX-License-Identifier: Apache-2.0
/**
 * An experiment file read for New experiment (v0.2,
 * docs/design/v02-a3-experiment-builder.md, part a3f3): the `experiment` block of a capsule
 * (docs/spec/repro-card-v2.schema.json), alone in a file or inside the capsule.
 *
 * Only `config` fills the form: the overrides, and the sha256 of the config they were written
 * for. Every other value the file states is handed back by name, so that the page can list what
 * it did not take. The file is text from anywhere. One this module does not know in every
 * field (another format version, a field too many or too few, a wrong type) is refused as a
 * whole, as `coperceive experiment plan` refuses it. Nothing here runs or sends anything.
 */
import {
  isObject,
  JsonNumber,
  jsonText,
  MAX_OVERRIDES,
  NAME_PATTERN,
  readJson,
  readOverrides,
  TEXT_PATTERN,
  type JsonValue,
  type OverrideRow,
} from "./overridesText.ts";
import { errorText } from "./errors.ts";

/** coperceive's own limit for an experiment file or a capsule it plans from. */
export const MAX_EXPERIMENT_BYTES = 1024 * 1024;
/** How much of one value the page's list shows. */
const MAX_SHOWN = 300;

export interface FileField {
  name: string;
  value: string;
}

export interface ExperimentFile {
  rows: OverrideRow[];
  /** The sha256 of the config the overrides were written for; null when the file has none. */
  baseSha256: string | null;
  /** Every other value the experiment states: none of them is in the form. */
  left: FileField[];
  capsule: boolean;
}

/** What one field holds: how a wrong value is told, and which values fit. */
interface Kind {
  words: string;
  fits: (value: JsonValue) => boolean;
}
type Fields = { [name: string]: Kind | Fields };

const isKind = (rule: Kind | Fields): rule is Kind => typeof rule.fits === "function";

function text(words: string, pattern: RegExp | string, longest = 255): Kind {
  const rule = typeof pattern === "string" ? new RegExp(pattern, "u") : pattern;
  return {
    words,
    fits: (value) =>
      typeof value === "string" && value !== "" && Array.from(value).length <= longest && rule.test(value),
  };
}

const orNull = (kind: Kind): Kind => ({
  words: `${kind.words} or null`,
  fits: (value) => value === null || kind.fits(value),
});

const whole = (words: string, pattern: RegExp): Kind => ({
  words,
  fits: (value) => value instanceof JsonNumber && pattern.test(value.text),
});

const block = (words: string, fields: Fields): Kind => ({
  words,
  fits: (value) => misfit(value, fields, "") === null,
});

const NAME = text("one name (no path)", NAME_PATTERN);
const LABEL = text("one line of text (no path or address)", TEXT_PATTERN, 2048);
const SHA256 = text("a SHA-256 (64 lower-case hex digits)", /^[a-f0-9]{64}$/);
const COUNT = whole("a whole number", /^(?:0|[1-9][0-9]*)$/);
const REPOSITORY: Fields = {
  forge: text("a forge's short name", /^[a-z][a-z0-9-]{0,31}$/),
  owner: text("a repository's owner", /^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$/),
  name: text("a repository's name", /^[A-Za-z0-9_][A-Za-z0-9_-]{0,99}$/),
  commit: text("a full commit id", /^[a-f0-9]{40}$/),
};
const PACKAGED: Fields = { ...REPOSITORY, package: text("a Python package's name", /^[A-Za-z_][A-Za-z0-9_]{0,99}$/) };

/** The rows; each value is read by the form's own rules afterwards. */
const OVERRIDES: Kind = {
  words: "a list of overrides, each with a path (a list of keys) and a value",
  fits: (value) =>
    Array.isArray(value) &&
    value.every(
      (row) =>
        isObject(row) &&
        Object.keys(row).sort().join() === "path,value" &&
        Array.isArray(row.path) &&
        row.path.every((key) => typeof key === "string"),
    ),
};

/** The experiment block, field by field; a test holds it to the format's schema. */
export const EXPERIMENT_FIELDS: Fields = {
  dataset: { id: orNull(NAME), version: orNull(LABEL), manifest_sha256: orNull(SHA256), adapter: orNull(NAME) },
  split: {
    name: orNull(NAME),
    scene_count: orNull(COUNT),
    scene_ids: orNull({
      words: "a list of scene names",
      fits: (value) => Array.isArray(value) && value.every(NAME.fits),
    }),
    scene_ids_sha256: orNull(SHA256),
    listing_sha256: orNull(SHA256),
  },
  model: {
    plugin: NAME,
    plugin_version: orNull(LABEL),
    key: NAME,
    manifest_sha256: orNull(SHA256),
    code: orNull({
      words: "a repository (forge, owner, name, commit)",
      fits: (value) => misfit(value, isObject(value) && "package" in value ? PACKAGED : REPOSITORY, "") === null,
    }),
  },
  checkpoint: {
    file_name: orNull(NAME),
    sha256: orNull(SHA256),
    md5: orNull(text("an MD5 (32 lower-case hex digits)", /^[a-f0-9]{32}$/)),
    size_bytes: orNull(COUNT),
  },
  config: {
    base_sha256: orNull(SHA256),
    overrides: OVERRIDES,
  },
  eval: {
    preset: orNull(block("a preset (its id and its SHA-256)", { id: NAME, sha256: SHA256 })),
    protocol: orNull({ words: "default, legacy", fits: (value) => value === "default" || value === "legacy" }),
    config_sha256: orNull(SHA256),
  },
  fault: orNull({ words: "a fault spec's block", fits: isObject }),
  seeds: { fault: orNull(whole("a whole number", /^-?[0-9]+$/)), model: orNull(LABEL) },
};
const ID = text("an experiment id (exp- and 12 hex digits)", /^exp-[a-f0-9]{12}$/);

/** The blocks of a capsule (repro card version 2); the same test holds them to the schema. */
export const CAPSULE_BLOCKS = [
  "schema", "schema_version", "id", "created_utc", "coperceive", "dataset", "split", "pipeline",
  "checkpoint", "code", "environment", "resources", "paths", "metrics", "predictions_sha256",
  "pipeline_report", "perturbation", "unknown", "experiment", "run", "job", "results",
];

/** A value of the file as one line of the page, cut when it is long. */
function shown(value: JsonValue): string {
  const line = typeof value === "string" ? value : jsonText(value, " ");
  return line.length > MAX_SHOWN ? `${line.slice(0, MAX_SHOWN)}… (${line.length} characters)` : line;
}

const UNKNOWN =
  "which this app does not know. The file is from a newer coperceive, or it is no experiment. " +
  "Update the app, or plan the file on the cluster with coperceive experiment plan.";

/** What of `value` does not fit `rule`, in words; null when all of it does. */
function misfit(value: JsonValue, rule: Kind | Fields, at: string): string | null {
  if (isKind(rule)) return rule.fits(value) ? null : `Its field ${at} is not ${rule.words}.`;
  if (!isObject(value)) return at === "" ? "It holds no experiment." : `Its field ${at} is not a block of fields.`;
  const inside = (name: string) => (at === "" ? name : `${at}.${name}`);
  const missing = Object.keys(rule).find((name) => !Object.hasOwn(value, name));
  if (missing !== undefined) {
    return `It has no field ${inside(missing)}, which every experiment has. Choose an experiment.json or a run's capsule.`;
  }
  const extra = Object.keys(value).find((name) => !Object.hasOwn(rule, name));
  if (extra !== undefined) return `It has the field ${shown(inside(extra))}, ${UNKNOWN}`;
  for (const name of Object.keys(rule)) {
    const problem = misfit(value[name], rule[name], inside(name));
    if (problem !== null) return problem;
  }
  return null;
}

/** The values `value` states, by name, without the two that fill the form. */
function stated(value: JsonValue, rule: Kind | Fields, at: string): FileField[] {
  if (!isKind(rule) && isObject(value)) {
    return Object.keys(rule).flatMap((name) => stated(value[name], rule[name], at === "" ? name : `${at}.${name}`));
  }
  return value === null || at.startsWith("config.") ? [] : [{ name: at, value: shown(value) }];
}

/** One override as the row a user would type for it. */
function rowOf(path: string[], value: JsonValue): OverrideRow {
  if (value === null) return { path, kind: "null", text: "" };
  if (typeof value === "boolean") return { path, kind: "boolean", text: String(value) };
  if (typeof value === "string") return { path, kind: "text", text: value };
  if (value instanceof JsonNumber) return { path, kind: "number", text: value.text };
  return { path, kind: "list", text: jsonText(value, " ") };
}

/** The experiment a file's text holds, or why the app does not read it. */
export function readExperimentFile(source: string): ExperimentFile | { error: string } {
  // The form keeps numbers as text under a marker key with this character (overridesText.ts),
  // so a file never gives one.
  if (source.includes("\\u0000")) return { error: "It holds a NUL character, which no experiment has." };
  let read: JsonValue;
  try {
    read = readJson(source);
  } catch {
    return { error: "It is not a JSON file. Choose an experiment.json or a run's capsule." };
  }
  const capsule = isObject(read) && Object.hasOwn(read, "schema");
  if (isObject(read) && capsule) {
    const version = read.schema_version;
    if (read.schema !== "coperceive-repro-card") {
      return { error: `Its schema is ${shown(read.schema)}, not coperceive-repro-card: it is no capsule and no experiment.` };
    }
    if (!(version instanceof JsonNumber) || version.text !== "2") {
      const found = version === undefined ? "no version" : `version ${jsonText(version)}`;
      return { error: `It is a repro card with ${found}; this app reads version 2, a run's capsule, which holds the experiment.` };
    }
    const extra = Object.keys(read).find((name) => !CAPSULE_BLOCKS.includes(name));
    if (extra !== undefined) return { error: `It has the field ${shown(extra)}, ${UNKNOWN}` };
    read = read.experiment ?? null;
  }
  if (isObject(read) && Object.hasOwn(read, "train")) {
    return {
      error:
        "It trains a model (it has a train block), and this page plans evaluations. Plan it on the cluster with coperceive experiment train.",
    };
  }
  const fields = isObject(read) && Object.hasOwn(read, "id") ? { id: ID, ...EXPERIMENT_FIELDS } : EXPERIMENT_FIELDS;
  const problem = misfit(read, fields, "");
  if (problem !== null) return { error: problem };
  const { config } = read as unknown as {
    config: { base_sha256: string | null; overrides: { path: string[]; value: JsonValue }[] };
  };
  // Before the rows are compared with each other: a file of 1 MiB can hold tens of thousands.
  if (config.overrides.length > MAX_OVERRIDES) {
    const given = `${config.overrides.length} overrides are too many; a run takes at most ${MAX_OVERRIDES}.`;
    return { error: `Its config overrides are not ones a job can carry. ${given}` };
  }
  const rows = config.overrides.map(({ path, value }) => rowOf(path, value));
  const checked = readOverrides(rows);
  if (checked.text === null) {
    const at = checked.problems.findIndex((item) => item !== null);
    const why = at < 0 ? checked.problem : `Override ${at + 1}: ${checked.problems[at]?.text}`;
    return { error: `Its config overrides are not ones a job can carry. ${why}` };
  }
  return { rows, baseSha256: config.base_sha256, left: stated(read, fields, ""), capsule };
}

/** Reads a file the user chose on this computer, within coperceive's own size limit. */
export async function openExperimentFile(
  file: Pick<File, "size" | "arrayBuffer">,
): Promise<ExperimentFile | { error: string }> {
  if (file.size > MAX_EXPERIMENT_BYTES) {
    return { error: "It is larger than 1 MiB, more than coperceive reads as an experiment or a capsule." };
  }
  let bytes: ArrayBuffer;
  try {
    bytes = await file.arrayBuffer();
  } catch (e) {
    return { error: `It could not be read (${errorText(e)}). Choose it again.` };
  }
  let source: string;
  try {
    // As coperceive reads it: strict UTF-8, and a byte order mark is not skipped.
    source = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
  } catch {
    return { error: "It is not a text file in UTF-8. Choose an experiment.json or a run's capsule." };
  }
  try {
    return readExperimentFile(source);
  } catch {
    return { error: "Its values are nested too deeply to read. Choose an experiment.json or a run's capsule." };
  }
}
