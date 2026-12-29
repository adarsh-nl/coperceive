// SPDX-License-Identifier: Apache-2.0
/**
 * "Bring your own model": a server's registered model code, as the desktop shell keeps it
 * (`src-tauri/src/model_code_run.rs`), and the words the screen says about its state. The
 * shell builds and checks every command; nothing here builds one.
 */
import { invokeTauri } from "./clusterDatasets";
import type { StatusTone } from "./components/StatusPill";

export type CodeStep = "clone" | "build";
export type CodeState = "not_cloned" | "cloned" | "built" | "attention" | "unknown";

export interface CodeReport {
  step: CodeStep;
  state: CodeState;
  folder: string;
  atMs: number;
  message: string;
}

export interface OwnModel {
  key: string;
  url: string;
  commit: string;
  package: string;
  python: string | null;
  setup: string | null;
  state: CodeState;
  report: CodeReport | null;
  /** The clone folder; empty when `problem` says why there is none. */
  folder: string;
  cloneCommand: string | null;
  buildCommand: string | null;
  problem: string | null;
  /** The command that runs now, whichever screen started it; the id stops it. */
  running: { step: CodeStep; requestId: string } | null;
}

/** What the form sends; an empty optional field means "none". */
export interface OwnModelForm {
  url: string;
  commit: string;
  package: string;
  python: string;
  setup: string;
}
export type FormField = keyof OwnModelForm;

export interface OwnModelsListed {
  codes: OwnModel[];
  problems: { field: FormField; message: string }[];
}

/** The `kind` of the progress events of a clone or a build. */
export const MODEL_CODE_KIND = "model-code";
/** How long the app waits for each command (the shared limits, in minutes). */
export const LIMIT_MINUTES: Record<CodeStep, number> = { clone: 41, build: 30 };

export function listOwnModels(profileId: string): Promise<OwnModel[]> {
  return invokeTauri("model_code_list", { profileId });
}

export function registerOwnModel(profileId: string, code: OwnModelForm): Promise<OwnModelsListed> {
  return invokeTauri("model_code_register", { profileId, code });
}

export function removeOwnModel(profileId: string, key: string): Promise<OwnModel[]> {
  return invokeTauri("model_code_remove", { profileId, key });
}

/** Sends `command`, the text the dialog showed; the shell refuses any other text. */
export function runOwnModelStep(
  step: CodeStep,
  profileId: string,
  key: string,
  command: string,
  requestId: string,
): Promise<OwnModel[]> {
  const args = { profileId, key, command, requestId };
  return step === "clone" ? invokeTauri("model_code_clone", args) : invokeTauri("model_code_build", args);
}

/** `owner/repository at 0123456789ab`, for a heading. */
export function modelName(model: OwnModel): string {
  const [, owner = "", name = ""] = model.key.split("/");
  return `${owner}/${name} at ${model.commit.slice(0, 12)}`;
}

export function stateLabel(model: OwnModel): { tone: StatusTone; label: string } {
  if (model.running) return { tone: "preparing", label: model.running.step === "clone" ? "Cloning" : "Building" };
  switch (model.state) {
    case "cloned":
      return { tone: "ready", label: "Cloned" };
    case "built":
      return { tone: "ready", label: "Cloned and built" };
    case "attention":
      return { tone: "error", label: "Needs attention" };
    case "unknown":
      return { tone: "neutral", label: "Unknown" };
    default:
      return { tone: "neutral", label: "Not cloned" };
  }
}

/** Where the state comes from: the last command of this app, never a look at the cluster. */
export function stateSource(model: OwnModel): string {
  if (!model.report) {
    return "This app has no result of a command for this folder. If you cloned it with the command line, Clone only checks it.";
  }
  const when = new Date(model.report.atMs).toLocaleString();
  return `Last ${model.report.step} command, ${when}: ${model.report.message}`;
}

/** Why Build is not offered now, or null when it is. */
export function buildBlocked(model: OwnModel): string | null {
  if (!model.setup) return "It was registered without a setup script, so there is nothing to build.";
  if (model.state === "not_cloned") return "Clone it before you build it.";
  if (model.state === "attention") return "Do what the last command says, then choose Clone again before you build.";
  return null;
}
