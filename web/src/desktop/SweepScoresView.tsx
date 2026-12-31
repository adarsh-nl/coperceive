// SPDX-License-Identifier: Apache-2.0
/**
 * A followed sweep's scores above its results matrix: what the last refresh found, the
 * metric the cells show, and the scoring job of a finished sweep, whose exact command is
 * confirmed first (focus on Cancel).
 */
import { useId, useLayoutEffect, useRef, useState } from "react";
import type React from "react";
import { ConfirmCommandDialog } from "./components/ConfirmCommandDialog";
import { errorText } from "./errors";
import type { SweepArrayPlan, SweepArrayRequest } from "./sweepArrayPlan";
import type { ArrayTaskState } from "./sweepResults";
import {
  canScore,
  metricLabel,
  metricNote,
  scoresLine,
  sweepScoreCommand,
  sweepScoreSubmit,
  type ScoreCommand,
} from "./sweepScores";
import type { useSweepScores } from "./useSweepScores";

type States = ReadonlyMap<number, ArrayTaskState>;

export function SweepScoresPanel({
  scores,
  entry,
  states,
  busy,
  focusAfter,
}: {
  scores: ReturnType<typeof useSweepScores>;
  entry: { plan: SweepArrayPlan; request: SweepArrayRequest; profileId: string; serverName: string };
  states: States;
  busy: boolean;
  /** Gets the focus once the job is submitted, because the button that asked for it goes. */
  focusAfter: React.RefObject<HTMLButtonElement | null>;
}) {
  const [asking, setAsking] = useState<ScoreCommand | null>(null);
  const [error, setError] = useState("");
  const moveFocus = useRef(false);
  const id = useId();
  const { answer, metric } = scores;
  const offered = canScore(answer, entry.plan.cells, states);
  const found = answer?.scores ?? null;

  // After the render that removes the dialog and the button, so nothing takes the focus back.
  useLayoutEffect(() => {
    if (asking || !moveFocus.current) return;
    moveFocus.current = false;
    focusAfter.current?.focus();
  }, [asking, focusAfter]);

  const ask = async () => {
    setError("");
    try {
      setAsking(await sweepScoreCommand(entry.profileId, entry.request));
    } catch (e) {
      setError(errorText(e));
    }
  };
  // Called by the dialog with the command on screen; a failure is thrown so the dialog says it.
  const confirm = async (command: string) => {
    const job_id = await sweepScoreSubmit(entry.profileId, entry.request, command);
    scores.submitted(job_id);
    moveFocus.current = true;
    setAsking(null);
  };

  return (
    <>
      {/* Always on the page, so what a refresh or a submission found is announced. */}
      <div role="status" aria-label="Scores">
        {answer ? (
          <p className="c-page-note" style={{ margin: 0 }}>
            {scoresLine(answer, entry.request.run_id, entry.plan.cells, states)}
          </p>
        ) : null}
      </div>
      {error ? (
        <p role="alert" className="c-banner is-danger">
          {error}
        </p>
      ) : null}
      {offered ? (
        <div>
          <button type="button" className="c-secondary" disabled={busy} onClick={() => void ask()}>
            Score the cells…
          </button>
        </div>
      ) : null}
      {found ? (
        <div style={{ display: "flex", gap: "10px", flexWrap: "wrap", alignItems: "center" }}>
          <label htmlFor={id}>Metric in the cells</label>
          <select
            id={id}
            className="c-select"
            value={metric}
            aria-describedby={`${id}-note`}
            onChange={(event) => scores.setChosen(found.metrics[Number(event.target.value)])}
          >
            {found.metrics.map((item, index) => (
              <option key={`${item.eval}|${item.field}`} value={index}>
                {metricLabel(item, found.metrics)}
              </option>
            ))}
          </select>
          <label>
            <input type="checkbox" checked={scores.exact} onChange={(event) => scores.setExact(event.target.checked)} />{" "}
            Show every digit
          </label>
          <p id={`${id}-note`} className="c-step-note" style={{ margin: 0, flexBasis: "100%", overflowWrap: "anywhere" }}>
            {metricNote(found.metrics[metric], found.preset)}
          </p>
        </div>
      ) : null}
      {asking ? (
        <ConfirmCommandDialog
          title="Score the cells of this sweep?"
          serverName={entry.serverName}
          effect="this runs the command below once over SSH; coperceive writes one job that scores every cell and submits it to the scheduler"
          details={
            <span>
              One job on partition {asking.partition} with 1 CPU and no GPU, for at most {asking.time_limit}. No model
              runs: the job reads the finished runs and writes their scores.
            </span>
          }
          command={{ state: "ready", text: asking.command }}
          commandLabel="SSH command"
          confirmLabel="Submit scoring job"
          busyLabel="Submitting…"
          onConfirm={confirm}
          onCancel={() => setAsking(null)}
        />
      ) : null}
    </>
  );
}
