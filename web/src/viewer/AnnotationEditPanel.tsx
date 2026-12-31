// SPDX-License-Identifier: Apache-2.0
import { Fragment, useCallback, useEffect, useId, useMemo, useRef, useState, useSyncExternalStore, type FormEvent, type ReactNode } from "react";
import {
  addEdit,
  addFieldsFor,
  boxLabel,
  conflictText,
  deleteEdit,
  editKeyOf,
  editKeyText,
  editsFor,
  fieldsOf,
  historyLines,
  identicalRow,
  lastEntryId,
  lineWhere,
  listedSummary,
  patchIdProblem,
  patchSummary,
  selectedIndex,
  stepText,
  unusableReason,
  type AddFields,
  type BoxFields,
  type FieldErrors,
  type PatchEdit,
  type PatchHistory,
  type PatchList,
} from "./annotationEdit";
import { appendEdit, appendStep, listPatches, readHistory, startPatch, type Answer } from "./annotationApi";
import Field from "./AnnotationField";
import AnnotationLibraryPanel from "./AnnotationLibraryPanel";
import AnnotationPropagatePanel from "./AnnotationPropagatePanel";
import AnnotationQueuePanel from "./AnnotationQueuePanel";
import AnnotationSuggestPanel from "./AnnotationSuggestPanel";
import type { FrameSource } from "./cache";
import { boxName, isRefused, lateText, outdatedText, typedLeft, typedText, type Form, type Typed, type Wanted } from "./cardHandover";
import { toPick, type PickRecord } from "./inspect";
import LabelExportPanel from "./LabelExportPanel";
import { noPatchText } from "./libraryRanking";
import type { RunInfo } from "./predictionTypes";
import type { SceneLibrary } from "./sceneLibrary";
import type { FrameDocument, SceneSummary } from "./types";
import { goToViewLocation } from "./viewLocation";
import "./annotationEdit.css";

type Props = {
  sceneId: string;
  /** What the cards of the library's scenes share, and the scenes the viewer can show. */
  library: SceneLibrary;
  scenes: readonly string[];
  /** The drawn frame of this scene (patched while a patch is open), or null while none is. */
  frame: FrameDocument | null;
  agents: SceneSummary["agents"];
  /** The scene's sample times, and how to go to one. */
  times: readonly number[];
  onJump: (timeUs: number) => void;
  /** The sample asked for last, which is drawn a moment later. */
  playheadUs: number | null;
  /** `agent_id -> display name`. */
  names: ReadonlyMap<string, string>;
  /** The runs the viewer lists for this scene (null: still being read), and why there are none. */
  runs: RunInfo[] | null;
  runNote: string;
  /** The run chosen in the Predictions card. */
  shownRun: string;
  /** The viewer's selection: the box highlighted in the 3D view. */
  pick: PickRecord | null;
  token: string;
  onPick: (pick: PickRecord | null) => void;
  /** Show the patched frames of this patch (null: the scene's own). */
  onSource: (source: FrameSource | null) => void;
  /** Stop playback: a change is made at the sample on screen. */
  onPause: () => void;
};

type Message = { kind: "error" | "conflict" | "done"; text: string };
type ListLoad = { state: "loading" } | { state: "error"; message: string } | { state: "ready"; list: PatchList };

const CENTRE_FIELDS = [
  ["cx", "x (m)"],
  ["cy", "y (m)"],
  ["cz", "z (m)"],
] as const;
const SIZE_FIELDS = [
  ["length", "Length (m)"],
  ["width", "Width (m)"],
  ["height", "Height (m)"],
] as const;

