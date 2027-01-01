// SPDX-License-Identifier: Apache-2.0
/**
 * What the experiment builder offers to choose (v0.2, docs/design/v02-a3-experiment-builder.md,
 * part a3e2): the datasets the app has indexed on a server (the scene indexes the HPC dataset
 * view keeps for it, not the Library's scene search index), the prepared scenes of one of
 * them, and the models of the cluster's `coperceive model list --json` that carry a `zoo`
 * block, grouped by the dataset they were trained on. Pure functions over what the app has
 * already read; nothing here reads the cluster or plans a run.
 *
 * The listing writes its models sorted by key, so their order says nothing: a group is one
 * `zoo.dataset` (the built-in adapter name, as scenes are indexed), the groups come in the
 * order of those names and the models of a group in the order of their titles. The models
 * listed are the entries the plugin's manifest ships (see docs/design/opencood-zoo.md). A
 * model without a `zoo` block, or with one that names no dataset or title, is not offered:
 * the builder lists models by what they are, and such a model does not say.
 */
import type { ClusterIndexDocument, ClusterSceneStatusEntry } from "./clusterDatasets.ts";
import type { CachedDatasetIndex } from "./indexCache.ts";
import type { PipelineEntry, ZooFacts } from "./runPlan.ts";

export interface ZooModelChoice {
  /** The installed plugin (the experiment's `model.plugin`) and its pipeline entry. */
  plugin: string;
  pipeline: PipelineEntry;
  /** The model key (`model.key`). */
  key: string;
  zoo: ZooFacts;
}

export interface ZooModelGroup {
  dataset: string;
  models: ZooModelChoice[];
}

function byText(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

/**
 * The zoo models of the listed built-in plugins, one group per training dataset. With
 * `dataset`, only that dataset's group (none when no listed model was trained on it).
 */
export function zooModelGroups(
  pipelines: readonly PipelineEntry[],
  dataset?: string,
): ZooModelGroup[] {
  const groups = new Map<string, ZooModelChoice[]>();
  for (const pipeline of pipelines) {
    const plugin = pipeline.source === "builtin" ? pipeline.builtin : null;
    if (!plugin) continue;
    for (const [key, model] of Object.entries(plugin.models)) {
      const zoo = model.zoo;
      if (!zoo || !zoo.dataset || !zoo.title) continue;
      if (dataset !== undefined && zoo.dataset !== dataset) continue;
      const models = groups.get(zoo.dataset) ?? [];
      models.push({ plugin: plugin.name, pipeline, key, zoo });
      groups.set(zoo.dataset, models);
    }
  }
  return [...groups.entries()]
    .sort(([a], [b]) => byText(a, b))
    .map(([name, models]) => ({
      dataset: name,
      models: models.sort(
        (a, b) => byText(a.zoo.title, b.zoo.title) || byText(`${a.plugin}/${a.key}`, `${b.plugin}/${b.key}`),
      ),
    }));
}

/** Every zoo group, the one trained on `dataset` (the scenes' dataset) first. */
export function zooModelGroupsFor(pipelines: readonly PipelineEntry[], dataset: string): ZooModelGroup[] {
  const groups = zooModelGroups(pipelines);
  return [...groups.filter((group) => group.dataset === dataset), ...groups.filter((group) => group.dataset !== dataset)];
}

/** A dataset the app has indexed on a server, with the splits it indexed. */
export interface IndexedDataset {
  adapter: string;
  rawRoot: string;
  /** One cached index per split, by split name ("all" for a dataset without splits). */
  splits: { split: string | null; index: ClusterIndexDocument }[];
}

/** The server's cached indexes as datasets (adapter and raw root) and their splits, sorted. */
export function indexedDatasets(entries: readonly CachedDatasetIndex[]): IndexedDataset[] {
  const datasets = new Map<string, IndexedDataset>();
  for (const entry of entries) {
    const key = JSON.stringify([entry.adapter, entry.raw_root]);
    const dataset = datasets.get(key) ?? { adapter: entry.adapter, rawRoot: entry.raw_root, splits: [] };
    dataset.splits.push({ split: entry.split, index: entry.document });
    datasets.set(key, dataset);
  }
  return [...datasets.values()]
    .sort((a, b) => byText(a.adapter, b.adapter) || byText(a.rawRoot, b.rawRoot))
    .map((dataset) => ({
      ...dataset,
      splits: dataset.splits.sort((a, b) => byText(a.split ?? "", b.split ?? "")),
    }));
}

export interface ExperimentScenes {
  /** The prepared scenes' folder on the cluster: the experiment's `scenes` binding. */
  folder: string;
  /** The ready scenes, in the index's order: what the experiment can select. */
  sceneIds: string[];
}

/** A results folder as the desktop shell's `normalise_path` writes it: no empty or `.` segment. */
function normalisedRoot(root: string): string {
  const home = root.startsWith("~");
  const parts = (home ? root.slice(1) : root).split("/").filter((part) => part !== "" && part !== ".");
  return home ? ["~", ...parts].join("/") : `/${parts.join("/")}`;
}

/**
 * The prepared scenes of one split of a dataset the HPC dataset view has indexed on a server
 * (one of the scene indexes it keeps for that server, not the Library's scene search index),
 * as an experiment's scenes: the folder the app prepares them into
 * (`<results folder>/<cache.relative_path>`, written as the shell's `cache_dir` writes it)
 * and the ids of the scenes that are ready there. A scene that is not ready (not prepared,
 * preparing, failed or stale) is left out; an error says what to do when none is ready.
 */
export function experimentScenes(
  resultsRoot: string,
  index: ClusterIndexDocument,
  statuses: readonly ClusterSceneStatusEntry[],
): ExperimentScenes | { error: string } {
  const ready = new Set(statuses.filter((entry) => entry.state === "ready").map((entry) => entry.scene_id));
  const sceneIds = index.scenes.map((scene) => scene.scene_id).filter((id) => ready.has(id));
  if (sceneIds.length === 0) {
    return {
      error:
        "No scene of this split is prepared on the cluster yet. Open the dataset under its " +
        "server in the sidebar, prepare the scenes you want to evaluate, then come back and choose " +
        "Look again in step 2.",
    };
  }
  const folder = `${normalisedRoot(resultsRoot).replace(/\/$/, "")}/${index.cache.relative_path.replace(/^\/+/, "")}`;
  return { folder, sceneIds };
}
