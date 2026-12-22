// SPDX-License-Identifier: Apache-2.0
/**
 * The measure tool's wiring: its state (`measure.ts`), the stage objects it reads (the
 * camera, the box pick meshes, the lidar cloud) and the layer it draws (`measureLayer.ts`).
 * `Viewer.tsx` calls this hook once and forwards four things through `handlersRef`: the hit
 * of a click in measure mode, key presses, Esc after full screen has had its turn, and each
 * newly drawn sample.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from "react";
import * as THREE from "three";
import type { PickRecord } from "./inspect";
import {
  MEASURE_OFF, addEnd, advance, boxEnd, candidateKey, cleared, escaped, formatMetres2, liveMeasure,
  pickOffered, pointEnd, predictionEnd, stepCursor, sweepOwner, tabOrder, toggled,
  type MeasureEnd, type MeasureState, type MeasureView,
} from "./measure";
import type { MeasureLayer } from "./measureLayer";
import { pickFromObject } from "./picks";
import { viewProjection, type SceneHit } from "./scenePick";
import type { FrameDocument } from "./types";

/** The part of the viewer's stage the tool needs. */
export type MeasureStage = {
  camera: THREE.PerspectiveCamera;
  picks: THREE.Group;
  points: THREE.Points;
  measure: MeasureLayer;
  shownTimes: { boxes: number | null };
  requestRender: () => void;
};

export type MeasureHandlers = {
  /** True while measure mode is on: a click then picks an end instead of selecting. */
  measuring: () => boolean;
  onHit: (hit: SceneHit | null) => void;
  /** M anywhere; Tab, Shift+Tab and Enter while the canvas has focus. True when the key was used. */
  onKey: (event: KeyboardEvent) => boolean;
  /** Esc, after full screen. True when it cleared the measurement or left measure mode. */
  onEscape: () => boolean;
  /** A sample was drawn and is about to become the viewer's frame: ends without a track do not outlive the one before. */
  onSample: (timeUs: number) => void;
};

/** What the viewer's handlers call before the tool has rendered once: nothing is measuring. */
export const MEASURE_IDLE: MeasureHandlers = {
  measuring: () => false, onHit: () => undefined, onKey: () => false, onEscape: () => false, onSample: () => undefined,
};

/** A dialog (Export, or a popover such as the update notes) or an open menu: while one is up, Esc and M belong to it, not to the tool. */
const BUSY = '[role="dialog"], [role="alertdialog"], [role="listbox"]';

export type MeasureTool = { state: MeasureState; view: MeasureView; toggle: () => void; clear: () => void };

