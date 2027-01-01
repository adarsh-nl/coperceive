// SPDX-License-Identifier: Apache-2.0
import { useEffect, useRef } from "react";
import { handOver, type EvaluationPage, type useHandedOver } from "./evaluationHandover";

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
