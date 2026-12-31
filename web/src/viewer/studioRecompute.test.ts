// SPDX-License-Identifier: Apache-2.0
/**
 * The fault studio's detections: the request made from the panel state with hostile names, that
 * request as one the plan parity cases hold equal to the CLI's, the run that belongs to what is
 * on screen and every near miss, the jobs in words, and the command for a page without the app.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { experimentInput, type BuilderChoices } from "../desktop/experimentBuilder.ts";
import { zooModelGroups } from "../desktop/experimentChoices.ts";
import type { PipelineEntry } from "../desktop/runPlan.ts";
import type { StudioJob } from "../desktop/studioJob.ts";
import { buildSpec, EMPTY_AGENT, EMPTY_DRAFT, type FaultRepair, type ModelChoice, type StudioDraft } from "./faultStudio.ts";
import type { EvalConfig, RunInfo } from "./predictionTypes.ts";
import type { SensorRow } from "./types.ts";
import {
  cleanRunFor,
  cleanRunsFor,
  describesScene,
  draftFromSpec,
  enterAgain,
  jobChoice,
  jobDiffers,
  jobLine,
  jobNews,
  runCommand,
  runRepair,
  runsOfState,
  setsFaults,
  shownResults,
  studioRequest,
  studioSweep,
  type PanelState,
} from "./studioRecompute.ts";

const parity = JSON.parse(readFileSync(new URL("../../../tests/fixtures/plan_parity/cases.json", import.meta.url), "utf8")) as any;
const listing = JSON.parse(readFileSync(new URL("../../../tests/fixtures/plan_parity/model_list_no_raw.json", import.meta.url), "utf8")) as any;
const caseOf = (name: string) => parity.cases.find((item: any) => item.name === name);

const HOSTILE = "-rsu 'a' $HOME `id`";
const SPEC: string = caseOf("experiment_fault_v2").perturbation;
const REPAIR: FaultRepair = { name: "bev-grid-search", source: "builtin", version: "1", modalities: ["lidar"], options: { cell_m: "0.4", min_gain_cells: "20" } };

function model(plugin: string, key: string): ModelChoice {
  const row = { key, title: null, faults: "applied" as const, reason: null, summary: "Runs as a cluster job", repairs: [REPAIR.name] };
  return { value: JSON.stringify([plugin, key]), plugin, model: row, label: key, disabled: false };
}

function panel(change: Partial<PanelState> = {}): PanelState {
  return { sceneId: "val00", spec: SPEC, ego: "ego", model: model("opencood", "cobevt-lidar-v2xset"), repair: null, ...change };
}

const CONFIG = { criterion: "bev_iou", thresholds: [0.5] } as unknown as EvalConfig;

function run(id: string, provenance: Record<string, unknown>, change: Partial<RunInfo> = {}, name = "opencood cobevt-lidar-v2xset 1"): RunInfo {
  const recorded = { plugin: "opencood", model: "cobevt-lidar-v2xset", status: "complete", reason: null, checkpoint: { md5: "aa" }, ...provenance };
  const meta = { format_version: 1, run_id: id, model: name, created_utc: "2026-12-26T00:00:00Z", score_note: "", categories: [], sources: {}, provenance: recorded };
  return { run_id: id, run: meta, evaluated: true, config: CONFIG, outputs: [], ...change } as RunInfo;
}

/** What `run.json` records for SPEC: every field of the spec, null where it is off. */
const RECORDED = caseOf("experiment_fault_v2").experiment.fault;

test("the request is what the panel shows, field by field, names unchanged", () => {
  const scene = `scene '$(id)' "q"; rm -rf ~`;
  const picked = model("plug`in`", "mo'del $HOME");
  assert.deepEqual(studioRequest(panel({ sceneId: scene, model: picked, repair: REPAIR })), {
    scene_id: scene,
    plugin: "plug`in`",
    model: "mo'del $HOME",
    spec: SPEC,
    repair: "bev-grid-search",
  });
  // The clean run beside it: the same scene and model, no faults and so no repair.
  assert.deepEqual(studioRequest(panel({ sceneId: scene, model: picked, repair: REPAIR }), true), {
    scene_id: scene,
    plugin: "plug`in`",
    model: "mo'del $HOME",
    spec: null,
    repair: null,
  });
  assert.deepEqual(studioRequest(panel({ model: null })), { scene_id: "val00", plugin: null, model: null, spec: SPEC, repair: null });
  // A sweep is the same request with one word more; a job never has the word.
  const shown = panel({ sceneId: scene, model: picked, repair: REPAIR });
  assert.deepEqual(studioSweep(shown), { ...studioRequest(shown), sweep: true });
  assert.ok(!("sweep" in studioRequest(shown)));
  assert.deepEqual(["seed=0", "seed=12", "latency_ms=100,seed=0", SPEC].map(setsFaults), [false, false, true, true]);
});

