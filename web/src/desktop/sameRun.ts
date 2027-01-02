// SPDX-License-Identifier: Apache-2.0
/**
 * What the confirmation of a submission says about a job of the same run that is already
 * queued or running: both jobs would write into one run folder. The scheduler is asked by the
 * job's exact name, which holds the plan id. It is a warning, not a lock: a job submitted
 * after the answer is not seen, and the user can always submit.
 */
import { jobsOfSameRun, type LiveJob } from "./local";

export interface SameRun {
  profileId: string;
  serverName: string;
  /** The Slurm job name of the script in the dialog. */
  jobName: string;
  /** The job this page already submitted from the same script, if any. */
  submittedAs?: string | null;
}

/** The dialog's text for the scheduler's answer, `null` when there is none; "" when no job is live. */
export function sameRunText(jobs: LiveJob[] | null, { serverName, jobName, submittedAs }: Omit<SameRun, "profileId">): string {
  if (jobs === null) {
    const unknown = submittedAs
      ? `You submitted this run before as job ${submittedAs}, and the app could not find out whether it has ended.`
      : "The app could not find out whether a job of this run is already queued or running.";
    return `${unknown} You can still submit. To be sure, choose Cancel, wait a minute and open this dialog again, or look for ${jobName} with squeue on the cluster.`;
  }
  const [job] = jobs;
  if (!job) return "";
  const live =
    jobs.length === 1
      ? `Job ${job.job_id} (${jobName}) of this same run is already ${job.state === "pending" ? "queued" : "running"}`
      : `Jobs ${jobs.map((item) => item.job_id).join(", ")} (${jobName}) of this same run are already queued or running`;
  const keep = jobs.length === 1 ? "keep the one job" : "keep only these jobs";
  const more = jobs.length === 1 ? "a second" : "another";
  return `${live} on ${serverName}. If you submit again, ${more} job writes into the same run folder. Choose Cancel to ${keep}, or Submit job to submit ${more} one.`;
}

/** Asks the scheduler and words its answer. Never rejects: no answer is said as such. */
export async function sameRunNote({ profileId, ...run }: SameRun): Promise<string> {
  let jobs: LiveJob[] | null = null;
  try {
    jobs = await jobsOfSameRun(profileId, run.jobName);
  } catch {
    // Said in the dialog, which offers the submission all the same.
  }
  return sameRunText(jobs, run);
}
