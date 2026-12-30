// SPDX-License-Identifier: Apache-2.0
/** "What agents send": the body guard, stacking, read-out, table and CSV. Every number is made up. */
import assert from "node:assert/strict";
import test from "node:test";
import {
  CSV_COLUMNS,
  csvField,
  csvFileName,
  featuresFromText,
  formatBytes,
  gapPath,
  indexAtRatio,
  isPayloadKind,
  isPayloadSizes,
  largestTotal,
  legendNote,
  markInk,
  patternFor,
  payloadCell,
  payloadCsv,
  payloadOrder,
  readout,
  sampleTotal,
  stackPaths,
  tableRows,
  type PayloadSizes,
} from "./payloadSizes.ts";

function body(): PayloadSizes {
  return {
    format: "coperceive-payload-sizes",
    format_version: 1,
    scene_id: "scene-1",
    times_us: [0, 100_000, 200_000],
    boxes_from: { kind: "run", run_id: "det", source: "single" },
    features_from: { run_id: "det", bits: 8, layers: ["fused", "head"] },
    serialisations: {
      raw_points: { bytes_per_item: 16, text: "points text" },
      boxes: { bytes_per_item: 46, text: "boxes text" },
      features: { text: "features text" },
    },
    agents: [
      {
        agent_id: "rsu",
        agent_type: "infrastructure",
        display_name: "RSU 1",
        raw_points: { note: null, bytes: [16, null, 32], points: [1, null, 2], sweeps: [1, null, 1] },
        boxes: { note: "Run det has no single boxes for this agent.", bytes: [null, null, null], boxes: [null, null, null], missing: [null, null, null] },
        features: { note: null, bytes: [500, null, 0], missing: [null, "not_answered", null] },
      },
      {
        agent_id: "car",
        agent_type: "vehicle",
        display_name: "Vehicle 1",
        raw_points: { note: null, bytes: [48, 32_000, 0], points: [3, 2000, 0], sweeps: [2, 1, 1] },
        boxes: { note: null, bytes: [92, 0, 46], boxes: [2, 0, 1], missing: [null, null, null] },
        features: { note: null, bytes: [null, null, null], missing: ["receiver", "not_answered", "receiver"] },
      },
    ],
  };
}

const NAMES = new Map([
  ["car", "Vehicle 1"],
  ["rsu", "RSU 1"],
]);

test("the guard takes a complete body and refuses a list of the wrong length or a negative count", () => {
  assert.equal(isPayloadSizes(body()), true);
  const short = body();
  short.agents[0]!.raw_points.bytes = [16, null];
  assert.equal(isPayloadSizes(short), false);
  const negative = body();
  negative.agents[1]!.boxes.boxes = [2, -1, 1];
  assert.equal(isPayloadSizes(negative), false);
  const gaps = body();
  gaps.agents[1]!.boxes.missing = [null, null];
  assert.equal(isPayloadSizes(gaps), false);
  Object.assign(gaps.agents[1]!.boxes, { missing: [null, "zero", null] });
  assert.equal(isPayloadSizes(gaps), false);
  assert.equal(isPayloadSizes({ ...body(), format_version: 2 }), false);
  assert.equal(isPayloadSizes(null), false);
});

/** Every field of the response, as a path into `body()`; an agent's fields for both agents. */
const FIELDS = [
  "format",
  "format_version",
  "scene_id",
  "times_us",
  "boxes_from",
  "boxes_from.kind",
  "boxes_from.run_id",
  "boxes_from.source",
  "serialisations",
  "serialisations.raw_points",
  "serialisations.raw_points.bytes_per_item",
  "serialisations.raw_points.text",
  "serialisations.boxes",
  "serialisations.boxes.bytes_per_item",
  "serialisations.boxes.text",
  "serialisations.features",
  "serialisations.features.text",
  "features_from",
  "features_from.run_id",
  "features_from.bits",
  "features_from.layers",
  "agents",
  ...["0", "1"].flatMap((agent) =>
    [
      "agent_id",
      "agent_type",
      "display_name",
      "raw_points",
      "raw_points.note",
      "raw_points.bytes",
      "raw_points.points",
      "raw_points.sweeps",
      "boxes",
      "boxes.note",
      "boxes.bytes",
      "boxes.boxes",
      "boxes.missing",
      "features",
      "features.note",
      "features.bytes",
      "features.missing",
    ].map((field) => `agents.${agent}.${field}`),
  ),
];

