// SPDX-License-Identifier: Apache-2.0
/**
 * A checkpoint of a training, on its way to the page that evaluates it. The Training page
 * packages it and hands it over; New experiment, or New evaluation where that page is not
 * offered, chooses the server and the model, fills in the checkpoint and says so. Nothing is
 * checked, saved or submitted by this, and the consent to unpickle a checkpoint is never
 * filled in.
 */
import { useEffect, useRef, useState } from "react";
import type { WorkspaceTab } from "./HpcWorkspace";
import { getPersistentState } from "./local";

export interface CheckpointToEvaluate {
  profileId: string;
  plugin: string;
  model: string;
  /** The archive on the server that the training's plugin loads. */
  checkpoint: string;
  /** The interpreter the training ran with; "" for the plugin's own. */
  pluginPython: string;
  /** What was trained, in words: "epoch 2 of training train-1790000001". */
  source: string;
  /** The training ran the user's own registered code. */
  ownCode: boolean;
}

export type EvaluationPage = Extract<WorkspaceTab, "experiment" | "evaluation">;

const HANDED_OVER = "coperceive-evaluate-checkpoint";
let waiting: { page: EvaluationPage; wanted: CheckpointToEvaluate } | null = null;

/** Brings the HPC workspace to the front with `tab` chosen. */
export function showHpcSection(tab: WorkspaceTab): void {
  window.dispatchEvent(new CustomEvent("coperceive-open-evaluation"));
  window.dispatchEvent(new CustomEvent("coperceive-hpc-section", { detail: { tab } }));
}

/** New experiment, unless this version of the app has the page and keeps it switched off. */
export async function evaluationPage(): Promise<EvaluationPage> {
  const saved = (await getPersistentState()) as { experiment_builder?: boolean } | null;
  return saved !== null && saved.experiment_builder !== false ? "experiment" : "evaluation";
}

/** Shows `page` with the checkpoint for it to fill in, also when it was never opened. */
export function handOver(page: EvaluationPage, wanted: CheckpointToEvaluate): void {
  waiting = { page, wanted };
  showHpcSection(page);
  window.dispatchEvent(new CustomEvent(HANDED_OVER));
}

/** What the receiving page does with a checkpoint handed to it. */
interface Receiver {
  /** The server the page shows, and how it is changed. */
  profileId: string;
  chooseServer: (profileId: string) => void;
  /** Called once, before anything on the page changes. */
  starts?: () => void;
  /** Something else has filled the page in since: the hand-over is over. */
  taken?: () => boolean;
  /** Whether the page can choose the model now (its server's list is read, for example). */
  ready: (wanted: CheckpointToEvaluate) => boolean;
  fill: (wanted: CheckpointToEvaluate) => void;
  /** The page dropped the model again (another dataset): it is filled in anew when it can be. */
  emptied?: () => boolean;
}

/**
 * The checkpoint handed to `page`, and whether it is filled in. The server is chosen once,
 * then the model and the checkpoint once; after that every field is the user's, unless the
 * page itself drops the model. Another server chosen by the user ends it, and so does
 * something else that fills the page in.
 */
export function useHandedOver(page: EvaluationPage, receiver: Receiver): { wanted: CheckpointToEvaluate; filled: boolean } | null {
  const [state, setState] = useState<{ wanted: CheckpointToEvaluate; step: "server" | "model" | "filled" } | null>(null);
  useEffect(() => {
    const take = () => {
      if (waiting?.page !== page) return;
      setState({ wanted: waiting.wanted, step: "server" });
      waiting = null;
    };
    take();
    window.addEventListener(HANDED_OVER, take);
    return () => window.removeEventListener(HANDED_OVER, take);
  }, [page]);
  // After every render: what the page has read by now decides, and each step is taken once,
  // the filling in once more after the page dropped the model.
  useEffect(() => {
    if (!state) return;
    const { wanted, step } = state;
    if (step === "server") {
      receiver.starts?.();
      if (receiver.profileId !== wanted.profileId) receiver.chooseServer(wanted.profileId);
      setState({ wanted, step: "model" });
    } else if (receiver.taken?.() || receiver.profileId !== wanted.profileId) setState(null);
    else if (step === "model" && receiver.ready(wanted)) {
      receiver.fill(wanted);
      setState({ wanted, step: "filled" });
    } else if (step === "filled" && receiver.emptied?.()) setState({ wanted, step: "model" });
  });
  return state && { wanted: state.wanted, filled: state.step === "filled" };
}

/** What happens to the plan that was open on the page, and to the job submitted from it. */
export const replacedText = (jobId: string | null): string =>
  jobId === null
    ? "The plan that was open here is closed."
    : `The plan that was open here is closed. Its job ${jobId} is not affected and is in Run history; this page no longer watches it, so no notification comes when it ends.`;

type NoteProps = { page: EvaluationPage; handed: ReturnType<typeof useHandedOver>; next: string; also?: string };

/**
 * Says on the receiving page what was filled in, and in `also` what the page dropped or kept
 * besides; it takes the focus when it appears.
 */
export function HandedOverNote({ page, handed, next, also }: NoteProps) {
  const note = useRef<HTMLDivElement>(null);
  const wanted = handed?.wanted;
  useEffect(() => {
    if (wanted) note.current?.focus();
  }, [wanted]);
  if (!handed || !wanted) return null;
  const python = wanted.pluginPython ? " and the interpreter the training ran with" : "";
  return (
    <div ref={note} tabIndex={-1} role="region" aria-label="Checkpoint from a training" className="c-banner" style={{ margin: "0 0 12px" }}>
      <p style={{ margin: 0 }}>
        Evaluate {wanted.source}: {wanted.plugin} model {wanted.model}, packaged as <span className="c-mono">{wanted.checkpoint}</span>.{" "}
        {handed.filled ? `The server, the model, the checkpoint${python} are filled in.` : next} Nothing runs until you check the plan
        and confirm the job.
        {wanted.ownCode ? " The training ran registered code of yours: choose the same code here." : ""}
      </p>
      {also ? <p style={{ margin: "6px 0 0" }}>{also}</p> : null}
      {page === "experiment" ? (
        <button type="button" className="c-secondary" onClick={() => handOver("evaluation", wanted)}>
          Use New evaluation instead
        </button>
      ) : null}
    </div>
  );
}
