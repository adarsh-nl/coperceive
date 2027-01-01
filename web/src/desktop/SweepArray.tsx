// SPDX-License-Identifier: Apache-2.0
/**
 * Sweeps: a robustness sweep as one Slurm job array, written and submitted by the
 * cluster's own coperceive after the user confirmed each exact command, then the state of
 * every task, read only, laid out by the sweep's fault values (the results matrix). A
 * completed cell opens its run in the viewer, whose Failures section lists that run's
 * failure groups once the run is scored (the page says when it is not yet). Each cell shows
 * its score once the sweep is scored, and a finished sweep is scored from here
 * (`SweepScoresView.tsx`), with a chart of those scores under the matrix (`SweepChart.tsx`).
 * Submitted sweeps are kept on this computer to be followed again.
 *
 * A sweep can also compare several models of one plugin (`SweepModelChoice.tsx`), and start
 * from the faults of the viewer's fault studio (`useStudioSweep.ts`).
 */
import { useEffect, useId, useMemo, useRef, useState } from "react";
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
  submissionRequest,
  sweepArrayCommand,
  sweepArraySubmit,
  sweepArrayWrite,
  type ArrayCell,
  type SweepArrayPlan,
  type SweepArrayRequest,
  type SweepForm,
} from "./sweepArrayPlan";
import {
  axisLabel,
  openedCellNote,
  openSweepCell,
  rememberSweep,
  savedSweeps,
  sweepArrayStatus,
  sweepMatrix,
  taskCountLine,
  taskStateText,
  unansweredNotes,
  type ArrayTaskState,
  type ArrayTasksWatch,
  type SavedSweep,
} from "./sweepResults";
import { CellScore, OpenRunButton, SavedSweepList, SweepMatrixTable } from "./SweepResultsView";
import { SweepAgentFaults } from "./SweepAgentFaults";
import { SweepChart } from "./SweepChart";
import { SweepModelChoice } from "./SweepModelChoice";
import { datasetWarning, newComparison, relistedComparison } from "./sweepModels";
import { overModels } from "./sweepScores";
import { SweepScoresPanel } from "./SweepScoresView";
import { useStudioSweep } from "./useStudioSweep";
import { useSweepScores } from "./useSweepScores";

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
type Followed = {
  plan: SweepArrayPlan;
  request: SweepArrayRequest;
  profileId: string;
  serverName: string;
  note: string;
};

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

/** Every cell of a sweep over models, for the dialog that submits exactly these. */
function GridCells({ plan }: { plan: SweepArrayPlan }) {
  return (
    <>
      <span>
        These cells and the job script on the page are submitted, and no others: --files-sha256 names both. The list of
        staged scene files, what a checkpoint file holds and the coperceive code the tasks run are not checked.
      </span>
      <ul aria-label="Cells" style={{ margin: 0, paddingLeft: "1.1rem" }}>
        {plan.cells.map((cell) => (
          <li key={cell.run_id} className="c-mono">
            {cell.argv.join(" ")} ({cell.run_id})
          </li>
        ))}
      </ul>
    </>
  );
}

/**
 * One job array: its limits, script, task map, the results matrix and a row per task. When
 * the matrix cannot lay the cells out, `openButton` puts each task's Open run in its row.
 */