/** `body()` with the field at `path` removed, or set to `value` when one is given. */
function changed(path: string, ...value: unknown[]): unknown {
  const whole: unknown = body();
  const keys = path.split(".");
  const last = keys.pop() ?? "";
  const parent = keys.reduce((node, key) => (node as Record<string, unknown>)[key], whole) as Record<string, unknown>;
  assert.ok(last in parent, path);
  if (value.length === 0) delete parent[last];
  else parent[last] = value[0];
  return whole;
}

test("the guard refuses a body without any one field of the response", () => {
  for (const path of FIELDS) assert.equal(isPayloadSizes(changed(path)), false, path);
});

test("the guard refuses a field of the wrong type, so the section never renders it", () => {
  // The two sentences the section prints under the chart and in the table view.
  assert.equal(isPayloadSizes(changed("serialisations.raw_points.text", { text: "points text" })), false);
  assert.equal(isPayloadSizes(changed("serialisations.boxes.text", null)), false);
  assert.equal(isPayloadSizes(changed("serialisations.boxes.bytes_per_item", "46")), false);
  assert.equal(isPayloadSizes(changed("serialisations", "points text")), false);
  // Where the boxes come from: the run id and its source are text or null.
  assert.equal(isPayloadSizes(changed("boxes_from.run_id", 7)), false);
  assert.equal(isPayloadSizes(changed("boxes_from.source", ["single"])), false);
  assert.equal(isPayloadSizes(changed("agents.0.display_name", 1)), false);
  // A gap code belongs to its payload: only an agent's features can be missing because it received.
  assert.equal(isPayloadSizes(changed("agents.0.boxes.missing", ["receiver", null, null])), false);
  assert.equal(isPayloadSizes(changed("agents.0.features.missing", ["receiver", null, null])), true);
  assert.equal(isPayloadSizes(changed("agents.0.features.missing", ["not_covered", null, null])), false);
  assert.equal(isPayloadSizes(changed("features_from.layers", ["fused", 1])), false);
  assert.equal(isPayloadSizes(changed("features_from", null)), true);
  // Null is the declared value of each of those three, and is taken.
  assert.equal(isPayloadSizes(changed("boxes_from.run_id", null)), true);
  assert.equal(isPayloadSizes(changed("boxes_from.source", null)), true);
  assert.equal(isPayloadSizes(changed("agents.0.display_name", null)), true);
});

test("agents stack in palette-slot order: vehicles before infrastructure", () => {
  assert.deepEqual(
    payloadOrder(body()).map((agent) => agent.agent_id),
    ["car", "rsu"],
  );
});

test("a cell says why a value is missing, and a measured zero is not missing", () => {
  const [car, rsu] = payloadOrder(body());
  assert.deepEqual(payloadCell(rsu!, "raw_points", 1, "run"), { bytes: null, items: null, sweeps: null, missing: "no sweep at this sample" });
  assert.equal(payloadCell(rsu!, "boxes", 0, "run").missing, "not measured: run det has no single boxes for this agent");
  assert.deepEqual(payloadCell(car!, "boxes", 1, "run"), { bytes: 0, items: 0, sweeps: null, missing: null });
  assert.deepEqual(payloadCell(car!, "raw_points", 0, "run"), { bytes: 48, items: 3, sweeps: 2, missing: null });
});

test("a sample the source did not cover, or the agent was not recorded at, says so", () => {
  const sparse = body();
  const car = sparse.agents[1]!;
  car.boxes = { note: null, bytes: [92, null, null], boxes: [2, null, null], missing: [null, "not_covered", "not_recorded"] };
  assert.equal(payloadCell(car, "boxes", 1, "run").missing, "the run has no single boxes of any agent at this sample");
  assert.equal(payloadCell(car, "boxes", 1, "annotations").missing, "no agent has an annotation at this sample");
  assert.equal(payloadCell(car, "boxes", 2, "run").missing, "not recorded at this sample");
  assert.equal(payloadCell(car, "boxes", 0, "run").missing, null);
  assert.deepEqual(sampleTotal(sparse, "boxes", 1), { bytes: 0, measured: 0, missing: 2 });
});

