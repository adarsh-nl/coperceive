// SPDX-License-Identifier: Apache-2.0
/**
 * The one pick function, on a small three.js scene: a camera 50 m above the origin looking
 * straight down (world +Y up the screen) into a 1600 × 800 px canvas whose top-left corner
 * is at (100, 50) on the page. All positions are made up.
 */
import assert from "node:assert/strict";
import test from "node:test";
import * as THREE from "three";
import type { PickRecord } from "./inspect.ts";
import { STATUS_CHIPS, buildPredictionObjects } from "./predictionLayer.ts";
import type { PredictionRow } from "./predictionTypes.ts";
import { pickScene, viewProjection, type PickLayers } from "./scenePick.ts";

const RECT = { left: 100, top: 50, width: 1600, height: 800 };
const PX_PER_METRE = 400 / (50 * Math.tan((27.5 * Math.PI) / 180));

function camera(): THREE.PerspectiveCamera {
  const made = new THREE.PerspectiveCamera(55, 2, 0.1, 5000);
  made.up.set(0, 1, 0);
  made.position.set(0, 0, 50);
  made.lookAt(0, 0, 0);
  made.updateMatrixWorld();
  made.updateProjectionMatrix();
  return made;
}

/** Page coordinates of a point on the ground plane (z = 0). */
function client(x: number, y: number): [number, number] {
  return [RECT.left + 800 + x * PX_PER_METRE, RECT.top + 400 - y * PX_PER_METRE];
}

function proxy(center: [number, number, number], data: Record<string, unknown>): THREE.Mesh {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshBasicMaterial());
  mesh.scale.set(4, 2, 1.5);
  mesh.position.set(...center);
  Object.assign(mesh.userData, data);
  mesh.updateMatrixWorld();
  return mesh;
}

function cloud(points: number[]): THREE.Points {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(points), 3));
  return new THREE.Points(geometry, new THREE.PointsMaterial());
}

const record: PickRecord = { agentId: "v1", category: "car", trackId: "7", center: [0, 0, 0], size: [4, 2, 1.5], index: 0 };
const evalPick = { tag: "A", runId: "run-a", row: { category: "car" }, gt: null };

function pickAt(layers: PickLayers, x: number, y: number, dx = 0, dy = 0) {
  const [clientX, clientY] = client(x, y);
  return pickScene(new THREE.Raycaster(), camera(), RECT, clientX + dx, clientY + dy, layers);
}

test("a click on a box gives its pick record, on a prediction row its evaluation pick, on nothing null", () => {
  const layers: PickLayers = {
    boxes: [proxy([0, 0, 0], { pick: record }), proxy([10, 0, 0], { evalPick })],
    frustums: [],
    points: null,
  };
  const box = pickAt(layers, 0, 0);
  assert.equal(box?.kind, "box");
  assert.equal(box?.kind === "box" ? box.pick : null, record);
  const prediction = pickAt(layers, 10, 0);
  assert.equal(prediction?.kind, "prediction");
  assert.equal(prediction?.kind === "prediction" ? prediction.evalPick : null, evalPick);
  assert.equal(pickAt(layers, -15, 8), null);
  assert.equal(pickAt({ ...layers, boxes: [proxy([0, 0, 0], {})] }, 0, 0), null); // a mesh without a record selects nothing
});

test("a prediction row is picked from the group the layer puts in the scene, evaluated or not", () => {
  const place = (x: number, status: string, row: number) => ({
    ...{ kind: "prediction", agent_id: "v1", source: "fused", category: "car", status, row, score: 0.8, pair_id: null },
    ...{ center: [x, 0, 0], size_lwh: [4, 2, 1.5], pose: { qw: 1, qx: 0, qy: 0, qz: 0 }, lines: [x, 0, 0, x + 1, 0, 0] },
  });
  const rows = [place(0, "tp", 4), place(10, "unscored", 5)] as unknown as PredictionRow[];
  const { picks } = buildPredictionObjects(rows, {
    ...{ showStatuses: new Set(STATUS_CHIPS), showSources: new Set(["fused"]), cooperative: new Set<never>() },
    ...{ minScore: 0, runTag: "A" as const, runId: "run-a" },
  });
  picks.updateMatrixWorld();
  const boxes = [proxy([10, 0, 3], { pick: record }), picks];
  const hit = pickAt({ boxes: [picks], frustums: [], points: null }, 10, 0);
  assert.equal(hit?.kind === "prediction" ? hit.evalPick.row : null, rows[1]);
  const scored = pickAt({ boxes, frustums: [], points: null }, 0, 0);
  assert.equal(scored?.kind === "prediction" ? scored.evalPick.row : null, rows[0]);
  assert.equal(pickAt({ boxes, frustums: [], points: null }, 10, 0)?.kind, "box"); // the nearer one
});

