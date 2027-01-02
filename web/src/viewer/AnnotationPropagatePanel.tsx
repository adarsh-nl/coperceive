// SPDX-License-Identifier: Apache-2.0
import { useEffect, useId, useRef, useState } from "react";
import { editKeyOf, plural, type PatchEdit, type PatchHistory } from "./annotationEdit";
import { appendEdit, appendPlan, readCopyPlan, readFillPlan, type Answer } from "./annotationApi";
import {
  chosenPlaces,
  copyTitle,
  fillTitle,
  isDrawn,
  isKeyframe,
  keyframePairs,
  likelyPair,
  markEdit,
  pairLabel,
  planSummary,
  type CopySource,
  type KeyframePair,
  type PatchPlan,
} from "./annotationPropagate";
import type { FrameBox, FrameDocument } from "./types";

type Props = {
  sceneId: string;
  open: PatchHistory;
  frame: FrameDocument | null;
  /** The selected box, when an edit can name it, and the text that changes when it does. */
  selected: FrameBox | null;
  signature: string;
  /** The one agent a copy starts with, when the box was opened from the review queue. */
  copyTo: string | null;
  names: ReadonlyMap<string, string>;
  token: string;
  note: string;
  busy: boolean;
  /** Run one request at a time; the card's buttons are marked while it is on its way. */
  run: (work: () => Promise<void>) => Promise<void>;
  /** Append for the log last read; null when it was refused (the card says why, and after a
   *  409 it has read the patch again). */
  change: (send: (expected: number) => Promise<Answer<PatchHistory>>) => Promise<PatchHistory | null>;
  /** A change was written: clear the note and say so. */
  onDone: (text: string) => void;
  /** Nothing was sent, but the patch has another log than the one last read: read it again. */
  onBehind: (text: string) => Promise<void>;
  onError: (text: string) => void;
};

type Request =
  | { kind: "copy"; source: CopySource; title: string; signature: string; tracked: boolean }
  | { kind: "fill"; pair: KeyframePair; title: string };
type Shown = { plan: PatchPlan; request: Request; left: ReadonlySet<string> };

/**
 * Copy and fill (part of Edit boxes): copy the selected box to the scene's other agents, mark
 * keyframes, and fill a track between two of them. The server says first which boxes would be
 * added and why a place gets none; nothing is written before Add. All boxes of one Add are one
 * step of undo.
 */
