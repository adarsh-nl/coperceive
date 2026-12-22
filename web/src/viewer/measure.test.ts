// SPDX-License-Identifier: Apache-2.0
/**
 * Measure tool: geometry, state rules, Tab order and the lidar point scan. Positions are
 * made-up world coordinates in metres; nothing here comes from a dataset.
 */
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import test from "node:test";
import * as THREE from "three";
import type { PickRecord } from "./inspect.ts";
import {
  MEASURE_OFF,
  PICK_TOLERANCE_PX,
  addEnd,
  advance,
  boxEnd,
  candidateKey,
  cleared,
  endAgentText,
  escaped,
  followText,
  formatMetres2,
  formatSignedMetres2,
  hintText,
  inView,
  liveMeasure,
  measure,
  nearestPointWithin,
  pickOffered,
  pointEnd,
  predictionEnd,
  resultText,
  statusText,
  stepCursor,
  sweepOwner,
  tabOrder,
  toggled,
  type MeasureState,
} from "./measure.ts";
import { viewProjection } from "./scenePick.ts";
import type { FrameBox, FrameDocument } from "./types.ts";

const POSE = { qw: 1, qx: 0, qy: 0, qz: 0, tx: 0, ty: 0, tz: 0 };
const ON: MeasureState = { ...MEASURE_OFF, active: true };

function pick(agentId: string, trackId: string | null, center: [number, number, number], index = 0): PickRecord {
  return { agentId, category: "car", trackId, center, size: [4, 2, 1.5], index };
}

function box(agentId: string, trackId: string | null, center: [number, number, number]): FrameBox {
  return { agent_id: agentId, track_id: trackId, category: "car", center, size_lwh: [4, 2, 1.5], pose: POSE, lines: [] };
}

function frame(timeUs: number, boxes: FrameBox[]): FrameDocument {
  return { scene_id: "scene-a", time_us: timeUs, agents: [], boxes, frustums: [], point_sensors: [] };
}

/** A camera 50 m above the origin looking straight down, world +Y up the screen, 1600 × 800 px. */
function topDown(): { matrix: number[]; pxPerMetre: number } {
  const camera = new THREE.PerspectiveCamera(55, 2, 0.1, 5000);
  camera.up.set(0, 1, 0);
  camera.position.set(0, 0, 50);
  camera.lookAt(0, 0, 0);
  camera.updateMatrixWorld();
  camera.updateProjectionMatrix();
  return { matrix: viewProjection(camera), pxPerMetre: 400 / (50 * Math.tan((27.5 * Math.PI) / 180)) };
}

test("T1: known points give known distances, and B − A keeps its sign", () => {
  assert.deepEqual(measure([0, 0, 0], [3, 4, 0]), { distance3d: 5, ground: 5, height: 0 });
  const up = measure([1, 1, 1], [3.4, 2.8, 2.25]); // a 12-5-13 triangle scaled by a quarter, on a 3-4-5 base
  assert.ok(Math.abs(up.ground - 3) < 1e-12 && Math.abs(up.distance3d - 3.25) < 1e-12 && Math.abs(up.height - 1.25) < 1e-12);
  const down = measure([3.4, 2.8, 2.25], [1, 1, 1]);
  assert.ok(Math.abs(down.height + 1.25) < 1e-12 && Math.abs(down.distance3d - 3.25) < 1e-12);
  assert.deepEqual(measure([7, -2, 0.5], [7, -2, 0.5]), { distance3d: 0, ground: 0, height: 0 });
  assert.deepEqual(measure([0, 0, 0], [0, 0, 2]), { distance3d: 2, ground: 0, height: 2 }); // straight up: no ground distance
});

test("T1: numbers are written in metres with two decimals", () => {
  assert.equal(formatMetres2(5), "5.00 m");
  assert.equal(formatMetres2(3.254), "3.25 m");
  assert.equal(formatMetres2(0), "0.00 m");
  assert.equal(formatSignedMetres2(1.25), "+1.25 m");
  assert.equal(formatSignedMetres2(-1.25), "−1.25 m");
  assert.equal(formatSignedMetres2(0), "0.00 m");
  assert.equal(formatSignedMetres2(-0.004), "0.00 m"); // rounds to zero: no sign
});

