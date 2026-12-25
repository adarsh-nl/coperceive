// SPDX-License-Identifier: Apache-2.0
import { useEffect, useId, useMemo, useRef, useState } from "react";
import {
  REPORT_FILE_NAME,
  REPORT_GUIDE_URL,
  REPORT_SANDBOX,
  chooseHint,
  documentLine,
  folderName,
  framedPage,
  placeLabel,
  reportSummary,
  toggleFolder,
  type DatasetStatsEntry,
} from "./datasetReportModel";
import { errorText } from "./errors";
import {
  hasDesktopController,
  isTauriEnvironment,
  listDatasetStats,
  makeDatasetReport,
  pickSavePath,
  saveExportedFile,
  type DatasetReport as Report,
} from "./local";

interface Props {
  /** How the list and a report are asked for; tests pass their own. */
  list?: typeof listDatasetStats;
  report?: typeof makeDatasetReport;
  /** How the report is saved: the app's save dialog, or the browser's download. Tests pass their own. */
  save?: (html: string) => Promise<string | null>;
}

/** Saves the page as it is shown: the desktop app asks where, a browser downloads it. */
async function saveReport(html: string): Promise<string | null> {
  const bytes = new TextEncoder().encode(html);
  if (isTauriEnvironment() || hasDesktopController()) {
    const path = await pickSavePath(REPORT_FILE_NAME, "html");
    if (!path) return null;
    await saveExportedFile(undefined, bytes);
    return `Saved the report to ${path}.`;
  }
  const url = URL.createObjectURL(new Blob([bytes], { type: "text/html;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = REPORT_FILE_NAME;
  link.click();
  // Let go of the file once the browser has started saving it.
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return `Your browser saves the report as ${REPORT_FILE_NAME}.`;
}

/**
 * The Library's dataset report: the statistics documents of the library folder and of each
 * folder directly in it, two or more of them chosen, and their comparison report in a frame
 * that may run nothing, with an export of the same page.
 */
export default function DatasetReport({ list = listDatasetStats, report = makeDatasetReport, save = saveReport }: Props) {
  const headingId = useId();
  const bodyId = useId();
  const hintId = useId();
  const mounted = useRef(true);
  const [open, setOpen] = useState(false);
  const [entries, setEntries] = useState<readonly DatasetStatsEntry[] | null>(null);
  const [chosen, setChosen] = useState<readonly string[]>([]);
  const [shown, setShown] = useState<Report | null>(null);
  const [busy, setBusy] = useState<"list" | "report" | "export" | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  /** One request with the busy state around it. */
  const during = async (kind: "list" | "report" | "export", work: () => Promise<void>) => {
    setBusy(kind);
    setProblem(null);
    setSaved(null);
    try {
      await work();
    } catch (error) {
      if (mounted.current) setProblem(errorText(error));
    } finally {
      if (mounted.current) setBusy(null);
    }
  };

  const look = () =>
    during("list", async () => {
      const reply = await list();
      if (!mounted.current) return;
      const usable = new Set(reply.documents.filter((entry) => entry.problem === null).map((entry) => entry.folder));
      setEntries(reply.documents);
      setChosen((before) => before.filter((folder) => usable.has(folder)));
      setShown(null);
    });

  const show = () =>
    during("report", async () => {
      setShown(null);
      const reply = await report(chosen);
      if (mounted.current) setShown(reply);
    });

  const exportShown = (html: string) =>
    during("export", async () => {
      const message = await save(html);
      if (mounted.current && message) setSaved(message);
    });

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next && entries === null) void look();
  };

  const hint = entries ? chooseHint(entries, chosen) : null;
  const html = shown?.html ?? null;
  // The frame's copy, whose section links scroll the frame; the export keeps the page as it is.
  const framed = useMemo(() => (html === null ? null : framedPage(html)), [html]);

  return (
    <section className="c-dataset-report" aria-labelledby={headingId}>
      <div className="c-dataset-report-head">
        <h2 id={headingId} className="c-dataset-report-title">
          Compare datasets
        </h2>
        <button type="button" className="c-secondary" aria-expanded={open} aria-controls={bodyId} onClick={toggle}>
          {open ? "Hide" : "Show"}
        </button>
      </div>
      {open ? (
        <div id={bodyId} className="c-dataset-report-body">
          <p className="c-dataset-report-help">
            Statistics that <code>coperceive dataset stats</code> wrote in this folder and in each folder directly in
            it. Tick two or more to compare them. The report shows the scenes each document was computed from.{" "}
            <a href={REPORT_GUIDE_URL} target="_blank" rel="noreferrer">
              How to write statistics
            </a>
          </p>
          {busy === "list" ? <p role="status">Looking for statistics…</p> : null}
          {entries && entries.length === 0 ? (
            <p role="status">
              No statistics in this folder yet. Run <code>coperceive dataset stats</code> on each dataset folder, then
              look again.
            </p>
          ) : null}
          {entries && entries.length > 0 ? (
            <ul className="c-dataset-docs" aria-label="Statistics documents">
              {entries.map((entry) => {
                const place = placeLabel(chosen, entry.folder);
                return (
                  <li key={entry.folder} className="c-dataset-doc">
                    <label>
                      <input
                        type="checkbox"
                        checked={place !== null}
                        disabled={entry.problem !== null || busy !== null}
                        onChange={() => {
                          setChosen((before) => toggleFolder(before, entry.folder));
                          setShown(null);
                          setSaved(null);
                        }}
                      />
                      <span className="c-mono">{folderName(entry.folder)}</span>
                      {entry.label !== null ? <span className="c-dataset-doc-label">{entry.label}</span> : null}
                      <span>{documentLine(entry)}</span>
                      {place ? <span className="c-dataset-doc-place">{place}</span> : null}
                    </label>
                    {entry.problem !== null ? <p className="c-dataset-doc-problem">{entry.problem}</p> : null}
                  </li>
                );
              })}
            </ul>
          ) : null}
          <div className="c-dataset-report-actions">
            <button
              type="button"
              className="c-secondary"
              disabled={busy !== null || hint !== null || entries === null}
              aria-describedby={hint ? hintId : undefined}
              onClick={() => void show()}
            >
              {busy === "report" ? "Making the report…" : "Show report"}
            </button>
            <button
              type="button"
              className="c-secondary"
              disabled={busy !== null || html === null}
              onClick={() => {
                if (html !== null) void exportShown(html);
              }}
            >
              {busy === "export" ? "Exporting…" : "Export report…"}
            </button>
            <button type="button" className="c-secondary" disabled={busy !== null} onClick={() => void look()}>
              Look again
            </button>
            {hint && entries && entries.length > 0 ? (
              <span id={hintId} className="c-dataset-report-hint">
                {hint}
              </span>
            ) : null}
          </div>
          {problem ? (
            <p role="alert" className="c-scene-search-problem">
              {problem}
            </p>
          ) : null}
          {shown?.error ? (
            <p role="alert" className="c-scene-search-problem">
              {shown.error}
            </p>
          ) : null}
          {saved ? <p role="status">{saved}</p> : null}
          {shown && framed !== null ? (
            <>
              <p role="status" className="c-dataset-report-summary">
                {reportSummary(shown)}
              </p>
              <iframe
                className="c-dataset-report-frame"
                title="Dataset comparison report"
                sandbox={REPORT_SANDBOX}
                srcDoc={framed}
              />
            </>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
