// SPDX-License-Identifier: Apache-2.0
/**
 * A training as one Slurm job, from the app: what the form holds, the experiment it stands
 * for, and the submitted trainings kept on this computer. `Training.tsx` draws them.
 *
 * An experiment is kept as text, so its numbers reach coperceive as they were typed
 * (JavaScript would write 2.0 as 2).
 */
import { isTauriEnvironment } from "./clusterDatasets";
import type { TrainingCurve } from "./curvePlot";
import { TRUST_PICKLE_OPTION } from "./experimentBuilder";
import { jobWatchLabel, type JobWatchStatus } from "./runPlan";

export interface TrainingRequest {
  run_id: string;
  manifest: string;
  /** The experiment as JSON text. */
  experiment: string;
  config: string;
  train_root: string;
  validate_root: string;
  resume_from: string;
  options: string[];
  plugin_python: string;
  time_limit: string;
  stage_data: boolean;
  gres: string;
  constraint: string;
}

export interface TrainingPlan {
  out: string;
  job_name: string;
  script: string;
  script_sha256: string;
  /** What was printed before the script: the experiment's id, notes, the values' sources. */
  lines: string[];
}

export interface TrainingCheckpoint {
  epoch: number;
  name: string;
  size_bytes: number;
  modified_utc: string;
  validation: number | null;
}

export interface CheckpointListing {
  metric: string;
  better: string;
  checkpoints: TrainingCheckpoint[];
  best: string | null;
  reason: string;
}

/** What the form holds, as typed: the experiment is a file's text or the choices that make it. */
export interface TrainingForm extends Omit<TrainingRequest, "run_id" | "experiment" | "options"> {
  file: { name: string; text: string } | null;
  plugin: string;
  model: string;
  epochs: string;
  seed: string;
  changes: string;
  options: string;
}

export const typedLines = (text: string): string[] => text.split("\n").map((line) => line.trim()).filter(Boolean);

/** A run id of its own for each start and each resume, later than `last`. */
export function newTrainingRunId(last = "", now: number = Date.now()): string {
  const before = Number(/^train-([0-9]+)$/.exec(last)?.[1] ?? 0);
  return `train-${Math.max(Math.floor(now / 1000), before + 1)}`;
}

type Block = Record<string, unknown>;
const block = (value: unknown): Block =>
  typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Block) : {};

/** The training an experiment file (or a capsule) describes, in words, or what is wrong. */
export function readExperiment(text: string): { plugin: string; resume: boolean; words: string } | { error: string } {
  let document: Block;
  try {
    document = block(JSON.parse(text));
  } catch {
    return { error: "The file is not JSON. Choose an experiment file (JSON) or a capsule." };
  }
  const experiment = document.schema === "coperceive-repro-card" ? block(document.experiment) : document;
  const { plugin, key } = block(experiment.model);
  const train = block(experiment.train);
  if (typeof plugin !== "string" || typeof key !== "string" || typeof train.resume !== "boolean") {
    return { error: "The file holds no experiment with a model and a train block. Choose an experiment that trains." };
  }
  const { overrides } = block(experiment.config);
  const changes = Array.isArray(overrides) ? overrides.length : 0;
  const words = `${plugin} ${key}, epochs ${train.epochs ?? "from the config"}, seed ${train.seed ?? "none"}, config changes ${changes}`;
  return { plugin, resume: train.resume, words };
}

/** `section.key=value` as one config override in JSON, the number as typed; null: not one. */
export function changeText(line: string): string | null {
  const found = /^([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+)\s*=\s*(\S+)$/.exec(line);
  if (!found || !/^(true|false|-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][-+]?[0-9]+)?)$/.test(found[2])) return null;
  return `{"path":${JSON.stringify(found[1].split("."))},"value":${found[2]}}`;
}

/** The experiment the form stands for: every block of the format, null where it says nothing. */
export function experimentText(form: TrainingForm): string {
  if (form.file) return form.file.text;
  const nulls = (...names: string[]) => Object.fromEntries(names.map((name) => [name, null]));
  const parts: [string, string][] = [
    ["dataset", JSON.stringify(nulls("id", "version", "manifest_sha256", "adapter"))],
    ["split", JSON.stringify(nulls("name", "scene_count", "scene_ids", "scene_ids_sha256", "listing_sha256"))],
    ["model", JSON.stringify({ plugin: form.plugin, plugin_version: null, key: form.model, ...nulls("manifest_sha256", "code") })],
    ["checkpoint", JSON.stringify(nulls("file_name", "sha256", "md5", "size_bytes"))],
    ["config", `{"base_sha256":null,"overrides":[${typedLines(form.changes).map((line) => changeText(line)).join(",")}]}`],
    ["eval", JSON.stringify(nulls("preset", "protocol", "config_sha256"))],
    ["fault", "null"],
    ["seeds", JSON.stringify(nulls("fault", "model"))],
    ["train", `{"epochs":${form.epochs.trim() || "null"},"seed":${form.seed.trim() || "null"},"resume":false}`],
  ];
  return `{${parts.map(([name, text]) => `"${name}":${text}`).join(",")}}`;
}

