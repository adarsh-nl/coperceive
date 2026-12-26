// SPDX-License-Identifier: Apache-2.0
/**
 * Reads a live session's steps while its scene is open, and only then: one request at a
 * time, the next one POLL_MS after the last answer. Each step is handed on once its sweeps
 * are read too, so the timeline shows no step whose points are still under way. Reading
 * ends with the session, or when the server stops answering.
 */
import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { apiBase, authHeaders, errorDetail } from "../api/client";
import type { FrameCache } from "./cache";
import { LIVE_SCENE_ID, isLiveRecording, isLiveSteps, stepsSkipped, type LiveRecording, type LiveSteps } from "./live";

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

export type LiveView = {
  /** The last answer, `missed` counted since this page began to read, and `skipped`, the steps
   * that left the server's timeline since then before the page read them; null before the first. */
  steps: (LiveSteps & { skipped: number }) | null;
  /** Why the page stopped reading, or "". */
  lost: string;
  retry: () => void;
  recordingProblem: string;
  record: (action: "start" | "save" | "discard", sceneId?: string) => Promise<LiveRecording | null>;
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
    let missedBefore: number | null = null;
    let skipped = 0;
    let failures = 0;
    const read = async () => {
      const turn = recordingTurn.current;
      const response = await fetch(`${apiBase()}/api/live/steps?after=${after}`, { headers: authHeaders(token), signal });
      if (!response.ok) throw new Error(await errorDetail(response));
      const body: unknown = await response.json();
      if (!isLiveSteps(body)) throw new Error("The answer was incomplete.");
      if (body.latest_step < after) {
        after = 0; // another session answers on this address now
        missedBefore = null;
        skipped = 0;
        calls.current.onRestart();
        return false;
      }
      const cache = cacheRef.current;
      for (const frame of body.frames) cache.putFrame(frame);
      // A sweep that left the buffer meanwhile is marked on its step (cache.ts), not an error.
      await Promise.allSettled(
        body.frames.flatMap((frame) =>
          frame.point_sensors
            .filter((sensor) => sensor.count > 0)
            .map((sensor) => cache.loadPoints(LIVE_SCENE_ID, frame.time_us, sensor.agent_id, sensor.sensor_id, token)),
        ),
      );
      if (signal.aborted) return true;
      if (missedBefore === null) missedBefore = body.missed; // what left before is not this page's
      else skipped += stepsSkipped(after, body);
      after = body.last_step;
      if (body.frames.length > 0) {
        calls.current.onSteps(body.frames.map((frame) => frame.time_us), body.max_steps);
      }
      const next = { ...body, frames: [], missed: body.missed - missedBefore, skipped };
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
    };
  }, [active, token, attempt, cacheRef]);

  const retry = useCallback(() => setAttempt((current) => current + 1), []);
  const lastStep = steps?.last_step ?? 0;
  const record = useCallback<LiveView["record"]>(
    async (action, sceneId) => {
      const show = (recording: LiveRecording) => {
        recordingTurn.current += 1;
        setSteps((current) => (current ? { ...current, recording } : current));
      };
      setRecordingProblem("");
      try {
        const response = await fetch(`${apiBase()}/api/live/recording${action === "start" ? "" : `/${action}`}`, {
          method: "POST",
          headers: { ...authHeaders(token), "Content-Type": "application/json", "X-Coperceive-Request": "1" },
          body: action === "discard" ? undefined : JSON.stringify({ scene_id: sceneId ?? null }),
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
