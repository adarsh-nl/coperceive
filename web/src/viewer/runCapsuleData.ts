// SPDX-License-Identifier: Apache-2.0
/**
 * The run's capsule in the viewer's predictions panel: the body of
 * `GET /api/predictions/{run_id}/capsule` and the words the panel shows for it.
 *
 * The server reads and checks the file; this only reads its answer. The summary of the
 * document is `capsuleSummary`, the one the desktop app's "Show capsule" uses.
 */
import type { components } from "../api/schema";

export type RunCapsuleBody = components["schemas"]["RunCapsule"];

/** What the panel has for the run: still asking, the server's answer, or a failed request. */
export type CapsuleLoad =
  | { state: "loading" }
  | { state: "error"; message: string }
  | { state: "answer"; body: RunCapsuleBody };

const STATES: readonly string[] = ["present", "missing", "refused"];
const SOURCES: readonly string[] = ["run", "bundle"];
const REASONS: readonly string[] = ["job_spec", "no_job_spec", "no_provenance", "bundle"];

export function capsulePath(runId: string): string {
  return `/api/predictions/${encodeURIComponent(runId)}/capsule`;
}

function textOrNull(value: unknown): boolean {
  return value === null || typeof value === "string";
}

export function isRunCapsule(value: unknown): value is RunCapsuleBody {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const body = value as Record<string, unknown>;
  const capsule = body.capsule;
  return (
    typeof body.run_id === "string" &&
    typeof body.state === "string" &&
    STATES.includes(body.state) &&
    typeof body.source === "string" &&
    SOURCES.includes(body.source) &&
    textOrNull(body.problem) &&
    textOrNull(body.command) &&
    textOrNull(body.sha256) &&
    (body.missing_reason === null || (typeof body.missing_reason === "string" && REASONS.includes(body.missing_reason))) &&
    (body.state !== "missing" || (typeof body.command === "string" && body.missing_reason !== null)) &&
    (body.state !== "present" || (capsule !== null && typeof capsule === "object" && !Array.isArray(capsule)))
  );
}

/**
 * Where the document was read, in words, with the start of its sha256, and that its scores
 * are its own: the server does not compare them with the run's current scores.
 */
export function capsuleOrigin(body: RunCapsuleBody): string {
  const digest = body.sha256 ? `, sha256 ${body.sha256.slice(0, 12)}` : "";
  return body.source === "bundle"
    ? `From the bundle's repro card (repro/card.json${digest}). The scores shown are the card's own, for the run the sender exported.`
    : `From capsule.json in the run's folder${digest}. The scores shown are the file's own and are not compared with the run's current scores: coperceive repro check with --predictions and --run-id compares them.`;
}

/** The sentence on what the document is, by its version and where it was read. */
export function documentWords(body: RunCapsuleBody, version: number): string {
  if (version === 2) {
    return "The capsule describes this run so someone else can check or repeat it. It holds no data, weights, paths or account names.";
  }
  return body.source === "bundle"
    ? "This is a version 1 repro card: it describes the run, and the bundle was exported without its capsule."
    : "This is a version 1 repro card: it describes the run but holds no job.";
}

const FOLDERS =
  "SCENES is the folder of scenes this viewer shows and PREDICTIONS the predictions folder that holds the run.";
const CHECKPOINT = "If the checkpoint the run loaded is no longer where the run recorded it, add --checkpoint with the path of a copy.";

/** The first sentence for a run that has no document, and the help under its command. */
export function missingWords(body: RunCapsuleBody): { lead: string; help: string } {
  if (body.source === "bundle") {
    const help = "SCENES and PREDICTIONS are the folders the bundle was exported from.";
    if (body.missing_reason === "no_provenance") {
      return {
        lead:
          "This bundle carries no repro card for the run. The run was not made by coperceive model run, so it cannot have a capsule; " +
          "whoever sent the bundle can export it again with the run's version 1 repro card:",
        help,
      };
    }
    return {
      lead: "This bundle carries no repro card for the run. Whoever sent it can export it again with the run's capsule:",
      help: `${help} A capsule needs the run's job spec; for a run without one, leave out --capsule and the bundle carries a version 1 repro card.`,
    };
  }
  if (body.missing_reason === "no_provenance") {
    return {
      lead:
        "This run has no capsule, and it cannot have one: its run.json records no provenance, so it was not made by coperceive model run " +
        "(imported predictions, for example). A version 1 repro card describes it instead. To write one where the viewer finds it, run this command where the run's files are:",
      help: FOLDERS,
    };
  }
  if (body.missing_reason === "no_job_spec") {
    return {
      lead:
        "This run has no capsule, and no job spec where planning writes one (it ran on this computer, an earlier version of the desktop app submitted it, it was a task of a job array whose files here are not known to be the ones that ran, or this is a copy that Open predictions made, which leaves the job spec out). " +
        "Its capsule can describe the run but not its job. To make one, run this command where the run's files are:",
      help: `${FOLDERS} If the run's job spec is kept elsewhere, pass --job-spec with its path instead of --allow-no-job-spec, so the capsule records the job. ${CHECKPOINT}`,
    };
  }
  return {
    lead: "This run has no capsule. To make one, run this command where the run's files are:",
    help: `${FOLDERS} ${CHECKPOINT}`,
  };
}
