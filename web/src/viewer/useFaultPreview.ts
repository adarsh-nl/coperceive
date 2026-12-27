// SPDX-License-Identifier: Apache-2.0
/**
 * The fault studio's wiring: the model list (`GET /api/fault-studio/models`), the preview of
 * the spec at the sample on screen (`POST /api/scenes/{id}/fault-preview`, sent a moment
 * after the last change), and the overlay drawn from it on the stage's `faultPreview` group.
 * An answer for another scene, sample, model or spec than the one on screen is dropped.
 */
import { useEffect, useMemo, useState, type Dispatch, type RefObject, type SetStateAction } from "react";
import * as THREE from "three";
import { apiBase, authHeaders, errorDetail } from "../api/client";
import { agentInk, type AgentInks } from "./agentPalette";
import { enableBloom } from "./bloom";
import {
  isFaultModels,
  isFaultPreview,
  movePoints,
  poseMarks,
  sweepsToDraw,
  type FaultModels,
  type FaultPreview,
  type ShowMode,
} from "./faultStudio";
import { disposePredictionGroup } from "./predictionLayer";

/** The part of the viewer's stage the studio draws on; `userData.key` is the "scene|time" drawn. */
export type FaultStage = { faultPreview: THREE.Group; points: THREE.Points; requestRender: () => void };
export type LoadPoints = (sceneId: string, timeUs: number, agentId: string, sensorId: string, signal: AbortSignal) => Promise<ArrayBuffer>;

const WAIT_MS = 200;
/** Sent points over the recorded ones: a light neutral, one pixel larger (the legend says so). */
export const SENT_OVER_RECORDED = 0xf4f4ed;
const INCOMPLETE = "The answer was incomplete. Reload the page; if it stays so, report it as a bug.";

type Answer = { key: string; preview: FaultPreview | null; note: string };
/**
 * The ego an answer named for one scene and model, with how it was chosen (the answer's
 * `ego_rule`), kept while later requests are pending or refused: `key` is
 * `JSON.stringify([scene, plugin, model])`.
 */
export type EgoSeen = { key: string; ego: string; rule: string };

export function useFaultModels(on: boolean, token: string): { models: FaultModels | null; note: string } {
  const [answer, setAnswer] = useState<{ models: FaultModels | null; note: string } | null>(null);
  useEffect(() => {
    if (!on) return;
    const controller = new AbortController();
    const settle = (models: FaultModels | null, note: string) => {
      if (!controller.signal.aborted) setAnswer({ models, note });
    };
    void (async () => {
      const response = await fetch(`${apiBase()}/api/fault-studio/models`, { headers: authHeaders(token), signal: controller.signal });
      if (!response.ok) {
        settle(null, `The model list was not read: ${(await errorDetail(response)).replace(/\.$/, "")}. The preview works without a model.`);
        return;
      }
      const body: unknown = await response.json();
      settle(isFaultModels(body) ? body : null, isFaultModels(body) ? "" : INCOMPLETE);
    })().catch((error: unknown) => {
      if (!controller.signal.aborted) settle(null, `The model list was not read: ${error instanceof Error ? error.message : "the request failed"}. The preview works without a model.`);
    });
    return () => controller.abort();
  }, [on, token]);
  return answer ?? { models: null, note: "" };
}

/**
 * The preview of `spec` at `timeUs` of the scene (with a model when `plugin` is set), asked for
 * once nothing has changed for a moment; null `timeUs` or `spec` asks nothing. Each answer's
 * ego is handed to `onEgo` with its scene and model.
 */
