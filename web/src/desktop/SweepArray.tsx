// SPDX-License-Identifier: Apache-2.0
/**
 * Sweeps: a robustness sweep as one Slurm job array, written and submitted by the
 * cluster's own coperceive after the user confirmed each exact command, with the command
 * line that shows every task's state on the server.
 */
import { useEffect, useId, useMemo, useState } from "react";
import type React from "react";
import { ConfirmCommandDialog } from "./components/ConfirmCommandDialog";
import { PageLayout, usePageHeader } from "./components/Page";
import { errorText } from "./errors";
import type { ServerEntry } from "./hpc";
import { listPipelineOptions, listServerProfiles } from "./local";
import type { PipelineEntry } from "./runPlan";
import {
  ARRAY_LIMIT_MAX,
  SWEEP_AXES,
  cellCount,
  changedLimitsNote,
  formProblems,
  newSweepRunId,
  requestFromForm,
  statusCommand,
  sweepArrayCommand,
  sweepArraySubmit,
  sweepArrayWrite,
  type SweepArrayPlan,
  type SweepArrayRequest,
  type SweepForm,
} from "./sweepArrayPlan";

const EMPTY_FORM: SweepForm = {
  manifest: "",
  model: "",
  scenes: "",
  sceneIds: "",
  rawRoot: "",
  options: "",
  pluginPython: "",
  axes: {},
  seeds: "0",
  limit: 1,
  gres: "",
  constraint: "",
};

type Asking = { submit: boolean; command: string };
/** A sweep the page follows: submitted, so editing the form never drops it. */
type Followed = { plan: SweepArrayPlan; profileId: string; serverName: string; note: string };

const followedKey = (entry: Followed) => `${entry.profileId}/${entry.plan.job_id ?? ""}`;

