// SPDX-License-Identifier: Apache-2.0
/**
 * The experiment builder's chooser chain as an experiment (v0.2,
 * docs/design/v02-a3-experiment-builder.md, part a3e2): what the screen's choices become
 * before the app maps them onto a run plan.
 *
 * The screen does not plan a job itself. Its choices become the `experiment` block of a
 * capsule (repro card version 2) with its bindings, and the desktop shell's
 * `experiment_plan_request` maps that onto the plan request New evaluation sends, the
 * mapping the plan parity cases hold equal to `coperceive experiment plan`. A fault spec is
 * taken only as the text coperceive wrote for it (a capsule's `job.perturbation`): this
 * module reads that text to fill the experiment's `fault` object and shows what it says, and
 * passes the text on unchanged. It never writes a fault spec text.
 */
import { diffLines, readOverrides, type OverrideRow } from "./overridesText.ts";
import type { ZooModelChoice } from "./experimentChoices.ts";
import { experimentCode, runCodeFacts } from "./runCode.ts";
import {
  pluginPythonProblem,
  type CodeChoice,
  type CodeFacts,
  type EvalPresetChoice,
  type RepairChoice,
  type RunPlanRequest,
} from "./runPlan.ts";
import { faultSpecSummary } from "../viewer/perturbationSummary.ts";

/** The input of the desktop shell's `experiment_plan_request` (`ExperimentInput` in Rust). */
export interface ExperimentInput {
  experiment: Record<string, unknown>;
  /** The fault spec text coperceive wrote; null without a fault spec. */
  perturbation: string | null;
  /** Paths on the cluster by the job spec's names (`scenes`, `raw`, `option-checkpoint`, ...). */
  bindings: Record<string, string>;
  /** Model options that name no path, as `K=V`. */
  options: string[];
  /** The run's own GPU request and node features; null keeps the plan's and the model's. */
  gres: string | null;
  constraint: string | null;
  /** The run's `config_overrides` text (overridesText.ts); null without overrides. */
  config_overrides: string | null;
  /** The run's repair method, beside the experiment (its format has no field for one). */
  repair: RepairChoice | null;
  /** The registered codebase `experiment.model.code` names; absent for the plugin's own. */
  code?: CodeChoice;
}

/** A check of config overrides that passed: the cluster's answer, as printed. */
export interface OverridesCheck {
  answer: string;
  base_sha256: string | null;
}

/** What the mapping answers: the plan request, the run's own resources and its notes. */
export interface ExperimentPlan {
  request: RunPlanRequest;
  gres: string | null;
  constraint: string | null;
  /** One line for each fact of the experiment the app does not check. */
  notes: string[];
  /** The check the plan's config overrides passed; null when it needed none. */
  overrides_check?: OverridesCheck | null;
}

/** Everything the chooser chain has chosen. */
export interface BuilderChoices {
  adapter: string;
  split: string | null;
  /** The prepared scenes' folder on the cluster and the selected scenes, in index order. */
  sceneFolder: string;
  sceneIds: string[];
  /** The dataset's raw root, bound only for a model that reads raw files. */
  rawRoot: string;
  model: ZooModelChoice;
  checkpoint: string;
  trustCheckpointPickle: boolean;
  pluginPython: string;
  /** The registered codebase the run imports; left out or null for the plugin's own. */
  code?: CodeChoice | null;
  /** The evaluation preset; the run is scored under the default AP protocol either way. */
  preset: EvalPresetChoice | null;
  /** The fault spec text as coperceive wrote it, as pasted; null for no faults. */
  faultText: string | null;
  /** The repair fields as typed; left out, null or all empty for no repair. */
  repair?: RepairFields | null;
  gres: string;
  constraint: string;
  /** The config overrides as typed. */
  overrides: readonly OverrideRow[];
  /** The sha256 of the config an opened experiment file's overrides were written for. */
  baseSha256?: string | null;
}

/** The model option that carries config overrides. */
export const OVERRIDES_OPTION = "config_overrides";

