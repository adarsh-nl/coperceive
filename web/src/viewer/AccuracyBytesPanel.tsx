// SPDX-License-Identifier: Apache-2.0
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { createPortal } from "react-dom";
import { apiBase, authHeaders, errorDetail } from "../api/client";
import { useFocusTrap } from "../desktop/components/useFocusTrap";
import { hasDesktopController, isTauriEnvironment, pickSavePath, saveExportedFile } from "../desktop/local";
import {
  SENT_CHOICES,
  budgetRequest,
  bytesOf,
  isBudgetView,
  joinedRuns,
  optionHint,
  scoredRuns,
  thresholdChoices,
  type BudgetView,
} from "./accuracyBytes";
import type { RunInfo } from "./predictionTypes";
import "./accuracyBytes.css";

type Props = {
  /** The runs of the scene shown, null while its list loads. */
  runs: readonly RunInfo[] | null;
  token: string;
  /** The window opens: the viewer pauses, so that no other scene takes the runs and the report away behind it. */
  onOpen: () => void;
};

type Load = { state: "idle" } | { state: "loading" } | { state: "error"; message: string } | { state: "ready"; view: BudgetView };

const errorText = (error: unknown) => (error instanceof Error ? error.message : "The request failed.");

/** Saves the files of the report shown, in one zip: the desktop app asks where, a browser downloads it. */
async function saveArchive(view: BudgetView): Promise<string> {
  const bytes = bytesOf(view.archive);
  if (isTauriEnvironment() || hasDesktopController()) {
    const path = await pickSavePath(view.archive_name, "zip");
    if (!path) return "Nothing was saved.";
    await saveExportedFile(undefined, bytes);
    return `Saved ${view.files.length} files in ${path}.`;
  }
  const url = URL.createObjectURL(new Blob([bytes], { type: "application/zip" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = view.archive_name;
  link.click();
  // Let go of the file once the browser has started saving it.
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return `Your browser saves ${view.files.length} files as ${view.archive_name}.`;
}

function Report({ view }: { view: BudgetView }) {
  const [saved, setSaved] = useState("");
  const { header, rows } = view.table;
  const last = header.length - 1;
  // As in the command's own table: a number, the run and what it sent, then numbers, then the remark.
  const side = (column: number) => (column >= 3 && column < last ? "accuracy-number" : undefined);
  return (
    <div className="accuracy-report">
      {view.figure_png ? (
        <img
          src={`data:image/png;base64,${view.figure_png}`}
          alt="Plot of accuracy against mean bytes per frame. The number at each point is the first column of the table below, which holds every value of the plot. The runs that a line joins are named under the plot."
        />
      ) : (
        <p className="accuracy-note">{view.no_figure}</p>
      )}
      <p className="accuracy-caption">{view.caption}</p>
      {joinedRuns(view).map((text, index) => (
        <p className="accuracy-joined" key={index}>
          {text}
        </p>
      ))}
      {view.remarks.length > 0 ? (
        <ul className="accuracy-remarks" aria-label="Warnings and notes">
          {view.remarks.map((text, index) => (
            <li key={`${index}-${text}`}>{text}</li>
          ))}
        </ul>
      ) : null}
      <div className="accuracy-table-wrap" role="region" aria-label="Table of accuracy and bytes per frame" tabIndex={0}>
        <table>
          <thead>
            <tr>
              {header.map((name, column) => (
                <th scope="col" key={`${column}-${name}`} className={side(column)}>
                  {name || "No."}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row[0]}>
                {row.map((cell, column) =>
                  column === 1 ? (
                    <th scope="row" key={column}>
                      {cell}
                    </th>
                  ) : (
                    <td key={column} className={side(column)}>
                      {cell}
                    </td>
                  ),
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="accuracy-actions">
        <button
          type="button"
          className="ghost"
          onClick={() => {
            setSaved("");
            saveArchive(view).then(setSaved, (error: unknown) => setSaved(`The files were not saved: ${errorText(error)}`));
          }}
        >
          Save the files
        </button>
        <span className="muted">{view.files.join(", ")}</span>
      </div>
      <p role="status" className="accuracy-saved">
        {saved}
      </p>
    </div>
  );
}

function AccuracyDialog({ runs, token, onClose }: { runs: readonly RunInfo[]; token: string; onClose: () => void }) {
  const titleId = useId();
  const box = useRef<HTMLDivElement>(null);
  const asking = useRef<AbortController | null>(null);
  const [chosen, setChosen] = useState<readonly string[]>([]);
  const [sent, setSent] = useState<ReadonlyMap<string, string>>(new Map());
  const [threshold, setThreshold] = useState("");
  const [load, setLoad] = useState<Load>({ state: "idle" });
  useFocusTrap(box, true, onClose);
  useEffect(() => () => asking.current?.abort(), []);

  const listed = runs.filter((run) => chosen.includes(run.run_id)).map((run) => run.run_id);
  const thresholds = thresholdChoices(runs, listed);

  /** Every choice takes the report away: what is shown and saved is always that of the choices. */
  const changed = () => {
    asking.current?.abort();
    setLoad({ state: "idle" });
  };
  const compare = async (event: FormEvent) => {
    event.preventDefault();
    asking.current?.abort();
    const controller = new AbortController();
    asking.current = controller;
    const settle = (next: Load) => {
      if (!controller.signal.aborted) setLoad(next);
    };
    setLoad({ state: "loading" });
    try {
      const response = await fetch(`${apiBase()}/api/communication-budget`, {
        method: "POST",
        headers: { ...authHeaders(token), "Content-Type": "application/json", "X-Coperceive-Request": "1" },
        body: JSON.stringify(budgetRequest(listed, sent, thresholds.includes(threshold) ? threshold : "")),
        signal: controller.signal,
      });
      if (!response.ok) {
        settle({ state: "error", message: await errorDetail(response) });
        return;
      }
      const body: unknown = await response.json();
      settle(isBudgetView(body) ? { state: "ready", view: body } : { state: "error", message: "The server's answer was incomplete." });
    } catch (error) {
      settle({ state: "error", message: errorText(error) });
    }
  };

  const hint = load.state === "error" ? optionHint(load.message) : null;
  return createPortal(
    <div className="dialog-back" role="presentation" onMouseDown={onClose}>
      <div
        ref={box}
        className="dialog accuracy-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Tab") return; // the focus trap listens at the document
          // The viewer's shortcuts listen at the window; none of them is for this dialog.
          event.stopPropagation();
          if (event.key === "Escape") onClose();
        }}
      >
        <div className="dialog-head">
          <h2 id={titleId}>Accuracy against bytes per frame</h2>
          <button type="button" className="ghost" onClick={onClose}>
            Close
          </button>
        </div>
        <p className="muted">
          Sets the accuracy of evaluated runs beside the measured bytes that the other agents sent the receiver in each frame, as{" "}
          <code>coperceive eval budget</code> does. It covers every scene the runs were scored on, not only the one on screen.
        </p>
        {runs.length < 2 ? (
          <p className="accuracy-note">
            This scene has {runs.length === 0 ? "no evaluated run" : "one evaluated run"}, and the comparison needs two. Score a run with{" "}
            <code>coperceive eval run</code>, then open this window again.
          </p>
        ) : (
          <form onSubmit={(event) => void compare(event)}>
            <fieldset className="accuracy-runs">
              <legend>Evaluated runs of this scene: choose two or more</legend>
              {runs.map(({ run_id: id }) => (
                <div key={id}>
                  <label>
                    <input
                      type="checkbox"
                      checked={chosen.includes(id)}
                      onChange={(event) => {
                        const on = event.target.checked;
                        setChosen((before) => (on ? [...before, id] : before.filter((item) => item !== id)));
                        changed();
                      }}
                    />
                    <span>{id}</span>
                  </label>
                  <select
                    aria-label={`Sent by the agents of ${id}`}
                    disabled={!chosen.includes(id)}
                    value={sent.get(id) ?? ""}
                    onChange={(event) => {
                      const kind = event.target.value;
                      setSent((before) => new Map(before).set(id, kind));
                      changed();
                    }}
                  >
                    {SENT_CHOICES.map((choice) => (
                      <option key={choice.value} value={choice.value}>
                        {choice.label}
                      </option>
                    ))}
                  </select>
                </div>
              ))}
            </fieldset>
            <div className="accuracy-actions">
              <label>
                Accuracy at
                <select
                  value={thresholds.includes(threshold) ? threshold : ""}
                  onChange={(event) => {
                    setThreshold(event.target.value);
                    changed();
                  }}
                >
                  <option value="">The evaluation's display threshold</option>
                  {thresholds.map((value) => (
                    <option key={value} value={value}>
                      {value}
                    </option>
                  ))}
                </select>
              </label>
              <button type="submit" className="primary" disabled={listed.length < 2}>
                Compare
              </button>
            </div>
          </form>
        )}
        <p role="status" className="muted accuracy-state">
          {load.state === "loading" ? "Reading the runs and their scenes. A dataset on a cluster takes longer the first time." : ""}
          {load.state === "ready" ? "The report is below." : ""}
        </p>
        {load.state === "error" ? (
          <div role="alert" className="accuracy-note">
            <p>{load.message}</p>
            {hint ? <p>{hint}</p> : null}
          </div>
        ) : null}
        {load.state === "ready" ? <Report view={load.view} /> : null}
      </div>
    </div>,
    document.body,
  );
}

/**
 * The side-panel section "Accuracy against bytes": it opens a window that compares two or
 * more evaluated runs of the scene. It asks the server for nothing until Compare is chosen.
 */
export default function AccuracyBytesPanel({ runs, token, onOpen }: Props) {
  const [open, setOpen] = useState(false);
  return (
    <section className="side-card accuracy-card" aria-label="Accuracy against bytes">
      <h3>
        Accuracy against bytes
        <button
          type="button"
          className="link side-card-action"
          aria-haspopup="dialog"
          disabled={runs === null}
          onClick={() => {
            onOpen();
            setOpen(true);
          }}
        >
          Open
        </button>
      </h3>
      {open && runs ? <AccuracyDialog runs={scoredRuns(runs)} token={token} onClose={() => setOpen(false)} /> : null}
    </section>
  );
}
