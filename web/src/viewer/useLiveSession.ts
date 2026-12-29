// SPDX-License-Identifier: Apache-2.0
/**
 * Reads a live session's steps while its scene is open, and only then: one request at a
 * time, the next one POLL_MS after the last answer, whatever the points are doing. Each step
 * is handed on once its sweeps are read too (liveQueue.ts), so the timeline shows no step
 * whose points are still under way. Reading ends with the session, or when the server stops
 * answering; what was read by then still joins.
 */
import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { apiBase, authHeaders, errorDetail } from "../api/client";
import type { FrameCache } from "./cache";
import { LIVE_SCENE_ID, isLiveRecording, isLiveSteps, stepsSkipped, type LiveRecording, type LiveSteps, type PageCounts } from "./live";
import { createStepQueue } from "./liveQueue";

const POLL_MS = 300;
const RETRY_MS = 1000;
const TRIES = 3; // failed requests in a row before the page stops asking

type Props = {
  active: boolean;
  token: string;
  cacheRef: RefObject<FrameCache>;
  /** New steps, by time; the server keeps `max` of them. */
  onSteps: (times: number[], max: number) => void;
  /** The steps start again from none: a new reading, or another session on this address. */
  onRestart: () => void;
};

export type RecordingNames = { scene_id: string; run_id: string | null };

export type LiveView = {
  /** The last answer and what this page did not get; null before the first. */
  steps: (LiveSteps & PageCounts) | null;
  /** Why the page stopped reading, or "". */
  lost: string;
  retry: () => void;
  recordingProblem: string;
  /** `names`: of the new scene and of its predictions run; the server keeps those it has without it. */
  record: (action: "start" | "save" | "discard", names?: RecordingNames) => Promise<LiveRecording | null>;
};

export function useLiveSession({ active, token, cacheRef, onSteps, onRestart }: Props): LiveView {
  const [steps, setSteps] = useState<LiveView["steps"]>(null);
  const [lost, setLost] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [recordingProblem, setRecordingProblem] = useState("");
  /** Changes with every recording state set by `record`: an answer asked for before is older. */
  const recordingTurn = useRef(0);
  const calls = useRef({ onSteps, onRestart });
  useEffect(() => {
    calls.current = { onSteps, onRestart };
  });

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer = 0;
    let after = 0;
    let madeBefore: number | null = null; // the newest step when this page began to read
    let skipped = 0;
    let gone = 0;
    let maxSteps = 0;
    let failures = 0;
    const queue = createStepQueue(
      (frame, sensor, stop) =>
        cacheRef.current.loadPoints(LIVE_SCENE_ID, frame.time_us, sensor.agent_id, sensor.sensor_id, token, { signal: stop }),
      (ready) => {
        for (const { frame, goneBefore } of ready) {
          cacheRef.current.putFrame(frame);
          gone += (frame.gone_sensors?.length ?? 0) - goneBefore;
        }
        const counts = { gone, reading: queue.size() };
        calls.current.onSteps(ready.map(({ frame }) => frame.time_us), maxSteps);
        setSteps((current) => (current ? { ...current, ...counts } : current));
      },
    );
    const read = async () => {
      const turn = recordingTurn.current;
      const response = await fetch(`${apiBase()}/api/live/steps?after=${after}`, { headers: authHeaders(token), signal });
      if (!response.ok) throw new Error(await errorDetail(response));
      const body: unknown = await response.json();
      if (!isLiveSteps(body)) throw new Error("The answer was incomplete.");
      if (signal.aborted) return true;
      if (body.latest_step < after) {
        after = 0; // another session answers on this address now
        madeBefore = null;
        skipped = 0;
        gone = 0;
        queue.clear();
        calls.current.onRestart();
        return false;
      }
      if (madeBefore === null) madeBefore = body.latest_step;
      else skipped += stepsSkipped(after, body);
      const before = madeBefore; // what was gone from these steps by then is not this page's
      const first = body.last_step - body.frames.length + 1;
      after = body.last_step;
      maxSteps = body.max_steps;
      queue.add(
        body.frames.map((frame, index) => ({
          number: first + index,
          frame,
          goneBefore: first + index <= before ? (frame.gone_sensors?.length ?? 0) : 0,
        })),
      );
      const next = { ...body, frames: [], skipped, gone, reading: queue.size() };
      setSteps((current) => (current && turn !== recordingTurn.current ? { ...next, recording: current.recording } : next));
      return body.ended && body.last_step >= body.latest_step;
    };
    const poll = async () => {
      let wait = POLL_MS;
      try {
        const done = await read();
        if (signal.aborted || done) return;
        failures = 0;
      } catch (error) {
        if (signal.aborted) return;
        failures += 1;
        if (failures >= TRIES) {
          setLost(error instanceof Error ? error.message : "The request failed.");
          return;
        }
        wait = RETRY_MS;
      }
      timer = window.setTimeout(() => void poll(), wait);
    };
    setSteps(null);
    setLost("");
    calls.current.onRestart();
    void poll();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      queue.clear();
    };
  }, [active, token, attempt, cacheRef]);

  const retry = useCallback(() => setAttempt((current) => current + 1), []);
  const lastStep = steps?.last_step ?? 0;
  const record = useCallback<LiveView["record"]>(
    async (action, names) => {
      const show = (recording: LiveRecording) => {
        recordingTurn.current += 1;
        setSteps((current) => (current ? { ...current, recording } : current));
      };
      setRecordingProblem("");
      try {
        const response = await fetch(`${apiBase()}/api/live/recording${action === "start" ? "" : `/${action}`}`, {
          method: "POST",
          headers: { ...authHeaders(token), "Content-Type": "application/json", "X-Coperceive-Request": "1" },
          body: action === "discard" ? undefined : JSON.stringify(names ?? {}),
        });
        if (!response.ok) throw new Error(await errorDetail(response));
        const body: unknown = await response.json();
        if (!isLiveRecording(body)) throw new Error("The answer was incomplete. Reload the page.");
        show(body);
        return body;
      } catch (error) {
        setRecordingProblem(error instanceof Error ? error.message : "The request failed.");
        // A refused save leaves the recording unsaved, and an ended session is not read again.
        try {
          const url = `${apiBase()}/api/live/steps?after=${lastStep}&limit=1`;
          const response = await fetch(url, { headers: authHeaders(token) });
          const body: unknown = response.ok ? await response.json() : null;
          if (isLiveSteps(body)) show(body.recording);
        } catch {
          // The server does not answer: the problem above says so.
        }
        return null;
      }
    },
    [token, lastStep],
  );
  return { steps, lost, retry, recordingProblem, record };
}
