// SPDX-License-Identifier: Apache-2.0
/**
 * Make this a sweep… of the viewer's fault studio, on the Sweeps page: a request
 * (`studioJob.ts`) fills the form in with its scene, its model, its faults with one value each
 * and its repair. The scene's folder and the cluster's models are then read. Nothing is written
 * or submitted here.
 */
import { useEffect, useRef, useState, useSyncExternalStore, type Dispatch, type SetStateAction } from "react";
import { datasetStatus } from "./clusterDatasets";
import { errorText } from "./errors";
import { experimentScenes, indexedDatasets } from "./experimentChoices";
import type { ServerEntry } from "./hpc";
import { cachedIndexesOf } from "./indexCache";
import { listPipelineOptions } from "./local";
import type { PipelineEntry } from "./runPlan";
import { findIndexedScene, sweepAsk, type ScenePlace, type StudioRequest } from "./studioJob";
import { sweepFaults } from "./studioSweep";
import type { SweepForm } from "./sweepArrayPlan";

const NOT_PREPARED =
  "This scene is not prepared on the cluster: prepare it in the dataset view, then make the sweep again from the " +
  "fault studio.";

/** The folder of the scene's prepared dataset split, once the scene is ready there. */
async function studioScenes(
  place: ScenePlace,
  sceneId: string,
  resultsRoot: string,
): Promise<{ folder: string } | { error: string }> {
  const datasets = indexedDatasets(cachedIndexesOf(place.profileId));
  const dataset = datasets.find((entry) => `${entry.adapter}|${entry.rawRoot}` === place.datasetKey);
  const split = dataset?.splits.find((entry) => (entry.split ?? "all") === place.splitName);
  if (!dataset || !split) return { error: NOT_PREPARED };
  const status = await datasetStatus(place.profileId, {
    adapter: dataset.adapter,
    rawRoot: dataset.rawRoot,
    split: split.split,
    cacheRelative: split.index.cache.relative_path,
  });
  const scenes = experimentScenes(resultsRoot, split.index, status.scenes);
  return "error" in scenes || !scenes.sceneIds.includes(sceneId) ? { error: NOT_PREPARED } : { folder: scenes.folder };
}

/** The asked model in the cluster's list, or what to do without it. */
function studioModel(
  listed: readonly PipelineEntry[],
  { plugin, model }: StudioRequest,
): { manifest: string; model: string; readsRaw: boolean } | { note: string } {
  if (plugin === null || model === null) return { note: "Choose the plugin and the model below." };
  const entry = listed.find((item) => item.source === "builtin" && item.plugin_manifest && item.builtin?.name === plugin);
  const found = entry?.builtin?.models[model];
  if (!entry?.plugin_manifest || !found) {
    return { note: `The cluster's list has no model ${plugin}/${model}: choose another below, or install it there.` };
  }
  // An older listing does not say whether the model reads raw files: it then may.
  return { manifest: entry.plugin_manifest, model, readsRaw: found.raw_inputs !== false };
}

const reason = (error: unknown): string => errorText(error).replace(/\.$/, "");

/** What the page says about a request; `null` for a part that is still being read. */
interface Notes {
  request: StudioRequest;
  first: string[];
  scenes: string | null;
  models: string | null;
}

