// SPDX-License-Identifier: Apache-2.0
/**
 * The results side of a sweep on the Sweeps page: the results matrix of its cells by their
 * fault values, each with its state in words, its run id and, once it has completed, an
 * Open run button; and the list of submitted sweeps kept on this computer.
 */
import type { ArrayCell } from "./sweepArrayPlan";
import {
  axisLabel,
  canOpenCell,
  matrixKey,
  sweepMatrix,
  taskStateText,
  type ArrayTaskState,
  type SavedSweep,
} from "./sweepResults";

/** Open run for one cell: enabled only once its task has completed and nothing else opens. */
export function OpenRunButton({
  cell,
  task,
  busy,
  onOpen,
}: {
  cell: ArrayCell;
  task: ArrayTaskState | undefined;
  /** The run id being opened, or "" when nothing is. */
  busy: string;
  onOpen: (runId: string) => void;
}) {
  return (
    <button
      type="button"
      className="c-secondary"
      disabled={!canOpenCell(task) || busy !== ""}
      aria-label={`Open run ${cell.run_id} in the viewer`}
      onClick={() => onOpen(cell.run_id)}
    >
      {busy === cell.run_id ? "Opening…" : "Open run"}
    </button>
  );
}

/** A cell's score in words and numbers; nothing before the scores were asked for. */
export function CellScore({ text }: { text: string }) {
  return text ? <span className="c-sweep-score">{text}</span> : null;
}

export function SweepMatrixTable({
  cells,
  states,
  submitted,
  busy,
  onOpen,
  score,
}: {
  cells: ArrayCell[];
  states: Map<number, ArrayTaskState>;
  submitted: boolean;
  /** The run id being opened, or "" when nothing is. */
  busy: string;
  onOpen: (runId: string) => void;
  /** What a cell says of its score (`cellScoreText`); "" before the scores were asked for. */
  score?: (cell: ArrayCell) => string;
}) {
  const matrix = sweepMatrix(cells);
  if (!matrix) {
    return (
      <p className="c-step-note">
        coperceive wrote these cells' faults in a form the results matrix does not lay out; the task table below
        lists each one{submitted ? ", with Open run on a completed one" : ""}.
      </p>
    );
  }
  const caption = [
    matrix.rowAxis ? `Rows: ${axisLabel(matrix.rowAxis)}.` : "One row.",
    matrix.columnAxis ? `Columns: ${axisLabel(matrix.columnAxis)}.` : "",
  ].join(" ");
  return (
    <table aria-label="Results matrix" className="c-sweep-tasks c-sweep-matrix">
      <caption>{caption.trim()}</caption>
      <thead>
        <tr>
          <th scope="col">{matrix.rowAxis ? axisLabel(matrix.rowAxis) : "Cells"}</th>
          {matrix.columns.map((column) => (
            <th key={column} scope="col">
              {matrix.columnAxis ? column : "Cell"}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {matrix.rows.map((row) => (
          <tr key={row}>
            <th scope="row">{matrix.rowAxis ? row : "All"}</th>
            {matrix.columns.map((column) => (
              <td key={column}>
                {(matrix.at.get(matrixKey(row, column)) ?? []).map(({ cell, others }) => {
                  const task = states.get(cell.index);
                  return (
                    <div key={cell.run_id} className="c-sweep-cell">
                      <span>
                        Task {cell.index}
                        {others ? ` · ${others}` : ""}
                      </span>
                      <span className="c-sweep-state" data-state={submitted ? (task?.state ?? "none") : "none"}>
                        {taskStateText(task, submitted)}
                      </span>
                      <CellScore text={score?.(cell) ?? ""} />
                      <span className="c-mono">{cell.run_id}</span>
                      {submitted ? <OpenRunButton cell={cell} task={task} busy={busy} onOpen={onOpen} /> : null}
                    </div>
                  );
                })}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** The submitted sweeps kept on this computer that are not on the page; each one shows again. */
export function SavedSweepList({ entries, onShow }: { entries: SavedSweep[]; onShow: (entry: SavedSweep) => void }) {
  if (entries.length === 0) return null;
  return (
    <section aria-label="Submitted sweeps on this computer" style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
      <h3 style={{ margin: 0 }}>Submitted sweeps on this computer</h3>
      <p className="c-step-note" style={{ margin: 0 }}>
        The app keeps the last 20 sweeps you submitted, one per server and run id. Show one to read its tasks' states
        again.
      </p>
      <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
        {entries.map((entry) => (
          <li key={`${entry.profileId}|${entry.request.run_id}`}>
            <button type="button" className="c-secondary" onClick={() => onShow(entry)}>
              Show {entry.request.run_id}: job array {entry.plan.job_id}, {entry.plan.limits.tasks} tasks on{" "}
              {entry.serverName}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
