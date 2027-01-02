// SPDX-License-Identifier: Apache-2.0
/**
 * Watch a run submitted from this app: live scheduler state, bounded stdout and
 * stderr tails, and a cancel the user confirms. Polling stops at a terminal state and
 * never runs in a tight loop (10 s while pending/running).
 */
import { useEffect, useRef, useState } from "react";
import {
  jobWatchLogs,
  jobWatchStatus,
  predictionStream,
  runEvaluation,
  runMetrics,
} from "./local";
import {
  failureHeadline,
  failureNextAction,
  isJobActive,
  jobWatchLabel,
  evalProtocolLabel,
  evalPresetLabel,
  metricsRows,
  progressLabel,
  scoringSummary,
  type EvaluationRecord,
  type JobCancelResult,
  type JobLogTail,
  type JobSubmitOutcome,
  type JobWatchStatus,
  type MetricsReport,
  type LatestPrediction,
  type PredictionProgress,
  type PredictionSourceCount,
} from "./runPlan";
import { errorText } from "./errors";
import { showHpcSection, type EvaluationPage } from "./evaluationHandover";
import { observeJob } from "./jobNotifications";
import { recordStudioJob, type NotedJob } from "./studioJob";
import CapsulePanel from "./CapsulePanel";
import { CancelJobDialog, type JobToCancel } from "./CancelJobDialog";
import { useFocusAfterDialog } from "./components/useFocusAfterDialog";
import { useOpenPredictions } from "./useOpenPredictions";

const panel = {
  marginTop: "0.75rem",
  padding: "0.75rem",
  borderRadius: "8px",
  backgroundColor: "rgba(28, 28, 30, 0.85)",
  border: "1px solid rgba(255, 255, 255, 0.14)",
  color: "#c9d1d9",
  fontSize: "0.82rem",
} as const;

const button = {
  padding: "0.3rem 0.65rem",
  fontSize: "0.78rem",
  borderRadius: "6px",
  border: "1px solid rgba(255, 255, 255, 0.2)",
  backgroundColor: "rgba(255, 255, 255, 0.08)",
  color: "#fff",
  cursor: "pointer",
} as const;

const logBox = {
  maxHeight: "14rem",
  overflow: "auto",
  padding: "0.5rem",
  marginTop: "0.4rem",
  borderRadius: "6px",
  backgroundColor: "rgba(0, 0, 0, 0.55)",
  border: "1px solid rgba(255, 255, 255, 0.1)",
  fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
  fontSize: "0.72rem",
  whiteSpace: "pre-wrap" as const,
  wordBreak: "break-word" as const,
};

const POLL_MS = 10_000;