export function usePreview(
  sceneId: string,
  timeUs: number | null,
  spec: string | null,
  plugin: string,
  model: string,
  token: string,
  onEgo: Dispatch<SetStateAction<EgoSeen | null>>,
): { preview: FaultPreview | null; note: string; pending: boolean } {
  const asked = sceneId !== "" && timeUs !== null && spec !== null;
  const key = asked ? JSON.stringify([sceneId, timeUs, plugin, model, spec]) : "";
  const [answer, setAnswer] = useState<Answer | null>(null);
  useEffect(() => {
    if (!asked || timeUs === null || spec === null) return;
    const controller = new AbortController();
    const egoKey = JSON.stringify([sceneId, plugin, model]);
    const settle = (preview: FaultPreview | null, note: string) => {
      if (controller.signal.aborted) return;
      setAnswer({ key, preview, note });
      if (preview) {
        const seen: EgoSeen = { key: egoKey, ego: preview.ego_agent_id, rule: preview.ego_rule };
        onEgo((current) => (current?.key === seen.key && current.ego === seen.ego && current.rule === seen.rule ? current : seen));
      }
    };
    const timer = window.setTimeout(() => {
      const body: Record<string, unknown> = { time_us: timeUs, spec };
      if (plugin) body.plugin = plugin;
      if (model) body.model = model;
      void (async () => {
        const response = await fetch(`${apiBase()}/api/scenes/${encodeURIComponent(sceneId)}/fault-preview`, {
          method: "POST",
          headers: { ...authHeaders(token), "Content-Type": "application/json", "X-Coperceive-Request": "1" },
          body: JSON.stringify(body),
          signal: controller.signal,
        });
        if (!response.ok) {
          const detail = (await errorDetail(response)).replace(/\.$/, "");
          settle(null, `The preview was refused: ${detail}. Change what it names, or choose another model.`);
          return;
        }
        const answered: unknown = await response.json();
        const valid = isFaultPreview(answered) && answered.scene_id === sceneId && answered.time_us === timeUs;
        settle(valid ? answered : null, valid ? "" : INCOMPLETE);
      })().catch((error: unknown) => {
        if (!controller.signal.aborted) settle(null, `The preview was not read: ${error instanceof Error ? error.message : "the request failed"}. Change a field to ask again.`);
      });
    }, WAIT_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [asked, key, sceneId, timeUs, spec, plugin, model, token, onEgo]);
  const live = asked && answer !== null && answer.key === key ? answer : null;
  return { preview: live?.preview ?? null, note: live?.note ?? "", pending: asked && live === null };
}

function segments(positions: number[], material: THREE.LineBasicMaterial, part: string): THREE.LineSegments {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(new Float32Array(positions), 3));
  const line = new THREE.LineSegments(geometry, material);
  if (material instanceof THREE.LineDashedMaterial) line.computeLineDistances();
  line.renderOrder = 3;
  line.frustumCulled = false;
  line.userData.part = part;
  enableBloom(line);
  return line;
}

/**
 * Draws the preview: the sent sweeps moved where the model would see them and the pose marks,
 * and in "sent" mode hides the recorded points once the preview of the sample is drawn (until
 * then they stay, and the note says why). Shown only over the sample they describe.
 */
export function useFaultOverlay(
  stageRef: RefObject<FaultStage | null>,
  preview: FaultPreview | null,
  mode: ShowMode,
  options: { hidden: Record<string, boolean>; pointsOn: boolean; pointSize: number; inks: AgentInks; loadPoints: LoadPoints },
): string {
  const { hidden, pointsOn, pointSize, inks, loadPoints } = options;
  const [note, setNote] = useState("");
  // The preview and mode last drawn on the stage: "sent" hides the recorded points only once
  // this preview has been drawn as sent.
  const [drawn, setDrawn] = useState<{ preview: FaultPreview; mode: ShowMode } | null>(null);
  const hideRecorded = mode === "sent" && preview !== null && drawn !== null && drawn.preview === preview && drawn.mode === "sent";
  const sweeps = useMemo(() => (pointsOn ? sweepsToDraw(preview, mode, hidden) : []), [preview, mode, hidden, pointsOn]);
  const marks = useMemo(() => (mode === "recorded" ? null : poseMarks(preview, hidden)), [preview, mode, hidden]);
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage || !hideRecorded) return;
    const material = stage.points.material as THREE.Material;
    material.visible = false;
    stage.requestRender();
    return () => {
      material.visible = true;
      stage.requestRender();
    };
  }, [stageRef, hideRecorded]);
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage || !preview || !marks) return;
    const controller = new AbortController();
    const key = `${preview.scene_id}|${preview.time_us}`;
    void Promise.all(sweeps.map((sweep) => loadPoints(preview.scene_id, sweep.timeUs, sweep.agentId, sweep.sensorId, controller.signal)))
      .then((buffers) => {
        if (controller.signal.aborted) return;
        const group = stage.faultPreview;
        disposePredictionGroup(group);
        const moved = buffers.map((buffer, index) => movePoints(new Float32Array(buffer), sweeps[index]!.move));
        const positions = new Float32Array(moved.reduce((total, part) => total + part.length, 0));
        const colors = new Float32Array(positions.length);
        let cursor = 0;
        moved.forEach((part, index) => {
          positions.set(part, cursor);
          const color = new THREE.Color(mode === "both" ? SENT_OVER_RECORDED : agentInk(inks, sweeps[index]!.agentId).hex);
          for (let at = cursor; at < cursor + part.length; at += 3) {
            colors[at] = color.r;
            colors[at + 1] = color.g;
            colors[at + 2] = color.b;
          }
          cursor += part.length;
        });
        if (positions.length > 0) {
          const geometry = new THREE.BufferGeometry();
          geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
          geometry.setAttribute("color", new THREE.BufferAttribute(colors, 3));
          const size = mode === "both" ? pointSize + 1 : pointSize;
          const cloud = new THREE.Points(geometry, new THREE.PointsMaterial({ size, sizeAttenuation: false, vertexColors: true }));
          cloud.userData.part = "points";
          cloud.renderOrder = 1;
          cloud.frustumCulled = false;
          group.add(cloud);
        }
        if (marks.links.length > 0) {
          group.add(segments(marks.links, new THREE.LineDashedMaterial({ color: SENT_OVER_RECORDED, dashSize: 0.4, gapSize: 0.25 }), "link"));
          group.add(segments(marks.headings, new THREE.LineBasicMaterial({ color: SENT_OVER_RECORDED }), "heading"));
        }
        group.userData.key = key;
        group.userData.points = positions.length / 3;
        // Shown only over the boxes of the sample they describe (drawBoxes shows them once drawn).
        group.visible = group.userData.boxes === key;
        setNote("");
        setDrawn({ preview, mode });
        stage.requestRender();
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        setNote(`The sent sweeps were not drawn: ${error instanceof Error ? error.message : "a sweep was not read"}. Move to another sample and back to try again.`);
      });
    return () => {
      controller.abort();
      disposePredictionGroup(stage.faultPreview);
      stage.faultPreview.userData.key = "";
      stage.faultPreview.userData.points = 0;
      stage.requestRender();
    };
  }, [stageRef, preview, marks, sweeps, mode, pointSize, inks, loadPoints]);
  if (note) return note;
  return mode === "sent" && !hideRecorded
    ? "As sent: the recorded points stay shown until the preview of this sample answers and is drawn."
    : "";
}
