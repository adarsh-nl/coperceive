// SPDX-License-Identifier: Apache-2.0
/**
 * "Run again from a capsule" in Run history.
 *
 * A capsule (repro card version 2) that records its job is opened from this computer and
 * checked by the app's own coperceive. Each name of its job is shown with where its path
 * comes from: the server profile, or a path on the cluster that the user types (nothing is
 * guessed). The app then plans the same job under a new plan id, as `coperceive repro rerun`
 * does on the command line, and shows the exact job script in the shared confirmation
 * dialog; only its confirm button submits, through the same path as New evaluation.
 */
import { useId, useState } from "react";
import { ConfirmCommandDialog } from "./components/ConfirmCommandDialog";
import { JobSpecDetails } from "./JobSpecDetails";
import { sameRunNote } from "./sameRun";
import {
  importCapsule,
  pickCapsuleFile,
  planCapsuleRerun,
  submitRunPlan,
  type CapsuleImport,
  type CapsuleRerun,
} from "./local";
import { capsuleSummary } from "./capsule";
import CapsuleSummaryView from "./CapsuleSummaryView";
import { bindingHint, givenBindings, missingPaths, rerunPaths } from "./capsuleRerun";
import { jobStateLabel, submissionSummary, type JobSubmitOutcome } from "./runPlan";
import { runCodeFacts } from "./runCode";
import { errorText } from "./errors";

const heading = { margin: "0.5rem 0 0", fontSize: "12px", fontWeight: 600 } as const;
const list = { margin: "0.2rem 0", paddingLeft: "1.1rem" } as const;

