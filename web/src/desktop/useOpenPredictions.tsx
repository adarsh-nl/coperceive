// SPDX-License-Identifier: Apache-2.0
/**
 * "Open predictions" of a finished run, in the job watch and the run history.
 *
 * A built-in run's predictions are only read, so its viewer opens at once. A custom
 * pipeline's run needs an import on the server first: the app gives the exact command, the
 * shared confirmation dialog shows it, and only its confirm button runs it.
 */
import { useRef, useState } from "react";
import type React from "react";
import { ConfirmCommandDialog } from "./components/ConfirmCommandDialog";
import { errorSentence, errorText } from "./errors";
import { openPredictions, openPredictionsCommand } from "./local";
import type { ImportedPredictions } from "./runPlan";

interface RunToOpen {
  profileId: string;
  serverName: string;
  planId: string;
}

const ANOTHER_QUESTION =
  "Another dialog was open when the import was ready to confirm. Answer it, then choose Open predictions again.";

export function useOpenPredictions({
  onOpened,
  onError,
}: {
  onOpened: (imported: ImportedPredictions) => void;
  onError: (message: string) => void;
}): {
  /** The command is being read, or a built-in run is being opened. */
  busy: boolean;
  open: (run: RunToOpen) => Promise<void>;
  /** The open confirmation, to render in the page; null when nothing is asked. */
  dialog: React.ReactElement | null;
} {
  const [busy, setBusy] = useState(false);
  const [asked, setAsked] = useState<(RunToOpen & { command: string }) | null>(null);
  // The button stays enabled, as the dialog gives the focus back to it: a second click is dropped here.
  const started = useRef(false);

  const open = async (run: RunToOpen) => {
    if (started.current) return;
    started.current = true;
    setBusy(true);
    try {
      const command = await openPredictionsCommand(run.profileId, run.planId);
      if (command === null) onOpened(await openPredictions(run.profileId, run.planId, null));
      else if (document.querySelector('[role="alertdialog"]') !== null) onError(ANOTHER_QUESTION);
      else setAsked({ ...run, command });
    } catch (error) {
      onError(errorText(error));
    } finally {
      started.current = false;
      setBusy(false);
    }
  };

  const confirm = async (run: RunToOpen, text: string) => {
    let imported: ImportedPredictions;
    try {
      imported = await openPredictions(run.profileId, run.planId, text);
    } catch (error) {
      throw new Error(errorSentence(error));
    }
    setAsked(null);
    onOpened(imported);
  };

  const dialog = asked ? (
    <ConfirmCommandDialog
      title="Import this run's predictions?"
      serverName={asked.serverName || "the server"}
      effect="this runs the command below on the login node: it writes the run's predictions into the run's output folder in the form the viewer reads, and submits no job"
      details={
        <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
          <li>Plan: {asked.planId}</li>
          <li>It replaces an earlier import of this run (--force).</li>
          <li>The app then copies the import to this computer and opens the viewer on it.</li>
        </ul>
      }
      command={{ state: "ready", text: asked.command }}
      commandLabel="Command"
      confirmLabel="Import and open"
      busyLabel="Importing…"
      onConfirm={(text) => confirm(asked, text)}
      onCancel={() => setAsked(null)}
    />
  ) : null;

  return { busy, open, dialog };
}