function JobArray({
  plan,
  note,
  states,
  results,
  openButton,
  children,
}: {
  plan: SweepArrayPlan;
  note: string;
  states: Map<number, ArrayTaskState> | null;
  results: React.ReactNode;
  openButton?: (cell: ArrayCell) => React.ReactNode;
  children: React.ReactNode;
}) {
  const own = overModels(plan.cells) ? "model and fault" : "fault";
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
        <summary>Task map ({plan.cells.length} tasks): each task's run id and its {own}</summary>
        <pre className="c-script">{plan.task_map}</pre>
      </details>
      <div style={{ display: "flex", gap: "10px", flexWrap: "wrap", alignItems: "center" }}>{children}</div>
      {results}
      <table aria-label="Tasks" className="c-sweep-tasks">
        <thead>
          <tr>
            <th scope="col">Task</th>
            <th scope="col">Its {own}, as coperceive wrote it</th>
            <th scope="col">Run</th>
            <th scope="col">State</th>
          </tr>
        </thead>
        <tbody>
          {plan.cells.map((cell) => (
            <tr key={cell.run_id}>
              <td>{cell.index}</td>
              <td className="c-mono">{cell.argv.join(" ")}</td>
              <td className="c-mono">{cell.run_id}</td>
              <td>
                {taskStateText(states?.get(cell.index), Boolean(plan.job_id))}
                {openButton ? <div style={{ marginTop: "4px" }}>{openButton(cell)}</div> : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

/**
 * A submitted array the page follows: each task's state on request (read only), the
 * results matrix, and Open run on a completed cell.
 */
function FollowedArray({ entry }: { entry: Followed }) {
  const [watch, setWatch] = useState<ArrayTasksWatch | null>(null);
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const { plan } = entry;
  const states = useMemo(() => new Map((watch?.tasks ?? []).map((task) => [task.index, task])), [watch]);
  const laidOut = useMemo(() => sweepMatrix(plan.cells) !== null, [plan.cells]);
  const scores = useSweepScores(entry.profileId, entry.request.run_id, plan.cells, states);
  const refreshButton = useRef<HTMLButtonElement>(null);

  const refresh = async () => {
    if (!plan.job_id) return;
    setBusy("status");
    setError("");
    const asked = sweepArrayStatus(entry.profileId, plan.job_id, plan.limits.job_name, plan.limits.tasks);
    // Both have ended before the buttons work again, also when one of them failed.
    const [answer] = await Promise.allSettled([asked, scores.read()]);
    if (answer.status === "fulfilled") setWatch(answer.value);
    else setError(errorText(answer.reason));
    setBusy("");
  };

  const open = async (cellRunId: string) => {
    setBusy(cellRunId);
    setError("");
    setNote("");
    try {
      setNote(openedCellNote(await openSweepCell(entry.profileId, entry.request, cellRunId)));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy("");
    }
  };

  return (
    <JobArray
      plan={plan}
      note={entry.note}
      states={states}
      results={
        <>
          {/* Always on the page, so a finished refresh is announced. */}
          <div role="status" aria-label="Task states">
            {watch ? (
              <>
                <p className="c-page-note" style={{ margin: 0 }}>
                  {taskCountLine(watch)}
                </p>
                {unansweredNotes(watch).map((line) => (
                  <p key={line} className="c-step-note" style={{ margin: 0 }}>
                    {line}
                  </p>
                ))}
              </>
            ) : null}
          </div>
          {error ? (
            <p role="alert" className="c-banner is-danger">
              {error}
            </p>
          ) : null}
          {/* Always on the page too, so the note after Open run is announced. */}
          <div role="status" aria-label="Opened run">
            {note ? <p className="c-page-note">{note}</p> : null}
          </div>
          <SweepScoresPanel
            scores={scores}
            entry={entry}
            states={states}
            busy={busy !== ""}
            focusAfter={refreshButton}
          />
          <SweepMatrixTable
            cells={plan.cells}
            states={states}
            submitted
            busy={busy}
            onOpen={(id) => void open(id)}
            score={scores.text}
          />
          {scores.answer?.scores ? (
            <SweepChart
              cells={plan.cells}
              scores={scores.answer.scores}
              metric={scores.metric}
              exact={scores.exact}
              model={entry.request.model}
            />
          ) : null}
        </>
      }
      openButton={
        laidOut
          ? undefined
          : (cell) => (
              <div className="c-sweep-cell">
                <CellScore text={scores.text(cell)} />
                <OpenRunButton cell={cell} task={states.get(cell.index)} busy={busy} onOpen={(id) => void open(id)} />
              </div>
            )
      }
    >
      <button
        ref={refreshButton}
        type="button"
        className="c-secondary"
        disabled={busy !== ""}
        onClick={() => void refresh()}
      >
        {busy === "status" ? "Asking the scheduler…" : "Refresh task states"}
      </button>
      <p className="c-step-note" style={{ margin: 0 }}>
        On {entry.serverName}, in <span className="c-mono">{plan.out}</span>. Refresh task states asks the scheduler,
        read only, what this command asks on the server: <code className="c-mono">{statusCommand(plan)}</code>
      </p>
    </JobArray>
  );
}

export function Field({ label, note, children }: { label: string; note?: string; children: (id: string) => React.ReactNode }) {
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

/** The page stays mounted while another one is shown; `shown` says which it is. */
export default function SweepArray({ shown = true }: { shown?: boolean }) {
  const [profiles, setProfiles] = useState<ServerEntry[]>([]);
  const [profilesRead, setProfilesRead] = useState(false);
  const [profileId, setProfileId] = useState("");
  const [models, setModels] = useState<PipelineEntry[] | null>(null);
  const [form, setForm] = useState<SweepForm>(EMPTY_FORM);
  const [runId, setRunId] = useState(() => newSweepRunId());
  const [asking, setAsking] = useState<Asking | null>(null);
  const [plan, setPlan] = useState<SweepArrayPlan | null>(null);
  const [planRequest, setPlanRequest] = useState<SweepArrayRequest | null>(null);
  const [followed, setFollowed] = useState<Followed[]>([]);
  const [saved, setSaved] = useState<SavedSweep[]>(() => savedSweeps());
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");

  // Without a server the list is read again each time the page is shown: one may be saved by then.
  const noProfiles = profiles.length === 0;
  useEffect(() => {
    if (!shown || !noProfiles) return;
    void listServerProfiles()
      .then((entries) => {
        setProfiles(entries);
        setProfilesRead(true);
        setProfileId((current) => current || entries[0]?.id || "");
        setError("");
      })
      .catch((e) => setError(errorText(e)));
  }, [shown, noProfiles]);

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
  const dropPlan = () => {
    setPlan(null);
    setPlanRequest(null);
  };
  // An edit drops only the written, unsubmitted array; the followed ones stay.
  const set = (patch: Partial<SweepForm>) => {
    setForm((current) => ({ ...current, ...patch }));
    dropPlan();
  };
  const studio = useStudioSweep({
    profiles,
    profileId,
    models,
    form,
    asking: asking !== null || busy !== "",
    setProfileId,
    setModels,
    setForm,
    dropPlan,
  });
  const fields = useRef<HTMLElement>(null);
  const show = (entry: Followed) =>
    setFollowed((current) => [entry, ...current.filter((known) => followedKey(known) !== followedKey(entry))]);
  const follow = (done: SweepArrayPlan, doneRequest: SweepArrayRequest, doneNote: string) => {
    const kept = rememberSweep({ profileId, serverName, request: doneRequest, plan: done, savedAt: Date.now() });
    setSaved(kept.saved);
    const keptNote = kept.kept
      ? ""
      : "The app could not keep this sweep on this computer (its storage is full or not available), so it stays " +
        "on this page only until the app closes: note its job id.";
    show({ plan: done, request: doneRequest, profileId, serverName, note: [doneNote, keptNote].filter(Boolean).join(" ") });
    dropPlan();
    studio.done();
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
      const listed = await listPipelineOptions(profileId);
      setModels(listed);
      setForm((now) => ({ ...now, comparison: relistedComparison(listed, now.manifest, now.comparison) }));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy("");
    }
  };

  const ask = async (submit: boolean) => {
    setError("");
    const shown = submit && plan && planRequest ? submissionRequest(planRequest, plan) : request;
    setBusy("command");
    try {
      setAsking({ submit, command: await sweepArrayCommand(profileId, shown, submit) });
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy("");
    }
  };

  // Called by the dialog with the command on screen; a failure is thrown so the dialog says it.
  const confirm = async (command: string) => {
    if (!asking) return;
    if (!asking.submit) {
      const written = await sweepArrayWrite(profileId, request, command);
      if (written.job_id) {
        follow(written, request, `This sweep was already submitted as job array ${written.job_id}; its files are kept.`);
      } else {
        setPlan(written);
        setPlanRequest(request);
      }
    } else if (plan && planRequest) {
      const done = await sweepArraySubmit(profileId, submissionRequest(planRequest, plan), command);
      follow(done, planRequest, changedLimitsNote(plan.limits, done.limits) ?? "");
    }
    setAsking(null);
  };

  const model = builtins.find((entry) => entry.plugin_manifest === form.manifest) ?? null;
  const modelNames = model?.builtin ? Object.keys(model.builtin.models) : [];
  const { comparison } = form;
  const warning = comparison && model?.builtin ? datasetWarning(model.builtin, comparison) : "";

  return (
    <PageLayout>
      <div style={{ display: "flex", flexDirection: "column", gap: "16px", maxWidth: "960px" }}>
        <p className="c-page-note">
          The cluster's own coperceive writes the job array and submits it; the app shows each command first
          and runs it only when you confirm. A task is one cell of the sweep.
        </p>
        {studio.request ? (
          <div role="status" aria-label="From the fault studio" className="c-banner" style={{ margin: 0 }}>
            <span style={{ overflowWrap: "anywhere" }}>
              <strong>Sweep from the fault studio</strong>, scene <span className="c-mono">{studio.request.scene_id}</span>.
              Each fault has the one value that was on screen. In the field you want to compare, add more values with commas
              between them; 0 is no fault in a field of one agent. Type the model's checkpoint under Model options if it
              takes one. Nothing is submitted until you confirm each command.{studio.note ? ` ${studio.note}` : ""}
            </span>
            <button
              type="button"
              className="c-secondary"
              onClick={() => {
                fields.current?.focus();
                studio.done();
              }}
            >
              Close this note
            </button>
          </div>
        ) : null}
        {profilesRead && studio.needsServer ? (
          <p role="status" aria-label="From the fault studio" className="c-banner" style={{ margin: 0 }}>
            A sweep from the fault studio needs a saved server, and this app has none. Add one under Servers, then start
            again from the fault studio.
          </p>
        ) : null}
        <section ref={fields} tabIndex={-1} aria-label="Sweep" style={{ display: "grid", gap: "10px", gridTemplateColumns: "repeat(2, minmax(0, 1fr))" }}>
          <Field label="Server">
            {(id) => <select id={id} className="c-select" value={profileId} onChange={(event) => { studio.leave(); setProfileId(event.target.value); setModels(null); set({ manifest: "", model: "", comparison: null }); }}>
              {profiles.map((entry) => (
                <option key={entry.id} value={entry.id}>
                  {entry.profile.name}
                </option>
              ))}
            </select>}
          </Field>
          <div style={{ alignSelf: "end" }}>
            <button type="button" className="c-secondary" disabled={!profileId || busy !== "" || studio.reading} onClick={() => void loadModels()}>
              {busy === "models" || studio.reading ? "Reading the cluster's models…" : "Read the cluster's models"}
            </button>
          </div>
          <Field label="Plugin">
            {(id) => <select id={id} className="c-select" value={form.manifest} onChange={(event) => set({ manifest: event.target.value, model: "", comparison: null })}>
              <option value="">{models === null ? "Read the cluster's models first" : "Choose a plugin"}</option>
              {builtins.map((entry) => (
                <option key={entry.id} value={entry.plugin_manifest ?? ""}>
                  {entry.name}
                </option>
              ))}
            </select>}
          </Field>
          <div>
            <label>
              <input
                type="checkbox"
                checked={Boolean(comparison)}
                disabled={!model?.builtin}
                onChange={(event) =>
                  set({ comparison: event.target.checked && model?.builtin ? newComparison(model.builtin.name) : null })
                }
              />{" "}
              Compare several models
            </label>
            <span className="c-step-note" style={{ display: "block" }}>
              Models of the chosen plugin, for example several fusion methods, each with its own checkpoint.
            </span>
          </div>
          {comparison && model?.builtin ? (
            <SweepModelChoice plugin={model.builtin} comparison={comparison} onChange={(next) => set({ comparison: next })} />
          ) : (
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
          )}
          <Field label="Prepared scenes folder" note="An absolute path on the cluster, inside the server's data, code or results folders.">
            {(id) => <input id={id} className="c-path-input" value={form.scenes} onChange={(event) => set({ scenes: event.target.value })} />}
          </Field>
          <Field label="Scene ids (optional)" note="Separated by commas; empty: every scene of the folder.">
            {(id) => <input id={id} className="c-path-input" value={form.sceneIds} onChange={(event) => set({ sceneIds: event.target.value })} />}
          </Field>
          <Field label="Raw data folder (optional)">
            {(id) => <input id={id} className="c-path-input" value={form.rawRoot} onChange={(event) => set({ rawRoot: event.target.value })} />}
          </Field>
          <Field label="Model options (optional)" note={comparison ? "One key=value per line; every model gets the same options." : "One key=value per line, for example checkpoint=/path/to/file."}>
            {(id) => <textarea id={id} className="c-path-input" rows={2} value={form.options} onChange={(event) => set({ options: event.target.value })} />}
          </Field>
          <Field label="Plugin interpreter (optional)" note="The full path of the plugin's own python on the cluster.">
            {(id) => <input id={id} className="c-path-input" value={form.pluginPython} onChange={(event) => set({ pluginPython: event.target.value })} />}
          </Field>
          {SWEEP_AXES.map((axis) => (
            <Field key={axis.name} label={axisLabel(axis.name)} note={`${axis.name}: values separated by commas`}>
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
          <SweepAgentFaults rows={form.agents ?? []} onChange={(agents) => set({ agents })} />
          {comparison ? (
            form.repair?.trim() ? (
              <p className="c-step-note" style={{ gridColumn: "1 / -1", margin: 0, overflowWrap: "anywhere" }}>
                The repair <span className="c-mono">{form.repair.trim()}</span> is not used while several models are
                compared. Make one sweep per model to use it.
              </p>
            ) : null
          ) : (
            <>
              <Field
                label="Repair method (optional)"
                note="A method that corrects the faulted poses of every cell before the model sees them, for example bev-grid-search."
              >
                {(id) => <input id={id} className="c-path-input" value={form.repair ?? ""} onChange={(event) => set({ repair: event.target.value })} />}
              </Field>
              <Field label="Repair options (optional)" note="One key=value per line.">
                {(id) => <textarea id={id} className="c-path-input" rows={2} value={form.repairOptions ?? ""} onChange={(event) => set({ repairOptions: event.target.value })} />}
              </Field>
            </>
          )}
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
          <span role="status">{problems.length > 0 ? problems.join(" ") : `${cellCount(request)} cells, run id ${request.run_id}.`}</span>
        </div>
        {error ? (
          <p role="alert" className="c-banner is-danger">
            {error}
          </p>
        ) : null}
        {plan ? (
          <JobArray
            plan={plan}
            note=""
            states={null}
            results={<SweepMatrixTable cells={plan.cells} states={new Map()} submitted={false} busy="" onOpen={() => undefined} />}
          >
            <button type="button" className="c-primary-wide is-blue" onClick={() => void ask(true)}>
              Submit job array…
            </button>
          </JobArray>
        ) : null}
        {followed.map((entry) => (
          <FollowedArray key={followedKey(entry)} entry={entry} />
        ))}
        <SavedSweepList
          entries={saved.filter(
            (entry) =>
              !followed.some((known) => known.profileId === entry.profileId && known.request.run_id === entry.request.run_id),
          )}
          onShow={(entry) =>
            show({
              plan: entry.plan,
              request: entry.request,
              profileId: entry.profileId,
              serverName: entry.serverName,
              note: `Kept on this computer since ${new Date(entry.savedAt).toLocaleString()}.`,
            })
          }
        />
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
          details={<>
            {warning ? <span>{warning}</span> : null}
            {asking.submit && plan ? <><Limits plan={plan} />{plan.files_sha256 ? <GridCells plan={plan} /> : null}</> : <span>{cellCount(request)} cells. The limits are printed when the files are written.</span>}
          </>}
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
