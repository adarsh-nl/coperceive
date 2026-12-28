// SPDX-License-Identifier: Apache-2.0
/**
 * Edit boxes (annotation patches in the viewer): the edit state and wording. Pure: no
 * React, no DOM, no fetch.
 *
 * Every change is one entry of a patch file beside the scenes, appended by the app's
 * server (docs/guides/annotation-patches.md). This module only builds the bodies of those
 * requests from the fields the panel shows and turns the server's history into lines.
 * Centre and rotation are always sent in the world frame, the frame the viewer draws every
 * box in, so the numbers in the fields are the numbers on screen. Lengths are metres, yaw
 * is degrees counter-clockwise about world +Z, and a rotation is
 * `R = Rz(yaw) · Ry(pitch) · Rx(roll)` as everywhere in Coperceive.
 */
import type { components } from "../api/schema";
import { followPick, type PickRecord } from "./inspect";
import type { FrameBox, FrameDocument, Pose } from "./types";

export type PatchHistory = components["schemas"]["PatchHistory"];
export type PatchList = components["schemas"]["PatchList"];
export type PatchListEntry = components["schemas"]["PatchListEntry"];
/** One edit to append, without `expected_entries` (the caller adds the count it read). */
export type PatchEdit = Omit<components["schemas"]["PatchEditRequest"], "expected_entries">;
/** How an edit names its box. The viewer uses the row digest, or the add that made it. */
export type EditKey = { row: string } | { added_by: string };

/** The limits of the patch checker (coperceive/patches/format.py) that a field can show. */
export const TEXT_LIMIT = 200;
export const NOTE_LIMIT = 500;
const PATCH_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const DIGEST = /^[0-9a-f]{64}$/;
const NUMBER = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;

/** The key an edit of this box carries: the add that created it, else its row digest. */
export function editKeyOf(box: FrameBox): EditKey | null {
  if (typeof box.added_by === "string" && box.added_by) return { added_by: box.added_by };
  if (typeof box.row_digest === "string" && DIGEST.test(box.row_digest)) return { row: box.row_digest };
  return null;
}

/** The edit key as one string, to compare and keep: "row:<digest>" or "added_by:<id>". */
export function editKeyText(box: FrameBox): string | null {
  const key = editKeyOf(box);
  if (!key) return null;
  return "row" in key ? `row:${key.row}` : `added_by:${key.added_by}`;
}

/**
 * The index of the selected box in this frame. `key` is the edit key the card chose the box
 * by (its list, or a box just added): it names exactly one box, even among boxes of one
 * agent that share a track id. Without it (a click in the 3D view, or another sample) the
 * box follows the pick as the 3D view does.
 */
export function selectedIndex(frame: FrameDocument, pick: PickRecord, key: string | null): number | null {
  if (key !== null) {
    const index = frame.boxes.findIndex((box) => editKeyText(box) === key);
    if (index >= 0) return index;
  }
  return followPick(frame, pick)?.index ?? null;
}

/**
 * The text of a box in the card's list: class, track id, agent, centre and key, so that two
 * boxes of one agent that share a class and a track id (or have none) still read apart.
 */
export function boxLabel(box: FrameBox, names: ReadonlyMap<string, string>): string {
  const what = typeof box.category === "string" && box.category ? box.category : "box";
  const track = box.track_id ? ` ${box.track_id}` : " (no track id)";
  const [x, y] = box.center ?? [];
  const center = typeof x === "number" && typeof y === "number" ? ` · at ${fieldText(x, 1)}, ${fieldText(y, 1)} m` : "";
  const key = editKeyOf(box);
  const named = !key ? "" : "row" in key ? ` · row ${key.row.slice(0, 8)}` : ` · added by ${key.added_by}`;
  return `${what}${track} · ${names.get(box.agent_id) ?? box.agent_id}${center}${named}`;
}

/** True when another box of the frame has the same row: then no key can name either. */
export function identicalRow(frame: FrameDocument, box: FrameBox): boolean {
  if (!box.row_digest || box.added_by) return false;
  return frame.boxes.filter((other) => other.row_digest === box.row_digest && !other.added_by).length > 1;
}