test("features have their bytes alone, and each missing one says why", () => {
  const sizes = body();
  const [car, rsu] = payloadOrder(sizes);
  assert.deepEqual(payloadCell(rsu!, "features", 0, "run"), { bytes: 500, items: null, sweeps: null, missing: null });
  assert.equal(payloadCell(rsu!, "features", 1, "run").missing, "the run has no transmitted sizes at this sample");
  assert.equal(payloadCell(rsu!, "features", 2, "run").bytes, 0);
  assert.equal(payloadCell(car!, "features", 0, "run").missing, "receives, so it sends nothing");
  rsu!.features.missing = ["receiver", "not_recorded", null];
  rsu!.features.bytes = [null, null, 0];
  assert.equal(payloadCell(rsu!, "features", 0, "run").missing, "receives, so it sends nothing");
  assert.equal(payloadCell(rsu!, "features", 1, "run").missing, "not recorded at this sample");
  assert.equal(
    readout(body(), "features", 0, NAMES),
    "Features at 0.0 s, sample 1 of 3. Vehicle 1: receives, so it sends nothing. RSU 1: 500 bytes. Total of 1 measured agent: 500 bytes.",
  );
  assert.equal(
    featuresFromText(body()),
    "Features of run det, sent as codes of 8 bits a value, from fused, head. The bytes are those the run's plugin counted.",
  );
  assert.match(featuresFromText({ ...body(), features_from: { run_id: "det", bits: 32, layers: ["fused"] } }), /float32 \(32 bits a value\)/);
  assert.match(featuresFromText({ ...body(), features_from: null }), /^No transmitted features can be read\./);
  assert.equal(isPayloadKind("features"), true);
  assert.equal(isPayloadKind("points"), false);
});

test("the agent that receives is not one that was not measured", () => {
  const sizes = body(); // the car receives at samples 1 and 3; the run has no sizes at sample 2
  const [car, rsu] = payloadOrder(sizes);
  assert.equal(legendNote(car!, "features"), "receives");
  assert.equal(legendNote(car!, "boxes"), null);
  assert.equal(legendNote(rsu!, "features"), null);
  assert.equal(legendNote(rsu!, "boxes"), "not measured");
  // The total is complete without it, and only sample 2 gets a hollow mark.
  assert.deepEqual(sampleTotal(sizes, "features", 0), { bytes: 500, measured: 1, missing: 0 });
  assert.deepEqual(sampleTotal(sizes, "features", 1), { bytes: 0, measured: 0, missing: 2 });
  const shown = () => tableRows(sizes, "features", [car!, rsu!]).map(({ cells, total }) => [...cells, total]);
  assert.deepEqual(shown(), [["receives", "500", "500"], ["—", "—", "—"], ["receives", "0", "0"]]);
  assert.equal(gapPath(sizes, "features", 300, 5), "M110.00 0.50h80.00v4.00h-80.00Z");
  // A third agent that is not recorded makes the total one of two senders, not of three agents.
  const three = body();
  const features: PayloadSizes["agents"][number]["features"] = { note: null, bytes: [null, null, null], missing: ["not_recorded", "not_answered", "not_answered"] };
  three.agents.push({ ...three.agents[0]!, agent_id: "rsu-2", features });
  assert.equal(tableRows(three, "features", payloadOrder(three))[0]?.total, "500 (1 of 2 agents)");
  // The receiver changes: it has values elsewhere, so the legend has nothing to say.
  car!.features = { note: null, bytes: [null, 600, null], missing: ["receiver", null, "receiver"] };
  assert.equal(legendNote(car!, "features"), null);
  // An agent alone receives and nobody sends: that is a total of 0 bytes, not a gap.
  const alone = { ...body(), agents: [body().agents[1]!] };
  assert.equal(tableRows(alone, "features", alone.agents)[0]?.total, "0");
  assert.match(readout(alone, "features", 0, NAMES), /No agent sends at this sample\.$/);
});

