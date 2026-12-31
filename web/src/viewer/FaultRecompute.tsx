// SPDX-License-Identifier: Apache-2.0
/**
 * "Detections of these faults" in the fault studio: hand what is on screen to New experiment
 * in the main window, or to Sweeps as the start of a sweep, follow the jobs submitted there, and
 * show the finished run beside its clean run in the existing compare. This window plans and
 * submits nothing, and it reads the notes of the main window's job watch; it asks the scheduler
 * nothing itself.
 */
import { useCallback, useEffect, useState } from "react";
import { askStudioJob, canAskStudioJob, studioJobs } from "../desktop/local";
import type { StudioJob, StudioRequest } from "../desktop/studioJob";
import { sweepFaults, sweepScene } from "../desktop/studioSweep";
import type { ModelChoice } from "./faultStudio";
import type { RunInfo } from "./predictionTypes";
import {
  cleanRunsFor,
  describesScene,
  enterAgain,
  jobChoice,
  jobDiffers,
  jobLine,
  jobNews,
  runCommand,
  runRepair,
  runsOfState,
  setsFaults,
  shownResults,
  studioRequest,
  studioSweep,
  type PanelState,
  type RepairsOf,
} from "./studioRecompute";

type Notes = { planned: StudioRequest | null; jobs: StudioJob[] };

/** The notes, read once, when the shell says they changed, and when the window gets the focus. */
function useStudioNotes(inApp: boolean): { notes: Notes; problem: string; reread: () => void } {
  const [notes, setNotes] = useState<Notes>({ planned: null, jobs: [] });
  const [problem, setProblem] = useState("");
  const reread = useCallback(() => {
    if (!inApp) return;
    void studioJobs()
      .then((read) => {
        setNotes(read);
        setProblem("");
      })
      .catch((error: unknown) => setProblem(`The jobs were not read: ${String(error)}. New experiment in the main window has them.`));
  }, [inApp]);
  useEffect(() => {
    reread();
    window.addEventListener("coperceive-studio-jobs", reread);
    window.addEventListener("focus", reread);
    return () => {
      window.removeEventListener("coperceive-studio-jobs", reread);
      window.removeEventListener("focus", reread);
    };
  }, [reread]);
  return { notes, problem, reread };
}

/** Why what is on screen is no sweep, with what to change; "" when it can be one. */
function noSweep({ spec, sceneId }: PanelState): string {
  if (spec === null || !setsFaults(spec)) return "Set at least one fault, and wait for its preview, to make a sweep.";
  const faults = sweepFaults(spec);
  return "error" in faults ? faults.error : sweepScene(sceneId);
}

const jobKey = (job: StudioJob) => `${job.server_name}|${job.job_id}`;
const titles = (choices: readonly ModelChoice[]) => choices.map((item) => item.model.title ?? item.model.key).join(", ");

