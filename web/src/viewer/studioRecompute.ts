// SPDX-License-Identifier: Apache-2.0
/**
 * The fault studio's detections (docs/viewer.md, "Fault studio"): the request it hands to New
 * experiment or to Sweeps, the notes of its jobs in words, the run of the scene that belongs to what the
 * panel shows, and the same run as a command. The preview is instant; detections always come
 * from a job. A run is matched by what its run.json records, never by its name.
 */
import { readFaultText } from "../desktop/experimentBuilder";
import { EXIT_SCORING_FAILED, isJobActive, sameEvalProtocol } from "../desktop/runPlan";
import type { StudioJob, StudioRequest } from "../desktop/studioJob";
import { shellWord } from "../desktop/sweepArrayPlan";
import {
  AGENT_FIELDS,
  ALL_AGENT_FIELDS,
  AXES,
  EMPTY_AGENT,
  type AgentDraft,
  type FaultRepair,
  type ModelChoice,
  type StudioDraft,
} from "./faultStudio";
import type { RunInfo } from "./predictionTypes";

/**
 * What the panel shows: `spec` is the server's canonical text, null until it has answered; `ego`
 * is the agent its preview never faults. Without a model there is no repair to choose either,
 * so neither is compared with a run or a job: these then say their own.
 */
export type PanelState = {
  sceneId: string;
  spec: string | null;
  ego: string | null;
  model: ModelChoice | null;
  repair: FaultRepair | null;
};

/** Whether coperceive's text sets any fault: `seed=N` alone sets none. */
export const setsFaults = (spec: string): boolean => !/^seed=\d+$/.test(spec);

/** The job for what is on screen; `clean`: the same without faults and repair. */
export function studioRequest(state: PanelState, clean = false): StudioRequest {
  return {
    scene_id: state.sceneId,
    plugin: state.model?.plugin ?? null,
    model: state.model?.model.key ?? null,
    spec: clean ? null : state.spec,
    repair: clean ? null : (state.repair?.name ?? null),
  };
}

/** The sweep that starts from what is on screen: each fault with its one value. */
export const studioSweep = (state: PanelState): StudioRequest => ({ ...studioRequest(state), sweep: true });

/** A recorded value without its nulls and with sorted keys, so equal faults have one text. */
function plain(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(plain);
  if (typeof value !== "object" || value === null) return value;
  const kept = Object.entries(value).filter(([, item]) => item !== null);
  return Object.fromEntries(kept.sort(([a], [b]) => (a < b ? -1 : 1)).map(([key, item]) => [key, plain(item)]));
}
const same = (a: unknown, b: unknown): boolean => JSON.stringify(plain(a)) === JSON.stringify(plain(b));

/** The fault object of coperceive's text, or null. */
function faultOf(spec: string | null): Record<string, unknown> | null {
  const read = spec === null ? null : readFaultText(spec);
  return read && !("error" in read) ? read.fault : null;
}

export function sameSpec(a: string | null, b: string | null): boolean {
  return same(faultOf(a), faultOf(b));
}

function sameRepair(run: RunInfo, { model, repair: chosen }: PanelState): boolean {
  const recorded = run.run.provenance?.repair ?? null;
  if (model === null) return true;
  if (!recorded || !chosen) return recorded === null && chosen === null;
  // A package's method is listed by name only: its version and options are then not compared.
  return (
    recorded.name === chosen.name &&
    (chosen.version === null || recorded.version === chosen.version) &&
    (chosen.options === null || same(recorded.options, chosen.options))
  );
}

function sameModel(run: RunInfo, model: ModelChoice | null): boolean {
  const recorded = run.run.provenance;
  return model === null || (recorded?.plugin === model.plugin && recorded.model === model.model.key);
}

/** Why a run is not offered as a result yet, or "" when it is finished and scored. */
function notReady(run: RunInfo): string {
  const recorded = run.run.provenance;
  if (recorded?.status === "partial") return `it stopped before the end${recorded.reason ? ` (${recorded.reason})` : ""}`;
  if (recorded?.status !== "complete") return "it does not record that it finished";
  return run.evaluated ? "" : "it is not scored: use coperceive eval run";
}

/** Why a run has another ego than the preview, or "": one its `ego_agent` option named. */
function otherEgo(run: RunInfo, ego: string | null): string {
  const named = run.run.provenance?.options?.ego_agent;
  if (typeof named !== "string" || named === "" || named === ego) return "";
  return `it was run with ${named} as the ego, which is not the ego of this preview`;
}