test("totals sum the measured agents only and count the others", () => {
  assert.deepEqual(sampleTotal(body(), "raw_points", 1), { bytes: 32_000, measured: 1, missing: 1 });
  assert.deepEqual(sampleTotal(body(), "boxes", 0), { bytes: 92, measured: 1, missing: 1 });
  assert.equal(largestTotal(body(), "raw_points"), 32_000);
});

test("bars stack from the bottom, scale to the largest total and skip missing and zero values", () => {
  const order = payloadOrder(body());
  const paths = stackPaths(body(), "raw_points", order, 300, 100);
  // Columns of 100 units, bars of 80 centred; the largest total (32,000 bytes) is the full height.
  assert.deepEqual(paths, [
    { agentId: "car", d: "M10.00 99.85h80.00v0.15h-80.00ZM110.00 0.00h80.00v100.00h-80.00Z" },
    { agentId: "rsu", d: "M10.00 99.80h80.00v0.05h-80.00ZM210.00 99.90h80.00v0.10h-80.00Z" },
  ]);
  const empty = stackPaths({ ...body(), times_us: [] }, "boxes", order, 300, 100);
  assert.deepEqual(empty, [
    { agentId: "car", d: "" },
    { agentId: "rsu", d: "" },
  ]);
});

test("a hollow mark sits under every sample where a measured agent has no value", () => {
  // Raw points: rsu has no sweep at sample 2; the car is measured everywhere.
  assert.equal(gapPath(body(), "raw_points", 300, 5), "M110.00 0.50h80.00v4.00h-80.00Z");
  // Boxes: rsu is not measured anywhere (its note is in the legend), the car everywhere.
  assert.equal(gapPath(body(), "boxes", 300, 5), "");
  const sparse = body();
  sparse.agents[1]!.boxes = { note: null, bytes: [null, 0, null], boxes: [null, 0, null], missing: ["not_covered", null, "not_recorded"] };
  assert.equal(gapPath(sparse, "boxes", 300, 5), "M10.00 0.50h80.00v4.00h-80.00ZM210.00 0.50h80.00v4.00h-80.00Z");
  // A column of zeros draws no bar and no mark; a column with nothing measured draws a mark.
  assert.equal(stackPaths(sparse, "boxes", payloadOrder(sparse), 300, 100)[0]?.d, "");
  assert.equal(gapPath({ ...body(), times_us: [] }, "raw_points", 300, 5), "");
});

test("a pointer position picks the sample whose column it is in", () => {
  assert.equal(indexAtRatio(0, 3), 0);
  assert.equal(indexAtRatio(0.34, 3), 1);
  assert.equal(indexAtRatio(0.999, 3), 2);
  assert.equal(indexAtRatio(1.5, 3), 2);
  assert.equal(indexAtRatio(-1, 3), 0);
  assert.equal(indexAtRatio(0.5, 0), 0);
});

test("bytes read exactly, with decimal units from 10,000 on", () => {
  assert.equal(formatBytes(1), "1 byte");
  assert.equal(formatBytes(9_999), "9,999 bytes");
  assert.equal(formatBytes(32_000), "32,000 bytes (32.0 kB)");
  assert.equal(formatBytes(1_234_567), "1,234,567 bytes (1.2 MB)");
  assert.equal(formatBytes(2_500_000_000), "2,500,000,000 bytes (2.5 GB)");
});

test("the read-out names every agent with its value or the reason, then the total", () => {
  assert.equal(
    readout(body(), "raw_points", 1, NAMES),
    "Raw points at 0.1 s, sample 2 of 3. Vehicle 1: 32,000 bytes (32.0 kB), 2,000 points in 1 sweep. " +
      "RSU 1: no sweep at this sample. Total of 1 measured agent: 32,000 bytes (32.0 kB).",
  );
  assert.equal(
    readout(body(), "boxes", 0, NAMES),
    "Boxes at 0.0 s, sample 1 of 3. Vehicle 1: 92 bytes, 2 boxes. " +
      "RSU 1: not measured: run det has no single boxes for this agent. Total of 1 measured agent: 92 bytes.",
  );
  const none = body();
  for (const agent of none.agents) {
    agent.raw_points.bytes[1] = null;
  }
  assert.match(readout(none, "raw_points", 1, NAMES), /Nothing is measured at this sample\.$/);
});