/** Why the patch format refuses this patch id, or null. The server checks the rest. */
export function patchIdProblem(value: string): string | null {
  return PATCH_ID.test(value)
    ? null
    : "A patch id is 1 to 64 letters, digits, '.', '_' or '-', starting with a letter or digit.";
}

type Rpy = { roll: number; pitch: number; yaw: number };

/** Roll, pitch and yaw in radians of a unit quaternion, for `R = Rz(yaw) · Ry(pitch) · Rx(roll)`. */
export function rpyOf(q: Pick<Pose, "qw" | "qx" | "qy" | "qz">): Rpy {
  const { qw, qx, qy, qz } = q;
  const sinPitch = Math.max(-1, Math.min(1, 2 * (qw * qy - qz * qx)));
  return {
    roll: Math.atan2(2 * (qw * qx + qy * qz), 1 - 2 * (qx * qx + qy * qy)),
    pitch: Math.asin(sinPitch),
    yaw: Math.atan2(2 * (qw * qz + qx * qy), 1 - 2 * (qy * qy + qz * qz)),
  };
}

/** The unit quaternion `[qw, qx, qy, qz]` of `Rz(yaw) · Ry(pitch) · Rx(roll)`, radians. */
export function quaternionOf({ roll, pitch, yaw }: Rpy): [number, number, number, number] {
  const [cr, sr] = [Math.cos(roll / 2), Math.sin(roll / 2)];
  const [cp, sp] = [Math.cos(pitch / 2), Math.sin(pitch / 2)];
  const [cy, sy] = [Math.cos(yaw / 2), Math.sin(yaw / 2)];
  const q: [number, number, number, number] = [
    cr * cp * cy + sr * sp * sy,
    sr * cp * cy - cr * sp * sy,
    cr * sp * cy + sr * cp * sy,
    cr * cp * sy - sr * sp * cy,
  ];
  const norm = Math.hypot(...q);
  return [q[0] / norm, q[1] / norm, q[2] / norm, q[3] / norm];
}

/** Degrees wrapped into (-180, 180]. */
export function wrapDegrees(value: number): number {
  const wrapped = ((((value + 180) % 360) + 360) % 360) - 180;
  return wrapped === -180 ? 180 : wrapped;
}

/** A field's text for a number: fixed decimals, and never "-0.000". */
export function fieldText(value: number, digits: number): string {
  const text = value.toFixed(digits);
  return Number(text) === 0 ? (0).toFixed(digits) : text;
}

/** A finite number typed into a field, or null. Only decimal notation (no "0x", no "Infinity"). */
export function parseNumber(text: string): number | null {
  const trimmed = text.trim();
  if (!NUMBER.test(trimmed)) return null;
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : null;
}

export type BoxFields = {
  cx: string;
  cy: string;
  cz: string;
  length: string;
  width: string;
  height: string;
  yaw: string;
  category: string;
};
export type FieldErrors = Partial<Record<keyof BoxFields | "agent" | "track" | "note", string>>;

const CENTRE = ["cx", "cy", "cz"] as const;
const SIZE = ["length", "width", "height"] as const;
const METRES = "Give a number, in metres.";
const ABOVE_ZERO = "Give a number above 0, in metres: a box has a positive size.";
const DEGREES = "Give a number of degrees.";

/** The fields of a drawn box: world centre and size in metres (3 decimals), world yaw in degrees (2 decimals). */
export function fieldsOf(box: FrameBox): BoxFields | null {
  const center = box.center;
  const size = box.size_lwh;
  const pose = box.pose;
  if (!center || center.length !== 3 || !size || size.length !== 3 || !pose) return null;
  const [cx, cy, cz] = center as [number, number, number];
  const [length, width, height] = size as [number, number, number];
  return {
    cx: fieldText(cx, 3),
    cy: fieldText(cy, 3),
    cz: fieldText(cz, 3),
    length: fieldText(length, 3),
    width: fieldText(width, 3),
    height: fieldText(height, 3),
    yaw: fieldText((rpyOf(pose).yaw * 180) / Math.PI, 2),
    category: typeof box.category === "string" ? box.category : "",
  };
}

