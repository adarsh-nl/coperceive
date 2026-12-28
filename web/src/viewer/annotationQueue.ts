// SPDX-License-Identifier: Apache-2.0
/**
 * The review queue in Edit boxes: how an entry reads, which one comes next, and the body that
 * marks one as reviewed. Pure: no React, no DOM, no fetch. Records, scores and order are the
 * server's (coperceive/patches/queue.py); nothing here decides what disagrees.
 */
import type { components } from "../api/schema";
import { NOTE_LIMIT, plural } from "./annotationEdit";
import { KIND_WORDS, recordText, type DisagreementRecord } from "./disagreement";

export type PatchQueue = components["schemas"]["PatchQueue"];
export type QueueItem = components["schemas"]["PatchQueueEntry"];
type QueueKey = components["schemas"]["PatchQueueKey"];
export type QueueAsk = { kind: string; unreviewed: boolean };
/** The entry the person was at, and its place in the list then. */
export type QueueCursor = { key: string; at: number };
export type ReviewMark = Omit<components["schemas"]["PatchReviewRequest"], "expected_entries">;
type Name = (agentId: string) => string;

const STALE_WORDS: Record<QueueItem["stale_because"][number], string> = {
  boxes: "a box of it changed",
  thresholds: "it was made under other thresholds",
  record: "a pose, a neighbouring label time, the other agent's boxes next to this sample or the number of identical boxes changed",
};

const keyText = ({ kind, time_us, agent_a, agent_b, boxes }: QueueKey) => JSON.stringify([kind, time_us, agent_a, agent_b, boxes]);

/** What names an entry, as one string: the same after the queue is read again, and of no other
 *  entry of it (the server makes one entry of records that no key tells apart). */
export function itemKey({ record, boxes }: QueueItem): string {
  return keyText({ ...record, boxes });
}

/** Whether the patch's edits removed the entry: nothing is left to mark. */
export const isGone = (item: QueueItem) => item.state === "resolved" || item.state === "replaced";

/** A box key of an entry as `editKeyText` writes the key of a drawn box. */
export function boxKeyText(key: Record<string, string>): string {
  return Object.entries(key)
    .map(([name, value]) => `${name}:${value}`)
    .join();
}

/** One line of the list: place, time, score, kind, agents, object and state. */
export function queueLine(item: QueueItem, at: number, name: Name): string {
  const { record, state, sample_score: score, count } = item;
  const object = record.kind === "timing" ? "" : ` · ${record.category_a}${record.track_id_a === null ? "" : ` ${record.track_id_a}`}`;
  const kind = KIND_WORDS[record.kind];
  const agents = `${name(record.agent_a)}, ${name(record.agent_b)}`;
  const same = count > 1 ? ` (${count} identical)` : "";
  return `${at + 1}. ${record.time_us} µs · score ${score} · ${kind} · ${agents}${object}${same} · ${state}`;
}

/** What an entry says, in the words of the Agent disagreement card. */
export function itemText(item: QueueItem, name: Name): string {
  const record = item.record as DisagreementRecord;
  const text = recordText({ record, box_a: null, box_b: null, pair_gate_m: item.pair_gate_m }, name).text;
  const same = `Found ${item.count} times: boxes here have exactly the same values, so this one entry stands for all of them.`;
  return item.count > 1 ? `${text} ${same}` : text;
}

/** What took the place of an entry, with the numbers of the `items` listed: at most three. */
function replacedText({ replaced_by: names }: QueueItem, items: readonly QueueItem[]): string {
  const shown = names.slice(0, 3).map((key) => {
    const at = items.findIndex((item) => itemKey(item) === keyText(key));
    return `“${KIND_WORDS[key.kind]}” (${at < 0 ? "not in this list" : `entry ${at + 1}`})`;
  });
  const more = names.length > shown.length ? ` and ${names.length - shown.length} more` : "";
  return `Replaced, not resolved: with this patch the agents disagree here in another way: ${shown.join(", ")}${more}.`;
}

/** The state of an entry of the list `items`. */
export function stateText(item: QueueItem, items: readonly QueueItem[]): string {
  const note = item.note === null ? "" : ` Note: “${item.note}”`;
  if (item.state === "resolved") return "Resolved: with this patch this disagreement is gone.";
  if (item.state === "replaced") return replacedText(item, items);
  if (item.state === "reviewed") return `Reviewed (${item.mark}).${note}`;
  if (item.state === "stale") {
    const why = item.stale_because.map((cause) => STALE_WORDS[cause]).join(", and ");
    return `Reviewed before (${item.mark}), but ${why}, so it is back.${note}`;
  }
  return "Not reviewed.";
}

export function progressText({ progress }: Pick<PatchQueue, "progress">): string {
  const { entries, reviewed, stale, resolved, replaced, unused_marks: unused } = progress;
  const back = stale > 0 ? `, ${stale} back after a change` : "";
  const other = replaced > 0 ? `, ${replaced} replaced by another` : "";
  const kept = unused > 0 ? ` ${plural(unused, "mark is", "marks are")} for an entry that is gone.` : "";
  return `${reviewed} of ${entries} reviewed${back}, ${plural(resolved, "entry", "entries")} resolved by this patch${other}.${kept}`;
}

/**
 * The index of the next (1) or previous (-1) entry to review, around the end of the list, or
 * null when no other is left. An entry that left the list made room for the one now at its
 * place, which comes next.
 */
export function nextUnreviewed(items: readonly QueueItem[], cursor: QueueCursor | null, step: 1 | -1): number | null {
  const count = items.length;
  const here = cursor ? items.findIndex((item) => itemKey(item) === cursor.key) : -1;
  let from = step === 1 ? 0 : count - 1;
  if (here >= 0) from = here + step;
  else if (cursor) from = step === 1 ? cursor.at : cursor.at - 1;
  for (let moved = 0; moved < count; moved += 1) {
    const at = (((from + moved * step) % count) + count) % count;
    const state = items[at]?.state;
    if (at !== here && (state === "open" || state === "stale")) return at;
  }
  return null;
}

/** The mark of an entry as it is shown: the server refuses it when the entry is another now. */
export function reviewMark({ record, boxes, boxes_sha256, record_sha256 }: QueueItem, reviewed: boolean, note: string): ReviewMark {
  const { kind, time_us, agent_a, agent_b } = record;
  const said = note.trim() === "" ? {} : { note };
  return { reviewed, kind, time_us, agent_a, agent_b, boxes, boxes_sha256, record_sha256, ...said };
}

/** Why the note cannot go with a mark, or null. */
export function markNoteProblem(note: string): string | null {
  return [...note].length > NOTE_LIMIT ? `The note has at most ${NOTE_LIMIT} characters: shorten it, then mark the entry.` : null;
}