test("a request from the panel makes the experiment of the plan parity cases: no new shape", () => {
  const plugin = listing.plugins[0];
  const pipeline = { id: "opencood", source: "builtin", builtin: plugin, plugin_manifest: plugin.manifest } as unknown as PipelineEntry;
  const zoo = zooModelGroups([pipeline]).flatMap((group) => group.models);
  for (const [name, repair] of [["experiment_fault_v2", null], ["experiment_fault_repair", REPAIR]] as const) {
    const wanted = caseOf(name);
    const request = studioRequest(panel({ spec: wanted.perturbation, repair }));
    const chosen = zoo.find((entry) => entry.plugin === request.plugin && entry.key === request.model);
    assert.ok(chosen);
    // What New experiment is filled in with from the request; the rest is the user's.
    const choices: BuilderChoices = {
      adapter: "v2xset",
      split: "test",
      sceneFolder: `${wanted.root}/scenes`,
      sceneIds: [request.scene_id],
      rawRoot: wanted.root,
      model: chosen,
      checkpoint: wanted.checkpoint,
      trustCheckpointPickle: false,
      pluginPython: "",
      preset: null,
      faultText: request.spec,
      repair: { name: request.repair ?? "", options: [] },
      gres: "",
      constraint: "",
      overrides: [],
    };
    const made = experimentInput(choices) as Exclude<ReturnType<typeof experimentInput>, { error: string }>;
    assert.ok(!("error" in made));
    assert.equal(made.perturbation, wanted.perturbation);
    assert.deepEqual(made.repair, repair === null ? null : { name: REPAIR.name, options: [] });
    const experiment = made.experiment as any;
    for (const block of Object.keys(wanted.experiment)) {
      const keys = (value: unknown) => (value && typeof value === "object" && block !== "fault" ? Object.keys(value).sort() : null);
      assert.deepEqual(keys(experiment[block]), keys(wanted.experiment[block]), `${name}: ${block}`);
    }
    assert.deepEqual(experiment.model, wanted.experiment.model);
    assert.deepEqual(experiment.seeds, wanted.experiment.seeds);
  }
});

test("a finished run belongs to the panel only with the same faults, repair and model", () => {
  const mine = run("mine", { perturbation: RECORDED });
  const other = (change: object) => ({ ...RECORDED, ...change });
  const agents = (values: object) => other({ agents: { [HOSTILE]: values } });
  const near = [
    run("no-faults", {}),
    run("other-seed", { perturbation: other({ seed: 8 }) }),
    run("other-value", { perturbation: agents({ pose_offset_x: 0.5, pose_offset_yaw: 10.5 }) }),
    run("one-fault-less", { perturbation: agents({ pose_offset_x: 0.5 }) }),
    run("one-fault-more", { perturbation: other({ packet_loss: 0 }) }),
    run("other-agent", { perturbation: other({ agents: { "car-2": { pose_offset_x: 0.5, pose_offset_yaw: 10 } } }) }),
    run("repaired", { perturbation: RECORDED, repair: { name: REPAIR.name, version: "1", options: REPAIR.options } }),
    run("other-model", { perturbation: RECORDED, model: "fcooper-lidar-v2xset" }),
    run("other-plugin", { perturbation: RECORDED, plugin: "fork" }),
  ];
  const found = runsOfState([...near, mine], panel());
  assert.deepEqual([found.ready.map((item) => item.run_id), found.waiting], [["mine"], []]);
  // Without a model in the panel each model's run counts, newest first; the panel names it.
  const later = run("later", { perturbation: RECORDED, model: "other" });
  later.run.created_utc = "2026-12-27T00:00:00Z";
  assert.deepEqual(runsOfState([mine, later], panel({ model: null })).ready.map((item) => item.run_id), ["later", "mine"]);
  // Nothing belongs to a panel whose text is not known yet, or to one without faults.
  assert.deepEqual(runsOfState([mine, run("clean", {})], panel({ spec: null })), { ready: [], waiting: [] });
  assert.deepEqual(runsOfState([mine, run("clean", {})], panel({ spec: "seed=0" })), { ready: [], waiting: [] });
  assert.deepEqual(runsOfState(null, panel()), { ready: [], waiting: [] });
  // Version 1: run.json holds all eight keys, the text only those that are set.
  const flat = { seed: 3, latency_frames: null, latency_ms: 100.0, packet_loss: null, pose_noise_xy: 0.2, pose_noise_yaw: null, max_agents: null, agent_dropout: null };
  const v1 = panel({ spec: "latency_ms=100,pose_noise_xy=0.2,seed=3" });
  assert.equal(runsOfState([run("v1", { perturbation: flat })], v1).ready.length, 1);
  assert.equal(runsOfState([run("v1", { perturbation: { ...flat, seed: 4 } })], v1).ready.length, 0);
});

