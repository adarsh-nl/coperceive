// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import * as THREE from "three";
import {
  FAR_LINK_DASH,
  MARK_STYLES,
  answerForFrame,
  beyondGate,
  buildDisagreementObjects,
  disagreementFailure,
  disagreementMarks,
  disagreementPath,
  isDisagreementView,
  neighbourScored,
  recordText,
  scoredIndices,
  type DisagreementEntry,
  type DisagreementView,
} from "./disagreement.ts";
import type { FrameBox, FrameDocument } from "./types.ts";
import { contrastRatio, VIEWER_STYLE_TOKENS } from "./viewerStyle.ts";

// The route's answers for tests/disagreement_fixture.py, by hand: two vehicles, 4 m boxes.
function box(agent: string, track: string, x: number): FrameBox {
  const lines: number[] = [];
  for (const [dx, dy] of [[-2, -1], [2, -1], [2, 1], [-2, 1]] as const) {
    lines.push(x + dx, dy, 0, x + dx, dy, 1.6);
  }
  return { agent_id: agent, track_id: track, category: "car", center: [x, 0, 0.8], size_lwh: [4, 2, 1.6], lines };
}

const FRAME: FrameDocument = {
  scene_id: "disagree-000",
  time_us: 100_000,
  boxes: [box("a", "7", 0), box("a", "9", 10), box("b", "7", 1.5), box("b", "9", 10.5)],
} as unknown as FrameDocument;

const pair = { agent_a: "a", agent_b: "b", time_us: 100_000, row_a: 3, category_a: "car", category_b: "car" };
const GEOMETRY: DisagreementEntry = {
  record: {
    ...pair,
    kind: "geometry",
    score: 1,
    track_id_a: "7",
    track_id_b: "7",
    row_b: 5,
    center_a: [0, 0, 0.8],
    match: "shared_track",
    center_m: 1.5,
    yaw_deg: 0,
    size_m: [0, 0, 0],
    exceeded: ["center"],
  },
  box_a: 0,
  box_b: 2,
  pair_gate_m: 2,
};
const CLASS: DisagreementEntry = {
  record: { ...pair, kind: "class", score: 1, row_a: 4, row_b: 6, track_id_a: "9", track_id_b: "9", center_a: [10, 0, 0.8], match: "same_id", category_b: "truck" },
  box_a: 1,
  box_b: 3,
  pair_gate_m: 2,
};
const PRESENCE: DisagreementEntry = {
  record: {
    kind: "presence",
    time_us: 100_000,
    agent_a: "a",
    agent_b: "b",
    score: 0,
    row_a: 4,
    track_id_a: "9",
    category_a: "car",
    center_a: [10, 0, 0.8],
    listed_adjacent: "unknown",
    adjacent_time_us: [0, 200_000],
    visibility_a: null,
  },
  box_a: 1,
  box_b: null,
  pair_gate_m: null,
};
const TIMING: DisagreementEntry = {
  record: { kind: "timing", time_us: 250_000, agent_a: "b", agent_b: "a", score: 1, other_time_us: 200_000, gap_ms: 50, agent_b_has_pose: false },
  box_a: null,
  box_b: null,
  pair_gate_m: null,
};

function view(records: DisagreementEntry[], overrides: Partial<DisagreementView> = {}): DisagreementView {
  return {
    scene_id: "disagree-000",
    thresholds: { center_m: 1, yaw_deg: 15, size_m: 0.5, timing_ms: 0, match_center_m: 2, match_size_fraction: 0.5 },
    seen_by: { available: false, dataset: "unknown", field: "no recorded observer field for this scene" },
    score: 4,
    counts: {},
    id_pairs_beyond_gate: 1,
    samples: [
      { time_us: 0, score: 0 },
      { time_us: 100_000, score: 2 },
      { time_us: 200_000, score: 1 },
      { time_us: 250_000, score: 1 },
    ],
    time_us: 100_000,
    sample: null,
    records,
    records_total: records.length,
    records_omitted: 0,
    max_records: 1000,
    ...overrides,
  };
}

