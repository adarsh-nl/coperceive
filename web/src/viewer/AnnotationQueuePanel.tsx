// SPDX-License-Identifier: Apache-2.0
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { appendReview, readQueue, type Answer } from "./annotationApi";
import { editKeyText, type PatchHistory } from "./annotationEdit";
import { isDrawn } from "./annotationPropagate";
import {
  boxKeyText,
  isGone,
  itemKey,
  itemText,
  markNoteProblem,
  nextUnreviewed,
  progressText,
  queueLine,
  reviewMark,
  stateText,
  type PatchQueue,
  type QueueCursor,
} from "./annotationQueue";
import { KIND_WORDS } from "./disagreement";
import type { PickRecord } from "./inspect";
import type { FrameDocument } from "./types";

type Props = {
  sceneId: string;
  open: PatchHistory;
  /** Whether the queue is unfolded: the list of scenes opens a patch with it. */
  on: boolean;
  onShow: (on: boolean) => void;
  frame: FrameDocument | null;
  /** The scene's sample times: an entry at another time cannot be opened. */
  times: readonly number[];
  /** The sample the viewer was asked for last: the frame on screen can be an older one. */
  playheadUs: number | null;
  pick: PickRecord | null;
  names: ReadonlyMap<string, string>;
  token: string;
  note: string;
  busy: boolean;
  run: (work: () => Promise<void>) => Promise<void>;
  change: (send: (expected: number) => Promise<Answer<PatchHistory>>) => Promise<PatchHistory | null>;
  onDone: (text: string) => void;
  onSay: (text: string) => void;
  onError: (text: string) => void;
  onPause: () => void;
  onJump: (timeUs: number) => void;
  /** Select the box at `index` of the drawn frame (null: none); `copyTo` is the one agent that
   *  lacks it. */
  onSelect: (index: number | null, copyTo: string | null) => void;
};

/** An answer, or why there is none, for what was `asked`; the last queue stays on screen. */
type Load = { asked: string; queue: PatchQueue | null; message: string | null };
/** An entry's box to select once its sample is drawn; `key` null: the entry names no box. `pick`
 *  is the selection it was opened with, `arrived` whether the playhead got to its sample. */
type Wanted = {
  timeUs: number;
  agentId: string;
  key: string | null;
  copyTo: string | null;
  said: string;
  pick: PickRecord | null;
  arrived: boolean;
};

/**
 * Review queue (part of Edit boxes): where the agents' boxes disagree in this scene with the
 * open patch applied, highest sample score first. Opening an entry goes to its sample and
 * selects its box in the card; a mark is one step of the patch. Nothing is asked for before
 * Show the queue.
 */