/**
 * The checker's text rule: a required text is not empty, and no text is longer than the
 * limit, counted in characters (code points, as the checker counts), not UTF-16 units.
 */
function textProblem(value: string, what: string, limit: number, required: boolean): string | null {
  if (value === "") return required ? `Give ${what}.` : null;
  return [...value].length > limit ? `${what.charAt(0).toUpperCase()}${what.slice(1)} has at most ${limit} characters.` : null;
}

export function withNote(edit: PatchEdit, note: string): PatchEdit {
  return note.trim() === "" ? edit : { ...edit, note };
}

/**
 * The edits that turn the box into what the fields say, in this order: centre, size, yaw,
 * class. A group whose fields still hold the text they were filled with is not sent; in a
 * changed group the untouched numbers keep the box's exact values. Each edit is one entry
 * of the patch and one step of undo.
 */
export function editsFor(
  box: FrameBox,
  timeUs: number,
  initial: BoxFields,
  fields: BoxFields,
  note: string,
): { errors: FieldErrors; edits: PatchEdit[] } {
  const errors: FieldErrors = {};
  const key = editKeyOf(box);
  const pose = box.pose;
  if (!key || !pose || !box.center || !box.size_lwh) return { errors, edits: [] };
  const base = { agent_id: box.agent_id, time_us: timeUs, box: key };
  const edits: PatchEdit[] = [];
  const noteProblem = textProblem(note, "a note", NOTE_LIMIT, false);
  if (noteProblem) errors.note = noteProblem;

  const numbers = (names: readonly (keyof BoxFields)[], exact: readonly number[], positive: boolean) => {
    if (names.every((name) => fields[name] === initial[name])) return null;
    const values = names.map((name, index) => {
      if (fields[name] === initial[name]) return exact[index] ?? 0;
      const value = parseNumber(fields[name]);
      if (value === null || (positive && value <= 0)) {
        errors[name] = positive ? ABOVE_ZERO : METRES;
        return 0;
      }
      return value;
    });
    return values;
  };
  const center = numbers(CENTRE, box.center, false);
  if (center) edits.push({ ...base, op: "set_center", frame: "world", center });
  const size = numbers(SIZE, box.size_lwh, true);
  if (size) edits.push({ ...base, op: "set_size", size_lwh: size });
  if (fields.yaw !== initial.yaw) {
    const yaw = parseNumber(fields.yaw);
    if (yaw === null) {
      errors.yaw = DEGREES;
    } else {
      const rpy = rpyOf(pose);
      const rotation = quaternionOf({ ...rpy, yaw: (wrapDegrees(yaw) * Math.PI) / 180 });
      edits.push({ ...base, op: "set_rotation", frame: "world", rotation });
    }
  }
  if (fields.category !== initial.category) {
    const problem = textProblem(fields.category, "a class", TEXT_LIMIT, true);
    if (problem) errors.category = problem;
    else edits.push({ ...base, op: "set_class", category: fields.category });
  }
  if (Object.keys(errors).length > 0) return { errors, edits: [] };
  return { errors, edits: edits.map((edit) => withNote(edit, note)) };
}

/** The deletion of the box. */
export function deleteEdit(box: FrameBox, timeUs: number, note: string): PatchEdit | null {
  const key = editKeyOf(box);
  return key ? withNote({ op: "delete", agent_id: box.agent_id, time_us: timeUs, box: key }, note) : null;
}

export type AddFields = BoxFields & { agent: string; track: string };

/**
 * The form of a new box at this sample: a copy of the selected box to move (without its
 * track id, which a new box may not share), or, with none selected, the agent's own place
 * and heading with the size left for you to give.
 */
export function addFieldsFor(frame: FrameDocument, selected: FrameBox | null, agentId: string): AddFields {
  const copied = selected ? fieldsOf(selected) : null;
  if (selected && copied) return { ...copied, agent: selected.agent_id, track: "" };
  const pose = frame.agents.find((agent) => agent.agent_id === agentId)?.pose ?? null;
  return {
    agent: agentId,
    track: "",
    category: "",
    cx: pose ? fieldText(pose.tx, 3) : "",
    cy: pose ? fieldText(pose.ty, 3) : "",
    cz: pose ? fieldText(pose.tz, 3) : "",
    length: "",
    width: "",
    height: "",
    yaw: pose ? fieldText((rpyOf(pose).yaw * 180) / Math.PI, 2) : "",
  };
}

