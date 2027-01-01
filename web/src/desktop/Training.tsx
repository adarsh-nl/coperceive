// SPDX-License-Identifier: Apache-2.0
/**
 * Training: one training as a Slurm job, written and submitted by the cluster's own
 * coperceive after the user confirmed each exact command; then its state, checkpoints and
 * curve, on request and once a minute while it runs (trainingWatch), Resume through the same
 * two steps, and Evaluate, which packages a checkpoint and opens it as a new evaluation. Kept
 * on this computer across a restart.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { ConfirmCommandDialog } from "./components/ConfirmCommandDialog";
import { PageLayout, usePageHeader } from "./components/Page";
import { errorText } from "./errors";
import { evaluationPage, handOver } from "./evaluationHandover";
import { formatBytes, type ServerEntry } from "./hpc";
import { listPipelineOptions, listServerProfiles } from "./local";
import type { PipelineEntry } from "./runPlan";
import { Field } from "./SweepArray";
import { TrainingCurves } from "./TrainingCurves";
import { observeTraining, trainingSectionId, useFollowedTraining } from "./trainingWatch";
import {
  checkpointNote,
  formProblems,
  jobStateText,
  newTrainingRunId,
  readExperiment,
  rememberTraining,
  requestFromForm,
  resumeOptions,
  savedTrainings,
  slurmLog,
  trainedModel,
  trainingCommand,
  trainingPackageCheckpoint,
  trainingPackageCommand,
  trainingResumeRequest,
  trainingSubmit,
  trainingWrite,
  typedLines,
  type SavedTraining,
  type TrainedModel,
  type TrainingCheckpoint,
  type TrainingForm,
  type TrainingPlan,
  type TrainingRequest,
} from "./trainingRuns";

const EMPTY_FORM: TrainingForm = {
  file: null, manifest: "", plugin: "", model: "", epochs: "", seed: "", changes: "", config: "", train_root: "",
  validate_root: "", resume_from: "", options: "", plugin_python: "", time_limit: "", stage_data: false, gres: "", constraint: "",
};
const column = { display: "flex", flexDirection: "column", gap: "10px" } as const;
const fields = { display: "grid", gap: "10px", gridTemplateColumns: "repeat(2, minmax(0, 1fr))" } as const;

type TextProps = { label: string; note?: string; value: string; rows?: number; onChange: (value: string) => void };

/** A labelled text field of one line, or of `rows` lines. */
function TextField({ label, note, value, rows = 1, onChange }: TextProps) {
  const shared = { className: "c-path-input", value };
  return (
    <Field label={label} note={note}>
      {(id) =>
        rows > 1
          ? <textarea id={id} {...shared} rows={rows} onChange={(event) => onChange(event.target.value)} />
          : <input id={id} {...shared} onChange={(event) => onChange(event.target.value)} />}
    </Field>
  );
}

/** Text from the server, in a block that scrolls with the keyboard too. */
const ServerText = ({ label, text }: { label: string; text: string }) => (
  <pre className="c-script" role="region" aria-label={label} tabIndex={0}>{text}</pre>
);

/** A training on its way to the scheduler: the request, its server and, once written, its script. */
type Draft = { request: TrainingRequest; profileId: string; serverName: string; plan: TrainingPlan | null };

