// SPDX-License-Identifier: Apache-2.0
/** "Live session": what the timeline follows, what it lacks and why, and the recording. */
import { useState } from "react";
import { countNotes, defaultRecordingName, detectionNotes, stepNotes } from "./live";
import type { FrameDocument } from "./types";
import type { LiveView, RecordingNames } from "./useLiveSession";
import "./livePanel.css";

type Props = {
  live: LiveView;
  /** The step on screen. */
  frame: FrameDocument | null;
  name: (agentId: string) => string;
  /** The playhead is on the newest step, so it moves on with the session. */
  following: boolean;
  onNewest: () => void;
  /** A recording became a scene. */
  onSaved: () => void;
  /** Open a recorded scene, with its predictions run when it has one. */
  onOpen: (sceneId: string, runId: string | null) => void;
};

/** The run `coperceive ros2 convert` writes to by default. */
const DEFAULT_RUN = "ros2-detections";

function Notes({ notes, label }: { notes: string[]; label: string }) {
  if (notes.length === 0) return null;
  return (
    <ul className="live-notes" aria-label={label}>
      {notes.map((note) => (
        <li key={note}>{note}</li>
      ))}
    </ul>
  );
}

function Recording({ live, onSaved, onOpen }: Pick<Props, "live" | "onSaved" | "onOpen">) {
  const [name, setName] = useState(() => defaultRecordingName(new Date()));
  const [runName, setRunName] = useState(DEFAULT_RUN);
  const [busy, setBusy] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const now = live.steps?.recording;
  if (!now) return null;
  const detector = live.steps?.detections.some((row) => row.source !== null) === true;
  const names: RecordingNames = { scene_id: name, run_id: detector ? runName : null };
  const run = async (action: "start" | "save" | "discard", chosen?: RecordingNames) => {
    setBusy(true);
    setDiscarding(false);
    const done = await live.record(action, chosen);
    setBusy(false);
    if (done?.state === "saved") {
      setName(defaultRecordingName(new Date()));
      onSaved();
    }
  };
  const recording = now.state === "recording";
  const kept = recording || now.state === "unsaved";
  const size = `${now.messages.toLocaleString("en-US")} messages, ${(now.held_bytes / 1_000_000).toFixed(1)} MB`;
  return (
    <div className="live-recording" role="group" aria-label="Recording">
      <p role="status">
        {recording ? (
          <>
            <i className="live-dot" aria-hidden="true" /> Recording {now.scene_id}
          </>
        ) : now.state === "writing" ? (
          `Writing ${now.scene_id}…`
        ) : now.state === "unsaved" ? (
          `${now.scene_id} is not saved yet.`
        ) : now.state === "saved" ? (
          `Saved as ${now.scene_id}.${now.run_id ? ` The detections are its predictions run ${now.run_id}.` : ""}`
        ) : (
          "Not recording."
        )}
      </p>
      {kept ? <p className="muted num">{size}, held in memory until you save.</p> : null}
      {live.recordingProblem || now.problem ? (
        <p className="alert" role="alert">
          {live.recordingProblem || now.problem}
        </p>
      ) : null}
      {recording || now.state === "writing" ? null : (
        <>
          <label htmlFor="live-recording-name">
            Name of the new scene
            <input
              id="live-recording-name"
              type="text"
              autoComplete="off"
              spellCheck={false}
              maxLength={64}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          {detector ? (
            <label htmlFor="live-recording-run">
              Predictions run for the detections
              <input
                id="live-recording-run"
                type="text"
                autoComplete="off"
                spellCheck={false}
                maxLength={64}
                value={runName}
                onChange={(event) => setRunName(event.target.value)}
              />
            </label>
          ) : null}
        </>
      )}
      <div className="live-actions">
        {kept ? (
          <>
            <button type="button" className="primary" disabled={busy} onClick={() => void run("save", recording ? undefined : names)}>
              {recording ? "Stop and save" : "Save"}
            </button>
            {discarding ? (
              <>
                <button type="button" className="ghost" disabled={busy} onClick={() => void run("discard")}>
                  Discard it for good
                </button>
                <button type="button" className="ghost" onClick={() => setDiscarding(false)}>
                  Keep it
                </button>
              </>
            ) : (
              <button type="button" className="ghost" disabled={busy} onClick={() => setDiscarding(true)}>
                Discard…
              </button>
            )}
          </>
        ) : (
          <button type="button" className="ghost" disabled={busy || now.state === "writing" || live.steps?.ended} onClick={() => void run("start", names)}>
            Record
          </button>
        )}
        {now.state === "saved" && now.scene_id ? (
          <button type="button" className="ghost" onClick={() => onOpen(now.scene_id ?? "", now.run_id)}>
            Open {now.scene_id}
          </button>
        ) : null}
      </div>
      {now.state === "saved" && now.summary ? (
        <details>
          <summary>What was written</summary>
          <pre className="live-summary">{now.summary}</pre>
        </details>
      ) : null}
    </div>
  );
}

export default function LivePanel({ live, frame, name, following, onNewest, onSaved, onOpen }: Props) {
  const { steps, lost } = live;
  const ended = steps?.ended === true;
  const state = lost
    ? `The live session does not answer (${lost}). It was probably stopped. The steps read so far stay here.`
    : steps === null
      ? "Connecting to the live session…"
      : ended
        ? `The live session has ended${steps.provider_problem ? ` (${steps.provider_problem})` : ""}. ${steps.reading > 0 ? "Its last steps join once their points are read." : "No step will follow."}`
        : steps.latest_step === 0
          ? "Waiting for the first step."
          : frame === null && steps.reading > 0
            ? "Reading the points of the first step."
            : following
              ? "Live: showing the newest step."
              : "Live, and the view stays on an earlier step.";
  return (
    <section className="side-card live-panel" aria-label="Live session" data-state={lost ? "lost" : ended ? "ended" : "live"}>
      <h3>Live session</h3>
      <p role="status">{state}</p>
      <div className="live-actions">
        {following || !steps?.latest_step ? null : (
          <button type="button" className="ghost" onClick={onNewest}>
            Go to the newest step
          </button>
        )}
        {lost ? (
          <button type="button" className="ghost" onClick={live.retry}>
            Try again
          </button>
        ) : null}
      </div>
      <Notes notes={stepNotes(frame, name)} label="This step" />
      {steps ? (
        <>
          <Notes notes={steps.detections.flatMap((row) => detectionNotes(row, name, steps))} label="Detections" />
          <Notes notes={[...steps.notes, ...countNotes(steps)]} label="Session" />
        </>
      ) : null}
      <Recording live={live} onSaved={onSaved} onOpen={onOpen} />
    </section>
  );
}