/** The `add` edit of the form: stored in the world frame, without a visibility value. */
export function addEdit(fields: AddFields, timeUs: number, note: string): { errors: FieldErrors; edit: PatchEdit | null } {
  const errors: FieldErrors = {};
  if (!fields.agent) errors.agent = "Choose the agent whose box this is.";
  const category = textProblem(fields.category, "a class", TEXT_LIMIT, true);
  if (category) errors.category = category;
  const track = textProblem(fields.track, "a track id", TEXT_LIMIT, false);
  if (track) errors.track = track;
  const noteProblem = textProblem(note, "a note", NOTE_LIMIT, false);
  if (noteProblem) errors.note = noteProblem;
  const read = (name: keyof BoxFields, positive: boolean): number => {
    const value = parseNumber(fields[name]);
    if (value === null || (positive && value <= 0)) {
      errors[name] = positive ? ABOVE_ZERO : METRES;
      return 0;
    }
    return value;
  };
  const center = CENTRE.map((name) => read(name, false));
  const size = SIZE.map((name) => read(name, true));
  const yaw = parseNumber(fields.yaw);
  if (yaw === null) errors.yaw = DEGREES;
  if (Object.keys(errors).length > 0 || yaw === null) return { errors, edit: null };
  const edit: PatchEdit = {
    op: "add",
    agent_id: fields.agent,
    time_us: timeUs,
    frame: "world",
    track_id: fields.track.trim() === "" ? null : fields.track,
    category: fields.category,
    center,
    rotation: quaternionOf({ roll: 0, pitch: 0, yaw: (wrapDegrees(yaw) * Math.PI) / 180 }),
    size_lwh: size,
  };
  return { errors, edit: withNote(edit, note) };
}

/** The id of the entry the server appended last (the answer's last history row). */
export function lastEntryId(history: PatchHistory): string | null {
  const entry = history.history[history.history.length - 1]?.entry;
  return typeof entry?.id === "string" ? entry.id : null;
}

const OP_WORDS: Record<string, string> = {
  set_center: "moved",
  set_rotation: "turned",
  set_size: "resized",
  set_class: "changed the class of",
  add: "added",
  delete: "deleted",
};

function numbersText(value: unknown, digits: number): string | null {
  if (!Array.isArray(value) || !value.every((item) => typeof item === "number")) return null;
  return (value as number[]).map((item) => fieldText(item, digits)).join(", ");
}

function keyText(box: unknown): string {
  const key = (box ?? {}) as Record<string, unknown>;
  if (typeof key.track_id === "string") return `the box with track id ${key.track_id}`;
  if (typeof key.row === "string") return `the box of row ${key.row.slice(0, 8)}`;
  if (typeof key.added_by === "string") return `the box added by ${key.added_by}`;
  return "a box";
}

function changeText(entry: Record<string, unknown>): string {
  const frame = entry.frame === "body" ? ", body frame" : "";
  switch (entry.op) {
    case "set_center": {
      const value = numbersText(entry.center, 3);
      return value ? ` to (${value}) m${frame}` : "";
    }
    case "set_size": {
      const value = numbersText(entry.size_lwh, 3);
      return value ? ` to ${value.split(", ").join(" × ")} m` : "";
    }
    case "set_rotation": {
      const q = entry.rotation;
      if (!Array.isArray(q) || q.length !== 4 || !q.every((item) => typeof item === "number")) return "";
      const [qw, qx, qy, qz] = q as number[];
      const yaw = (rpyOf({ qw: qw ?? 1, qx: qx ?? 0, qy: qy ?? 0, qz: qz ?? 0 }).yaw * 180) / Math.PI;
      return ` to yaw ${fieldText(yaw, 2)}°${frame}`;
    }
    case "set_class":
      return typeof entry.category === "string" ? ` to ${entry.category}` : "";
    default:
      return "";
  }
}

