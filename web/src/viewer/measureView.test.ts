// SPDX-License-Identifier: Apache-2.0
/**
 * What the measure tool shows: the Measure card's text, and the line, markers and Tab
 * outline it puts in the 3D scene. Names and positions are made up.
 */
import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import * as THREE from "three";
import type { PickRecord } from "./inspect.ts";
import { MEASURE_OFF, addEnd, advance, boxEnd, liveMeasure, pointEnd, type MeasureState } from "./measure.ts";

const dom = new JSDOM("<!doctype html><html><body></body></html>");
const globals = globalThis as unknown as Record<string, unknown>;
globals.window = dom.window;
globals.document = dom.window.document;
globals.Element = dom.window.Element;
globals.HTMLElement = dom.window.HTMLElement;

const { createElement } = await import("react");
const { renderToStaticMarkup } = await import("react-dom/server");
const { MEASURE_HINT_ID, MeasurePanel, MeasureStageNote } = await import("./MeasurePanel.tsx");
const { createMeasureLayer } = await import("./measureLayer.ts");

const ON: MeasureState = { ...MEASURE_OFF, active: true };
const NAMES = new Map([
  ["v1", "Vehicle 1"],
  ["rsu", "RSU 1"],
]);

function pick(agentId: string, trackId: string | null, center: [number, number, number]): PickRecord {
  return { agentId, category: "car", trackId, center, size: [4, 2, 1.5], index: 0 };
}

function cardElement(state: MeasureState, worldFrame = "ENU"): HTMLElement {
  const markup = renderToStaticMarkup(
    createElement(MeasurePanel, {
      state,
      view: liveMeasure(state, null),
      names: NAMES,
      worldFrame,
      onClear: () => undefined,
    }),
  );
  const host = dom.window.document.createElement("div");
  host.innerHTML = markup;
  return host;
}

function card(state: MeasureState, worldFrame = "ENU"): string {
  return cardElement(state, worldFrame).textContent ?? "";
}

/** The text of each live region of the card, in document order. */
function regions(state: MeasureState): string[] {
  return Array.from(cardElement(state).querySelectorAll('[role="status"]'), (region) => region.textContent ?? "");
}

test("R4: the card states the unit and the frame, with and without a measurement", () => {
  assert.match(card(ON), /Distances are in metres, world frame \(ENU\)\./);
  assert.match(card(ON, ""), /Distances are in metres, world frame\./);
  const empty = card(ON);
  assert.match(empty, /End A: not picked yet/);
  assert.match(empty, /End B: not picked yet/);
  assert.match(empty, /3D distance—/);
  assert.match(empty, /Click a box or a lidar point to set end A\./);
  assert.doesNotMatch(empty, /Clear/);
});

test("the card names each end and its agent, and shows the three numbers with two decimals", () => {
  let state = addEnd(ON, boxEnd(pick("v1", "7", [6, -1.8, 0.75])), 0);
  state = addEnd(state, boxEnd(pick("rsu", "8", [10.8, 1.8, 3.25])), 0);
  const text = card(state);
  assert.match(text, /End A: car 7 · Annotated by Vehicle 1/);
  assert.match(text, /End B: car 8 · Annotated by RSU 1/);
  assert.match(text, /3D distance6\.50 m/);
  assert.match(text, /Ground distance \(XY\)6\.00 m/);
  assert.match(text, /Height difference \(B − A\)\+2\.50 m/);
  assert.match(text, /Both ends are tracked boxes, so the measurement follows them as the time changes\./);
  assert.match(text, /Clear/);
  const reversed = addEnd(addEnd(ON, boxEnd(pick("rsu", "8", [10.8, 1.8, 3.25])), 0), boxEnd(pick("v1", "7", [6, -1.8, 0.75])), 0);
  assert.match(card(reversed), /Height difference \(B − A\)−2\.50 m/);
});