/** Centre, size, yaw and class fields, shared by the selected box and the new one. */
function BoxInputs<F extends BoxFields>({
  fields,
  errors,
  onChange,
}: {
  fields: F;
  errors: FieldErrors;
  onChange: (fields: F) => void;
}) {
  const set = (name: keyof BoxFields) => (value: string) => onChange({ ...fields, [name]: value });
  return (
    <>
      <fieldset>
        <legend>Centre in metres, world frame</legend>
        <div className="edit-row">
          {CENTRE_FIELDS.map(([name, label]) => (
            <Field key={name} name={name} label={label} value={fields[name]} error={errors[name]} onChange={set(name)} />
          ))}
        </div>
      </fieldset>
      <fieldset>
        <legend>Size in metres, each above 0</legend>
        <div className="edit-row">
          {SIZE_FIELDS.map(([name, label]) => (
            <Field key={name} name={name} label={label} value={fields[name]} error={errors[name]} onChange={set(name)} />
          ))}
        </div>
      </fieldset>
      <div className="edit-row">
        <Field
          name="yaw"
          label="Yaw (°), counter-clockwise about world z"
          value={fields.yaw}
          error={errors.yaw}
          onChange={set("yaw")}
        />
        <Field
          name="category"
          label="Class"
          value={fields.category}
          error={errors.category}
          numeric={false}
          onChange={set("category")}
        />
      </div>
    </>
  );
}

/**
 * Edit boxes (Settings → Viewer → Edit boxes): once shown, rank the library's scenes by how much
 * the agents disagree and open one, open or start an annotation patch of the scene, change the
 * selected box's centre, size, yaw or class, add or delete a box, go through where the agents
 * disagree, copy a box to the other agents, fill a track between keyframes, accept boxes a run
 * predicted, export the labels, undo and redo, and read the patch's history. The card starts
 * closed and asks the server for nothing until it is shown. Every change is one step that the
 * app's server appends to the patch file for the log the viewer last read; the scene and the
 * dataset are never changed.
 */
