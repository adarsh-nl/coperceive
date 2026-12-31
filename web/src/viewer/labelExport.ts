// SPDX-License-Identifier: Apache-2.0
/**
 * Export labels (LabelExportPanel.tsx), the parts without a page: what the server answers,
 * which fields can be sent, what the dialog shows for the server's last check or export, and
 * the sentences for its outcome. The exporter itself is the server's (`coperceive patches export`).
 */
import type { components } from "../api/schema";

type LabelExportFormat = components["schemas"]["LabelExportFormat"];
export type LeftOut = components["schemas"]["LabelExportLeftOut"];
export type LabelExportOutcome = components["schemas"]["LabelExportOutcome"];
export type LabelExportRun = components["schemas"]["LabelExportRun"];
/** `run` is the server's last check or export, which may be one of another patch. */
export type LabelExportView = components["schemas"]["LabelExportView"];

export type ExportFields = { raw: string; out: string; params: Record<string, string> };
export type ExportProblems = { raw?: string; out?: string; params: Record<string, string> };

function ownRun(view: LabelExportView): LabelExportRun | null {
  const run = view.run;
  return run && run.scene_id === view.scene_id && run.patch_id === view.patch_id ? run : null;
}

/** What the fields start with: this patch's last check or export, else what the scene records. */
export function fieldsFor(view: LabelExportView): ExportFields {
  const run = ownRun(view);
  const params = view.params.map(({ name, recorded }) => [name, run?.params[name] ?? recorded ?? ""] as const);
  return { raw: run?.raw ?? "", out: run?.out ?? "", params: Object.fromEntries(params) };
}

/** A path from the top of a disk (POSIX, a Windows drive or share) or from the home folder. */
const FULL_PATH = /^(\/|~|[A-Za-z]:[\\/]|\\\\)/;

function pathProblem(value: string, what: string): string | undefined {
  if (value.trim() === "") return `Give ${what}.`;
  if (!FULL_PATH.test(value)) return "Give the full path, from the top of the disk or from ~ for your home folder.";
  return undefined;
}

/** Why the fields cannot be sent; the server checks them again. */
export function exportProblems(fields: ExportFields): ExportProblems {
  const empty = Object.entries(fields.params).filter(([, value]) => value === "");
  return {
    raw: pathProblem(fields.raw, "the folder of the raw dataset the scene was prepared from"),
    out: pathProblem(fields.out, "a folder that does not exist yet"),
    params: Object.fromEntries(empty.map(([name]) => [name, `Give the ${name} the scene was prepared with.`])),
  };
}

export function canSend(problems: ExportProblems): boolean {
  return !problems.raw && !problems.out && Object.keys(problems.params).length === 0;
}

export type Stage =
  | { kind: "ask" }
  | { kind: "other" | "running" | "refused"; run: LabelExportRun }
  | { kind: "checked" | "written"; run: LabelExportRun; outcome: LabelExportOutcome };

/** What the dialog shows below its fields. A check or a refusal counts only for the fields and
 *  the log it was made for; a finished export stays on screen until the next check. */
export function stageOf(view: LabelExportView, fields: ExportFields, entries: number): Stage {
  const run = ownRun(view);
  if (!run) return view.run?.state === "running" ? { kind: "other", run: view.run } : { kind: "ask" };
  if (run.state === "running") return { kind: "running", run };
  if (run.write && run.state === "done" && run.outcome) return { kind: "written", run, outcome: run.outcome };
  const names = new Set([...Object.keys(run.params), ...Object.keys(fields.params)]);
  const same =
    run.entries === entries &&
    run.raw === fields.raw &&
    run.out === fields.out &&
    [...names].every((name) => run.params[name] === fields.params[name]);
  if (!same) return { kind: "ask" };
  if (run.state === "failed") return { kind: "refused", run };
  return run.outcome ? { kind: "checked", run, outcome: run.outcome } : { kind: "ask" };
}

function counted(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

export function stageTitle(stage: Stage): string {
  switch (stage.kind) {
    case "ask":
      return "";
    case "other":
      return "Another one is running";
    case "running":
      return stage.run.write ? "Writing the labels…" : "Checking…";
    case "refused":
      return "This export was refused";
    case "written":
      return "The labels are written";
    case "checked": {
      const parts = stage.outcome.left_out.length;
      return parts === 0 ? "The check passed" : `The format cannot hold ${counted(parts, "part", "parts")} of this patch`;
    }
  }
}

/** One sentence per line on what was written, or would be: the numbers of the command's output. */
export function outcomeLines(outcome: LabelExportOutcome): string[] {
  const { kept, changed, added, deleted } = outcome;
  const marks = outcome.keyframe_marks_not_written;
  return [
    `${counted(outcome.files, "label file", "label files")}, ${outcome.files_changed} changed.`,
    `${counted(kept, "box", "boxes")} as recorded, ${changed} changed, ${added} added, ${deleted} deleted.`,
    ...(outcome.fields_kept.length > 0
      ? [`Other fields of the changed boxes are as recorded and may not hold any more: ${outcome.fields_kept.join(", ")}.`]
      : []),
    ...(outcome.fields_emptied.length > 0
      ? [`Fields that described a changed box where it was are set to null: ${outcome.fields_emptied.join(", ")}.`]
      : []),
    ...(outcome.holds_ids ? [] : ["This format has no track ids: a box's id is its position in the file."]),
    ...(marks > 0 ? [`${counted(marks, "keyframe mark is", "keyframe marks are")} not in the files: no label format holds them.`] : []),
  ];
}

export function leftOutLine(part: LeftOut, names: ReadonlyMap<string, string>): string {
  return `${names.get(part.agent_id) ?? part.agent_id} at ${part.time_us} µs, ${part.box}: ${part.what}: ${part.reason}`;
}

/** The exporter's reasons name the options of the command; this says which field each one is. */
export function optionNote(problem: string): string | null {
  const said = [
    problem.includes("--raw") ? "--raw is the field Raw dataset folder" : "",
    problem.includes("--param") ? "--param is one of the fields for how the scene was prepared" : "",
  ].filter((part) => part !== "");
  return said.length === 0 ? null : `Here, ${said.join(", and ")}.`;
}

/** What the format holds, a term and its text per row, without the guide's code marks. */
export function formatRows(format: LabelExportFormat): [string, string][] {
  const rows: [string, string][] = [
    ["Label files", format.files],
    ["Whose boxes", format.whose],
    ["Track id", format.track_id],
    ["Class", format.category],
    ["Tilt", format.tilt],
    ["Visibility", format.visibility],
  ];
  return rows.map(([term, text]) => [term, text.replaceAll("`", "")]);
}