test("the card says when a measurement is fixed to its sample, and why it was cleared", () => {
  let state = addEnd(ON, boxEnd(pick("v1", "7", [0, 0, 0])), 0);
  state = addEnd(state, pointEnd([3, 4, 0], "v1"), 0);
  const fixed = card(state);
  assert.match(fixed, /End B: lidar point · Lidar of Vehicle 1/);
  assert.match(fixed, /3D distance5\.00 m/);
  assert.match(fixed, /Fixed to this sample: it is cleared when the time changes, because end B \(lidar point\) has no track\./);
  const cleared = card(advance(state, 100_000));
  assert.match(cleared, /Measurement cleared because the time changed: end B \(lidar point\) has no track to follow\./);
  assert.match(cleared, /End A: not picked yet/);
});

test("R3: the card announces the box Tab offers and how to leave, and gives the canvas its description", () => {
  const offered = { ...ON, cursor: { key: "v1|id|7", what: "car 7", agentId: "v1", at: 2, of: 5, timeUs: 0 } };
  const text = card(offered);
  assert.match(text, /Box 2 of 5 in view: car 7, Vehicle 1\. Press Enter to pick it\./);
  assert.match(text, /press Tab to step through the boxes in view and Enter to pick one\./);
  assert.match(text, /Tab after the last box moves on to the next control and keeps the measurement\./);
  assert.match(text, /Esc clears the measurement, then leaves measure mode; M leaves it at once\./);
  const markup = renderToStaticMarkup(
    createElement(MeasurePanel, { state: ON, view: liveMeasure(ON, null), names: NAMES, worldFrame: "", onClear: () => undefined }),
  );
  assert.ok(markup.includes(`id="${MEASURE_HINT_ID}"`));
  assert.ok(markup.includes('role="status"'));
  assert.ok(markup.includes('aria-label="Measure"'));
});

test("each changing sentence has its own live region, and the result is read only at the pick of end B", () => {
  assert.deepEqual(regions(ON), ["", "", ""]); // the regions exist before they have anything to say
  let state = addEnd(ON, boxEnd(pick("v1", "7", [6, -1.8, 0.75])), 0);
  state = addEnd(state, boxEnd(pick("rsu", "8", [10.8, 1.8, 3.25])), 0);
  const offered = { ...state, cursor: { key: "v1|id|7", what: "car 7", agentId: "v1", at: 1, of: 2, timeUs: 0 } };
  assert.deepEqual(regions(offered), [
    "Both ends are tracked boxes, so the measurement follows them as the time changes.",
    "Box 1 of 2 in view: car 7, Vehicle 1. Press Enter to pick it.",
    "3D distance 6.50 m, ground distance 6.00 m, height difference +2.50 m.",
  ]);
  // At the next sample the follow rule is unchanged, the offer is gone and the numbers are not read again.
  assert.deepEqual(regions(advance(offered, 100_000)), [
    "Both ends are tracked boxes, so the measurement follows them as the time changes.",
    "",
    "",
  ]);
});

test("in full screen the stage carries the numbers, their unit and frame, and the status sentence", () => {
  const note = (state: MeasureState) => {
    const host = dom.window.document.createElement("div");
    host.innerHTML = renderToStaticMarkup(createElement(MeasureStageNote, { state, view: liveMeasure(state, null) }));
    return { text: host.textContent ?? "", status: host.querySelector('[role="status"]')?.textContent ?? "" };
  };
  assert.deepEqual(note(ON), { text: "Click a box or a lidar point to set end A.", status: "Click a box or a lidar point to set end A." });
  let state = addEnd(ON, boxEnd(pick("v1", "7", [0, 0, 0])), 0);
  state = addEnd(state, pointEnd([3, 4, 0], "v1"), 0);
  const fixed = "Fixed to this sample: it is cleared when the time changes, because end B (lidar point) has no track.";
  assert.equal(note(state).text, `3D distance 5.00 m, ground distance 5.00 m, height difference 0.00 m. Metres, world frame. ${fixed}`);
  assert.equal(note(state).status, fixed); // the numbers are outside the live region: playback does not read them out
  const cleared = note(advance(state, 100_000));
  assert.equal(cleared.text, "Measurement cleared because the time changed: end B (lidar point) has no track to follow.");
});