export default function CapsuleRerunPanel({
  profileId,
  serverName,
  onSubmitted,
  onClose,
}: {
  profileId: string;
  serverName: string;
  onSubmitted: () => void;
  onClose: () => void;
}) {
  const titleId = useId();
  const fieldId = useId();
  const [opened, setOpened] = useState<CapsuleImport | null>(null);
  const [typed, setTyped] = useState<Record<string, string>>({});
  const [planned, setPlanned] = useState<CapsuleRerun | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [outcome, setOutcome] = useState<JobSubmitOutcome | null>(null);
  const [busy, setBusy] = useState<"open" | "plan" | null>(null);
  const [error, setError] = useState("");

  const choose = async () => {
    // Not while a capsule opens or a plan is built: a plan that ends later would be shown
    // under the other capsule.
    if (busy !== null) return;
    setError("");
    try {
      const path = await pickCapsuleFile();
      if (!path) return;
      setBusy("open");
      const imported = await importCapsule(path);
      setOpened(imported);
      setTyped({});
      setPlanned(null);
      setOutcome(null);
    } catch (e) {
      // The capsule that failed is not shown, nor the one opened before it: nothing can be
      // planned from the page until a capsule opens.
      setOpened(null);
      setTyped({});
      setPlanned(null);
      setOutcome(null);
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  const plan = async () => {
    if (!opened) return;
    setBusy("plan");
    setError("");
    setPlanned(null);
    setOutcome(null);
    try {
      setPlanned(await planCapsuleRerun(profileId, opened.path, rerunPaths(opened.rerun.bindings, typed)));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  // Called by the dialog once confirmed; a failure is thrown so the dialog says what happened.
  const submit = async () => {
    if (!planned) return;
    const submitted = await submitRunPlan(
      profileId,
      planned.plan_id,
      planned.options,
      planned.preview.preview_hash,
      true,
    );
    setOutcome(submitted);
    setConfirming(false);
    onSubmitted();
  };

  const card = opened ? (JSON.parse(opened.text) as Record<string, unknown>) : null;
  const bindings = opened?.rerun.bindings ?? [];
  const missing = missingPaths(bindings, typed);
  const edit = (name: string, value: string) => {
    setTyped({ ...typed, [name]: value });
    setPlanned(null);
  };
  return (
    <section
      aria-labelledby={titleId}
      className="c-page-note"
      style={{ display: "flex", flexDirection: "column", gap: "8px" }}
    >
      <h3 id={titleId} style={{ margin: 0, fontSize: "13px", fontWeight: 600 }}>
        Run again from a capsule
      </h3>
      <span>
        Open a capsule that records its job. The app checks the file, plans the same job under a new plan with the
        paths you give, and submits it only after you confirm the exact job script. Nothing runs until then. Each
        Plan the rerun saves a new plan on the cluster, as Save plan does; a plan you do not submit stays there.
      </span>
      <div style={{ display: "flex", gap: "8px" }}>
        <button type="button" className="c-secondary" aria-busy={busy === "open"} onClick={() => void choose()}>
          {busy === "open" ? "Checking the capsule…" : "Choose capsule…"}
        </button>
        <button type="button" className="c-secondary" onClick={onClose}>
          Close
        </button>
      </div>
      {opened && card ? (
        <>
          <span>
            Capsule {opened.rerun.capsule_id || "without an id"}: model {opened.rerun.model} of the{" "}
            {opened.rerun.plugin} plugin, run {opened.rerun.rerun_of}.
          </span>
          <CapsuleSummaryView summary={capsuleSummary(card)} />
          <h4 style={heading}>Paths on {serverName || "the server"}</h4>
          <ul style={list}>
            {bindings
              .filter((binding) => binding.from_profile !== null)
              .map((binding) => (
                <li key={binding.name}>
                  <span className="c-mono">{binding.name}</span>: {binding.from_profile}
                </li>
              ))}
          </ul>
          {givenBindings(bindings).map((binding) => (
            <div key={binding.name} style={{ display: "flex", flexDirection: "column", gap: "2px" }}>
              <label htmlFor={`${fieldId}-${binding.name}`}>
                Path on the cluster for <span className="c-mono">{binding.name}</span> ({bindingHint(binding)})
              </label>
              <input
                id={`${fieldId}-${binding.name}`}
                className="c-path-input"
                value={typed[binding.name] ?? ""}
                onChange={(event) => edit(binding.name, event.target.value)}
              />
            </div>
          ))}
          {missing.length > 0 ? (
            <span className="c-step-note">
              The rerun needs a path for every name, and the app never guesses one. Still to give: {missing.join(", ")}.
            </span>
          ) : null}
          <div>
            <button
              type="button"
              className="c-secondary"
              disabled={busy !== null || missing.length > 0}
              onClick={() => void plan()}
            >
              {busy === "plan" ? "Planning on the cluster…" : "Plan the rerun"}
            </button>
          </div>
        </>
      ) : null}
      {planned ? (
        <>
          <span>
            Planned as {planned.plan_id}, a new run of {planned.rerun_of}. {submissionSummary(planned.preview)}.
            {planned.script_note ? ` ${planned.script_note}` : null}
            {planned.preview.job_spec_note ? ` ${planned.preview.job_spec_note}` : null}
          </span>
          {planned.notes.length > 0 ? (
            <>
              <h4 style={heading}>Not checked by the app</h4>
              <ul style={list}>
                {planned.notes.map((note) => (
                  <li key={note}>{note}.</li>
                ))}
              </ul>
            </>
          ) : null}
          {outcome ? (
            <p role="status" style={{ margin: 0, color: "var(--ok)" }}>
              Submitted as job {outcome.job_id}: {jobStateLabel(outcome)}.
            </p>
          ) : (
            <div>
              <button
                type="button"
                className="c-primary-wide is-blue"
                onClick={(event) => {
                  // The dialog gives the focus back to whatever holds it when it opens.
                  event.currentTarget.focus();
                  setConfirming(true);
                }}
              >
                Submit rerun…
              </button>
            </div>
          )}
        </>
      ) : null}
      {confirming && planned ? (
        <ConfirmCommandDialog
          title="Submit this rerun?"
          serverName={serverName || "the server"}
          effect={`this sends the script below to the scheduler as one batch job named ${planned.preview.job_name}, a new run of ${planned.rerun_of}`}
          details={
            <>
              <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
                <li>{submissionSummary(planned.preview)}</li>
                {runCodeFacts(planned.preview.code).map((fact) => (
                  <li key={fact}>{fact}</li>
                ))}
                {planned.script_note ? <li>{planned.script_note}</li> : null}
                {planned.notes.map((note) => (
                  <li key={note}>{note}.</li>
                ))}
              </ul>
              <JobSpecDetails preview={planned.preview} />
            </>
          }
          command={{ state: "ready", text: planned.preview.script }}
          commandLabel="Job script"
          confirmLabel="Submit job"
          busyLabel="Submitting…"
          sameRun={() =>
            sameRunNote({ profileId, serverName: serverName || "the server", jobName: planned.preview.job_name })
          }
          onConfirm={submit}
          onCancel={() => setConfirming(false)}
        />
      ) : null}
      {error ? (
        <p role="alert" style={{ margin: 0, color: "var(--danger)" }}>
          {error}
        </p>
      ) : null}
    </section>
  );
}