export function requestFromForm(form: TrainingForm, runId: string): TrainingRequest {
  const { file: _file, plugin: _plugin, model: _model, epochs: _epochs, seed: _seed, changes: _changes, ...fields } = form;
  const trimmed = Object.entries(fields).map(([name, value]) => [name, typeof value === "string" ? value.trim() : value]);
  const request = Object.fromEntries(trimmed) as Omit<TrainingRequest, "run_id" | "experiment" | "options">;
  return { ...request, run_id: runId, experiment: experimentText(form), options: typedLines(form.options) };
}

/**
 * What the form still needs before the command can be shown. The app's renderer and the
 * cluster's coperceive check every value again; this keeps an unfinished form from asking.
 */
export function formProblems(form: TrainingForm): string[] {
  const problems: string[] = [];
  const read = form.file ? readExperiment(form.file.text) : null;
  if (read && "error" in read) return [read.error];
  if (!form.manifest) {
    problems.push(
      read
        ? `Read the cluster's models: the experiment trains plugin ${read.plugin}, which must be on its list.`
        : "Choose a plugin from the cluster's list.",
    );
  } else if (!read && !form.model) problems.push("Choose a model.");
  if (read?.resume && !form.resume_from.trim()) problems.push("Give the checkpoint this experiment continues from.");
  if (!read) {
    if (!/^([1-9][0-9]{0,8})?$/.test(form.epochs.trim())) problems.push("Epochs are a whole number of at least 1, or empty.");
    const seed = form.seed.trim();
    if (!/^(0|[1-9][0-9]{0,9})?$/.test(seed) || Number(seed) > 4294967295) {
      problems.push("The seed is a whole number from 0 to 4294967295, or empty.");
    }
    const wrong = typedLines(form.changes).find((line) => changeText(line) === null);
    if (wrong !== undefined) {
      problems.push(`The config change ${JSON.stringify(wrong)} is not section.key=value with a number, true or false.`);
    }
  }
  if (!form.time_limit.trim()) problems.push("Give the job's time limit: a training has no estimate.");
  return problems;
}

/**
 * The options a resume starts with: the earlier run's, without the consent to unpickle a
 * checkpoint, which is given for one file and so asked for at every resume.
 */
export const resumeOptions = (request: TrainingRequest): string[] =>
  request.options.filter((option) => option.split("=")[0] !== TRUST_PICKLE_OPTION);

/** The job's own log on the server, from the `#SBATCH --error` line of the script that was read. */
export function slurmLog(plan: TrainingPlan, jobId: string): string {
  const named = /^#SBATCH --error=(.+)$/m.exec(plan.script)?.[1] ?? "the file its script names after #SBATCH --error=";
  return named.replaceAll("%x", plan.job_name).replaceAll("%j", jobId);
}

/** What the checkpoint list says: `null` is a job without a run folder, `undefined` not known. */
export type Listed = CheckpointListing | null | undefined;

/** The job's state in words; a failed job says where its logs are. */
export function jobStateText(status: JobWatchStatus, listing: Listed, runFolder: string, log: string): string {
  const label = jobWatchLabel(status);
  if (status.state !== "failed" && status.state !== "cancelled") return label;
  const ended = `${label}${status.exit_code ? `, exit code ${status.exit_code}` : ""}.`;
  if (listing) {
    return `${ended} Its logs on the server are ${runFolder}/train.log (the training) and ${log} (the job); epochs that finished keep their checkpoints.`;
  }
  const early = listing === null ? " It ended before the training started." : "";
  return `${ended}${early} What stopped it is in the job's log on the server, ${log} (a job cancelled in the queue has none).`;
}

/** What the page says about a listing: the best checkpoint and why, or that there is none. */
export function checkpointNote(listing: CheckpointListing | null, status: JobWatchStatus | null): string {
  const ended = ["completed", "failed", "cancelled"].includes(status?.state ?? "");
  if (listing === null) {
    return ended ? "No checkpoint: the job made no run folder." : "No checkpoint yet: the job has not made its run folder.";
  }
  if (listing.checkpoints.length === 0) {
    return ended ? "No checkpoint: the job finished no epoch." : "No checkpoint yet: one is written at the end of an epoch.";
  }
  if (listing.best === null) return `No checkpoint is called best: ${listing.reason}.`;
  return `Best checkpoint: ${listing.best} (${listing.reason}).`;
}

/** A submitted training, kept on this computer so it can be followed after a restart. */
export interface SavedTraining {
  profileId: string;
  serverName: string;
  request: TrainingRequest;
  out: string;
  jobId: string;
  jobName: string;
  /** The job's own log on the server (`slurmLog`). */
  log: string;
  /** The job was seen to have ended, so its state is not asked for by itself any more. */
  ended?: boolean;
}

