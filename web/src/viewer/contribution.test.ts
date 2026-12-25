// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import * as THREE from "three";
import { FAR_LINK_DASH, MARK_STYLES, buildDisagreementObjects } from "./disagreement.ts";
import { STATUS_STYLES } from "./predictionLayer.ts";
import {
  CHANGE_STYLES,
  DOUBLE_STEP,
  buildContributionObjects,
  changeBox,
  changeText,
  contributionCsvName,
  contributionCsvPath,
  contributionFailure,
  contributionFramePath,
  contributionPath,
  isContributionFrame,
  isContributionView,
  neighbourChange,
  shownNumber,
  type ContributionBox,
  type ContributionChange,
  type ContributionFrame,
  type ContributionMetrics,
  type ContributionView,
} from "./contribution.ts";
import { contrastRatio, VIEWER_STYLE_TOKENS } from "./viewerStyle.ts";

// The route's answers for tests/contribution_fixture.py, by hand: 4 m x 2 m x 1.5 m cars,
// each drawn by its four upright edges.
function box(x: number, y: number): ContributionBox {
  const lines: number[] = [];
  for (const [dx, dy] of [[-2, -1], [2, -1], [2, 1], [-2, 1]] as const) lines.push(x + dx, y + dy, -0.75, x + dx, y + dy, 0.75);
  return { center: [x, y, 0], size_lwh: [4, 2, 1.5], pose: { qw: 1, qx: 0, qy: 0, qz: 0, tx: x, ty: y, tz: 0 }, lines };
}

const metrics = (tp: number, ap: number): ContributionMetrics => ({ tp, fp: 1, miss: 0, precision: 0.5, recall: 1, ap: { "0.5": ap, "0.7": null } });
const terms = { frames_with_agent: 2, net_detections: 2, measure: 1, counts: { kept: 5, moved: 1, lost: 1, gained: 1, changed_without_agent: 0 } };
const sides = { all: metrics(6, 0.9), without: metrics(5, 0.7), difference: metrics(1, 0.2) };
const VIEW: ContributionView = {
  clean_run: "clean",
  scene_id: "hand",
  evaluation: { protocol: "ranking per_frame", preset: null, thresholds: [0.5, 0.7], display_threshold: 0.5 },
  moved_m: 0.5,
  difference: "all minus without",
  measure: { name: "net detections added", unit: "detections per frame", formula: "((TP_all - TP_without) - (FP_all - FP_without)) / |F|" },
  agents: [
    {
      ...terms,
      ...sides,
      agent_id: "car-b",
      run: "clean-without-car-b",
      scene: { ego: "ego", outputs: [{ ...terms, ...sides, agent_id: "ego", source: "fused", ego_result: true, frames: 2 }] },
      not_run: null,
      change_times_us: [0],
    },
  ],
};

function change(kind: ContributionChange["change"], all: ContributionBox | null, without: ContributionBox | null): ContributionChange {
  return {
    output_agent_id: "ego",
    source: "fused",
    time_us: 0,
    category: "car",
    change: kind,
    agent_present: true,
    row_all: all ? 1 : null,
    row_without: without ? 2 : null,
    score_all: all ? 0.8 : null,
    score_without: without ? 0.5 : null,
    status_all: all ? "tp" : null,
    status_without: without ? "fp" : null,
    shift_m: all && without ? 1 : null,
    box_all: all,
    box_without: without,
  };
}

const FRAME: ContributionFrame = {
  clean_run: "clean",
  agent_id: "car-b",
  run: "clean-without-car-b",
  scene_id: "hand",
  time_us: 0,
  changes: [change("moved", box(30, 0), box(31, 0)), change("lost", box(20, 0), null), change("gained", null, box(0, -50))],
};

