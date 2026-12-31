// SPDX-License-Identifier: Apache-2.0
import { listRows, type FailureMinerView, type FailuresRequest } from "./failures";
import { failuresFileName, groupsCsv, listCsv, type FailuresTable } from "./failuresCsv";
import { saveCsv } from "./saveCsv";

/** The section's one save at a time (the desktop app holds one chosen file), and the sentence the last one ended with, empty during a save. */
export type Saving = { busy: boolean; note: string };

type Props = { view: FailureMinerView | null; request: FailuresRequest; saving: Saving; onSaving: (next: Saving) => void };

/** Saves the answer on screen (`view`, null for none) as CSV; a list without rows, or an answer without groups, has no button. */
export default function FailuresExport({ view, request, saving, onSaving }: Props) {
  const save = (shown: FailureMinerView, table: FailuresTable, what: string, hint?: string) => {
    const text = (table === "list" ? listCsv : groupsCsv)(shown, request);
    onSaving({ busy: true, note: "" });
    void saveCsv(text, failuresFileName(shown, table), what, hint).then((note) => onSaving({ busy: false, note }));
  };
  return (
    <>
      <div className="failures-actions">
        {view && listRows(view.failures).length > 0 ? (
          <button type="button" className="ghost" disabled={saving.busy} onClick={() => save(view, "list", "failure list", "or ask for fewer rows if it is too large")}>
            Export list (CSV)
          </button>
        ) : null}
        {view && Object.values(view.failures.groups?.causes ?? {}).some((cause) => cause.buckets.length > 0) ? (
          <button type="button" className="ghost" disabled={saving.busy} onClick={() => save(view, "groups", "table of groups")}>
            Export groups (CSV)
          </button>
        ) : null}
      </div>
      <p className="muted failures-saved" role="status">
        {saving.note}
      </p>
    </>
  );
}
