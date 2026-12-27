// SPDX-License-Identifier: Apache-2.0
/**
 * Run history's two ways to run a job again: from a capsule (a new plan of the job the
 * capsule records, with a path for each name of it) and "Re-run with same plan" (the
 * saved plan submitted once more). The words they show and the values they send.
 */
import type { RerunBinding } from "./local";
import { slurmSeconds, type RunHistoryEntry, type SubmitOptions } from "./runPlan";

const KINDS: Record<string, string> = {
  file: "a file",
  dir: "a folder",
  interpreter: "an interpreter",
};

/** What a name of the job is, in words: "a folder, named scenes when the job was planned". */
export function bindingHint(binding: RerunBinding): string {
  const kind = KINDS[binding.kind] ?? binding.kind;
  return binding.file_name ? `${kind}, named ${binding.file_name} when the job was planned` : kind;
}

/** The names of the job you give a path for, in the job's order; the profile gives the rest. */
export function givenBindings(bindings: RerunBinding[]): RerunBinding[] {
  return bindings.filter((binding) => binding.from_profile === null);
}

/** The paths sent for the rerun: one for each name you give, with outer whitespace dropped. */
export function rerunPaths(
  bindings: RerunBinding[],
  typed: Record<string, string>,
): Record<string, string> {
  const paths: Record<string, string> = {};
  for (const binding of givenBindings(bindings)) {
    const path = (typed[binding.name] ?? "").trim();
    if (path) paths[binding.name] = path;
  }
  return paths;
}

/** The names that have no path yet, in the job's order: the rerun needs every one. */
export function missingPaths(bindings: RerunBinding[], typed: Record<string, string>): string[] {
  const paths = rerunPaths(bindings, typed);
  return givenBindings(bindings)
    .map((binding) => binding.name)
    .filter((name) => !(name in paths));
}

/**
 * The options of "Re-run with same plan": the time limit the selected job had, when Slurm
 * accounting gives it as a duration, else the plan's own default (the built-in model's
 * estimate, or a custom pipeline's default). The GPU request and node features are the
 * plan's defaults: the app does not keep what was set under Advanced at the first submit.
 */
export function samePlanOptions(entry: RunHistoryEntry): SubmitOptions {
  const limit = (entry.time_limit ?? "").trim();
  return {
    walltime: (slurmSeconds(limit) ?? 0) > 0 ? limit : "",
    cpus_per_task: null,
    account: null,
    qos: null,
  };
}

/**
 * Why "Re-run with same plan" is not offered for the selected job, or null when it is. The
 * same plan writes into the same run folder, where `coperceive model run` skips each scene
 * that already has its boxes: a job still pending or running would share that folder with the
 * new one, and a completed job's run already has every scene, so model run would stop with
 * exit 1 and run nothing.
 */
export function samePlanBlocker(entry: RunHistoryEntry): string | null {
  if (entry.active) {
    return `Job ${entry.job_id} is still ${entry.state}, and the same plan writes into its run folder. Wait until it ends, or cancel it, then submit the plan again.`;
  }
  if (entry.state === "completed") {
    return `Job ${entry.job_id} completed, so its run already has every scene: the same plan would run nothing and end failed. For a new run, plan it again in New evaluation.`;
  }
  return null;
}