test("a repair counts with its version and options, a package's method by its name", () => {
  const repaired = (repair: object) => run("r", { perturbation: RECORDED, repair: { name: REPAIR.name, version: "1", options: REPAIR.options, ...repair } });
  const ready = (item: RunInfo, repair: FaultRepair | null) => runsOfState([item], panel({ repair })).ready.length;
  assert.equal(ready(repaired({}), REPAIR), 1);
  assert.equal(ready(repaired({ options: { cell_m: "0.5", min_gain_cells: "20" } }), REPAIR), 0);
  assert.equal(ready(repaired({ version: "2" }), REPAIR), 0);
  assert.equal(ready(repaired({ name: "pkg-fix" }), REPAIR), 0);
  assert.equal(ready(run("none", { perturbation: RECORDED }), REPAIR), 0);
  const pkg: FaultRepair = { name: "pkg-fix", source: "package", version: null, modalities: null, options: null };
  assert.equal(ready(repaired({ name: "pkg-fix", version: "9", options: { a: "1" } }), pkg), 1);
});

test("without a model in the panel any repair counts, and the run says its own", () => {
  // The packaged app lists no model, so there is no repair to choose: one typed in New experiment.
  const options = { cell_m: "0.5", min_gain_cells: "20" };
  const repaired = run("repaired", { perturbation: RECORDED, repair: { name: REPAIR.name, version: "1", options } });
  const bare = run("bare", { perturbation: RECORDED });
  const found = runsOfState([repaired], panel({ model: null }));
  assert.deepEqual([found.ready.map((item) => item.run_id), found.waiting], [["repaired"], []]);
  assert.equal(runRepair(repaired), "Its poses were repaired with bev-grid-search 1 (cell_m=0.5, min_gain_cells=20).");
  assert.equal(runRepair(bare), "It had no repair.");
  assert.deepEqual(runsOfState([bare], panel({ model: null })).ready, [bare]);
  // Another spec stays another spec.
  assert.deepEqual(runsOfState([repaired], panel({ model: null, spec: "latency_ms=100,seed=0" })).ready, []);
});

test("without a model the unrepaired run comes first and the repaired one is its own result", () => {
  const at = (id: string, day: string, change: object = {}) => {
    const item = run(id, { perturbation: RECORDED, ...change });
    item.run.created_utc = `2026-12-${day}T00:00:00Z`;
    return item;
  };
  const fixed = { repair: { name: REPAIR.name, version: "1", options: REPAIR.options } };
  const runs = [at("fixed-new", "28", fixed), at("bare-old", "20"), at("fixed-old", "21", fixed), at("bare-new", "25"), at("fixed-mid", "26", fixed)];
  const shown = (change: Partial<PanelState>) =>
    shownResults(runsOfState(runs, panel(change)).ready).map((item) => [item.run.run_id, item.repaired, item.count]);
  assert.deepEqual(shown({ model: null }), [["bare-new", false, 2], ["fixed-new", true, 3]]);
  assert.deepEqual(shown({}), [["bare-new", false, 2]]);
  assert.deepEqual(shown({ repair: REPAIR }), [["fixed-new", true, 3]]);
  assert.deepEqual(shownResults([]), []);
});