test("the table has one row per sample and a dash where nothing is measured", () => {
  const rows = tableRows(body(), "raw_points", payloadOrder(body()));
  assert.deepEqual(rows[1], { sample: 2, time: "0.1 s", cells: ["32,000 (2,000 points in 1 sweep)", "—"], total: "32,000 (1 of 2 agents)" });
  assert.deepEqual(tableRows(body(), "boxes", payloadOrder(body()))[1]?.cells, ["0 (0 boxes)", "—"]);
  // A total over every agent says nothing more; a sample with nothing measured is a dash.
  const full = body(); // the RSU (agents[0]) has no sweep at sample 2: give it one
  full.agents[0]!.raw_points.bytes[1] = 16;
  full.agents[0]!.raw_points.points[1] = 1;
  full.agents[0]!.raw_points.sweeps[1] = 1;
  assert.equal(tableRows(full, "raw_points", payloadOrder(full))[1]?.total, "32,016");
  for (const agent of full.agents) agent.raw_points.bytes[1] = null;
  assert.equal(tableRows(full, "raw_points", payloadOrder(full))[1]?.total, "—");
});

test("the CSV has the documented columns, every kind, and empty cells for what is missing", () => {
  const lines = payloadCsv(body()).split("\r\n");
  assert.equal(lines[0], CSV_COLUMNS.join(","));
  assert.equal(lines[0], "scene_id,sample,time_us,agent_id,kind,bytes,items,sweeps,boxes_from,note,features_from,bits");
  assert.equal(lines.length, 1 + 3 * 3 * 2 + 1); // header, samples x kinds x agents, final line end
  assert.equal(lines[1], "scene-1,1,0,car,raw_points,48,3,2,,,,");
  assert.equal(lines[2], "scene-1,1,0,rsu,raw_points,16,1,1,,,,");
  assert.equal(lines[3], "scene-1,1,0,car,boxes,92,2,,run:det,,,");
  assert.equal(lines[4], "scene-1,1,0,rsu,boxes,,,,run:det,not measured: run det has no single boxes for this agent,,");
  assert.equal(lines[5], 'scene-1,1,0,car,features,,,,,"receives, so it sends nothing",run:det,8');
  assert.equal(lines[6], "scene-1,1,0,rsu,features,500,,,,,run:det,8");
  assert.equal(lines[8], "scene-1,2,100000,rsu,raw_points,,,,,no sweep at this sample,,");
  assert.equal(lines.at(-1), "");
});

test("a CSV field is quoted when it must be and never starts a formula", () => {
  assert.equal(csvField(null), "");
  assert.equal(csvField(12), "12");
  assert.equal(csvField('a "b", c'), '"a ""b"", c"');
  assert.equal(csvField("line\nbreak"), '"line\nbreak"');
  assert.equal(csvField("=SUM(A1)"), "'=SUM(A1)");
  assert.equal(csvField("+1"), "'+1");
  assert.equal(csvField("@x"), "'@x");
  assert.equal(csvField("-1"), "-1");
  assert.equal(csvField("-2.5"), "-2.5");
  assert.equal(csvField("-cmd"), "'-cmd");
  assert.equal(csvFileName("Town 03/../x"), "Town_03_.._x-payload-sizes.csv");
});

test("patterns cycle with the slot and their marks contrast with the colour", () => {
  assert.deepEqual(
    [0, 1, 2, 3, 4, 5, 6, 7, 8].map(patternFor),
    ["solid", "stripes", "dots", "grid", "crosshatch", "backslash", "lines", "rings", "solid"],
  );
  assert.equal(markInk("#F0E442"), "#000000");
  assert.equal(markInk("#0072B2"), "#ffffff");
  assert.equal(markInk("#000000"), "#ffffff");
  assert.equal(markInk("#1a1a1a"), "#ffffff");
});