export function useMeasure({
  stageRef,
  canvasRef,
  handlersRef,
  enabled,
  frame,
  sceneId,
  agentIds,
}: {
  stageRef: RefObject<MeasureStage | null>;
  canvasRef: RefObject<HTMLCanvasElement | null>;
  /** The viewer's pointer and key handlers are bound once; they call the tool through this ref. */
  handlersRef: RefObject<MeasureHandlers>;
  /** False for a viewer without controls (the landing page's poster): the tool then never turns on. */
  enabled: boolean;
  /** The sample on screen. */
  frame: FrameDocument | null;
  sceneId: string;
  /** The scene's agents in legend order; the Tab cycle goes agent by agent in this order. */
  agentIds: readonly string[];
}): MeasureTool {
  const [state, setState] = useState<MeasureState>(MEASURE_OFF);
  // A measurement belongs to its scene: another scene clears it, in the render that brings the scene.
  const [scene, setScene] = useState(sceneId);
  if (scene !== sceneId) {
    setScene(sceneId);
    setState(cleared(state));
  }
  // What the handlers read when an event arrives: always the last committed render.
  const latest = useRef({ state, frame, agentIds, enabled });
  useLayoutEffect(() => {
    latest.current = { state, frame, agentIds, enabled };
  });
  // Whether a dialog or a menu was open when the key went down. Read in the capture phase,
  // before the dialog's or the menu's own handler closes it and takes it out of the page.
  const busy = useRef(false);
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!enabled || !canvas) return;
    const onKeyDown = () => {
      busy.current = document.querySelector(BUSY) !== null;
    };
    // Enter only picks while the 3D view has focus, so an offer does not outlive that focus.
    const onBlur = () => setState((current) => (current.cursor ? { ...current, cursor: null } : current));
    window.addEventListener("keydown", onKeyDown, true);
    canvas.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onKeyDown, true);
      canvas.removeEventListener("blur", onBlur);
    };
  }, [canvasRef, enabled]);

  /** The shown boxes (the pick meshes are the record of what is shown) that are in view, in Tab order. */
  const order = useCallback((): PickRecord[] => {
    const stage = stageRef.current;
    if (!stage) return [];
    const shown = stage.picks.children.map(pickFromObject).filter((pick): pick is PickRecord => pick !== null);
    return tabOrder(shown, latest.current.agentIds, viewProjection(stage.camera));
  }, [stageRef]);
  /** The pick mesh of the box Tab offered, while that box is still shown at the drawn sample. */
  const offered = useCallback(
    (key: string | undefined): THREE.Object3D | null => {
      const match = (child: THREE.Object3D) => {
        const pick = pickFromObject(child);
        return pick !== null && candidateKey(pick) === key;
      };
      return (key && stageRef.current?.picks.children.find(match)) || null;
    },
    [stageRef],
  );
  /** The sample a pick belongs to: the one drawn, which can be one render ahead of `frame`. */
  const pickedAt = useCallback(
    (): number | null => stageRef.current?.shownTimes.boxes ?? latest.current.frame?.time_us ?? null,
    [stageRef],
  );
  const toggle = useCallback(() => {
    if (!latest.current.enabled) return;
    if (!latest.current.state.active) {
      canvasRef.current?.focus(); // so that Tab and Enter work at once
    }
    setState(toggled);
  }, [canvasRef]);
  const clear = useCallback(() => {
    canvasRef.current?.focus(); // the Clear button goes away with the measurement: focus must not go with it
    setState(cleared);
  }, [canvasRef]);

  const handlers: MeasureHandlers = {
    measuring: () => latest.current.state.active,
    onHit: (hit) => {
      // Between a new scene's summary and its first drawn sample the stage still shows the
      // scene before (the viewer's frame is null then): nothing of it is picked.
      if (!latest.current.frame) return;
      let end: MeasureEnd | null = null;
      if (hit?.kind === "box") {
        end = boxEnd(hit.pick);
      } else if (hit?.kind === "prediction") {
        end = predictionEnd(hit.evalPick.row);
      } else if (hit?.kind === "point") {
        end = pointEnd(hit.world, sweepOwner(stageRef.current?.points.userData.sweeps, hit.index));
      }
      if (end) {
        const picked = end;
        const timeUs = pickedAt();
        setState((current) => addEnd(current, picked, timeUs));
      }
    },
    onKey: (event) => {
      const now = latest.current;
      if (!now.enabled) return false;
      if (event.key === "m" || event.key === "M") {
        if (busy.current) return false; // behind a dialog or an open menu
        toggle();
        return true;
      }
      if (!now.state.active || event.target !== canvasRef.current) return false;
      if (!now.frame) return false; // no sample of this scene drawn yet: nothing to offer or pick
      if (event.key === "Tab") {
        // Null when the cycle is over (no box, or past either end): Tab then moves focus on as usual.
        const next = stepCursor(order(), now.state.cursor, event.shiftKey ? -1 : 1, pickedAt());
        setState((current) => (current.cursor === next ? current : { ...current, cursor: next }));
        if (next) event.preventDefault();
        return next !== null;
      }
      if (event.key !== "Enter" || !now.state.cursor) return false;
      event.preventDefault();
      const boxes = order();
      const timeUs = pickedAt();
      setState((current) => pickOffered(current, boxes, timeUs));
      return true;
    },
    onEscape: () => {
      // While a dialog or a menu is open, Esc is closing that: the measurement stays.
      const next = busy.current ? null : escaped(latest.current.state);
      if (next) {
        setState(next);
      }
      return next !== null;
    },
    onSample: (timeUs) => setState((current) => advance(current, timeUs)),
  };
  useLayoutEffect(() => {
    handlersRef.current = handlers;
  });

  const view = useMemo(() => liveMeasure(state, frame), [state, frame]);
  const drawn = useRef(false);
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage || (!state.active && !drawn.current)) return; // off and nothing of ours drawn: playback pays nothing
    drawn.current = state.active;
    stage.measure.show(view.a, view.b, view.result ? formatMetres2(view.result.distance3d) : "");
    stage.measure.outline(offered(state.cursor?.key));
    stage.requestRender();
  }, [stageRef, offered, view, state.active, state.cursor, frame]);

  // Browser tests ask where a world point is on the page, so that they can click it.
  useEffect(() => {
    if (!window.__COPERCEIVE_TEST_ENV__) return;
    const hooks = window as unknown as { __COPERCEIVE_MEASURE__?: unknown };
    hooks.__COPERCEIVE_MEASURE__ = {
      project: (x: number, y: number, z: number): [number, number] | null => {
        const stage = stageRef.current;
        const rect = canvasRef.current?.getBoundingClientRect();
        if (!stage || !rect) return null;
        const at = new THREE.Vector3(x, y, z).project(stage.camera);
        return [rect.left + ((at.x + 1) / 2) * rect.width, rect.top + ((1 - at.y) / 2) * rect.height];
      },
    };
    return () => {
      delete hooks.__COPERCEIVE_MEASURE__;
    };
  }, [stageRef, canvasRef]);

  return { state, view, toggle, clear };
}