test("a partial, unfinished or unscored run is named with the reason, never offered", () => {
  const partial = run("partial", { perturbation: RECORDED, status: "partial", reason: "frame_timeout" });
  const silent = run("silent", { perturbation: RECORDED, status: undefined });
  const unscored = run("unscored", { perturbation: RECORDED }, { evaluated: false, config: null });
  const ego = (id: string) => run(`ego-${id}`, { perturbation: RECORDED, options: { ego_agent: id } });
  const found = runsOfState([partial, silent, unscored, ego("rsu"), ego("ego"), ego("")], panel());
  assert.deepEqual(found.ready.map((item) => item.run_id), ["ego-ego", "ego-"]);
  assert.deepEqual(found.waiting.map((item) => item.reason), [
    "it stopped before the end (frame_timeout)",
    "it does not record that it finished",
    "it is not scored: use coperceive eval run",
    "it was run with rsu as the ego, which is not the ego of this preview",
  ]);
});

test("a run whose record does not hold for this scene is named with the reason, never offered", () => {
  const left = (scenes: string[]) => run("forced", { perturbation: RECORDED, scenes_with_other_settings: scenes });
  const found = runsOfState([left(["val00", "val01"])], panel());
  assert.deepEqual(found.ready, []);
  assert.deepEqual(found.waiting.map((item) => item.reason), ["its boxes of this scene were made with other settings than it records"]);
  // Another scene was left as it was: the record holds for this one.
  assert.equal(runsOfState([left(["val01"])], panel()).ready.length, 1);
  assert.deepEqual([left(["val00"]), left(["val01"]), run("plain", {})].map((item) => describesScene(item, "val00")), [false, true, true]);
});

test("the clean run beside it is of the same model, checkpoint and protocol, finished and scored", () => {
  const faulted = run("faulted", { perturbation: RECORDED });
  const clean = run("clean", {});
  const near = [
    faulted,
    run("repaired", { repair: { name: "x", version: "1", options: {} } }),
    run("partial", { status: "partial" }),
    run("unscored", {}, { evaluated: false, config: null }),
    run("other-weights", { checkpoint: { md5: "bb" } }),
    run("other-version", {}, {}, "opencood cobevt-lidar-v2xset 2"),
    run("other-protocol", {}, { config: { ...CONFIG, ranking_scope: "per_frame", gt_scope: "connected_union" } as EvalConfig }),
  ];
  assert.equal(cleanRunFor(near, faulted), null);
  assert.equal(cleanRunFor([...near, clean], faulted), clean);
  const unhashed = run("unhashed", { checkpoint: null });
  assert.equal(cleanRunFor([unhashed], faulted), unhashed);
  assert.equal(cleanRunFor(null, faulted), null);
});