test("a whole answer is accepted and a partial one refused", () => {
  assert.ok(isContributionView(VIEW));
  assert.ok(isContributionFrame(FRAME));
  const copy = () => JSON.parse(JSON.stringify(VIEW)) as Record<string, unknown> & ContributionView;
  const noMeasure = copy() as Record<string, unknown>;
  delete noMeasure.measure;
  assert.equal(isContributionView(noMeasure), false);
  const noCount = copy();
  delete (noCount.agents[0]!.counts as Partial<Record<string, number>>).gained;
  assert.equal(isContributionView(noCount), false);
  const badOutput = copy();
  (badOutput.agents[0]!.scene!.outputs[0] as unknown as Record<string, unknown>).ego_result = "yes";
  assert.equal(isContributionView(badOutput), false);
  const badChange = JSON.parse(JSON.stringify(FRAME)) as ContributionFrame;
  (badChange.changes[0] as unknown as Record<string, unknown>).change = "swapped";
  assert.equal(isContributionFrame(badChange), false);
  assert.equal(isContributionFrame({ ...FRAME, changes: [{ ...FRAME.changes[0], box_all: { center: [1, 2] } }] }), false);
});

test("the paths carry the run, the agent and the sample, encoded", () => {
  assert.equal(contributionPath("a b", "run/1"), "/api/scenes/a%20b/contribution?run_id=run%2F1");
  assert.equal(
    contributionFramePath("hand", "clean", "car&b", 100_000),
    "/api/scenes/hand/contribution/frame?run_id=clean&agent_id=car%26b&time_us=100000",
  );
  assert.equal(contributionCsvPath("clean run"), "/api/runs/clean%20run/contribution.csv");
  assert.equal(contributionCsvName("clean run:ü"), "contribution-clean_run_.csv");
});

test("a failed request says what happened and what to do", () => {
  const text = contributionFailure("run 'x' has no contribution document; write it with `coperceive eval contribution report x`.");
  assert.match(text, /^Could not read the agent contribution: run 'x' has no contribution document; write it with/);
  assert.match(text, /Then turn Show agent contribution off and on again\.$/);
  assert.match(contributionFailure("  "), /the request failed/);
});

test("each change has its own line pattern and a moved box its arrow, so colour is never the only cue", () => {
  const patterns = Object.values(CHANGE_STYLES).map((style) => (style.dash ? style.dash.join("/") : "solid"));
  assert.equal(new Set(patterns).size, patterns.length, patterns.join(", "));
  const objects = buildContributionObjects({ ...FRAME, changes: [...FRAME.changes, change("kept", box(10, 0), box(10.2, 0))] });
  const drawn = objects.map((item) => {
    const material = item.material as THREE.LineBasicMaterial;
    const dashed = material instanceof THREE.LineDashedMaterial ? `${material.dashSize}/${material.gapSize}` : "solid";
    return `${String(item.userData.change)} ${String(item.userData.part)} ${dashed} ${item.geometry.getAttribute("position").count}`;
  });
  // This test's box wire is its four upright edges, 8 vertices, and every outline is double:
  // a paired change has 2 boxes x 2 outlines, a lost or gained change 1 box x 2 outlines. The
  // moved link is its line plus the two strokes of its arrow head.
  assert.deepEqual(drawn, [
    "kept outline 0.3/0.3 32",
    "moved outline solid 32",
    "lost outline 0.9/0.3 16",
    "gained outline 0.08/0.24 16",
    "moved link solid 6",
  ]);
  const link = objects[4]!.geometry.getAttribute("position");
  assert.deepEqual([link.getX(0), link.getX(1)], [30, 31]);
  // The head sits at the box without the agent (x = 31) and points back towards x = 30.
  for (const index of [2, 4]) assert.equal(link.getX(index), 31);
  const tip = 31 - 0.6 * Math.cos(Math.PI / 6);
  assert.ok(Math.abs(link.getX(3) - tip) < 1e-5 && Math.abs(link.getX(5) - tip) < 1e-5);
  assert.ok(Math.abs(Math.abs(link.getY(3)) - 0.3) < 1e-5 && Math.abs(link.getY(3) + link.getY(5)) < 1e-5);
  for (const item of objects) {
    if (item.material instanceof THREE.LineDashedMaterial) assert.ok(item.geometry.getAttribute("lineDistance"));
  }
  assert.deepEqual(buildContributionObjects({ ...FRAME, changes: [] }), []);
});

