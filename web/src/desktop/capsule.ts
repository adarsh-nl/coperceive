// SPDX-License-Identifier: Apache-2.0
/**
 * A run's capsule (repro card version 2) or version 1 card, in plain language.
 *
 * This only reads a document that `coperceive repro export` wrote; it never builds or
 * changes one, so the capsule the user saves is the exporter's text byte for byte.
 */
import { REPRO_UNKNOWN_PHRASES, reproPreviewLines } from "./runPlan";

export interface CapsuleSection {
  title: string;
  lines: string[];
}

export interface CapsuleSummary {
  /** 2 for a capsule, 1 for a version 1 card. */
  version: 1 | 2;
  sections: CapsuleSection[];
  /** Whether the document can make its job again, in one sentence. */
  rerun: string;
  /** Every field the document lists as unknown, in plain language. */
  unknown: string[];
}

type Doc = Record<string, unknown>;

function object(value: unknown): Doc | null {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? (value as Doc) : null;
}

function text(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function count(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : null;
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

/** The first 12 hex digits: enough to compare two capsules by eye. */
function short(hash: string): string {
  return hash.slice(0, 12);
}

function bytes(size: number): string {
  if (size >= 1024 ** 3) return `${(size / 1024 ** 3).toFixed(1)} GiB`;
  if (size >= 1024 ** 2) return `${(size / 1024 ** 2).toFixed(1)} MiB`;
  if (size >= 1024) return `${(size / 1024).toFixed(1)} KiB`;
  return plural(size, "byte");
}

/** Fields only a capsule lists; the version 1 fields share `REPRO_UNKNOWN_PHRASES`. */
const CAPSULE_UNKNOWN_PHRASES: Readonly<Record<string, string>> = {
  job: "The job the run was submitted with was not recorded.",
  "experiment.dataset.adapter": "Which dataset adapter read the scenes is not recorded by a run.",
  "experiment.config.base_sha256": "The hash of the model's base config is not recorded.",
  "experiment.seeds.model": "The model's random seed is not recorded.",
  "experiment.model.plugin_version": "The plugin version was not recorded.",
  "experiment.split.listing_sha256":
    "The list of scene files the job staged was not recorded, so the scenes are known by name only.",
  "run.code.coperceive_commit": "The coperceive commit the job ran with is not recorded.",
  "run.code.coperceive_changed":
    "Whether the coperceive code of the run had changes that are not in its commit is not recorded.",
  "run.started_utc": "When the run started was not recorded.",
  "run.ended_utc": "When the run ended was not recorded.",
  "run.hardware.gpu": "The GPU the run used was not recorded.",
  "run.eval_noise": "The evaluation noise setting was not recorded.",
  "run.trained_with_noise": "Whether the model was trained with noise was not recorded.",
  "checkpoint.md5": "The checkpoint's md5 was not recorded.",
};

function unknownLines(card: Doc): string[] {
  const lines: string[] = [];
  for (const field of Array.isArray(card.unknown) ? card.unknown : []) {
    if (typeof field !== "string") continue;
    const phrase =
      CAPSULE_UNKNOWN_PHRASES[field] ?? REPRO_UNKNOWN_PHRASES[field] ?? `${field} was not recorded.`;
    if (!lines.includes(phrase)) lines.push(phrase);
  }
  return lines;
}

/** Which task of a job array the run was: from the job block, or without one from the run. */
function arrayTaskLine(array: Doc | null, taskId: number | null): string | null {
  if (!array) return taskId !== null ? `It was task ${taskId} of a job array, counted from 0.` : null;
  const job = text(array.job_id);
  const kind = array.kind === "grid" ? "grid" : "sweep";
  return (
    `It was task ${count(array.task_index) ?? "unknown"} of the ${plural(count(array.tasks) ?? 0, "task")}, counted from 0, ` +
    `of the job array${job ? ` ${job}` : ""} of the ${kind} ${text(array.run_id) ?? "without an id"}.`
  );
}

/** The repair the faulted poses went through, from the job block; null for a run without one. */
function repairLine(repair: Doc | null): string | null {
  const name = text(repair?.name);
  if (!repair || !name) return null;
  const options = (Array.isArray(repair.options) ? repair.options : [])
    .map((item) => object(item))
    .map((row) => `${text(row?.name) ?? "an option"}=${text(row?.value) ?? ""}`)
    .join(", ");
  const version = text(repair.version);
  return (
    `The faulted poses went through the repair ${name}${version ? `, version ${version},` : ""} before the model` +
    `${options ? `, with ${options}` : ""}.`
  );
}

function whatRan(card: Doc, experiment: Doc, run: Doc): string[] {
  const model = object(experiment.model);
  const key = text(model?.key);
  const plugin = text(model?.plugin);
  const version = text(model?.plugin_version);
  const lines = [
    key && plugin
      ? `Model ${key} of the ${plugin} plugin${version ? `, version ${version}` : ""}.`
      : "The model was not recorded.",
  ];
  const checkpoint = object(experiment.checkpoint);
  const name = text(checkpoint?.file_name);
  const size = count(checkpoint?.size_bytes);
  lines.push(
    name
      ? `Checkpoint ${name}${size !== null ? `, ${bytes(size)}` : ""}.`
      : "The checkpoint file name was not recorded.",
  );
  const fault = object(experiment.fault);
  const seed = count(object(experiment.seeds)?.fault);
  lines.push(fault ? `With injected faults${seed !== null ? `, seed ${seed}` : ""}.` : "No faults were injected.");
  const repair = repairLine(object(object(card.job)?.repair));
  if (repair) lines.push(repair);
  const counts = object(run.counts);
  const scenes = count(counts?.scenes);
  const frames = count(counts?.frames_run);
  const status = text(run.status) ?? "of unknown status";
  const parts = [scenes !== null ? plural(scenes, "scene") : null, frames !== null ? `${plural(frames, "frame")} run` : null];
  const done = parts.filter(Boolean).join(", ");
  lines.push(`The run is ${status}${done ? `: ${done}` : ""}.`);
  const scheduler = object(run.scheduler);
  const jobId = text(scheduler?.job_id);
  const gpu = text(object(run.hardware)?.gpu);
  lines.push(
    jobId
      ? `Slurm job ${jobId}${gpu ? ` on ${gpu}` : ""}.`
      : `Run without a scheduler job id${gpu ? `, on ${gpu}` : ""}.`,
  );
  const task = arrayTaskLine(object(object(card.job)?.array), count(scheduler?.array_task_id));
  if (task) lines.push(task);
  return lines;
}

function onWhatData(card: Doc, experiment: Doc): string[] {
  const dataset = object(experiment.dataset) ?? object(card.dataset);
  const id = text(dataset?.id);
  const version = text(dataset?.version);
  const split = object(experiment.split);
  const name = text(split?.name);
  const scenes = count(split?.scene_count);
  const evaluation = object(experiment.eval);
  const preset = text(object(evaluation?.preset)?.id);
  const protocol = text(evaluation?.protocol);
  return [
    id ? `Dataset ${id}${version ? ` ${version}` : ""}.` : "The dataset name was not recorded.",
    name
      ? `Split ${name}${scenes !== null ? `, ${plural(scenes, "scene")}` : ""}.`
      : scenes !== null
        ? `The split name was not recorded; ${plural(scenes, "scene")} are listed.`
        : "The split was not recorded.",
    preset
      ? `Scored with the evaluation preset ${preset}.`
      : protocol
        ? `Scored with the ${protocol} protocol and no named preset.`
        : "How the run was scored was not recorded.",
  ];
}

function whichCode(card: Doc, experiment: Doc, run: Doc, job: Doc | null): string[] {
  const exporter = object(card.coperceive);
  const version = text(exporter?.version);
  const commit = text(exporter?.git_commit);
  const lines = [
    version
      ? `Written by coperceive ${version}${commit ? ` at commit ${short(commit)}` : ""}.`
      : "The coperceive version that wrote it was not recorded.",
  ];
  const ran = object(run.code);
  const core = text(ran?.coperceive_commit);
  if (core) {
    const changed = ran?.coperceive_changed === true ? ", with changes that are not in that commit" : "";
    lines.push(`The run used coperceive at commit ${short(core)}${changed}.`);
  }
  const plugin = text(ran?.plugin_commit);
  lines.push(plugin ? `The plugin reported commit ${short(plugin)}.` : "The plugin did not report a commit.");
  const code = object(object(experiment.model)?.code);
  const owner = text(code?.owner);
  const name = text(code?.name);
  const at = text(code?.commit);
  if (owner && name && at) lines.push(`Model code ${owner}/${name} on ${text(code?.forge) ?? "a forge"}, commit ${short(at)}.`);
  const renderer = object(job?.renderer);
  if (renderer) {
    const rendered = text(renderer.coperceive_commit);
    const at = rendered ? ` at commit ${short(rendered)}` : "";
    if (renderer.name !== "app") lines.push(`The job script was written by the command line${at}.`);
    else {
      // For the app the commit is the cluster's checkout; the app's own version is not recorded.
      lines.push(
        "The job script was written by the desktop app.",
        at
          ? `The cluster's coperceive was${at} when the run was planned.`
          : "The commit of the cluster's coperceive was not recorded.",
      );
    }
  }
  return lines;
}

function fingerprints(card: Doc, experiment: Doc, run: Doc, job: Doc | null): string[] {
  const lines: string[] = [];
  const checkpoint = text(object(experiment.checkpoint)?.sha256);
  if (checkpoint) lines.push(`Checkpoint sha256 ${short(checkpoint)}.`);
  const boxes = object(run.outputs)?.boxes;
  const files = Array.isArray(boxes) ? boxes.length : 0;
  lines.push(
    files > 0
      ? `${plural(files, "box file")} fingerprinted, one for each scene with detections.`
      : "No box files were fingerprinted.",
  );
  const listing = text(object(experiment.split)?.listing_sha256);
  if (listing) lines.push(`Staged scene files sha256 ${short(listing)}.`);
  const script = text(job?.script_sha256);
  if (script) lines.push(`Job script sha256 ${short(script)}.`);
  const arrayScript = text(object(job?.array)?.script_sha256);
  if (arrayScript) lines.push(`Job array script sha256 ${short(arrayScript)}.`);
  const predictions = text(card.predictions_sha256);
  if (predictions) lines.push(`Predictions file sha256 ${short(predictions)}.`);
  return lines;
}

function results(card: Doc): string[] {
  const summary = object(object(card.results)?.summary);
  if (!summary) {
    return card.metrics
      ? ["Scores are the ones coperceive computed for each scene."]
      : ["coperceive has not scored this run, so the capsule has no score."];
  }
  const scored = count(summary.scenes_evaluated);
  const rows = Array.isArray(summary.rows) ? summary.rows.map(object) : [];
  const pooled = rows.find((row) => row !== null && row.agent_id === null && row.source === null) ?? null;
  const lines = [
    `${scored !== null ? plural(scored, "scene") : "Scenes"} scored by coperceive (${text(summary.run_status) ?? "status unknown"}).`,
  ];
  const scores = Array.isArray(pooled?.scores) ? pooled.scores.map(object) : [];
  const what = summary.criterion === "centre" ? "centre distance" : "BEV IoU";
  const ap = scores
    .filter((score): score is Doc => score !== null && typeof score.threshold === "number")
    .map((score) => {
      const value = typeof score.map_all === "number" ? score.map_all.toFixed(3) : "no value";
      return `${value} at ${what} ${String(score.threshold)}`;
    });
  lines.push(ap.length > 0 ? `Mean AP over all classes and outputs: ${ap.join(", ")}.` : "The pooled scores have no AP value.");
  return lines;
}

/** The plain-language summary of a capsule (version 2) or a version 1 card. */
export function capsuleSummary(card: Doc): CapsuleSummary {
  if (card.schema_version !== 2) {
    const lines = reproPreviewLines(card);
    return {
      version: 1,
      sections: [{ title: "Recorded", lines: lines.included }],
      rerun: "A version 1 card describes the run; it holds no job to run again.",
      unknown: lines.missing,
    };
  }
  const experiment = object(card.experiment) ?? {};
  const run = object(card.run) ?? {};
  const job = object(card.job);
  return {
    version: 2,
    sections: [
      { title: "What ran", lines: whatRan(card, experiment, run) },
      { title: "On what data", lines: onWhatData(card, experiment) },
      { title: "Which code", lines: whichCode(card, experiment, run, job) },
      { title: "Fingerprints", lines: fingerprints(card, experiment, run, job) },
      { title: "Results", lines: results(card) },
    ],
    rerun: object(job?.array)
      ? "It records the job of this one run, so it can be run again as a single job. The array's script is not written again, and its other tasks are not run."
      : job
      ? "It records the planned job, so the same job script can be written again from it."
      : "It records no job, so it describes the run but cannot run it again (a run an earlier version of the desktop app submitted has no job spec).",
    unknown: unknownLines(card),
  };
}

/** The file name Save offers: `capsule-<id>.json`, or for a version 1 card the name it always had. */
export function capsuleFileName(card: Doc, planId: string): string {
  const id = typeof card.id === "string" ? card.id : planId;
  return card.schema_version === 2 ? `capsule-${id}.json` : `repro-${id}.json`;
}