/** The model option that lets an old torch load a checkpoint's pickled objects. */
export const TRUST_PICKLE_OPTION = "trust_checkpoint_pickle";

/** A version 1 fault spec's keys in the order coperceive writes them; `seed` is always last. */
const FAULT_V1_KEYS = [
  "latency_frames",
  "latency_ms",
  "packet_loss",
  "pose_noise_xy",
  "pose_noise_yaw",
  "max_agents",
  "agent_dropout",
  "seed",
] as const;

/** A fault spec text read back: the experiment's `fault` object and its seed. */
export interface ReadFault {
  fault: Record<string, unknown>;
  seed: number;
  /** The agent ids a version 2 spec names; empty for version 1. */
  agents: string[];
}

const NOT_COPERCEIVES_TEXT =
  "This is not a fault spec text coperceive wrote. Copy the job.perturbation value of the " +
  "capsule of a run with the faults you want, exactly as it is.";

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Reads a fault spec text coperceive wrote: version 2 JSON (`{"agents":...}`) or the
 * version 1 `key=value` pairs. Only reads it; the desktop shell then checks that the text is
 * exactly coperceive's canonical one and refuses anything else.
 */
export function readFaultText(text: string): ReadFault | { error: string } {
  const value = text.trim();
  if (value.startsWith("{")) {
    let parsed: unknown;
    try {
      parsed = JSON.parse(value);
    } catch {
      return { error: NOT_COPERCEIVES_TEXT };
    }
    if (
      !isObject(parsed) ||
      parsed.format !== "coperceive-fault-spec" ||
      parsed.format_version !== 2 ||
      !isObject(parsed.agents) ||
      !Number.isInteger(parsed.seed)
    ) {
      return { error: NOT_COPERCEIVES_TEXT };
    }
    return { fault: parsed, seed: parsed.seed as number, agents: Object.keys(parsed.agents) };
  }
  const fault: Record<string, number> = {};
  for (const pair of value.split(",")) {
    const [key, number, extra] = pair.split("=");
    const known = (FAULT_V1_KEYS as readonly string[]).includes(key);
    if (!known || extra !== undefined || !/^[-+0-9.e]+$/.test(number ?? "") || !Number.isFinite(Number(number))) {
      return { error: NOT_COPERCEIVES_TEXT };
    }
    fault[key] = Number(number);
  }
  if (!Number.isInteger(fault.seed)) {
    return { error: `${NOT_COPERCEIVES_TEXT} (coperceive always writes the seed, last.)` };
  }
  return { fault, seed: fault.seed, agents: [] };
}

/**
 * One plain-English line for a fault spec that was read. A version 2 spec reads as the
 * viewer states a run's faults (`perturbationSummary`): each agent and what it injects.
 */
export function faultSummary(read: ReadFault): string {
  if (read.agents.length > 0) {
    const count = read.agents.length === 1 ? "one agent" : `${read.agents.length} agents`;
    return `Faults for ${count}: ${faultSpecSummary(read.fault)}.`;
  }
  const pairs = Object.entries(read.fault)
    .filter(([key]) => key !== "seed")
    .map(([key, number]) => `${key} ${number}`);
  return pairs.length > 0
    ? `Faults for every agent except the ego: ${pairs.join(", ")}; seed ${read.seed}.`
    : `No fault is set; seed ${read.seed}.`;
}

/**
 * What a fault spec that names agents asks of a job with several scenes, or null. Agent ids
 * belong to a scene, and `coperceive model run` checks the spec against every selected scene
 * before it writes or starts anything.
 */
export function agentScenesNote(faultText: string | null, sceneCount: number): string | null {
  const read = faultText === null ? null : readFaultText(faultText);
  if (!read || "error" in read || read.agents.length === 0 || sceneCount < 2) return null;
  return (
    `The faults name agents of one scene (${read.agents.join(", ")}). If a ticked scene lacks one of them, or it ` +
    "is that scene's ego, coperceive refuses the whole job before the model starts. Keep only the scenes that have them."
  );
}

