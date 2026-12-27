// SPDX-License-Identifier: Apache-2.0
/**
 * Suggestions of Edit boxes: the question a person asks about a run's predictions, and the
 * wording of the answer. Pure: no React, no DOM, no fetch.
 *
 * Which boxes are offered, where each one is and why another is not offered is always the
 * server's answer (coperceive/patches/suggest.py): nothing here computes a box or an overlap.
 */
import type { components } from "../api/schema";
import { fieldText, parseNumber, plural } from "./annotationEdit";
import type { RunInfo } from "./predictionTypes";

export type Suggestions = components["schemas"]["PatchSuggestions"];
export type Suggestion = Suggestions["suggestions"][number];
export type Accepted = components["schemas"]["PatchAcceptedRow"];
/** What the suggestions are asked for with, as the routes name it; null: not limited, or the default. */
export type SuggestAsk = {
  run_id: string;
  agent_id: string;
  source: string;
  time_us: number;
  for_agent: string;
  min_score: number | null;
  category: string | null;
  overlap: number | null;
};
/** The fields of the form, as text. Empty `score`, `category` and `overlap` ask for no limit. */
export type SuggestFields = {
  run: string;
  agent: string;
  source: string;
  target: string;
  score: string;
  category: string;
  overlap: string;
};
export type SuggestErrors = Partial<Record<"score" | "overlap", string>>;

/**
 * The form's values with every choice that is still possible kept, and the first one taken
 * where it is not: another run can have other sources and classes. The run to start from is
 * `shownRun`, the one chosen in the Predictions card, whose boxes the 3D view can show; an
 * evaluated run's first output is the one to start from, because it is known to hold boxes.
 */
export function fitFields(kept: SuggestFields, runs: readonly RunInfo[], agents: readonly string[], shownRun = ""): SuggestFields {
  const find = (id: string) => runs.find((item) => item.run_id === id);
  const run = find(kept.run) ?? find(shownRun) ?? runs[0];
  const sources = Object.keys(run?.run.sources ?? {});
  const output = run?.outputs.find((item) => agents.includes(item.agent_id) && sources.includes(item.source));
  const agent = agents.includes(kept.agent) ? kept.agent : (output?.agent_id ?? agents[0] ?? "");
  return {
    ...kept,
    run: run?.run_id ?? "",
    agent,
    source: sources.includes(kept.source) ? kept.source : (output?.source ?? sources[0] ?? ""),
    target: agents.includes(kept.target) ? kept.target : agent,
    category: run?.run.categories.includes(kept.category) ? kept.category : "",
  };
}

/** How to look at the boxes of `run` before adding them: the 3D view draws the boxes of an
 *  evaluated run while it is chosen in the Predictions card (`shownRun`: its Run field). */
export function lookHint(run: RunInfo, shownRun: string): string {
  if (!run.evaluated) {
    return "This run is not evaluated, so the 3D view cannot draw its boxes before you add them. Add a box, look at it in the 3D view, and use Undo if it is wrong.";
  }
  const where = "The 3D view draws the boxes of this run that the Predictions card lets through (by source, status and score)";
  return run.run_id === shownRun
    ? `${where}: look at each box there before you add it.`
    : `To see the boxes of this run before you add them, choose it as Run in the Predictions card. ${where}.`;
}

/** The question the fields ask at this sample, or what is wrong with a field. */
export function askOf(fields: SuggestFields, timeUs: number): { errors: SuggestErrors; ask: SuggestAsk | null } {
  const errors: SuggestErrors = {};
  const score = fields.score.trim() === "" ? null : parseNumber(fields.score);
  if (score === null && fields.score.trim() !== "") errors.score = "Give a number, or leave it empty to see every score.";
  const overlap = fields.overlap.trim() === "" ? null : parseNumber(fields.overlap);
  if (fields.overlap.trim() !== "" && (overlap === null || overlap <= 0 || overlap > 1)) {
    errors.overlap = "Give a number above 0 and at most 1, or leave it empty.";
  }
  if (Object.keys(errors).length > 0) return { errors, ask: null };
  const ask: SuggestAsk = {
    run_id: fields.run,
    agent_id: fields.agent,
    source: fields.source,
    time_us: timeUs,
    for_agent: fields.target,
    min_score: score,
    category: fields.category || null,
    overlap,
  };
  return { errors, ask };
}

