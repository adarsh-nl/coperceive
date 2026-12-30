// SPDX-License-Identifier: Apache-2.0
/**
 * "Accuracy against bytes": the request and the answer of `POST /api/communication-budget`
 * without the DOM. Every number on the screen is text or a picture that
 * `coperceive eval budget` made; nothing here computes, rounds or fills in a value.
 */
import type { RunInfo } from "./predictionTypes";

export type BudgetView = {
  table: { header: string[]; rows: string[][] };
  caption: string;
  /** The runs that a line of the plot joins, one list per line. */
  lines: string[][];
  /** The warnings, the scenes that are left out and the notes, in that order. */
  remarks: string[];
  figure_png: string | null;
  no_figure: string | null;
  files: string[];
  archive_name: string;
  archive: string;
};

/** What the agents of a run sent: "" leaves it to the run's own record, the rest is `--payload`. */
export const SENT_CHOICES = [
  { value: "", label: "As its run.json says" },
  { value: "features", label: "Features (intermediate fusion)" },
  { value: "boxes", label: "Boxes (late fusion)" },
  { value: "raw_points", label: "Raw points (early fusion)" },
  { value: "none", label: "Nothing (one agent alone)" },
] as const;

/** The body of the request, runs in the order of the list; "" is sent as null. `sent` is a Map: a run may be named `constructor`. */
export function budgetRequest(runIds: readonly string[], sent: ReadonlyMap<string, string>, threshold: string) {
  return {
    runs: runIds.map((run_id) => ({ run_id, payload: sent.get(run_id) || null })),
    threshold: threshold === "" ? null : Number(threshold),
  };
}

/** The runs of the scene that were scored: only those have an accuracy. */
export function scoredRuns(runs: readonly RunInfo[]): RunInfo[] {
  return runs.filter((run) => run.evaluated);
}

/** The thresholds that any of the chosen runs was scored at, as choices for the plot. */
export function thresholdChoices(runs: readonly RunInfo[], chosen: readonly string[]): string[] {
  const values = runs.filter((run) => chosen.includes(run.run_id)).flatMap((run) => run.config?.thresholds ?? []);
  return [...new Set(values)].sort((a, b) => a - b).map(String);
}

const isObject = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);
const isTexts = (value: unknown): value is string[] => Array.isArray(value) && value.every((item) => typeof item === "string");
const isTextOrNull = (value: unknown) => value === null || typeof value === "string";

/** Every field the screen reads is there with its type, and every row has a cell per column. */
export function isBudgetView(body: unknown): body is BudgetView {
  if (!isObject(body) || !isObject(body.table)) return false;
  const { header, rows } = body.table;
  return (
    typeof body.caption === "string" &&
    Array.isArray(body.lines) &&
    body.lines.every(isTexts) &&
    isTexts(body.remarks) &&
    isTexts(header) &&
    Array.isArray(rows) &&
    rows.every((row) => isTexts(row) && row.length === header.length) &&
    isTextOrNull(body.figure_png) &&
    isTextOrNull(body.no_figure) &&
    (body.figure_png === null) !== (body.no_figure === null) &&
    isTexts(body.files) &&
    typeof body.archive_name === "string" &&
    typeof body.archive === "string"
  );
}

/** The lines of the plot in words. Without a plot there is no line to name. */
export function joinedRuns(view: BudgetView): string[] {
  return view.figure_png === null ? [] : view.lines.map((line) => `Joined by a line: ${line.join(", ")}.`);
}

/** The refusals are the command's; this adds what is different in the app: where its options are,
 *  and that a run copied from a cluster can be copied again instead of made again. */
export function optionHint(message: string): string | null {
  if (message.includes("transmitted.json is missing")) {
    return "If the run is on a cluster, choose Open predictions for its job again: the app copies transmitted.json with the run, and versions before this one did not.";
  }
  const parts = [
    message.includes("--payload") ? "--payload is the list beside each run" : "",
    message.includes("--threshold") ? "--threshold is the list Accuracy at" : "",
  ].filter(Boolean);
  return parts.length > 0 ? `In this window, ${parts.join(" and ")}.` : null;
}

/** The bytes of a base64 text, as the server sends the archive. */
export function bytesOf(base64: string): Uint8Array<ArrayBuffer> {
  const text = atob(base64);
  const bytes = new Uint8Array(text.length);
  for (let index = 0; index < text.length; index += 1) bytes[index] = text.charCodeAt(index);
  return bytes;
}
