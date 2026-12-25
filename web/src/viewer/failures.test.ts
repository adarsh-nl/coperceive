// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import {
  cleanRequest,
  defaultRequest,
  failuresFailure,
  failuresPath,
  frameId,
  isFailureMinerView,
  listRows,
  rowPlace,
  type FailureList,
  type FailureMinerView,
  type FailuresDocument,
  type FailuresRequest,
} from "./failures.ts";

const WEIGHTS = { near_weight: 2 };

// What the route answers for a run with one failing frame per scene, by hand.
function ranking(): FailuresDocument {
  return {
    format: "coperceive-failures",
    format_version: 1,
    run_id: "run a",
    weights: WEIGHTS,
    frames: [
      { rank: 1, scene_id: "s1", time_us: 200000, agent_id: "-1", source: "fused", badness: 2.5, tags: ["ghost_box", "far_range_miss"], object_ids: ["gt:s1:-1:200000:3"] },
      { rank: 2, scene_id: "=s2", time_us: 0, agent_id: "car,2", source: "single", badness: 1, tags: [], object_ids: [] },
    ],
  };
}

function deltaList(): FailureList {
  return {
    name: "run-delta",
    selector: null,
    description: "Frames where run run a is worse than run b.",
    against: "b",
    total: 1,
    summary: { compared_frames: 2, worse: 1, better: 0, unchanged: 1, outputs_only_here: 0, outputs_only_in_reference: 0 },
    rows: [
      { rank: 1, frame_id: "frame:s1:-1:fused:200000", scene_id: "s1", time_us: 200000, agent_id: "-1", source: "fused", value: 1.5, badness: 2.5, reference: 1, tags: ["ghost_box"], object_ids: ["gt:s1:-1:200000:3"] },
    ],
  };
}

function grouped(): FailuresDocument {
  return {
    ...ranking(),
    format_version: 2,
    distance_source: "outcomes",
    totals: { frames: 2, failing_frames: 2, misses: 2, false_positives: 1, badness: 3.5 },
    groups: {
      by: ["distance", "class"],
      run_perturbation: null,
      causes: {
        distance: {
          needs: "stored scores",
          unit: "m",
          edges: [0, 30, 50],
          buckets: [
            { bucket: "50m+", misses: 1, false_positives: 1, badness: 2.5, frames: 1 },
            { bucket: "0-30m", misses: 1, false_positives: 0, badness: 1, frames: 1 },
          ],
        },
        class: { needs: "stored scores", unit: null, edges: null, buckets: [{ bucket: "car", misses: 2, false_positives: 1, badness: 3.5, frames: 2 }] },
      },
    },
    list: deltaList(),
  };
}

function request(changes: Partial<FailuresRequest> = {}): FailuresRequest {
  return { ...defaultRequest("run a"), ...changes };
}

test("a bucket list without its cause grouped falls back to the ranking, and bins follow their cause", () => {
  const clean = cleanRequest(
    request({
      causes: ["class", "timing_gap", "distance", "class"],
      list: { kind: "bucket", cause: "occlusion", bucket: "heavy" },
      bins: { distance: " 0,10 ", pose: "0,1", timing: "  ", visibility: "0.5" },
      weights: "  {}\n",
    }),
  );
  assert.deepEqual(clean.causes, ["distance", "class", "timing_gap"]);
  assert.deepEqual(clean.list, { kind: "ranking" });
  // pose_disagreement and occlusion are not grouped, and a blank edge list keeps the default.
  assert.deepEqual(clean.bins, { distance: "0,10" });
  assert.equal(clean.weights, "{}");
  const kept = cleanRequest(request({ list: { kind: "bucket", cause: "distance", bucket: "50m+" } }));
  assert.deepEqual(kept.list, { kind: "bucket", cause: "distance", bucket: "50m+" });
});

test("the route's query names each flag as the command does", () => {
  assert.equal(
    failuresPath(request({ runId: "a b/c" })),
    "/api/predictions/a%20b%2Fc/failures?top=20&group_by=distance%2Cocclusion%2Cagents%2Cclass",
  );
  assert.equal(
    failuresPath(request({ causes: [], list: { kind: "tag", tag: "ghost_box" }, top: 5 })),
    "/api/predictions/run%20a/failures?top=5&named_list=tag%3Aghost_box",
  );
  assert.equal(
    failuresPath(request({ causes: ["distance"], list: { kind: "bucket", cause: "distance", bucket: "50m+" }, bins: { distance: "0,45" } })),
    "/api/predictions/run%20a/failures?top=20&group_by=distance&named_list=bucket%3Adistance%3D50m%2B&distance_bins=0%2C45",
  );
  assert.equal(
    failuresPath(request({ causes: [], list: { kind: "run-delta", against: "run-without-1" }, weights: '{"near_weight": 3}' })),
    "/api/predictions/run%20a/failures?top=20&against=run-without-1&weights=%7B%22near_weight%22%3A+3%7D",
  );
  assert.equal(failuresPath(request({ causes: [], list: { kind: "fusion-worse" } })), "/api/predictions/run%20a/failures?top=20&named_list=fusion-worse");
});

test("rows are the list's, else the ranking's with the frame badness as value", () => {
  const plain = listRows(ranking());
  assert.deepEqual(
    plain.map((row) => [row.frame_id, row.value, row.reference]),
    [
      ["frame:s1:-1:fused:200000", 2.5, null],
      ["frame:=s2:car,2:single:0", 1, null],
    ],
  );
  assert.equal(frameId({ scene_id: "s", agent_id: "a", source: "fused", time_us: 7 }), "frame:s:a:fused:7");
  assert.deepEqual(listRows(grouped()).map((row) => row.value), [1.5]);
});

test("a row opens its scene at its time with the run and output, and a two-run list compares with the other run", () => {
  const doc = ranking();
  assert.deepEqual(rowPlace(doc, listRows(doc)[0]), { scene: "s1", timeUs: 200000, predictions: "run a", output: "-1|fused" });
  const delta = grouped();
  assert.deepEqual(rowPlace(delta, listRows(delta)[0]), { scene: "s1", timeUs: 200000, predictions: "run a", output: "-1|fused", compare: "b" });
});

test("only a complete answer is shown", () => {
  const view: FailureMinerView = { failures: grouped(), notes: ["note: x"], against_without_agent: "-1" };
  assert.equal(isFailureMinerView(view), true);
  assert.equal(isFailureMinerView({ failures: ranking(), notes: [], against_without_agent: null }), true);
  assert.equal(isFailureMinerView({ failures: ranking(), against_without_agent: null }), false);
  assert.equal(isFailureMinerView({ ...view, failures: { ...grouped(), frames: [{ scene_id: "s" }] } }), false);
  const brokenList = { ...grouped(), list: { ...deltaList(), rows: [{ ...deltaList().rows[0], value: "1" }] } };
  assert.equal(isFailureMinerView({ ...view, failures: brokenList }), false);
  const brokenGroups = { ...grouped(), groups: { by: [], run_perturbation: null, causes: { distance: { buckets: [{ bucket: "x" }] } } } };
  assert.equal(isFailureMinerView({ ...view, failures: brokenGroups }), false);
  assert.equal(isFailureMinerView({ ...view, failures: { ...ranking(), format: "other" } }), false);
});

test("a failed request says what happened and what to do", () => {
  const note = failuresFailure("r", "unknown cause 'x'; choose from distance.");
  assert.match(note, /^Could not list the failures of run r: unknown cause 'x'; choose from distance\. Choose Show list to ask again, or change the request/);
  assert.match(failuresFailure("r", ""), /: the request failed\. /);
});
