// SPDX-License-Identifier: Apache-2.0
/**
 * "New evaluation" panel: choose a saved server profile and a pipeline, fill its
 * typed arguments, pick a checkpoint and a test split, run light login-node
 * checks, and review the full argv plus the rendered contract-check script.
 *
 * Nothing is submitted from this panel. The plan is saved under the profile's
 * results_root; the next step submits it after the user has seen the script.
 */
import { useEffect, useRef, useState } from "react";
import type React from "react";
import IdentifierInput from "./IdentifierInput";
import JobWatch from "./JobWatch";
import {
  buildRunPlan,
  EVAL_PRESETS_OUTSIDE_DESKTOP,
  getPluginPythonSetting,
  listEvalPresets,
  listPipelineOptions,
  listServerProfiles,
  previewSubmission,
  readCustomPipeline,
  saveRunPlan,
  submitRunPlan,
} from "./local";
import {
  environmentLabel,
  type EnvironmentKind,
  type EnvironmentSetup,
  type ServerEntry,
} from "./hpc";
import {
  builtinPlanInputProblem,
  collectValues,
  emptyEnvironmentOverride,
  environmentSummary,
  formatArgv,
  initialArgumentForm,
  planIsSaveable,
  defaultWalltime,
  walltimeProblem,
  artifactFingerprintText,
  pipelineNeedsCheckpoint,
  pipelineNeedsCkptRoot,
  pipelineNeedsRawRoot,
  pipelineNeedsSplit,
  EVAL_PROTOCOL_CHOICES,
  DEFAULT_EVAL_PROTOCOL,
  evalProtocolLabel,
  chosenEvalPreset,
  evalPresetFitsProtocol,
  evalPresetLabel,
  evalPresetOptionLabel,
  type CodeChoice,
  type EvalPresetChoices,
  type EvalProtocol,
  pluginPythonLabel,
  pluginPythonProblem,
  checkWord,
  planChecksWord,
  planSummary,
  jobStateLabel,
  submissionSummary,
  submitOptionsFromForm,
  validateArgumentForm,
  type ArgumentForm,
  type JobSubmitOutcome,
  type PipelineEntry,
  type RunPlan,
  type RunPlanRequest,
  type SubmissionPreview,
  type SubmitOptions,
} from "./runPlan";
import { OwnModels } from "./OwnModels";
import { HandedOverNote } from "./HandedOverNote";
import { replacedText, useHandedOver } from "./evaluationHandover";
import { runCodeFacts, takesOwnCode } from "./runCode";
import { errorSentence, errorText } from "./errors";
import { captureBudgetBytes, captureBudgetProblem, captureLabel } from "./featureCapture";
import { ConfirmCommandDialog } from "./components/ConfirmCommandDialog";
import { JobSpecDetails } from "./JobSpecDetails";
import { sameRunNote } from "./sameRun";
import { InspectorSection, MiniBar, PageLayout, usePageHeader } from "./components/Page";

/**
 * One step of the plan builder. A step opens once the steps it depends on are
 * complete; until then it shows what it will ask for, greyed out. A done step shows a
 * check mark, and every step says in words, to a screen reader, whether it is done.
 */
export function Step({
  index,
  title,
  value,
  done,
  open,
  locked,
  children,
}: {
  index: number;
  title: string;
  value: string;
  done: boolean;
  open: boolean;
  locked?: string;
  children: React.ReactNode;
}) {
  const state = done ? "is-done" : open ? "is-current" : "is-locked";
  return (
    <section className={`c-step ${state}`} aria-label={`Step ${index}: ${title}`}>
      <span className="c-step-index" aria-hidden="true">
        {done ? "✓" : index}
      </span>
      <div className="c-step-body">
        <div className="c-step-head">
          <span className="c-step-title">{title}</span>
          <span className="visually-hidden">{done ? "Done." : "Not done yet."}</span>
          {value ? <span className="c-step-value c-mono">{value}</span> : null}
        </div>
        {open ? <div className="c-step-fields">{children}</div> : locked ? <span className="c-step-note">{locked}</span> : null}
      </div>
    </section>
  );
}

const card = {
  backgroundColor: "var(--panel)",
  border: "1px solid var(--line-elevated)",
  borderRadius: "14px",
  padding: "1.25rem",
  boxShadow: "0 20px 50px rgba(0, 0, 0, 0.45)",
} as const;

const input = {
  width: "100%",
  boxSizing: "border-box",
  padding: "0.45rem 0.6rem",
  fontSize: "0.85rem",
  borderRadius: "6px",
  border: "1px solid var(--line-elevated)",
  backgroundColor: "var(--bg)",
  color: "var(--text)",
} as const;

const labelStyle = {
  display: "block",
  fontSize: "0.72rem",
  letterSpacing: "0.04em",
  textTransform: "uppercase",
  color: "var(--text-subtle)",
  marginBottom: "0.25rem",
} as const;

const field = { marginBottom: "0.75rem" } as const;

const primaryButton = {
  padding: "0.5rem 0.9rem",
  borderRadius: "6px",
  border: "none",
  backgroundColor: "#1f6feb",
  color: "#fff",
  fontSize: "0.85rem",
  fontWeight: 500,
  cursor: "pointer",
} as const;

const secondaryButton = {
  padding: "0.45rem 0.8rem",
  borderRadius: "6px",
  border: "1px solid var(--line-elevated)",
  backgroundColor: "transparent",
  color: "var(--text)",
  fontSize: "0.8rem",
  cursor: "pointer",
} as const;

function CheckRow({ check }: { check: RunPlan["checks"][number] }) {
  return (
    <div style={{ display: "flex", gap: "0.5rem", padding: "0.3rem 0", fontSize: "0.82rem" }}>
      <span aria-hidden style={{ color: checkWord(check) === "Passed" ? "var(--ok)" : "#d29922", flex: "0 0 auto" }}>
        {checkWord(check) === "Passed" ? "✓" : "!"}
      </span>
      <div>
        <span style={{ color: check.ok ? "var(--text)" : "#d29922", fontWeight: 500 }}>{check.label}</span>
        <span style={{ color: "var(--text-subtle)" }}>
          {check.not_checked ? " (not checked)" : ""} — {check.detail}
        </span>
        {!check.ok && check.hint ? (
          <div style={{ color: "var(--text-subtle)", marginTop: "0.15rem" }}>{check.hint}</div>
        ) : null}
      </div>
    </div>
  );
}

