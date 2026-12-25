// SPDX-License-Identifier: Apache-2.0
/**
 * The warning for two runs scored under different evaluation presets, worded exactly as
 * `coperceive eval compare` prints it (coperceive/evaluation/report.py, preset_warning).
 * tests/fixtures/preset_warning/vectors.json holds both to the same text. It is a warning,
 * never a refusal: the numbers stay on screen, and the warning says what they include.
 */

/** The evaluation preset a result records beside its config: `{id, sha256}`. */
export type PresetRef = { id: string; sha256: string };

export type PresetDifference = "id" | "sha256" | "missing" | "mixed";

const DIFFERENCES: Record<PresetDifference, string> = {
  id: "were scored under different evaluation presets",
  sha256:
    "record the same evaluation preset id with different hashes, so the locked content of the preset differs between them",
  missing: "do not both record an evaluation preset",
  mixed: "were not each scored under one evaluation preset",
};

export function isPresetRef(value: unknown): value is PresetRef {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const record = value as Record<string, unknown>;
  return typeof record.id === "string" && typeof record.sha256 === "string";
}

/** What a run's line in the viewer says: the id, or null when it records no preset. */
export function presetLabel(preset: PresetRef | null | undefined): string | null {
  return preset ? preset.id : null;
}

/** The distinct presets, in order (Python's `dict.fromkeys`). */
function distinct(presets: readonly (PresetRef | null)[]): (PresetRef | null)[] {
  const seen = new Set<string>();
  const out: (PresetRef | null)[] = [];
  for (const preset of presets) {
    const key = preset ? JSON.stringify([preset.id, preset.sha256]) : "null";
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(preset);
  }
  return out;
}

function same(a: PresetRef | null, b: PresetRef | null): boolean {
  return a === null || b === null ? a === b : a.id === b.id && a.sha256 === b.sha256;
}

function presetsText(found: readonly (PresetRef | null)[]): string {
  return found
    .map((item) => (item === null ? "no evaluation preset" : `${item.id} sha256 ${item.sha256.slice(0, 12)}`))
    .join(", ");
}

function hex(code: number, width: number): string {
  return code.toString(16).padStart(width, "0");
}

/**
 * Python's `repr()` of a string, which the warning uses for the two run ids: single quotes
 * unless the text holds a single quote and no double quote; a backslash, the quote, `\t`,
 * `\n`, `\r` escaped; and any other character Python does not print (control, format and
 * separator characters other than the space) as `\xNN`, `\uNNNN` or `\UNNNNNNNN`.
 */
export function pythonRepr(text: string): string {
  const quote = text.includes("'") && !text.includes('"') ? '"' : "'";
  let out = quote;
  for (const char of text) {
    const code = char.codePointAt(0) ?? 0;
    if (char === "\\" || char === quote) out += `\\${char}`;
    else if (char === "\t") out += "\\t";
    else if (char === "\n") out += "\\n";
    else if (char === "\r") out += "\\r";
    else if (char !== " " && /[\p{C}\p{Z}]/u.test(char)) {
      out += code <= 0xff ? `\\x${hex(code, 2)}` : code <= 0xffff ? `\\u${hex(code, 4)}` : `\\U${hex(code, 8)}`;
    } else out += char;
  }
  return out + quote;
}

/**
 * The `warning:` line for run A and run B, or null when they agree: each records one preset
 * over the scenes given and the two are the same id and hash, or neither records any. The
 * viewer passes the one scene on screen, so `mixed` comes up only in `eval compare`, which
 * reads every scene of a run; the function keeps it so that the wording stays one rule.
 */
export function presetWarning(
  aId: string,
  aPresets: readonly (PresetRef | null)[],
  bId: string,
  bPresets: readonly (PresetRef | null)[],
): { difference: PresetDifference; message: string } | null {
  const left = distinct(aPresets);
  const right = distinct(bPresets);
  if (left.length === 1 && right.length === 1 && same(left[0], right[0])) return null;
  let difference: PresetDifference;
  if (left.length !== 1 || right.length !== 1) difference = "mixed";
  else if (left[0] === null || right[0] === null) difference = "missing";
  else difference = left[0].id === right[0].id ? "sha256" : "id";
  const message =
    `warning: runs ${pythonRepr(aId)} and ${pythonRepr(bId)} ${DIFFERENCES[difference]} ` +
    `(${aId}: ${presetsText(left)}; ${bId}: ${presetsText(right)}); the differences ` +
    "below include the effect of that. To compare like with like, run " +
    "`coperceive eval run --preset <id>` again on both runs with one evaluation preset";
  return { difference, message };
}