/** Whether the run's one record holds for this scene: `model run --force` names the scenes it left as they were. */
export const describesScene = (run: RunInfo, sceneId: string): boolean =>
  !run.run.provenance?.scenes_with_other_settings?.includes(sceneId);

const newestFirst = (runs: RunInfo[]): RunInfo[] =>
  runs.sort((a, b) => (a.run.created_utc < b.run.created_utc ? 1 : a.run.created_utc > b.run.created_utc ? -1 : 0));

/**
 * The scene's runs with exactly the faults and, when a model is chosen, the model and repair on
 * screen, newest first: finished and scored ones, and the others with the reason.
 */
export function runsOfState(
  runs: readonly RunInfo[] | null,
  state: PanelState,
): { ready: RunInfo[]; waiting: { run: RunInfo; reason: string }[] } {
  const fault = faultOf(state.spec);
  const mine = (runs ?? []).filter((run) => {
    const recorded = run.run.provenance?.perturbation ?? null;
    return fault !== null && recorded !== null && same(recorded, fault) && sameModel(run, state.model) && sameRepair(run, state);
  });
  const otherSettings = "its boxes of this scene were made with other settings than it records";
  const read = newestFirst(mine).map((run) => ({
    run,
    reason: describesScene(run, state.sceneId) ? notReady(run) || otherEgo(run, state.ego) : otherSettings,
  }));
  return { ready: read.filter((item) => item.reason === "").map((item) => item.run), waiting: read.filter((item) => item.reason !== "") };
}

/**
 * What the panel shows of the ready runs: the newest without a repair, then the newest with
 * one, each with how many of its kind there are. Without a model in the panel both can be
 * there, and a repaired run alone would make the faults look harmless.
 */
export function shownResults(ready: readonly RunInfo[]): { run: RunInfo; repaired: boolean; count: number }[] {
  return [false, true].flatMap((repaired) => {
    const kind = ready.filter((run) => Boolean(run.run.provenance?.repair) === repaired);
    return kind.length > 0 ? [{ run: kind[0], repaired, count: kind.length }] : [];
  });
}

/** Options that choose where a model runs or guard how its file is read, and change no box. */
const LOADING_OPTIONS = ["device", "max_checkpoint_bytes", "trust_checkpoint_pickle"];

/**
 * The options, by name, that two runs were not both given, and the evaluation settings when
 * these differ: their boxes, or which of them count as hits, can differ for these. A path is
 * left out only when the run records what it led to and that is equal: the checkpoint's MD5,
 * the commit of the code folder. The same code folder at another commit is other code. An
 * empty option is one not given. transmit_bits=32 only counts the bytes sent and changes no
 * box, so it equals 0, the default; a lower width rounds what is sent.
 */
export function otherOptions(a: RunInfo, b: RunInfo): string[] {
  const [one, two] = [a.run.provenance, b.run.provenance];
  const left = new Set(LOADING_OPTIONS);
  if (one?.checkpoint?.md5 && one.checkpoint.md5 === two?.checkpoint?.md5) left.add("checkpoint");
  if (one?.code_commit && one.code_commit === two?.code_commit) left.add("code_dir");
  const otherCode = Boolean(one?.code_commit && two?.code_commit && one.code_commit !== two.code_commit);
  const given = (options: Record<string, unknown> | undefined, name: string) => {
    const value = options?.[name];
    if (name === "transmit_bits" && (value === 0 || value === 32)) return null;
    return value === undefined || value === "" ? null : value;
  };
  const names = [...new Set([...Object.keys(one?.options ?? {}), ...Object.keys(two?.options ?? {})])].sort();
  const differ = names.filter(
    (name) => (name === "code_dir" && otherCode) || (!left.has(name) && !same(given(one?.options, name), given(two?.options, name))),
  );
  if (!same(one?.agents ?? null, two?.agents ?? null)) differ.push("--agents");
  if (one?.source && two?.source && one.source !== two.source) differ.push("--source");
  if (!same(a.config, b.config)) differ.push("the evaluation settings");
  return differ;
}

/**
 * The finished, scored runs without faults or repair of the model, version, evaluation protocol
 * and, when both record one, checkpoint file of `faulted`, newest first, each with the options
 * that differ. Only one without any is its clean run.
 */
