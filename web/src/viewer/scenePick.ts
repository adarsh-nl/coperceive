// SPDX-License-Identifier: Apache-2.0
/**
 * The viewer's one pick function: what is under the pointer in the 3D view. Selecting a
 * box (the inspector) and picking a measure end both go through it, with the single
 * ray-caster the viewer constructs and passes in. Boxes, prediction rows and camera
 * frustums are hit through their invisible pick meshes (`picks.ts`); the frustum of the camera
 * being looked through (`layers.through`) is left out. The lidar cloud is
 * never ray-cast: when `layers.points` is given and no box was hit, the drawn points are
 * scanned in screen space for the one nearest to the pointer (`nearestPointWithin`).
 */
import * as THREE from "three";
import type { PickRecord } from "./inspect";
import { nearestPointWithin, type Vec3 } from "./measure";
import { pickFromObject } from "./picks";
import type { EvalPick } from "./predictionTypes";

export type SceneHit =
  | { kind: "box"; pick: PickRecord }
  | { kind: "prediction"; evalPick: EvalPick }
  | { kind: "frustum"; cameraKey: string }
  | { kind: "point"; world: Vec3; index: number };

export type PickLayers = {
  /** Pick meshes of ground-truth boxes, and the groups that hold those of the drawn prediction rows. */
  boxes: readonly THREE.Object3D[];
  /** Pick planes of camera frustums; empty when frustums are not wanted (measure mode). */
  frustums: readonly THREE.Object3D[];
  /** Key of the camera being looked through: its plane fills the view, so it takes no clicks. */
  through?: string | null;
  /** The lidar cloud, when a point may be picked (measure mode); null otherwise. */
  points: THREE.Points | null;
};

type Rect = { left: number; top: number; width: number; height: number };

/** Column-major projection × view of a camera, as `measure.ts` expects it. */
export function viewProjection(camera: THREE.Camera): number[] {
  return new THREE.Matrix4().multiplyMatrices(camera.projectionMatrix, camera.matrixWorldInverse).elements;
}

export function pickScene(
  raycaster: THREE.Raycaster,
  camera: THREE.Camera,
  rect: Rect,
  clientX: number,
  clientY: number,
  layers: PickLayers,
): SceneHit | null {
  const x = clientX - rect.left;
  const y = clientY - rect.top;
  raycaster.setFromCamera(new THREE.Vector2((x / rect.width) * 2 - 1, -(y / rect.height) * 2 + 1), camera);
  const boxHit = raycaster.intersectObjects([...layers.boxes], true)[0];
  const planes = layers.frustums.filter((plane) => !layers.through || plane.userData.cameraKey !== layers.through);
  const frustumHit = raycaster.intersectObjects(planes, false)[0];
  if (boxHit && (!frustumHit || boxHit.distance <= frustumHit.distance)) {
    const evalHit: unknown = boxHit.object.userData.evalPick;
    if (evalHit && typeof evalHit === "object") {
      return { kind: "prediction", evalPick: evalHit as EvalPick };
    }
    const pick = pickFromObject(boxHit.object);
    return pick ? { kind: "box", pick } : null;
  }
  const cameraKey: unknown = frustumHit?.object.userData.cameraKey;
  if (frustumHit && typeof cameraKey === "string") {
    return { kind: "frustum", cameraKey };
  }
  const position = layers.points?.visible ? layers.points.geometry.getAttribute("position") : undefined;
  if (!position) {
    return null;
  }
  // The cloud's positions are world coordinates (the Points object is never moved).
  const hit = nearestPointWithin(position.array, viewProjection(camera), rect.width, rect.height, x, y);
  return hit ? { kind: "point", world: hit.world, index: hit.index } : null;
}
