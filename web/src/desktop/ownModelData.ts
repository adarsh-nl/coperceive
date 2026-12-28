// SPDX-License-Identifier: Apache-2.0
/**
 * "Bring your own model": a server's registered model code, as the desktop shell keeps it
 * (`src-tauri/src/model_code_run.rs`), and the words the screen says about its state. The
 * shell builds and checks every command; nothing here builds one.
 */
import { invokeTauri } from "./clusterDatasets";
import type { StatusTone } from "./components/StatusPill";

export type CodeState = "not_cloned" | "cloned" | "attention" | "unknown";

export interface CodeReport {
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
  state: CodeState;
  report: CodeReport | null;
  /** The clone folder; empty when `problem` says why there is none. */
  folder: string;
  cloneCommand: string | null;
  problem: string | null;
  /** The command that runs now, whichever screen started it; the id stops it. */
  running: { requestId: string } | null;
}

/** What the form sends; an empty optional field means "none". */
export interface OwnModelForm {
  url: string;
  commit: string;
  package: string;
  python: string;
}
export type FormField = keyof OwnModelForm;

export interface OwnModelsListed {
  codes: OwnModel[];
  problems: { field: FormField; message: string }[];
}

/** The `kind` of the progress events of a clone. */
export const MODEL_CODE_KIND = "model-code";
/** How long the app waits for the command (the shared limit, in minutes). */
export const LIMIT_MINUTES = 41;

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
  profileId: string,
  key: string,
  command: string,
  requestId: string,
): Promise<OwnModel[]> {
  return invokeTauri("model_code_clone", { profileId, key, command, requestId });
}

/** `owner/repository at 0123456789ab`, for a heading. */
export function modelName(model: OwnModel): string {
  const [, owner = "", name = ""] = model.key.split("/");
  return `${owner}/${name} at ${model.commit.slice(0, 12)}`;
}

export function stateLabel(model: OwnModel): { tone: StatusTone; label: string } {
  if (model.running) return { tone: "preparing", label: "Cloning" };
  switch (model.state) {
    case "cloned":
      return { tone: "ready", label: "Cloned" };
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
  return `Last clone command, ${when}: ${model.report.message}`;
}