export default function NewEvaluation() {
  const [profiles, setProfiles] = useState<ServerEntry[]>([]);
  const [profileId, setProfileId] = useState("");
  const [pipelines, setPipelines] = useState<PipelineEntry[]>([]);
  const [lastRequest, setLastRequest] = useState<RunPlanRequest | null>(null);
  const [pipelineId, setPipelineId] = useState("");
  const [customScript, setCustomScript] = useState("");
  const [argumentForm, setArgumentForm] = useState<ArgumentForm>({});
  const [checkpoint, setCheckpoint] = useState("");
  const [split, setSplit] = useState("");
  const [model, setModel] = useState("vehicle-side");
  const [rawRoot, setRawRoot] = useState("");
  const [mediaRoot, setMediaRoot] = useState("");
  const [ckptRoot, setCkptRoot] = useState("");
  const [evalProtocol, setEvalProtocol] = useState<EvalProtocol>(DEFAULT_EVAL_PROTOCOL);
  // "Score the run after it finishes": on by default for a built-in model.
  const [evaluate, setEvaluate] = useState(true);
  // The cluster's evaluation presets (null while they load) and the one chosen ("" = none).
  const [evalPresets, setEvalPresets] = useState<EvalPresetChoices | null>(null);
  const [evalPresetError, setEvalPresetError] = useState("");
  const [evalPreset, setEvalPreset] = useState("");
  // The server whose model list was read ("" while it is being read and after a failed read),
  // and the server whose presets were read.
  const [catalogFor, setCatalogFor] = useState("");
  const presetsFor = useRef("");
  // Why the model list was not read, how often "Look again" asked for it, and the server asked.
  const [catalogError, setCatalogError] = useState("");
  const [catalogReads, setCatalogReads] = useState(0);
  const catalogAsked = useRef("");
  // "Look again" is reading, and its success moves the button's focus to the pipeline field.
  const [lookingAgain, setLookingAgain] = useState(false);
  const lookAgainRef = useRef<HTMLButtonElement>(null);
  const focusPipeline = useRef(false);
  // The plugin's interpreter (--plugin-python); starts from the server's default
  // (Settings → Model runs), empty = the manifest's environment.
  const [pluginPython, setPluginPython] = useState("");
  // "Save feature maps": off by default; the budget in MiB, empty for the default.
  const [captureFeatures, setCaptureFeatures] = useState(false);
  const [captureBudget, setCaptureBudget] = useState("");
  // That default, and the registered code this run imports ("Bring your own model").
  const [pythonDefault, setPythonDefault] = useState("");
  const [ownCode, setOwnCode] = useState<CodeChoice | null>(null);
  const [overrideEnv, setOverrideEnv] = useState(false);
  const [environment, setEnvironment] = useState<EnvironmentSetup>(emptyEnvironmentOverride());
  const [plan, setPlan] = useState<RunPlan | null>(null);
  const [busy, setBusy] = useState<"catalog" | "check" | "save" | null>(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [showSubmitAdvanced, setShowSubmitAdvanced] = useState(false);
  const [submitWalltime, setSubmitWalltime] = useState("");
  const [submitCpus, setSubmitCpus] = useState("");
  const [submitGres, setSubmitGres] = useState("");
  const [submitConstraint, setSubmitConstraint] = useState("");
  const [submitPreview, setSubmitPreview] = useState<SubmissionPreview | null>(null);
  // The preview the confirmation dialog is showing. Its script is the text on screen and
  // its hash is the one sent, so the two cannot come from different renders.
  const [confirming, setConfirming] = useState<SubmissionPreview | null>(null);
  const [submitBusy, setSubmitBusy] = useState<"preview" | "submit" | null>(null);
  const [submitOutcome, setSubmitOutcome] = useState<JobSubmitOutcome | null>(null);
  const [submitError, setSubmitError] = useState("");

  // Apart from `busy`, which an action begun on another server may still clear.
  const readingCatalog = profileId !== "" && catalogFor !== profileId && !catalogError;
  const waiting = busy !== null || readingCatalog;

  const selectedProfile = profiles.find((entry) => entry.id === profileId) ?? null;
  const selectedPipeline = pipelines.find((entry) => entry.id === pipelineId) ?? null;
  // A built-in model always runs over its scenes and takes a checkpoint only when its
  // manifest declares a `checkpoint` option (from the cluster's model list). A custom
  // pipeline gets these fields when its registration declares the role; otherwise its
  // own typed arguments are the complete input set.
  const needsCheckpoint = pipelineNeedsCheckpoint(selectedPipeline, model);
  const needsCkptRoot = pipelineNeedsCkptRoot(selectedPipeline, model);
  const needsRawRoot = pipelineNeedsRawRoot(selectedPipeline, model);
  const needsSplit = pipelineNeedsSplit(selectedPipeline);
  const listedModel = selectedPipeline?.builtin?.models[model.trim()];
  const takesCode = takesOwnCode(listedModel?.options);
  // The key is typed by hand: only a listed model, or a custom pipeline, ends the choice of
  // registered code. A key that is no model (yet) keeps it; the plan check refuses such a key.
  const refusesCode = Boolean(selectedPipeline) && !takesCode && (!selectedPipeline?.builtin || Boolean(listedModel));
  const code = refusesCode ? null : ownCode;
  const builtinSelected = selectedPipeline?.source === "builtin";
  // Only presets the cluster listed, and only those the AP protocol allows, can be chosen;
  // what the request sends is the same rule (chosenEvalPreset), so nothing else is sent.
  const fittingPresets = (evalPresets?.presets ?? []).filter((preset) =>
    evalPresetFitsProtocol(preset, evalProtocol),
  );
  const sentPreset = chosenEvalPreset(evalPreset, evalPresets?.presets ?? [], {
    scored: builtinSelected && evaluate,
    protocol: evalProtocol,
  });
  const seeded = useRef(false);
  const codeChosen = useRef(false);
  // The interpreter of the training whose checkpoint was handed over; it stands before the default.
  const trainedWith = useRef("");
  // Dropping the checked plan also drops what is still on its way for it: a check, a save or a
  // script that ends after another choice shows nothing (generation, as in New experiment).
  const generation = useRef(0);
  const dropPlan = () => {
    generation.current += 1;
    setPlan(null);
  };
  const stepArguments = (selectedPipeline?.spec.arguments ?? []).filter(
    (argument) => argument.role !== "checkpoint" && argument.role !== "test_data",
  );
  const selectedPartition = selectedProfile?.discovered?.partitions.find(
    (partition) => partition.name === selectedProfile.profile.defaults.partition,
  );
  const partitionGpuTypes = selectedPartition?.gpu_types ?? [];
  const gpuChoices = plan?.gres && !partitionGpuTypes.some(
    (type) => (type === "gpu" ? "gpu:1" : `gpu:${type}:1`) === plan.gres,
  )
    ? [...partitionGpuTypes, plan.gres]
    : partitionGpuTypes;

  useEffect(() => {
    void (async () => {
      try {
        const loaded = await listServerProfiles();
        if (seeded.current) return;
        setProfiles(loaded);
        if (loaded.length > 0) setProfileId((current) => current || loaded[0].id);
      } catch (e) {
        setError(errorText(e));
      }
    })();
  }, []);

  // Test-only: seeded servers and pipelines, as the screenshot tests have no cluster. A seed
  // may also carry a saved plan and a generated script, which only a cluster gives, so that
  // the browser tests reach the Submit this run card.
  useEffect(() => {
    const handleSeed = (event: Event) => {
      const detail = (
        event as CustomEvent<{
          profiles?: ServerEntry[];
          pipelines?: PipelineEntry[];
          plan?: RunPlan;
          preview?: SubmissionPreview;
          evalPresets?: EvalPresetChoices;
        }>
      ).detail;
      if (!detail?.profiles) return;
      seeded.current = true;
      setProfiles(detail.profiles);
      setProfileId(detail.profiles[0]?.id ?? "");
      setPipelines(detail.pipelines ?? []);
      setError("");
      setCatalogFor(detail.profiles[0]?.id ?? "");
      setCatalogError("");
      // A seeded screen reads nothing from a cluster: its presets are settled at once, the
      // seed's own or none (as outside the desktop app), never "Reading…".
      setEvalPresets(detail.evalPresets ?? EVAL_PRESETS_OUTSIDE_DESKTOP);
      setEvalPresetError("");
      setEvalPreset("");
      if (detail.pipelines?.[0]) selectPipeline(detail.pipelines[0]);
      if (detail.plan) setPlan(detail.plan);
      if (detail.preview) setSubmitPreview(detail.preview);
    };
    window.addEventListener("coperceive-test-evaluation-seed", handleSeed);
    return () => window.removeEventListener("coperceive-test-evaluation-seed", handleSeed);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Each server starts New evaluation with its own default interpreter, if one is set.
  useEffect(() => {
    if (!profileId) return;
    let current = true;
    setOwnCode(null);
    codeChosen.current = false;
    trainedWith.current = "";
    const starts = (interpreter: string) => {
      if (!current) return;
      setPythonDefault(interpreter);
      // Code chosen before this answer keeps the field empty: its recorded interpreter runs it.
      if (!codeChosen.current) setPluginPython(trainedWith.current || interpreter);
    };
    void getPluginPythonSetting(profileId)
      .then((value) => starts(typeof value === "string" ? value : ""))
      .catch(() => starts(""));
    return () => {
      current = false;
    };
  }, [profileId]);

  useEffect(() => {
    if (!profileId) return;
    if (seeded.current) {
      setCatalogFor(profileId);
      return;
    }
    // "Look again" keeps a custom pipeline loaded meanwhile, and the plan made with it.
    const again = catalogAsked.current === profileId;
    const kept = again ? pipelines : [];
    catalogAsked.current = profileId;
    if (!again) setLookingAgain(false);
    if (kept.length === 0) {
      setPipelines([]);
      setPipelineId("");
      dropPlan();
    }
    setCatalogFor("");
    setCatalogError("");
    setBusy(null);
    let current = true;
    void (async () => {
      try {
        const installed = await listPipelineOptions(profileId);
        if (!current) return;
        // The button goes with the error: its focus moves on to what was read.
        focusPipeline.current = lookAgainRef.current !== null && document.activeElement === lookAgainRef.current;
        setPipelines([...installed.filter((item) => kept.every((own) => own.id !== item.id)), ...kept]);
        setCatalogFor(profileId);
        if (kept.length === 0 && installed.length > 0) selectPipeline(installed[0]);
      } catch (e) {
        if (current) setCatalogError(errorSentence(e));
      } finally {
        if (current) setLookingAgain(false);
      }
    })();
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profileId, catalogReads]);

  useEffect(() => {
    if (!focusPipeline.current) return;
    focusPipeline.current = false;
    document.getElementById(pipelines.length > 0 ? "plan-pipeline" : "plan-custom")?.focus();
  }, [pipelines]);

  // The presets are read once each time a server is chosen, the first time one of its
  // built-in models is chosen (a custom pipeline is never scored by the job). Going back
  // from a custom pipeline keeps the list and the choice; only a server change (to another
  // server, or back to the first) reads that server's list again and clears the choice.
  // catalogFor holds the reads back until the new server's model list is in, so a server
  // change reads once, never with the previous server's model still selected.
  useEffect(() => {
    if (!profileId || !builtinSelected || catalogFor !== profileId || seeded.current) return;
    if (presetsFor.current === profileId) return;
    presetsFor.current = profileId;
    setEvalPresets(null);
    setEvalPresetError("");
    setEvalPreset("");
    void listEvalPresets(profileId)
      .then((choices) => {
        if (presetsFor.current === profileId) setEvalPresets(choices);
      })
      .catch((e) => {
        if (presetsFor.current === profileId) setEvalPresetError(errorText(e));
      });
  }, [profileId, builtinSelected, catalogFor]);

  const selectPipeline = (entry: PipelineEntry) => {
    setPipelineId(entry.id);
    setArgumentForm(initialArgumentForm(entry.spec));
    dropPlan();
    setNote("");
    // Seed the dedicated checkpoint/split fields from role-tagged arguments.
    const checkpointArgument = entry.spec.arguments.find((argument) => argument.role === "checkpoint");
    const splitArgument = entry.spec.arguments.find((argument) => argument.role === "test_data");
    const form = initialArgumentForm(entry.spec);
    setCheckpoint(typeof form[checkpointArgument?.name ?? ""] === "string" ? String(form[checkpointArgument?.name ?? ""]) : "");
    setSplit(typeof form[splitArgument?.name ?? ""] === "string" ? String(form[splitArgument?.name ?? ""]) : "");
  };

  // Drops the checked plan, so no run of other code stays on screen. The interpreter recorded
  // with the clone runs registered code, unless the Plugin interpreter field names one.
  const chooseCode = (choice: CodeChoice | null) => {
    codeChosen.current = choice !== null;
    dropPlan();
    setLastRequest(null);
    invalidateSubmitPreview();
    if ((choice === null) !== (ownCode === null)) setPluginPython(choice ? "" : pythonDefault);
    setOwnCode(choice);
  };
  // Another model that takes no registered code: the choice and its interpreter go with it.
  useEffect(() => {
    if (refusesCode && ownCode) chooseCode(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refusesCode]);

  // A checkpoint handed over from the Training page: its server, plugin, model and archive.
  // It takes the place of the plan here, whose job is then no longer watched: the note says so.
  const [replaced, setReplaced] = useState("");
  const catalogRead = catalogFor === profileId && busy !== "catalog";
  const pluginNamed = (name: string) => pipelines.find((item) => item.source === "builtin" && item.name === name);
  const handed = useHandedOver("evaluation", {
    profileId,
    chooseServer: setProfileId,
    starts: () => {
      setReplaced(plan ? replacedText(submitOutcome?.job_id ?? null) : "");
      dropPlan();
    },
    // Never filled in beside another plugin, whose own options (a consent among them) stand there.
    ready: (wanted) => catalogRead && pluginNamed(wanted.plugin) !== undefined,
    fill: (wanted) => {
      const entry = pluginNamed(wanted.plugin);
      if (entry) selectPipeline(entry);
      if (ownCode) chooseCode(null);
      setModel(wanted.model);
      setCheckpoint(wanted.checkpoint);
      trainedWith.current = wanted.pluginPython;
      setPluginPython(wanted.pluginPython || pythonDefault);
    },
  });

  const loadCustom = async () => {
    if (!selectedProfile) {
      setError("Choose a server profile first.");
      return;
    }
    setBusy("catalog");
    setError("");
    try {
      const entry = await readCustomPipeline(selectedProfile.id, customScript.trim());
      setPipelines((current) => {
        const others = current.filter((pipeline) => pipeline.id !== entry.id);
        return [...others, entry];
      });
      selectPipeline(entry);
      setNote(`Loaded “${entry.name}” from ${entry.registration_path ?? "the cluster"}.`);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  const syncRoleValue = (role: "checkpoint" | "test_data", value: string) => {
    if (!selectedPipeline) return;
    const argument = selectedPipeline.spec.arguments.find((candidate) => candidate.role === role);
    if (!argument) return;
    setArgumentForm((current) => ({ ...current, [argument.name]: value }));
  };

  const updateEnvironment = (patch: Partial<EnvironmentSetup>) => {
    setEnvironment((current) => ({ ...current, ...patch }));
  };

  const submitOptions = (): SubmitOptions =>
    submitOptionsFromForm({
      walltime: submitWalltime,
      cpus: submitCpus,
      gres: submitGres,
      constraint: submitConstraint,
    });

  useEffect(() => {
    setSubmitGres(plan?.gres ?? "");
    setSubmitConstraint("");
    setSubmitWalltime(defaultWalltime(plan));
  }, [plan]);

  const invalidateSubmitPreview = () => {
    setSubmitPreview(null);
    setConfirming(null);
    setSubmitOutcome(null);
    setSubmitError("");
  };

  const previewJobScript = async () => {
    if (!selectedProfile || !plan || !plan.saved_path) {
      setError("Save the plan before preparing a submission.");
      return;
    }
    const walltimeError = walltimeProblem(submitWalltime, plan);
    if (walltimeError) {
      setSubmitError(walltimeError);
      setShowSubmitAdvanced(true);
      return;
    }
    const mine = generation.current;
    setSubmitBusy("preview");
    setSubmitError("");
    setSubmitOutcome(null);
    try {
      const preview = await previewSubmission(
        selectedProfile.id,
        plan.id,
        submitOptions(),
      );
      if (generation.current === mine) setSubmitPreview(preview);
    } catch (e) {
      if (generation.current === mine) setSubmitError(errorText(e));
    } finally {
      setSubmitBusy(null);
    }
  };

  // Runs only from the confirmation dialog's confirm button, for the preview it showed.
  // The dialog closes when the scheduler has taken the job. A refusal is thrown on to the
  // dialog, which stays open and shows the reason; the page keeps the reason as well.
  const submitConfirmedPlan = async (preview: SubmissionPreview) => {
    setSubmitError("");
    try {
      if (!selectedProfile || !plan) {
        throw new Error(
          "Nothing was submitted: this page no longer holds the server or the saved plan this script was made for. Check and save the plan again, then generate the script again.",
        );
      }
      setSubmitBusy("submit");
      const outcome = await submitRunPlan(
        selectedProfile.id,
        plan.id,
        submitOptions(),
        preview.preview_hash,
        true,
      );
      setSubmitOutcome(outcome);
      setConfirming(null);
    } catch (e) {
      const reason = errorText(e);
      setSubmitError(reason);
      throw new Error(reason, { cause: e });
    } finally {
      setSubmitBusy(null);
    }
  };

  const checkPlan = async () => {
    if (!selectedProfile || !selectedPipeline) {
      setError("Choose a server profile and a pipeline first.");
      return;
    }
    const localErrors = validateArgumentForm(selectedPipeline.spec, argumentForm);
    if (localErrors.length > 0) {
      setError(localErrors.join(" "));
      return;
    }
    if ((needsCheckpoint && !checkpoint.trim()) || (needsSplit && !split.trim())) {
      setError(
        needsCheckpoint
          ? "Choose the checkpoint and the test split on the cluster for this pipeline."
          : "Choose the test split on the cluster for this pipeline.",
      );
      return;
    }
    if (selectedPipeline.source === "builtin") {
      const inputProblem = builtinPlanInputProblem({
        model,
        rawRoot,
        mediaRoot,
        needsRawInputs: needsRawRoot,
      });
      if (inputProblem) {
        setError(inputProblem);
        return;
      }
      const interpreterProblem = pluginPythonProblem(pluginPython);
      if (interpreterProblem) {
        setError(interpreterProblem);
        return;
      }
      const budgetProblem = captureFeatures ? captureBudgetProblem(captureBudget) : null;
      if (budgetProblem) {
        setError(budgetProblem);
        return;
      }
    }
    if (needsCkptRoot && !ckptRoot.trim()) {
      setError(
        "Choose the ckpt_root parameter (the released checkpoints root) for this built-in model.",
      );
      return;
    }
    const mine = generation.current;
    setError("");
    setNote("");
    setBusy("check");
    try {
      const request: RunPlanRequest = {
        profile_id: selectedProfile.id,
        pipeline: selectedPipeline.spec,
        pipeline_source: selectedPipeline.source,
        registration_path: selectedPipeline.registration_path,
        plugin_manifest: selectedPipeline.plugin_manifest,
        values: collectValues(selectedPipeline.spec, argumentForm),
        // A model whose manifest has no checkpoint option gets none (the cluster refuses one).
        checkpoint: needsCheckpoint ? checkpoint.trim() : "",
        split: split.trim(),
        model: selectedPipeline.source === "builtin" ? model.trim() : "",
        raw_root: selectedPipeline.source === "builtin" ? rawRoot.trim() : "",
        media_root: selectedPipeline.source === "builtin" ? mediaRoot.trim() : "",
        ckpt_root: selectedPipeline.source === "builtin" && needsCkptRoot ? ckptRoot.trim() : "",
        eval_protocol: evalProtocol,
        // Only an id the cluster listed, and only when the job scores the run; never "".
        ...(sentPreset ? { eval_preset: sentPreset } : {}),
        // Exactly as typed (the job passes it as given); blank = the manifest's environment.
        plugin_python: selectedPipeline.source === "builtin" && pluginPython.trim() ? pluginPython : "",
        environment_override: overrideEnv ? environment : null,
        evaluate: selectedPipeline.source === "builtin" && evaluate,
        // --capture-features, and --capture-max-bytes only when a budget is typed.
        capture_features: selectedPipeline.source === "builtin" && captureFeatures,
        ...(selectedPipeline.source === "builtin" && captureFeatures && captureBudgetBytes(captureBudget) !== undefined
          ? { capture_max_bytes: captureBudgetBytes(captureBudget) }
          : {}),
        ...(code ? { code } : {}),
      };
      const built = await buildRunPlan(selectedProfile.id, request);
      if (generation.current !== mine) return;
      setLastRequest(request);
      setPlan(built);
      invalidateSubmitPreview();
      setNote("Plan checked. Nothing was submitted.");
    } catch (e) {
      if (generation.current === mine) setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  const save = async () => {
    if (!selectedProfile || !plan) return;
    if (!lastRequest) {
      setError("Check the plan again before saving it.");
      return;
    }
    const mine = generation.current;
    setBusy("save");
    setError("");
    try {
      const saved = await saveRunPlan(selectedProfile.id, plan, lastRequest);
      if (generation.current !== mine) return;
      setPlan(saved);
      invalidateSubmitPreview();
      setNote(`Saved to ${saved.saved_path ?? "the cluster"}. Nothing was submitted.`);
    } catch (e) {
      if (generation.current === mine) setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  const profileName = selectedProfile?.profile.name ?? "";
  usePageHeader("evaluation", {
    meta: selectedProfile
      ? `Build a run plan on ${profileName} · nothing is submitted until you confirm it`
      : "Build a run plan on one of your servers",
  });
  const serverDone = Boolean(selectedProfile);
  const pipelineDone = Boolean(selectedPipeline);
  const checkpointDone = pipelineDone && (!needsCheckpoint || checkpoint.trim().length > 0);
  const splitDone = pipelineDone && (!needsSplit || split.trim().length > 0);
  const environmentDone = pipelineDone && (!overrideEnv || environment.kind !== "none");
  const contractDone = Boolean(plan);
  const doneCount = [serverDone, pipelineDone, checkpointDone, splitDone, environmentDone, contractDone].filter(Boolean).length;
  const environmentText = environmentSummary(overrideEnv ? environment : (selectedProfile?.profile.environment ?? environment));
  const scriptPreview = plan?.contract_check_script ?? null;

  return (
    <div style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0, fontSize: "13px" }}>
      <PageLayout
        inspectorLabel="Run plan"
        inspector={
          profiles.length === 0 ? null : <>
            <InspectorSection title="Run plan">
              <span style={{ fontWeight: 500, color: "var(--text)" }}>
                {doneCount === 6 ? "Ready to save" : `${doneCount} of 6 steps complete`}
              </span>
              <MiniBar value={doneCount / 6} tone="primary" />
            </InspectorSection>
            <InspectorSection>
              <dl className="c-pairs">
                <dt>Server</dt>
                <dd>{profileName || "—"}</dd>
                <dt>Pipeline</dt>
                <dd>{selectedPipeline?.name ?? "—"}</dd>
                <dt>Checkpoint</dt>
                <dd className="c-mono">{needsCheckpoint ? checkpoint.trim() || "—" : pipelineDone ? "not used" : "—"}</dd>
                <dt>Test split</dt>
                <dd className="c-mono">{needsSplit ? split.trim() || "—" : pipelineDone ? "not used" : "—"}</dd>
                {selectedPipeline?.source === "builtin" ? (
                  <>
                    <dt>Model</dt>
                    <dd className="c-mono">{model.trim() || "—"}</dd>
                    <dt>Raw root</dt>
                    <dd className="c-mono">{rawRoot.trim() || "—"}</dd>
                    {needsCkptRoot ? (
                      <>
                        <dt>Checkpoint root</dt>
                        <dd className="c-mono">{ckptRoot.trim() || "—"}</dd>
                      </>
                    ) : null}
                    <dt>Media root</dt>
                    <dd className="c-mono">{mediaRoot.trim() || "—"}</dd>
                    <dt>AP protocol</dt>
                    <dd>{evalProtocolLabel(evalProtocol)}</dd>
                    <dt>Scoring</dt>
                    <dd>{evaluate ? "In the same job, after the run (eval run)" : "Not scored in the job"}</dd>
                    <dt>Evaluation preset</dt>
                    <dd className={sentPreset ? "c-mono" : undefined}>{evaluate ? evalPresetLabel(sentPreset) : "—"}</dd>
                    <dt>Plugin interpreter</dt>
                    <dd className={pluginPython.trim() ? "c-mono" : undefined}>
                      {code && !pluginPython.trim() ? "Recorded with the clone" : pluginPythonLabel(pluginPython)}
                    </dd>
                    <dt>Feature maps</dt>
                    <dd>{captureLabel(captureFeatures, captureBudget)}</dd>
                    {code ? (
                      <>
                        <dt>Model code</dt>
                        <dd className="c-mono" style={{ overflowWrap: "anywhere" }}>
                          {code.url} at {code.commit}
                        </dd>
                      </>
                    ) : null}
                  </>
                ) : null}
                <dt>Environment</dt>
                <dd>{pipelineDone ? environmentText : "—"}</dd>
                <dt>Contract check</dt>
                <dd>{plan ? planChecksWord(plan) : "—"}</dd>
              </dl>
            </InspectorSection>
            <InspectorSection title="Contract-check script">
              <pre className="c-script" aria-label="Contract check script preview">
                {scriptPreview ?? "Appears once the contract check (step 6) has run."}
              </pre>
            </InspectorSection>
            <InspectorSection>
              <button
                type="button"
                className="c-primary-wide is-blue"
                disabled={waiting || !planIsSaveable(plan)}
                onClick={() => void save()}
              >
                {busy === "save" ? "Saving…" : "Save plan to cluster"}
              </button>
              <span style={{ fontSize: "12px", color: "var(--text-subtle)", textAlign: "center" }}>
                {plan?.saved_path
                  ? `Saved to ${plan.saved_path}. Nothing was submitted.`
                  : "Saved next to your pipeline. Saving submits nothing; submitting is a separate, confirmed step."}
              </span>
            </InspectorSection>
          </>
        }
      >
        <div className="c-steps">
          <HandedOverNote
            page="evaluation"
            handed={handed}
            next={
              catalogRead
                ? `This server lists no plugin ${handed?.wanted.plugin}, so nothing is filled in. Install it there, then choose Evaluate again.`
                : catalogError
                  ? "The server's model list could not be read, so nothing is filled in. Choose Look again in the Pipeline step."
                  : "The model is chosen when the server's list is read."
            }
            also={replaced}
          />
          {error ? (
            <div role="alert" className="c-banner is-danger" style={{ margin: "0 0 12px" }}>
              {error}
            </div>
          ) : null}
          {note ? (
            <div role="status" className="c-banner" style={{ margin: "0 0 12px" }}>
              {note}
            </div>
          ) : null}
          {profiles.length === 0 ? (
            <p className="c-page-note" style={{ padding: "12px 0" }}>
              Add a server first in Servers, then come back to build an evaluation plan.
            </p>
          ) : (
            <>
              <Step index={1} title="Server" value={profileName} done={serverDone} open>
                <select
                  id="plan-profile"
                  aria-label="Server"
                  className="c-select"
                  value={profileId}
                  onChange={(event) => setProfileId(event.target.value)}
                >
                  {profiles.map((entry) => (
                    <option key={entry.id} value={entry.id}>
                      {entry.profile.name}
                    </option>
                  ))}
                </select>
              </Step>
              <Step index={2} title="Pipeline" value={selectedPipeline?.name ?? ""} done={pipelineDone} open={serverDone}>
                {pipelines.length > 0 ? (
                  <select
                    id="plan-pipeline"
                    aria-label="Pipeline"
                    className="c-select"
                    value={pipelineId}
                    onChange={(event) => {
                      const entry = pipelines.find((candidate) => candidate.id === event.target.value);
                      if (entry) selectPipeline(entry);
                    }}
                  >
                    {pipelines.map((entry) => (
                      <option key={entry.id} value={entry.id}>
                        {entry.name} {entry.source === "builtin" ? "(installed plugin)" : "(custom)"}
                      </option>
                    ))}
                  </select>
                ) : catalogFor === profileId ? (
                  <span className="c-step-note">
                    No installed plugins found. Load a custom script — its coperceive-pipeline.json must sit beside it.
                  </span>
                ) : null}
                {readingCatalog ? <span className="c-step-note">Looking for installed plugins…</span> : null}
                {catalogError ? (
                  <span className="c-step-note" role="alert">
                    The installed plugins could not be read: {catalogError} This does not mean that there are none.
                    Choose Look again, or load a custom script.
                  </span>
                ) : null}
                {/* It stays while it reads (aria-disabled), so that a keyboard user's focus is not dropped. */}
                {catalogError || lookingAgain ? (
                  <button
                    ref={lookAgainRef}
                    type="button"
                    className="c-secondary"
                    aria-disabled={waiting}
                    onClick={() => {
                      if (waiting) return;
                      setLookingAgain(true);
                      setCatalogReads((count) => count + 1);
                    }}
                  >
                    Look again
                  </button>
                ) : null}
                <div style={{ display: "flex", gap: "8px" }}>
                  <IdentifierInput
                    id="plan-custom"
                    aria-label="Custom pipeline script on the cluster"
                    className="c-path-input"
                    value={customScript}
                    placeholder="/data/code/pipelines/my_pipeline.py"
                    onChange={(event) => setCustomScript(event.target.value)}
                  />
                  <button
                    type="button"
                    className="c-secondary"
                    disabled={waiting || !customScript.trim()}
                    onClick={() => void loadCustom()}
                  >
                    {busy === "catalog" ? "Loading…" : "Load pipeline"}
                  </button>
                </div>
                {selectedPipeline ? (
                  <>
                    <span className="c-step-note">
                      {selectedPipeline.description || "A script with a typed argument schema."}
                      {selectedPipeline.plugin_manifest ? ` Manifest: ${selectedPipeline.plugin_manifest}.` : ""}
                    </span>
                    {selectedPipeline.source === "builtin" ? (
                      <>
                        <div style={field}>
                          <label style={labelStyle} htmlFor="plan-model">Model key</label>
                          <input
                            id="plan-model"
                            className="c-path-input"
                            value={model}
                            onChange={(event) => setModel(event.target.value)}
                            placeholder="vehicle-side"
                          />
                        </div>
                        <div style={field}>
                          <label style={labelStyle} htmlFor="plan-raw">Raw root</label>
                          <input
                            id="plan-raw"
                            className="c-path-input"
                            value={rawRoot}
                            onChange={(event) => setRawRoot(event.target.value)}
                            placeholder="/data/griffin-release"
                          />
                          {needsRawRoot ? null : (
                            <span className="c-step-note">
                              Optional: this model declares no raw inputs. Leave it empty and the job passes no --raw-root.
                            </span>
                          )}
                        </div>
                        {needsCkptRoot ? (
                          <div style={field}>
                            <label style={labelStyle} htmlFor="plan-ckpt-root">
                              Checkpoint root (ckpt_root)
                            </label>
                            <input
                              id="plan-ckpt-root"
                              className="c-path-input"
                              value={ckptRoot}
                              onChange={(event) => setCkptRoot(event.target.value)}
                              placeholder="/data/griffin/ckpts"
                            />
                            <span className="c-step-note">
                              Required: the released checkpoints folder. The model declares no default.
                            </span>
                          </div>
                        ) : null}
                        <div style={field}>
                          <label style={labelStyle} htmlFor="plan-media">Media root</label>
                          <input
                            id="plan-media"
                            className="c-path-input"
                            value={mediaRoot}
                            onChange={(event) => setMediaRoot(event.target.value)}
                            placeholder="/data/griffin-release"
                          />
                          <span className="c-step-note">
                            Optional: leave it empty and the job passes no --media-root, as the CLI does.
                          </span>
                        </div>
                        <div style={field} role="radiogroup" aria-label="AP protocol">
                          <span style={labelStyle}>AP protocol</span>
                          {EVAL_PROTOCOL_CHOICES.map((choice) => (
                            <label
                              key={choice.value}
                              style={{ display: "flex", gap: "0.5rem", alignItems: "flex-start", fontSize: "0.82rem", color: "var(--text)" }}
                            >
                              <input
                                type="radio"
                                name="plan-eval-protocol"
                                value={choice.value}
                                checked={evalProtocol === choice.value}
                                onChange={() => setEvalProtocol(choice.value)}
                              />
                              <span>
                                <strong>{choice.label}</strong>: {choice.description}
                              </span>
                            </label>
                          ))}
                          <span className="c-step-note">
                            Recorded with the run; a later eval run uses it unless told otherwise.
                          </span>
                        </div>
                        <div style={field}>
                          <label style={{ display: "flex", gap: "0.5rem", alignItems: "center", fontSize: "0.82rem", color: "var(--text)" }}>
                            <input
                              id="plan-evaluate"
                              type="checkbox"
                              checked={evaluate}
                              onChange={(event) => setEvaluate(event.target.checked)}
                            />
                            <strong>Score the run after it finishes</strong>
                          </label>
                          <span className="c-step-note">
                            The job runs eval run on the run under the AP protocol above, as coperceive model run --evaluate does, and writes metrics.json per scene and evaluation.json. If scoring fails after the model finished, the job exits 5.
                          </span>
                        </div>
                        <div style={field}>
                          {evalPresets && evalPresets.presets.length > 0 ? (
                            <>
                              <label style={labelStyle} htmlFor="plan-eval-preset">
                                Evaluation preset (optional)
                              </label>
                              <select
                                id="plan-eval-preset"
                                className="c-select"
                                value={sentPreset}
                                disabled={!evaluate}
                                aria-describedby="plan-eval-preset-note"
                                onChange={(event) => setEvalPreset(event.target.value)}
                              >
                                <option value="">None: score under the AP protocol alone</option>
                                {fittingPresets.map((preset) => (
                                  <option key={preset.id} value={preset.id}>
                                    {evalPresetOptionLabel(preset)}
                                  </option>
                                ))}
                              </select>
                            </>
                          ) : (
                            // No control until a list is in, so a heading, not a label.
                            <span style={labelStyle}>Evaluation preset (optional)</span>
                          )}
                          <span className="c-step-note" id="plan-eval-preset-note">
                            {evalPresetError
                              ? `${evalPresetError} No preset can be chosen until they are read.`
                              : !evalPresets
                                ? "Reading the evaluation presets of the cluster's coperceive…"
                                : evalPresets.unavailable
                                  ? evalPresets.unavailable
                                  : evalPresets.presets.length === 0
                                    ? "The cluster's coperceive lists no evaluation presets, so the run is scored under the AP protocol alone."
                                    : !evaluate
                                      ? "A preset applies only when the job scores the run: turn on Score the run after it finishes."
                                      : fittingPresets.length < evalPresets.presets.length
                                        ? "Locks every scoring rule and is recorded with the result. Presets whose rules contradict the Legacy protocol are not offered."
                                        : "Locks every scoring rule and is recorded with the result (coperceive eval presets show <id> on the cluster shows what one locks)."}
                          </span>
                        </div>
                        <div style={field}>
                          <label style={labelStyle} htmlFor="plan-plugin-python">
                            Plugin interpreter (optional)
                          </label>
                          <input
                            id="plan-plugin-python"
                            className="c-path-input"
                            value={pluginPython}
                            onChange={(event) => setPluginPython(event.target.value)}
                            placeholder="/path/to/envs/<env>/bin/python"
                            aria-invalid={pluginPythonProblem(pluginPython) ? true : undefined}
                            spellCheck={false}
                          />
                          <span className="c-step-note">
                            {pluginPythonProblem(pluginPython) ??
                              (code
                                ? "Empty: the interpreter recorded with the clone on the server, or the plugin manifest's own when none is recorded. A full path here is used instead of it."
                                : "A full path on the cluster, passed as --plugin-python. Empty: the model's manifest environment. The default is per server (Settings → Model runs).")}
                          </span>
                        </div>
                        <div style={field}>
                          <label style={{ display: "flex", gap: "0.5rem", alignItems: "center", fontSize: "0.82rem", color: "var(--text)" }}>
                            <input
                              id="plan-capture-features"
                              type="checkbox"
                              checked={captureFeatures}
                              onChange={(event) => setCaptureFeatures(event.target.checked)}
                            />
                            <strong>Save feature maps</strong>
                          </label>
                          <span className="c-step-note">
                            Passes --capture-features: per frame, one bird's-eye-view map per agent before fusion and one of the fused features, beside the run's boxes. Only OpenCOOD intermediate-fusion models save them; the boxes do not change.
                            {code
                              ? " Registered code saves them only when its model class has the name of an OpenCOOD class the plugin knows. If not, the job still runs, and the run records why it has no maps."
                              : null}
                          </span>
                          <label style={labelStyle} htmlFor="plan-capture-budget">
                            Feature-map budget in MiB (optional)
                          </label>
                          <input
                            id="plan-capture-budget"
                            className="c-path-input"
                            inputMode="numeric"
                            value={captureBudget}
                            disabled={!captureFeatures}
                            onChange={(event) => setCaptureBudget(event.target.value)}
                            placeholder="256"
                            aria-invalid={captureFeatures && captureBudgetProblem(captureBudget) ? true : undefined}
                            aria-describedby="plan-capture-budget-note"
                            spellCheck={false}
                          />
                          <span className="c-step-note" id="plan-capture-budget-note">
                            {(captureFeatures ? captureBudgetProblem(captureBudget) : null) ??
                              "Passed as --capture-max-bytes. When the run's maps reach it, saving stops at a frame and the run goes on. Empty: 256 MiB."}
                          </span>
                        </div>
                      </>
                    ) : null}
              {/* Checkpoint and test-split arguments have their own steps (3 and 4). */}
              {stepArguments.length > 0 ? (
                <div style={{ marginTop: "0.25rem" }}>
                  {stepArguments.map((argument) => {
                    const value = argumentForm[argument.name];
                    const id = `plan-arg-${argument.name}`;
                    return (
                      <div style={field} key={argument.name}>
                        <label style={labelStyle} htmlFor={id}>
                          {argument.name} ({argument.kind})
                          {argument.required ? " · required" : ""}
                        </label>
                        {argument.kind === "bool" ? (
                          <label style={{ display: "flex", gap: "0.5rem", alignItems: "center", fontSize: "0.82rem", color: "var(--text)" }}>
                            <input
                              id={id}
                              type="checkbox"
                              checked={value === true}
                              onChange={(event) =>
                                setArgumentForm((current) => ({ ...current, [argument.name]: event.target.checked }))
                              }
                            />
                            {argument.help || "Enabled"}
                          </label>
                        ) : argument.kind === "enum" ? (
                          <select
                            id={id}
                            style={input}
                            value={typeof value === "string" ? value : ""}
                            onChange={(event) =>
                              setArgumentForm((current) => ({ ...current, [argument.name]: event.target.value }))
                            }
                          >
                            <option value="">{argument.required ? "choose one" : "not set"}</option>
                            {argument.choices.map((choice) => (
                              <option key={choice} value={choice}>
                                {choice}
                              </option>
                            ))}
                          </select>
                        ) : argument.multiple ? (
                          <IdentifierInput
                            id={id}
                            style={input}
                            value={Array.isArray(value) ? value.join(", ") : ""}
                            placeholder="comma separated values"
                            onChange={(event) =>
                              setArgumentForm((current) => ({
                                ...current,
                                [argument.name]: event.target.value
                                  .split(",")
                                  .map((item) => item.trim())
                                  .filter(Boolean),
                              }))
                            }
                          />
                        ) : (
                          <IdentifierInput
                            id={id}
                            style={input}
                            type={argument.kind === "int" || argument.kind === "float" ? "number" : "text"}
                            value={typeof value === "string" ? value : ""}
                            placeholder={argument.help || argument.kind}
                            onChange={(event) =>
                              setArgumentForm((current) => ({ ...current, [argument.name]: event.target.value }))
                            }
                          />
                        )}
                        {argument.help && argument.kind !== "bool" ? (
                          <div style={{ color: "var(--text-subtle)", fontSize: "0.72rem", marginTop: "0.15rem" }}>{argument.help}</div>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              ) : null}
                  </>
                ) : null}
              </Step>
              {selectedProfile && (takesCode || code) ? (
                <OwnModels
                  key={selectedProfile.id}
                  server={{ id: selectedProfile.id, name: profileName }}
                  use={{ choice: ownCode, onChoose: chooseCode }}
                />
              ) : null}
              <Step
                index={3}
                title="Checkpoint"
                value={needsCheckpoint ? checkpoint.trim() : pipelineDone ? "not used" : ""}
                done={checkpointDone}
                open={pipelineDone}
                locked="Pick a model checkpoint on the cluster. Unlocks after the pipeline loads."
              >
                {needsCheckpoint ? (
                  <IdentifierInput
                    id="plan-checkpoint"
                    aria-label="Checkpoint (inside data/code folders)"
                    className="c-path-input"
                    value={checkpoint}
                    placeholder="/data/code/checkpoints/model.pt"
                    onChange={(event) => {
                      setCheckpoint(event.target.value);
                      syncRoleValue("checkpoint", event.target.value);
                    }}
                  />
                ) : (
                  <span className="c-step-note">This pipeline takes no checkpoint.</span>
                )}
              </Step>
              <Step
                index={4}
                title="Test split"
                value={needsSplit ? split.trim() : pipelineDone ? "not used" : ""}
                done={splitDone}
                open={pipelineDone}
                locked="Choose which prepared split to evaluate on. Unlocks after the pipeline loads."
              >
                {needsSplit ? (
                  <IdentifierInput
                    id="plan-split"
                    aria-label="Test split (inside data/code folders)"
                    className="c-path-input"
                    value={split}
                    placeholder="/data/scenes or /data/code/splits/test.txt"
                    onChange={(event) => {
                      setSplit(event.target.value);
                      syncRoleValue("test_data", event.target.value);
                    }}
                  />
                ) : (
                  <span className="c-step-note">This pipeline takes no test split.</span>
                )}
              </Step>
              <Step
                index={5}
                title="Environment"
                value={pipelineDone ? environmentText : ""}
                done={environmentDone}
                open={pipelineDone}
                locked="Conda env, GPU count and time limit for the job. Unlocks after the pipeline loads."
              >
              <label style={{ display: "flex", gap: "0.5rem", alignItems: "center", fontSize: "0.85rem", color: "var(--text)", marginBottom: "0.5rem" }}>
                <input type="checkbox" checked={overrideEnv} onChange={(event) => setOverrideEnv(event.target.checked)} />
                Override the environment for this plan (otherwise the server profile's environment
                is used)
              </label>
              {overrideEnv ? (
                <div style={{ display: "flex", gap: "0.5rem" }}>
                  <div style={{ ...field, flex: 1 }}>
                    <label style={labelStyle} htmlFor="plan-env-kind">
                      Environment
                    </label>
                    <select
                      id="plan-env-kind"
                      style={input}
                      value={environment.kind}
                      onChange={(event) => updateEnvironment({ kind: event.target.value as EnvironmentKind })}
                    >
                      {(["none", "modules", "conda", "venv", "container"] as EnvironmentKind[]).map((kind) => (
                        <option key={kind} value={kind}>
                          {environmentLabel(kind)}
                        </option>
                      ))}
                    </select>
                  </div>
                  {environment.kind === "container" ? (
                    <div style={{ ...field, flex: 2 }}>
                      <label style={labelStyle} htmlFor="plan-env-image">
                        Container image
                      </label>
                      <IdentifierInput
                        id="plan-env-image"
                        style={input}
                        value={environment.container_image ?? ""}
                        placeholder="/data/code/containers/pipeline.sif"
                        onChange={(event) => updateEnvironment({ container_image: event.target.value || null })}
                      />
                    </div>
                  ) : (
                    <div style={{ ...field, flex: 2 }}>
                      <label style={labelStyle} htmlFor="plan-env-interp">
                        {environment.kind === "modules" ? "Modules (comma separated)" : "Python path"}
                      </label>
                      <IdentifierInput
                        id="plan-env-interp"
                        style={input}
                        value={
                          environment.kind === "modules"
                            ? environment.modules.join(", ")
                            : (environment.interpreter ?? "")
                        }
                        placeholder={environment.kind === "modules" ? "python/3.12" : "/home/you/venv/bin/python"}
                        onChange={(event) =>
                          updateEnvironment(
                            environment.kind === "modules"
                              ? {
                                  modules: event.target.value
                                    .split(",")
                                    .map((module) => module.trim())
                                    .filter(Boolean),
                                }
                              : { interpreter: event.target.value || null },
                          )
                        }
                      />
                    </div>
                  )}
                </div>
              ) : null}

              <p style={{ fontSize: "0.75rem", color: "var(--text-subtle)", margin: "0 0 0.75rem" }}>
                Environment in the plan: {environmentSummary(overrideEnv ? environment : (selectedProfile?.profile.environment ?? environment))}.
                Compute nodes without internet never install or download anything.
              </p>
              </Step>
              <Step
                index={6}
                title="Contract check"
                value={plan ? `plan ${plan.id}` : ""}
                done={contractDone}
                open={checkpointDone && splitDone}
                locked="Dry-runs the pipeline on one frame to confirm its outputs match what the viewer expects. Unlocks after the pipeline loads."
              >
                <button type="button" className="c-secondary" style={{ alignSelf: "flex-start" }} disabled={waiting} onClick={() => void checkPlan()}>
                  {busy === "check" ? "Checking… (up to 1 minute)" : "Check plan"}
                </button>
              </Step>
            </>
          )}
        </div>
      {plan ? (
        <div style={{ ...card, marginTop: "1rem" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "0.5rem" }}>
            <h3 style={{ margin: 0, fontSize: "1rem", color: "var(--text)" }}>Plan {plan.id}</h3>
            <span style={{ fontSize: "0.75rem", color: "var(--text-subtle)" }}>
              {planSummary(plan, selectedProfile)}
            </span>
          </div>
          <p style={{ fontSize: "0.8rem", color: "var(--text-subtle)", marginTop: 0 }}>
            {plan.environment_note} Environment: {environmentSummary(plan.environment)}. Outputs:
            {" "}
            {plan.output_dir}. Scratch: {plan.scratch_dir}.
          </p>

          <div style={{ borderTop: "1px solid var(--line-elevated)", paddingTop: "0.4rem" }}>
            {plan.checks.map((check) => (
              <CheckRow key={check.name} check={check} />
            ))}
          </div>

          {plan.checkpoint.path || plan.split.path ? (
            <div style={{ display: "flex", gap: "0.5rem", marginTop: "0.5rem" }}>
              {plan.checkpoint.path ? (
                <div style={{ flex: 1 }}>
                  <div style={labelStyle}>Checkpoint</div>
                  <code style={{ fontSize: "0.75rem", color: "var(--text)", wordBreak: "break-all" }}>
                    {artifactFingerprintText(plan.checkpoint)} · {plan.checkpoint.path}
                  </code>
                </div>
              ) : null}
              {plan.split.path ? (
                <div style={{ flex: 1 }}>
                  <div style={labelStyle}>{plan.split.kind === "folder" ? "Test split (folder)" : "Test split"}</div>
                  <code style={{ fontSize: "0.75rem", color: "var(--text)", wordBreak: "break-all" }}>
                    {artifactFingerprintText(plan.split)} · {plan.split.path}
                  </code>
                </div>
              ) : null}
            </div>
          ) : null}

          <div style={{ marginTop: "0.75rem" }}>
            <div style={labelStyle}>Typed argv — one element per line, never a shell string</div>
            <ol style={{ margin: "0.3rem 0 0.5rem", paddingLeft: "2.2rem", fontFamily: "'Geist Mono', ui-monospace, monospace", fontSize: "0.75rem", color: "var(--text)" }}>
              {formatArgv(plan.argv).map((line) => (
                <li key={line.index} style={{ whiteSpace: "pre-wrap", wordBreak: "break-all" }}>
                  {line.element}
                </li>
              ))}
            </ol>
          </div>

          <div style={{ marginTop: "0.5rem" }}>
            <div style={labelStyle}>Contract-check Slurm script — shown in full, NOT submitted</div>
            <pre
              aria-label="Contract check script"
              style={{ margin: "0.3rem 0 0", padding: "0.75rem", borderRadius: "8px", backgroundColor: "var(--panel)", border: "1px solid var(--line-elevated)", fontSize: "0.72rem", color: "var(--text)", overflowX: "auto", whiteSpace: "pre-wrap" }}
            >
              {plan.contract_check_script}
            </pre>
          </div>

          <div style={{ marginTop: "0.75rem", padding: "0.5rem 0.75rem", borderRadius: "8px", backgroundColor: "rgba(31, 111, 235, 0.15)", border: "1px solid rgba(31, 111, 235, 0.35)", color: "var(--text)", fontSize: "0.8rem" }}>
            Nothing was submitted. This step only builds and saves the plan; the next step submits
            the script after you have seen it in full.
            {plan.saved_path ? <div style={{ marginTop: "0.25rem", color: "var(--ok)" }}>Saved to {plan.saved_path}.</div> : null}
          </div>

          {plan.saved_path ? (
            <div style={{ marginTop: "0.9rem", borderTop: "1px solid var(--line-elevated)", paddingTop: "0.75rem" }}>
              <h4 style={{ margin: "0 0 0.25rem", fontSize: "0.95rem", color: "var(--text)" }}>
                Submit this run
              </h4>
              <p style={{ margin: "0 0 0.5rem", fontSize: "0.8rem", color: "var(--text-subtle)" }}>
                Generate the full job script and read it before submitting. Nothing is submitted
                automatically: Submit job opens a confirmation that shows the same script, and the
                job is sent only when you confirm there.
              </p>
              <p style={{ margin: "0 0 0.5rem", fontSize: "0.8rem", color: "var(--text-subtle)" }}>
                Walltime {submitWalltime.trim() || "not set"}
                {plan.time_estimate
                  ? ` (coperceive model run --slurm estimates ${plan.time_estimate})`
                  : " (no estimate: enter one under Advanced)"}
                {plan.partition_max_time ? `; the partition allows ${plan.partition_max_time}` : ""}.
              </p>
              <button
                type="button"
                style={secondaryButton}
                onClick={() => setShowSubmitAdvanced((current) => !current)}
              >
                {showSubmitAdvanced ? "Hide advanced" : "Advanced"}
              </button>
              {showSubmitAdvanced ? (
                <div style={{ display: "flex", flexWrap: "wrap", gap: "0.5rem", marginTop: "0.5rem" }}>
                  <div style={{ flex: 1 }}>
                    <label style={labelStyle} htmlFor="submit-walltime">
                      Walltime
                    </label>
                    <IdentifierInput
                      id="submit-walltime"
                      style={input}
                      value={submitWalltime}
                      placeholder={plan.time_estimate ?? "HH:MM:SS"}
                      onChange={(event) => {
                        setSubmitWalltime(event.target.value);
                        invalidateSubmitPreview();
                      }}
                    />
                  </div>
                  <div style={{ flex: 1 }}>
                    <label style={labelStyle} htmlFor="submit-cpus">
                      CPUs per task
                    </label>
                    <IdentifierInput
                      id="submit-cpus"
                      type="number"
                      min={1}
                      style={input}
                      value={submitCpus}
                      placeholder="from the profile"
                      onChange={(event) => {
                        setSubmitCpus(event.target.value);
                        invalidateSubmitPreview();
                      }}
                    />
                  </div>
                  <div style={{ flex: 1 }}>
                    <label style={labelStyle} htmlFor="submit-gres">
                      GPU
                    </label>
                    <select
                      id="submit-gres"
                      style={input}
                      value={submitGres}
                      onChange={(event) => {
                        setSubmitGres(event.target.value);
                        invalidateSubmitPreview();
                      }}
                    >
                      <option value="">No GPU (CPU-only)</option>
                      {gpuChoices.map((type) => {
                        const value = type.includes(":") ? type : type === "gpu" ? "gpu:1" : `gpu:${type}:1`;
                        return (
                          <option key={value} value={value}>
                            {value}
                          </option>
                        );
                      })}
                    </select>
                    {selectedPartition && partitionGpuTypes.length === 0 ? (
                      <p style={{ margin: "0.25rem 0 0", color: "var(--text-subtle)", fontSize: "0.72rem" }}>
                        This partition has no GPUs; the job will not request one.
                      </p>
                    ) : null}
                  </div>
                  <div style={{ flex: "1 1 100%" }}>
                    <label style={labelStyle} htmlFor="submit-constraint">
                      Node features
                    </label>
                    <IdentifierInput
                      id="submit-constraint"
                      style={input}
                      value={submitConstraint}
                      placeholder="the model's own setting"
                      aria-describedby="submit-constraint-help"
                      onChange={(event) => {
                        setSubmitConstraint(event.target.value);
                        invalidateSubmitPreview();
                      }}
                    />
                    <p
                      id="submit-constraint-help"
                      style={{ margin: "0.25rem 0 0", color: "var(--text-subtle)", fontSize: "0.72rem" }}
                    >
                      Optional. Feature names of the nodes this run may use, joined by &amp; (all
                      of them) or | (any of them), for example feata|featb. Leave it empty to keep
                      the model&apos;s own setting.
                    </p>
                  </div>
                </div>
              ) : null}
              <div style={{ marginTop: "0.6rem" }}>
                <button
                  type="button"
                  style={primaryButton}
                  onClick={previewJobScript}
                  disabled={submitBusy !== null}
                >
                  {submitBusy === "preview" ? "Rendering…" : "Generate submission script"}
                </button>
              </div>
              {submitError ? (
                <div style={{ marginTop: "0.5rem", color: "var(--danger)", fontSize: "0.8rem" }}>
                  {submitError}
                </div>
              ) : null}
              {submitPreview ? (
                <div style={{ marginTop: "0.6rem" }}>
                  <div style={{ fontSize: "0.78rem", color: "var(--text)" }}>
                    {submissionSummary(submitPreview)}
                  </div>
                  {submitPreview.job_spec_note ? (
                    <div style={{ fontSize: "0.78rem", color: "var(--text-subtle)" }}>{submitPreview.job_spec_note}</div>
                  ) : null}
                  <pre
                    aria-label="Submission job script"
                    style={{ margin: "0.3rem 0 0.5rem", padding: "0.75rem", borderRadius: "8px", backgroundColor: "var(--panel)", border: "1px solid var(--line-elevated)", fontSize: "0.72rem", color: "var(--text)", overflowX: "auto", whiteSpace: "pre-wrap" }}
                  >
                    {submitPreview.script}
                  </pre>
                  <div style={{ marginTop: "0.5rem" }}>
                    <button
                      type="button"
                      style={primaryButton}
                      onClick={(event) => {
                        // Some webviews do not focus a button on a mouse click; the dialog
                        // gives the focus back to whatever holds it when it opens.
                        event.currentTarget.focus();
                        setConfirming(submitPreview);
                      }}
                      disabled={submitBusy !== null}
                    >
                      {submitBusy === "submit" ? "Submitting…" : "Submit job…"}
                    </button>
                  </div>
                  {confirming ? (
                    <ConfirmCommandDialog
                      title="Submit this job?"
                      serverName={profileName}
                      effect={`this sends the script below to the scheduler as one batch job named ${confirming.job_name}`}
                      details={
                        <>
                          {confirming.code ? (
                            <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
                              {[submissionSummary(confirming), ...runCodeFacts(confirming.code)].map((fact) => (
                                <li key={fact}>{fact}</li>
                              ))}
                            </ul>
                          ) : (
                            submissionSummary(confirming)
                          )}
                          <JobSpecDetails preview={confirming} />
                        </>
                      }
                      command={{ state: "ready", text: confirming.script }}
                      commandLabel="Job script"
                      confirmLabel="Submit job"
                      busyLabel="Submitting…"
                      sameRun={() =>
                        sameRunNote({
                          profileId,
                          serverName: profileName,
                          jobName: confirming.job_name,
                          submittedAs: submitOutcome?.job_id,
                        })
                      }
                      onConfirm={() => submitConfirmedPlan(confirming)}
                      onCancel={() => setConfirming(null)}
                    />
                  ) : null}
                  {submitOutcome && plan ? (
                    <div style={{ marginTop: "0.5rem", padding: "0.5rem 0.75rem", borderRadius: "8px", backgroundColor: "rgba(63, 185, 80, 0.12)", border: "1px solid rgba(63, 185, 80, 0.35)", color: "var(--text)", fontSize: "0.82rem" }}>
                      Submitted as job <strong>{submitOutcome.job_id}</strong> —{" "}
                      {jobStateLabel(submitOutcome)}
                      <JobWatch
                        profileId={profileId}
                        planId={plan.id}
                        initialOutcome={submitOutcome}
                        evalProtocol={plan.eval_protocol}
                        evalPreset={plan.eval_preset}
                        builtin={plan.pipeline.source === "builtin"}
                        evaluate={plan.evaluate ?? false}
                        serverName={profileName}
                        timeLimit={submitPreview?.walltime ?? null}
                      />
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
      </PageLayout>
    </div>
  );
}
