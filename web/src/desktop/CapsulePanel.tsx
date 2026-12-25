// SPDX-License-Identifier: Apache-2.0
/**
 * "Show capsule" for one finished run, in Run history and in Job watch.
 *
 * A built-in model run's capsule is built on the cluster by the cluster's own
 * `coperceive repro export --capsule`, after the user confirmed the exact command;
 * a custom pipeline's run gets its version 1 card from the bundled exporter, as
 * "Export repro card" did. Either way the panel shows the document in plain
 * language and Save writes the exporter's text unchanged.
 */
import { useId, useState } from "react";
import { ConfirmCommandDialog } from "./components/ConfirmCommandDialog";
import {
  capsuleCommand,
  pickSavePath,
  previewCapsule,
  previewReproCard,
  revealInFinder,
  saveExportedFile,
} from "./local";
import { capsuleFileName, capsuleSummary } from "./capsule";
import { errorText } from "./errors";
import { getRevealLabel } from "./platform";

interface Shown {
  /** The exporter's text, saved as it is. */
  text: string;
  card: Record<string, unknown>;
}

const list = { margin: "0.2rem 0", paddingLeft: "1.1rem" } as const;
const heading = { margin: "0.5rem 0 0", fontSize: "12px", fontWeight: 600 } as const;

function CapsuleDetails({ planId }: { planId: string }) {
  return (
    <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
      <li>Run: {planId}</li>
      <li>Reads the run's folder, its box and match files, and the checkpoint, which it hashes.</li>
      <li>Writes nothing on the server: the capsule is printed and shown here.</li>
    </ul>
  );
}

export default function CapsulePanel({
  profileId,
  planId,
  timeLimit,
  serverName,
  onDark = false,
}: {
  profileId: string;
  planId: string;
  /** The run's time limit, for a run that has no job spec: sacct's limit in Run history, the
   * submitted walltime in Job watch. The app passes it only as a Slurm duration, in sacct's form. */
  timeLimit: string | null;
  serverName: string;
  /** Drawn on Job watch's dark panel in both themes: its own colours for messages. */
  onDark?: boolean;
}) {
  const titleId = useId();
  const [busy, setBusy] = useState<"show" | "save" | null>(null);
  const [command, setCommand] = useState<string | null>(null);
  const [shown, setShown] = useState<Shown | null>(null);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");

  const show = async () => {
    if (busy !== null) return;
    setBusy("show");
    setError("");
    setSaved("");
    setShown(null);
    try {
      const plan = await capsuleCommand(profileId, planId, timeLimit);
      if (plan.builtin && plan.command) {
        setCommand(plan.command);
        return;
      }
      const card = await previewReproCard(profileId, planId, timeLimit);
      setShown({ text: `${JSON.stringify(card, null, 2)}\n`, card });
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  // Called by the dialog with the command that was on screen. A failure is thrown, so the
  // dialog stays open and says what happened.
  const build = async (confirmed: string) => {
    const preview = await previewCapsule(profileId, planId, timeLimit, confirmed);
    const card = JSON.parse(preview.text) as Record<string, unknown>;
    setShown({ text: preview.text, card });
    setCommand(null);
  };

  const save = async () => {
    if (!shown) return;
    setBusy("save");
    setError("");
    try {
      const chosen = await pickSavePath(capsuleFileName(shown.card, planId), "json");
      if (chosen) setSaved(await saveExportedFile(undefined, new TextEncoder().encode(shown.text)));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  const summary = shown ? capsuleSummary(shown.card) : null;
  const noun = summary?.version === 2 ? "capsule" : "repro card";
  const danger = onDark ? "#ff7b72" : "var(--danger)";
  const ok = onDark ? "#3fb950" : "var(--ok)";
  return (
    <>
      {/* Not disabled while the plan is read: the confirmation gives the focus back to it. */}
      <button type="button" className="c-secondary" aria-busy={busy === "show"} onClick={() => void show()}>
        Show capsule
      </button>
      {busy === "show" ? (
        <span role="status" style={{ margin: 0 }}>
          Reading the run's plan…
        </span>
      ) : null}
      {command !== null ? (
        <ConfirmCommandDialog
          title="Build the capsule on the cluster?"
          serverName={serverName || "the server"}
          effect="this runs the command below once over SSH; it reads the run and prints its capsule"
          details={<CapsuleDetails planId={planId} />}
          command={{ state: "ready", text: command }}
          commandLabel="SSH command"
          confirmLabel="Build capsule"
          busyLabel="Building…"
          onConfirm={build}
          onCancel={() => setCommand(null)}
        />
      ) : null}
      {error ? (
        <p role="alert" style={{ color: danger, margin: 0 }}>
          {error}
        </p>
      ) : null}
      {shown && summary ? (
        <section aria-labelledby={titleId} style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
          <h3 id={titleId} style={{ ...heading, margin: 0 }}>
            {summary.version === 2 ? "Capsule" : "Repro card"}
          </h3>
          <span>
            {summary.version === 2
              ? "The capsule describes this run so someone else can check or repeat it. It holds no data, weights, paths or account names."
              : "This file describes the run so someone else can repeat it. It stays on this computer."}
          </span>
          {summary.sections.map((section) => (
            <div key={section.title}>
              <h4 style={heading}>{section.title}</h4>
              <ul style={list}>
                {section.lines.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            </div>
          ))}
          <p style={{ margin: "0.4rem 0 0" }}>{summary.rerun}</p>
          {summary.unknown.length > 0 ? (
            <div>
              <h4 style={heading}>Not recorded, and left blank in the file</h4>
              <ul style={list}>
                {summary.unknown.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            </div>
          ) : null}
          <div style={{ display: "flex", gap: "8px" }}>
            <button type="button" className="c-secondary" disabled={busy !== null} onClick={() => void save()}>
              {busy === "save" ? "Saving…" : `Save ${noun}`}
            </button>
            <button type="button" className="c-secondary" onClick={() => setShown(null)}>
              Close
            </button>
          </div>
          {saved ? (
            <p role="status" style={{ color: ok, margin: 0 }}>
              Saved the {noun}.{" "}
              <button type="button" className="c-secondary" onClick={() => void revealInFinder(saved)}>
                {getRevealLabel()}
              </button>
            </p>
          ) : null}
        </section>
      ) : null}
    </>
  );
}
