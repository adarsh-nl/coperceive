// SPDX-License-Identifier: Apache-2.0
/**
 * Following one submitted training. Refresh reads its state, checkpoints and curve at once.
 * While the job has not ended its state is read once a minute, also behind another page, so
 * that a notification can say how it ended; the checkpoints and the curve are read along while
 * the job runs and the training is on screen, and once more when the job has just ended,
 * wherever the user is then: the notification leads to them. After that nothing is read by
 * itself. What one read finds is shown together, so no sentence joins a new state with a run
 * folder that was looked at before it.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { RefObject } from "react";
import type { CurveRead } from "./curvePlot";
import { errorText } from "./errors";
import { jobOutcome, observeJob } from "./jobNotifications";
import type { JobWatchStatus } from "./runPlan";
import {
  rememberEnded,
  trainingCheckpoints,
  trainingCurve,
  trainingStatus,
  type Listed,
  type SavedTraining,
} from "./trainingRuns";

export const WATCH_MS = 60_000;

/** The id of a training's section on the page, where a click on its notification leads. */
export const trainingSectionId = (entry: SavedTraining) => `training-${entry.profileId}-${entry.request.run_id}`;

/** Hands a state of the training's job to the notifier, which announces its end once. */
export function observeTraining(entry: SavedTraining, state: string): void {
  observeJob(
    {
      profileId: entry.profileId,
      jobId: entry.jobId,
      name: `Training ${entry.request.run_id}`,
      failureSummary: "Open the training in Coperceive to see where its logs are.",
      open: () => {
        window.dispatchEvent(new CustomEvent("coperceive-open-evaluation"));
        window.dispatchEvent(new CustomEvent("coperceive-hpc-section", { detail: { tab: "training" } }));
        // Once the page is shown again; a hidden section cannot be scrolled to.
        window.requestAnimationFrame(() => document.getElementById(trainingSectionId(entry))?.scrollIntoView({ block: "start" }));
      },
    },
    state,
  );
}

const onScreen = (section: HTMLElement | null) =>
  document.visibilityState === "visible" && (section?.getClientRects().length ?? 0) > 0;

// The reads by themselves follow one another, one training after the other. Refresh does not
// wait for them: a cluster that gives no answer would hold it back for minutes.
let line: Promise<unknown> = Promise.resolve();

export interface Followed {
  status: JobWatchStatus | null;
  listing: Listed;
  curve: CurveRead;
  errors: string[];
  /** When the run folder was last read, as a clock time; "" before that. */
  readAt: string;
  /** A Refresh is running. */
  busy: boolean;
  /** Whether the once-a-minute reads still go on. */
  watching: boolean;
  /** The last answer came by itself and changed no state: nothing to announce. */
  quiet: boolean;
  refresh: () => Promise<void>;
}

/**
 * What an earlier read found, beside a state read after it. "Nothing there" is not kept,
 * because the job may have written since, unless it still waits to start.
 */
const stillTrue = <T,>(shown: T, isEmpty: boolean, state: string): T | undefined =>
  isEmpty && state !== "pending" ? undefined : shown;

export function useFollowedTraining(entry: SavedTraining, section: RefObject<HTMLElement | null>): Followed {
  const [status, setStatus] = useState<JobWatchStatus | null>(null);
  const [listing, setListing] = useState<Listed>(undefined);
  const [curve, setCurve] = useState<CurveRead>(undefined);
  const [errors, setErrors] = useState<string[]>([]);
  const [readAt, setReadAt] = useState("");
  const [busy, setBusy] = useState(false);
  const [watching, setWatching] = useState(entry.ended !== true);
  const [quiet, setQuiet] = useState(false);
  const lastState = useRef("");
  const mounted = useRef(true);
  const turn = useRef(0);
  const { profileId, request, out, jobId, jobName } = entry;

  // An answer that fails keeps what the page already shows of it (see stillTrue).
  const read = useCallback(
    async (inFront: boolean, byItself: boolean) => {
      const mine = (turn.current += 1);
      const failed: string[] = [];
      const say = (e: unknown): undefined => {
        const text = errorText(e);
        // The scheduler has forgotten the job, so asking again each minute tells nothing. A lost
        // connection has other words (`job_state` in training.rs), and the reads go on.
        if (text.includes("no record of job")) setWatching(false);
        failed.push(text);
        return undefined;
      };
      const next = await trainingStatus(profileId, request.run_id, jobId, jobName).catch(say);
      const state = next?.state ?? "";
      const ended = jobOutcome(state) !== null;
      if (next) observeTraining(entry, state);
      if (ended) rememberEnded(entry);
      const whole = !byItself || ended || (inFront && state === "running");
      const listed = whole ? await trainingCheckpoints(profileId, request, out).catch(say) : undefined;
      // Without a run folder there is no curve either, and a lost connection is said once.
      const drawn = listed ? await trainingCurve(profileId, request, out).catch(say) : listed;
      // A read that a later one overtook (Refresh during a read by itself) shows nothing.
      if (!mounted.current || turn.current !== mine) return;
      if (next) {
        setStatus(next);
        setQuiet(byItself && state === lastState.current);
        lastState.current = state;
        if (ended) setWatching(false);
      }
      setListing((shown) => (listed === undefined ? stillTrue(shown, !shown?.checkpoints.length, state) : listed));
      setCurve((shown) => (drawn === undefined ? stillTrue(shown, !shown?.train.length && !shown?.validation.length, state) : drawn));
      if (listed !== undefined) setReadAt(new Date().toLocaleTimeString());
      setErrors(failed);
    },
    // The entry of a run id never changes once it was submitted.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [profileId, request.run_id, jobId],
  );

  const refresh = useCallback(async () => {
    setBusy(true);
    await read(true, false);
    if (mounted.current) setBusy(false);
  }, [read]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    if (!watching || busy) return;
    let waiting = false;
    let stopped = false;
    const timer = window.setInterval(() => {
      if (waiting) return;
      waiting = true;
      line = line.then(async () => {
        try {
          if (!stopped) await read(onScreen(section.current), true);
        } finally {
          waiting = false;
        }
      }).catch(() => undefined);
    }, WATCH_MS);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [watching, busy, read, section]);

  return { status, listing, curve, errors, readAt, busy, watching, quiet, refresh };
}
