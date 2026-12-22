// SPDX-License-Identifier: Apache-2.0
/**
 * What the measure tool draws in the 3D view: a line between the two ends, a lettered
 * marker on each end (A and B, so the ends are told apart without colour), the 3D distance
 * at the middle of the line, and an outline around the box Tab is offering. Lines are
 * drawn over the scene (no depth test) so that a wall of points cannot hide them, as light
 * dashes over a dark solid line: one of the two inks shows on the dark ground and on any
 * agent's lidar colour. The dashes also tell the Tab outline from the solid selection highlight.
 */
import * as THREE from "three";
import { CSS2DObject } from "three/addons/renderers/CSS2DRenderer.js";
import type { Vec3 } from "./measure";

export type MeasureLayer = {
  group: THREE.Group;
  /** Place the end markers (null hides one); the line and `text` show when both ends are set. */
  show: (a: Vec3 | null, b: Vec3 | null, text: string) => void;
  /** Outline the pick mesh of the box Tab is offering, or hide the outline. */
  outline: (proxy: THREE.Object3D | null) => void;
  dispose: () => void;
};

function label(className: string, text: string): CSS2DObject {
  const element = document.createElement("div");
  element.className = className;
  element.textContent = text;
  const object = new CSS2DObject(element);
  object.visible = false;
  return object;
}

/** The dark solid line and the light dashed one on top of it. The dashed one needs a `lineDistance` attribute. */
function cased<T extends THREE.Line>(make: (material: THREE.Material) => T, dashSize: number): [T, T] {
  const dark = make(new THREE.LineBasicMaterial({ color: 0x141414, depthTest: false, transparent: true }));
  const light = make(new THREE.LineDashedMaterial({ color: 0xf4f4ed, dashSize, gapSize: dashSize / 2, depthTest: false, transparent: true }));
  dark.renderOrder = 9;
  light.renderOrder = 10;
  for (const item of [dark, light]) {
    item.frustumCulled = false;
    item.visible = false;
  }
  return [dark, light];
}

export function createMeasureLayer(): MeasureLayer {
  const group = new THREE.Group();
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(6), 3));
  // The line runs from 0 to 1 whatever its length, so it always shows sixteen dashes.
  geometry.setAttribute("lineDistance", new THREE.BufferAttribute(new Float32Array([0, 1]), 1));
  const [casing, line] = cased((material) => new THREE.Line(geometry, material), 1 / 24);
  const markA = label("measure-mark", "A");
  const markB = label("measure-mark", "B");
  const tag = label("pick-tag num measure-tag", "");
  tag.center.set(0.5, 1.4);
  // The twelve edges of a unit box (no face diagonals), scaled onto the offered box.
  const edges = new THREE.EdgesGeometry(new THREE.BoxGeometry(1, 1, 1));
  const [frame, dashes] = cased((material) => new THREE.LineSegments(edges, material), 0.12);
  dashes.computeLineDistances();
  const offer = label("pick-tag measure-tag", "Enter picks this box");
  offer.center.set(0.5, 1.4);
  offer.position.set(0, 0, 0.5); // the top of the box, like the selection's name tag
  frame.add(dashes, offer);
  group.add(casing, line, markA, markB, tag, frame);

  const place = (mark: CSS2DObject, at: Vec3 | null) => {
    mark.visible = at !== null;
    if (at) {
      mark.position.set(at[0], at[1], at[2]);
    }
  };
  return {
    group,
    show(a, b, text) {
      place(markA, a);
      place(markB, b);
      const both = a !== null && b !== null;
      casing.visible = line.visible = both;
      tag.visible = both && text !== "";
      if (a && b) {
        const position = geometry.getAttribute("position") as THREE.BufferAttribute;
        position.setXYZ(0, a[0], a[1], a[2]);
        position.setXYZ(1, b[0], b[1], b[2]);
        position.needsUpdate = true;
        tag.position.set((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2);
        tag.element.textContent = text;
      }
    },
    outline(proxy) {
      frame.visible = dashes.visible = offer.visible = proxy !== null;
      if (proxy) {
        frame.position.copy(proxy.position);
        frame.quaternion.copy(proxy.quaternion);
        frame.scale.copy(proxy.scale).multiplyScalar(1.08);
      }
    },
    dispose() {
      for (const item of [markA, markB, tag, offer]) {
        item.element.remove();
      }
      geometry.dispose();
      edges.dispose();
      for (const item of [casing, line, frame, dashes]) {
        (item.material as THREE.Material).dispose();
      }
    },
  };
}