/** The repair fields as typed: the method's name, and one row per option. */
export interface RepairFields {
  name: string;
  options: { name: string; value: string }[];
}

/** The method coperceive ships (`model run --repair`); a parity case holds the name to it. */
export const BUILTIN_REPAIR = "bev-grid-search";

/**
 * The repair the fields ask for: null when they are all empty, or what is wrong with them.
 * Names are trimmed; a value is passed exactly as typed, and may be empty. A row with
 * neither is not an option. The desktop shell checks the same rules again and adds the ones
 * that need the plan.
 */
export function readRepair(fields: RepairFields | null | undefined): RepairChoice | { error: string } | null {
  const name = fields?.name.trim() ?? "";
  const rows = (fields?.options ?? [])
    .map((row) => ({ name: row.name.trim(), value: row.value }))
    .filter((row) => row.name !== "" || row.value !== "");
  if (name === "") {
    return rows.length === 0
      ? null
      : { error: "Enter the repair method the options are for, or remove the options to run without a repair." };
  }
  for (const [at, row] of rows.entries()) {
    if (row.name === "") return { error: `Name the repair option with the value ${row.value}, or remove it.` };
    if (row.name.includes("=")) {
      return { error: `The repair option name ${row.name} has a "=": put the name and the value in their own fields.` };
    }
    if (rows.findIndex((other) => other.name === row.name) !== at) {
      return { error: `The repair option ${row.name} is given twice; give each option once.` };
    }
  }
  return { name, options: rows.map((row) => `${row.name}=${row.value}`) };
}

/** One plain-English line for a repair: the method and its options. */
export function repairSummary(repair: RepairChoice): string {
  const options = repair.options.length > 0 ? `with ${repair.options.join(", ")}` : "with its default options";
  return `${repair.name} corrects the faulted poses before the model sees them, ${options}`;
}

/** Whether the chosen model takes this `--option` (its manifest declares it). */
export function modelTakes(model: ZooModelChoice | null, option: string): boolean {
  return Boolean(model?.pipeline.builtin?.models[model.key]?.options.includes(option));
}

/** Whether the chosen model reads raw files (`inputs.raw`); an older listing says nothing: yes. */
export function modelReadsRaw(model: ZooModelChoice): boolean {
  return model.pipeline.builtin?.models[model.key]?.raw_inputs !== false;
}

function baseName(path: string): string | null {
  const name = path.trim().replace(/\/+$/, "").split("/").pop() ?? "";
  return name === "" ? null : name;
}

/**
 * The chooser chain's choices as the input of `experiment_plan_request`, or what is still
 * missing. The experiment names no paths (bindings carry them), states no hash the app
 * cannot know (they are null, and coperceive's capsule export records them for the run; the
 * one it can carry is an opened experiment file's `config.base_sha256`),
 * selects the chosen scenes and is always scored under the default AP protocol. With a
 * preset it names that protocol, as an exported capsule does; without one it names none,
 * which means the default. These are the two shapes of the plan parity cases
 * `experiment_preset_own_request` and `experiment_fault_v2`.
 */