test("the first pick is end A, the second end B, and a third starts a new measurement", () => {
  assert.equal(addEnd(MEASURE_OFF, pointEnd([0, 0, 0], null), 0), MEASURE_OFF); // measure mode is off: nothing is picked
  const first = addEnd(ON, boxEnd(pick("v1", "7", [0, 0, 0])), 100);
  assert.equal(first.a?.what, "car 7");
  assert.equal(first.b, null);
  const second = addEnd(first, boxEnd(pick("v1", "8", [3, 4, 0])), 100);
  assert.equal(second.a?.what, "car 7");
  assert.equal(second.b?.what, "car 8");
  const third = addEnd(second, pointEnd([9, 9, 9], "v1"), 100);
  assert.equal(third.a?.what, "lidar point");
  assert.equal(third.b, null);
});

test("an end knows its agent and whether it has a track", () => {
  const tracked = boxEnd(pick("v1", "7", [1, 2, 3]));
  assert.deepEqual(tracked, { kind: "box", world: [1, 2, 3], agentId: "v1", what: "car 7", trackId: "7" });
  assert.equal(boxEnd(pick("v1", null, [1, 2, 3])).trackId, null);
  assert.equal(boxEnd(pick("v1", null, [1, 2, 3])).what, "car");
  const row = { kind: "prediction", agent_id: "v2", category: "truck", cx: 4, cy: 5, cz: 6 };
  assert.deepEqual(predictionEnd(row), {
    kind: "prediction",
    world: [4, 5, 6],
    agentId: "v2",
    what: "truck (prediction)",
    trackId: null,
  });
  assert.equal(predictionEnd({ ...row, kind: "gt" }).what, "truck (ground truth of the run)");
  const names = new Map([["v1", "Vehicle 1"]]);
  assert.equal(endAgentText(tracked, names), "Annotated by Vehicle 1");
  assert.equal(endAgentText(pointEnd([0, 0, 0], "v1"), names), "Lidar of Vehicle 1");
  assert.equal(endAgentText(predictionEnd(row), names), "Output of v2"); // no display name: the raw id
  assert.equal(endAgentText(pointEnd([0, 0, 0], null), names), "Agent unknown");
});

test("a merged cloud's point index maps back to the agent whose sweep holds it", () => {
  const sweeps = [
    { agentId: "v1", points: 3 },
    { agentId: "uav", points: 0 },
    { agentId: "rsu", points: 2 },
  ];
  assert.deepEqual([0, 2, 3, 4, 5].map((index) => sweepOwner(sweeps, index)), ["v1", "v1", "rsu", "rsu", null]);
  assert.equal(sweepOwner(undefined, 0), null);
});

test("T3: two tracked boxes are followed across a time change, with the numbers of the new sample", () => {
  let state = addEnd(ON, boxEnd(pick("v1", "7", [6, -1.8, 0.75])), 0);
  state = addEnd(state, boxEnd(pick("v1", "8", [10.8, 1.8, 3.25])), 0);
  assert.match(followText(state), /^Both ends are tracked boxes/);
  const later = frame(100_000, [box("v1", "8", [16.6, 5.4, 5.75]), box("v1", "7", [7, -1.8, 0.75])]);
  const kept = advance(state, later.time_us);
  assert.deepEqual(kept, { ...state, announce: false }); // nothing is cleared; only the read-once flag of the pick goes
  assert.equal(advance(kept, later.time_us), kept); // the same sample again: the same object, so nothing re-renders
  assert.equal(advance(kept, 200_000), kept); // and so at every later sample of playback
  const view = liveMeasure(kept, later);
  assert.deepEqual(view.a, [7, -1.8, 0.75]);
  assert.deepEqual(view.b, [16.6, 5.4, 5.75]);
  assert.equal(formatMetres2(view.result!.distance3d), "13.00 m");
  assert.equal(formatMetres2(view.result!.ground), "12.00 m");
  assert.equal(formatSignedMetres2(view.result!.height), "+5.00 m");
  assert.equal(view.missing, "");
});