export function cleanRunsFor(runs: readonly RunInfo[] | null, faulted: RunInfo): { run: RunInfo; options: string[] }[] {
  const weights = faulted.run.provenance?.checkpoint?.md5;
  const clean = (runs ?? []).filter((run) => {
    const recorded = run.run.provenance;
    const own = recorded?.checkpoint?.md5;
    return (
      notReady(run) === "" &&
      !recorded?.perturbation &&
      !recorded?.repair &&
      run.run.model === faulted.run.model &&
      sameEvalProtocol(run.config, faulted.config) &&
      (!own || !weights || own === weights)
    );
  });
  return newestFirst(clean).map((run) => ({ run, options: otherOptions(run, faulted) }));
}

export function cleanRunFor(runs: readonly RunInfo[] | null, faulted: RunInfo): RunInfo | null {
  return cleanRunsFor(runs, faulted).find((item) => item.options.length === 0)?.run ?? null;
}

/**
 * What the clean job of a run needs and a request does not carry, in a sentence, or "": the run's
 * config overrides and the clone folder its model's code came from. New experiment has a place
 * for both, but only the user can fill it.
 */
export function enterAgain(run: RunInfo): string {
  const options = run.run.provenance?.options;
  const needs = [
    options?.config_overrides ? "the same config overrides (step 6)" : "",
    options?.code_dir ? "the same model code (Bring your own model)" : "",
  ].filter(Boolean);
  return needs.length > 0
    ? `Its clean job also needs ${needs.join(" and ")}. That is not handed over: set it in New experiment yourself.`
    : "";
}

/** The repair a run records, in words, for a panel that cannot hold it against its own choice. */
export function runRepair(run: RunInfo): string {
  const repair = run.run.provenance?.repair;
  if (!repair) return "It had no repair.";
  const options = Object.entries(repair.options).map(([name, value]) => `${name}=${value}`);
  return `Its poses were repaired with ${repair.name} ${repair.version}${options.length > 0 ? ` (${options.join(", ")})` : ""}.`;
}

const jobName = (job: StudioJob): string => `${job.request.spec === null ? "Clean job" : "Faulted job"} ${job.job_id}`;

const STATE_WORDS: Record<string, string> = { pending: "queued", completed: "finished", unknown: "state unknown" };

/**
 * What a screen reader is told of a job: its state alone. The line below has the time of the
 * last read too, which changes each minute and is no news.
 */
export const jobNews = (job: StudioJob): string => `${jobName(job)}: ${STATE_WORDS[job.state] ?? job.state}.`;

/** After this long without a read (the job watch reads every 10 s) a note counts as old. */
const OLD_MS = 120_000;

/**
 * A job's state in words, as the job watch read it and when: nothing reads it a second time, so
 * a state that can still change is only as new as that read.
 */
