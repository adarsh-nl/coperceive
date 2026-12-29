// SPDX-License-Identifier: Apache-2.0
import { useId, useState, useSyncExternalStore, type KeyboardEvent } from "react";
import { patchIdProblem } from "./annotationEdit";
import Field from "./AnnotationField";
import type { Wanted } from "./cardHandover";
import { rankedRows, rankingText, sceneLine, sceneText, startLabel, wantedFrom, type SceneRanking } from "./libraryRanking";
import { isLiveScene } from "./live";

type Props = {
  ranking: SceneRanking;
  sceneId: string;
  /** The scenes the viewer can show. */
  scenes: readonly string[];
  /** The patch open in the card. */
  openId: string | null;
  /** This app keeps no patches here: the card says why. */
  unavailable: boolean;
  /** A change of the open patch is on its way: the scene is not left meanwhile. */
  busy: boolean;
  token: string;
  onOpen: (wanted: Wanted) => void;
};

/**
 * Scenes to review (part of Edit boxes): the scenes of the library, where the agents' boxes
 * disagree most first. Nothing is asked for before Rank; the scenes are then read one at a
 * time, also while other scenes are looked at, until all are read or Stop is pressed.
 */
export default function AnnotationLibraryPanel({ ranking, sceneId, scenes, openId, unavailable, busy, token, onOpen }: Props) {
  const state = useSyncExternalStore(ranking.subscribe, ranking.snapshot);
  const [chosen, setChosen] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | undefined>(undefined);
  const hintId = useId();
  const { shown, running } = state;

  const recorded = scenes.filter((id) => !isLiveScene(id));
  const patchId = state.typedId ?? state.patchId ?? openId ?? "";
  const items = rankedRows(recorded, state.rows);
  const place = (id: string | null) => items.findIndex((item) => item.sceneId === id);
  const at = Math.max(place(chosen) >= 0 ? place(chosen) : place(sceneId), 0);
  const current = items[at];
  const canStart = running === null && recorded.length > 0;

  const toggle = () => {
    ranking.show(!shown);
    if (!shown) void ranking.check(token);
  };
  const start = () => {
    if (!canStart) return;
    const wrong = patchId === "" ? null : patchIdProblem(patchId);
    setProblem(wrong ?? undefined);
    if (wrong === null) void ranking.start(recorded, patchId, token);
  };
  const open = () => {
    if (current && !busy) onOpen(wantedFrom(current));
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== "Enter" || event.metaKey || event.ctrlKey || event.altKey) return;
    open();
    event.preventDefault();
  };

  return (
    <section aria-label="Scenes to review">
      <h4 className="edit-history-head">Scenes to review</h4>
      {unavailable ? (
        <p className="muted">
          For the reason below the viewer does not rank these scenes. On the computer that holds them,{" "}
          <code>coperceive patches queue --scenes DIR</code> lists them, the highest score first.
        </p>
      ) : (
        <button type="button" className="ghost" aria-expanded={shown} onClick={toggle}>
          {shown ? "Hide the scenes" : "Show the scenes"}
        </button>
      )}
      {shown && !unavailable ? (
        <>
          <p className="muted" id={hintId}>
            Compares the agents' boxes in every scene, one scene at a time, and lists the scenes with the highest score first.
            Nothing is written. You can go on working meanwhile.
          </p>
          <Field
            name="ranking-patch-id"
            label="Patch id to count with (empty: the boxes as stored)"
            value={patchId}
            error={problem}
            numeric={false}
            onChange={(value) => ranking.type(value)}
          />
          <div className="edit-actions">
            <button type="button" className="ghost" aria-disabled={!canStart} aria-describedby={hintId} onClick={start}>
              {startLabel(recorded, state, patchId)}
            </button>
            <button type="button" className="ghost" aria-disabled={running === null} onClick={() => ranking.stop()}>
              Stop
            </button>
          </div>
          {running ? (
            <p className="edit-step">
              Reading scene {running.done + 1} of {running.total}: {running.sceneId}…
            </p>
          ) : null}
          <p className="edit-step" role="status">
            {state.ended}
          </p>
          <p className="edit-summary">{rankingText(recorded, state)}</p>
          {items.length > 0 ? (
            <label className="edit-field">
              <span>Scenes, highest score first (Enter opens one)</span>
              <select
                className="edit-queue"
                size={8}
                value={current?.sceneId ?? ""}
                onChange={(event) => setChosen(event.target.value)}
                onKeyDown={onKeyDown}
              >
                {items.map((item, index) => (
                  <option key={item.sceneId} value={item.sceneId} title={sceneLine(item, index)}>
                    {sceneLine(item, index)}
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          {current ? (
            <>
              <p className="edit-step">
                {current.sceneId}: {sceneText(current)}
              </p>
              <div className="edit-actions">
                <button type="button" className="ghost" aria-disabled={busy} onClick={open}>
                  Open scene
                </button>
              </div>
            </>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
