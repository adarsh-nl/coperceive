// SPDX-License-Identifier: Apache-2.0
import { useEffect, useId, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import type { PatchHistory } from "./annotationEdit";
import type { Answer } from "./annotationApi";
import Field from "./AnnotationField";
import {
  canSend,
  exportProblems,
  fieldsFor,
  formatRows,
  leftOutLine,
  optionNote,
  outcomeLines,
  stageOf,
  stageTitle,
  type ExportFields,
  type ExportProblems,
  type LabelExportView,
} from "./labelExport";
import { readLabelExport, startLabelExport } from "./labelExportApi";
import "./labelExport.css";

/** How often the dialog asks whether a running check or export has ended. */
const POLL_MS = 1000;
const NO_PROBLEMS: ExportProblems = { params: {} };

type Props = { sceneId: string; open: PatchHistory; names: ReadonlyMap<string, string>; token: string };

/** Export labels… of Edit boxes: the button, and its dialog while that is open. Like the card's
 *  other buttons it waits while a change, or a patch to open, is on its way (`busy`): another
 *  patch would take the dialog away. */
export default function LabelExportPanel({ busy, ...props }: Props & { busy: boolean }) {
  const [shown, setShown] = useState(false);
  return (
    <div className="edit-actions">
      <button
        type="button"
        className="ghost"
        aria-haspopup="dialog"
        aria-disabled={busy}
        onClick={() => {
          if (!busy) setShown(true);
        }}
      >
        Export labels…
      </button>
      {shown ? <LabelExportDialog {...props} onClose={() => setShown(false)} /> : null}
    </div>
  );
}

/**
 * The dialog: the folders and the adapter's parameters, a check that writes nothing and says
 * what the format cannot hold for this patch, and then the export. Both run in the server, which
 * is asked while one runs; closing the dialog or leaving the scene does not stop them. They end
 * with the server, which the desktop app stops with the viewer window.
 */
function LabelExportDialog({ sceneId, open, names, token, onClose }: Props & { onClose: () => void }) {
  const patchId = open.patch_id;
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const titleRef = useRef<HTMLHeadingElement | null>(null);
  const [view, setView] = useState<LabelExportView | null>(null);
  const [asked, setAsked] = useState(0);
  const [failure, setFailure] = useState<string | null>(null);
  const [edited, setEdited] = useState<ExportFields | null>(null);
  const [problems, setProblems] = useState<ExportProblems>(NO_PROBLEMS);
  const [leaveOut, setLeaveOut] = useState(false);
  const [sending, setSending] = useState(false);
  // Set by a press of Check or Write: focus goes to the result's title once there is one.
  const focusTitle = useRef(false);
  const id = useId();

  // Modal: the page behind is inert, Escape closes, and closing gives focus back to the button.
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);

  const running = view?.run?.state === "running";
  useEffect(() => {
    if (view !== null && !running) return;
    let active = true;
    const read = async () => {
      const answer = await readLabelExport(sceneId, patchId, token);
      if (!active) return;
      if (answer.ok) setView(answer.body);
      setFailure(answer.ok ? null : answer.message);
    };
    const timer = window.setTimeout(() => void read(), view === null ? 0 : POLL_MS);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [view, running, asked, sceneId, patchId, token]);

  const fields = edited ?? (view ? fieldsFor(view) : null);
  const stage = view && fields ? stageOf(view, fields, open.entries) : null;
  const busy = sending || running;
  useEffect(() => {
    if (!focusTitle.current || !titleRef.current) return;
    focusTitle.current = false;
    titleRef.current.focus();
  });

  const send = async (write: boolean) => {
    if (busy || !fields) return;
    const found = exportProblems(fields);
    setProblems(found);
    if (!canSend(found)) return;
    setSending(true);
    setFailure(null);
    setEdited(fields);
    const answer: Answer<LabelExportView> = await startLabelExport(
      sceneId,
      patchId,
      fields,
      { write, leaveOut: write && leaveOut },
      open.entries,
      token,
    );
    setSending(false);
    if (answer.ok) {
      focusTitle.current = true;
      setView(answer.body);
      setLeaveOut(false);
    } else {
      setFailure(answer.message);
    }
  };
  const check = (event: FormEvent) => {
    event.preventDefault();
    void send(false);
  };
  const change = (next: Partial<ExportFields>) => {
    if (fields) setEdited({ ...fields, ...next });
    setLeaveOut(false);
  };

  const parts = stage?.kind === "checked" || stage?.kind === "written" ? stage.outcome.left_out : [];
  const undecided = stage?.kind === "checked" && parts.length > 0 && !leaveOut;
  const note = stage?.kind === "refused" ? optionNote(stage.run.problem ?? "") : null;
  return (
    <dialog
      ref={dialogRef}
      className="dialog label-export"
      role="dialog"
      aria-modal="true"
      aria-labelledby={`${id}-title`}
      onKeyDown={(event) => event.stopPropagation()}
      onCancel={onClose}
    >
      <div className="dialog-head">
        <h2 id={`${id}-title`}>Export labels</h2>
        <button type="button" className="ghost" onClick={onClose}>
          Close
        </button>
      </div>
      <p>
        Writes the label files of this scene again with patch <strong>{patchId}</strong> applied, in the raw dataset's own
        format, into a new folder. The raw dataset, the scene and the patch are only read.
      </p>
      {view === null && failure === null ? <p className="muted">Reading what the format holds…</p> : null}
      {view?.unavailable ? <p className="edit-message">{view.unavailable}</p> : null}
      {view?.format && fields ? (
        <>
          <details>
            <summary>
              {/* One item: the panel's summaries are flex rows, which would take the sentence apart. */}
              <span>
                The format is <strong>{view.format.dataset}</strong>. What it can hold
              </span>
            </summary>
            <dl>
              {formatRows(view.format).map(([term, text]) => (
                <div key={term} style={{ display: "contents" }}>
                  <dt>{term}</dt>
                  <dd>{text}</dd>
                </div>
              ))}
            </dl>
          </details>
          {open.edits_in_effect === 0 ? (
            <p className="edit-message">This patch has no edit in effect: every label file would be written as it is recorded.</p>
          ) : null}
          <form className="edit-form" onSubmit={check} noValidate>
            <p className="muted">Both folders are on the computer that Coperceive's server runs on; for the desktop app, this one.</p>
            <Field
              name="raw"
              label="Raw dataset folder: the one the scene was prepared from"
              value={fields.raw}
              error={problems.raw}
              numeric={false}
              onChange={(raw) => change({ raw })}
            />
            <Field
              name="out"
              label="New folder: it must not exist yet"
              value={fields.out}
              error={problems.out}
              numeric={false}
              onChange={(out) => change({ out })}
            />
            {view.params.map(({ name }) => (
              <Field
                key={name}
                name={`param-${name}`}
                label={`Prepared with ${name}`}
                value={fields.params[name] ?? ""}
                error={problems.params[name]}
                numeric={false}
                onChange={(value) => change({ params: { ...fields.params, [name]: value } })}
              />
            ))}
            <div className="edit-actions">
              <button type="submit" className="ghost" aria-disabled={busy}>
                Check
              </button>
              <span className="muted">Reads the raw label files and writes nothing.</span>
            </div>
          </form>
        </>
      ) : null}
      <div role="status">
        {failure !== null ? (
          <p className="edit-message" data-kind="error">
            {failure}{" "}
            {view === null || running ? (
              <button type="button" className="link" onClick={() => setAsked((count) => count + 1)}>
                Try again
              </button>
            ) : null}
          </p>
        ) : null}
        {stage && stage.kind !== "ask" ? (
          <h3 ref={titleRef} tabIndex={-1}>
            {stageTitle(stage)}
          </h3>
        ) : null}
        {stage?.kind === "other" ? (
          <p>
            Patch {stage.run.patch_id} of scene {stage.run.scene_id} is being {stage.run.write ? "exported" : "checked"}. One runs
            at a time: wait until it has ended.
          </p>
        ) : null}
        {stage?.kind === "running" ? (
          <p>
            This can take a while for a long scene. You can close this dialog or choose another scene in the viewer: it goes on,
            and Export labels… shows how it ended. In the desktop app, keep the viewer window open until then: closing it, or
            opening another dataset, stops it.
          </p>
        ) : null}
        {stage?.kind === "refused" ? (
          <p className="edit-message" data-kind="error">
            {stage.run.problem}
            {note ? `\n${note}` : ""}
          </p>
        ) : null}
        {stage?.kind === "written" ? (
          <p>
            They are in <code>{stage.run.folder}</code>. <code>coperceive-label-export.json</code> in it counts the boxes of every
            file.
            {stage.run.entries === open.entries ? "" : ` The patch has changed since: it had ${stage.run.entries} log entries then.`}
          </p>
        ) : null}
        {stage?.kind === "checked" ? <p>Nothing is written yet. The new folder would hold:</p> : null}
        {stage?.kind === "checked" || stage?.kind === "written" ? (
          <ul className="edit-places">
            {outcomeLines(stage.outcome).map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        ) : null}
        {parts.length > 0 ? <p id={`${id}-parts`}>{stage?.kind === "written" ? "Left out:" : "The format cannot hold:"}</p> : null}
        {parts.length > 0 ? (
          <ul className="edit-places" aria-labelledby={`${id}-parts`} tabIndex={0}>
            {parts.map((part, index) => (
              <li key={index}>{leftOutLine(part, names)}</li>
            ))}
          </ul>
        ) : null}
      </div>
      {stage?.kind === "checked" ? (
        <>
          {parts.length > 0 ? (
            <label className="edit-check">
              <input type="checkbox" checked={leaveOut} onChange={(event) => setLeaveOut(event.target.checked)} />
              Leave these out of the export, and list them in its manifest
            </label>
          ) : null}
          <div className="edit-actions">
            <button
              type="button"
              className="ghost"
              aria-disabled={busy || undecided}
              aria-describedby={undecided ? `${id}-undecided` : undefined}
              onClick={() => {
                if (!undecided) void send(true);
              }}
            >
              Write the folder
            </button>
            {undecided ? (
              <span className="muted" id={`${id}-undecided`}>
                Tick the box to leave them out, or change the patch.
              </span>
            ) : null}
          </div>
        </>
      ) : null}
    </dialog>
  );
}