const short = (value: number) => String(Number(value.toPrecision(4)));

/** One predicted box in words: its row, class, score, place and size in the world frame, what it
 *  overlaps, and which label another agent has there. */
export function suggestionText(item: Suggestion): string {
  const [x, y, z] = item.center ?? [];
  const [length, width, height] = item.size_lwh ?? [];
  const parts = [`Row ${item.row}: ${item.category}, score ${short(item.score)}`];
  if (x !== undefined && y !== undefined && z !== undefined) {
    parts.push(`at ${fieldText(x, 1)}, ${fieldText(y, 1)}, ${fieldText(z, 1)} m`);
  }
  if (length !== undefined && width !== undefined && height !== undefined) {
    parts.push(`${fieldText(length, 1)} × ${fieldText(width, 1)} × ${fieldText(height, 1)} m`);
  }
  if (item.yaw_deg !== null) parts.push(`yaw ${fieldText(item.yaw_deg, 1)}°`);
  if (!item.scene_class) parts.push("no box of the prepared scene has this class");
  if (item.reason === null && item.near !== null && item.overlap_iou !== null) {
    parts.push(`overlaps ${item.near} (BEV IoU ${fieldText(item.overlap_iou, 2)})`);
  }
  if (item.reason === null && item.other_agent !== null) parts.push(item.other_agent);
  if (item.overlaps_row !== null && item.overlaps_row_iou !== null) {
    parts.push(`overlaps the suggestion of row ${item.overlaps_row} (BEV IoU ${fieldText(item.overlaps_row_iou, 2)}): add only one of them`);
  }
  return parts.join(" · ");
}

export function suggestTitle(plan: Suggestions, names: ReadonlyMap<string, string>): string {
  const name = (id: string) => names.get(id) ?? id;
  return `Boxes of run ${plan.run_id} for ${name(plan.for_agent)} at ${plan.time_us} µs`;
}

/** What was found and what will change, in one paragraph. */
export function suggestSummary(plan: Suggestions, names: ReadonlyMap<string, string>, chosen: number): string {
  const output = `${names.get(plan.agent_id) ?? plan.agent_id}, ${plan.source}`;
  const all = plan.suggestions.length;
  if (all === 0) {
    return `The run has no box of this output (${output}) at this sample. Choose another output or go to another sample.`;
  }
  const offered = plan.suggestions.filter((item) => item.reason === null).length;
  const others = all === offered ? "" : `, ${all - offered} not, each with the reason`;
  const adds = chosen === 0 ? "None is chosen." : `Adds ${plural(chosen, "box", "boxes")} in one step of undo.`;
  const limit = `A box counts as labelled already from BEV IoU ${short(plan.overlap)}.`;
  return `${plural(all, "box", "boxes")} of this output (${output}): ${offered} can be added${others}. ${limit} ${adds} Nothing is written yet.`;
}

/** What "Choose all" ticks: the offered boxes without those that overlap a better one of the
 *  list, so that one object does not get two boxes. Those are left to the person. */
export function bulkRows(plan: Suggestions): number[] {
  return plan.suggestions.filter((item) => item.reason === null && item.overlaps_row === null).map((item) => item.row);
}

/** The ticked rows in the order of the list, each with its track id, or none when left empty. */
export function acceptedRows(plan: Suggestions, chosen: ReadonlyMap<number, string>): Accepted[] {
  return plan.suggestions
    .filter((item) => item.reason === null && chosen.has(item.row))
    .map((item) => {
      const track = (chosen.get(item.row) ?? "").trim();
      return { row: item.row, track_id: track === "" ? null : track };
    });
}