test("no change mark looks like a disagreement mark or a prediction wire, which can be on screen with it", () => {
  // Every other mark is a single outline; every change is a double one. On top of that no
  // dash of a change is a dash of the others, solid aside.
  const others = [
    ...Object.values(MARK_STYLES).map((style) => style.dash),
    FAR_LINK_DASH,
    ...Object.values(STATUS_STYLES).map((style) => style.dash),
  ].flatMap((dash) => (dash ? [dash.join("/")] : []));
  for (const [kind, style] of Object.entries(CHANGE_STYLES)) {
    if (style.dash) assert.ok(!others.includes(style.dash.join("/")), `${kind} ${style.dash.join("/")} is in ${others.join(", ")}`);
  }
  for (const item of FRAME.changes) {
    const [outline] = buildContributionObjects({ ...FRAME, changes: [item] });
    const boxes = [item.box_all, item.box_without].filter((side): side is ContributionBox => side !== null);
    const single = boxes.reduce((sum, side) => sum + side.lines.length / 3, 0);
    assert.equal(outline!.geometry.getAttribute("position").count, 2 * single, item.change);
  }
  assert.ok(DOUBLE_STEP > 0);
  // The disagreement's link of a pair is a bare line; the moved link carries an arrow head.
  const [geometryLink] = buildDisagreementObjects({ outlines: [], places: [], links: [{ from: [30, 0, 0], to: [31, 0, 0], far: false }] });
  const movedLink = buildContributionObjects({ ...FRAME, changes: [FRAME.changes[0]!] }).find((item) => item.userData.part === "link");
  assert.equal(geometryLink!.geometry.getAttribute("position").count, 2);
  assert.equal(movedLink!.geometry.getAttribute("position").count, 6);
});

test("an outline is the box wire grown about its centre, and the box of a gained change is the other run's", () => {
  const [outline] = buildContributionObjects({ ...FRAME, changes: [FRAME.changes[1]!] });
  const positions = outline!.geometry.getAttribute("position");
  const grow = CHANGE_STYLES.lost.scale;
  assert.ok(Math.abs(positions.getX(0) - (20 - 2 * grow)) < 1e-6);
  assert.ok(Math.abs(positions.getZ(1) - 0.75 * grow) < 1e-6);
  assert.deepEqual(changeBox(FRAME.changes[2]!)?.center, [0, -50, 0]);
  assert.deepEqual(changeBox(FRAME.changes[0]!)?.center, [30, 0, 0]);
});

test("the change colours read on the dark 3D view of every viewer style", () => {
  for (const [kind, style] of Object.entries(CHANGE_STYLES)) {
    for (const tokens of Object.values(VIEWER_STYLE_TOKENS)) {
      const ratio = contrastRatio(style.color, tokens.background);
      assert.ok(ratio >= 3, `${kind} on ${tokens.background}: ${ratio.toFixed(2)}`);
    }
  }
});

test("the jumps step between the samples with a change", () => {
  const times = [0, 200_000, 500_000];
  assert.equal(neighbourChange(times, 200_000, 1), 500_000);
  assert.equal(neighbourChange(times, 200_000, -1), 0);
  assert.equal(neighbourChange(times, 100_000, 1), 200_000);
  assert.equal(neighbourChange(times, 500_000, 1), null);
  assert.equal(neighbourChange(times, 0, -1), null);
  assert.equal(neighbourChange(times, null, 1), null);
});

test("table numbers and list rows read as the document has them", () => {
  assert.equal(shownNumber(2), "2");
  assert.equal(shownNumber(-1), "-1");
  assert.equal(shownNumber(0.238095238), "0.238");
  assert.equal(shownNumber(null), "—");
  const name = (id: string) => (id === "ego" ? "Ego car" : id);
  assert.equal(
    changeText(FRAME.changes[0]!, name),
    "car of Ego car fused, 1.00 m apart, with every agent: tp (score 0.80); without: fp (score 0.50).",
  );
  const late = { ...FRAME.changes[1]!, agent_present: false };
  assert.equal(
    changeText(late, name),
    "car of Ego car fused, with every agent: tp (score 0.80); without: none. The agent was not left out at this sample: both runs got the same input here.",
  );
});
