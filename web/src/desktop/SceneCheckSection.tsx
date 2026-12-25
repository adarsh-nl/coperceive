// SPDX-License-Identifier: Apache-2.0
import { useEffect, useId, useRef, useState } from "react";
import type { ViewLocation } from "../viewer/viewLocation";
import { InspectorSection } from "./components/Page";
import { newRequestId } from "./clusterDatasets";
import { errorText } from "./errors";
import {
  cancelSceneCheck,
  checkScene,
  onSceneCheckProgress,
  readSceneCheck,
  saveSceneCheckReport,
  sceneCheckProgressText,
  type SceneCheck,
} from "./local";
import {
  CHECK_STOPPED,
  cappedNote,
  findingLocation,
  goToLabel,
  groupFindings,
  levelLabel,
  savedText,
  summaryText,
} from "./sceneCheckView";

interface Props {
  /** The selected Library scene, by its full path. */
  scenePath: string;
  /** Opens the scene in the viewer at a place: the Library's own `onOpenScene`. */
  onOpenScene: (scenePath: string, viewLocation?: ViewLocation) => void;
  /** Tells the Library the flag of a check that finished, for its Check column. */
  onChecked: (scenePath: string, valid: boolean) => void;
  /**
   * The Library's cached answer for the scene (`is_valid`). When it changes, for example
   * when the background validation of a changed scene ends, the kept check is read again.
   */
  validity: boolean | null | undefined;
}

/** What the section knows about one scene. `kept` undefined: not read yet. */
interface Entry {
  kept?: SceneCheck | null;
  /** The `validity` the kept check was read for. */
  readFor?: string;
  /** Goes up when a check ends, so a read that started before it is dropped. */
  generation?: number;
  running?: { requestId: string; progress: string };
  saving?: boolean;
  /** The last error, or the note that the check was stopped. */
  problem?: string;
  saved?: string;
}

const NOT_CHECKED =
  "No kept result for the scene as it is now. Check this scene to list what the validator finds; nothing in the scene folder is changed.";

/**
 * "Dataset check" in the Library's inspector: Check this scene (with progress and Cancel),
 * the kept result's findings grouped by check, "Go to" for a finding with a time, and Save
 * report. What it shows for each scene is kept while the Library is open, so a check that
 * runs on while another scene is selected is still shown when its scene is selected again.
 */