export default function JobWatch({
  profileId,
  planId,
  initialOutcome,
  evalProtocol,
  evalPreset,
  builtin = false,
  evaluate = false,
  serverName = "",
  timeLimit = null,
  studio = null,
  section = "evaluation",
}: {
  profileId: string;
  planId: string;
  initialOutcome: JobSubmitOutcome;
  /** The protocol the saved plan records; shown with the job's result. */
  evalProtocol?: string;
  /** The evaluation preset the saved plan's scoring step names; absent or empty = none. */
  evalPreset?: string;
  /** A built-in model run (`coperceive model run`): it writes no pipeline metrics.json. */
  builtin?: boolean;
  /** The job scores the run after the model (the plan's "Score the run after it finishes"). */
  evaluate?: boolean;
  /** The server's name as the user gave it, for the confirmation dialogs. */
  serverName?: string;
  /** The walltime the job was submitted with, as typed; the app writes it in sacct's form for
   * the capsule and for a custom pipeline's card, so Run history gives the same document. */
  timeLimit?: string | null;
  /** A job set up from the viewer's fault studio: its panel shows every state this watch reads. */
  studio?: NotedJob | null;
  /** The section of the HPC workspace this watch is in: a click on the notification of its job
   * leads there. */
  section?: EvaluationPage;
}) {
  const [status, setStatus] = useState<JobWatchStatus | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<"refresh" | "logs" | null>(null);
  const [log, setLog] = useState<JobLogTail | null>(null);
  const [logStream, setLogStream] = useState<"stdout" | "stderr">("stdout");
  // The job the cancel dialog asks about. Its own state, so a read that sees the job end leaves the dialog open.
  const [cancelling, setCancelling] = useState<JobToCancel | null>(null);
  const [liveBoxes, setLiveBoxes] = useState(0);
  const [liveSources, setLiveSources] = useState<PredictionSourceCount[]>([]);
  const [liveProgress, setLiveProgress] = useState<PredictionProgress | null>(null);
  const [latest, setLatest] = useState<LatestPrediction | null>(null);
  const [liveNote, setLiveNote] = useState("");
  const [metrics, setMetrics] = useState<MetricsReport | null | undefined>(undefined);
  const [failureTail, setFailureTail] = useState("");
  const [evaluation, setEvaluation] = useState<EvaluationRecord | null | undefined>(undefined);
  const [opened, setOpened] = useState("");
  const predictions = useOpenPredictions({
    onOpened: (imported) => setOpened(`Opened the viewer on run ${imported.run_id}.`),
    onError: setError,
  });
  const offsetRef = useRef(0);
  const panelRef = useRef<HTMLDivElement>(null);
  const focusPanel = useFocusAfterDialog(cancelling !== null || predictions.dialog !== null, () => panelRef.current);
  const alive = useRef(true);
  const shouldPollRef = useRef(true);
  // When the state was last read and whether the last read worked, and the last note of it.
  const [lastRead, setLastRead] = useState({ at: studio?.read_at ?? 0, ok: true });
  const noted = useRef<NotedJob | null>(null);

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  useEffect(() => {
    let stopped = false;
    const refresh = async () => {
      try {
        const next = await jobWatchStatus(profileId, planId, initialOutcome.job_id);
        if (!stopped && alive.current) {
          setStatus(next);
          setLastRead({ at: Date.now(), ok: true });
        }
      } catch (e) {
        if (!stopped && alive.current) {
          setError(errorText(e));
          setLastRead((last) => ({ ...last, ok: false }));
        }
      }
    };
    void refresh();
    const timer = window.setInterval(() => {
      if (!shouldPollRef.current) return;
      void refresh();
    }, POLL_MS);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profileId, planId, initialOutcome.job_id]);
  shouldPollRef.current = status === null ? true : isJobActive(status.state);

  // Settings → "Notify me when a cluster job finishes": every state this watch
  // holds goes to the notifier, which announces the job's end once. The state
  // at submit comes first, so a job is never announced on its first sight. A
  // polled state counts only for the job it was read for: after a second
  // submit of the same plan, `status` still holds the earlier job's last state
  // until the first read of the new one.
  const watchedState =
    status && status.job_id === initialOutcome.job_id ? status.state : initialOutcome.state;
  useEffect(() => {
    observeJob(
      {
        profileId,
        jobId: initialOutcome.job_id,
        name: `Job ${initialOutcome.job_id}`,
        failureSummary: "Open the job in Coperceive to see its error output.",
        open: () => {
          showHpcSection(section);
          // Once the section is shown again; a hidden panel cannot be scrolled to.
          window.requestAnimationFrame(() => panelRef.current?.scrollIntoView({ block: "nearest" }));
        },
      },
      watchedState,
    );
  }, [profileId, initialOutcome.job_id, watchedState, section]);
  const read = status && status.job_id === initialOutcome.job_id ? status : null;
  const queueReason = read ? read.queue_reason : initialOutcome.queue_reason;
  const exitCode = read?.exit_code ?? null;
  useEffect(() => {
    if (!studio) return;
    const read = { read_at: lastRead.at, followed: lastRead.ok };
    const note = { ...studio, state: watchedState, queue_reason: queueReason, exit_code: exitCode, ...read };
    noted.current = note;
    void recordStudioJob(note).catch((e) => setError(`The fault studio was not told about this job: ${errorText(e)}`));
  }, [studio, watchedState, queueReason, exitCode, lastRead]);
  // Closed: the note says that nothing follows the job any more, and its page is gone.
  useEffect(
    () => () => {
      const last = noted.current;
      if (last) void recordStudioJob({ ...last, followed: false }).catch(() => undefined);
    },
    [],
  );

  // Live predictions: one bounded read every 10 s while the job can still write.
  // metrics.json is written once at the end by contract, so only progress and
  // prediction counts can be live.
  useEffect(() => {
    if (!status || !isJobActive(status.state)) return;
    let stopped = false;
    const poll = async () => {
      try {
        const chunk = await predictionStream(profileId, planId, offsetRef.current, 65536);
        if (stopped || !alive.current) return;
        offsetRef.current = chunk.offset;
        setLiveBoxes((current) => current + chunk.boxes);
        if (chunk.sources.length > 0) {
          setLiveSources((current) => {
            const merged = new Map(current.map((item) => [item.source, item.boxes]));
            for (const item of chunk.sources) {
              merged.set(item.source, (merged.get(item.source) ?? 0) + item.boxes);
            }
            return [...merged.entries()].map(([source, boxes]) => ({ source, boxes }));
          });
        }
        if (chunk.progress) setLiveProgress(chunk.progress);
        if (chunk.latest) setLatest(chunk.latest);
        setLiveNote(chunk.idle ? "waiting for the next prediction line…" : "");
      } catch (e) {
        if (!stopped && alive.current) setLiveNote(errorText(e));
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), POLL_MS);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [profileId, planId, status?.state]);

  // Terminal report: metrics.json is the pipeline's report; on failure the last
  // stderr lines plus one next action are the useful output.
  useEffect(() => {
    if (!status || isJobActive(status.state)) return;
    let stopped = false;
    void (async () => {
      // A built-in run writes no pipeline metrics.json; a scored one writes evaluation.json.
      if (!builtin) {
        try {
          const report = await runMetrics(profileId, planId);
          if (!stopped && alive.current) setMetrics(report);
        } catch (e) {
          if (!stopped && alive.current) setLiveNote(errorText(e));
        }
      }
      if (evaluate) {
        try {
          const record = await runEvaluation(profileId, planId);
          if (!stopped && alive.current) setEvaluation(record);
        } catch (e) {
          if (!stopped && alive.current) {
            setEvaluation(null);
            setLiveNote(errorText(e));
          }
        }
      }
      if (status.state === "failed") {
        try {
          const tail = await jobWatchLogs(profileId, planId, initialOutcome.job_id, "stderr", 50);
          if (!stopped && alive.current) setFailureTail(tail.text);
        } catch {
          // The failure panel still shows the next action without a log tail.
        }
      }
    })();
    return () => {
      stopped = true;
    };
  }, [profileId, planId, status?.state, initialOutcome.job_id, builtin, evaluate]);

  const refreshNow = async () => {
    setBusy("refresh");
    setError("");
    try {
      setStatus(await jobWatchStatus(profileId, planId, initialOutcome.job_id));
      setLastRead({ at: Date.now(), ok: true });
    } catch (e) {
      setError(errorText(e));
      setLastRead((last) => ({ ...last, ok: false }));
    } finally {
      setBusy(null);
    }
  };

  const tail = async (stream: "stdout" | "stderr") => {
    setBusy("logs");
    setError("");
    setLogStream(stream);
    try {
      setLog(await jobWatchLogs(profileId, planId, initialOutcome.job_id, stream, 50));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  const cancelled = (result: JobCancelResult) => {
    setStatus((current) => ({
      job_id: result.job_id,
      plan_id: planId,
      job_name: current?.job_name ?? "",
      state: result.state,
      queue_reason: result.queue_reason,
      elapsed: current?.elapsed ?? null,
      time_left: current?.time_left ?? null,
      node: current?.node ?? null,
    }));
    setLastRead({ at: Date.now(), ok: true });
    focusPanel();
    setCancelling(null);
  };

  const state = status?.state ?? initialOutcome.state;
  const label = status
    ? jobWatchLabel(status)
    : initialOutcome.state.toUpperCase() + (initialOutcome.queue_reason ? ` — ${initialOutcome.queue_reason}` : "");
  const active = isJobActive(state);
  const scoring = scoringSummary({ evaluate, state, exitCode: status?.exit_code, record: evaluation });

  return (
    <div ref={panelRef} style={panel} role="group" aria-label="Job watch" tabIndex={-1}>
      <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
        <strong>Job {initialOutcome.job_id}</strong>
        <span>{label}</span>
        {status?.node ? <span style={{ opacity: 0.75 }}>on {status.node}</span> : null}
        <button type="button" style={button} disabled={busy !== null} onClick={() => void refreshNow()}>
          {busy === "refresh" ? "Refreshing…" : "Refresh now"}
        </button>
      </div>
      <div style={{ marginTop: "0.35rem", opacity: 0.85 }}>
        AP protocol: {evalProtocolLabel(evalProtocol)}
      </div>
      {evaluate ? (
        <div style={{ marginTop: "0.15rem", opacity: 0.85 }}>
          Evaluation preset: {evalPresetLabel(evalPreset)}
        </div>
      ) : null}
      <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", marginTop: "0.5rem", flexWrap: "wrap" }}>
        <button type="button" style={button} disabled={busy !== null} onClick={() => void tail("stdout")}>
          Tail stdout (50 lines)
        </button>
        <button type="button" style={button} disabled={busy !== null} onClick={() => void tail("stderr")}>
          Tail stderr (50 lines)
        </button>
        {active ? (
          <button
            type="button"
            style={{ ...button, borderColor: "rgba(248, 81, 73, 0.6)" }}
            disabled={busy !== null}
            onClick={(event) => {
              // Some webviews do not focus a button on a mouse click; the dialog gives the focus back to it.
              event.currentTarget.focus();
              setError("");
              setCancelling({ profileId, serverName, planId, jobId: initialOutcome.job_id });
            }}
          >
            Cancel job…
          </button>
        ) : null}
      </div>
      {active ? (
        <div style={{ marginTop: "0.5rem", opacity: 0.85 }}>
          Live output: {liveBoxes} new prediction{liveBoxes === 1 ? "" : "s"}
          {liveSources.length > 0
            ? ` (${liveSources.map((item) => `${item.source}: ${item.boxes}`).join(", ")})`
            : ""}
          {progressLabel(liveProgress) ? ` · ${progressLabel(liveProgress)}` : ""}
          {latest ? ` · latest ${latest.agent_id}/${latest.source} @ ${latest.time_us} µs` : ""}
          {liveNote ? ` — ${liveNote}` : ""}
        </div>
      ) : null}
      {error ? <div style={{ marginTop: "0.4rem", color: "#ff7b72" }}>{error}</div> : null}
      {log ? (
        <div>
          <div style={{ marginTop: "0.5rem", opacity: 0.8 }}>
            {logStream} — last {log.lines} lines{log.truncated ? " (more may exist)" : ""}
            {log.text.trim() ? "" : ": no output yet"}
          </div>
          {log.text.trim() ? <pre style={logBox}>{log.text}</pre> : null}
        </div>
      ) : null}
      {!active && scoring ? (
        <div style={{ marginTop: "0.6rem" }} role="status" aria-label="Scoring">
          <strong style={scoring.failed ? { color: "#ff7b72" } : undefined}>{scoring.headline}</strong>
          {scoring.detail.map((line) => (
            <div key={line} style={{ opacity: 0.85 }}>
              {line}
            </div>
          ))}
        </div>
      ) : null}
      {!active ? (
        <div style={{ marginTop: "0.6rem" }}>
          {state === "failed" && scoring?.modelFinished ? (
            <div>
              <strong>The model run itself completed.</strong>
              {failureTail.trim() ? <pre style={logBox}>{failureTail}</pre> : null}
            </div>
          ) : state === "failed" ? (
            <div>
              <strong>{failureHeadline(status?.exit_code, builtin)}</strong>
              {failureTail.trim() ? (
                <pre style={logBox}>{failureTail}</pre>
              ) : (
                <div style={{ opacity: 0.75 }}>No stderr output was written.</div>
              )}
              <div style={{ marginTop: "0.35rem", color: "#f0b400" }}>
                Next action: {failureNextAction(status?.exit_code, builtin)}
              </div>
            </div>
          ) : builtin ? (
            evaluate ? null : (
              <div style={{ opacity: 0.85 }}>
                Run finished. Not scored in the job: score it with coperceive eval run on the cluster.
              </div>
            )
          ) : (
            <div>
              <strong>Run report</strong>
              {metrics === undefined ? (
                <div style={{ opacity: 0.75 }}>Reading metrics.json…</div>
              ) : metrics === null ? (
                <div style={{ opacity: 0.85 }}>
                  The pipeline wrote no metrics.json, so the run is incomplete or partial. The
                  contract requires metrics.json before a successful exit.
                </div>
              ) : (
                <div>
                  <table style={{ borderCollapse: "collapse", marginTop: "0.35rem" }}>
                    <tbody>
                      {metricsRows(metrics).map((row) => (
                        <tr key={row.label}>
                          <td style={{ padding: "0.1rem 0.75rem 0.1rem 0", opacity: 0.75 }}>{row.label}</td>
                          <td style={{ padding: "0.1rem 0" }}>{row.value}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  {metrics.notes ? (
                    <div style={{ marginTop: "0.35rem", opacity: 0.85 }}>{metrics.notes}</div>
                  ) : null}
                </div>
              )}
            </div>
          )}
          <div style={{ marginTop: "0.5rem", display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
            {/* Not disabled while it works: the confirmation gives the focus back to it. */}
            <button
              type="button"
              style={button}
              aria-busy={predictions.busy}
              onClick={(event) => {
                event.currentTarget.focus();
                setError("");
                void predictions.open({ profileId, serverName, planId });
              }}
            >
              {predictions.busy ? "Opening…" : "Open predictions"}
            </button>
            {opened ? <span style={{ opacity: 0.85 }}>{opened}</span> : null}
          </div>
          {state === "completed" || state === "failed" ? (
            <div style={{ marginTop: "0.5rem", display: "flex", flexDirection: "column", gap: "0.5rem", alignItems: "flex-start" }}>
              <CapsulePanel
                profileId={profileId}
                planId={planId}
                timeLimit={timeLimit}
                serverName={serverName}
                onDark
              />
            </div>
          ) : null}
        </div>
      ) : null}
      {cancelling ? (
        <CancelJobDialog job={cancelling} state={label} onCancelled={cancelled} onClose={() => setCancelling(null)} />
      ) : null}
      {predictions.dialog}
    </div>
  );
}