test("T3: a tracked end is found by its track id only, never by its place in the frame", () => {
  let state = addEnd(ON, boxEnd(pick("v1", "7", [0, 0, 0], 0)), 0);
  state = addEnd(state, boxEnd(pick("v1", "8", [3, 4, 0], 1)), 0);
  // Track 7 has no box at the next sample; another box of the same agent now sits at index 0.
  const later = frame(100_000, [box("v1", "9", [50, 50, 0]), box("v1", "8", [3, 4, 0])]);
  const view = liveMeasure(advance(state, later.time_us), later);
  assert.equal(view.a, null);
  assert.equal(view.result, null);
  assert.equal(view.missing, "End A (car 7) has no box at this sample. The numbers return when it does.");
  const back = liveMeasure(state, frame(200_000, [box("v1", "7", [0, 0, 0]), box("v1", "8", [0, 0, 2])]));
  assert.equal(back.result?.distance3d, 2); // the measurement was kept and returns with the track
});

test("T3: an end without a track is cleared when the time changes, and the note says which end", () => {
  let state = addEnd(ON, boxEnd(pick("v1", "7", [0, 0, 0])), 0);
  state = addEnd(state, pointEnd([3, 4, 0], "v1"), 0);
  assert.equal(
    followText(state),
    "Fixed to this sample: it is cleared when the time changes, because end B (lidar point) has no track.",
  );
  assert.equal(advance(state, 0), state); // the same sample: kept
  const after = advance(state, 100_000);
  assert.equal(after.a, null);
  assert.equal(after.b, null);
  assert.equal(after.active, true);
  assert.equal(
    after.note,
    "Measurement cleared because the time changed: end B (lidar point) has no track to follow.",
  );
  // A box without a track id counts as untracked too, alone or as either end.
  const untrackedBox = addEnd(ON, boxEnd(pick("v1", null, [0, 0, 0])), 0);
  assert.match(followText(untrackedBox), /because end A \(car\) has no track\.$/);
  assert.match(advance(untrackedBox, 100_000).note, /end A \(car\) has no track to follow\.$/);
  // A lone tracked end waits for end B across time changes.
  const lone = addEnd(ON, boxEnd(pick("v1", "7", [0, 0, 0])), 0);
  assert.equal(advance(lone, 100_000), lone);
  assert.equal(followText(lone), "End A is a tracked box and follows its track as the time changes.");
  // The next pick removes the note.
  assert.equal(addEnd(after, pointEnd([1, 1, 1], null), 100_000).note, "");
});

test("the status is one sentence: a missing box, else the follow rule, else why the measurement went", () => {
  assert.equal(statusText(ON, liveMeasure(ON, null)), "");
  let state = addEnd(ON, boxEnd(pick("v1", "7", [0, 0, 0])), 0);
  state = addEnd(state, boxEnd(pick("v1", "8", [3, 4, 0])), 0);
  assert.equal(statusText(state, liveMeasure(state, null)), followText(state));
  const gap = liveMeasure(state, frame(100_000, [box("v1", "7", [0, 0, 0])]));
  assert.equal(statusText(state, gap), "End B (car 8) has no box at this sample. The numbers return when it does.");
  const loose = advance(addEnd(ON, pointEnd([0, 0, 0], "v1"), 0), 100_000);
  assert.equal(statusText(loose, liveMeasure(loose, null)), loose.note);
  assert.match(loose.note, /^Measurement cleared because the time changed/);
});

test("the result is read out once: from the pick of end B until the time changes", () => {
  const one = addEnd(ON, boxEnd(pick("v1", "7", [6, -1.8, 0.75])), 0);
  assert.equal(one.announce, false); // one end is not a result
  const two = addEnd(one, boxEnd(pick("v1", "8", [10.8, 1.8, 3.25])), 0);
  assert.equal(two.announce, true);
  assert.equal(
    resultText(liveMeasure(two, null).result!),
    "3D distance 6.50 m, ground distance 6.00 m, height difference +2.50 m.",
  );
  assert.equal(advance(two, 0), two); // the sample of the pick, drawn again: still to be read
  assert.equal(advance(two, 100_000).announce, false); // playback does not read the numbers at every sample
  assert.equal(addEnd(two, pointEnd([0, 0, 0], null), 0).announce, false); // a third pick starts over
  assert.equal(cleared(two).announce, false);
});