export default function FaultRecompute({
  state,
  choices,
  repairsOf,
  runs,
  onCompare,
  onLoad,
}: {
  state: PanelState;
  choices: readonly ModelChoice[];
  repairsOf: RepairsOf;
  runs: RunInfo[] | null;
  onCompare: (cleanRunId: string, faultedRunId: string) => void;
  /** Set the panel to a job's faults and to the model and repair it can choose for that job. */
  onLoad: (spec: string, choice: Pick<PanelState, "model" | "repair">) => void;
}) {
  const inApp = canAskStudioJob();
  const { notes, problem, reread } = useStudioNotes(inApp);
  const [said, setSaid] = useState("");
  const [copied, setCopied] = useState("");
  const faults = state.spec !== null && setsFaults(state.spec);
  const { ready, waiting } = runsOfState(runs, state);
  const described = (runs ?? []).filter((run) => describesScene(run, state.sceneId));
  const results = shownResults(ready).map((item) => {
    const cleanRuns = cleanRunsFor(described, item.run);
    return { ...item, cleanRuns, clean: cleanRuns.find((found) => found.options.length === 0)?.run ?? null };
  });
  const jobs = notes.jobs.filter((job) => job.request.scene_id === state.sceneId);
  const planned = notes.planned?.scene_id === state.sceneId ? notes.planned : null;
  const command = runCommand(state);
  const reached = choices.filter((item) => !item.disabled);
  const refused = choices.filter((item) => item.disabled);
  const sweepProblem = noSweep(state);

  const ask = (request: StudioRequest | null) => {
    setSaid("");
    void askStudioJob(request)
      .then((shown) => {
        const screen = request?.sweep ? "Sweeps" : "New experiment";
        setSaid(shown ? `${screen} is open in the main window.` : "The main window did not open. Open it, then try again.");
        reread();
      })
      .catch((error: unknown) => setSaid(String(error)));
  };
  // The clean job is for the model of the run it stands beside, also when none is chosen here.
  const cleanRequest = (result: RunInfo): StudioRequest => {
    const recorded = result.run.provenance;
    const request = studioRequest(state, true);
    return recorded?.plugin && recorded.model ? { ...request, plugin: recorded.plugin, model: recorded.model } : request;
  };
  const copy = () => {
    void (async () => {
      await navigator.clipboard.writeText(command);
      setCopied("Copied the command.");
    })().catch(() => setCopied("The clipboard refused the text: select it above and copy it."));
  };

  return (
    <fieldset className="fault-group">
      <legend>Detections of these faults</legend>
      <p className="muted panel-note">
        The preview above is instant and runs no model. Detections under these faults take a cluster job of minutes, for
        every model: none runs on this computer.
        {reached.length > 0 ? ` Runs as a cluster job: ${titles(reached)}.` : ""}
        {refused.length > 0 ? ` Faults cannot be applied: ${titles(refused)}.` : ""}
      </p>
      {!inApp ? (
        <p className="muted panel-note">
          This page cannot set up a job or a sweep: only the viewer window of the desktop app can. Here, copy the command
          below, run it where the model runs, and serve its runs folder: the scored run is then listed here.
        </p>
      ) : (
        <>
          <button type="button" className="ghost" disabled={!faults} onClick={() => ask(studioRequest(state))}>
            Set up a job for these faults…
          </button>
          <p className="muted panel-note">
            {!faults
              ? "Set at least one fault, and wait for its preview, to set up a job."
              : `Opens New experiment in the main window with this scene, ${state.model ? "the model" : "no model yet"}, the faults${state.repair ? ", the repair" : ""} and the scoring step filled in. Nothing is submitted until you confirm the job script there.`}
            {faults && !state.model
              ? " Choose the model there, from the cluster's list. The ego here is the first agent of the scene: if that model has another ego and it is faulted, coperceive refuses the job before the model starts."
              : ""}
            {faults && state.spec?.startsWith("{") ? " These faults name agents of this scene, so the job is for this scene." : ""}
          </p>
          <button type="button" className="ghost" disabled={sweepProblem !== ""} onClick={() => ask(studioSweep(state))}>
            Make this a sweep…
          </button>
          <p className="muted panel-note">
            {sweepProblem ||
              `Opens Sweeps in the main window with this scene, ${state.model ? "the model" : "no model yet"}, the faults as one value each${state.repair ? ", and the repair" : ""} filled in. There you add the values to compare and see how many cells they make. Nothing is submitted until you confirm each command there.`}
          </p>
        </>
      )}
      <div aria-live="polite" className="fault-jobs">
        {said ? <p className="muted panel-note">{said}</p> : null}
        {problem ? <p className="muted panel-note">{problem}</p> : null}
        {planned ? (
          <p className="muted panel-note">
            Planned: a {planned.spec === null ? "clean" : "faulted"} job for this scene was handed to New experiment. It is not submitted.
          </p>
        ) : null}
        {jobs.map((job) => (
          <p key={jobKey(job)} className="visually-hidden">{jobNews(job)}</p>
        ))}
      </div>
      {jobs.length > 0 ? (
        <ul className="fault-agents" aria-label="Jobs of this scene">
          {jobs.map((job) => {
            const loads = jobChoice(job, choices, repairsOf);
            const differs = jobDiffers(job, state, loads);
            const { spec } = job.request;
            const here = (runs ?? []).some((run) => run.run_id === job.plan_id);
            return (
              <li key={jobKey(job)} data-state={job.state} tabIndex={-1}>
                {jobLine(job)}
                {job.state === "completed" && !here ? " Choose Open predictions on the job's page, or in Run history, to bring the run into this window." : ""}
                {differs ? ` ${differs}` : ""}
                {differs && spec !== null ? (
                  <button
                    type="button"
                    className="ghost"
                    onClick={(event) => {
                      // The button goes once its faults are on screen: the focus stays with the job.
                      event.currentTarget.closest("li")?.focus();
                      onLoad(spec, loads);
                    }}
                  >
                    Load the faults of job {job.job_id}
                  </button>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}
      {planned || jobs.length > 0 ? (
        <button type="button" className="ghost" onClick={() => ask(null)}>
          Show the job page
        </button>
      ) : null}
      {results.map(({ run, repaired, count, clean, cleanRuns }) => (
        <div key={run.run_id} className="fault-result">
          <p className="muted panel-note">
            Run {run.run_id} ({run.run.model}) has exactly these faults{state.repair ? " and this repair" : ""}.
            {state.model && state.repair?.options !== null ? "" : ` ${runRepair(run)}`}
            {count > 1 ? ` It is the newest of ${count} ${repaired ? "with" : "without"} a repair; the others can be chosen under Clean against faulted run.` : ""}
            {clean ? ` Its clean run is ${clean.run_id}.` : " No finished, scored run of the same model, checkpoint, options and protocol without faults is here."}
            {!clean && cleanRuns.length > 0
              ? ` Run ${cleanRuns[0].run.run_id} is not taken for it, because these options differ: ${cleanRuns[0].options.join(", ")}. The clean run needs the options of the faulted one.`
              : ""}
            {!clean && inApp ? ` ${enterAgain(run)}` : ""}
          </p>
          <button type="button" className="ghost" disabled={!clean} onClick={() => clean && onCompare(clean.run_id, run.run_id)}>
            Show the {repaired ? "repaired" : "faulted"} run beside the clean run
          </button>
          {!clean && inApp ? (
            <button type="button" className="ghost" onClick={() => ask(cleanRequest(run))}>
              Set up the clean job for {run.run_id}…
            </button>
          ) : null}
        </div>
      ))}
      {results.length === 0 && faults ? (
        <p className="muted panel-note">
          No finished, scored run on this scene has exactly these faults{state.model ? ", this model and this repair" : ", with any model or repair"}.
        </p>
      ) : null}
      {waiting.map(({ run, reason }) => (
        <p key={run.run_id} className="muted panel-note">
          Run {run.run_id} has these faults but is not shown as their result: {reason}.
        </p>
      ))}
      {faults ? (
        <details>
          <summary>The same run as a command</summary>
          {command ? (
            <>
              <p className="muted panel-note">
                Replace the words in capitals. Leave out <code>--option=checkpoint=…</code> for a model without a checkpoint.
              </p>
              <code className="fault-command">{command}</code>
              <button type="button" className="ghost" onClick={copy}>
                Copy command
              </button>
              {copied ? <p className="muted panel-note" role="status">{copied}</p> : null}
            </>
          ) : (
            <p className="muted panel-note">This scene&apos;s id has a comma, which --scene-ids reads as two scenes. Prepare the scene under another id.</p>
          )}
        </details>
      ) : null}
    </fieldset>
  );
}
