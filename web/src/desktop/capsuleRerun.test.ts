// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert";
import {
  bindingHint,
  givenBindings,
  missingPaths,
  rerunPaths,
  samePlanBlocker,
  samePlanOptions,
} from "./capsuleRerun";
import type { RerunBinding } from "./local";
import type { RunHistoryEntry } from "./runPlan";

const BINDINGS: RerunBinding[] = [
  { name: "manifest", kind: "file", file_name: "model.yaml", from_profile: "The plugin manifest." },
  { name: "scenes", kind: "dir", file_name: "test", from_profile: null },
  { name: "option-checkpoint", kind: "file", file_name: "net.zip", from_profile: null },
  { name: "plugin_python", kind: "interpreter", file_name: null, from_profile: null },
  { name: "out", kind: "dir", file_name: null, from_profile: "A new run folder." },
];

test("only the names the profile does not give take a path, in the job's order", () => {
  assert.deepStrictEqual(
    givenBindings(BINDINGS).map((binding) => binding.name),
    ["scenes", "option-checkpoint", "plugin_python"],
  );
  assert.strictEqual(bindingHint(BINDINGS[1]!), "a folder, named test when the job was planned");
  assert.strictEqual(bindingHint(BINDINGS[3]!), "an interpreter");
});

test("every name needs a path; outer whitespace is dropped and the profile's names are never sent", () => {
  const typed = {
    scenes: "  /data/te st/it's \"q\" $HOME `id` -x é  ",
    "option-checkpoint": " ",
    manifest: "/somewhere/else.yaml",
  };
  assert.deepStrictEqual(missingPaths(BINDINGS, typed), ["option-checkpoint", "plugin_python"]);
  assert.deepStrictEqual(rerunPaths(BINDINGS, typed), {
    scenes: "/data/te st/it's \"q\" $HOME `id` -x é",
  });
  const all = { ...typed, "option-checkpoint": "/ckpt/net.zip", plugin_python: "/env/bin/python" };
  assert.deepStrictEqual(missingPaths(BINDINGS, all), []);
  assert.deepStrictEqual(Object.keys(rerunPaths(BINDINGS, all)), [
    "scenes",
    "option-checkpoint",
    "plugin_python",
  ]);
});

const ENTRY: RunHistoryEntry = {
  job_id: "4242",
  plan_id: "plan-1790000000-aabbccddeeff",
  state: "timeout",
  active: false,
  elapsed: "01:00:00",
  time_limit: "01:00:00",
  partition: null,
  started: null,
  ended: null,
  plan_available: true,
};

test("Re-run with same plan asks for the time limit the job had, never a fixed one", () => {
  assert.deepStrictEqual(samePlanOptions(ENTRY), {
    walltime: "01:00:00",
    cpus_per_task: null,
    account: null,
    qos: null,
  });
  assert.strictEqual(samePlanOptions({ ...ENTRY, time_limit: "1-12:00:00" }).walltime, "1-12:00:00");
  // Not a duration, or none: the plan's own default (its estimate), never 04:00:00.
  for (const limit of ["UNLIMITED", "Partition_Limit", "00:00:00", "", null]) {
    assert.strictEqual(samePlanOptions({ ...ENTRY, time_limit: limit }).walltime, "", String(limit));
  }
});

test("Re-run with same plan is offered only for a job that ended without every scene done", () => {
  // Stopped part-way (time limit, failure, cancel): the missing scenes run in the same folder.
  for (const state of ["timeout", "failed", "cancelled", "out_of_memory"]) {
    assert.strictEqual(samePlanBlocker({ ...ENTRY, state }), null, state);
  }
  // Completed: every scene has its boxes, so model run would stop with exit 1.
  assert.strictEqual(
    samePlanBlocker({ ...ENTRY, state: "completed" }),
    "Job 4242 completed, so its run already has every scene: the same plan would run nothing and end failed. For a new run, plan it again in New evaluation.",
  );
  // Still queued or running: a second job would write the same run folder at the same time.
  for (const state of ["pending", "running"]) {
    assert.strictEqual(
      samePlanBlocker({ ...ENTRY, state, active: true }),
      `Job 4242 is still ${state}, and the same plan writes into its run folder. Wait until it ends, or cancel it, then submit the plan again.`,
    );
  }
});