test("a whole answer is accepted and a partial one refused", () => {
  assert.equal(isDisagreementView(JSON.parse(JSON.stringify(view([GEOMETRY, CLASS, PRESENCE, TIMING])))), true);
  assert.equal(isDisagreementView({ ...view([]), samples: [{ time_us: 0 }] }), false);
  assert.equal(isDisagreementView({ ...view([]), records: [{ box_a: 0 }] }), false);
  assert.equal(isDisagreementView({ ...view([]), records: [{ ...GEOMETRY, record: { ...GEOMETRY.record, kind: "colour" } }] }), false);
  assert.equal(isDisagreementView({ ...view([]), records: [{ ...GEOMETRY, box_a: null }] }), false);
  assert.equal(isDisagreementView(null), false);
  const sample = { time_us: 100_000, score: 2, counts: { geometry: 1, class: 1 } };
  assert.equal(isDisagreementView(view([], { sample })), true);
  // Every field the panel prints is checked, so a partial body never reads "undefined records".
  for (const key of ["records_total", "max_records", "sample", "counts"] as const) {
    const partial: Record<string, unknown> = { ...view([]) };
    delete partial[key];
    assert.equal(isDisagreementView(partial), false, key);
  }
  assert.equal(isDisagreementView({ ...view([]), sample: { time_us: 100_000, score: 2 } }), false);
  assert.equal(isDisagreementView({ ...view([]), records_total: "4" }), false);
});

test("only the answer asked for the scene and sample on screen is shown", () => {
  const answer = { sceneId: "disagree-000", timeUs: 100_000, view: null, note: "" };
  assert.equal(answerForFrame(answer, "disagree-000", 100_000), answer);
  // A late answer for the sample or the scene just left is dropped.
  assert.equal(answerForFrame(answer, "disagree-000", 200_000), null);
  assert.equal(answerForFrame(answer, "disagree-001", 100_000), null);
  assert.equal(answerForFrame(answer, "", null), null);
  assert.equal(answerForFrame(null, "disagree-000", 100_000), null);
});

test("a failed request says what happened and what to do", () => {
  const note = disagreementFailure("scene not found");
  assert.match(note, /^Could not read the disagreement records: scene not found\. Turn Show disagreement off and on again to retry;/);
  assert.match(note, /reopen the scene/);
  assert.match(disagreementFailure("Failed to fetch."), /: Failed to fetch\. Turn/);
  assert.match(disagreementFailure(""), /: the request failed\. Turn/);
});

test("the route path is the scene's, with the id encoded", () => {
  assert.equal(disagreementPath("a b/c", 5), "/api/scenes/a%20b%2Fc/disagreement?time_us=5");
});

test("marks name the boxes of the sample on screen and nothing for another sample or scene", () => {
  const marks = disagreementMarks(view([GEOMETRY, CLASS, PRESENCE]), FRAME, () => true);
  assert.ok(marks);
  assert.deepEqual(
    marks.outlines.map((item) => [item.kind, item.box.agent_id, item.box.track_id]),
    [["geometry", "a", "7"], ["geometry", "b", "7"], ["class", "a", "9"], ["class", "b", "9"], ["presence", "a", "9"]],
  );
  assert.deepEqual(marks.places, [[10, 0, 0.8]]);
  assert.deepEqual(marks.links, [{ from: [0, 0, 0.8], to: [1.5, 0, 0.8], far: false }]);
  assert.equal(disagreementMarks(view([GEOMETRY]), { ...FRAME, time_us: 0 }, () => true), null);
  assert.equal(disagreementMarks(view([GEOMETRY]), { ...FRAME, scene_id: "other" }, () => true), null);
});

test("a hidden box loses its outline but keeps its place and link", () => {
  const marks = disagreementMarks(view([GEOMETRY, PRESENCE]), FRAME, (item) => item.agent_id !== "a");
  assert.ok(marks);
  assert.deepEqual(marks.outlines.map((item) => item.box.agent_id), ["b"]);
  assert.equal(marks.places.length, 1);
  assert.equal(marks.links.length, 1);
});

test("a box index that names another agent's box draws no outline on it", () => {
  const marks = disagreementMarks(view([{ ...GEOMETRY, box_a: 2, box_b: 0 }]), FRAME, () => true);
  assert.ok(marks);
  assert.deepEqual(marks.outlines, []);
});

test("every drawn kind has its own line style, so colour is never the only cue", () => {
  const styles = [MARK_STYLES.geometry.dash, MARK_STYLES.class.dash, MARK_STYLES.presence.dash, FAR_LINK_DASH];
  const keys = styles.map((dash) => (dash ? dash.join("/") : "solid"));
  assert.equal(new Set(keys).size, keys.length, keys.join(", "));
  const marks = disagreementMarks(view([GEOMETRY, CLASS, PRESENCE]), FRAME, () => true);
  assert.ok(marks);
  marks.links.push({ from: [50, 0, 0.8], to: [75, 0, 0.8], far: true });
  const objects = buildDisagreementObjects(marks);
  const drawn = objects.map((item) => {
    const material = item.material as THREE.LineBasicMaterial;
    const dashed = material instanceof THREE.LineDashedMaterial ? `${material.dashSize}/${material.gapSize}` : "solid";
    return `${String(item.userData.kind)} ${String(item.userData.part)} ${dashed}`;
  });
  assert.deepEqual(drawn, [
    "geometry outline solid",
    "class outline 0.6/0.3",
    "presence outline 0.1/0.2",
    "presence place 0.1/0.2",
    "geometry link solid",
    "geometry far-link 1/0.5",
  ]);
  for (const item of objects) {
    if (item.material instanceof THREE.LineDashedMaterial) assert.ok(item.geometry.getAttribute("lineDistance"));
  }
});

