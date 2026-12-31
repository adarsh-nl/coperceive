// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import { defaultRequest, type FailureList, type FailureMinerView, type FailuresRequest } from "./failures.ts";
import { failuresFileName, groupsCsv, listCsv } from "./failuresCsv.ts";

const LIST_HEADER =
  "run_id,list,against,against_without_agent,ranked_by,edges,weights,top,total,rank,frame_id,scene_id,time_us,agent_id,source,value,badness,reference,tags,object_ids";
const GROUPS_HEADER = "run_id,cause,needs,unit,edges,weights,bucket,misses,false_positives,badness,frames";

// Two failing frames by hand. The scene ids start as a formula would, and one badness has more digits than the section shows.
function ranking(): FailureMinerView {
  return {
    notes: [],
    against_without_agent: null,
    failures: {
      format: "coperceive-failures",
      format_version: 2,
      run_id: "run a",
      weights: { near_weight: 2 },
      frames: [
        { rank: 1, scene_id: "=s1", time_us: 200000, agent_id: "-1", source: "fused", badness: 2.123456, tags: ["ghost_box", "far_range_miss"], object_ids: ["gt:3", "gt:4"] },
        { rank: 2, scene_id: "+s2", time_us: 0, agent_id: "car,2", source: "single", badness: 1, tags: [], object_ids: [] },
      ],
      totals: { frames: 7, failing_frames: 2, misses: 2, false_positives: 1, badness: 3.123456 },
      groups: {
        by: ["distance", "class"],
        run_perturbation: null,
        causes: {
          distance: {
            needs: "stored scores",
            unit: "m",
            edges: [0, 30, 50],
            buckets: [
              { bucket: "50m+", misses: 1, false_positives: 1, badness: 2.123456, frames: 1 },
              { bucket: "0-30m", misses: 1, false_positives: 0, badness: 1, frames: 1 },
            ],
          },
          class: { needs: "stored scores", unit: null, edges: null, buckets: [{ bucket: "=car", misses: 2, false_positives: 1, badness: 3.123456, frames: 2 }] },
        },
      },
    },
  };
}

function named(changes: Partial<FailureList>): FailureMinerView {
  const view = ranking();
  const row = { rank: 1, frame_id: "frame:s1:-1:fused:0", scene_id: "s1", time_us: 0, agent_id: "-1", source: "fused", value: 1.5, badness: 2.5, reference: null, tags: [], object_ids: [] };
  view.failures.list = { name: "tag", selector: null, description: "", against: null, total: 3, summary: null, rows: [row], ...changes };
  return view;
}

const request = (changes: Partial<FailuresRequest> = {}): FailuresRequest => ({ ...defaultRequest("run a"), ...changes });

test("the ranking's CSV has every row with its request, unrounded numbers and no formula", () => {
  assert.equal(
    listCsv(ranking(), request()),
    [
      LIST_HEADER,
      "run a,ranking,,,badness,,,20,7,1,frame:=s1:-1:fused:200000,'=s1,200000,-1,fused,2.123456,2.123456,,ghost_box;far_range_miss,gt:3;gt:4",
      `run a,ranking,,,badness,,,20,7,2,"frame:+s2:car,2:single:0",'+s2,0,"car,2",single,1,1,,,`,
      "",
    ].join("\r\n"),
  );
});

test("a named list's CSV says which list, what ranks it, and the limits it was asked with", () => {
  const second = (view: FailureMinerView, asked: FailuresRequest) => listCsv(view, asked).split("\r\n")[1];
  const row = "1,frame:s1:-1:fused:0,s1,0,-1,fused,1.5,2.5";
  assert.equal(second(named({ selector: "ghost_box" }), request({ top: 1 })), `run a,tag:ghost_box,,,badness,,,1,3,${row},,,`);
  assert.equal(
    second(named({ name: "bucket", selector: "distance=50m+" }), request({ weights: '{\n  "near_weight": 3\n}' })),
    `run a,bucket:distance=50m+,,,badness in the bucket,0;30;50,"{ ""near_weight"": 3 }",20,3,${row},,,`,
  );
  assert.equal(second(named({ name: "fusion-worse" }), request()), `run a,fusion-worse,,,fused badness minus single badness,,,20,3,${row},,,`);
  const delta = named({ name: "run-delta", against: "b" });
  delta.against_without_agent = "-1";
  delta.failures.list!.rows[0].reference = 1;
  assert.equal(second(delta, request()), `run a,run-delta,b,-1,badness minus the other run's badness,,,20,3,${row},1,,`);
});

test("the groups' CSV has every bucket of every cause with its unit, edges and weights", () => {
  assert.equal(
    groupsCsv(ranking(), request({ weights: "{}" })),
    [
      GROUPS_HEADER,
      "run a,distance,stored scores,m,0;30;50,{},50m+,1,1,2.123456,1",
      "run a,distance,stored scores,m,0;30;50,{},0-30m,1,0,1,1",
      "run a,class,stored scores,,,{},'=car,2,1,3.123456,2",
      "",
    ].join("\r\n"),
  );
});

test("the file name says run and list and is one every system takes", () => {
  assert.equal(failuresFileName(ranking(), "list"), "failures-run_a-ranking.csv");
  assert.equal(failuresFileName(named({ name: "bucket", selector: "distance=50m+" }), "list"), "failures-run_a-bucket_distance_50m_.csv");
  assert.equal(failuresFileName(named({ name: "run-delta", against: "b" }), "list"), "failures-run_a-run-delta-vs-b.csv");
  const odd = ranking();
  odd.failures.run_id = `con.é:*?"<>|${"x".repeat(300)}`;
  assert.equal(failuresFileName(odd, "groups"), `failures-con._${"x".repeat(55)}-groups.csv`);
});