export type HistoryLine = {
  id: string;
  /** "Edit e1: moved the box of row 1a2b3c4d to (6.500, -1.800, 0.750) m", or "Undo u4 of e3". */
  text: string;
  /** "applied" or "undone" for an edit, written out (never a colour alone); "" for an undo or a redo. */
  state: "applied" | "undone" | "";
  agentId: string | null;
  timeUs: number | null;
  note: string | null;
  /** For a step of several edits: every agent it touches, and its last sample. */
  step?: { agentIds: string[]; untilUs: number };
};

type Row = PatchHistory["history"][number];

/** The rows of the edits that are undone together with edit `id` (one row: a step of one). */
function stepRows(history: PatchHistory, id: string | null): Row[] {
  return history.history.filter((row) => row.entry.entry === "edit" && (row.entry.id === id || row.entry.group === id));
}

/** "e5", or "e5 to e7" for a step of several edits. */
function stepName(rows: Row[], id: string | null): string {
  const last = rows[rows.length - 1]?.entry.id;
  return rows.length > 1 && typeof last === "string" ? `${id} to ${last}` : (id ?? "?");
}

/** The run that predicted an added box, when the edit records one: " from run det-v1". */
function runText(entry: Record<string, unknown> | undefined): string {
  const made = entry?.prediction as Record<string, unknown> | undefined;
  return typeof made?.run_id === "string" ? ` from run ${made.run_id}` : "";
}

/** One line for a step of several edits: what they did together, where and in effect or not. */
function stepLine(rows: Row[], id: string): HistoryLine {
  const entries = rows.map((row) => row.entry);
  const [first] = entries;
  const same = (key: string) => entries.every((entry) => entry[key] === first?.[key]);
  const added = same("op") && first?.op === "add";
  const run = entries.every((entry) => runText(entry) === runText(first)) ? runText(first) : "";
  const alike = same("category") && same("track_id");
  const track = typeof first?.track_id === "string" ? ` with track id ${first.track_id}` : "";
  const what = alike ? ` of class ${String(first?.category)}${track}` : "";
  const did = added && (alike || run) ? `added ${rows.length} boxes${what}${run}` : `${rows.length} changes`;
  const times = entries.map((entry) => entry.time_us).filter((time) => typeof time === "number");
  const agentIds = [...new Set(entries.map((entry) => String(entry.agent_id)))];
  const noted = entries.find((entry) => typeof entry.note === "string")?.note;
  return {
    id,
    text: `Edits ${stepName(rows, id)}, one step: ${did}`,
    state: rows[0]?.state ?? "applied",
    agentId: agentIds[0] ?? null,
    timeUs: Math.min(...times),
    note: typeof noted === "string" ? noted : null,
    step: { agentIds, untilUs: Math.max(...times) },
  };
}

/** Where a history line acted: "Vehicle 1 at 0 µs", or every agent and the span of a step. */
export function lineWhere(line: HistoryLine, names: ReadonlyMap<string, string>): string | null {
  if (line.agentId === null || line.timeUs === null) return null;
  const agents = (line.step?.agentIds ?? [line.agentId]).map((id) => names.get(id) ?? id).join(", ");
  const until = line.step && line.step.untilUs !== line.timeUs ? ` to ${line.step.untilUs}` : "";
  return `${agents} at ${line.timeUs}${until} µs`;
}

/** One line per log entry, in log order, as the history list shows them; the edits of one
 *  step, which are undone together, share a line. */
export function historyLines(history: PatchHistory): HistoryLine[] {
  const steps = new Map<unknown, Row[]>();
  for (const row of history.history) {
    if (row.entry.entry !== "edit" || typeof row.entry.group !== "string") continue;
    steps.set(row.entry.group, [...(steps.get(row.entry.group) ?? []), row]);
  }
  return history.history.flatMap((row): HistoryLine[] => {
    const step = steps.get(row.entry.group);
    if (!step || step.length === 1) return [entryLine(row, history)];
    return row === step[0] ? [stepLine(step, String(row.entry.group))] : [];
  });
}