test("an outline is the box wire grown about its centre", () => {
  const marks = disagreementMarks(view([GEOMETRY]), FRAME, () => true);
  assert.ok(marks);
  const [outline] = buildDisagreementObjects({ ...marks, outlines: [marks.outlines[0]!], links: [] });
  const positions = outline!.geometry.getAttribute("position");
  const grow = MARK_STYLES.geometry.scale;
  assert.ok(Math.abs(positions.getX(0) - -2 * grow) < 1e-6);
  assert.ok(Math.abs(positions.getZ(1) - (0.8 + 0.8 * grow)) < 1e-6);
});

test("the mark colours read on the dark 3D view of every viewer style", () => {
  for (const [kind, style] of Object.entries(MARK_STYLES)) {
    for (const tokens of Object.values(VIEWER_STYLE_TOKENS)) {
      const ratio = contrastRatio(style.color, tokens.background);
      assert.ok(ratio >= 3, `${kind} on ${tokens.background}: ${ratio.toFixed(2)}`);
    }
  }
});

test("scored samples are the timeline's indexes of a score above 0, and the jumps step between them", () => {
  const scored = scoredIndices(view([]), [0, 100_000, 200_000, 250_000, 300_000]);
  assert.deepEqual(scored, [1, 2, 3]);
  assert.equal(neighbourScored(scored, 0, 1), 1);
  assert.equal(neighbourScored(scored, 1, 1), 2);
  assert.equal(neighbourScored(scored, 3, 1), null);
  assert.equal(neighbourScored(scored, 2, -1), 1);
  assert.equal(neighbourScored(scored, 1, -1), null);
  assert.deepEqual(scoredIndices(view([]), [5]), []); // samples the timeline does not hold are left out
});

test("each record reads in words and points at the samples it names", () => {
  const name = (id: string) => (id === "a" ? "Vehicle 1" : "Vehicle 2");
  const presence = recordText(PRESENCE, name);
  assert.match(presence.text, /^Vehicle 1 has car 9; Vehicle 2 has no box for it here\. Vehicle 2's neighbouring lists were not looked up/);
  assert.deepEqual(presence.jumps, [
    { label: "Vehicle 2's label time before", timeUs: 0 },
    { label: "Vehicle 2's label time after", timeUs: 200_000 },
  ]);
  const both = recordText({ ...PRESENCE, record: { ...PRESENCE.record, listed_adjacent: "both", adjacent_time_us: [null, 200_000] } } as DisagreementEntry, name);
  assert.match(both.text, /lists it at its label time before and at the one after\.$/);
  assert.deepEqual(both.jumps.map((jump) => jump.timeUs), [200_000]);
  assert.equal(recordText(CLASS, name).text, "Vehicle 1 labels car 9 as car; Vehicle 2 labels it truck.");
  const timing = recordText(TIMING, name);
  assert.equal(timing.text, "Vehicle 2 labels this time and Vehicle 1 does not. Vehicle 1's nearest label time is 50 ms away.");
  assert.deepEqual(timing.jumps, [{ label: "Vehicle 1's nearest label time", timeUs: 200_000 }]);
  const geometry = recordText(GEOMETRY, name);
  assert.equal(geometry.far, false);
  assert.match(geometry.text, /place car 7 1\.50 m apart, headings 0\.0° apart, size difference 0\.00 \/ 0\.00 \/ 0\.00 m; above the limit: center\.$/);
});

test("an id pair beyond its pairing gate is said to be possibly two objects", () => {
  const far: DisagreementEntry = { ...GEOMETRY, record: { ...GEOMETRY.record, center_m: 25 } as DisagreementEntry["record"] };
  assert.equal(beyondGate(far), true);
  assert.equal(beyondGate(GEOMETRY), false);
  assert.equal(beyondGate({ ...far, pair_gate_m: null }), false);
  assert.equal(beyondGate(CLASS), false);
  const text = recordText(far, (id) => id);
  assert.equal(text.far, true);
  assert.match(text.text, /share an id but are further apart than the pairing gate \(2\.00 m\): they may be two objects\.$/);
});
