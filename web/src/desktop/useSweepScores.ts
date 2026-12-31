// SPDX-License-Identifier: Apache-2.0
/**
 * What the page holds of a followed sweep's scores: the last answer, the metric and the
 * digits the user chose, and each cell's line. `SweepScoresView.tsx` draws it.
 */
import { useCallback, useRef, useState } from "react";
import { errorText } from "./errors";
import type { ArrayCell } from "./sweepArrayPlan";
import type { ArrayTaskState } from "./sweepResults";
import { cellScoreText, shownMetric, sweepScores, type MetricChoice, type SweepScoresAnswer } from "./sweepScores";

/** The scores of one followed sweep, the metric shown, and each cell's line. */
export function useSweepScores(
  profileId: string,
  runId: string,
  cells: ArrayCell[],
  states: ReadonlyMap<number, ArrayTaskState>,
) {
  const [answer, setAnswer] = useState<SweepScoresAnswer | null>(null);
  const [chosen, setChosen] = useState<MetricChoice | null>(null);
  const [exact, setExact] = useState(false);
  const metric = shownMetric(answer?.scores?.metrics ?? [], chosen);
  // The number of the last read or submission: the late answer of an earlier read is dropped.
  const latest = useRef(0);
  /** Never fails: a failure is what the page then says. */
  const read = useCallback(async () => {
    const turn = (latest.current += 1);
    let found: SweepScoresAnswer;
    try {
      found = await sweepScores(profileId, runId, cells.map((cell) => cell.run_id));
    } catch (e) {
      found = { scores: null, problem: errorText(e), job: null };
    }
    if (turn === latest.current) setAnswer(found);
  }, [profileId, runId, cells]);
  const submitted = (job_id: string) => {
    latest.current += 1;
    setAnswer({ scores: null, problem: null, job: { job_id, state: "pending" } });
  };
  const text = (cell: ArrayCell) => cellScoreText(answer, metric, cell.index, states.get(cell.index), exact);
  return { answer, submitted, metric, setChosen, exact, setExact, read, text };
}
