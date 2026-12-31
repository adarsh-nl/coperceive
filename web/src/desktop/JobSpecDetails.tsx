// SPDX-License-Identifier: Apache-2.0
/**
 * The job spec in a submit dialog's details: the file the app writes beside the run before
 * it submits the job, as text, so that the dialog shows everything that is sent. Without
 * one, the line that says why. Nothing for a custom pipeline, which has none.
 */
import type { SubmissionPreview } from "./runPlan";

export function JobSpecDetails({
  preview,
}: {
  preview: Pick<SubmissionPreview, "job_spec" | "job_spec_path" | "job_spec_note">;
}) {
  const { job_spec: spec, job_spec_path: path, job_spec_note: note } = preview;
  if (!spec && !note) return null;
  return (
    <div>
      {spec ? (
        <>
          <p style={{ margin: "0.4rem 0 0.2rem" }}>
            Before the job is submitted, the job spec below is written to <code>{path}</code>, with a listing of the
            scene files the job reads beside it. A capsule of the run can then run the job again.
          </p>
          <pre aria-label="Job spec" style={{ margin: 0, fontSize: "0.72rem", whiteSpace: "pre-wrap" }}>
            {spec}
          </pre>
        </>
      ) : null}
      {note ? <p style={{ margin: "0.4rem 0 0" }}>{note}</p> : null}
    </div>
  );
}
