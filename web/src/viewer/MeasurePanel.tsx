// SPDX-License-Identifier: Apache-2.0
import { useEffect, useRef } from "react";
import {
  endAgentText,
  followText,
  formatMetres2,
  formatSignedMetres2,
  hintText,
  resultText,
  statusText,
  type MeasureEnd,
  type MeasureState,
  type MeasureView,
} from "./measure";

/** The canvas points at this element with `aria-describedby` while measure mode is on. */
export const MEASURE_HINT_ID = "measure-hint";

function EndRow({ letter, end, names }: { letter: "A" | "B"; end: MeasureEnd | null; names: ReadonlyMap<string, string> }) {
  return (
    <li>
      <b className="measure-mark" aria-hidden="true">
        {letter}
      </b>
      <span className="measure-end">
        <span className="visually-hidden">End {letter}: </span>
        {end ? (
          <>
            {end.what}
            <span className="muted" title={end.agentId ?? undefined}>
              {" · "}
              {endAgentText(end, names)}
            </span>
          </>
        ) : (
          <span className="muted">not picked yet</span>
        )}
      </span>
    </li>
  );
}

/**
 * The Measure card of the right panel, shown while measure mode is on: the two ends and
 * their agents, the three numbers, their unit and frame, and what a time change does.
 */
export function MeasurePanel({
  state,
  view,
  names,
  worldFrame,
  onClear,
}: {
  state: MeasureState;
  view: MeasureView;
  /** `agent_id -> display name`. */
  names: ReadonlyMap<string, string>;
  /** The scene's world frame name, such as "ENU"; empty when the scene does not say. */
  worldFrame: string;
  onClear: () => void;
}) {
  const result = view.result;
  const follow = view.missing || followText(state);
  const cursor = state.cursor;
  // The card opens under the Selected card, which can be below the fold of the panel: bring it into view once.
  const card = useRef<HTMLElement>(null);
  useEffect(() => {
    card.current?.scrollIntoView({ block: "nearest" });
  }, []);
  return (
    <section className="side-card measure-card" aria-label="Measure" ref={card}>
      <h3>
        Measure
        {state.a ? (
          <button type="button" className="link side-card-action" onClick={onClear}>
            Clear
          </button>
        ) : null}
      </h3>
      <ol className="measure-ends">
        <EndRow letter="A" end={state.a} names={names} />
        <EndRow letter="B" end={state.b} names={names} />
      </ol>
      <dl className="stat-grid">
        <div>
          <dt>3D distance</dt>
          <dd className="num">{result ? formatMetres2(result.distance3d) : "—"}</dd>
        </div>
        <div>
          <dt>Ground distance (XY)</dt>
          <dd className="num">{result ? formatMetres2(result.ground) : "—"}</dd>
        </div>
        <div className="span-2">
          <dt>Height difference (B − A)</dt>
          <dd className="num">{result ? formatSignedMetres2(result.height) : "—"}</dd>
        </div>
      </dl>
      <p className="muted measure-units">
        Distances are in metres, world frame{worldFrame ? ` (${worldFrame})` : ""}. Ground distance ignores height.
      </p>
      {/* Three live regions, so that a screen reader hears only the sentence that changed: stepping
          with Tab does not repeat the follow rule, and the result is read once, when end B is picked. */}
      <div role="status">
        {follow ? <p className="measure-follow">{follow}</p> : null}
        {state.note ? <p className="measure-note">{state.note}</p> : null}
      </div>
      <div role="status">
        {cursor ? (
          <p className="measure-offer">
            Box {cursor.at} of {cursor.of} in view: {cursor.what}, {(names.get(cursor.agentId) ?? cursor.agentId)}. Press Enter
            to pick it.
          </p>
        ) : null}
      </div>
      <p role="status" className="visually-hidden">
        {state.announce && result ? resultText(result) : ""}
      </p>
      <p className="muted" id={MEASURE_HINT_ID}>
        {hintText(state)} With the keyboard, focus the scene view, press Tab to step through the boxes in view and Enter to
        pick one. Tab after the last box moves on to the next control and keeps the measurement. Esc clears the measurement,
        then leaves measure mode; M leaves it at once.
      </p>
    </section>
  );
}

/**
 * In full screen the right panel is hidden and the card with it. This line on the stage
 * then carries what the card would: the three numbers with their unit and frame, and what
 * a time change does to the measurement or why it went. Only the sentence is a live region.
 */
export function MeasureStageNote({ state, view }: { state: MeasureState; view: MeasureView }) {
  return (
    <p className="glass measure-stage-note">
      {view.result ? <span>{resultText(view.result)} Metres, world frame. </span> : null}
      <span role="status">{statusText(state, view) || hintText(state)}</span>
    </p>
  );
}
