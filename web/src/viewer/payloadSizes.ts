// SPDX-License-Identifier: Apache-2.0
/**
 * "What agents send": the body of `GET /api/scenes/{id}/payload-sizes` and everything the
 * section derives from it without the DOM: the stacked bars, the read-out of one sample,
 * the table and the CSV. A `null` is a sample that was not measured; it is never drawn,
 * summed or written as a number.
 */
import { agentOrder } from "./agentPalette";
import { formatClock } from "./playback";

export type PayloadKind = "raw_points" | "boxes";

export type PayloadPoints = { note: string | null; bytes: (number | null)[]; points: (number | null)[]; sweeps: (number | null)[] };
/** Why one sample has no box size while the agent's column is measured (`note` null). */
export type PayloadGap = "not_recorded" | "not_covered";
export type PayloadBoxes = { note: string | null; bytes: (number | null)[]; boxes: (number | null)[]; missing: (PayloadGap | null)[] };
export type PayloadAgent = {
  agent_id: string;
  agent_type: string;
  display_name: string | null;
  raw_points: PayloadPoints;
  boxes: PayloadBoxes;
};
export type PayloadSizes = {
  format: "coperceive-payload-sizes";
  format_version: 1;
  scene_id: string;
  times_us: number[];
  boxes_from: { kind: "run" | "annotations"; run_id: string | null; source: string | null };
  serialisations: Record<PayloadKind, { bytes_per_item: number; text: string }>;
  agents: PayloadAgent[];
};

/** One agent at one sample: the bytes, what they count, and why a value is missing. */
export type PayloadCell = { bytes: number | null; items: number | null; sweeps: number | null; missing: string | null };

const isCount = (value: unknown) => value === null || (typeof value === "number" && Number.isInteger(value) && value >= 0);
const isGap = (value: unknown) => value === null || value === "not_recorded" || value === "not_covered";
const isText = (value: unknown) => value === null || typeof value === "string";
const isObject = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object";

const isList = (value: unknown, length: number, item: (entry: unknown) => boolean) =>
  Array.isArray(value) && value.length === length && value.every(item);

function isColumn(value: unknown, keys: readonly string[], length: number, gaps = false): boolean {
  if (!isObject(value) || !isText(value.note)) return false;
  return keys.every((key) => isList(value[key], length, isCount)) && (!gaps || isList(value.missing, length, isGap));
}

/** One stated serialisation: the bytes of one item and the sentence the section prints. */
const isSerialisation = (value: unknown) => isObject(value) && Number.isInteger(value.bytes_per_item) && typeof value.text === "string";

/**
 * The body is complete: every field of the response is there with its type (so the section
 * never prints or reads a field that is absent), every list has one entry per sample, and
 * every entry is a count (or a gap code) or null.
 */
export function isPayloadSizes(body: unknown): body is PayloadSizes {
  if (!isObject(body)) return false;
  if (body.format !== "coperceive-payload-sizes" || body.format_version !== 1 || typeof body.scene_id !== "string") return false;
  if (!Array.isArray(body.times_us) || !body.times_us.every((time) => typeof time === "number")) return false;
  const from = body.boxes_from;
  if (!isObject(from) || (from.kind !== "run" && from.kind !== "annotations") || !isText(from.run_id) || !isText(from.source)) return false;
  const kinds = body.serialisations;
  if (!isObject(kinds) || !isSerialisation(kinds.raw_points) || !isSerialisation(kinds.boxes)) return false;
  const length = body.times_us.length;
  return (
    Array.isArray(body.agents) &&
    body.agents.every(
      (row: unknown) =>
        isObject(row) &&
        typeof row.agent_id === "string" &&
        typeof row.agent_type === "string" &&
        isText(row.display_name) &&
        isColumn(row.raw_points, ["bytes", "points", "sweeps"], length) &&
        isColumn(row.boxes, ["bytes", "boxes"], length, true),
    )
  );
}