test("a pick at a later sample first drops an untracked end left from the earlier one", () => {
  const stale = addEnd(ON, pointEnd([0, 0, 0], "v1"), 0);
  const next = addEnd(stale, pointEnd([5, 5, 5], "v1"), 100_000);
  assert.deepEqual(next.a?.world, [5, 5, 5]); // the new pick is end A of a new measurement, not end B of a stale one
  assert.equal(next.b, null);
  assert.equal(next.timeUs, 100_000);
});

test("T4: Esc clears the measurement first, then leaves measure mode, and is not ours when the mode is off", () => {
  assert.equal(escaped(MEASURE_OFF), null);
  let state = addEnd(ON, boxEnd(pick("v1", "7", [0, 0, 0])), 0);
  state = addEnd(state, boxEnd(pick("v1", "8", [3, 4, 0])), 0);
  const once = escaped(state);
  assert.deepEqual(once, ON); // cleared, still measuring
  assert.equal(escaped(once!), MEASURE_OFF); // nothing left to clear: the mode ends
  const offered = { ...ON, cursor: { key: "v1|id|7", what: "car 7", agentId: "v1", at: 1, of: 2, timeUs: 0 } };
  assert.deepEqual(escaped(offered), ON); // a box offered by Tab is cleared like an end
});

test("the button toggles the mode and a second press clears everything", () => {
  const on = toggled(MEASURE_OFF);
  assert.deepEqual(on, ON);
  assert.equal(toggled(addEnd(on, pointEnd([0, 0, 0], null), 0)), MEASURE_OFF);
  assert.equal(cleared(ON), ON); // nothing to clear: the same object, so no redraw
  assert.equal(hintText(ON), "Click a box or a lidar point to set end A.");
  const one = addEnd(ON, pointEnd([0, 0, 0], null), 0);
  assert.equal(hintText(one), "Click a box or a lidar point to set end B.");
  assert.equal(hintText(addEnd(one, pointEnd([1, 0, 0], null), 0)), "Click a box or a lidar point to start a new measurement.");
  assert.equal(followText(ON), "");
});

test("R3: Tab order is by agent, then track id, then frame order, for boxes in view only", () => {
  const { matrix } = topDown();
  const picks = [
    pick("rsu", "3", [0, 0, 0], 0),
    pick("v1", null, [1, 1, 0], 1),
    pick("v1", "10", [2, 2, 0], 2),
    pick("v1", "9", [3, 3, 0], 3),
    pick("v1", "lead", [4, 4, 0], 4),
    pick("v1", "2", [900, 0, 0], 5), // far outside the view
    pick("v1", null, [5, 5, 0], 6),
    pick("ghost", "1", [6, 6, 0], 7), // an agent the scene summary does not list
    pick("v1", "4", [0, 0, 80], 8), // behind the camera
  ];
  const order = tabOrder(picks, ["v1", "rsu"], matrix).map(candidateKey);
  assert.deepEqual(order, ["v1|id|9", "v1|id|10", "v1|id|lead", "v1|#1", "v1|#6", "rsu|id|3", "ghost|id|1"]);
  // A small camera move keeps the order: it depends on the view only through which boxes are in it.
  const camera = new THREE.PerspectiveCamera(55, 2, 0.1, 5000);
  camera.up.set(0, 1, 0);
  camera.position.set(1.5, -0.5, 48);
  camera.lookAt(1, 0, 0);
  camera.updateMatrixWorld();
  camera.updateProjectionMatrix();
  assert.deepEqual(tabOrder(picks, ["v1", "rsu"], viewProjection(camera)).map(candidateKey), order);
  assert.equal(inView(matrix, [0, 0, 0]), true);
  assert.equal(inView(matrix, [900, 0, 0]), false);
  assert.equal(inView(matrix, [0, 0, 80]), false);
});