/** One submitted training: its job's state, checkpoints and curve, Resume and Evaluate. */
function FollowedTraining({ entry, onResume }: { entry: SavedTraining; onResume: (request: TrainingRequest) => Promise<void> }) {
  const section = useRef<HTMLElement>(null);
  const { status, listing, curve, errors: failed, readAt, busy, watching, quiet, refresh } = useFollowedTraining(entry, section);
  const [packaging, setPackaging] = useState<{ checkpoint: TrainingCheckpoint; model: TrainedModel; command: string } | null>(null);
  const [from, setFrom] = useState<TrainingCheckpoint | null>(null);
  const [resume, setResume] = useState({ epochs: "", timeLimit: "", options: "" });
  const [refused, setRefused] = useState("");
  const { request, profileId, jobId } = entry;
  const runFolder = `${entry.out}/${request.run_id}`;

  const choose = (checkpoint: TrainingCheckpoint) => {
    setFrom(checkpoint);
    setResume({ epochs: String(checkpoint.epoch + 1), timeLimit: request.time_limit, options: resumeOptions(request).join("\n") });
  };
  const start = async (checkpoint: TrainingCheckpoint) => {
    const base = { ...request, time_limit: resume.timeLimit.trim(), options: typedLines(resume.options) };
    try {
      const runId = newTrainingRunId(savedTrainings()[0]?.request.run_id);
      await onResume(await trainingResumeRequest(profileId, base, checkpoint, Number(resume.epochs), runId));
      setRefused("");
    } catch (e) {
      setRefused(errorText(e));
    }
  };
  const evaluate = async (checkpoint: TrainingCheckpoint) => {
    try {
      const model = trainedModel(request.experiment);
      if (!model) throw new Error("The training kept on this computer does not name its model, so the app cannot open an evaluation of it. On the server, package the checkpoint with coperceive model package into one of this server's data or code folders, then give the archive in New evaluation.");
      setPackaging({ checkpoint, model, command: await trainingPackageCommand(profileId, request, entry.out, checkpoint) });
      setRefused("");
    } catch (e) {
      setRefused(errorText(e));
    }
  };
  // Called by the dialog with the command on screen; a failure is thrown so the dialog says it.
  const packageAndOpen = async (checkpoint: TrainingCheckpoint, model: TrainedModel, command: string) => {
    const { archive } = await trainingPackageCheckpoint(profileId, request, entry.out, checkpoint, command);
    const page = await evaluationPage();
    setPackaging(null);
    handOver(page, { profileId, ...model, checkpoint: archive, pluginPython: request.plugin_python, source: `epoch ${checkpoint.epoch} of training ${request.run_id}` });
  };
  return (
    <section ref={section} id={trainingSectionId(entry)} aria-label={`Training ${request.run_id}`} style={column}>
      <h3 style={{ margin: 0 }}>Training {request.run_id}</h3>
      <p className="c-step-note" style={{ margin: 0 }}>
        Job {jobId} on {entry.serverName}, in <span className="c-mono">{runFolder}</span>.
        {request.resume_from ? <> Continues from <span className="c-mono">{request.resume_from}</span>.</> : null}
      </p>
      <div>
        <button type="button" className="c-secondary" disabled={busy} onClick={() => void refresh()}>
          {busy ? "Asking the server…" : `Refresh ${request.run_id}`}
        </button>
        <span className="c-step-note">
          {readAt ? ` Read at ${readAt}.` : ""}
          {watching ? " While the job runs and this page is in front, it is read again every minute." : " Read again only when you choose Refresh."}
        </span>
      </div>
      {/* Always on the page, so a finished refresh is announced; a read by itself that found
          the same state is not. */}
      <div role="status" aria-live={quiet ? "off" : "polite"} aria-label={`State of ${request.run_id}`}>
        {status ? <p className="c-page-note" style={{ margin: 0 }}>{jobStateText(status, listing, runFolder, entry.log)}</p> : null}
        {listing !== undefined ? <p className="c-page-note" style={{ margin: 0 }}>{checkpointNote(listing, status)}</p> : null}
      </div>
      {[...failed, ...(refused ? [refused] : [])].map((text) => <p key={text} role="alert" className="c-banner is-danger">{text}</p>)}
      {listing && listing.checkpoints.length > 0 ? (
        <table aria-label={`Checkpoints of ${request.run_id}`} className="c-sweep-tasks">
          <thead>
            <tr>
              {["Epoch", "File", "Size", "Written (UTC)", `Validation ${listing.metric} (${listing.better} is better)`, "Actions"].map((name) => (
                <th key={name} scope="col">{name}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {listing.checkpoints.map((item) => (
              <tr key={item.name}>
                <td>{item.epoch}</td>
                <td className="c-mono">{item.name}{item.name === listing.best ? <strong> (best)</strong> : null}</td>
                <td>{formatBytes(item.size_bytes)}</td>
                <td>{item.modified_utc}</td>
                <td>{item.validation ?? "None"}</td>
                <td>
                  <button type="button" className="c-secondary" aria-label={`Resume from ${item.name}`} onClick={() => choose(item)}>
                    Resume
                  </button>{" "}
                  <button type="button" className="c-secondary" aria-label={`Evaluate ${item.name}`} onClick={() => void evaluate(item)}>
                    Evaluate…
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {curve !== undefined ? <TrainingCurves curve={curve} status={status} runId={request.run_id} resumeFrom={request.resume_from} /> : null}
      {from ? (
        <fieldset style={column}>
          <legend>Resume from {from.name}, as a new run</legend>
          <div style={fields}>
            <TextField label="Epochs in all" note="Finished epochs count too." value={resume.epochs} onChange={(epochs) => setResume({ ...resume, epochs })} />
            <TextField label="Time limit of the resume" note="HH:MM:SS or D-HH:MM:SS." value={resume.timeLimit} onChange={(timeLimit) => setResume({ ...resume, timeLimit })} />
            <TextField label="Plugin options of the resume" note="One key=value per line. OpenCOOD needs trust_checkpoint_pickle=true to resume: it unpickles the checkpoint. The app never fills that in." rows={2} value={resume.options} onChange={(options) => setResume({ ...resume, options })} />
          </div>
          <div>
            <button type="button" className="c-primary-wide is-blue" disabled={!/^[1-9][0-9]{0,8}$/.test(resume.epochs)} onClick={() => void start(from)}>
              Write the resume's job script…
            </button>
          </div>
        </fieldset>
      ) : null}
      {packaging ? (
        <ConfirmCommandDialog
          title="Package this checkpoint for an evaluation?"
          serverName={entry.serverName}
          effect="this runs the command below once over SSH, on the login node; it copies the checkpoint into an archive that an evaluation can load, or uses the archive already made of it, and submits nothing"
          details={
            <span>
              {packaging.checkpoint.name}, epoch {packaging.checkpoint.epoch}, {formatBytes(packaging.checkpoint.size_bytes)}. The archive takes as much
              space again. The evaluation form then opens with it filled in.
            </span>
          }
          command={{ state: "ready", text: packaging.command }}
          commandLabel="SSH command"
          confirmLabel="Package and open form"
          busyLabel="Packaging…"
          onConfirm={(command) => packageAndOpen(packaging.checkpoint, packaging.model, command)}
          onCancel={() => setPackaging(null)}
        />
      ) : null}
    </section>
  );
}

export default function Training() {
  const [profiles, setProfiles] = useState<ServerEntry[]>([]);
  const [profileId, setProfileId] = useState("");
  const [answer, setAnswer] = useState<{ profileId: string; entries: PipelineEntry[] } | null>(null);
  const [form, setForm] = useState<TrainingForm>(EMPTY_FORM);
  const [saved, setSaved] = useState<SavedTraining[]>(() => savedTrainings());
  const [draft, setDraft] = useState<Draft | null>(null);
  const [asking, setAsking] = useState<{ draft: Draft; command: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    void listServerProfiles()
      .then((entries) => {
        setProfiles(entries);
        setProfileId((current) => current || entries[0]?.id || "");
      })
      .catch((e) => setError(errorText(e)));
  }, []);

  // Another server's list, also one that arrives after the server was changed, is not used.
  const models = answer?.profileId === profileId ? answer.entries : null;
  const serverName = profiles.find((entry) => entry.id === profileId)?.profile.name ?? "the server";
  const plugins = (models ?? []).filter((entry) => entry.source === "builtin" && entry.plugin_manifest);
  const read = useMemo(() => (form.file ? readExperiment(form.file.text) : null), [form.file]);
  const experiment = read && !("error" in read) ? read : null;
  // A file names its plugin; the cluster's list says where that plugin's manifest is.
  const plugin = experiment ? experiment.plugin : form.plugin;
  const chosen = plugins.find((entry) => entry.name === plugin) ?? null;
  const filled = { ...form, manifest: chosen?.plugin_manifest ?? "", resume_from: experiment?.resume ? form.resume_from : "" };
  const problems = formProblems(filled);

  usePageHeader("training", {
    meta: saved[0]
      ? `Last training: ${saved[0].request.run_id}, job ${saved[0].jobId} on ${saved[0].serverName}`
      : "One training as a cluster job · nothing runs until you confirm each command",
  });

  // An edit drops a written, unsubmitted script; the submitted trainings stay.
  const set = (patch: Partial<TrainingForm>) => {
    setForm((current) => ({ ...current, ...patch }));
    setDraft(null);
    setNote("");
  };
  const openFile = async (file: File | undefined) => {
    if (!file) return;
    if (file.size > 1024 * 1024) setError(`${file.name} is larger than 1 MiB, so it is not an experiment file.`);
    else {
      setError("");
      set({ file: { name: file.name, text: await file.text() } });
    }
  };
  const loadModels = async () => {
    setBusy(true);
    setError("");
    await listPipelineOptions(profileId).then((entries) => setAnswer({ profileId, entries }), (e) => setError(errorText(e)));
    setBusy(false);
  };
  const ask = async (next: Draft) => {
    const command = await trainingCommand(next.profileId, next.request, next.plan?.script_sha256 ?? null);
    setAsking({ draft: next, command });
  };
  const askOrSay = (next: Draft) => {
    setError("");
    setNote("");
    void ask(next).catch((e) => setError(errorText(e)));
  };

  // Called by the dialog with the command on screen; a failure is thrown so the dialog says it.
  const confirm = async (command: string) => {
    if (!asking) return;
    const { plan, ...rest } = asking.draft;
    const { request } = rest;
    if (!plan) {
      setDraft({ ...rest, plan: await trainingWrite(rest.profileId, request, command) });
      setNote(`The job script of ${request.run_id} is written and nothing is submitted. Read it, then choose Submit training.`);
    } else {
      const jobId = await trainingSubmit(rest.profileId, request, plan.script_sha256, command);
      const entry = { ...rest, out: plan.out, jobId, jobName: plan.job_name, log: slurmLog(plan, jobId) };
      const kept = rememberTraining(entry);
      observeTraining(entry, "pending");
      setSaved(kept.saved);
      setDraft(null);
      setNote(
        `Training ${request.run_id} was submitted as job ${jobId}.` +
          (kept.kept ? "" : " The app could not keep it on this computer (its storage is full or not available): note its job id."),
      );
    }
    setAsking(null);
  };

  const input = (label: string, name: Exclude<keyof TrainingForm, "file" | "stage_data">, note?: string, rows = 1) => (
    <TextField label={label} note={note} rows={rows} value={form[name]} onChange={(value) => set({ [name]: value })} />
  );
  const select = (label: string, value: string, options: [string, string][], onChange: (value: string) => void): ReactNode => (
    <Field label={label}>
      {(id) => (
        <select id={id} className="c-select" value={value} onChange={(event) => onChange(event.target.value)}>
          {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
        </select>
      )}
    </Field>
  );
  const writing = asking?.draft.plan === null;

  return (
    <PageLayout>
      <div style={{ ...column, gap: "16px", maxWidth: "960px" }}>
        <p className="c-page-note">
          The cluster's own coperceive checks the training, writes its job script and submits it, one confirmed command at a time.
        </p>
        <section aria-label="New training" style={fields}>
          {select("Server", profileId, profiles.map((entry) => [entry.id, entry.profile.name]), (value) => { setProfileId(value); set({ plugin: "", model: "" }); })}
          <div style={{ alignSelf: "end" }}>
            <button type="button" className="c-secondary" disabled={!profileId || busy} onClick={() => void loadModels()}>
              {busy ? "Reading the cluster's models…" : "Read the cluster's models"}
            </button>
          </div>
          <Field label="Experiment file (optional)" note="An experiment with a train block, or a capsule of one. It then says the model, epochs, seed and config changes.">
            {(id) => <input id={id} type="file" accept="application/json,.json" onChange={(event) => { void openFile(event.target.files?.[0]); event.target.value = ""; }} />}
          </Field>
          {form.file ? (
            <div role="group" aria-label="Chosen experiment">
              <p style={{ margin: 0 }}>{form.file.name}{experiment ? `: ${experiment.words}.` : ""}</p>
              <button type="button" className="c-secondary" onClick={() => set({ file: null })}>Use the form instead</button>
            </div>
          ) : (
            <>
              {select("Plugin", form.plugin, [["", models === null ? "Read the cluster's models first" : "Choose a plugin"], ...plugins.map((entry): [string, string] => [entry.name, entry.name])], (value) => set({ plugin: value, model: "" }))}
              {select("Model", form.model, [["", "Choose a model"], ...Object.keys(chosen?.builtin?.models ?? {}).map((name): [string, string] => [name, name])], (value) => set({ model: value }))}
              {input("Epochs (optional)", "epochs", "All epochs of the training; empty: as many as the config says.")}
              {input("Seed (optional)", "seed", "Runs with one seed are comparable, not identical.")}
              {input("Config changes (optional)", "changes", "One section.key=value per line, for example train_params.batch_size=2.", 2)}
            </>
          )}
          {experiment?.resume ? input("Checkpoint to continue from", "resume_from", "The file on the cluster that the experiment names.") : null}
          {input("Training config", "config", "Your own config file, as an absolute path inside the server's data or code folders.")}
          {input("Training data folder", "train_root")}
          {input("Validation data folder", "validate_root")}
          {input("Plugin options (optional)", "options", "One key=value per line.", 2)}
          {input("Plugin interpreter (optional)", "plugin_python", "The full path of the plugin's own python on the cluster.")}
          {input("Time limit", "time_limit", "HH:MM:SS or D-HH:MM:SS. A job stopped at its limit keeps its finished epochs.")}
          {input("GPU request (optional)", "gres", "gpu:<count> or gpu:<type>:<count>; empty: the plugin's own.")}
          {input("Node features (optional)", "constraint", "Feature names joined by & or by |.")}
          <label style={{ display: "flex", gap: "6px", alignItems: "center" }}>
            <input type="checkbox" checked={form.stage_data} onChange={(event) => set({ stage_data: event.target.checked })} />
            Copy both data folders to the job's scratch first
          </label>
        </section>
        <div style={{ display: "flex", gap: "10px", alignItems: "center", flexWrap: "wrap" }}>
          <button
            type="button"
            className="c-primary-wide is-blue"
            disabled={problems.length > 0 || !profileId}
            onClick={() => askOrSay({ request: requestFromForm(filled, newTrainingRunId(saved[0]?.request.run_id)), profileId, serverName, plan: null })}
          >
            Write job script…
          </button>
          <span role="status" aria-label="New training">{note || problems.join(" ")}</span>
        </div>
        {error ? <p role="alert" className="c-banner is-danger">{error}</p> : null}
        {draft?.plan ? (
          <section aria-label="Written job script" style={column}>
            <h3 style={{ margin: 0 }}>Training {draft.request.run_id}, written and not submitted</h3>
            <ServerText label="What coperceive printed" text={draft.plan.lines.join("\n")} />
            <ServerText label="Job script" text={draft.plan.script} />
            <div>
              <button type="button" className="c-primary-wide is-blue" onClick={() => askOrSay(draft)}>Submit training…</button>
            </div>
          </section>
        ) : null}
        {saved.length > 0 ? (
          <p className="c-step-note" style={{ margin: 0 }}>
            The app keeps the last 20 trainings you submitted, and reads the state of one that has not ended once a minute.
          </p>
        ) : null}
        {saved.map((entry) => (
          <FollowedTraining
            key={`${entry.profileId}|${entry.request.run_id}`}
            entry={entry}
            onResume={(request) => ask({ request, profileId: entry.profileId, serverName: entry.serverName, plan: null })}
          />
        ))}
      </div>
      {asking ? (
        <ConfirmCommandDialog
          title={writing ? "Write this job script?" : "Submit this training?"}
          serverName={asking.draft.serverName}
          effect={
            writing
              ? "this runs the command below once over SSH; it checks the training, writes its job script and submits nothing"
              : "this runs the command below once over SSH; it submits the job script you read to the scheduler, or nothing if the script would now be another one"
          }
          details={asking.draft.plan ? <pre style={{ margin: 0, whiteSpace: "pre-wrap" }}>{asking.draft.plan.script}</pre> : <span>Run {asking.draft.request.run_id}, time limit {asking.draft.request.time_limit}.</span>}
          command={{ state: "ready", text: asking.command }}
          commandLabel="SSH command"
          confirmLabel={writing ? "Write job script" : "Submit training"}
          busyLabel={writing ? "Writing…" : "Submitting…"}
          onConfirm={confirm}
          onCancel={() => setAsking(null)}
        />
      ) : null}
    </PageLayout>
  );
}