/** The agents in palette-slot order (agentPalette.ts), which is also the stacking order, bottom first. */
export function payloadOrder(body: PayloadSizes): PayloadAgent[] {
  return agentOrder(body.agents);
}

/** Where the boxes come from: a run's own detections or the scene's annotations. */
export type BoxesFrom = PayloadSizes["boxes_from"]["kind"];

/** Why a box size is missing at one sample, in words (the agent's column is measured). */
function gapText(gap: PayloadGap | null | undefined, from: BoxesFrom): string {
  if (gap === "not_covered") return from === "run" ? "the run has no single boxes of any agent at this sample" : "no agent has an annotation at this sample";
  return "not recorded at this sample";
}

/** What one agent sends at sample `index`, or why that is not known. */
export function payloadCell(agent: PayloadAgent, kind: PayloadKind, index: number, from: BoxesFrom): PayloadCell {
  const column = agent[kind];
  const bytes = column.bytes[index] ?? null;
  const items = (kind === "raw_points" ? agent.raw_points.points[index] : agent.boxes.boxes[index]) ?? null;
  const sweeps = kind === "raw_points" ? (agent.raw_points.sweeps[index] ?? null) : null;
  let missing: string | null = null;
  if (bytes === null) {
    if (column.note) missing = `not measured: ${column.note.charAt(0).toLowerCase()}${column.note.slice(1).replace(/\.$/, "")}`;
    else missing = kind === "raw_points" ? "no sweep at this sample" : gapText(agent.boxes.missing[index], from);
  }
  return { bytes, items, sweeps, missing };
}

/**
 * Patterns follow the palette slot, so the first eight agents (the palette's eight colours)
 * differ in shape as well as colour. From the ninth on, agents share the palette's grey and
 * the patterns repeat.
 */
export const PATTERNS = ["solid", "stripes", "dots", "grid", "crosshatch", "backslash", "lines", "rings"] as const;
export type PayloadPattern = (typeof PATTERNS)[number];
export function patternFor(position: number): PayloadPattern {
  return PATTERNS[position % PATTERNS.length] ?? "solid";
}

