// SPDX-License-Identifier: Apache-2.0
/**
 * The agent-contribution block's wiring: the scene route's answer for the run shown, the
 * frame route's answer for the chosen agent at the sample on screen, and the marks drawn
 * from it on the stage's `contribution` group. Answers for another scene, run, agent or
 * sample than the one on screen are dropped, as for the disagreement block.
 */
import { useCallback, useEffect, useMemo, useState, type RefObject } from "react";
import type * as THREE from "three";
import { apiBase, authHeaders, errorDetail } from "../api/client";
import {
  buildContributionObjects,
  changeBox,
  contributionFailure,
  contributionFramePath,
  contributionPath,
  isContributionFrame,
  isContributionView,
  type ContributionBox,
  type ContributionFrame,
  type ContributionView,
} from "./contribution";
import { disposePredictionGroup } from "./predictionLayer";

/** The part of the viewer's stage the block draws on; `userData.key` is the "scene|time" of the marks. */
export type ContributionStage = { contribution: THREE.Group; requestRender: () => void };

type Answer<T> = { key: string; body: T | null; note: string };
const INCOMPLETE = "The contribution answer was incomplete. Reload the page; if it stays so, report it as a bug.";

function useAnswer<T>(key: string | null, path: string, token: string, valid: (body: unknown) => body is T): Answer<T> | null {
  const [answer, setAnswer] = useState<Answer<T> | null>(null);
  useEffect(() => {
    if (key === null) return;
    const controller = new AbortController();
    const settle = (body: T | null, note: string) => {
      if (!controller.signal.aborted) setAnswer({ key, body, note });
    };
    void (async () => {
      const response = await fetch(`${apiBase()}${path}`, { headers: authHeaders(token), signal: controller.signal });
      if (!response.ok) {
        settle(null, contributionFailure(await errorDetail(response)));
        return;
      }
      const body: unknown = await response.json();
      settle(valid(body) ? body : null, valid(body) ? "" : INCOMPLETE);
    })().catch((error: unknown) => settle(null, contributionFailure(error instanceof Error ? error.message : "")));
    return () => controller.abort();
  }, [key, path, token, valid]);
  return answer !== null && answer.key === key ? answer : null;
}

export function useContribution(
  on: boolean,
  sceneId: string,
  runId: string,
  timeUs: number | null,
  token: string,
  stageRef: RefObject<ContributionStage | null>,
) {
  const viewKey = on && sceneId && runId ? `${sceneId}|${runId}` : null;
  const viewValid = useMemo(
    () => (body: unknown): body is ContributionView => isContributionView(body) && body.scene_id === sceneId && body.clean_run === runId,
    [sceneId, runId],
  );
  const view = useAnswer(viewKey, contributionPath(sceneId, runId), token, viewValid);
  const [chosen, setChosen] = useState("");
  const agents = view?.body?.agents ?? [];
  const agent = agents.find((item) => item.agent_id === chosen) ?? agents[0] ?? null;
  const agentId = agent?.agent_id ?? "";
  // A sample without a listed change is answered here; the route is asked only where the
  // scene route says the agent's ego result changes.
  const asked = Boolean(agent?.scene) && timeUs !== null && Boolean(agent?.change_times_us.includes(timeUs));
  const frameKey = viewKey && agent && timeUs !== null ? `${viewKey}|${agentId}|${timeUs}` : null;
  const frameValid = useMemo(
    () => (body: unknown): body is ContributionFrame =>
      isContributionFrame(body) && body.scene_id === sceneId && body.agent_id === agentId && body.time_us === timeUs,
    [sceneId, agentId, timeUs],
  );
  const path = contributionFramePath(sceneId, runId, agentId, timeUs ?? 0);
  const fetched = useAnswer(asked ? frameKey : null, path, token, frameValid);
  const frame = useMemo<Answer<ContributionFrame> | null>(() => {
    if (asked) return fetched;
    if (!frameKey || !agent?.scene || timeUs === null) return null;
    return { key: frameKey, note: "", body: { clean_run: runId, agent_id: agentId, run: agent.run, scene_id: sceneId, time_us: timeUs, changes: [] } };
  }, [asked, fetched, frameKey, agent, agentId, runId, sceneId, timeUs]);
  const [focus, setFocus] = useState<{ key: string; index: number } | null>(null);
  const dropFocus = useCallback(() => setFocus(null), []);
  const focused = focus && frame?.body && focus.key === frame.key ? focus.index : null;
  const focusBox: ContributionBox | null = focused === null ? null : (frame?.body?.changes[focused] ? changeBox(frame.body.changes[focused]) : null);

  const drawn = frame?.body && frame.body.changes.length > 0 ? frame.body : null;
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return;
    if (drawn) {
      for (const object of buildContributionObjects(drawn)) stage.contribution.add(object);
      const key = `${drawn.scene_id}|${drawn.time_us}`;
      stage.contribution.userData.key = key;
      // Shown only over the boxes of the sample they describe (drawBoxes shows them once drawn).
      stage.contribution.visible = stage.contribution.userData.boxes === key;
    }
    stage.requestRender();
    return () => {
      disposePredictionGroup(stage.contribution);
      stage.contribution.userData.key = "";
      stage.requestRender();
    };
  }, [drawn, stageRef]);

  return {
    view: view?.body ?? null,
    note: view?.note ?? "",
    agentId,
    setAgent: setChosen,
    frame: frame?.body ?? null,
    frameNote: frame?.note ?? "",
    focus: focused,
    focusBox,
    setFocus: (index: number) => {
      if (frame) setFocus({ key: frame.key, index });
    },
    /** Forget the marked box: another box was selected. */
    dropFocus,
  };
}