test("R3: Tab steps forward and Shift+Tab back; the cycle ends at either end, so the keyboard can leave the 3D view", () => {
  const order = [pick("v1", "7", [0, 0, 0], 0), pick("v1", "8", [1, 0, 0], 1), pick("v1", null, [2, 0, 0], 2)];
  const first = stepCursor(order, null, 1, 0);
  assert.deepEqual(first, { key: "v1|id|7", what: "car 7", agentId: "v1", at: 1, of: 3, timeUs: 0 });
  const second = stepCursor(order, first, 1, 0);
  assert.equal(second?.key, "v1|id|8");
  const third = stepCursor(order, second, 1, 100_000);
  assert.deepEqual(third, { key: "v1|#2", what: "car", agentId: "v1", at: 3, of: 3, timeUs: 100_000 });
  assert.equal(stepCursor(order, third, -1, 0)?.key, "v1|id|8");
  // Null means the key is not used: the offer goes and focus moves on, with the measurement kept.
  assert.equal(stepCursor(order, third, 1, 0), null); // Tab after the last box
  assert.equal(stepCursor(order, first, -1, 0), null); // Shift+Tab before the first box
  assert.equal(stepCursor(order, null, -1, 0), null); // Shift+Tab with nothing offered
  const vanished = { ...first!, key: "v1|id|gone" };
  assert.equal(stepCursor(order, vanished, 1, 0)?.key, "v1|id|7"); // a vanished box restarts the cycle
  assert.equal(stepCursor(order, vanished, -1, 0), null);
  assert.equal(stepCursor([], first, 1, 0), null); // no box in view
  assert.equal(stepCursor([], null, 1, 0), null);
});

test("an offered box does not outlive its sample, and Enter picks it only while it is still in view", () => {
  const order = [pick("v1", "7", [0, 0, 0], 0), pick("v1", null, [1, 0, 0], 1)];
  const offered: MeasureState = { ...ON, cursor: stepCursor(order, stepCursor(order, null, 1, 0), 1, 0) };
  assert.equal(offered.cursor?.key, "v1|#1"); // the box without a track id: its key is its place in the sample
  assert.equal(advance(offered, 0), offered); // the sample it was offered at: still on offer
  const later = advance(offered, 100_000);
  assert.equal(later.cursor, null); // another box may have that place at the next sample
  assert.equal(later.active, true);
  // A measurement that follows its tracks keeps its ends; only the offer goes.
  let tracked = addEnd(ON, boxEnd(pick("v1", "7", [0, 0, 0])), 0);
  tracked = addEnd(tracked, boxEnd(pick("v1", "8", [3, 4, 0])), 0);
  const moved = advance({ ...tracked, cursor: offered.cursor }, 100_000);
  assert.equal(moved.cursor, null);
  assert.equal(moved.a?.what, "car 7");
  assert.equal(moved.b?.what, "car 8");
  // Enter picks the offered box as the next end.
  const picked = pickOffered(offered, order, 0);
  assert.equal(picked.a?.what, "car");
  assert.deepEqual(picked.a?.world, [1, 0, 0]);
  // The camera moved and the offered box left the view: Enter picks nothing and the offer is dropped.
  const gone = pickOffered(offered, [order[0]!], 0);
  assert.equal(gone.a, null);
  assert.equal(gone.cursor, null);
  assert.equal(pickOffered(ON, order, 0), ON); // nothing offered: nothing happens
});

test("a click picks the lidar point drawn nearest to it, within 8 px and never beyond", () => {
  const { matrix, pxPerMetre } = topDown();
  const metres = (px: number) => px / pxPerMetre;
  // Point 0 at the screen centre (800, 400); point 1 six pixels to its right; point 2 far away.
  const cloud = new Float32Array([0, 0, 0, metres(6), 0, 0, 40, 20, 0]);
  const at = (x: number, y: number) => nearestPointWithin(cloud, matrix, 1600, 800, x, y);
  assert.equal(PICK_TOLERANCE_PX, 8);
  assert.equal(at(800, 400)?.index, 0);
  assert.equal(at(804.5, 400)?.index, 1); // 4.5 px from point 0, 1.5 px from point 1
  assert.equal(at(797, 404)?.index, 0); // 5 px away: within reach
  assert.ok(Math.abs(at(797, 404)!.distancePx - 5) < 1e-3);
  assert.equal(at(792.5, 400)?.index, 0); // 7.5 px
  assert.equal(at(791.5, 400), null); // 8.5 px: out of reach
  assert.equal(at(800, 409), null);
  assert.equal(at(200, 100), null);
  // The hit is the point's world position, not a screen position.
  const hit = at(806, 400)!;
  assert.deepEqual(hit.world, [cloud[3], 0, 0]);
  assert.equal(nearestPointWithin(new Float32Array(0), matrix, 1600, 800, 800, 400), null);
});