/** Black or white, whichever stands out more on `css` (#rrggbb): the colour of a pattern's marks. */
export function markInk(css: string): string {
  const channel = (offset: number) => {
    const value = Number.parseInt(css.slice(offset, offset + 2), 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  const luminance = 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5);
  return (luminance + 0.05) / 0.05 >= 1.05 / (luminance + 0.05) ? "#000000" : "#ffffff";
}

/** The largest stacked total over the samples (the y scale), 0 when nothing is measured. */
export function largestTotal(body: PayloadSizes, kind: PayloadKind): number {
  let largest = 0;
  for (let index = 0; index < body.times_us.length; index += 1) {
    largest = Math.max(largest, sampleTotal(body, kind, index).bytes);
  }
  return largest;
}

/** The bytes summed over the agents measured at `index`, and how many agents were not measured. */
export function sampleTotal(body: PayloadSizes, kind: PayloadKind, index: number): { bytes: number; measured: number; missing: number } {
  let bytes = 0;
  let measured = 0;
  for (const agent of body.agents) {
    const value = agent[kind].bytes[index];
    if (typeof value === "number") {
      bytes += value;
      measured += 1;
    }
  }
  return { bytes, measured, missing: body.agents.length - measured };
}

/**
 * One SVG path per agent: a rectangle per sample, stacked in `order` from the bottom, in a
 * `width` × `height` drawing. Each sample has an equal column; the bar takes 80 % of it.
 * An agent with nothing measured, or zero bytes, at a sample adds no rectangle there.
 */
export function stackPaths(
  body: PayloadSizes,
  kind: PayloadKind,
  order: readonly PayloadAgent[],
  width: number,
  height: number,
): { agentId: string; d: string }[] {
  const samples = body.times_us.length;
  const largest = largestTotal(body, kind);
  if (samples === 0 || largest === 0) return order.map((agent) => ({ agentId: agent.agent_id, d: "" }));
  const column = width / samples;
  const bar = Math.max(column * 0.8, Math.min(column, 0.5));
  const base = new Array<number>(samples).fill(height);
  return order.map((agent) => {
    const parts: string[] = [];
    agent[kind].bytes.forEach((value, index) => {
      if (typeof value !== "number" || value <= 0) return;
      const tall = (value / largest) * height;
      const bottom = base[index] ?? height;
      base[index] = bottom - tall;
      const x = index * column + (column - bar) / 2;
      parts.push(`M${x.toFixed(2)} ${(bottom - tall).toFixed(2)}h${bar.toFixed(2)}v${tall.toFixed(2)}h${(-bar).toFixed(2)}Z`);
    });
    return { agentId: agent.agent_id, d: parts.join("") };
  });
}

/**
 * Hollow marks in a `width` × `height` strip under the bars: one per sample where an agent
 * whose column is measured has no value (no sweep, not recorded, not covered), so a column
 * with nothing measured never looks like a column of zeros. Agents not measured anywhere are
 * named in the legend instead.
 */
export function gapPath(body: PayloadSizes, kind: PayloadKind, width: number, height: number): string {
  const samples = body.times_us.length;
  if (samples === 0) return "";
  const column = width / samples;
  const bar = Math.max(column * 0.8, Math.min(column, 0.5));
  const parts: string[] = [];
  for (let index = 0; index < samples; index += 1) {
    const gap = body.agents.some((agent) => agent[kind].note === null && agent[kind].bytes[index] === null);
    if (!gap) continue;
    const x = index * column + (column - bar) / 2;
    parts.push(`M${x.toFixed(2)} 0.50h${bar.toFixed(2)}v${(height - 1).toFixed(2)}h${(-bar).toFixed(2)}Z`);
  }
  return parts.join("");
}

/** The sample under a pointer at `ratio` (0 to 1) across a chart of `samples` equal columns. */
export function indexAtRatio(ratio: number, samples: number): number {
  if (samples <= 0) return 0;
  return Math.min(samples - 1, Math.max(0, Math.floor(ratio * samples)));
}

/** "16 bytes"; from 10,000 bytes on also the size in decimal units: "1,234,567 bytes (1.2 MB)". */
export function formatBytes(bytes: number): string {
  const exact = `${bytes.toLocaleString("en-US")} ${bytes === 1 ? "byte" : "bytes"}`;
  if (bytes < 10_000) return exact;
  const [unit, size] = bytes >= 1e9 ? ["GB", 1e9] : bytes >= 1e6 ? ["MB", 1e6] : ["kB", 1e3];
  return `${exact} (${(bytes / (size as number)).toFixed(1)} ${unit})`;
}

const plural = (count: number, one: string, many: string) => `${count.toLocaleString("en-US")} ${count === 1 ? one : many}`;

/** What a measured value counts: "5 points in 2 sweeps", "3 boxes". */
export function itemsText(kind: PayloadKind, cell: PayloadCell): string {
  if (cell.items === null) return "";
  if (kind === "boxes") return plural(cell.items, "box", "boxes");
  return `${plural(cell.items, "point", "points")} in ${plural(cell.sweeps ?? 0, "sweep", "sweeps")}`;
}

export const KIND_LABELS: Record<PayloadKind, string> = { raw_points: "Raw points", boxes: "Boxes" };

/** Where the boxes come from, in one sentence. */
export function boxesFromText(body: PayloadSizes): string {
  const from = body.boxes_from;
  return from.kind === "run"
    ? `Boxes from run ${from.run_id ?? ""}: each agent's own detections (source ${from.source ?? "single"}).`
    : "Boxes from the scene's annotations: no prediction run is shown.";
}

/** The text alternative of one sample: every agent's value or why it is missing, then the total. */
export function readout(body: PayloadSizes, kind: PayloadKind, index: number, names: ReadonlyMap<string, string>): string {
  const samples = body.times_us.length;
  const at = Math.min(Math.max(index, 0), Math.max(samples - 1, 0));
  const head = `${KIND_LABELS[kind]} at ${formatClock(body.times_us[at] ?? 0)}, sample ${at + 1} of ${samples}.`;
  const parts = payloadOrder(body).map((agent) => {
    const cell = payloadCell(agent, kind, at, body.boxes_from.kind);
    const name = names.get(agent.agent_id) ?? agent.agent_id;
    return cell.bytes === null ? `${name}: ${cell.missing}.` : `${name}: ${formatBytes(cell.bytes)}, ${itemsText(kind, cell)}.`;
  });
  const total = sampleTotal(body, kind, at);
  const tail =
    total.measured === 0
      ? "Nothing is measured at this sample."
      : `Total of ${plural(total.measured, "measured agent", "measured agents")}: ${formatBytes(total.bytes)}.`;
  return [head, ...parts, tail].join(" ");
}

/** The table view: one row per sample, one cell per agent in `order`, then the total, which names how many agents it sums when some are not measured. */
export function tableRows(body: PayloadSizes, kind: PayloadKind, order: readonly PayloadAgent[]): { sample: number; time: string; cells: string[]; total: string }[] {
  return body.times_us.map((timeUs, index) => {
    const total = sampleTotal(body, kind, index);
    return {
      sample: index + 1,
      time: formatClock(timeUs),
      cells: order.map((agent) => {
        const cell = payloadCell(agent, kind, index, body.boxes_from.kind);
        return cell.bytes === null ? "—" : `${cell.bytes.toLocaleString("en-US")} (${itemsText(kind, cell)})`;
      }),
      total:
        total.measured === 0
          ? "—"
          : `${total.bytes.toLocaleString("en-US")}${total.missing > 0 ? ` (${total.measured} of ${body.agents.length} agents)` : ""}`,
    };
  });
}

/** The CSV columns, in order (docs/viewer.md, "What agents send"). */
export const CSV_COLUMNS = ["scene_id", "sample", "time_us", "agent_id", "kind", "bytes", "items", "sweeps", "boxes_from", "note"] as const;

/**
 * One RFC 4180 field. A text that a spreadsheet would run as a formula (starting with
 * `=`, `+`, `@`, a tab or a carriage return, or `-` not followed by a number) gets a
 * leading `'`, so an agent id like "-1" stays as it is.
 */
export function csvField(value: string | number | null): string {
  if (value === null) return "";
  let text = String(value);
  if (typeof value === "string" && (/^[=+@\t\r]/.test(text) || /^-(?![0-9.]+$)/.test(text))) text = `'${text}`;
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/** Both kinds, one row per sample, agent and kind, in time order and slot order; CRLF line ends. */
export function payloadCsv(body: PayloadSizes): string {
  const lines = [CSV_COLUMNS.join(",")];
  const from = body.boxes_from.kind === "run" ? `run:${body.boxes_from.run_id ?? ""}` : "annotations";
  const order = payloadOrder(body);
  body.times_us.forEach((timeUs, index) => {
    for (const kind of ["raw_points", "boxes"] as const) {
      for (const agent of order) {
        const cell = payloadCell(agent, kind, index, body.boxes_from.kind);
        const row = [body.scene_id, index + 1, timeUs, agent.agent_id, kind, cell.bytes, cell.bytes === null ? null : cell.items, cell.bytes === null ? null : cell.sweeps, kind === "boxes" ? from : null, cell.missing];
        lines.push(row.map(csvField).join(","));
      }
    }
  });
  return `${lines.join("\r\n")}\r\n`;
}

/** A file name for the CSV: the scene id with anything but letters, digits, `.`, `_` and `-` replaced. */
export function csvFileName(sceneId: string): string {
  return `${sceneId.replace(/[^A-Za-z0-9._-]/g, "_")}-payload-sizes.csv`;
}