function Limits({ plan }: { plan: SweepArrayPlan }) {
  return (
    <>
      <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
        {plan.limits.lines.map((line) => (
          <li key={line} className="c-mono">
            {line}
          </li>
        ))}
      </ul>
      {plan.warnings.length > 0 ? (
        <ul aria-label="Warnings coperceive printed" className="c-step-note" style={{ margin: 0, paddingLeft: "1.1rem" }}>
          {plan.warnings.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      ) : null}
    </>
  );
}

/** One job array: its limits, script, task map and a row per task. */
function JobArray({ plan, note, children }: { plan: SweepArrayPlan; note: string; children: React.ReactNode }) {
  return (
    <section aria-label={plan.job_id ? `Job array ${plan.job_id}` : "Job array"} style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
      <h3 style={{ margin: 0 }}>{plan.job_id ? `Job array ${plan.job_id}` : "Job array, written and not submitted"}</h3>
      {note ? <p role="status" className="c-page-note">{note}</p> : null}
      <Limits plan={plan} />
      <details>
        <summary>Job script ({plan.script.split("\n").length - 1} lines), as the cluster's coperceive wrote it</summary>
        <pre className="c-script">{plan.script}</pre>
      </details>
      <details>
        <summary>Task map ({plan.cells.length} tasks): each task's run id and its fault</summary>
        <pre className="c-script">{plan.task_map}</pre>
      </details>
      <div style={{ display: "flex", gap: "10px", flexWrap: "wrap", alignItems: "center" }}>{children}</div>
      <table aria-label="Tasks" className="c-sweep-tasks">
        <thead>
          <tr>
            <th scope="col">Task</th>
            <th scope="col">Its fault, as coperceive wrote it</th>
            <th scope="col">Run</th>
          </tr>
        </thead>
        <tbody>
          {plan.cells.map((cell) => (
            <tr key={cell.run_id}>
              <td>{cell.index}</td>
              <td className="c-mono">{cell.argv.join(" ")}</td>
              <td className="c-mono">{cell.run_id}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function Field({ label, note, children }: { label: string; note?: string; children: (id: string) => React.ReactNode }) {
  const id = useId();
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
      <label htmlFor={id} style={{ fontWeight: 500 }}>
        {label}
      </label>
      {children(id)}
      {note ? <span className="c-step-note">{note}</span> : null}
    </div>
  );
}

export default function SweepArray() {
  const [profiles, setProfiles] = useState<ServerEntry[]>([]);
  const [profileId, setProfileId] = useState("");
  const [models, setModels] = useState<PipelineEntry[] | null>(null);
  const [form, setForm] = useState<SweepForm>(EMPTY_FORM);
  const [runId, setRunId] = useState(() => newSweepRunId());
  const [asking, setAsking] = useState<Asking | null>(null);
  const [plan, setPlan] = useState<SweepArrayPlan | null>(null);
  const [planRequest, setPlanRequest] = useState<SweepArrayRequest | null>(null);
  const [followed, setFollowed] = useState<Followed[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    void listServerProfiles()
      .then((entries) => {
        setProfiles(entries);
        setProfileId((current) => current || entries[0]?.id || "");
      })
      .catch((e) => setError(errorText(e)));
  }, []);

  const profile = profiles.find((entry) => entry.id === profileId) ?? null;
  const serverName = profile?.profile.name ?? "the server";
  const request = useMemo(() => requestFromForm(form, runId), [form, runId]);
  const problems = formProblems(request);
  const latest = followed[0];

  usePageHeader("sweeps", {
    meta: latest
      ? `Job array ${latest.plan.job_id ?? ""} · ${latest.plan.limits.tasks} tasks on ${latest.serverName}`
      : "A robustness sweep as one job array · nothing runs until you confirm each command",
  });

  const builtins = (models ?? []).filter((entry) => entry.source === "builtin" && entry.plugin_manifest);
  // An edit drops only the written, unsubmitted array; the followed ones stay.
  const set = (patch: Partial<SweepForm>) => {
    setForm((current) => ({ ...current, ...patch }));
    setPlan(null);
    setPlanRequest(null);
  };
  const follow = (done: SweepArrayPlan, doneNote: string) => {
    const entry: Followed = { plan: done, profileId, serverName, note: doneNote };
    setFollowed((current) => [entry, ...current.filter((known) => followedKey(known) !== followedKey(entry))]);
    setPlan(null);
    setPlanRequest(null);
    // The next sweep written on this page gets a run id of its own.
    setRunId((current) => {
      const next = newSweepRunId();
      return next === current ? `sweep-${Number(current.slice("sweep-".length)) + 1}` : next;
    });
  };

  const loadModels = async () => {
    setBusy("models");
    setError("");
    try {
      setModels(await listPipelineOptions(profileId));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy("");
    }
  };

  const ask = async (submit: boolean) => {
    setError("");
    const shown = submit && planRequest ? planRequest : request;
    try {
      setAsking({ submit, command: await sweepArrayCommand(profileId, shown, submit) });
    } catch (e) {
      setError(errorText(e));
    }
  };

  // Called by the dialog with the command on screen; a failure is thrown so the dialog says it.
  const confirm = async (command: string) => {
    if (!asking) return;
    if (!asking.submit) {
      const written = await sweepArrayWrite(profileId, request, command);
      if (written.job_id) {
        follow(written, `This sweep was already submitted as job array ${written.job_id}; its files are kept.`);
      } else {
        setPlan(written);
        setPlanRequest(request);
      }
    } else if (plan && planRequest) {
      const done = await sweepArraySubmit(profileId, planRequest, command);
      follow(done, changedLimitsNote(plan.limits, done.limits) ?? "");
    }
    setAsking(null);
  };

  const model = builtins.find((entry) => entry.plugin_manifest === form.manifest) ?? null;
  const modelNames = model?.builtin ? Object.keys(model.builtin.models) : [];

  return (
    <PageLayout>
      <div style={{ display: "flex", flexDirection: "column", gap: "16px", maxWidth: "960px" }}>
        <p className="c-page-note">
          The cluster's own coperceive writes the job array and submits it; the app shows each command first
          and runs it only when you confirm. A task is one cell of the sweep.
        </p>
        <section aria-label="Sweep" style={{ display: "grid", gap: "10px", gridTemplateColumns: "repeat(2, minmax(0, 1fr))" }}>
          <Field label="Server">
            {(id) => <select id={id} className="c-select" value={profileId} onChange={(event) => { setProfileId(event.target.value); setModels(null); set({ manifest: "", model: "" }); }}>
              {profiles.map((entry) => (
                <option key={entry.id} value={entry.id}>
                  {entry.profile.name}
                </option>
              ))}
            </select>}
          </Field>
          <div style={{ alignSelf: "end" }}>
            <button type="button" className="c-secondary" disabled={!profileId || busy !== ""} onClick={() => void loadModels()}>
              {busy === "models" ? "Reading the cluster's models…" : "Read the cluster's models"}
            </button>
          </div>
          <Field label="Plugin">
            {(id) => <select id={id} className="c-select" value={form.manifest} onChange={(event) => set({ manifest: event.target.value, model: "" })}>
              <option value="">{models === null ? "Read the cluster's models first" : "Choose a plugin"}</option>
              {builtins.map((entry) => (
                <option key={entry.id} value={entry.plugin_manifest ?? ""}>
                  {entry.name}
                </option>
              ))}
            </select>}
          </Field>
          <Field label="Model">
            {(id) => <select id={id} className="c-select" value={form.model} onChange={(event) => set({ model: event.target.value })}>
              <option value="">Choose a model</option>
              {modelNames.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>}
          </Field>
          <Field label="Prepared scenes folder" note="An absolute path on the cluster, inside the server's data folders.">
            {(id) => <input id={id} className="c-path-input" value={form.scenes} onChange={(event) => set({ scenes: event.target.value })} />}
          </Field>
          <Field label="Scene ids (optional)" note="Separated by commas; empty: every scene of the folder.">
            {(id) => <input id={id} className="c-path-input" value={form.sceneIds} onChange={(event) => set({ sceneIds: event.target.value })} />}
          </Field>
          <Field label="Raw data folder (optional)">
            {(id) => <input id={id} className="c-path-input" value={form.rawRoot} onChange={(event) => set({ rawRoot: event.target.value })} />}
          </Field>
          <Field label="Model options (optional)" note="One key=value per line, for example checkpoint=/path/to/file.">
            {(id) => <textarea id={id} className="c-path-input" rows={2} value={form.options} onChange={(event) => set({ options: event.target.value })} />}
          </Field>
          <Field label="Plugin interpreter (optional)" note="The full path of the plugin's own python on the cluster.">
            {(id) => <input id={id} className="c-path-input" value={form.pluginPython} onChange={(event) => set({ pluginPython: event.target.value })} />}
          </Field>
          {SWEEP_AXES.map((axis) => (
            <Field key={axis.name} label={`${axis.label} (${axis.unit})`} note={`${axis.name}: values separated by commas`}>
              {(id) => (
                <input
                  id={id}
                  className="c-path-input"
                  value={form.axes[axis.name] ?? ""}
                  onChange={(event) => set({ axes: { ...form.axes, [axis.name]: event.target.value } })}
                />
              )}
            </Field>
          ))}
          <Field label="Seeds" note="Whole numbers; each seed is one more cell per combination.">
            {(id) => <input id={id} className="c-path-input" value={form.seeds} onChange={(event) => set({ seeds: event.target.value })} />}
          </Field>
          <Field label="Tasks running at once" note={`1 to ${ARRAY_LIMIT_MAX}; one at a time unless you need more.`}>
            {(id) => (
              <input
                id={id}
                className="c-path-input"
                type="number"
                min={1}
                max={ARRAY_LIMIT_MAX}
                value={form.limit}
                onChange={(event) => set({ limit: Number(event.target.value) })}
              />
            )}
          </Field>
          <Field label="GPU request (optional)" note="gpu:<count> or gpu:<type>:<count>; empty: the model's own.">
            {(id) => <input id={id} className="c-path-input" value={form.gres} onChange={(event) => set({ gres: event.target.value })} />}
          </Field>
          <Field label="Node features (optional)" note="Feature names joined by & or by |.">
            {(id) => <input id={id} className="c-path-input" value={form.constraint} onChange={(event) => set({ constraint: event.target.value })} />}
          </Field>
        </section>
        <div style={{ display: "flex", gap: "10px", alignItems: "center", flexWrap: "wrap" }}>
          <button type="button" className="c-primary-wide is-blue" disabled={problems.length > 0 || !profileId} onClick={() => void ask(false)}>
            Write job array…
          </button>
          <span role="status">{problems.length > 0 ? problems.join(" ") : `${cellCount(request)} cells, run id ${runId}.`}</span>
        </div>
        {error ? (
          <p role="alert" className="c-banner is-danger">
            {error}
          </p>
        ) : null}
        {plan ? (
          <JobArray plan={plan} note="">
            <button type="button" className="c-primary-wide is-blue" onClick={() => void ask(true)}>
              Submit job array…
            </button>
          </JobArray>
        ) : null}
        {followed.map((entry) => (
          <JobArray key={followedKey(entry)} plan={entry.plan} note={entry.note}>
            <p className="c-step-note" style={{ margin: 0 }}>
              On {entry.serverName}, in <span className="c-mono">{entry.plan.out}</span>. To see the state of each
              task, run this on the server: <code className="c-mono">{statusCommand(entry.plan)}</code>
            </p>
          </JobArray>
        ))}
      </div>
      {asking ? (
        <ConfirmCommandDialog
          title={asking.submit ? "Submit this job array?" : "Write this job array?"}
          serverName={serverName}
          effect={
            asking.submit
              ? "this runs the command below once over SSH; it submits the job array to the scheduler and records its job id"
              : "this runs the command below once over SSH; it writes the job array's script and task map and submits nothing"
          }
          details={asking.submit && plan ? <Limits plan={plan} /> : <span>{cellCount(request)} cells. The limits are printed when the files are written.</span>}
          command={{ state: "ready", text: asking.command }}
          commandLabel="SSH command"
          confirmLabel={asking.submit ? "Submit job array" : "Write job array"}
          busyLabel={asking.submit ? "Submitting…" : "Writing…"}
          onConfirm={confirm}
          onCancel={() => setAsking(null)}
        />
      ) : null}
    </PageLayout>
  );
}