export default function AnnotationEditPanel(props: Props) {
  const { sceneId, library, scenes, frame, agents, times, names, runs, runNote, shownRun, pick, token, onPick: pickInViewer, onSource, onPause, onJump, playheadUs } = props;
  const { ranking, handover } = library;
  const notices = useSyncExternalStore(handover.subscribe, handover.notices);
  // The card of the next scene is shown or closed as this one is.
  const shown = useSyncExternalStore(handover.subscribe, handover.isShown);
  // False once the scene was left: an answer that comes later must not touch the next one.
  const alive = useRef(false);
  const onPick = useCallback(
    (made: PickRecord | null) => {
      if (alive.current) pickInViewer(made);
    },
    [pickInViewer],
  );
  // The answer to list request `n`; a newer request shows "Reading" until its answer arrives.
  const [answered, setAnswered] = useState<{ n: number; load: ListLoad } | null>(null);
  const [asked, setAsked] = useState(0);
  const [open, setOpen] = useState<PatchHistory | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message | null>(null);
  const [newId, setNewId] = useState("");
  const [newIdError, setNewIdError] = useState<string | undefined>(undefined);
  const [note, setNote] = useState("");
  const [form, setForm] = useState<Form | null>(null);
  const [adding, setAdding] = useState<AddFields | null>(null);
  const [queueOn, setQueueOn] = useState(false);
  const [addErrors, setAddErrors] = useState<FieldErrors>({});
  // The edit key of the box this card chose (its list, or a box just added), with the pick it
  // made: it names exactly one box, even among boxes that share a track id.
  const [chosen, setChosen] = useState<{ pick: PickRecord; key: string } | null>(null);
  // The box opened from the review queue that one agent lacks, and that agent. It ends with the
  // pick the queue made: the same box chosen in another way starts an ordinary copy.
  const [lacking, setLacking] = useState<{ pick: PickRecord; key: string | null; agentId: string } | null>(null);
  // The id of an add whose box is selected once a frame that holds it is drawn.
  const pendingAdd = useRef<string | null>(null);
  // When the control with focus goes away (a patch opened or closed, a box deleted or added, the
  // new-box form opened or cancelled), focus moves to the control named here, never to the page.
  const focusNext = useRef<"list" | "agent" | "add" | "head" | null>(null);
  const listRef = useRef<HTMLSelectElement | null>(null);
  const agentRef = useRef<HTMLSelectElement | null>(null);
  const addRef = useRef<HTMLButtonElement | null>(null);
  const headRef = useRef<HTMLHeadingElement | null>(null);
  useEffect(() => {
    const target = focusNext.current;
    if (target === null) return;
    const element = { list: listRef, agent: agentRef, add: addRef, head: headRef }[target].current;
    if (element) {
      focusNext.current = null;
      element.focus();
    }
  });
  const undoId = useId();
  const redoId = useId();
  const list: ListLoad = answered && answered.n === asked ? answered.load : { state: "loading" };

  useEffect(() => {
    if (!shown) return;
    let active = true;
    void listPatches(sceneId, token).then((answer) => {
      if (!active) return;
      const load: ListLoad = answer.ok ? { state: "ready", list: answer.body } : { state: "error", message: answer.message };
      setAnswered({ n: asked, load });
    });
    return () => {
      active = false;
    };
  }, [shown, sceneId, token, asked]);

  // The 3D view shows the open patch's boxes; a new log length is a new revision of them.
  const openId = open?.patch_id ?? null;
  const openEntries = open?.entries ?? 0;
  useEffect(() => {
    onSource(openId === null ? null : { sceneId, patchId: openId, revision: String(openEntries) });
  }, [onSource, openId, openEntries, sceneId]);
  useEffect(() => () => onSource(null), [onSource]);
  // The list's numbers for another state of this patch are out of date.
  useEffect(() => {
    if (openId !== null) ranking.noteHistory(sceneId, openId, openEntries);
  }, [ranking, sceneId, openId, openEntries]);

  // What was typed and not applied stays with the patch when the scene is left.
  const typed = useRef<{ patchId: string; left: Typed | null } | null>(null);
  useEffect(() => {
    typed.current = openId === null ? null : { patchId: openId, left: typedLeft(note, form, adding) };
  });
  useEffect(() => {
    alive.current = true;
    handover.arrived(sceneId);
    return () => {
      alive.current = false;
      if (typed.current) handover.keepTyped(sceneId, typed.current.patchId, typed.current.left);
    };
  }, [handover, sceneId]);
  /** A change was written: when its scene was left meanwhile, it is not kept as typed. */
  const applied = (part: "form" | "adding" | null) => {
    if (open && !alive.current) handover.applied(sceneId, open.patch_id, part);
  };

  // The selected box is the one the 3D view highlights, or the one this card chose by its key.
  // Its fields start from its drawn values each time the box or the sample changes.
  const selectedAt = frame && pick ? selectedIndex(frame, pick, chosen && chosen.pick === pick ? chosen.key : null) : null;
  const selected = frame && selectedAt !== null ? (frame.boxes[selectedAt] ?? null) : null;
  const signature = selected && frame ? JSON.stringify([frame.time_us, selected]) : "";
  const boxId = selected && frame ? boxName(frame.time_us, selected.agent_id, editKeyText(selected)) : "";
  const fresh = selected ? fieldsOf(selected) : null;
  const current: Form | null =
    form && form.signature === signature ? form : fresh ? { box: boxId, signature, fields: fresh, initial: fresh, errors: {} } : null;
  const fields = current?.fields ?? null;
  const errors = current?.errors ?? {};
  // Not while a change is on its way: the box is then drawn with the first of several values.
  const outdated = busy ? null : outdatedText(form, boxId, signature);
  const setFields = (next: BoxFields) => {
    if (current) setForm({ ...current, fields: next });
  };

  /** Select the box at `index` of the drawn frame, by its edit key (null: select none). */
  const choose = (index: number | null): PickRecord | null => {
    const box = frame && index !== null ? frame.boxes[index] : undefined;
    const made = box && index !== null ? toPick(box, index) : null;
    const key = box ? editKeyText(box) : null;
    setChosen(made && key ? { pick: made, key } : null);
    onPick(made);
    return made;
  };

  // A box just added is selected once the frame that holds it is drawn.
  useEffect(() => {
    const wanted = pendingAdd.current;
    if (!wanted || !frame) return;
    const index = frame.boxes.findIndex((box) => box.added_by === wanted);
    const box = index < 0 ? undefined : frame.boxes[index];
    const made = box ? toPick(box, index) : null;
    const key = box ? editKeyText(box) : null;
    if (!made) return;
    pendingAdd.current = null;
    setChosen(key ? { pick: made, key } : null);
    onPick(made);
  }, [frame, onPick]);

  const copyTo = lacking && lacking.pick === pick && selected && editKeyText(selected) === lacking.key ? lacking.agentId : null;
  const lines = useMemo(() => (open ? historyLines(open) : []), [open]);
  const choices = useMemo(
    () =>
      (frame?.boxes ?? [])
        .map((box, index) => ({ box, index }))
        .filter(({ box }) => editKeyOf(box) !== null && fieldsOf(box) !== null),
    [frame],
  );

  /** The patch has another log than the one last read: read it again and say so. */
  const readAgain = async (detail: string): Promise<void> => {
    if (!open || !alive.current) return;
    const again = await readHistory(sceneId, open.patch_id, token);
    if (!alive.current) return;
    if (again.ok) setOpen(again.body);
    if (pick && !pick.trackId) onPick(null);
    setMessage({ kind: "conflict", text: conflictText(detail, again.ok ? null : again.message) });
  };

  /** A change or a new patch failed. The list's numbers can be old all the same: it was written
   *  without an answer, or another program changed the patch. */
  const recheck = ({ status }: { status: number }) => {
    if (ranking.snapshot().shown && (status === 409 || !isRefused(status))) void ranking.check(token);
  };

  /** Append, with the log length last read; a 409 reads the history again and says so. */
  const change = async (
    send: (expected: number) => Promise<Answer<PatchHistory>>,
  ): Promise<PatchHistory | null> => {
    if (!open) return null;
    const answer = await send(open.entries);
    if (answer.ok) {
      ranking.noteHistory(sceneId, open.patch_id, answer.body.entries);
      setOpen(answer.body);
      return answer.body;
    }
    recheck(answer);
    if (answer.status === 409) await readAgain(answer.message);
    else setMessage({ kind: "error", text: answer.message });
    // The scene was left before the answer, or before the patch was read again.
    if (!alive.current) handover.notice(lateText("change", sceneId, open.patch_id, answer));
    return null;
  };

  const run = async (work: () => Promise<void>) => {
    if (busy) return;
    onPause();
    setBusy(true);
    setMessage(null);
    try {
      await work();
    } finally {
      setBusy(false);
    }
  };

  /** Show the patch just read, with what was typed for it before. Another open patch keeps
   *  what was typed for it. */
  const enter = (body: PatchHistory): Typed | null => {
    const switched = open !== null && open.patch_id !== body.patch_id;
    if (switched) handover.keepTyped(sceneId, open.patch_id, typed.current?.left ?? null);
    const kept = handover.takeTyped(sceneId, body.patch_id);
    if (kept || switched) {
      setNote(kept?.note ?? "");
      setForm(kept?.form ?? null);
      setAdding(kept?.adding ?? null);
      setAddErrors({});
      setLacking(null);
    }
    setOpen(body);
    return kept;
  };

  const openPatch = (patchId: string) =>
    void run(async () => {
      const answer = await readHistory(sceneId, patchId, token);
      if (!alive.current) return;
      if (answer.ok) {
        const kept = enter(answer.body);
        focusNext.current = "list";
        if (kept) setMessage({ kind: "done", text: typedText(kept) });
      } else {
        setMessage({ kind: "error", text: answer.message });
      }
    });

  /** What the list of scenes asked for, now that its scene is on screen: its patch with the
   *  queue, or only the scene. No patch is started. */
  const openListed = ({ patchId, said, suggestedId }: Wanted) => {
    const openNone = (why: string) => {
      if (newId === "") setNewId(suggestedId);
      focusNext.current = "head";
      const has = suggestedId === "" ? "is on screen already" : `has no patch ${suggestedId}`;
      setMessage({ kind: "done", text: openId === null ? why : `Scene ${sceneId} ${has}, and its patch ${openId} stays open.` });
    };
    if (patchId === null) {
      openNone(said);
      return;
    }
    if (patchId === openId) {
      setQueueOn(true);
      focusNext.current = "head";
      setMessage({ kind: "done", text: said });
      return;
    }
    void run(async () => {
      const answer = await readHistory(sceneId, patchId, token);
      if (!alive.current) return;
      if (!answer.ok && answer.status === 404) {
        openNone(noPatchText(sceneId, patchId));
        void ranking.check(token); // its line may still say that the scene has the patch
        return;
      }
      if (!answer.ok) {
        focusNext.current = "head";
        setMessage({ kind: "error", text: `Scene ${sceneId} is on screen, but patch ${patchId} was not opened: ${answer.message}` });
        return;
      }
      const kept = enter(answer.body);
      setQueueOn(true);
      focusNext.current = "head";
      setMessage({ kind: "done", text: kept ? `${said} ${typedText(kept)}` : said });
    });
  };
  useEffect(() => {
    const wanted = handover.take(sceneId);
    // After this effect, not inside it: opening sets this panel's state.
    if (wanted) queueMicrotask(() => openListed(wanted));
  });
  const openScene = (wanted: Wanted) => {
    if (busy) return;
    onPause();
    if (wanted.sceneId === sceneId) {
      openListed(wanted);
      return;
    }
    handover.want(wanted);
    goToViewLocation({ scene: wanted.sceneId });
  };

  const start = (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const problem = patchIdProblem(newId);
    setNewIdError(problem ?? undefined);
    if (problem) return;
    void run(async () => {
      const answer = await startPatch(sceneId, newId, token);
      if (!answer.ok) recheck(answer);
      if (!answer.ok && !alive.current) {
        handover.notice(lateText("start", sceneId, newId, answer));
      } else if (answer.ok) {
        ranking.noteHistory(sceneId, answer.body.patch_id, answer.body.entries);
        setOpen(answer.body);
        focusNext.current = "list";
        setNewId("");
        setAsked((count) => count + 1);
        setMessage({ kind: "done", text: `Started patch ${answer.body.patch_id}.` });
      } else {
        setMessage({ kind: "error", text: answer.message });
      }
    });
  };

  const sendAll = async (edits: PatchEdit[]) => {
    if (!open) return;
    let written = 0;
    let expected = open.entries;
    for (const edit of edits) {
      const body = await change(() => appendEdit(sceneId, open.patch_id, edit, expected, token));
      if (!body) {
        if (written > 0 && !alive.current) {
          handover.notice(`${written} of the ${edits.length} changes made there together were written before that one.`);
        } else if (written > 0) {
          setMessage((current) => ({
            kind: current?.kind ?? "error",
            text: `${written} of ${edits.length} changes were written before this one. ${current?.text ?? ""}`,
          }));
        }
        return;
      }
      written += 1;
      expected = body.entries;
    }
    applied("form");
    // Nothing is left to apply until the box is drawn again with the new values.
    setForm((kept) => (kept ? { ...kept, initial: kept.fields } : kept));
    setNote("");
    setMessage({ kind: "done", text: edits.length === 1 ? "Applied 1 change." : `Applied ${edits.length} changes.` });
  };

  const apply = (event: FormEvent) => {
    event.preventDefault();
    if (busy || !selected || !frame || !current) return;
    const result = editsFor(selected, frame.time_us, current.initial, current.fields, note);
    setForm({ ...current, errors: result.errors });
    if (Object.keys(result.errors).length > 0) return;
    if (result.edits.length === 0) {
      setMessage({ kind: "done", text: "Nothing to apply: the fields hold the box's values. Change a field first." });
      return;
    }
    void run(() => sendAll(result.edits));
  };

  const remove = () => {
    if (busy || !selected || !frame) return;
    const edit = deleteEdit(selected, frame.time_us, note);
    if (!edit) return;
    void run(async () => {
      if (await change((expected) => appendEdit(sceneId, open?.patch_id ?? "", edit, expected, token))) {
        applied("form");
        focusNext.current = "list";
        choose(null);
        setForm(null); // what was typed for the deleted box is not kept for later
        setNote("");
        setMessage({ kind: "done", text: "Deleted the box. Undo puts it back." });
      }
    });
  };

  const add = (event: FormEvent) => {
    event.preventDefault();
    if (busy || !adding || !frame) return;
    const result = addEdit(adding, frame.time_us, note);
    setAddErrors(result.errors);
    const edit = result.edit;
    if (!edit) return;
    void run(async () => {
      const body = await change((expected) => appendEdit(sceneId, open?.patch_id ?? "", edit, expected, token));
      if (body) {
        applied("adding");
        focusNext.current = "list";
        setAdding(null);
        setNote("");
        pendingAdd.current = lastEntryId(body);
        setMessage({ kind: "done", text: `Added the box as ${lastEntryId(body) ?? "a new edit"}.` });
      }
    });
  };

  // Undo and Redo stay focusable while they cannot act (aria-disabled): the press does nothing.
  const step = (kind: "undo" | "redo") => {
    if (!open || !stepText(open, kind)) return;
    void run(async () => {
      const body = await change((expected) => appendStep(sceneId, open.patch_id, kind, expected, token));
      if (body) {
        // Undo and redo can put a box back or take one out, which moves the boxes after it.
        if (pick && !pick.trackId) onPick(null);
        setMessage({ kind: "done", text: kind === "undo" ? "Undone." : "Redone." });
      }
    });
  };

  const startAdd = () => {
    if (busy || !frame) return;
    const agentId = selected?.agent_id ?? agents[0]?.agent_id ?? "";
    setAdding(addFieldsFor(frame, selected, agentId));
    setAddErrors({});
    focusNext.current = "agent";
  };

  const onDone = (text: string) => {
    applied(null);
    setNote("");
    setMessage({ kind: "done", text });
  };
  const onError = (text: string) => setMessage({ kind: "error", text });
  const selectFor = (index: number | null, agentId: string | null) => {
    const made = choose(index);
    const box = index === null ? undefined : frame?.boxes[index];
    setLacking(made && box && agentId !== null ? { pick: made, key: editKeyText(box), agentId } : null);
  };

  let body: ReactNode = null;
  if (shown && !open) {
    body = (
      <>
        {list.state === "loading" ? <p className="muted">Reading the scene's patches…</p> : null}
        {list.state === "error" ? (
          <p className="edit-message" data-kind="error">
            The viewer could not list the scene's patches: {list.message}{" "}
            <button type="button" className="link" onClick={() => setAsked((count) => count + 1)}>
              Try again
            </button>
          </p>
        ) : null}
        {list.state === "ready" && !list.list.available ? <p className="edit-message">{list.list.reason}</p> : null}
        {list.state === "ready" && list.list.available ? (
          <>
            <p className="muted">
              Changes go into an annotation patch, a file kept beside the scenes. The scene and the dataset are never changed.
            </p>
            {list.list.patches.length > 0 ? (
              <ul className="edit-patches" aria-label="Patches of this scene">
                {list.list.patches.map((entry) => {
                  const reason = unusableReason(entry);
                  return (
                    <li key={entry.patch_id}>
                      <button type="button" className="ghost" disabled={reason !== null} aria-disabled={busy} onClick={() => openPatch(entry.patch_id)}>
                        Open {entry.patch_id}
                      </button>{" "}
                      <span className="muted">{reason ?? listedSummary(entry)}</span>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p className="muted">This scene has no patch yet.</p>
            )}
            <form className="edit-form" onSubmit={start} noValidate>
              <Field name="patch-id" label="New patch id" value={newId} error={newIdError} numeric={false} onChange={setNewId} />
              <button type="submit" className="ghost" aria-disabled={busy}>
                Start a patch
              </button>
            </form>
          </>
        ) : null}
      </>
    );
  } else if (open) {
    const undoText = stepText(open, "undo");
    const redoText = stepText(open, "redo");
    const fieldsReady = selected && fields && frame && !identicalRow(frame, selected);
    body = (
      // Another patch is another set of plans, lists and fields.
      <Fragment key={open.patch_id}>
        <p className="edit-summary">
          Patch <strong>{open.patch_id}</strong>: {patchSummary(open)} The 3D view shows the boxes with this patch applied.
        </p>
        <div className="edit-actions">
          <button type="button" className="ghost" aria-disabled={busy || !undoText} aria-describedby={undoId} onClick={() => step("undo")}>
            Undo
          </button>
          <button type="button" className="ghost" aria-disabled={busy || !redoText} aria-describedby={redoId} onClick={() => step("redo")}>
            Redo
          </button>
        </div>
        <p className="muted edit-step" id={undoId}>
          {undoText ?? "Nothing to undo."}
        </p>
        <p className="muted edit-step" id={redoId}>
          {redoText ?? "Nothing to redo."}
        </p>
        <AnnotationQueuePanel
          sceneId={sceneId}
          open={open}
          on={queueOn}
          onShow={setQueueOn}
          frame={frame}
          times={times}
          playheadUs={playheadUs}
          pick={pick}
          names={names}
          token={token}
          note={note}
          busy={busy}
          run={run}
          change={change}
          onDone={onDone}
          onSay={(text) => setMessage({ kind: "done", text })}
          onError={onError}
          onPause={onPause}
          onJump={onJump}
          onSelect={selectFor}
        />
        <label className="edit-field">
          <span>Box at this sample</span>
          <select
            ref={listRef}
            value={selected && selectedAt !== null ? String(selectedAt) : ""}
            onChange={(event) => choose(event.target.value === "" ? null : Number(event.target.value))}
          >
            <option value="">{choices.length === 0 ? "No box at this sample" : "Choose a box"}</option>
            {choices.map(({ box, index }) => (
              <option key={index} value={String(index)}>
                {boxLabel(box, names)}
              </option>
            ))}
          </select>
        </label>
        {!selected ? <p className="muted">Choose a box here or click one in the 3D view.</p> : null}
        {selected && frame && identicalRow(frame, selected) ? (
          <p className="edit-message" data-kind="error">
            Another box of this sample has exactly the same values, so no key can name this one and a patch cannot edit it.
            Fix the dataset or prepare the scene again.
          </p>
        ) : null}
        {fieldsReady && fields ? (
          <form className="edit-form" aria-label="Selected box" onSubmit={apply} noValidate>
            {outdated ? <p className="edit-message">{outdated}</p> : null}
            <BoxInputs fields={fields} errors={errors} onChange={setFields} />
            <div className="edit-actions">
              <button type="submit" className="ghost" aria-disabled={busy}>
                Apply changes
              </button>
              <button type="button" className="ghost edit-delete" aria-disabled={busy} onClick={remove}>
                Delete box
              </button>
            </div>
          </form>
        ) : null}
        <Field
          name="note"
          label="Note for the next change (optional)"
          value={note}
          error={errors.note ?? addErrors.note}
          numeric={false}
          onChange={setNote}
        />
        {adding ? (
          <form className="edit-form" aria-label="New box" onSubmit={add} noValidate>
            <label className="edit-field">
              <span>Agent</span>
              <select ref={agentRef} value={adding.agent} onChange={(event) => setAdding({ ...adding, agent: event.target.value })}>
                {agents.map((agent) => (
                  <option key={agent.agent_id} value={agent.agent_id}>
                    {names.get(agent.agent_id) ?? agent.agent_id}
                  </option>
                ))}
              </select>
            </label>
            {addErrors.agent ? <p className="edit-problem">{addErrors.agent}</p> : null}
            <BoxInputs fields={adding} errors={addErrors} onChange={setAdding} />
            <Field
              name="track"
              label="Track id (optional)"
              value={adding.track}
              error={addErrors.track}
              numeric={false}
              onChange={(value) => setAdding({ ...adding, track: value })}
            />
            <div className="edit-actions">
              <button type="submit" className="ghost" aria-disabled={busy}>
                Add box
              </button>
              <button
                type="button"
                className="link"
                onClick={() => {
                  focusNext.current = "add";
                  setAdding(null);
                }}
              >
                Cancel
              </button>
            </div>
          </form>
        ) : (
          <button ref={addRef} type="button" className="ghost" disabled={!frame} aria-disabled={busy} onClick={startAdd}>
            Add a box…
          </button>
        )}
        <AnnotationPropagatePanel
          sceneId={sceneId}
          open={open}
          frame={frame}
          selected={fieldsReady ? selected : null}
          signature={signature}
          copyTo={copyTo}
          names={names}
          token={token}
          note={note}
          busy={busy}
          run={run}
          change={change}
          onDone={onDone}
          onBehind={readAgain}
          onError={onError}
        />
        <AnnotationSuggestPanel
          sceneId={sceneId}
          open={open}
          frame={frame}
          agents={agents}
          names={names}
          runs={runs}
          runNote={runNote}
          shownRun={shownRun}
          token={token}
          note={note}
          busy={busy}
          run={run}
          change={change}
          onDone={onDone}
          onBehind={readAgain}
          onError={onError}
        />
        <LabelExportPanel sceneId={sceneId} open={open} names={names} token={token} busy={busy} />
        <h4 className="edit-history-head">History</h4>
        {lines.length === 0 ? <p className="muted">The patch has no entries yet.</p> : null}
        {/* A stop of its own for Tab: a long history scrolls and holds no control. */}
        <ol className="edit-history" aria-label="Patch history" tabIndex={0}>
          {lines.map((line) => (
            <li key={line.id} data-state={line.state || undefined}>
              <span className="edit-line">{line.text}</span>
              {lineWhere(line, names) ? <span className="muted"> · {lineWhere(line, names)}</span> : null}
              {line.state ? <span className="edit-state"> · {line.state}</span> : null}
              {line.note ? <span className="muted edit-note"> · “{line.note}”</span> : null}
            </li>
          ))}
        </ol>
      </Fragment>
    );
  }

  return (
    <section className="side-card edit-card" aria-label="Edit boxes">
      <h3 ref={headRef} tabIndex={-1}>
        Edit boxes
        {open ? (
          <button
            type="button"
            className="link side-card-action"
            aria-disabled={busy}
            onClick={() => {
              if (busy) return;
              focusNext.current = "head";
              // What was typed for this patch is back when it is opened again.
              handover.keepTyped(sceneId, open.patch_id, typedLeft(note, form, adding));
              setNote("");
              setForm(null);
              setOpen(null);
              setQueueOn(false);
              setAdding(null);
              setAsked((count) => count + 1);
            }}
          >
            Close patch
          </button>
        ) : (
          <button
            type="button"
            className="link side-card-action"
            aria-expanded={shown}
            onClick={() => {
              setMessage(null);
              handover.show(!shown);
              // Nothing looked after the list of scenes while the card was closed.
              if (!shown && ranking.snapshot().shown) void ranking.check(token);
            }}
          >
            {shown ? "Hide" : "Show"}
          </button>
        )}
      </h3>
      <div role="status">
        {message ? (
          <p className="edit-message" data-kind={message.kind}>
            {message.text}
          </p>
        ) : null}
        {notices.map((text, index) => (
          <p key={index} className="edit-message" data-kind="error">
            {text}
          </p>
        ))}
      </div>
      {notices.length > 0 ? (
        <button
          type="button"
          className="link"
          onClick={() => {
            focusNext.current = "head";
            handover.clearNotices();
          }}
        >
          Dismiss what was said about another scene
        </button>
      ) : null}
      {shown || open ? (
        <AnnotationLibraryPanel
          ranking={ranking}
          sceneId={sceneId}
          scenes={scenes}
          openId={openId}
          unavailable={list.state === "ready" && !list.list.available}
          busy={busy}
          token={token}
          onOpen={openScene}
        />
      ) : null}
      {body}
    </section>
  );
}