test("the clean run had the same options, but for those that change no box", () => {
  const given = { checkpoint: "/scratch/1/a.zip", ego_agent: "", score_threshold: -1, config_overrides: "", trust_checkpoint_pickle: true, device: "" };
  const faulted = run("faulted", { perturbation: RECORDED, options: given });
  const clean = (change: Record<string, unknown>, provenance: Record<string, unknown> = {}) => run("clean", { options: { ...given, ...change }, ...provenance });
  const differ = (item: RunInfo, other = faulted) => {
    const [found] = cleanRunsFor([item], other);
    assert.equal(cleanRunFor([item], other), found.options.length === 0 ? item : null);
    return found.options;
  };
  // The job's own copy of the same checkpoint, the pickle consent and the device.
  assert.deepEqual(differ(clean({ checkpoint: "/scratch/2/a.zip", trust_checkpoint_pickle: false, device: "cuda:0", max_checkpoint_bytes: 5 })), []);
  assert.deepEqual(differ(clean({ ego_agent: undefined, config_overrides: undefined })), [], "empty is not given");
  // Each near miss.
  assert.deepEqual(differ(clean({ ego_agent: "car-2" })), ["ego_agent"]);
  assert.deepEqual(differ(clean({ score_threshold: 0.2 })), ["score_threshold"]);
  const overrides = '[{"path":["train_params","max_cav"],"value":2}]';
  assert.deepEqual(differ(clean({ config_overrides: overrides, score_threshold: 0 })), ["config_overrides", "score_threshold"]);
  assert.deepEqual(differ(clean({ transmit_bits: 8 })), ["transmit_bits"]);
  // 32 bits only counts the bytes, so it is a pair with a run that did not count them.
  const counted = run("counted", { perturbation: RECORDED, options: { ...given, transmit_bits: 32 } });
  assert.deepEqual(differ(clean({ transmit_bits: 32 })), []);
  assert.deepEqual(differ(clean({ transmit_bits: 0 }), counted), []);
  assert.deepEqual(differ(clean({ transmit_bits: 8 }), counted), ["transmit_bits"]);
  assert.deepEqual(differ(clean({}, { agents: ["car-1", "car-2"] })), ["--agents"]);
  assert.deepEqual(differ(clean({}, { agents: null })), []);
  // Another source of the model gives other boxes; a run of an earlier version records none.
  const sourced = run("sourced", { perturbation: RECORDED, options: given, source: "fused" });
  assert.deepEqual(differ(clean({}, { source: "single" }), sourced), ["--source"]);
  assert.deepEqual(differ(clean({}, { source: "fused" }), sourced), []);
  assert.deepEqual(differ(clean({}), sourced), []);
  // A path is compared when nothing recorded says what it led to.
  assert.deepEqual(differ(clean({ checkpoint: "/scratch/2/a.zip" }, { checkpoint: null })), ["checkpoint"]);
  const cloned = run("cloned", { perturbation: RECORDED, options: { ...given, code_dir: "/clone/a" }, code_commit: "c1" });
  assert.deepEqual(differ(clean({ code_dir: "/clone/b" }, { code_commit: "c1" }), cloned), []);
  assert.deepEqual(differ(clean({ code_dir: "/clone/b" }, { code_commit: "c2" }), cloned), ["code_dir"]);
  // The same folder can hold other code by the time of the second run.
  assert.deepEqual(differ(clean({ code_dir: "/clone/a" }, { code_commit: "c2" }), cloned), ["code_dir"]);
  // The same protocol with other thresholds, as of another evaluation preset, counts other hits.
  const strict = { ...clean({}), config: { ...CONFIG, thresholds: [0.7] } as EvalConfig };
  assert.deepEqual(differ(strict), ["the evaluation settings"]);
  // The newest is taken only when it fits; an older one that does is found behind it.
  const newer = clean({ score_threshold: 0.2 });
  newer.run.created_utc = "2026-12-27T00:00:00Z";
  const fits = clean({});
  assert.equal(cleanRunFor([newer, fits], faulted), fits);
});

test("the clean job of a run with config overrides or a clone folder names what the user enters again", () => {
  const said = (options?: Record<string, unknown>) => enterAgain(run("faulted", { perturbation: RECORDED, options }));
  const overrides = '[{"path":["train_params","max_cav"],"value":2}]';
  const end = "That is not handed over: set it in New experiment yourself.";
  // The manifest's defaults are recorded too, and an earlier version records no options.
  assert.equal(said({ config_overrides: "", code_dir: "", code_build: false, score_threshold: -1 }), "");
  assert.equal(said(undefined), "");
  assert.equal(said({ config_overrides: overrides, code_dir: "" }), `Its clean job also needs the same config overrides (step 6). ${end}`);
  assert.equal(
    said({ config_overrides: overrides, code_dir: "/clone/a" }),
    `Its clean job also needs the same config overrides (step 6) and the same model code (Bring your own model). ${end}`,
  );
});

const READ = new Date(2026, 11, 28, 14, 2).getTime();

function job(change: Partial<StudioJob> = {}, request: Partial<StudioJob["request"]> = {}): StudioJob {
  return {
    request: { ...studioRequest(panel()), ...request },
    repair_options: [],
    job_id: "4242",
    plan_id: "plan-7",
    server_name: "Cluster A",
    state: "pending",
    queue_reason: "Priority",
    exit_code: null,
    read_at: READ,
    followed: true,
    ...change,
  };
}

test("each state of a job is said in words, with the reason and where to look", () => {
  const name = "Faulted job 4242 (opencood cobevt-lidar-v2xset) on Cluster A";
  assert.equal(jobLine(job(), READ + 5_000), `${name}: queued (Priority), read at 14:02.`);
  assert.equal(jobLine(job({ queue_reason: null }), READ), `${name}: queued, read at 14:02.`);
  assert.equal(jobLine(job({ state: "running" }), READ), `${name}: running, read at 14:02.`);
  const repaired = job({ state: "running", repair_options: ["cell_m=0.5"] }, { repair: REPAIR.name });
  assert.ok(jobLine(repaired, READ).includes("(opencood cobevt-lidar-v2xset, repair bev-grid-search with cell_m=0.5)"));
  assert.equal(jobLine(job({ state: "completed", exit_code: 0 })), `${name}: finished. Its run is plan-7.`);
  assert.equal(jobLine(job({ state: "failed", exit_code: 5 })), `${name}: the model finished, but scoring the run failed. The job's page shows why.`);
  assert.equal(jobLine(job({ state: "failed", exit_code: 3 })), `${name}: failed (exit code 3). The job's page shows its error output.`);
  assert.equal(jobLine(job({ state: "cancelled" })), `${name}: cancelled.`);
  assert.equal(jobLine(job({ state: "unknown" })), `${name}: the scheduler does not say its state. Look at the job's page.`);
  assert.match(jobLine(job({}, { spec: null })), /^Clean job 4242 /);
});

