// SPDX-License-Identifier: Apache-2.0
/**
 * A run of a registered model codebase ("Bring your own model"): the choice a plan request
 * carries, and what each confirmation dialog says about it. The words come with the job script
 * the desktop shell rendered, never from the form or from the page's own copy of the plan.
 */
import type { OwnModel } from "./ownModelData.ts";
import type { CodeChoice, CodeFacts } from "./runPlan.ts";

/** The options through which a model takes its code from a clone folder, as the shell asks. */
const CODE_OPTIONS = ["code_dir", "code_package", "code_build"];

export function takesOwnCode(options: readonly string[] | undefined): boolean {
  return CODE_OPTIONS.every((name) => options?.includes(name) ?? false);
}

export function codeChoice(model: OwnModel, build: boolean): CodeChoice {
  const { url, commit, python } = model;
  return { url, commit, package: model.package, ...(python ? { python } : {}), build };
}

export function isChosen(choice: CodeChoice | null | undefined, model: OwnModel): boolean {
  return choice?.url === model.url && choice.commit === model.commit;
}

/** `model.code` of the experiment that runs `choice`; the shell compares the two. */
export function experimentCode(choice: CodeChoice): Record<string, string> {
  const [host = "", owner = "", name = ""] = choice.url.replace(/^https:\/\//, "").replace(/\.git$/, "").split("/");
  return { forge: host.replace(/\.com$/, ""), owner, name, commit: choice.commit, package: choice.package };
}

/**
 * The facts every confirmation of a job shows when its script runs a clone folder; none for
 * another. `code` comes back with the script, from the same read of the saved plan.
 */
export function runCodeFacts(code: CodeFacts | null | undefined): string[] {
  if (!code) return [];
  const interpreter = {
    given: `${code.plugin_python}, given for this run`,
    recorded: `${code.plugin_python}, recorded with the clone`,
    manifest: "the plugin manifest's own; none is taken from the clone's record",
  }[code.interpreter];
  return [
    `Model code: ${code.url} at commit ${code.commit}. The job runs this repository's code under your account.`,
    `Package: ${code.package || "the model manifest's default"}.`,
    `Interpreter: ${interpreter}.`,
    code.build
      ? `Compiled modules: used, from the build folder ${code.folder}.build.`
      : "Compiled modules: not used; only the files of the clone are imported.",
    code.allow_partial_weights
      ? "Weights: not strict (allow_partial_weights=true); a checkpoint that does not fit the model exactly is still used."
      : "Weights: strict; a checkpoint whose weights do not all fit the model stops the run.",
    code.trust_checkpoint_pickle
      ? "Pickle: allowed (trust_checkpoint_pickle=true); loading the checkpoint can run code stored in it. Only for a checkpoint you trust."
      : "Pickle: not allowed; a checkpoint that could run code while it is loaded is refused.",
  ];
}