export function experimentInput(choices: BuilderChoices): ExperimentInput | { error: string } {
  if (choices.sceneIds.length === 0) {
    return { error: "Choose at least one prepared scene for the experiment." };
  }
  const takesCheckpoint = modelTakes(choices.model, "checkpoint");
  const checkpoint = choices.checkpoint.trim();
  if (takesCheckpoint && checkpoint === "") {
    return { error: "Enter the checkpoint file on the cluster: this model loads its weights from it." };
  }
  if (takesCheckpoint && !checkpoint.startsWith("/") && !checkpoint.startsWith("~/")) {
    return { error: `Give the checkpoint as a full path on the cluster (got ${checkpoint}).` };
  }
  const interpreterProblem = pluginPythonProblem(choices.pluginPython.trim());
  if (interpreterProblem) return { error: interpreterProblem };
  // Faults ticked but no text: refused, never planned as a run without faults.
  if (choices.faultText?.trim() === "") {
    return { error: "Paste the fault spec text, or untick Inject the faults of a recorded fault spec." };
  }
  const fault = choices.faultText === null ? null : readFaultText(choices.faultText);
  if (fault && "error" in fault) return fault;
  const repair = readRepair(choices.repair);
  if (repair && "error" in repair) return repair;
  if (repair && !fault) return { error: "A repair corrects faulted poses: add a fault spec, or remove the repair." };
  const overrides = readOverrides(choices.overrides);
  if (overrides.text === null) {
    const at = overrides.problems.findIndex((problem) => problem !== null);
    const problem = at < 0 ? overrides.problem : `Override ${at + 1}: ${overrides.problems[at]?.text}`;
    return { error: `Correct the config overrides first. ${problem}` };
  }
  const bindings: Record<string, string> = { scenes: choices.sceneFolder };
  if (modelReadsRaw(choices.model)) bindings.raw = choices.rawRoot;
  if (takesCheckpoint) bindings["option-checkpoint"] = checkpoint;
  if (choices.pluginPython.trim() !== "") bindings.plugin_python = choices.pluginPython.trim();
  const options =
    choices.trustCheckpointPickle && modelTakes(choices.model, TRUST_PICKLE_OPTION)
      ? [`${TRUST_PICKLE_OPTION}=true`]
      : [];
  const experiment = {
    // Every key of the experiment format's dataset block, null when the screen does not know it.
    dataset: { id: null, version: null, manifest_sha256: null, adapter: choices.adapter },
    split: {
      name: choices.split,
      scene_count: choices.sceneIds.length,
      scene_ids: [...choices.sceneIds],
      scene_ids_sha256: null,
      listing_sha256: null,
    },
    model: {
      plugin: choices.model.plugin,
      key: choices.model.key,
      plugin_version: null,
      manifest_sha256: null,
      code: choices.code ? experimentCode(choices.code) : null,
    },
    checkpoint: { file_name: takesCheckpoint ? baseName(checkpoint) : null, sha256: null, md5: null, size_bytes: null },
    // The text carries the numbers as typed; this copy says the same values.
    config: { base_sha256: choices.baseSha256 ?? null, overrides: JSON.parse(overrides.text || "[]") as unknown },
    eval: {
      preset: choices.preset ? { id: choices.preset.id, sha256: choices.preset.sha256 } : null,
      protocol: choices.preset ? "default" : null,
      config_sha256: null,
    },
    fault: fault ? fault.fault : null,
    seeds: { fault: fault ? fault.seed : null, model: null },
  };
  return {
    experiment,
    perturbation: fault ? (choices.faultText ?? "").trim() : null,
    bindings,
    options,
    gres: choices.gres.trim() === "" ? null : choices.gres.trim(),
    constraint: choices.constraint.trim() === "" ? null : choices.constraint.trim(),
    config_overrides: overrides.text || null,
    repair,
    ...(choices.code ? { code: choices.code } : {}),
  };
}

/** The choices the config overrides step is about; no model may be chosen yet. */
type OverrideChoices = Pick<BuilderChoices, "overrides" | "baseSha256"> & { model: ZooModelChoice | null };

/** Whether the plan needs a passed check first, as `coperceive experiment plan` checks. */
export function needsOverridesCheck(choices: OverrideChoices): boolean {
  return (choices.overrides.length > 0 || Boolean(choices.baseSha256)) && modelTakes(choices.model, OVERRIDES_OPTION);
}

/** The config overrides in a few words, with how their check stands when there is one to make. */
export function overridesSummary(
  choices: OverrideChoices,
  check: "checked" | "not checked" | "another config",
): string {
  const { length } = choices.overrides;
  if (length === 0 && !needsOverridesCheck(choices)) return "None";
  return `${length === 0 ? "None, for a named config" : length} (${check})`;
}