test("what is announced of a job changes with its state and not with the time of a read", () => {
  const states = ["pending", "running", "completed", "failed", "cancelled", "unknown"];
  const words = ["queued", "running", "finished", "failed", "cancelled", "state unknown"];
  assert.deepEqual(states.map((state) => jobNews(job({ state }))), words.map((said) => `Faulted job 4242: ${said}.`));
  assert.equal(jobNews(job({}, { spec: null })), "Clean job 4242: queued.");
  const later = job({ state: "running", read_at: READ + 60_000 });
  assert.notEqual(jobLine(later, READ + 60_000), jobLine(job({ state: "running" }), READ));
  assert.equal(jobNews(later), jobNews(job({ state: "running" })));
});

test("a state nothing reads any more says when it was read and where the job is now", () => {
  const history = "Run history in the main window has the job.";
  const old = "running when last read at 14:02. It is not followed now: New experiment was closed or cannot reach the server.";
  // Said by the job watch as it closes, or seen by the age of the read when it could not say so.
  assert.ok(jobLine(job({ state: "running", followed: false }), READ).endsWith(`${old} ${history}`));
  assert.ok(jobLine(job({ state: "running" }), READ + 3_600_000).endsWith(`${old} ${history}`));
  assert.ok(jobLine(job({ state: "failed", exit_code: 3, followed: false })).endsWith(`failed (exit code 3). ${history}`));
  assert.ok(jobLine(job({ state: "failed", exit_code: 5, followed: false })).endsWith(`scoring the run failed. ${history}`));
  assert.ok(jobLine(job({ state: "completed", followed: false })).endsWith(": finished. Its run is plan-7."), "an end stays the end");
});

test("a job says how it differs from the screen, and loading its faults removes every difference", () => {
  const listed = [model("opencood", "cobevt-lidar-v2xset"), model("opencood", "other")];
  const repairsOf = () => [REPAIR];
  const said = (item: StudioJob, state: PanelState) => jobDiffers(item, state, jobChoice(item, listed, repairsOf));
  const differ = (parts: string) => `It is not for what is on screen: its ${parts}.`;
  assert.equal(said(job(), panel()), "");
  assert.equal(said(job(), panel({ spec: "latency_ms=100,seed=0" })), differ("faults differ"));
  assert.equal(said(job(), panel({ model: listed[1] })), differ("model differs"));
  assert.equal(said(job(), panel({ spec: "seed=0", model: listed[1], repair: REPAIR })), differ("faults and its model and its repair differ"));
  assert.equal(said(job(), panel({ spec: null, model: null })), "", "not known yet, and no model to compare");
  assert.equal(said(job({}, { repair: REPAIR.name }), panel({ repair: REPAIR })), "");
  assert.equal(said(job({}, { repair: REPAIR.name }), panel()), differ("repair differs"));
  assert.equal(said(job({ repair_options: ["cell_m=0.40"] }, { repair: REPAIR.name }), panel({ repair: REPAIR })), "");
  // A clean job stays the clean job whatever faults are set.
  assert.equal(said(job({}, { spec: null }), panel({ spec: "seed=9", repair: REPAIR })), "");
  // No model on screen, as in the packaged app: a repair typed in New experiment is no change here.
  const typed = job({ repair_options: ["cell_m=0.5"] }, { repair: REPAIR.name });
  assert.equal(jobDiffers(typed, panel({ model: null }), jobChoice(typed, [], repairsOf)), "");
  // Options, a method or a model the panel cannot choose: said as that, not as a change.
  const beyond = "This panel cannot choose its repair or the repair's options. With No model it shows runs with these faults and any repair.";
  assert.equal(said(typed, panel({ repair: REPAIR })), beyond);
  assert.equal(said(job({}, { repair: "pkg-fix" }), panel()), beyond);
  assert.equal(said(job({}, { model: "cluster-only" }), panel()), differ("model differs"));

  const jobs = [job(), typed, job({}, { repair: REPAIR.name }), job({}, { repair: "pkg-fix" }), job({}, { model: "cluster-only", repair: REPAIR.name })];
  for (const item of jobs) {
    const loaded = panel({ ...jobChoice(item, listed, repairsOf), spec: item.request.spec });
    assert.equal(said(item, loaded), "", JSON.stringify(item.request));
    // And then the job's finished run is what the panel offers.
    const options = { ...REPAIR.options, ...(item === typed ? { cell_m: "0.5" } : {}) };
    const { plugin, model: key, repair } = item.request;
    const made = run("plan-7", { perturbation: RECORDED, plugin, model: key, ...(repair ? { repair: { name: repair, version: "1", options } } : {}) });
    assert.deepEqual(runsOfState([made], loaded).ready, [made], JSON.stringify(item.request));
  }
});