function entryLine(row: Row, history: PatchHistory): HistoryLine {
  const entry = row.entry;
  const id = typeof entry.id === "string" ? entry.id : "?";
  const note = typeof entry.note === "string" ? entry.note : null;
  const timeUs = typeof entry.time_us === "number" ? entry.time_us : null;
  if (entry.entry === "review") {
    const boxes = Array.isArray(entry.boxes) ? entry.boxes.map(keyText).join(" and ") : "";
    const what = `the ${String(entry.kind)} entry${boxes ? ` of ${boxes}` : ""}`;
    const did = entry.reviewed === true ? `marked ${what} as reviewed` : `took back the mark of ${what}`;
    const agentId = typeof entry.agent_a === "string" ? entry.agent_a : null;
    return { id, text: `Review ${id}: ${did}`, state: row.state ?? "applied", agentId, timeUs, note };
  }
  if (entry.entry !== "edit") {
    const kind = entry.entry === "redo" ? "Redo" : "Undo";
    const target = stepName(stepRows(history, row.target), row.target);
    return { id, text: `${kind} ${id} of ${target}`, state: "", agentId: null, timeUs: null, note };
  }
  const op = typeof entry.op === "string" ? entry.op : "";
  let did: string;
  if (op === "add") {
    const category = typeof entry.category === "string" ? ` of class ${entry.category}` : "";
    const track = typeof entry.track_id === "string" ? ` with track id ${entry.track_id}` : "";
    const score = (entry.prediction as Record<string, unknown> | undefined)?.score;
    const scored = typeof score === "number" ? ` (score ${Number(score.toPrecision(4))})` : "";
    did = `added a box${category}${track}${runText(entry)}${scored}`;
  } else if (op === "keyframe") {
    did = `marked ${keyText(entry.box)} as a keyframe`;
  } else if (op === "clear_keyframe") {
    did = `removed the keyframe mark of ${keyText(entry.box)}`;
  } else {
    did = `${OP_WORDS[op] ?? op} ${keyText(entry.box)}${changeText(entry)}`;
  }
  return {
    id,
    text: `Edit ${id}: ${did}`,
    state: row.state ?? "applied",
    agentId: typeof entry.agent_id === "string" ? entry.agent_id : null,
    timeUs,
    note,
  };
}

/** What Undo or Redo would act on now, for the button's description; null when it cannot. */
export function stepText(history: PatchHistory, kind: "undo" | "redo"): string | null {
  const target = kind === "undo" ? history.undo_target : history.redo_target;
  if (!target) return null;
  const line = historyLines(history).find((item) => item.id === target);
  return line ? `${kind === "undo" ? "Undo" : "Redo"} ${line.text.replace(/^(Edit|Review)/, (word) => word.toLowerCase())}` : `${kind} ${target}`;
}

export const plural = (count: number, one: string, many: string) => `${count} ${count === 1 ? one : many}`;

/** The count line of an open patch. */
export function patchSummary(history: PatchHistory): string {
  return `${plural(history.entries, "entry", "entries")} in the log, ${plural(history.edits_in_effect, "edit", "edits")} in effect, ${history.undone} undone.`;
}

/** The count line of a listed patch. */
export function listedSummary(entry: PatchListEntry): string {
  return `${plural(entry.entries ?? 0, "entry", "entries")}, ${plural(entry.edits_in_effect ?? 0, "edit", "edits")} in effect`;
}

/**
 * The sentence after a 409: the server's reason, and what the panel did about it.
 * `readProblem` is why reading the patch again failed, or null when it was read.
 */
export function conflictText(detail: string, readProblem: string | null = null): string {
  if (readProblem !== null) {
    return `${detail} The viewer could not read the patch again (${readProblem}), so the history below may be out of date: close the patch and open it again, then make the change again.`;
  }
  return `${detail} The viewer read the patch again: the history below is the file as it is now. Check it, then make the change again.`;
}

/** A patch of the list that cannot be opened, and why (null: it can be opened). */
export function unusableReason(entry: PatchListEntry): string | null {
  if (entry.problem) return entry.problem;
  if (entry.matches_scene === false) {
    return "The scene's boxes changed after this patch was started, so it no longer applies. Start a new patch.";
  }
  return null;
}
