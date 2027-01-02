// SPDX-License-Identifier: Apache-2.0
/** Remote HPC 6/6: the run history with cancel, re-run, run again from a capsule and open predictions. */
import { useEffect, useRef, useState } from "react";
import {
  listRunHistory,
  listServerProfiles,
  previewSubmission,
  submitRunPlan,
} from "./local";
import type { ServerEntry } from "./hpc";
import {
  historyCanRerun,
  historyStateLabel,
  evalProtocolLabel,
  jobStateLabel,
  slurmSeconds,
  submissionSummary,
  type JobSubmitOutcome,
  type RunHistoryEntry,
  type SubmissionPreview,
  type SubmitOptions,
} from "./runPlan";
import { runCodeFacts } from "./runCode";
import { errorSentence, errorText } from "./errors";
import BundlePanel from "./BundlePanel";
import CapsulePanel from "./CapsulePanel";
import CapsuleRerunPanel from "./CapsuleRerunPanel";
import { samePlanBlocker, samePlanOptions } from "./capsuleRerun";
import { CancelJobDialog, type JobToCancel } from "./CancelJobDialog";
import { ConfirmCommandDialog } from "./components/ConfirmCommandDialog";
import { useFocusAfterDialog } from "./components/useFocusAfterDialog";
import { useOpenPredictions } from "./useOpenPredictions";
import { JobSpecDetails } from "./JobSpecDetails";
import { sameRunNote } from "./sameRun";
import { openBundleViewer, pickBundleFile } from "./local";
import {
  Facts,
  GridTable,
  InspectorSection,
  MiniBar,
  PageLayout,
  PageToolbar,
  useDefaultSelection,
  usePageHeader,
  type GridColumn,
} from "./components/Page";

const rowKey = (entry: RunHistoryEntry) => entry.job_id;

const TEST_REPRO_ENTRY: RunHistoryEntry = {
  job_id: "1001",
  plan_id: "plan-1790000000-aabbccddeeff",
  state: "completed",
  active: false,
  elapsed: null,
  time_limit: "01:00:00",
  partition: null,
  started: null,
  ended: null,
  plan_available: true,
};

const FILTERS: Array<{ key: string; label: string; match: (entry: RunHistoryEntry) => boolean }> = [
  { key: "all", label: "All", match: () => true },
  { key: "running", label: "Running", match: (entry) => entry.state === "running" },
  { key: "pending", label: "Pending", match: (entry) => entry.state === "pending" },
  { key: "completed", label: "Completed", match: (entry) => entry.state === "completed" },
  { key: "failed", label: "Failed", match: (entry) => entry.state === "failed" || entry.state === "timeout" },
  { key: "cancelled", label: "Cancelled", match: (entry) => entry.state === "cancelled" },
];

function stateTone(state: string): "ok" | "primary" | "warn" | "danger" | "neutral" {
  if (state === "completed") return "ok";
  if (state === "running") return "primary";
  if (state === "pending") return "warn";
  if (state === "failed" || state === "timeout") return "danger";
  return "neutral";
}

function StateLabel({ entry }: { entry: RunHistoryEntry }) {
  return (
    <span className={`c-state tone-${stateTone(entry.state)}`}>
      <span className="c-dot" />
      {historyStateLabel(entry)}
    </span>
  );
}

function TimeUsed({ entry }: { entry: RunHistoryEntry }) {
  const used = slurmSeconds(entry.elapsed);
  const limit = slurmSeconds(entry.time_limit);
  return (
    <span style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0 }}>
      {used !== null && limit ? (
        <MiniBar value={used / limit} tone={stateTone(entry.state) === "danger" ? "danger" : "neutral"} />
      ) : null}
      <span className="c-mono" style={{ fontSize: "12px", whiteSpace: "nowrap" }}>
        {entry.elapsed ?? "—"}
        {entry.time_limit ? <span style={{ color: "var(--text-subtle)" }}> / {entry.time_limit}</span> : null}
      </span>
    </span>
  );
}