test("points at the same spot on screen resolve to the one closest to the viewer, and points behind the viewer are ignored", () => {
  const { matrix } = topDown();
  // On the view axis: on the ground, 10 m up (closer to the camera at 50 m), and behind the camera.
  const cloud = new Float32Array([0, 0, 0, 0, 0, 10, 0, 0, 70]);
  assert.equal(nearestPointWithin(cloud, matrix, 1600, 800, 800, 400)?.index, 1);
  assert.equal(nearestPointWithin(cloud, matrix, 1600, 800, 803, 400)?.index, 1);
  assert.equal(nearestPointWithin(new Float32Array([0, 0, 70]), matrix, 1600, 800, 800, 400), null);
});

test("one click's scan of a cloud of real scale finds the point and reports how long it took", (t) => {
  // ADR 0020 sizes a real sample at 4 agents × about 160,000 points.
  const count = 640_000;
  const cloud = new Float32Array(count * 3);
  let seed = 12345;
  const next = () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 4294967296;
  };
  for (let index = 0; index < count; index += 1) {
    cloud[index * 3] = (next() - 0.5) * 160;
    cloud[index * 3 + 1] = (next() - 0.5) * 80;
    cloud[index * 3 + 2] = next() * 5;
  }
  // One point above all the others, drawn exactly where the click lands: it must be the hit.
  const { matrix, pxPerMetre } = topDown();
  const scale = (50 - 20) / 50; // a point 20 m up is nearer the camera, so it lands farther from the centre
  const planted = 123_456;
  cloud.set([(100 / pxPerMetre) * scale, (-50 / pxPerMetre) * scale, 20], planted * 3);
  nearestPointWithin(cloud, matrix, 1600, 800, 900, 450); // warm up
  const runs: number[] = [];
  let hit = null;
  for (let run = 0; run < 7; run += 1) {
    const started = performance.now();
    hit = nearestPointWithin(cloud, matrix, 1600, 800, 900, 450);
    runs.push(performance.now() - started);
  }
  runs.sort((a, b) => a - b);
  const median = runs[3]!;
  t.diagnostic(`nearestPointWithin over ${count} points: median ${median.toFixed(2)} ms, worst ${runs[6]!.toFixed(2)} ms of 7 runs`);
  assert.equal(hit?.index, planted);
  assert.ok(hit!.distancePx < 0.5, `planted point is ${hit!.distancePx} px from the click`);
  // The budget is one 16 ms frame; the diagnostic line carries the measured figure. This bound is
  // loose on purpose (test files run in parallel on shared CI cores): it catches a slow path, not a regression of a millisecond.
  assert.ok(median < 250, `one scan took ${median} ms`);
});

test("R2: the viewer constructs one ray-caster, in one place, and ray-casts only in scenePick.ts", () => {
  const folder = new URL("./", import.meta.url);
  const sources = readdirSync(folder).filter((name) => /\.tsx?$/.test(name) && !name.endsWith(".test.ts"));
  const constructed: string[] = [];
  const casting: string[] = [];
  for (const name of sources) {
    const text = readFileSync(new URL(name, folder), "utf-8");
    constructed.push(...Array.from(text.matchAll(/new\s+(?:THREE\.)?Raycaster\b/g), () => name));
    if (/\.intersectObjects?\(/.test(text)) {
      casting.push(name);
    }
  }
  assert.deepEqual(constructed, ["Viewer.tsx"]);
  assert.deepEqual(casting, ["scenePick.ts"]);
  const viewer = readFileSync(new URL("Viewer.tsx", folder), "utf-8");
  assert.equal(viewer.match(/\bpickScene\(/g)?.length, 1); // one pick, used by selecting and measuring
});
