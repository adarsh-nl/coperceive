// SPDX-License-Identifier: Apache-2.0
/**
 * "New experiment" (v0.2 experiment builder): choose a dataset the app has indexed, its
 * prepared scenes, a model of the cluster's model list, its checkpoint with optional config
 * overrides, an evaluation preset and optional faults. An experiment file can fill the
 * overrides.
 *
 * The choices become an experiment (experimentBuilder.ts), which the desktop shell maps
 * onto the plan request New evaluation sends (`experiment_plan_request`, the mapping the
 * plan parity cases hold equal to `coperceive experiment plan`). The plan is then checked,
 * saved and rendered as New evaluation's are, the job script and the mapping's notes are
 * shown, and the job is submitted only from the shared confirmation dialog. Job watch
 * follows it and reads its results.
 */
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import ConfigOverrides from "./ConfigOverrides";
import IdentifierInput from "./IdentifierInput";
import JobWatch from "./JobWatch";
import { Step } from "./NewEvaluation";
import OpenExperimentFile from "./OpenExperimentFile";
import { OwnModels } from "./OwnModels";
import { HandedOverNote } from "./HandedOverNote";
import { replacedText, useHandedOver } from "./evaluationHandover";
import { ConfirmCommandDialog } from "./components/ConfirmCommandDialog";
import { JobSpecDetails } from "./JobSpecDetails";
import { sameRunNote } from "./sameRun";
import { InspectorSection, PageLayout, usePageHeader } from "./components/Page";
import { datasetStatus } from "./clusterDatasets";
import { cachedIndexesOf } from "./indexCache";
import {
  experimentPlanRequest,
  getPluginPythonSetting,
  listEvalPresets,
  listPipelineOptions,
  listServerProfiles,
  overridesCheckCommand,
  overridesCheckRun,
  previewSubmission,
  saveRunPlan,
  submitRunPlan,
  buildRunPlan,
} from "./local";
import {
  experimentScenes,
  indexedDatasets,
  zooModelGroups,
  zooModelGroupsFor,
  type ExperimentScenes,
  type ZooModelChoice,
} from "./experimentChoices";
import { diffLines, readOverrides, type OverrideRow } from "./overridesText";
import {
  agentScenesNote,
  BUILTIN_REPAIR,
  confirmationFacts,
  experimentInput,
  faultSummary,
  modelTakes,
  needsOverridesCheck,
  otherConfig,
  OVERRIDES_OPTION,
  overridesCheckKey,
  overridesSummary,
  readFaultText,
  readRepair,
  repairSummary,
  TRUST_PICKLE_OPTION,
  type BuilderChoices,
  type ExperimentPlan,
  type RepairFields,
} from "./experimentBuilder";
import {
  checkWord,
  DEFAULT_EVAL_PROTOCOL,
  defaultWalltime,
  evalPresetFitsProtocol,
  evalPresetOptionLabel,
  jobStateLabel,
  submissionSummary,
  walltimeProblem,
  type CodeChoice,
  type EvalPresetChoices,
  type JobSubmitOutcome,
  type PipelineEntry,
  type RunPlan,
  type SubmissionPreview,
} from "./runPlan";
import { takesOwnCode } from "./runCode";
import { findIndexedScene, studioAsk, submittedAsk, type NotedJob, type ScenePlace, type StudioRequest } from "./studioJob";
import type { ServerEntry } from "./hpc";
import { errorSentence, errorText } from "./errors";

const label = {
  display: "block",
  fontSize: "0.72rem",
  letterSpacing: "0.04em",
  textTransform: "uppercase",
  color: "var(--text-subtle)",
  margin: "0.4rem 0 0.25rem",
} as const;

const NO_REPAIR: RepairFields = { name: "", options: [] };

const list = { margin: "0.25rem 0", paddingLeft: "1.1rem", fontSize: "0.82rem" } as const;

type Scenes = { state: "idle" | "loading" } | { state: "error"; message: string } | ({ state: "ready"; place: string } & ExperimentScenes);
// A checked mapping with what it was made from, and a submitted job with the server it went to.
type Checked = { profileId: string; serverName: string; choices: BuilderChoices; mapped: ExperimentPlan };
type Submitted = {
  outcome: JobSubmitOutcome;
  plan: RunPlan;
  walltime: string;
  profileId: string;
  serverName: string;
  studio: NotedJob | null;
};
// The choices of a fault studio request that wait for its server's scenes and models.
type Wanted = ScenePlace & { sceneId: string; modelId: string };
const askedModel = ({ plugin, model }: StudioRequest) => (plugin !== null && model !== null ? `${plugin}/${model}` : "");
const placeKey = (place: ScenePlace) => JSON.stringify([place.profileId, place.datasetKey, place.splitName]);