export function jobLine(job: StudioJob, now: number = Date.now()): string {
  const { request } = job;
  const options = job.repair_options.length > 0 ? ` with ${job.repair_options.join(", ")}` : "";
  const model = `${request.plugin} ${request.model}${request.repair === null ? "" : `, repair ${request.repair}${options}`}`;
  const name = `${jobName(job)} (${model}) on ${job.server_name}`;
  const history = "Run history in the main window has the job.";
  if (isJobActive(job.state)) {
    const state = job.state === "running" ? "running" : `queued${job.queue_reason ? ` (${job.queue_reason})` : ""}`;
    const at = new Date(job.read_at);
    const time = `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
    return job.followed && now - job.read_at < OLD_MS
      ? `${name}: ${state}, read at ${time}.`
      : `${name}: ${state} when last read at ${time}. It is not followed now: New experiment was closed or cannot reach the server. ${history}`;
  }
  switch (job.state) {
    case "completed":
      return `${name}: finished. Its run is ${job.plan_id}.`;
    case "failed":
      return job.exit_code === EXIT_SCORING_FAILED
        ? `${name}: the model finished, but scoring the run failed. ${job.followed ? "The job's page shows why." : history}`
        : `${name}: failed${job.exit_code === null ? "" : ` (exit code ${job.exit_code})`}. ${job.followed ? "The job's page shows its error output." : history}`;
    case "cancelled":
      return `${name}: cancelled.`;
    default:
      return `${name}: the scheduler does not say its state. ${job.followed ? "Look at the job's page." : history}`;
  }
}

export type RepairsOf = (model: ModelChoice) => readonly FaultRepair[];

/**
 * The model and repair the panel takes for a job. It can choose a repair only with its default
 * options; for any other, and for a model it does not list, it takes no model, and then runs
 * of any model and repair with the job's faults are its result.
 */
export function jobChoice(job: StudioJob, choices: readonly ModelChoice[], repairsOf: RepairsOf): Pick<PanelState, "model" | "repair"> {
  const { plugin, model: key, repair: name } = job.request;
  const model = choices.find((item) => !item.disabled && item.plugin === plugin && item.model.key === key) ?? null;
  if (model === null || name === null) return { model, repair: null };
  const repair = repairsOf(model).find((item) => item.name === name);
  const defaults = job.repair_options.every((option) => {
    const at = option.indexOf("=");
    return Number(repair?.options?.[option.slice(0, at)]) === Number(option.slice(at + 1));
  });
  return repair && defaults ? { model, repair } : { model: null, repair: null };
}

/**
 * How a job differs from what is on screen, in a sentence; "" when it does not. `loads` is what
 * the panel would take for the job (`jobChoice`), so every difference named here goes away
 * when its faults are loaded.
 */
export function jobDiffers(job: StudioJob, state: PanelState, loads: Pick<PanelState, "model" | "repair">): string {
  const { request } = job;
  const faulted = request.spec !== null;
  const parts: string[] = [];
  if (faulted && state.spec !== null && !sameSpec(request.spec, state.spec)) parts.push("faults");
  if (state.model && (request.plugin !== state.model.plugin || request.model !== state.model.model.key)) parts.push("model");
  const unlisted = faulted && state.model !== null && !parts.includes("model") && loads.model === null;
  if (faulted && state.model && !unlisted && request.repair !== (state.repair?.name ?? null)) parts.push("repair");
  const verb = parts.length > 1 || parts[0] === "faults" ? "differ" : "differs";
  return [
    parts.length > 0 ? `It is not for what is on screen: its ${parts.join(" and its ")} ${verb}.` : "",
    unlisted ? "This panel cannot choose its repair or the repair's options. With No model it shows runs with these faults and any repair." : "",
  ].filter(Boolean).join(" ");
}

/** The fields of coperceive's own fault text, as the user would have typed them; null when it is not one. */
export function draftFromSpec(spec: string): StudioDraft | null {
  const fault = faultOf(spec);
  if (!fault) return null;
  const typed = (source: Record<string, unknown>, keys: readonly string[]) =>
    new Map(keys.flatMap((key): [string, string][] => (typeof source[key] === "number" ? [[key, String(source[key])]] : [])));
  const keys = (fields: readonly { key: string }[]) => fields.map((field) => field.key);
  const blocks = Object.entries((fault.agents ?? {}) as Record<string, Record<string, unknown>>);
  const agents = blocks.map(([id, block]): [string, AgentDraft] => {
    const dropout = (block.sensor_dropout ?? {}) as Record<string, unknown>;
    const sensors = Object.entries((block.lidar_calibration ?? {}) as Record<string, Record<string, Record<string, unknown>>>);
    const calibration = sensors.map(([sensor, parts]): [string, Map<string, string>] => [
      sensor,
      new Map(
        (["offset", "drift_per_s"] as const).flatMap((part) =>
          [...typed(parts[part] ?? {}, AXES)].map(([axis, text]): [string, string] => [`${part}.${axis}`, text]),
        ),
      ),
    ]);
    const fields = typed(block, keys(AGENT_FIELDS));
    return [id, { ...EMPTY_AGENT, fields, drop: block.drop === true, dropout: typed(dropout, Object.keys(dropout)), calibration: new Map(calibration) }];
  });
  return { seed: String(fault.seed), all: typed(fault, keys(ALL_AGENT_FIELDS)), agents: new Map(agents) };
}

/**
 * The run as `coperceive model run` takes it, every value one shell word. The words in capitals
 * are the user's to replace: the page does not know their folders or checkpoint. "" when the
 * scene id cannot be named there (`--scene-ids` splits at a comma).
 */
export function runCommand(state: PanelState): string {
  if (state.spec === null || state.sceneId.includes(",")) return "";
  const words = [
    "model",
    "run",
    state.model?.plugin ?? "PLUGIN",
    `--model=${state.model?.model.key ?? "MODEL"}`,
    "--scenes=SCENES_FOLDER",
    `--scene-ids=${state.sceneId}`,
    "--out=RUNS_FOLDER",
    "--run-id=RUN_ID",
    "--option=checkpoint=CHECKPOINT_FILE",
    `--perturb=${state.spec}`,
    ...(state.repair ? [`--repair=${state.repair.name}`] : []),
    "--evaluate",
  ];
  return ["coperceive", ...words.map(shellWord)].join(" ");
}
