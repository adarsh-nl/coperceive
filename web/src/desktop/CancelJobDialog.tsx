// SPDX-License-Identifier: Apache-2.0
/**
 * "Cancel job…" in the job watch and the run history: the shared confirmation dialog with the
 * exact command that ends the job.
 *
 * The app makes the text when the dialog opens, and the text confirmed here is what it is
 * asked to run; it refuses any other. The dialog's own button is called Cancel, so the action
 * is called "Stop job" in it.
 */
import { useEffect, useState } from "react";
import { ConfirmCommandDialog, type ConfirmCommandText } from "./components/ConfirmCommandDialog";
import { errorSentence } from "./errors";
import { cancelRunJob, cancelRunJobCommand } from "./local";
import type { JobCancelResult } from "./runPlan";

/** The job asked about, fixed when the dialog opens. */
export interface JobToCancel {
  profileId: string;
  serverName: string;
  planId: string;
  jobId: string;
}

export function CancelJobDialog({
  job,
  state,
  onCancelled,
  onClose,
}: {
  job: JobToCancel;
  /** The job's state as the page shows it now. */
  state: string;
  /** Slurm accepted the command: close the dialog and show the outcome in the page. */
  onCancelled: (result: JobCancelResult) => void;
  onClose: () => void;
}) {
  const [command, setCommand] = useState<ConfirmCommandText>({ state: "loading" });
  useEffect(() => {
    let open = true;
    cancelRunJobCommand(job.jobId).then(
      (text) => {
        if (open) setCommand({ state: "ready", text });
      },
      (error: unknown) => {
        if (open) setCommand({ state: "failed", message: errorSentence(error) });
      },
    );
    return () => {
      open = false;
    };
  }, [job.jobId]);

  const stop = async (text: string) => {
    let result: JobCancelResult;
    try {
      result = await cancelRunJob(job.profileId, job.planId, job.jobId, text);
    } catch (error) {
      throw new Error(errorSentence(error));
    }
    onCancelled(result);
  };

  return (
    <ConfirmCommandDialog
      title={`Stop job ${job.jobId}?`}
      serverName={job.serverName || "the server"}
      effect="this runs the command below on the login node, and Slurm ends the job"
      details={
        <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
          <li>Plan: {job.planId}</li>
          <li>State: {state}</li>
          <li>The app first asks Slurm whether this is still your waiting or running job of this plan.</li>
        </ul>
      }
      command={command}
      commandLabel="Command"
      confirmLabel="Stop job"
      busyLabel="Stopping…"
      onConfirm={stop}
      onCancel={onClose}
    />
  );
}