export default function AnnotationQueuePanel(props: Props) {
  const { sceneId, open, on, onShow, frame, times, playheadUs, pick, names, token, note, busy, run, change } = props;
  const { onDone, onSay, onError, onPause, onJump, onSelect } = props;
  const [kind, setKind] = useState("");
  const [unreviewed, setUnreviewed] = useState(false);
  const [load, setLoad] = useState<Load | null>(null);
  const [tries, setTries] = useState(0);
  const [cursor, setCursor] = useState<QueueCursor | null>(null);
  const wanted = useRef<Wanted | null>(null);
  const hintId = useId();
  const patchId = open.patch_id;
  const asked = JSON.stringify([patchId, open.entries, kind, unreviewed, tries]);
  const name = (agentId: string) => names.get(agentId) ?? agentId;

  useEffect(() => {
    if (!on) return;
    let active = true;
    void readQueue(sceneId, patchId, { kind, unreviewed }, token).then((answer) => {
      if (!active) return;
      setLoad((last) =>
        answer.ok ? { asked, queue: answer.body, message: null } : { asked, queue: last?.queue ?? null, message: answer.message },
      );
    });
    return () => {
      active = false;
    };
  }, [on, sceneId, patchId, kind, unreviewed, token, asked]);

  // The entry's box is selected once its sample is drawn with the patch as it is now.
  useEffect(() => {
    const want = wanted.current;
    if (!want) return;
    if (playheadUs === want.timeUs) want.arrived = true;
    // The person went on to another sample, or picked another box, before this one was drawn.
    if ((want.arrived && playheadUs !== want.timeUs) || pick !== want.pick) {
      wanted.current = null;
      return;
    }
    if (!frame || frame.time_us !== want.timeUs || !isDrawn(frame, open)) return;
    wanted.current = null;
    if (want.key === null) {
      onSelect(null, null);
      onSay(`${want.said} It is about a label time and names no box.`);
      return;
    }
    const index = frame.boxes.findIndex((box) => box.agent_id === want.agentId && editKeyText(box) === want.key);
    onSelect(index < 0 ? null : index, want.copyTo);
    if (index >= 0) onSay(`${want.said} Its box of ${name(want.agentId)} is selected below.`);
    else onError(`${want.said} Its box of ${name(want.agentId)} is gone: an edit of this patch deleted it. Undo that edit to get it back.`);
  });

  const queue = load?.queue ?? null;
  const ready = load?.asked === asked && load.message === null;
  const entries = queue?.entries ?? [];
  const items = [...entries, ...(queue?.gone ?? [])];
  const found = cursor ? items.findIndex((item) => itemKey(item) === cursor.key) : -1;
  // Never without an entry while there is one: the entry at the place of one that left.
  const at = found >= 0 ? found : Math.min(cursor?.at ?? 0, items.length - 1);
  const current = items[at];
  const marked = current?.state === "reviewed";
  // Only an entry the person opened or chose, never the one that moved up to its place.
  const canMark = !busy && ready && found >= 0 && current !== undefined && !isGone(current);

  const openItem = (index: number, side: 0 | 1 = 0) => {
    const item = items[index];
    if (!item || busy) return;
    const { kind: about, time_us: timeUs, agent_a: agentA, agent_b: agentB } = item.record;
    onPause();
    wanted.current = null;
    setCursor({ key: itemKey(item), at: index });
    if (!times.includes(timeUs)) {
      onError(`Entry ${index + 1} cannot be opened: no agent has a pose at ${timeUs} µs, so the viewer has no sample there. Mark it as reviewed, or fix the dataset.`);
      return;
    }
    const box = item.boxes[side];
    wanted.current = {
      timeUs,
      agentId: side === 0 ? agentA : agentB,
      key: box ? boxKeyText(box) : null,
      copyTo: about === "presence" ? agentB : null,
      said: `Opened entry ${index + 1} of ${items.length} at ${timeUs} µs.`,
      pick,
      arrived: false,
    };
    if (playheadUs !== timeUs || frame?.time_us !== timeUs) onJump(timeUs);
  };
  const go = (step: 1 | -1) => {
    if (!ready || busy) return;
    const next = nextUnreviewed(entries, cursor, step);
    if (next === null) onSay("No other unreviewed entry is left in this list.");
    else openItem(next);
  };
  const mark = () => {
    if (!canMark || !current) return;
    const problem = markNoteProblem(note);
    if (problem) {
      onError(problem);
      return;
    }
    const send = reviewMark(current, !marked, note);
    setCursor({ key: itemKey(current), at });
    void run(async () => {
      if (await change((expected) => appendReview(sceneId, patchId, send, expected, token))) {
        onDone(marked ? `Took back the mark of entry ${at + 1}.` : `Marked entry ${at + 1} as reviewed.`);
      } else setTries((count) => count + 1);
    });
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    const key = event.key.toLowerCase();
    if (key === "enter") openItem(at);
    else if (key === "j" || key === "k") go(key === "j" ? 1 : -1);
    else return;
    event.preventDefault();
  };
  const options = (from: number, count: number) =>
    items.slice(from, from + count).map((item, offset) => (
      <option key={from + offset} value={String(from + offset)}>
        {queueLine(item, from + offset, name)}
      </option>
    ));
  const left = queue ? queue.entries_total + queue.gone_total - items.length : 0;

  return (
    <section aria-label="Review queue">
      <h4 className="edit-history-head">Review queue</h4>
      <button type="button" className="ghost" aria-expanded={on} onClick={() => onShow(!on)}>
        {on ? "Hide the queue" : "Show the queue"}
      </button>
      {on ? (
        <>
          <p className="edit-summary" data-ready={ready}>
            {queue ? progressText(queue) : load?.message ? "" : "Comparing the agents' boxes…"}
          </p>
          {load?.message ? (
            <p className="edit-message" data-kind="error">
              The viewer could not read the review queue: {load.message}{" "}
              <button type="button" className="link" onClick={() => setTries((count) => count + 1)}>
                Try again
              </button>
            </p>
          ) : null}
          <label className="edit-field">
            <span>Kind of disagreement</span>
            <select value={kind} onChange={(event) => setKind(event.target.value)}>
              <option value="">Every kind</option>
              {Object.entries(KIND_WORDS).map(([value, words]) => (
                <option key={value} value={value}>
                  {words}
                </option>
              ))}
            </select>
          </label>
          <label className="edit-check">
            <input type="checkbox" checked={unreviewed} onChange={(event) => setUnreviewed(event.target.checked)} />
            <span>Unreviewed only</span>
          </label>
          <label className="edit-field">
            <span>Entries, highest score first (Enter opens one, J and K go to the next and the previous unreviewed)</span>
            <select
              className="edit-queue"
              size={8}
              value={items.length > 0 ? String(at) : ""}
              onChange={(event) => {
                const index = Number(event.target.value);
                const item = items[index];
                if (item) setCursor({ key: itemKey(item), at: index });
              }}
              onKeyDown={onKeyDown}
            >
              {entries.length > 0 ? <optgroup label="To review and reviewed">{options(0, entries.length)}</optgroup> : null}
              {items.length > entries.length ? (
                <optgroup label="Gone with this patch">{options(entries.length, items.length - entries.length)}</optgroup>
              ) : null}
            </select>
          </label>
          {queue && items.length === 0 ? <p className="muted">No entry to list here.</p> : null}
          {left > 0 ? <p className="muted">{left} more are not listed: choose a kind, or mark entries and list the unreviewed only.</p> : null}
          {current ? (
            <p className="edit-step">
              {itemText(current, name)} {stateText(current, items)}
            </p>
          ) : null}
          <div className="edit-actions">
            <button type="button" className="ghost" aria-disabled={busy || !ready} onClick={() => go(-1)}>
              Previous unreviewed
            </button>
            <button type="button" className="ghost" aria-disabled={busy || !ready} onClick={() => go(1)}>
              Next unreviewed
            </button>
            <button type="button" className="ghost" aria-disabled={busy || !current} onClick={() => openItem(at)}>
              Open entry
            </button>
            {current?.boxes[1] ? (
              <button type="button" className="ghost" aria-disabled={busy} onClick={() => openItem(at, 1)}>
                Open the box of {name(current.record.agent_b)}
              </button>
            ) : null}
            <button type="button" className="ghost" aria-disabled={!canMark} aria-describedby={hintId} onClick={mark}>
              {marked ? "Take back the mark" : "Mark as reviewed"}
            </button>
          </div>
          <p className="muted edit-step" id={hintId}>
            {found < 0 && items.length > 0 ? "Open an entry, or choose it in the list, before you mark it. " : ""}
            A mark takes the note below with it, and Undo takes it back.
          </p>
        </>
      ) : null}
    </section>
  );
}