test("a job's faults load into the panel's fields and make the same spec again", () => {
  const lidar = { agent_id: HOSTILE, sensor_id: "li'dar", modality: "lidar" } as unknown as SensorRow;
  const calibration = new Map([["li'dar", new Map([["offset.x", "0.1"], ["drift_per_s.yaw", "0.02"]])]]);
  const fields = new Map([["pose_offset_x", "0.5"], ["time_offset_ms", "100"]]);
  const typed: StudioDraft = {
    seed: "7",
    all: new Map([["packet_loss", "0"], ["latency_frames", "2"]]),
    agents: new Map([[HOSTILE, { ...EMPTY_AGENT, fields, dropout: new Map([["li'dar", "0.25"]]), calibration }], ["gone", { ...EMPTY_AGENT, drop: true }]]),
  };
  const scene = { agents: ["ego", HOSTILE, "gone"], sensors: [lidar] };
  const text = buildSpec(typed, "ego", scene).text;
  assert.ok(text);
  const canonical = JSON.stringify({ ...JSON.parse(text), format: "coperceive-fault-spec", format_version: 2 });
  const loaded = draftFromSpec(canonical);
  assert.ok(loaded);
  assert.deepEqual(JSON.parse(buildSpec(loaded, "ego", scene).text ?? ""), JSON.parse(text));
  assert.deepEqual(draftFromSpec("latency_ms=100,seed=3"), { ...EMPTY_DRAFT, seed: "3", all: new Map([["latency_ms", "100"]]) });
  assert.equal(draftFromSpec("rm -rf ~"), null);
});

/** The words a POSIX shell makes of a command whose quoting is only single quotes and backslashes. */
function shellWords(command: string): string[] {
  const words: string[] = [];
  let word: string | null = null;
  for (let at = 0; at < command.length; at += 1) {
    const letter = command[at]!;
    if (letter === "'") {
      const end = command.indexOf("'", at + 1);
      word = (word ?? "") + command.slice(at + 1, end);
      at = end;
    } else if (letter === "\\") {
      word = (word ?? "") + command[(at += 1)]!;
    } else if (letter === " ") {
      if (word !== null) words.push(word);
      word = null;
    } else {
      assert.match(letter, /[A-Za-z0-9_./=:-]/, `${letter} outside quotes`);
      word = (word ?? "") + letter;
    }
  }
  return word === null ? words : [...words, word];
}

test("the command holds every value as one word and refuses a scene id it cannot name", () => {
  const scene = "scene '$(id)' `x`; rm -rf ~";
  const command = runCommand(panel({ sceneId: scene, repair: REPAIR }));
  assert.deepEqual(shellWords(command), [
    "coperceive",
    "model",
    "run",
    "opencood",
    "--model=cobevt-lidar-v2xset",
    "--scenes=SCENES_FOLDER",
    `--scene-ids=${scene}`,
    "--out=RUNS_FOLDER",
    "--run-id=RUN_ID",
    "--option=checkpoint=CHECKPOINT_FILE",
    `--perturb=${SPEC}`,
    "--repair=bev-grid-search",
    "--evaluate",
  ]);
  const bare = shellWords(runCommand(panel({ model: null })));
  assert.deepEqual([bare[3], bare[4], bare.some((word) => word.startsWith("--repair"))], ["PLUGIN", "--model=MODEL", false]);
  assert.equal(runCommand(panel({ sceneId: "a,b" })), "");
  assert.equal(runCommand(panel({ spec: null })), "");
});