export default function SceneCheckSection({ scenePath, onOpenScene, onChecked, validity }: Props) {
  const baseId = useId();
  const [entries, setEntries] = useState<Record<string, Entry>>({});
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const update = (path: string, change: (entry: Entry) => Entry) => {
    if (!mounted.current) return;
    setEntries((previous) => ({ ...previous, [path]: change(previous[path] ?? {}) }));
  };

  const entry = entries[scenePath] ?? {};
  const validityKey = String(validity ?? null);
  const keptCurrent = entry.kept !== undefined && entry.readFor === validityKey;
  const isRunning = Boolean(entry.running);
  useEffect(() => {
    if (keptCurrent || isRunning) return;
    const path = scenePath;
    const readFor = validityKey;
    const generation = entry.generation;
    // A read that a check overtook is dropped: the check's own result is newer.
    const apply = (change: (current: Entry) => Entry) =>
      update(path, (current) => (current.running || current.generation !== generation ? current : change(current)));
    void readSceneCheck(path)
      .then((kept) => apply((current) => ({ ...current, kept, readFor })))
      .catch((error: unknown) => apply((current) => ({ ...current, kept: null, readFor, problem: errorText(error) })));
    // `update` only writes state; the read depends on the scene and its cached answer.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scenePath, keptCurrent, isRunning]);

  const start = async () => {
    const path = scenePath;
    const requestId = newRequestId();
    update(path, (current) => ({
      ...current,
      running: { requestId, progress: "Starting the check…" },
      problem: undefined,
      saved: undefined,
    }));
    let unlisten: () => void = () => {};
    try {
      // Listen first, so no progress line of this check is missed.
      unlisten = await onSceneCheckProgress(requestId, (progress) => {
        const text = sceneCheckProgressText(progress);
        if (!text) return;
        update(path, (current) =>
          current.running?.requestId === requestId ? { ...current, running: { requestId, progress: text } } : current,
        );
      });
      const kept = await checkScene(path, requestId);
      update(path, (current) => ({
        ...current,
        kept,
        readFor: validityKey,
        generation: (current.generation ?? 0) + 1,
        running: undefined,
      }));
      onChecked(path, kept.valid);
    } catch (error) {
      // A stopped or failed check keeps nothing, so an earlier result stays as it was.
      update(path, (current) => ({ ...current, running: undefined, problem: errorText(error) }));
    } finally {
      unlisten();
    }
  };

  const cancel = (requestId: string) => {
    void cancelSceneCheck(requestId).catch((error: unknown) =>
      update(scenePath, (current) => ({ ...current, problem: errorText(error) })),
    );
  };

  const save = async () => {
    const path = scenePath;
    update(path, (current) => ({ ...current, saving: true, problem: undefined, saved: undefined }));
    try {
      const saved = await saveSceneCheckReport(path);
      update(path, (current) => ({ ...current, saving: false, saved: saved ? savedText(saved) : undefined }));
    } catch (error) {
      update(path, (current) => ({ ...current, saving: false, problem: errorText(error) }));
    }
  };

  const running = entry.running;
  const kept = entry.kept ?? null;
  const status = running
    ? running.progress
    : kept
      ? summaryText(kept.document)
      : entry.kept === null
        ? NOT_CHECKED
        : "Reading the last result…";
  const grouped = kept ? groupFindings(kept.document) : null;
  const capped = kept ? cappedNote(kept.document) : null;
  const stopped = entry.problem === CHECK_STOPPED;

  return (
    <InspectorSection title="Dataset check" className="c-scene-check">
      <p className="c-scene-check-status" role="status" aria-live="polite">
        {status}
      </p>
      <div className="c-scene-check-actions">
        {/* One button that turns into Cancel, so the keyboard stays on it during a check. */}
        <button
          type="button"
          className="c-secondary"
          onClick={() => (running ? cancel(running.requestId) : void start())}
        >
          {running ? "Cancel" : "Check this scene"}
        </button>
        <button
          type="button"
          className="c-secondary"
          onClick={() => void save()}
          disabled={!kept || Boolean(running) || entry.saving}
          title={kept ? undefined : "Check the scene first: Save report copies the result of the last check."}
        >
          {entry.saving ? "Saving…" : "Save report…"}
        </button>
      </div>
      {entry.problem ? (
        <p className={stopped ? "c-scene-check-note" : "c-scene-check-problem"} role={stopped ? undefined : "alert"}>
          {entry.problem}
        </p>
      ) : null}
      {entry.saved ? <p className="c-scene-check-note">{entry.saved}</p> : null}
      {grouped ? (
        <div className="c-scene-check-result">
          {grouped.groups.map((group) => {
            const headingId = `${baseId}-${group.check}`;
            return (
              <section key={group.check} className="c-scene-check-group" aria-labelledby={headingId}>
                <h4 id={headingId} className="c-scene-check-heading">
                  {group.label} <span className="c-scene-check-count">· {group.findings.length}</span>
                </h4>
                {group.check === "pose" && capped ? <p className="c-scene-check-note">{capped}</p> : null}
                <ul className="c-scene-check-findings">
                  {group.findings.map((finding, index) => {
                    const location = findingLocation(finding);
                    const messageId = `${headingId}-${index}`;
                    return (
                      <li key={index} className="c-scene-check-finding">
                        <span className="c-scene-check-line">
                          <span className={`c-chip c-scene-check-level${finding.level === "hard_failure" ? " is-hard" : ""}`}>
                            {levelLabel(finding.level)}
                          </span>
                          {finding.agent_id ? <span className="c-scene-check-agent">Agent {finding.agent_id}</span> : null}
                        </span>
                        <span id={messageId} className="c-scene-check-message">
                          {finding.message}
                        </span>
                        {location && typeof finding.time_us === "number" ? (
                          <button
                            type="button"
                            className="c-link c-scene-check-goto"
                            aria-describedby={messageId}
                            onClick={() => onOpenScene(scenePath, location)}
                          >
                            {goToLabel(finding.time_us)}
                          </button>
                        ) : null}
                      </li>
                    );
                  })}
                </ul>
              </section>
            );
          })}
          {grouped.quiet.length > 0 ? (
            <p className="c-scene-check-quiet">No findings from {grouped.quiet.join(", ")}.</p>
          ) : null}
        </div>
      ) : null}
    </InspectorSection>
  );
}