test("a frustum plane in front of a box wins when frustums are offered, and is ignored when they are not", () => {
  const plane = new THREE.Mesh(new THREE.PlaneGeometry(10, 10), new THREE.MeshBasicMaterial({ side: THREE.DoubleSide }));
  plane.position.set(0, 0, 10);
  plane.userData.cameraKey = "v1/front";
  plane.updateMatrixWorld();
  const boxes = [proxy([0, 0, 0], { pick: record })];
  const inspect = pickAt({ boxes, frustums: [plane], points: null }, 0, 0);
  assert.deepEqual(inspect, { kind: "frustum", cameraKey: "v1/front" });
  const measuring = pickAt({ boxes, frustums: [], points: null }, 0, 0);
  assert.equal(measuring?.kind, "box");
  // A box nearer to the viewer than the plane keeps the click.
  const above = [proxy([0, 0, 20], { pick: record })];
  assert.equal(pickAt({ boxes: above, frustums: [plane], points: null }, 0, 0)?.kind, "box");
});

function frustumPlane(cameraKey: string, z: number): THREE.Mesh {
  const plane = new THREE.Mesh(new THREE.PlaneGeometry(10, 10), new THREE.MeshBasicMaterial({ side: THREE.DoubleSide }));
  plane.position.set(0, 0, z);
  plane.userData.cameraKey = cameraKey;
  plane.updateMatrixWorld();
  return plane;
}

test("the frustum of the camera looked through is left out: the box behind it is picked, or nothing", () => {
  const frustums = [frustumPlane("v1/front", 10)];
  const boxes = [proxy([0, 0, 0], { pick: record })];
  const hit = pickAt({ boxes, frustums, through: "v1/front", points: null }, 0, 0);
  assert.equal(hit?.kind === "box" ? hit.pick : null, record);
  assert.equal(pickAt({ boxes: [], frustums, through: "v1/front", points: null }, 0, 0), null);
  // Without a camera looked through, the same plane takes the click.
  assert.equal(pickAt({ boxes, frustums, through: null, points: null }, 0, 0)?.kind, "frustum");
});

test("another camera's frustum stays pickable, just behind the own plane or just in front of it", () => {
  const boxes = [proxy([0, 0, 0], { pick: record })];
  for (const own of [10.1, 9.7]) {
    const frustums = [frustumPlane("v1/front", own), frustumPlane("v1/left", 9.9)];
    const hit = pickAt({ boxes, frustums, through: "v1/front", points: null }, 0, 0);
    assert.deepEqual(hit, { kind: "frustum", cameraKey: "v1/left" }, `own plane at ${own}`);
  }
});

test("a lidar point is picked only when points are offered, within 8 px, by its world position", () => {
  const points = cloud([20, 10, 0, -30, -12, 0]);
  const layers: PickLayers = { boxes: [proxy([0, 0, 0], { pick: record })], frustums: [], points };
  const hit = pickAt(layers, 20, 10, 5, 0); // 5 px to the right of the first point
  assert.deepEqual(hit, { kind: "point", world: [20, 10, 0], index: 0 });
  assert.deepEqual(pickAt(layers, -30, -12, 0, -7), { kind: "point", world: [-30, -12, 0], index: 1 });
  assert.equal(pickAt(layers, 20, 10, 9, 0), null); // 9 px away
  assert.equal(pickAt({ ...layers, points: null }, 20, 10), null); // selecting never picks points
  points.visible = false;
  assert.equal(pickAt(layers, 20, 10), null); // the Lidar layer is off
});

test("a box under the pointer wins over a lidar point at the same place", () => {
  const layers: PickLayers = {
    boxes: [proxy([0, 0, 0], { pick: record })],
    frustums: [],
    points: cloud([0.5, 0.2, 0.75]),
  };
  assert.equal(pickAt(layers, 0.5, 0.2)?.kind, "box");
});

test("the pointer position is taken relative to the canvas, wherever the canvas is on the page", () => {
  const boxes = [proxy([0, 0, 0], { pick: record })];
  const moved = { left: 900, top: 700, width: 1600, height: 800 };
  const hit = pickScene(new THREE.Raycaster(), camera(), moved, 900 + 800, 700 + 400, { boxes, frustums: [], points: null });
  assert.equal(hit?.kind, "box");
  assert.equal(pickScene(new THREE.Raycaster(), camera(), moved, 900, 450, { boxes, frustums: [], points: null }), null);
  assert.equal(viewProjection(camera()).length, 16);
});