export function useStudioSweep({
  profiles,
  profileId,
  models,
  form,
  asking,
  setProfileId,
  setModels,
  setForm,
  dropPlan,
}: {
  profiles: readonly ServerEntry[];
  profileId: string;
  models: readonly PipelineEntry[] | null;
  form: SweepForm;
  /** Whether a confirmation is open or a read runs: a request waits, or it would change under them. */
  asking: boolean;
  setProfileId: (id: string) => void;
  setModels: (listed: PipelineEntry[] | null) => void;
  setForm: Dispatch<SetStateAction<SweepForm>>;
  /** Drops the written, unsubmitted array: it is not of the new form. */
  dropPlan: () => void;
}): {
  /** The request the form was filled in from, until it is submitted, left or its note closed. */
  request: StudioRequest | null;
  note: string;
  /** Whether the scene's folder or the models are still being read. */
  reading: boolean;
  /** A request is open and no server is saved to fill it in with. */
  needsServer: boolean;
  /** The request in the form is finished. One that came meanwhile stays open: it is filled in next. */
  done: () => void;
  /** The user chose another server: no note any more, and no late answer fills the form in. */
  leave: () => void;
} {
  const ask = useSyncExternalStore(sweepAsk.subscribe, sweepAsk.current);
  const open = useSyncExternalStore(sweepAsk.subscribe, sweepAsk.isOpen);
  const [notes, setNotes] = useState<Notes | null>(null);
  const filled = useRef<typeof ask>(null);
  const turn = useRef(0);

  useEffect(() => {
    if (!ask || !open || asking || filled.current === ask || profiles.length === 0) return;
    filled.current = ask;
    turn.current += 1;
    const mine = turn.current;
    const { request, dataset } = ask;
    const { scene_id: scene, plugin, model, repair } = request;
    const place = findIndexedScene(
      profiles.map((entry) => entry.id),
      scene,
      dataset,
      "Choose the server and type the prepared scenes folder below.",
    );
    // A scene that is not indexed still says its server, when that one is saved in this app.
    const known = profiles.some((entry) => entry.id === dataset?.profile_id) ? dataset?.profile_id : undefined;
    const server = "error" in place ? (known ?? profileId) : place.profileId;
    const sameServer = server === profileId;
    // The form holds a manifest path; only the list that was read says which plugin that is.
    const chosen = models?.find((entry) => entry.source === "builtin" && entry.plugin_manifest === form.manifest);
    const sameModel =
      sameServer && !form.comparison && model !== null && form.model === model && chosen?.builtin?.name === plugin;
    const faults = sweepFaults(request.spec ?? "seed=0");
    const fields = "error" in faults ? { axes: {}, agents: [], seed: "0" } : faults;
    dropPlan();
    setProfileId(server);
    setModels(null);
    // Model options can hold the consent to load pickled objects, which runs code. It was given
    // for one model on one server and never passes to another.
    setForm((now) => ({
      ...now,
      manifest: "",
      model: "",
      comparison: null,
      scenes: "",
      sceneIds: scene,
      rawRoot: "",
      axes: fields.axes,
      agents: fields.agents,
      seeds: fields.seed,
      repair: repair ?? "",
      repairOptions: "",
      ...(sameModel ? {} : { options: "", pluginPython: "" }),
      ...(sameServer ? {} : { gres: "", constraint: "" }),
    }));
    setNotes({
      request,
      first: [
        "error" in faults ? faults.error : "",
        !sameModel && `${form.options}${form.pluginPython}`.trim() !== ""
          ? "The model options of the sweep before were removed, because this is another model or server."
          : "",
        !sameServer && `${form.gres}${form.constraint}`.trim() !== ""
          ? "The GPU request and node features of the sweep before were removed, because this is another server."
          : "",
      ],
      scenes: "error" in place ? place.error : null,
      models: null,
    });
    // A late answer, of an earlier request or after the user left this one, changes nothing. An
    // answer fills only a field that is still empty.
    const live = () => turn.current === mine;
    const say = (part: Partial<Notes>) => setNotes((now) => now && { ...now, ...part });
    if (!("error" in place)) {
      const root = profiles.find((entry) => entry.id === server)?.profile.results_root ?? "";
      void studioScenes(place, scene, root)
        .then((found) => {
          if (!live()) return;
          if ("folder" in found) setForm((now) => ({ ...now, scenes: now.scenes || found.folder }));
          say({ scenes: "error" in found ? found.error : "" });
        })
        .catch((error: unknown) => {
          const text = `The scene's folder was not read: ${reason(error)}. Type the prepared scenes folder below.`;
          if (live()) say({ scenes: text });
        });
    }
    // The raw data folder the viewer names is a path on its dataset's own server.
    const viewed = dataset?.profile_id === server ? dataset.raw_root : "";
    const raw = "error" in place ? viewed : place.datasetKey.slice(place.datasetKey.indexOf("|") + 1);
    void listPipelineOptions(server)
      .then((listed) => {
        if (!live()) return;
        setModels(listed);
        const found = studioModel(listed, request);
        if ("note" in found) {
          say({ models: found.note });
          return;
        }
        const { manifest, readsRaw } = found;
        const rawRoot = readsRaw ? raw : "";
        setForm((now) => ({ ...now, manifest, model: found.model, rawRoot: now.rawRoot || rawRoot }));
        say({
          models:
            readsRaw && raw === ""
              ? "This model reads the raw files, and the raw data folder of this dataset is not known: type it below."
              : "",
        });
      })
      .catch((error: unknown) => {
        const text = `The cluster's models were not read: ${reason(error)}. Choose Read the cluster's models to try again.`;
        if (live()) say({ models: text });
      });
    // The request is filled in once, with the form as it is then.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ask, open, profiles, asking]);

  const shown = open && notes !== null && notes.request === ask?.request ? notes : null;
  const reading = notes !== null && (notes.scenes === null || notes.models === null);
  const done = () => {
    if (filled.current === sweepAsk.current()) sweepAsk.finish();
  };
  return {
    request: shown?.request ?? null,
    note: shown
      ? [
          ...shown.first,
          reading ? "Reading the scene's folder and the cluster's models…" : "",
          shown.scenes ?? "",
          shown.models ?? "",
        ]
          .filter(Boolean)
          .join(" ")
      : "",
    reading,
    needsServer: open && profiles.length === 0,
    done,
    leave: () => {
      turn.current += 1;
      setNotes(null);
      done();
    },
  };
}