/**
 * What a check on a server stands for: any change of it makes the check stale. The desktop
 * shell holds the plan to the check itself; this only says what the page shows. The sha256 of
 * an opened file is no part of it: the same command answers for any, and the hash it answers
 * with is compared for every plan ({@link otherConfig}).
 */
export function overridesCheckKey(profileId: string, manifest: string, input: ExperimentInput): string {
  const { "option-checkpoint": checkpoint, plugin_python: python } = input.bindings;
  const { model } = input.experiment;
  // The registered code with its build and interpreter, which `model` does not say.
  const code = input.code ?? null;
  return JSON.stringify([profileId, manifest, model, code, checkpoint, python, input.options, input.config_overrides]);
}

/** Whether a passed check found another config than the one an opened file's overrides are for. */
export function otherConfig(baseSha256: string | null, check: Pick<OverridesCheck, "base_sha256">): boolean {
  return baseSha256 !== null && check.base_sha256 !== baseSha256;
}

/**
 * The facts the confirmation shows beside the job script: what the experiment runs, the
 * checkpoint (whose size and hashes the experiment does not state, so no note names them)
 * and the trust setting it is loaded with, its faults and their repair, the config overrides
 * as the check the plan passed states them, and every note of the mapping. For a run of a
 * registered codebase, `code` (read with the script) gives the code and the trust settings.
 * `jobSpec` is the script's job spec: a run with a repair gets no capsule without one, so
 * nothing is said of its capsule then; the line beside the script says why there is none.
 */
export function confirmationFacts(
  choices: BuilderChoices,
  notes: readonly string[],
  check: OverridesCheck | null = null,
  code: CodeFacts | null = null,
  jobSpec: string | null = null,
): string[] {
  const checkpoint = modelTakes(choices.model, "checkpoint") ? baseName(choices.checkpoint) : null;
  const repair = readRepair(choices.repair);
  const recorded = repair && !jobSpec ? "" : "; the run's capsule records them";
  const facts = [
    `Model: ${choices.model.zoo.title} (${choices.model.plugin} ${choices.model.key}).`,
    ...(checkpoint
      ? [`Checkpoint: ${checkpoint}. Its size and hashes are not checked before the run${recorded}.`]
      : []),
    `Scenes: ${choices.sceneIds.length} prepared scene${choices.sceneIds.length === 1 ? "" : "s"} of ${choices.adapter}${choices.split ? ` ${choices.split}` : ""}.`,
    `Evaluation preset: ${choices.preset ? choices.preset.id : "none (scored under the AP protocol alone)"}; default AP protocol.`,
  ];
  if (code) {
    facts.push(...runCodeFacts(code));
  } else if (modelTakes(choices.model, TRUST_PICKLE_OPTION)) {
    facts.push(
      choices.trustCheckpointPickle
        ? `The checkpoint is loaded with ${TRUST_PICKLE_OPTION}=true: its pickled objects run as code. Only for a checkpoint you trust.`
        : `The checkpoint is loaded without ${TRUST_PICKLE_OPTION}: pickled objects are refused.`,
    );
  }
  if (choices.faultText !== null) {
    const read = readFaultText(choices.faultText);
    facts.push("error" in read ? read.error : faultSummary(read));
    const scenes = agentScenesNote(choices.faultText, choices.sceneIds.length);
    if (scenes) facts.push(scenes);
  } else {
    facts.push("No faults are injected.");
  }
  if (repair) {
    facts.push(
      "error" in repair ? repair.error : `Repair: ${repairSummary(repair)}.`,
      "The time estimate does not include the repair: give a longer walltime if the method is slow.",
    );
  }
  if (check) facts.push(...diffLines(check.answer).map((line) => line.trim()));
  if (check && choices.baseSha256) {
    facts.push("That config has the sha256 the opened experiment file names: its overrides were written for it.");
  }
  return [...facts, ...notes.map((note) => `Note: ${note}.`)];
}