export const SAVED_TRAININGS_KEY = "coperceive-trainings";
export const SAVED_TRAININGS_MAX = 20;

function validSaved(value: unknown): value is SavedTraining {
  const entry = block(value);
  const request = block(entry.request);
  const texts = [entry.profileId, entry.serverName, entry.out, entry.jobId, entry.jobName, entry.log];
  const { config, train_root, validate_root, resume_from, plugin_python, gres, constraint } = request;
  const optional = [config, train_root, validate_root, resume_from, plugin_python, gres, constraint];
  return (
    [...texts, request.run_id, request.manifest, request.experiment, request.time_limit].every((text) => typeof text === "string") &&
    optional.every((text) => text === undefined || typeof text === "string") &&
    (entry.ended === undefined || typeof entry.ended === "boolean") &&
    Array.isArray(request.options) &&
    request.options.every((option) => typeof option === "string")
  );
}

/** The kept trainings, newest first; a damaged entry is left out, never shown. */
export function savedTrainings(): SavedTraining[] {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(SAVED_TRAININGS_KEY) ?? "[]");
    return Array.isArray(parsed) ? parsed.filter(validSaved) : [];
  } catch {
    return [];
  }
}

/** Keeps a submitted training, at most the last 20; `kept` is false when it could not be. */
export function rememberTraining(entry: SavedTraining): { saved: SavedTraining[]; kept: boolean } {
  const same = (item: SavedTraining) => item.profileId === entry.profileId && item.request.run_id === entry.request.run_id;
  const saved = [entry, ...savedTrainings().filter((item) => !same(item))].slice(0, SAVED_TRAININGS_MAX);
  try {
    localStorage.setItem(SAVED_TRAININGS_KEY, JSON.stringify(saved));
    return { saved, kept: true };
  } catch {
    return { saved, kept: false };
  }
}

/** Marks a kept training as ended. Without room for it the app only asks for its state again. */
export function rememberEnded(entry: SavedTraining): void {
  const saved = savedTrainings();
  const found = saved.find((item) => item.profileId === entry.profileId && item.jobId === entry.jobId);
  if (!found || found.ended) return;
  found.ended = true;
  try {
    localStorage.setItem(SAVED_TRAININGS_KEY, JSON.stringify(saved));
  } catch {
    // Its state is asked for again after a restart.
  }
}

export type TrainedModel = { plugin: string; model: string; ownCode: boolean };

/** The model a training's experiment names, for an evaluation of one of its checkpoints. */
export function trainedModel(text: string): TrainedModel | null {
  if ("error" in readExperiment(text)) return null;
  const document = block(JSON.parse(text));
  const { plugin, key, code } = block(block(document.schema === "coperceive-repro-card" ? document.experiment : document).model);
  return { plugin: String(plugin), model: String(key), ownCode: typeof code === "object" && code !== null };
}

async function invoke<T>(command: string, args: Record<string, unknown>): Promise<T> {
  if (!isTauriEnvironment()) throw new Error("Trainings on a cluster are only available in the desktop app.");
  const { invoke: tauriInvoke } = await import("@tauri-apps/api/core");
  return await tauriInvoke<T>(command, args);
}

export const trainingCommand = (profileId: string, request: TrainingRequest, scriptSha256: string | null) =>
  invoke<string>("training_command", { profileId, request, scriptSha256 });

export const trainingWrite = (profileId: string, request: TrainingRequest, command: string) =>
  invoke<TrainingPlan>("training_write", { profileId, request, command });

export const trainingSubmit = (profileId: string, request: TrainingRequest, scriptSha256: string, command: string) =>
  invoke<string>("training_submit", { profileId, request, scriptSha256, command });

export const trainingResumeRequest = (profileId: string, request: TrainingRequest, checkpoint: TrainingCheckpoint, epochs: number, runId: string) =>
  invoke<TrainingRequest>("training_resume_request", { profileId, request, checkpoint, epochs, runId });

export const trainingCheckpoints = (profileId: string, request: TrainingRequest, out: string) =>
  invoke<CheckpointListing | null>("training_checkpoints", { profileId, request, out });

export const trainingCurve = (profileId: string, request: TrainingRequest, out: string) =>
  invoke<TrainingCurve | null>("training_curve", { profileId, request, out });

export const trainingPackageCommand = (profileId: string, request: TrainingRequest, out: string, checkpoint: TrainingCheckpoint) =>
  invoke<string>("training_package_command", { profileId, request, out, checkpoint });

export const trainingPackageCheckpoint = (profileId: string, request: TrainingRequest, out: string, checkpoint: TrainingCheckpoint, command: string) =>
  invoke<{ archive: string; reused: boolean }>("training_package_checkpoint", { profileId, request, out, checkpoint, command });

export const trainingStatus = (profileId: string, runId: string, jobId: string, jobName: string) =>
  invoke<JobWatchStatus>("training_status", { profileId, runId, jobId, jobName });
