// SPDX-License-Identifier: Apache-2.0
/** The words of a submission's confirmation about a job of the same run. Names are made up. */
import assert from "node:assert/strict";
import test from "node:test";
import { sameRunText } from "./sameRun.ts";
import type { LiveJob } from "./local.ts";

const run = { serverName: "Cluster A", jobName: "coperceive-run-plan-1" };
const job = (job_id: string, state: LiveJob["state"]): LiveJob => ({ job_id, job_name: run.jobName, state });

test("a live job is named with its state, and the user is told both ways to go on", () => {
  const rest =
    " on Cluster A. If you submit again, a second job writes into the same run folder. " +
    "Choose Cancel to keep the one job, or Submit job to submit a second one.";
  const named = "Job 4242 (coperceive-run-plan-1) of this same run is already ";
  assert.equal(sameRunText([job("4242", "pending")], run), `${named}queued${rest}`);
  assert.equal(sameRunText([job("4242", "running")], run), `${named}running${rest}`);
  assert.equal(
    sameRunText([job("4242", "running"), job("4250", "pending")], run),
    "Jobs 4242, 4250 (coperceive-run-plan-1) of this same run are already queued or running on Cluster A. " +
      "If you submit again, another job writes into the same run folder. " +
      "Choose Cancel to keep only these jobs, or Submit job to submit another one.",
  );
});

test("no live job says nothing, and no answer is never taken for it", () => {
  assert.equal(sameRunText([], run), "");
  assert.equal(sameRunText([], { ...run, submittedAs: "4242" }), "", "the job has ended");
  const rest =
    " You can still submit. To be sure, choose Cancel, wait a minute and open this dialog again, " +
    "or look for coperceive-run-plan-1 with squeue on the cluster.";
  assert.equal(
    sameRunText(null, run),
    `The app could not find out whether a job of this run is already queued or running.${rest}`,
  );
  assert.equal(
    sameRunText(null, { ...run, submittedAs: "4242" }),
    `You submitted this run before as job 4242, and the app could not find out whether it has ended.${rest}`,
  );
});