/** What could not be read and why, with a button that reads it again. */
function NotRead({ text, reading, onRetry }: { text: string; reading: boolean; onRetry: () => void }) {
  return (
    <div className="c-page-note" style={{ display: "flex", flexDirection: "column", alignItems: "flex-start", gap: "6px" }}>
      <span role="alert" style={{ color: "var(--danger)" }}>{text}</span>
      {/* Not disabled while it reads, so that it keeps the focus when the read fails again; a
          press during a read is dropped. */}
      <button
        type="button"
        className="c-secondary"
        aria-busy={reading}
        onClick={() => {
          if (!reading) onRetry();
        }}
      >
        {reading ? "Trying again…" : "Try again"}
      </button>
    </div>
  );
}

export default function RunHistory() {
  const [profiles, setProfiles] = useState<ServerEntry[]>([]);
  const [profileId, setProfileId] = useState("");
  // The runs last read and the server they are on: another server's runs are never shown.
  const [listed, setListed] = useState<{ profileId: string; entries: RunHistoryEntry[] } | null>(null);
  const entries = listed?.profileId === profileId ? listed.entries : null;
  // Why the last read failed. Apart from `error`, which every action on a run clears and sets.
  const [readProblem, setReadProblem] = useState<{ profileId: string; reason: string } | null>(null);
  const notRead = readProblem?.profileId === profileId ? readProblem.reason : null;
  const [serversProblem, setServersProblem] = useState("");
  // From Try again for the servers until the runs are read, for the focus.
  const [serversRetried, setServersRetried] = useState(false);
  const reads = useRef(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  // The job the cancel dialog asks about, and the last one that was cancelled.
  const [cancelling, setCancelling] = useState<(JobToCancel & { state: string }) | null>(null);
  const [cancelledJob, setCancelledJob] = useState<string | null>(null);
  const cancelledRef = useRef<HTMLParagraphElement>(null);
  const [opened, setOpened] = useState("");
  const predictions = useOpenPredictions({
    onOpened: (imported) => setOpened(`Opened the viewer on run ${imported.run_id}.`),
    onError: setError,
  });
  const focusOutcome = useFocusAfterDialog(
    // Try again goes away like a dialog's button does, once the runs are read.
    cancelling !== null || predictions.dialog !== null || (entries === null && (notRead !== null || serversRetried)),
    () => cancelledRef.current ?? document.querySelector<HTMLElement>('[role="grid"][aria-label="Runs"]'),
  );
  const [bundleOpen, setBundleOpen] = useState(false);
  const [openedBundle, setOpenedBundle] = useState("");
  const [bundleError, setBundleError] = useState("");
  const testRepro =
    typeof window !== "undefined" && window.__COPERCEIVE_TEST_REPRO__ === true;
  const [filter, setFilter] = useState("all");
  const seeded = useRef(false);
  const [selectedJob, setSelectedJob] = useState<string | null>(null);
  const [rerun, setRerun] = useState<{
    entry: RunHistoryEntry;
    options: SubmitOptions;
    preview: SubmissionPreview;
    confirming: boolean;
    outcome: JobSubmitOutcome | null;
  } | null>(null);
  const [fromCapsule, setFromCapsule] = useState(false);

  const loadServers = async () => {
    setBusy("servers");
    try {
      const loaded = await listServerProfiles();
      if (seeded.current) return;
      setServersProblem("");
      setProfiles(loaded);
      if (loaded.length > 0) setProfileId((current) => current || loaded[0]?.id || "");
    } catch (e) {
      if (!seeded.current) setServersProblem(errorSentence(errorText(e)));
    } finally {
      setBusy((current) => (current === "servers" ? null : current));
    }
  };
  useEffect(() => {
    void loadServers();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Only the latest read counts: the answer of an earlier one, for example for the server
  // chosen before, is dropped.
  const load = async (id = profileId) => {
    if (!id) return;
    reads.current += 1;
    const mine = reads.current;
    setBusy("load");
    setError("");
    try {
      const read = await listRunHistory(id, 50);
      if (mine !== reads.current) return;
      setListed({ profileId: id, entries: read });
      setReadProblem(null);
      setServersRetried(false);
    } catch (e) {
      if (mine === reads.current) setReadProblem({ profileId: id, reason: errorSentence(errorText(e)) });
    } finally {
      if (mine === reads.current) setBusy(null);
    }
  };

  // Test-only: seeded servers and runs, as the screenshot tests have no cluster.
  useEffect(() => {
    const handleSeed = (event: Event) => {
      const detail = (event as CustomEvent<{ profiles?: ServerEntry[]; entries?: RunHistoryEntry[] }>).detail;
      if (!detail?.profiles) return;
      seeded.current = true;
      setProfiles(detail.profiles);
      setProfileId(detail.profiles[0]?.id ?? "");
      setListed({ profileId: detail.profiles[0]?.id ?? "", entries: detail.entries ?? [] });
      reads.current += 1; // a read under way does not replace the seeded runs
      setBusy(null);
      setReadProblem(null);
      setServersProblem("");
      setError("");
    };
    window.addEventListener("coperceive-test-run-history-seed", handleSeed);
    return () => window.removeEventListener("coperceive-test-run-history-seed", handleSeed);
  }, []);

  useEffect(() => {
    if (profileId && !seeded.current) void load(profileId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profileId]);

  const beginCancel = (entry: RunHistoryEntry) => {
    setError("");
    setCancelledJob(null);
    setCancelling({
      profileId,
      serverName,
      planId: entry.plan_id,
      jobId: entry.job_id,
      state: historyStateLabel(entry),
    });
  };

  // The job is cancelled whatever the reload says, so the reload is not waited for.
  const cancelled = (jobId: string) => {
    setCancelledJob(jobId);
    focusOutcome();
    setCancelling(null);
    void load();
  };

  // Re-run with same plan: the saved plan's script, rendered with the time limit the job
  // had, is shown in the shared confirmation dialog; only its confirm button submits.
  const beginRerun = async (entry: RunHistoryEntry) => {
    if (busy !== null || predictions.busy) return;
    setBusy(entry.job_id);
    setError("");
    try {
      const options = samePlanOptions(entry);
      const preview = await previewSubmission(profileId, entry.plan_id, options);
      setRerun({ entry, options, preview, confirming: true, outcome: null });
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  // Called by the dialog once confirmed; a failure is thrown so the dialog says what happened.
  const submitRerun = async () => {
    if (!rerun) return;
    const outcome = await submitRunPlan(
      profileId,
      rerun.entry.plan_id,
      rerun.options,
      rerun.preview.preview_hash,
      true,
    );
    setRerun({ ...rerun, confirming: false, outcome });
    void load();
  };

  const openBundleFile = async () => {
    setBundleError("");
    try {
      const file = await pickBundleFile();
      if (!file) return;
      const opened = await openBundleViewer(file);
      setOpenedBundle(`Opened read-only: ${opened.manifest.title || opened.manifest.run_id}.`);
    } catch (e) {
      setBundleError(errorText(e));
    }
  };

  const open = (entry: RunHistoryEntry) => {
    setError("");
    setOpened("");
    void predictions.open({ profileId, serverName, planId: entry.plan_id });
  };

  const source = testRepro ? [TEST_REPRO_ENTRY, ...(entries ?? [])] : (entries ?? []);
  const shown = source.filter((entry) => (FILTERS.find((item) => item.key === filter) ?? FILTERS[0]).match(entry));
  const selected = shown.find((entry) => entry.job_id === selectedJob) ?? null;
  useDefaultSelection(shown, rowKey, selectedJob, setSelectedJob);
  const running = (entries ?? []).filter((entry) => entry.state === "running").length;
  const serverName = profiles.find((entry) => entry.id === profileId)?.profile.name ?? "";
  usePageHeader("history", {
    meta: entries && profiles.length > 0
      ? `${entries.length} run${entries.length === 1 ? "" : "s"} in the last 30 days${serverName ? ` · ${serverName}` : ""} · from sacct`
      : undefined,
    navCount: running > 0 ? `${running} running` : undefined,
    actions: (
      <button type="button" className="c-header-action" disabled={busy !== null || predictions.busy || !profileId} onClick={() => void load()}>
        {busy === "load" ? "Refreshing…" : "Refresh"}
      </button>
    ),
  });

  const columns: GridColumn<RunHistoryEntry>[] = [
    {
      key: "job",
      header: "Job",
      min: 80,
      max: 110,
      render: (entry) => (
        <span className="c-mono" style={{ color: "var(--text)" }}>
          {entry.job_id}
        </span>
      ),
    },
    {
      key: "plan",
      header: "Plan",
      min: 130,
      max: 360,
      render: (entry) => (
        <span className="c-mono" style={{ fontSize: "12px" }}>
          {entry.plan_id}
          {!entry.plan_available ? <span style={{ color: "var(--text-subtle)" }}> · saved plan gone</span> : null}
        </span>
      ),
    },
    {
      key: "protocol",
      header: "AP protocol",
      min: 104,
      max: 140,
      render: (entry) => (
        <span style={{ fontSize: "12px" }}>
          {entry.eval_protocol === "legacy" ? "Legacy (v0.1.1)" : "Default"}
        </span>
      ),
    },
    { key: "state", header: "State", min: 104, max: 130, render: (entry) => <StateLabel entry={entry} /> },
    { key: "time", header: "Time used / limit", min: 176, max: 260, render: (entry) => <TimeUsed entry={entry} /> },
    {
      key: "started",
      header: "Started",
      min: 128,
      max: 180,
      render: (entry) => <span className="c-mono" style={{ fontSize: "12px" }}>{entry.started ?? "—"}</span>,
    },
  ];

  const inspector = selected ? (
    <>
      <InspectorSection title={`Job ${selected.job_id}`}>
        <StateLabel entry={selected} />
        <span className="c-mono" style={{ fontSize: "12px", color: "var(--text-subtle)", overflowWrap: "anywhere" }}>
          plan {selected.plan_id}
        </span>
      </InspectorSection>
      <InspectorSection>
        <Facts
          items={[
            ["Time used", selected.elapsed ?? "—"],
            ["Limit", selected.time_limit ?? "—"],
            ["AP protocol", evalProtocolLabel(selected.eval_protocol)],
            selected.partition ? ["Partition", selected.partition] : null,
            ["Started", selected.started ?? "—"],
            selected.ended ? ["Ended", selected.ended] : null,
          ]}
        />
      </InspectorSection>
      <InspectorSection>
        {selected.plan_available && (selected.state === "completed" || selected.state === "failed") ? (
          <>
            {/* Not disabled while it works: the confirmation gives the focus back to it. */}
            <button
              type="button"
              className="c-primary-wide is-blue"
              disabled={busy !== null}
              aria-busy={predictions.busy}
              onClick={(event) => {
                event.currentTarget.focus();
                open(selected);
              }}
            >
              Open predictions
            </button>
          </>
        ) : null}
        {historyCanRerun(selected) && samePlanBlocker(selected) ? (
          <span className="c-step-note">{samePlanBlocker(selected)}</span>
        ) : historyCanRerun(selected) ? (
          // Not disabled while the plan is read: the confirmation gives the focus back to it.
          <button
            type="button"
            className="c-secondary"
            aria-busy={busy === selected.job_id}
            onClick={() => void beginRerun(selected)}
          >
            Re-run with same plan
          </button>
        ) : (
          <span className="c-step-note">The saved plan is no longer on the server, so this run cannot be repeated.</span>
        )}
        <button type="button" className="c-secondary" disabled={busy !== null || predictions.busy} onClick={() => setBundleOpen(true)}>
          Export bundle…
        </button>
        {selected.active ? (
          // A reload of the list does not hold it back; a question another button is about to ask does.
          <button
            type="button"
            className="c-secondary is-danger"
            disabled={predictions.busy || (busy !== null && busy !== "load")}
            onClick={(event) => {
              event.currentTarget.focus();
              beginCancel(selected);
            }}
          >
            Cancel job…
          </button>
        ) : null}
      </InspectorSection>
      {bundleOpen && selected ? (
        <BundlePanel
          runId={selected.plan_id}
          markers={[
            profiles.find((entry) => entry.id === profileId)?.profile.user ?? "",
            profiles.find((entry) => entry.id === profileId)?.profile.host ?? "",
            profiles.find((entry) => entry.id === profileId)?.profile.ssh_alias ?? "",
            profiles.find((entry) => entry.id === profileId)?.ssh?.hostname ?? "",
          ].filter(Boolean)}
          onClose={() => setBundleOpen(false)}
        />
      ) : null}
      {selected.plan_available && (selected.state === "completed" || selected.state === "failed") ? (
        <InspectorSection title="Reproducibility">
          <CapsulePanel
            key={selected.plan_id}
            profileId={profileId}
            planId={selected.plan_id}
            timeLimit={selected.time_limit}
            serverName={serverName}
          />
        </InspectorSection>
      ) : null}
      {rerun && rerun.entry.job_id === selected.job_id && rerun.confirming ? (
        <ConfirmCommandDialog
          title="Submit this plan again?"
          serverName={serverName || "the server"}
          effect={`this sends the script below to the scheduler as one batch job named ${rerun.preview.job_name}, which writes into the run folder of job ${rerun.entry.job_id}`}
          details={
            <>
              <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
                <li>{submissionSummary(rerun.preview)}</li>
                {runCodeFacts(rerun.preview.code).map((fact) => (
                  <li key={fact}>{fact}</li>
                ))}
                <li>
                  Same plan, same run folder: coperceive model run skips each scene that already has its boxes and runs the
                  missing ones, so a run that stopped part-way is completed (and scored, when the plan scores). If every
                  scene already has its boxes, model run stops with exit 1 (&quot;already has every selected scene&quot;)
                  and the job ends failed, after scoring the run again when the plan scores. For a new run in its own
                  folder, plan it again in New evaluation.
                </li>
                <li>The GPU request and node features are the plan's defaults, not ones set under Advanced at the first submit.</li>
              </ul>
              <JobSpecDetails preview={rerun.preview} />
            </>
          }
          command={{ state: "ready", text: rerun.preview.script }}
          commandLabel="Job script"
          confirmLabel="Submit job"
          busyLabel="Submitting…"
          sameRun={() =>
            sameRunNote({ profileId, serverName: serverName || "the server", jobName: rerun.preview.job_name })
          }
          onConfirm={submitRerun}
          onCancel={() => setRerun(null)}
        />
      ) : null}
      {rerun && rerun.entry.job_id === selected.job_id && rerun.outcome ? (
        <InspectorSection title="Re-run">
          <span role="status" style={{ color: "var(--ok)" }}>
            Resubmitted as job {rerun.outcome.job_id}: {jobStateLabel(rerun.outcome)}.
          </span>
        </InspectorSection>
      ) : null}
    </>
  ) : null;

  return (
    <PageLayout inspectorLabel="Selected run" inspector={inspector}>
      {profiles.length === 0 ? null : (
      <PageToolbar>
        {profiles.length > 1 ? (
          <select
            aria-label="Server profile"
            className="c-select"
            value={profileId}
            onChange={(event) => {
              setCancelledJob(null);
              setProfileId(event.target.value);
            }}
          >
            {profiles.map((entry) => (
              <option key={entry.id} value={entry.id}>
                {entry.profile.name}
              </option>
            ))}
          </select>
        ) : null}
        <button type="button" className="c-secondary" onClick={() => void openBundleFile()}>
          Open bundle…
        </button>
        <button type="button" className="c-secondary" disabled={!profileId} onClick={() => setFromCapsule(true)}>
          Run again from a capsule…
        </button>
        {entries === null ? null : <div role="group" aria-label="Filter runs by state" className="c-chips">
          {FILTERS.map((item) => {
            const count = entries.filter(item.match).length;
            if (item.key !== "all" && count === 0) return null;
            return (
              <button
                key={item.key}
                type="button"
                className={`c-filter${filter === item.key ? " is-active" : ""}`}
                aria-pressed={filter === item.key}
                onClick={() => setFilter(item.key)}
              >
                {item.label} <span className="c-filter-count">{count}</span>
              </button>
            );
          })}
        </div>}
      </PageToolbar>
      )}
      {error ? (
        <p role="alert" className="c-page-note" style={{ color: "var(--danger)" }}>
          {error}
        </p>
      ) : null}
      {serversProblem ? (
        <NotRead
          text={`The saved servers could not be read. ${serversProblem} Nothing was changed.`}
          reading={busy === "servers"}
          onRetry={() => {
            setServersRetried(true);
            void loadServers();
          }}
        />
      ) : null}
      {notRead === null ? null : entries === null ? (
        <NotRead
          text={`The runs on ${serverName || "this server"} could not be read. ${notRead} You can try again, or check the server under Servers.`}
          reading={busy === "load"}
          onRetry={() => void load()}
        />
      ) : (
        <p role="alert" className="c-page-note" style={{ color: "var(--danger)" }}>
          The list could not be refreshed. {notRead} The runs below are shown as they were last read.
        </p>
      )}
      {fromCapsule && profileId ? (
        <CapsuleRerunPanel
          profileId={profileId}
          serverName={serverName}
          onSubmitted={() => void load()}
          onClose={() => setFromCapsule(false)}
        />
      ) : null}
      {bundleError ? (
        <p role="alert" className="c-page-note" style={{ color: "var(--danger)" }}>{bundleError}</p>
      ) : null}
      {openedBundle ? (
        <p role="status" className="c-page-note" style={{ color: "var(--ok)" }}>{openedBundle}</p>
      ) : null}
      {cancelledJob ? (
        <p ref={cancelledRef} role="status" tabIndex={-1} className="c-page-note" style={{ color: "var(--ok)" }}>
          Job {cancelledJob} was cancelled.
        </p>
      ) : null}
      {opened ? (
        <p role="status" className="c-page-note" style={{ color: "var(--ok)" }}>
          {opened}
        </p>
      ) : null}
      {profiles.length === 0 && !testRepro ? (
        serversProblem ? null : (
          <p className="c-page-note">Add a server in Servers; runs you submit there are listed here.</p>
        )
      ) : entries === null && !testRepro ? (
        notRead === null ? <p className="c-page-note">Loading submitted runs…</p> : null
      ) : (
        <GridTable
          label="Runs"
          columns={columns}
          rows={shown}
          rowKey={rowKey}
          selectedKey={selectedJob}
          onSelect={(entry) => setSelectedJob(entry.job_id)}
          rowHeight={34}
          empty="No submitted runs in the last 30 days for this server."
        />
      )}
      {/* Here and not in the inspector: a reload can select another run while the dialog is open. */}
      {cancelling ? (
        <CancelJobDialog
          job={cancelling}
          state={cancelling.state}
          onCancelled={(result) => cancelled(result.job_id)}
          onClose={() => setCancelling(null)}
        />
      ) : null}
      {predictions.dialog}
    </PageLayout>
  );
}