export default function AnnotationPropagatePanel(props: Props) {
  const { sceneId, open, frame, selected, signature, copyTo, names, token, note, busy, run, change, onDone, onBehind, onError } = props;
  const [shown, setShown] = useState<Shown | null>(null);
  const [pairKey, setPairKey] = useState("");
  const titleId = useId();
  const titleRef = useRef<HTMLHeadingElement | null>(null);
  const headRef = useRef<HTMLHeadingElement | null>(null);
  const copyRef = useRef<HTMLButtonElement | null>(null);
  const fillRef = useRef<HTMLButtonElement | null>(null);
  // The plan that takes the focus once it is drawn. It is named, not only marked: the effect of an
  // earlier render can still run after the answer came, and it would use up a mark too early.
  const focusPlan = useRef<Shown | null>(null);
  // Where focus goes once the plan is gone: never to the page.
  const focusNext = useRef<Request["kind"] | null>(null);
  // The kind of the plan that holds the focus: a step to another sample takes a copy's plan away.
  const focusInside = useRef<Request["kind"] | null>(null);

  // A plan holds for the log it was made for, and a copy for the box it was asked about.
  const current =
    shown && shown.plan.entries === open.entries && (shown.request.kind === "fill" || shown.request.signature === signature)
      ? shown
      : null;
  useEffect(() => {
    if (shown && focusPlan.current === shown) {
      // Used up even if the answer is not for what is on screen now: a plan that comes back later
      // must not take the focus from where the user is then.
      focusPlan.current = null;
      if (current) {
        titleRef.current?.focus();
        return;
      }
    }
    const target = focusNext.current ?? (current ? null : focusInside.current);
    if (target === null) return;
    focusNext.current = null;
    if (!current) {
      focusInside.current = null;
      ((target === "copy" ? copyRef : fillRef).current ?? headRef.current)?.focus();
    }
  });

  const pairs = keyframePairs(frame?.patch?.keyframes ?? []);
  const kept = pairs.findIndex((pair) => JSON.stringify(pair) === pairKey);
  const pair = pairs[kept >= 0 ? kept : likelyPair(pairs, selected, frame?.time_us ?? 0)];
  const marked = frame && selected ? isKeyframe(frame, selected) : false;
  // Until the sample is drawn with the patch as it is now, its boxes and marks are the old ones.
  const drawn = isDrawn(frame, open);
  const waiting = busy || !drawn;

  /** Read the plan of `request`; `again` is the plan on screen when only its track id changes. */
  const ask = (request: Request, keep: boolean | null, again: Shown | null = null) => {
    if (waiting) return;
    void run(async () => {
      const answer =
        request.kind === "copy"
          ? await readCopyPlan(sceneId, open.patch_id, request.source, keep, token)
          : await readFillPlan(sceneId, open.patch_id, request.pair, token);
      if (!answer.ok) {
        onError(answer.message);
        return;
      }
      const plan = answer.body;
      if (plan.entries !== open.entries) {
        const message = `Patch ${open.patch_id} changed after it was read: its log has ${plural(plan.entries, "entry", "entries")} now, and the viewer had read ${open.entries}. Nothing was written.`;
        await onBehind(message);
        return;
      }
      const others = request.kind === "copy" && copyTo !== null ? plan.places.filter((place) => place.agent_id !== copyTo) : [];
      const next = { plan, request, left: again?.left ?? new Set(others.map((place) => place.agent_id)) };
      if (!again) focusPlan.current = next;
      setShown(next);
    });
  };

  const askCopy = () => {
    const key = selected ? editKeyOf(selected) : null;
    if (!frame || !selected || !key) return;
    const source: CopySource = { agent_id: selected.agent_id, time_us: frame.time_us, box: key };
    const title = copyTitle(source, selected, names);
    ask({ kind: "copy", source, title, signature, tracked: Boolean(selected.track_id) }, null);
  };

  const mark = (edit: PatchEdit | null) => {
    if (!edit || waiting) return;
    void run(async () => {
      const body = await change((expected) => appendEdit(sceneId, open.patch_id, edit, expected, token));
      if (body) onDone(edit.op === "keyframe" ? "Marked the box as a keyframe." : "Removed the keyframe mark.");
    });
  };

  const places = current ? chosenPlaces(current.plan, current.left) : [];
  const write = () => {
    if (!current || places.length === 0) return;
    const { plan, request } = current;
    const agents = places.map((place) => place.agent_id);
    const what =
      request.kind === "copy"
        ? { copies: { ...request.source, agents, keep_track_id: plan.track_id !== null } }
        : { fills: request.pair };
    void run(async () => {
      const body = await change((expected) => appendPlan(sceneId, open.patch_id, what, note, expected, token));
      focusNext.current = request.kind;
      if (!body) return;
      setShown(null);
      onDone(`Added ${plural(body.entries - plan.entries, "box", "boxes")} in one step. Undo takes it back whole.`);
    });
  };
  const leave = (agentId: string, out: boolean) => {
    if (!current) return;
    const left = new Set(current.left);
    if (out) left.add(agentId);
    else left.delete(agentId);
    setShown({ ...current, left });
  };

  return (
    <section aria-label="Copy and fill">
      <h4 className="edit-history-head" ref={headRef} tabIndex={-1}>
        Copy and fill
      </h4>
      {selected ? (
        <div className="edit-actions">
          <button ref={copyRef} type="button" className="ghost" aria-disabled={waiting} onClick={askCopy}>
            Copy to the other agents…
          </button>
          {selected.track_id && frame ? (
            <button type="button" className="ghost" aria-disabled={waiting} onClick={() => mark(markEdit(frame, selected, note))}>
              {marked ? "Remove keyframe mark" : "Mark as keyframe"}
            </button>
          ) : (
            <span className="muted">Only a box with a track id can be a keyframe.</span>
          )}
        </div>
      ) : (
        <p className="muted">Choose a box to copy it or to mark it as a keyframe.</p>
      )}
      {selected && marked ? <p className="muted edit-step">This box is a keyframe.</p> : null}
      {pair ? (
        <>
          <label className="edit-field">
            <span>Between keyframes</span>
            <select value={JSON.stringify(pair)} onChange={(event) => setPairKey(event.target.value)}>
              {pairs.map((item) => (
                <option key={JSON.stringify(item)} value={JSON.stringify(item)}>
                  {pairLabel(item, names)}
                </option>
              ))}
            </select>
          </label>
          <div className="edit-actions">
            <button
              ref={fillRef}
              type="button"
              className="ghost"
              aria-disabled={waiting}
              onClick={() => ask({ kind: "fill", pair, title: fillTitle(pair, names) }, null)}
            >
              Fill between keyframes…
            </button>
          </div>
        </>
      ) : (
        <p className="muted">Mark a track's box as a keyframe at two samples to fill the samples between them.</p>
      )}
      {current ? (
        <div
          className="edit-plan"
          role="group"
          aria-labelledby={titleId}
          onFocus={() => {
            focusInside.current = current.request.kind;
          }}
          onBlur={() => {
            focusInside.current = null;
          }}
        >
          <h5 id={titleId} ref={titleRef} tabIndex={-1}>
            {current.request.title}
          </h5>
          <p>{planSummary(current.plan, places.length)}</p>
          {current.request.kind === "fill" ? (
            <p className="muted">
              Centre and size change evenly between the keyframes, the centre on a straight line in the world frame, and the box turns
              the shorter way.
            </p>
          ) : null}
          {current.plan.note ? <p className="edit-message">{current.plan.note}</p> : null}
          {current.request.kind === "copy" && current.request.tracked ? (
            <label className="edit-check">
              <input
                type="checkbox"
                checked={current.plan.track_id !== null}
                aria-disabled={busy}
                onChange={(event) => ask(current.request, event.target.checked, current)}
              />
              <span>Keep the track id</span>
            </label>
          ) : null}
          {/* A stop of its own for Tab: a long list scrolls, and a reason holds no control. */}
          <ul className="edit-places" aria-label="Places" tabIndex={0}>
            {current.plan.places.map((place) => {
              const agent = names.get(place.agent_id) ?? place.agent_id;
              const where = current.request.kind === "copy" ? agent : `${place.time_us} µs`;
              return (
                <li key={`${place.agent_id} ${place.time_us}`}>
                  {place.reason !== null ? (
                    <>
                      {where}: no box. <span className="muted">{place.reason}</span>
                    </>
                  ) : current.request.kind === "copy" ? (
                    <label className="edit-check">
                      <input
                        type="checkbox"
                        checked={!current.left.has(place.agent_id)}
                        onChange={(event) => leave(place.agent_id, !event.target.checked)}
                      />
                      <span>{where}: add a box</span>
                    </label>
                  ) : (
                    `${where}: add a box`
                  )}
                </li>
              );
            })}
          </ul>
          <div className="edit-actions">
            <button type="button" className="ghost" aria-disabled={busy || places.length === 0} onClick={write}>
              Add {plural(places.length, "box", "boxes")}
            </button>
            <button
              type="button"
              className="link"
              onClick={() => {
                focusNext.current = current.request.kind;
                setShown(null);
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : null}
      {frame && !drawn && !busy ? <p className="muted edit-step">Copy, mark and fill wait until this sample is drawn with the patch as it is now.</p> : null}
    </section>
  );
}
