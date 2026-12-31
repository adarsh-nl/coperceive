// SPDX-License-Identifier: Apache-2.0
/**
 * The models a sweep compares: which entries of a plugin's list can be chosen, and why another
 * cannot. A fusion method is a model of the plugin. `SweepModelChoice.tsx` draws them.
 *
 * The app does not know which dataset the prepared scenes come from, so the user picks it.
 * coperceive checks everything again when it writes the job array.
 */
import type { BuiltinModel, BuiltinPlugin, PipelineEntry } from "./runPlan";
import type { ModelComparison } from "./sweepArrayPlan";

export interface ModelRow {
  key: string;
  title: string;
  /** Its fusion method and training dataset, as its manifest names them, and shared weights. */
  facts: string;
  takesCheckpoint: boolean;
  /** Why the model cannot be chosen now, and what to do; "" when it can. */
  reason: string;
}

export function newComparison(plugin: string): ModelComparison {
  return { plugin, dataset: "", chosen: [], checkpoints: {} };
}

/** The training datasets the plugin's models name, in alphabetical order. */
export function trainingDatasets(plugin: BuiltinPlugin): string[] {
  const names = Object.values(plugin.models).map((model) => model.zoo?.dataset ?? "");
  return [...new Set(names.filter(Boolean))].sort();
}

/** Whether the manifest declares a checkpoint. An older listing does not say: the option's name does. */
const takesCheckpoint = ({ checkpoint_option: named, options }: BuiltinModel): boolean =>
  named === undefined ? options.includes("checkpoint") : named !== null;

/** What to give for a model whose weights come from an option that is no declared checkpoint. */
function sharedWeights(model: BuiltinModel): string {
  const option = ["ckpt_root", "checkpoint"].find((name) => model.options.includes(name));
  if (!option || takesCheckpoint(model)) return "";
  return `Its weights come from the option ${option}: give ${option}=<path> under Model options, for all models together.`;
}

function whyNot(model: BuiltinModel, checkpoint: string): string {
  if ((model.depends_on ?? []).length > 0) {
    return "It needs other models to run first, which the tasks of one job array cannot do. Run it on its own.";
  }
  if (!takesCheckpoint(model)) return "";
  if (!checkpoint) return "Name its checkpoint file to choose it.";
  if (!checkpoint.startsWith("/")) return "Give its checkpoint as an absolute path that starts with / to choose it.";
  return "";
}

/** The models of the list, those trained on the chosen dataset only, in the listing's order. */
export function modelRows(plugin: BuiltinPlugin, comparison: ModelComparison): ModelRow[] {
  return Object.entries(plugin.models)
    .filter(([, model]) => !comparison.dataset || model.zoo?.dataset === comparison.dataset)
    .map(([key, model]) => ({
      key,
      title: model.zoo?.title ? `${model.zoo.title} (${key})` : key,
      facts: (model.zoo
        ? `Fusion: ${model.zoo.fusion}. Trained on ${model.zoo.dataset}. ${sharedWeights(model)}`
        : `Its manifest names no fusion method or training dataset. ${sharedWeights(model)}`
      ).trim(),
      takesCheckpoint: takesCheckpoint(model),
      reason: whyNot(model, (comparison.checkpoints[key] ?? "").trim()),
    }));
}

/** The comparison after an edit: a model that is no longer listed or allowed is not chosen any more. */
export function editedComparison(
  plugin: BuiltinPlugin,
  comparison: ModelComparison,
  edit: Partial<ModelComparison>,
): ModelComparison {
  const next = { ...comparison, ...edit };
  const allowed = modelRows(plugin, next).filter((row) => !row.reason && next.chosen.includes(row.key));
  return { ...next, chosen: allowed.map((row) => row.key) };
}

/** The comparison, if any, after the cluster's list was read again; null when its plugin is gone. */
export function relistedComparison(
  entries: readonly PipelineEntry[],
  manifest: string,
  comparison: ModelComparison | null | undefined,
): ModelComparison | null {
  const plugin = entries.find((entry) => entry.source === "builtin" && entry.plugin_manifest === manifest)?.builtin;
  if (!plugin || !comparison) return null;
  const dataset = trainingDatasets(plugin).includes(comparison.dataset) ? comparison.dataset : "";
  // The path of a model that takes no checkpoint any more would be refused, and has no field.
  const kept = Object.entries(comparison.checkpoints).filter(([key]) => key in plugin.models && takesCheckpoint(plugin.models[key]));
  return editedComparison(plugin, comparison, { dataset, checkpoints: Object.fromEntries(kept) });
}

/** Said beside chosen models that name different training datasets; "" otherwise. */
export function datasetWarning(plugin: BuiltinPlugin, comparison: ModelComparison): string {
  const names = new Set(comparison.chosen.map((key) => plugin.models[key]?.zoo?.dataset ?? "").filter(Boolean));
  if (names.size < 2) return "";
  return `The chosen models were trained on different datasets (${[...names].sort().join(", ")}); on one scenes folder this is not a fair comparison.`;
}