test("the scene shows a marker per end, and the line and its distance only when both ends are set", () => {
  const layer = createMeasureLayer();
  const [casing, line, markA, markB, tag] = layer.group.children as [THREE.Line, THREE.Line, THREE.Object3D, THREE.Object3D, THREE.Object3D];
  assert.deepEqual([line.visible, markA.visible, markB.visible, tag.visible], [false, false, false, false]);
  layer.show([1, 2, 3], null, "");
  assert.deepEqual([line.visible, markA.visible, markB.visible, tag.visible], [false, true, false, false]);
  assert.deepEqual(markA.position.toArray(), [1, 2, 3]);
  layer.show([1, 2, 3], [5, 6, 7], "6.93 m");
  assert.deepEqual([line.visible, markA.visible, markB.visible, tag.visible], [true, true, true, true]);
  // Light dashes over a dark solid line on the same two points: one of the inks shows on any ground.
  assert.equal(casing.visible, true);
  assert.equal(casing.geometry, line.geometry);
  assert.equal((casing.material as THREE.LineBasicMaterial).color.getHex(), 0x141414);
  assert.equal((line.material as THREE.LineDashedMaterial).isLineDashedMaterial, true);
  assert.equal((line.material as THREE.LineDashedMaterial).color.getHex(), 0xf4f4ed);
  assert.ok(casing.renderOrder < line.renderOrder);
  assert.deepEqual([...line.geometry.getAttribute("lineDistance").array], [0, 1]);
  assert.deepEqual(markB.position.toArray(), [5, 6, 7]);
  assert.deepEqual(tag.position.toArray(), [3, 4, 5]);
  const texts = [markA, markB, tag].map((item) => (item as unknown as { element: HTMLElement }).element.textContent);
  assert.deepEqual(texts, ["A", "B", "6.93 m"]); // letters, not colours, tell the ends apart
  layer.show(null, null, "");
  assert.deepEqual([casing.visible, line.visible, markA.visible, markB.visible, tag.visible], [false, false, false, false, false]);
  layer.dispose();
});

test("the Tab outline takes the offered box's place, turn and size, and hides again", () => {
  const layer = createMeasureLayer();
  const frame = layer.group.children[5] as THREE.LineSegments;
  const [dashes, offer] = frame.children as [THREE.LineSegments, THREE.Object3D];
  assert.equal(frame.visible, false);
  // The twelve edges of the box and no face diagonals; dashed, unlike the solid selection highlight.
  assert.equal(frame.geometry.getAttribute("position").count, 24);
  assert.equal(dashes.geometry, frame.geometry);
  assert.equal((dashes.material as THREE.LineDashedMaterial).isLineDashedMaterial, true);
  assert.equal(frame.geometry.getAttribute("lineDistance").count, 24);
  const proxy = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1));
  proxy.position.set(4, 5, 6);
  proxy.quaternion.setFromAxisAngle(new THREE.Vector3(0, 0, 1), Math.PI / 2);
  proxy.scale.set(4, 2, 1.5);
  layer.outline(proxy);
  assert.equal(frame.visible, true);
  assert.deepEqual(frame.position.toArray(), [4, 5, 6]);
  assert.ok(frame.quaternion.angleTo(proxy.quaternion) < 1e-9);
  assert.ok(frame.scale.x > 4 && frame.scale.x < 4.5 && frame.scale.z > 1.5);
  assert.deepEqual([dashes.visible, offer.visible], [true, true]);
  layer.outline(null);
  assert.deepEqual([frame.visible, dashes.visible, offer.visible], [false, false, false]);
  layer.dispose();
});