/** `inFront` is false while the workspace shows another section: this one stays mounted. */
export default function NewExperiment({ inFront = true }: { inFront?: boolean }) {
  const [profiles, setProfiles] = useState<ServerEntry[]>([]);
  const [profileId, setProfileId] = useState("");
  const [pipelines, setPipelines] = useState<PipelineEntry[] | null>(null);
  // Why the server's model list was not read; `pipelines` is then empty.
  const [modelsError, setModelsError] = useState("");
  const [presets, setPresets] = useState<EvalPresetChoices | null>(null);
  const [indexRead, setIndexRead] = useState(0);
  // Each grows when "Look again" asks a server for its models, or its presets, once more.
  const [modelsRead, setModelsRead] = useState(0);
  const [presetsRead, setPresetsRead] = useState(0);
  const [datasetKey, setDatasetKey] = useState("");
  const [splitName, setSplitName] = useState("");
  const [scenes, setScenes] = useState<Scenes>({ state: "idle" });
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [modelId, setModelId] = useState("");
  const [checkpoint, setCheckpoint] = useState("");
  const [trustPickle, setTrustPickle] = useState(false);
  const [pluginPython, setPluginPython] = useState("");
  // The server's default interpreter (Settings), and the registered code this run imports.
  const [pythonDefault, setPythonDefault] = useState("");
  const [ownCode, setOwnCode] = useState<CodeChoice | null>(null);
  const [overrides, setOverrides] = useState<OverrideRow[]>([]);
  // The sha256 of the config the overrides of an opened experiment file were written for.
  const [baseSha256, setBaseSha256] = useState<string | null>(null);
  const [fileName, setFileName] = useState("");
  // The last check of config overrides that passed, and what it was a check of.
  const [passed, setPassed] = useState<{ key: string; lines: string[]; base_sha256: string | null } | null>(null);
  const [presetId, setPresetId] = useState("");
  const [withFaults, setWithFaults] = useState(false);
  const [faultText, setFaultText] = useState("");
  const [repairFields, setRepairFields] = useState(NO_REPAIR);
  const [gres, setGres] = useState("");
  const [constraint, setConstraint] = useState("");
  // The checked mapping with what it was made from: the server and the choices of that moment.
  const [checked, setChecked] = useState<Checked | null>(null);
  const [plan, setPlan] = useState<RunPlan | null>(null);
  const [walltime, setWalltime] = useState("");
  const [preview, setPreview] = useState<SubmissionPreview | null>(null);
  const [confirming, setConfirming] = useState<SubmissionPreview | null>(null);
  // The jobs submitted from this screen, newest first, each on its server: Job watch follows them
  // whatever is chosen or submitted next.
  const [submitted, setSubmitted] = useState<Submitted[]>([]);
  // What the viewer's fault studio last asked for, and what of it could not be filled in.
  // `askOpen`: the steps still show it (no job submitted yet, and no other scenes chosen).
  const ask = useSyncExternalStore(studioAsk.subscribe, studioAsk.current);
  const askOpen = useSyncExternalStore(studioAsk.subscribe, studioAsk.isOpen);
  // The request the steps were last filled in from.
  const askTaken = useRef<typeof ask>(null);
  const [wanted, setWanted] = useState<Wanted | null>(null);
  const [askNote, setAskNote] = useState("");
  const [askPlaced, setAskPlaced] = useState(true);
  const [codeLeftOut, setCodeLeftOut] = useState(false);
  // The opened file whose named config such a request let go; "" for none.
  const [configLeftOut, setConfigLeftOut] = useState("");
  const [busy, setBusy] = useState<"check" | "prepare" | null>(null);
  const [error, setError] = useState("");

  const profile = profiles.find((entry) => entry.id === profileId) ?? null;
  // The datasets the app has indexed on this server (the dataset view's scene indexes).
  // indexRead grows with "Look again", after a dataset was opened in the dataset view meanwhile;
  // a fault studio request looks again too.
  const datasets = useMemo(
    () => (profileId ? indexedDatasets(cachedIndexesOf(profileId)) : []),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [profileId, indexRead, ask],
  );
  const dataset = datasets.find((entry) => `${entry.adapter}|${entry.rawRoot}` === datasetKey) ?? null;
  const split = dataset?.splits.find((entry) => (entry.split ?? "all") === splitName) ?? null;
  const groups = useMemo(
    () => (pipelines && dataset ? zooModelGroupsFor(pipelines, dataset.adapter) : []),
    [pipelines, dataset],
  );
  const models = groups.flatMap((group) => group.models);
  const model: ZooModelChoice | null = models.find((entry) => `${entry.plugin}/${entry.key}` === modelId) ?? null;
  const sceneIds = scenes.state === "ready" ? scenes.sceneIds.filter((id) => selected.has(id)) : [];
  // The builder scores under the default AP protocol (New evaluation offers the legacy one).
  const fittingPresets = (presets?.presets ?? []).filter((preset) =>
    evalPresetFitsProtocol(preset, DEFAULT_EVAL_PROTOCOL),
  );
  const preset = fittingPresets.find((entry) => entry.id === presetId) ?? null;
  const takesCheckpoint = modelTakes(model, "checkpoint");
  const takesPickle = modelTakes(model, TRUST_PICKLE_OPTION);
  const takesCode = takesOwnCode(model?.pipeline.builtin?.models[model.key]?.options);
  const code = takesCode ? ownCode : null;
  const fault = withFaults && faultText.trim() !== "" ? readFaultText(faultText) : null;

  const repair = withFaults ? readRepair(repairFields) : null;
  const repairProblem = repair && "error" in repair ? repair.error : null;
  const chosenRepair = repair && !("error" in repair) ? repair : null;

  const choices: BuilderChoices | null =
    dataset && split && model && scenes.state === "ready"
      ? {
          adapter: dataset.adapter,
          split: split.split,
          sceneFolder: scenes.folder,
          sceneIds,
          rawRoot: dataset.rawRoot,
          model,
          checkpoint,
          trustCheckpointPickle: trustPickle,
          pluginPython,
          code,
          preset,
          faultText: withFaults ? faultText : null,
          repair: withFaults ? repairFields : null,
          gres,
          constraint,
          overrides,
          baseSha256,
        }
      : null;
  const manifest = model?.pipeline.plugin_manifest ?? "";
  const overridesKey = () => {
    const input = choices ? experimentInput(choices) : null;
    return input && !("error" in input) ? overridesCheckKey(profileId, manifest, input) : null;
  };
  const current = passed !== null && passed.key === overridesKey() ? passed : null;
  const diff = current?.lines ?? null;
  const wrongConfig = current !== null && otherConfig(baseSha256, current);
  const overrideChoices = { overrides, baseSha256, model };
  const overridesWords = overridesSummary(
    overrideChoices,
    wrongConfig ? "another config" : diff ? "checked" : "not checked",
  );

  // Any change of a choice drops the checked plan, its script and an open confirmation; a
  // check or save still running for the earlier choices then shows nothing (generation).
  const generation = useRef(0);
  const changed = () => {
    generation.current += 1;
    setChecked(null);
    setPlan(null);
    setPreview(null);
    setConfirming(null);
    setError("");
  };
  // The user chose another server, dataset, split or scene: the steps are no longer the fault
  // studio's, unless it left that choice to the user. Any other change leaves its request open,
  // so what of it still waits for the lists stays wanted.
  const changedPlace = () => {
    changed();
    setWanted(null);
    if (askOpen && askPlaced) studioAsk.finish();
  };
  // A choice's new value, after the checked plan is dropped.
  const choose = <T,>(set: (value: T) => void) => (value: T) => {
    changed();
    set(value);
  };

  // An opened file's config stays with its overrides while they are edited, and goes with the last.
  const chooseOverrides = (rows: OverrideRow[], base = rows.length > 0 ? baseSha256 : null) => {
    changed();
    setOverrides(rows);
    setBaseSha256(base);
  };

  // The interpreter recorded with the clone runs registered code, unless the field names one.
  const codeChosen = useRef(false);
  const chooseCode = (choice: CodeChoice | null) => {
    changed();
    codeChosen.current = choice !== null;
    if ((choice === null) !== (ownCode === null)) setPluginPython(choice ? "" : pythonDefault);
    setOwnCode(choice);
    setCodeLeftOut(false);
  };
  // Another model that takes no registered code: the choice and its interpreter go with it.
  useEffect(() => {
    if (model && !takesCode && ownCode) chooseCode(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [model, takesCode]);

  // With the scenes of this server, dataset and split read, the model list is theirs too.
  const scenesRead = scenes.state === "ready" && scenes.place === placeKey({ profileId, datasetKey, splitName });
  // Whether a checked plan was open here when the checkpoint below arrived.
  const [planClosed, setPlanClosed] = useState(false);
  // The dataset on which that checkpoint was last filled in.
  const filledOn = useRef("");
  // A checkpoint handed over from the Training page: its model is on the list once the dataset
  // to evaluate on is chosen, which only the user can say. The newest of this and a fault studio
  // request (below) fills the steps in: this hook stands first, so a new request ends it before
  // the request's own effect runs.
  const handed = useHandedOver("experiment", {
    profileId,
    chooseServer: choose(setProfileId),
    starts: () => {
      setPlanClosed(plan !== null);
      setWanted(null);
      if (!studioAsk.isOpen()) return;
      changed();
      studioAsk.finish();
    },
    taken: () => studioAsk.isOpen(),
    ready: (wanted) =>
      scenesRead && models.some((entry) => entry.plugin === wanted.plugin && entry.key === wanted.model),
    fill: (wanted) => {
      changed();
      filledOn.current = datasetKey;
      if (ownCode) chooseCode(null);
      setModelId(`${wanted.plugin}/${wanted.model}`);
      setTrustPickle(false);
      setCheckpoint(wanted.checkpoint);
      setPluginPython(wanted.pluginPython || pythonDefault);
      // Check plan would hold this checkpoint to the config an opened file names.
      if (baseSha256 !== null) {
        setBaseSha256(null);
        setConfigLeftOut(fileName);
      }
    },
    // Choosing another dataset empties the model; on the same one only the user does.
    emptied: () => modelId === "" && datasetKey !== filledOn.current,
  });

  const chooseRepair = choose(setRepairFields);
  const setOption = (at: number, part: Partial<RepairFields["options"][number]>) =>
    chooseRepair({
      ...repairFields,
      options: repairFields.options.map((row, index) => (index === at ? { ...row, ...part } : row)),
    });

  // The screen stays mounted, so a server saved or removed under Servers meanwhile is followed.
  // Another server is chosen, and with it read over SSH, only once this screen is in front again.
  useEffect(() => {
    const updated = (event: Event) => {
      const next = (event as CustomEvent<{ profiles?: ServerEntry[] }>).detail?.profiles;
      if (next) setProfiles(next);
    };
    window.addEventListener("coperceive-hpc-profiles-updated", updated);
    void listServerProfiles()
      .then((loaded) => setProfiles((current) => (current.length > 0 ? current : loaded)))
      .catch((e) => setError(errorText(e)));
    return () => window.removeEventListener("coperceive-hpc-profiles-updated", updated);
  }, []);
  // While no server is listed there is none to choose, and a failed read's error stays. A server
  // that a checkpoint handed over above chose in the same moment stays too.
  useEffect(() => {
    const listed = (id: string) => profiles.some((entry) => entry.id === id);
    if (!inFront || profiles.length === 0 || listed(profileId)) return;
    changed();
    setWanted(null);
    setProfileId((chosen) => (listed(chosen) ? chosen : profiles[0].id));
    // The steps filled in from a fault studio request were for the server that is gone.
    if (askOpen && askPlaced && askTaken.current === ask) studioAsk.finish();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profiles, inFront]);

  // A server's default plugin interpreter, read once per server; the choices start empty.
  useEffect(() => {
    if (!profileId) return;
    let current = true;
    setDatasetKey("");
    setSplitName("");
    setModelId("");
    setPresetId("");
    setOwnCode(null);
    codeChosen.current = false;
    const starts = (interpreter: string) => {
      if (!current) return;
      setPythonDefault(interpreter);
      // Code chosen before this answer keeps the field empty: its recorded interpreter runs it.
      if (!codeChosen.current) setPluginPython(interpreter);
    };
    void getPluginPythonSetting(profileId)
      .then((value) => starts(typeof value === "string" ? value : ""))
      .catch(() => starts(""));
    return () => {
      current = false;
    };
  }, [profileId]);

  // A server's model list, read once per server, and again on "Look again" while it has no model
  // or lacks the one a fault studio request asks for.
  useEffect(() => {
    if (!profileId) return;
    let current = true;
    setPipelines(null);
    setModelsError("");
    void listPipelineOptions(profileId)
      .then((listed) => {
        if (current) setPipelines(listed);
      })
      .catch((e) => {
        if (!current) return;
        setPipelines([]);
        setModelsError(errorSentence(e));
        setError(errorText(e));
      });
    return () => {
      current = false;
    };
  }, [profileId, modelsRead]);

  // Its evaluation presets, read likewise: again while they could not be read.
  useEffect(() => {
    if (!profileId) return;
    let current = true;
    setPresets(null);
    void listEvalPresets(profileId)
      .then((listed) => {
        if (current) setPresets(listed);
      })
      .catch((e) => {
        if (current) setPresets({ presets: [], unavailable: errorText(e) });
      });
    return () => {
      current = false;
    };
  }, [profileId, presetsRead]);

  // The chosen split's prepared scenes, read from the cluster (read-only `dataset status`).
  useEffect(() => {
    setSelected(new Set());
    if (!profile || !dataset || !split) {
      setScenes({ state: "idle" });
      return;
    }
    let current = true;
    const place = placeKey({ profileId, datasetKey, splitName });
    setScenes({ state: "loading" });
    void datasetStatus(profile.id, {
      adapter: dataset.adapter,
      rawRoot: dataset.rawRoot,
      split: split.split,
      cacheRelative: split.index.cache.relative_path,
    })
      .then((status) => {
        if (!current) return;
        const found = experimentScenes(profile.profile.results_root, split.index, status.scenes);
        if ("error" in found) {
          setScenes({ state: "error", message: found.error });
        } else {
          setScenes({ state: "ready", place, ...found });
          setSelected(new Set(found.sceneIds));
        }
      })
      .catch((e) => {
        if (current) setScenes({ state: "error", message: errorText(e) });
      });
    return () => {
      current = false;
    };
    // The split object is rebuilt each render; its identity is the profile, dataset and split.
    // "Look again" (indexRead) and a fault studio request read them again: scenes may have been
    // prepared meanwhile.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profileId, datasetKey, splitName, ask, indexRead]);

  // A request of the viewer's fault studio fills the steps in as the user would, in order: the
  // faults and the server now, the dataset and split once that server is chosen (after the
  // effect above that clears them), the one scene and the model once both lists are read.
  useEffect(() => {
    // Once per request: a list of servers that changes later leaves what the user went on with.
    if (!ask || !askOpen || profiles.length === 0 || askTaken.current === ask) return;
    askTaken.current = ask;
    const { request, dataset: open } = ask;
    changed();
    setWanted(null);
    setWithFaults(request.spec !== null);
    setFaultText(request.spec ?? "");
    setRepairFields({ name: request.repair ?? "", options: [] });
    const asked = askedModel(request);
    const found = findIndexedScene(profiles.map((entry) => entry.id), request.scene_id, open);
    // Loading pickled objects runs code, and so does registered code. That consent was given for
    // one model on one server: it stays for the clean job after the faulted one, and never passes
    // to another model.
    const sameModel = !("error" in found) && found.profileId === profileId && asked !== "" && asked === modelId;
    if (!sameModel) {
      setTrustPickle(false);
      if (ownCode) {
        chooseCode(null);
        setCodeLeftOut(true);
      }
    }
    // The config overrides stay in their rows, and their check is asked for again. The config an
    // opened file names goes: Check plan would hold the studio's model to that file's checkpoint.
    setPassed(null);
    if (baseSha256 !== null) {
      setBaseSha256(null);
      setConfigLeftOut(fileName);
    }
    setModelId("");
    setAskNote("error" in found ? found.error : "");
    setAskPlaced(!("error" in found));
    if ("error" in found) return;
    setProfileId(found.profileId);
    setWanted({ ...found, sceneId: request.scene_id, modelId: asked });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ask, profiles]);
  useEffect(() => {
    if (!wanted || wanted.profileId !== profileId) return;
    setDatasetKey(wanted.datasetKey);
    setSplitName(wanted.splitName);
  }, [wanted, profileId]);
  useEffect(() => {
    if (!wanted || scenes.state !== "ready" || scenes.place !== placeKey(wanted) || pipelines === null) return;
    const ready = scenes.sceneIds.includes(wanted.sceneId);
    const listed = models.some((entry) => `${entry.plugin}/${entry.key}` === wanted.modelId);
    setSelected(new Set(ready ? [wanted.sceneId] : []));
    if (listed) setModelId(wanted.modelId);
    const notes = [
      ready ? "" : "This scene is not prepared on the cluster: prepare it in the dataset view, then choose Look again in step 2.",
      listed || wanted.modelId === ""
        ? ""
        : modelsError
          ? `The cluster's model list could not be read, so the model ${wanted.modelId} is not chosen: choose Look again in step 2.`
          : `The cluster's list has no model ${wanted.modelId}: choose another below, or install it there and choose Look again in step 2.`,
    ];
    setAskNote(notes.filter(Boolean).join(" "));
    setWanted(null);
  }, [wanted, scenes, pipelines, models, modelsError]);

  // "Look again": datasets and scenes always, the models while there are none or the one a request
  // still asks for is not listed, the presets while there are none.
  const lookAgain = () => {
    // An open fault studio request keeps its one scene, and gets what was missing before.
    const again =
      ask && askOpen && askPlaced
        ? (wanted ?? { profileId, datasetKey, splitName, sceneId: ask.request.scene_id, modelId: modelId || askedModel(ask.request) })
        : null;
    changed();
    setWanted(again);
    setIndexRead((count) => count + 1);
    if (split) setScenes({ state: "loading" });
    const listed = zooModelGroups(pipelines ?? []).flatMap((group) => group.models);
    const missing =
      again !== null && again.modelId !== "" && !listed.some((entry) => `${entry.plugin}/${entry.key}` === again.modelId);
    if (pipelines !== null && (listed.length === 0 || missing)) {
      setPipelines(null);
      setModelsRead((count) => count + 1);
    }
    if (presets?.unavailable) setPresetsRead((count) => count + 1);
  };

  const checkPlan = async () => {
    if (!profile || !choices) return;
    const input = experimentInput(choices);
    if ("error" in input) {
      setError(input.error);
      return;
    }
    if (needsOverridesCheck(choices) && diff === null) {
      setError("Check the config overrides on the cluster first (Check overrides on the cluster…, in their step).");
      return;
    }
    changed();
    const mine = generation.current;
    const made = { profileId: profile.id, serverName: profile.profile.name, choices };
    setBusy("check");
    try {
      const experiment = await experimentPlanRequest(made.profileId, input);
      const built = await buildRunPlan(made.profileId, experiment.request);
      if (generation.current !== mine) return;
      setChecked({ ...made, mapped: experiment });
      setPlan(built);
      setWalltime(defaultWalltime(built));
    } catch (e) {
      if (generation.current === mine) setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  /** The choices as the input of the overrides check, or the reason they are not ready. */
  const inputToCheck = () => {
    const input = choices ? experimentInput(choices) : { error: "Choose the scenes and the model first." };
    if ("error" in input) throw new Error(input.error);
    return input;
  };

  const runOverridesCheck = async (command: string) => {
    const input = inputToCheck();
    const mine = generation.current;
    const check = await overridesCheckRun(profileId, input, manifest, command);
    // A fault studio request filled the steps in meanwhile: it goes on, and asks for a new check.
    if (generation.current !== mine) return;
    changed();
    setPassed({
      key: overridesCheckKey(profileId, manifest, input),
      lines: diffLines(check.answer),
      base_sha256: check.base_sha256,
    });
  };

  const prepareSubmission = async () => {
    if (!checked || !plan) return;
    const problem = walltimeProblem(walltime, plan);
    if (problem) {
      setError(problem);
      return;
    }
    const mine = generation.current;
    const options = submitOptions();
    setBusy("prepare");
    setError("");
    try {
      const saved = plan.saved_path ? plan : await saveRunPlan(checked.profileId, plan, checked.mapped.request);
      if (generation.current !== mine) return;
      setPlan(saved);
      const shown = await previewSubmission(checked.profileId, saved.id, options);
      if (generation.current === mine) setPreview(shown);
    } catch (e) {
      if (generation.current === mine) setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  const submitOptions = () => ({
    walltime: walltime.trim(),
    cpus_per_task: null,
    account: null,
    qos: null,
    gres: checked?.mapped.gres ?? null,
    constraint: checked?.mapped.constraint ?? null,
  });

  // Runs only from the confirmation dialog, for the script it showed; a refusal keeps it open.
  const submit = async (shown: SubmissionPreview) => {
    if (!checked || !plan) {
      throw new Error(
        "Nothing was submitted: this page no longer holds the server or the plan this script was made for. Check the plan again.",
      );
    }
    try {
      const { profileId: server, serverName } = checked;
      const result = await submitRunPlan(server, plan.id, submitOptions(), shown.preview_hash, true);
      const repaired = readRepair(checked.choices.repair);
      const asked = ask && submittedAsk(ask.request, checked.choices, repaired && "error" in repaired ? null : repaired);
      const outcome = { state: result.state, queue_reason: result.queue_reason, exit_code: null, read_at: Date.now(), followed: true };
      const readFrom = { profile_id: server, cache: checked.choices.sceneFolder };
      const studio = asked ? { ...asked, dataset: readFrom, job_id: result.job_id, plan_id: plan.id, server_name: serverName, ...outcome } : null;
      setSubmitted((jobs) => [{ outcome: result, plan, walltime: shown.walltime, profileId: server, serverName, studio }, ...jobs]);
      setConfirming(null);
      // A request that came while this job was being sent is not done.
      if (studioAsk.current() === ask) studioAsk.finish();
    } catch (e) {
      throw new Error(errorText(e), { cause: e });
    }
  };

  usePageHeader("experiment", {
    meta: profile
      ? `Build an experiment on ${profile.profile.name} · nothing is submitted until you confirm it`
      : "Build an experiment on one of your servers",
  });

  // The dialog states the choices the plan was made from, never the ones on screen, with the
  // check its config overrides passed and the registered code of the script it shows.
  const facts = checked
    ? confirmationFacts(
        checked.choices,
        checked.mapped.notes,
        checked.mapped.overrides_check,
        confirming?.code,
        confirming?.job_spec,
      )
    : [];
  const scenesNote = withFaults ? agentScenesNote(faultText, sceneIds.length) : null;
  const configLeftOutText = configLeftOut
    ? `The config that ${configLeftOut} names is left out: Check plan takes a checkpoint with any config. To hold this job to that config, open the file again.`
    : "";
  // What a training's checkpoint does not bring and this screen still holds, has left out or closed.
  const besideHanded = [
    scenes.state === "ready" && sceneIds.length < scenes.sceneIds.length
      ? `Step 3 has ${sceneIds.length} of ${scenes.sceneIds.length} prepared scenes ticked: the job runs and scores only those unless you tick more.`
      : "",
    overrides.length > 0
      ? "The config overrides of step 6 do not come from the training: this job has them too, after a new check on the cluster, unless you remove them."
      : "",
    withFaults
      ? "The faults of step 8 do not come from the training: this job has them too unless you turn them off."
      : "",
    configLeftOutText,
    planClosed && handed?.filled ? replacedText(null) : "",
  ].filter(Boolean);
  // What a fault studio request does not name and this screen still holds or has left out.
  const besideAsk = [
    overrides.length > 0
      ? "The config overrides of step 6 are not from the fault studio: this job has them too, after a new check on the cluster, unless you remove them."
      : "",
    configLeftOutText,
    ownCode ? `The job also imports the registered code chosen here, commit ${ownCode.commit}.` : "",
    codeLeftOut
      ? "The registered code chosen before is left out: it stays only for a request that names the same model on the same server. If this job needs it, choose Use this code again under Bring your own model."
      : "",
  ].filter(Boolean);
  const datasetName = dataset ? `${dataset.adapter} · ${dataset.rawRoot}` : "";
  const sceneValue =
    scenes.state === "ready" ? `${sceneIds.length} of ${scenes.sceneIds.length} prepared scenes` : "";

  return (
    <div style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0, fontSize: "13px" }}>
      <PageLayout
        inspectorLabel="Experiment"
        inspector={
          profiles.length === 0 ? null : (
            <InspectorSection title="Experiment">
              <dl className="c-pairs">
                <dt>Server</dt>
                <dd>{profile?.profile.name ?? "—"}</dd>
                <dt>Dataset</dt>
                <dd className="c-mono">{datasetName || "—"}</dd>
                <dt>Scenes</dt>
                <dd>{sceneValue || "—"}</dd>
                <dt>Model</dt>
                <dd>{model ? model.zoo.title : "—"}</dd>
                <dt>Config overrides</dt>
                <dd>{overridesWords}</dd>
                <dt>Evaluation preset</dt>
                <dd className={preset ? "c-mono" : undefined}>{preset ? preset.id : "None"}</dd>
                <dt>Faults</dt>
                <dd>{fault && !("error" in fault) ? faultSummary(fault) : "None"}</dd>
                {withFaults ? (
                  <>
                    <dt>Repair</dt>
                    <dd>{chosenRepair ? chosenRepair.name : "None"}</dd>
                  </>
                ) : null}
              </dl>
            </InspectorSection>
          )
        }
      >
        <div className="c-steps">
          <HandedOverNote
            page="experiment"
            handed={handed}
            next="Choose the dataset and scenes to evaluate on: the model and checkpoint are then filled in. A model this page does not list can be evaluated in New evaluation."
            also={besideHanded.join(" ")}
          />
          {error ? (
            <div role="alert" className="c-banner is-danger" style={{ margin: "0 0 12px" }}>
              {error}
            </div>
          ) : null}
          {ask && askOpen ? (
            <div role="status" aria-label="From the fault studio" className="c-banner" style={{ margin: "0 0 12px", overflowWrap: "anywhere" }}>
              <strong>{ask.request.spec === null ? "Clean run" : "Faulted run"} from the fault studio</strong>, scene{" "}
              <span className="c-mono">{ask.request.scene_id}</span>.{" "}
              {askPlaced ? "The steps below are filled in from it." : "The app does not choose its dataset."} Enter the
              checkpoint if the model takes one, go through the steps, then choose Check plan. Nothing is submitted until
              you confirm the job script.{askNote ? ` ${askNote}` : ""}
              {besideAsk.map((text) => ` ${text}`)}
            </div>
          ) : null}
          {profiles.length === 0 ? (
            <p className="c-page-note" style={{ padding: "12px 0" }}>
              Add a server first in Servers, then come back to build an experiment.
            </p>
          ) : (
            <>
              <OpenExperimentFile
                onFill={(found, name) => {
                  chooseOverrides(found.rows, found.baseSha256);
                  setFileName(name);
                  setConfigLeftOut("");
                }}
              />

              <Step index={1} title="Server" value={profile?.profile.name ?? ""} done={Boolean(profile)} open>
                <select
                  aria-label="Server"
                  className="c-select"
                  value={profileId}
                  onChange={(event) => {
                    changedPlace();
                    setProfileId(event.target.value);
                  }}
                >
                  {profiles.map((entry) => (
                    <option key={entry.id} value={entry.id}>
                      {entry.profile.name}
                    </option>
                  ))}
                </select>
              </Step>

              <Step index={2} title="Dataset and split" value={datasetName} done={Boolean(split)} open={Boolean(profile)}>
                {datasets.length === 0 ? (
                  <span className="c-step-note">
                    No dataset of this server is indexed in this app yet. Open the dataset&apos;s folder
                    under Servers, so that the app indexes its scenes, then choose Look again.
                  </span>
                ) : (
                  <>
                    <select
                      aria-label="Dataset"
                      className="c-select"
                      value={datasetKey}
                      onChange={(event) => {
                        changedPlace();
                        setDatasetKey(event.target.value);
                        const next = datasets.find((entry) => `${entry.adapter}|${entry.rawRoot}` === event.target.value);
                        setSplitName(next?.splits.length === 1 ? (next.splits[0].split ?? "all") : "");
                        setModelId("");
                      }}
                    >
                      <option value="">Choose a dataset…</option>
                      {datasets.map((entry) => (
                        <option key={`${entry.adapter}|${entry.rawRoot}`} value={`${entry.adapter}|${entry.rawRoot}`}>
                          {entry.adapter} · {entry.rawRoot}
                        </option>
                      ))}
                    </select>
                    {dataset ? (
                      <select
                        aria-label="Split"
                        className="c-select"
                        value={splitName}
                        onChange={(event) => {
                          changedPlace();
                          setSplitName(event.target.value);
                        }}
                      >
                        <option value="">Choose a split…</option>
                        {dataset.splits.map((entry) => (
                          <option key={entry.split ?? "all"} value={entry.split ?? "all"}>
                            {entry.split ?? "all"} ({entry.index.scene_count} scenes indexed)
                          </option>
                        ))}
                      </select>
                    ) : null}
                  </>
                )}
                <button type="button" className="c-secondary" onClick={lookAgain}>
                  Look again
                </button>
              </Step>

              <Step index={3} title="Scenes" value={sceneValue} done={sceneIds.length > 0} open={Boolean(split)}>
                {scenes.state === "loading" ? <span className="c-step-note">Reading the prepared scenes…</span> : null}
                {scenes.state === "error" ? (
                  <span role="alert" className="c-step-note">
                    {scenes.message}
                  </span>
                ) : null}
                {scenes.state === "ready" ? (
                  <fieldset style={{ border: "none", margin: 0, padding: 0, maxHeight: "12rem", overflow: "auto" }}>
                    <legend className="c-step-note">
                      The prepared scenes of this split. The job runs and scores the ones you keep ticked.
                    </legend>
                    {scenes.sceneIds.map((id) => (
                      <label key={id} style={{ display: "flex", gap: "6px", alignItems: "center" }}>
                        <input
                          type="checkbox"
                          checked={selected.has(id)}
                          onChange={(event) => {
                            changedPlace();
                            const next = new Set(selected);
                            if (event.target.checked) next.add(id);
                            else next.delete(id);
                            setSelected(next);
                          }}
                        />
                        <span className="c-mono">{id}</span>
                      </label>
                    ))}
                  </fieldset>
                ) : null}
                {scenesNote ? <span className="c-step-note">{scenesNote}</span> : null}
              </Step>

              <Step index={4} title="Model" value={model?.zoo.title ?? ""} done={Boolean(model)} open={sceneIds.length > 0}>
                {pipelines === null ? <span className="c-step-note">Reading the cluster&apos;s model list…</span> : null}
                {modelsError ? (
                  <span className="c-step-note">
                    The cluster&apos;s model list could not be read: {modelsError} Choose Look again in step 2.
                  </span>
                ) : null}
                {pipelines !== null && groups.length === 0 && !modelsError ? (
                  <span className="c-step-note">
                    The app found no model on this server that says what it was trained on. Test the
                    connection under Servers. On the cluster, update coperceive and install a model
                    plugin that lists such models, for example OpenCOOD&apos;s. Then choose Look again
                    in step 2. Models that do not say it are run from New evaluation.
                  </span>
                ) : null}
                {groups.length > 0 ? (
                  <select
                    aria-label="Model"
                    className="c-select"
                    value={modelId}
                    onChange={(event) => {
                      changed();
                      setModelId(event.target.value);
                      setTrustPickle(false);
                    }}
                  >
                    <option value="">Choose a model…</option>
                    {groups.map((group) => (
                      <optgroup
                        key={group.dataset}
                        label={`Trained on ${group.dataset}${group.dataset === dataset?.adapter ? " (the scenes' dataset)" : ""}`}
                      >
                        {group.models.map((entry) => (
                          <option key={`${entry.plugin}/${entry.key}`} value={`${entry.plugin}/${entry.key}`}>
                            {entry.zoo.title} · {entry.zoo.fusion} fusion
                          </option>
                        ))}
                      </optgroup>
                    ))}
                  </select>
                ) : null}
                {model ? (
                  <span className="c-step-note">
                    {model.plugin} model {model.key}: {model.zoo.method}, {model.zoo.modalities.join(", ") || "no modality listed"}.
                    {model.zoo.dataset !== dataset?.adapter
                      ? ` It was trained on ${model.zoo.dataset}, not on ${dataset?.adapter}: the results are not in-domain.`
                      : ""}
                  </span>
                ) : null}
              </Step>

              {profile ? (
                <OwnModels
                  key={profile.id}
                  server={{ id: profile.id, name: profile.profile.name }}
                  use={takesCode ? { choice: ownCode, onChoose: chooseCode } : null}
                />
              ) : null}

              <Step
                index={5}
                title="Checkpoint"
                value={takesCheckpoint ? checkpoint.trim() : model ? "not used" : ""}
                done={Boolean(model) && (!takesCheckpoint || checkpoint.trim() !== "")}
                open={Boolean(model)}
              >
                {takesCheckpoint ? (
                  <>
                    <label style={label} htmlFor="experiment-checkpoint">
                      Checkpoint file on the cluster
                    </label>
                    <IdentifierInput
                      id="experiment-checkpoint"
                      className="c-path-input"
                      value={checkpoint}
                      placeholder="/data/checkpoints/model.zip"
                      onChange={(event) => choose(setCheckpoint)(event.target.value)}
                    />
                  </>
                ) : (
                  <span className="c-step-note">This model takes no checkpoint file.</span>
                )}
                {takesPickle ? (
                  <label style={{ display: "flex", gap: "6px", alignItems: "flex-start", marginTop: "0.4rem" }}>
                    <input
                      type="checkbox"
                      checked={trustPickle}
                      onChange={(event) => choose(setTrustPickle)(event.target.checked)}
                    />
                    <span>
                      Load the checkpoint&apos;s pickled objects ({TRUST_PICKLE_OPTION}=true). An older
                      torch needs it for some checkpoints; their pickled objects run as code, so use it
                      only for a checkpoint you trust. Off by default.
                    </span>
                  </label>
                ) : null}
                <label style={label} htmlFor="experiment-plugin-python">
                  Plugin interpreter (optional)
                </label>
                <IdentifierInput
                  id="experiment-plugin-python"
                  className="c-path-input"
                  value={pluginPython}
                  placeholder={code ? "the one recorded with the clone" : "from the model's manifest"}
                  onChange={(event) => choose(setPluginPython)(event.target.value)}
                />
              </Step>

              <Step
                index={6}
                title="Config overrides (optional)"
                value={overrides.length > 0 ? `${overrides.length} given` : model ? overridesWords.toLowerCase() : ""}
                done={
                  Boolean(model) &&
                  ((overrides.length === 0 && !needsOverridesCheck(overrideChoices)) || (diff !== null && !wrongConfig))
                }
                open={Boolean(model)}
              >
                <ConfigOverrides
                  rows={overrides}
                  baseSha256={baseSha256}
                  fileName={fileName}
                  read={readOverrides(overrides)}
                  takesOverrides={modelTakes(model, OVERRIDES_OPTION)}
                  serverName={profile?.profile.name ?? ""}
                  ownCode={code !== null}
                  onChange={(rows) => chooseOverrides(rows)}
                  onAnyConfig={() => choose(setBaseSha256)(null)}
                  diff={diff}
                  otherConfig={wrongConfig}
                  askCommand={async () => overridesCheckCommand(profileId, inputToCheck(), manifest)}
                  runCheck={runOverridesCheck}
                />
              </Step>

              <Step
                index={7}
                title="Evaluation"
                value={preset ? preset.id : model ? "no preset" : ""}
                done={Boolean(model)}
                open={Boolean(model)}
              >
                <label style={label} htmlFor="experiment-preset">
                  Evaluation preset
                </label>
                <select
                  id="experiment-preset"
                  className="c-select"
                  value={preset ? preset.id : ""}
                  disabled={presets === null}
                  onChange={(event) => choose(setPresetId)(event.target.value)}
                >
                  <option value="">{presets === null ? "Reading the cluster's presets…" : "None: scored under the AP protocol alone"}</option>
                  {fittingPresets.map((entry) => (
                    <option key={entry.id} value={entry.id}>
                      {evalPresetOptionLabel(entry)}
                    </option>
                  ))}
                </select>
                {presets?.unavailable ? (
                  <span className="c-step-note">{presets.unavailable} Look again in step 2 reads the presets again.</span>
                ) : null}
                <span className="c-step-note">
                  The job always scores the run after the model has finished, under the default AP
                  protocol (OpenCOOD-style). For the legacy protocol of v0.1.1, use New evaluation.
                </span>
              </Step>

              <Step
                index={8}
                title="Faults"
                value={withFaults ? "from a fault spec coperceive wrote" : model ? "none" : ""}
                done={Boolean(model) && (!withFaults || (fault !== null && !("error" in fault) && !repairProblem))}
                open={Boolean(model)}
              >
                <label style={{ display: "flex", gap: "6px", alignItems: "center" }}>
                  <input
                    type="checkbox"
                    checked={withFaults}
                    onChange={(event) => choose(setWithFaults)(event.target.checked)}
                  />
                  Inject the faults of a recorded fault spec
                </label>
                {withFaults ? (
                  <>
                    <label style={label} htmlFor="experiment-faults">
                      Fault spec text (from the viewer&apos;s fault studio, or a capsule&apos;s job.perturbation)
                    </label>
                    <textarea
                      id="experiment-faults"
                      className="c-path-input"
                      rows={3}
                      spellCheck={false}
                      autoCapitalize="off"
                      autoCorrect="off"
                      value={faultText}
                      aria-describedby="experiment-faults-help"
                      onChange={(event) => choose(setFaultText)(event.target.value)}
                    />
                    <span id="experiment-faults-help" className="c-step-note">
                      Leave or paste the text exactly as coperceive wrote it: the app passes it to
                      the job unchanged and refuses a text that is not coperceive&apos;s own.
                      {fault ? ` ${"error" in fault ? fault.error : faultSummary(fault)}` : ""}
                    </span>
                    <label style={label} htmlFor="experiment-repair">
                      Repair method (optional)
                    </label>
                    <IdentifierInput
                      id="experiment-repair"
                      className="c-path-input"
                      list="experiment-repair-names"
                      value={repairFields.name}
                      placeholder={`none, or for example ${BUILTIN_REPAIR}`}
                      aria-describedby="experiment-repair-help"
                      onChange={(event) => chooseRepair({ ...repairFields, name: event.target.value })}
                    />
                    <datalist id="experiment-repair-names">
                      <option value={BUILTIN_REPAIR} />
                    </datalist>
                    {repairFields.options.map((row, at) => (
                      <div
                        key={at}
                        role="group"
                        aria-label={`Repair option ${at + 1}`}
                        style={{ display: "flex", gap: "6px", marginTop: "0.3rem" }}
                      >
                        <IdentifierInput
                          className="c-path-input"
                          aria-label={`Repair option ${at + 1} name`}
                          value={row.name}
                          placeholder="name, for example cell_m"
                          onChange={(event) => setOption(at, { name: event.target.value })}
                        />
                        <IdentifierInput
                          className="c-path-input"
                          aria-label={`Repair option ${at + 1} value`}
                          value={row.value}
                          placeholder="value, for example 0.5"
                          onChange={(event) => setOption(at, { value: event.target.value })}
                        />
                        <button
                          type="button"
                          className="c-secondary"
                          aria-label={`Remove repair option ${at + 1}`}
                          onClick={() =>
                            chooseRepair({ ...repairFields, options: repairFields.options.filter((_, index) => index !== at) })
                          }
                        >
                          Remove
                        </button>
                      </div>
                    ))}
                    <button
                      type="button"
                      className="c-secondary"
                      style={{ marginTop: "0.3rem" }}
                      onClick={() =>
                        chooseRepair({ ...repairFields, options: [...repairFields.options, { name: "", value: "" }] })
                      }
                    >
                      Add repair option
                    </button>
                    <span id="experiment-repair-help" className="c-step-note">
                      Corrects the faulted poses before the model sees them. Empty means no repair.
                      {` ${BUILTIN_REPAIR}`} is built in (Coperceive&apos;s own LiDAR grid search). A method
                      from an installed package runs inside coperceive on the cluster: name only one
                      you trust. Check plan asks the cluster&apos;s coperceive for the method and has it check
                      the options. Whether the method and the faults fit the model is checked when
                      the job starts.
                      {repairProblem ? ` ${repairProblem}` : chosenRepair ? ` ${repairSummary(chosenRepair)}.` : ""}
                    </span>
                  </>
                ) : null}
              </Step>

              <Step index={9} title="Resources (optional)" value={gres || constraint ? `${gres} ${constraint}`.trim() : ""} done={Boolean(model)} open={Boolean(model)}>
                <label style={label} htmlFor="experiment-gres">
                  GPU request
                </label>
                <IdentifierInput
                  id="experiment-gres"
                  className="c-path-input"
                  value={gres}
                  placeholder="the server's default, for example gpu:typea:1"
                  onChange={(event) => choose(setGres)(event.target.value)}
                />
                <label style={label} htmlFor="experiment-constraint">
                  Node features
                </label>
                <IdentifierInput
                  id="experiment-constraint"
                  className="c-path-input"
                  value={constraint}
                  placeholder="the model's own setting, for example feata|featb"
                  onChange={(event) => choose(setConstraint)(event.target.value)}
                />
              </Step>

              <div style={{ marginTop: "0.75rem" }}>
                <button
                  type="button"
                  className="c-primary-wide is-blue"
                  disabled={busy !== null || !choices || !model}
                  onClick={() => void checkPlan()}
                >
                  {busy === "check" ? "Checking…" : "Check plan"}
                </button>
              </div>

              {plan && checked ? (
                <section aria-label="Plan" style={{ marginTop: "0.9rem" }}>
                  <h4 style={{ margin: "0 0 0.25rem", fontSize: "0.95rem" }}>Plan checks</h4>
                  <ul style={list}>
                    {plan.checks.map((check) => (
                      <li key={check.name}>
                        <span aria-hidden="true">{checkWord(check) === "Passed" ? "✓ " : "! "}</span>
                        <strong>{checkWord(check)}:</strong> {check.label}: {check.detail}
                        {!check.ok && check.hint ? ` ${check.hint}` : ""}
                      </li>
                    ))}
                  </ul>
                  <h4 style={{ margin: "0.5rem 0 0.25rem", fontSize: "0.95rem" }}>Notes</h4>
                  {checked.mapped.notes.length === 0 ? (
                    <p className="c-step-note">
                      None: the experiment built here states no hash or size of the checkpoint. They
                      are not checked before the run; the run&apos;s capsule records them.
                    </p>
                  ) : (
                    <ul style={list} aria-label="Plan notes">
                      {checked.mapped.notes.map((note) => (
                        <li key={note}>{note}.</li>
                      ))}
                    </ul>
                  )}
                  <label style={label} htmlFor="experiment-walltime">
                    Walltime
                  </label>
                  <IdentifierInput
                    id="experiment-walltime"
                    className="c-path-input"
                    value={walltime}
                    placeholder="HH:MM:SS"
                    disabled={busy !== null}
                    onChange={(event) => {
                      setPreview(null);
                      setWalltime(event.target.value);
                    }}
                  />
                  <span className="c-step-note">
                    {plan.time_estimate
                      ? `coperceive model run --slurm estimates ${plan.time_estimate} for the selected scenes.`
                      : "No estimate: enter a walltime."}
                  </span>
                  <div style={{ marginTop: "0.6rem" }}>
                    <button type="button" className="c-secondary" disabled={busy !== null} onClick={() => void prepareSubmission()}>
                      {busy === "prepare" ? "Preparing…" : "Save plan and show the job script"}
                    </button>
                  </div>
                </section>
              ) : null}

              {preview && plan ? (
                <section aria-label="Job script" style={{ marginTop: "0.9rem" }}>
                  <p className="c-step-note">
                    Saved to {plan.saved_path ?? "the cluster"}. Nothing was submitted. {submissionSummary(preview)}
                    {preview.job_spec_note ? `. ${preview.job_spec_note}` : null}
                  </p>
                  <pre className="c-script" aria-label="Experiment job script">
                    {preview.script}
                  </pre>
                  <button
                    type="button"
                    className="c-primary-wide is-blue"
                    onClick={(event) => {
                      event.currentTarget.focus();
                      setConfirming(preview);
                    }}
                  >
                    Submit job…
                  </button>
                  {confirming && checked ? (
                    <ConfirmCommandDialog
                      title="Submit this experiment?"
                      serverName={checked.serverName}
                      effect={`this sends the script below to the scheduler as one batch job named ${confirming.job_name}`}
                      details={
                        <>
                          <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
                            <li>{submissionSummary(confirming)}</li>
                            {facts.map((fact) => (
                              <li key={fact}>{fact}</li>
                            ))}
                          </ul>
                          <JobSpecDetails preview={confirming} />
                        </>
                      }
                      command={{ state: "ready", text: confirming.script }}
                      commandLabel="Job script"
                      confirmLabel="Submit job"
                      busyLabel="Submitting…"
                      sameRun={() =>
                        sameRunNote({
                          profileId: checked.profileId,
                          serverName: checked.serverName,
                          jobName: confirming.job_name,
                          submittedAs: submitted.find(
                            (job) => job.profileId === checked.profileId && job.plan.id === confirming.plan_id,
                          )?.outcome.job_id,
                        })
                      }
                      onConfirm={() => submit(confirming)}
                      onCancel={() => setConfirming(null)}
                    />
                  ) : null}
                </section>
              ) : null}
            </>
          )}

          {/* Also with no server left: the jobs are followed as long as this screen is mounted. */}
          {submitted.map((job) => (
            <div
              key={`${job.profileId}|${job.outcome.job_id}`}
              className="c-banner"
              role="status"
              style={{ marginTop: "0.75rem" }}
            >
              Submitted as job <strong>{job.outcome.job_id}</strong>: {jobStateLabel(job.outcome)}
              <JobWatch
                profileId={job.profileId}
                planId={job.plan.id}
                initialOutcome={job.outcome}
                evalProtocol={job.plan.eval_protocol}
                evalPreset={job.plan.eval_preset}
                builtin
                evaluate
                serverName={job.serverName}
                timeLimit={job.walltime}
                studio={job.studio}
                section="experiment"
              />
            </div>
          ))}
        </div>
      </PageLayout>
    </div>
  );
}
