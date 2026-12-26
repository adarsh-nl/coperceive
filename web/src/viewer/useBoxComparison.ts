// SPDX-License-Identifier: Apache-2.0
/**
 * The model comparison block's request: the box comparison of run A and run B on the scene
 * shown, read once per scene and pair while the block is on (the document covers every
 * sample, so scrubbing asks for nothing). An answer for another scene or pair than the one
 * on screen is dropped.
 */
import { useEffect, useState } from "react";
import { apiBase, authHeaders, errorDetail } from "../api/client";
import { boxComparisonFailure, boxComparisonPath, isBoxComparison, type BoxComparison } from "./boxComparison";

const INCOMPLETE = "The model comparison answer was incomplete. Reload the page; if it stays so, report it as a bug.";

type Answer = { key: string; doc: BoxComparison | null; note: string };

export function useBoxComparison(on: boolean, sceneId: string, runA: string, runB: string, token: string) {
  const key = on && sceneId && runA && runB ? `${sceneId}|${runA}|${runB}` : null;
  const [answer, setAnswer] = useState<Answer | null>(null);
  useEffect(() => {
    if (key === null) return;
    const controller = new AbortController();
    const settle = (doc: BoxComparison | null, note: string) => {
      if (!controller.signal.aborted) setAnswer({ key, doc, note });
    };
    void (async () => {
      const response = await fetch(`${apiBase()}${boxComparisonPath(sceneId, runA, runB)}`, {
        headers: authHeaders(token),
        signal: controller.signal,
      });
      if (!response.ok) {
        settle(null, boxComparisonFailure(await errorDetail(response)));
        return;
      }
      const body: unknown = await response.json();
      const fits = isBoxComparison(body) && body.scene_id === sceneId && body.runs.a.run_id === runA && body.runs.b.run_id === runB;
      settle(fits ? body : null, fits ? "" : INCOMPLETE);
    })().catch((error: unknown) => settle(null, boxComparisonFailure(error instanceof Error ? error.message : "")));
    return () => controller.abort();
  }, [key, sceneId, runA, runB, token]);
  const live = answer !== null && answer.key === key ? answer : null;
  return { doc: live?.doc ?? null, note: live?.note ?? "" };
}
