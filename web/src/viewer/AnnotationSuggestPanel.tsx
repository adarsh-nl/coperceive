// SPDX-License-Identifier: Apache-2.0
import { useEffect, useId, useRef, useState } from "react";
import { acceptSuggestions, readSuggestions, type Answer } from "./annotationApi";
import { plural, type PatchHistory } from "./annotationEdit";
import Field from "./AnnotationField";
import { isDrawn } from "./annotationPropagate";
import {
  acceptedRows,
  askOf,
  bulkRows,
  fitFields,
  lookHint,
  suggestionText,
  suggestSummary,
  suggestTitle,
  type SuggestAsk,
  type SuggestErrors,
  type SuggestFields,
  type Suggestions,
} from "./annotationSuggest";
import type { RunInfo } from "./predictionTypes";
import type { FrameDocument, SceneSummary } from "./types";

type Props = {
  sceneId: string;
  open: PatchHistory;
  frame: FrameDocument | null;
  agents: SceneSummary["agents"];
  names: ReadonlyMap<string, string>;
  /** The runs the viewer lists for this scene (null: still being read), and why there are none. */
  runs: RunInfo[] | null;
  runNote: string;
  /** The run chosen in the Predictions card, whose boxes the 3D view draws if it is evaluated. */
  shownRun: string;
  token: string;
  note: string;
  busy: boolean;
  /** `run`, `change`, `onDone`, `onBehind` and `onError` as for AnnotationPropagatePanel. */
  run: (work: () => Promise<void>) => Promise<void>;
  change: (send: (expected: number) => Promise<Answer<PatchHistory>>) => Promise<PatchHistory | null>;
  onDone: (text: string) => void;
  onBehind: (text: string) => Promise<void>;
  onError: (text: string) => void;
};

/** The answer on screen, the question it answers, and the ticked rows with their track ids. */
type Shown = { plan: Suggestions; ask: SuggestAsk; chosen: ReadonlyMap<number, string> };
const EMPTY: SuggestFields = { run: "", agent: "", source: "", target: "", score: "", category: "", overlap: "" };

function Choice({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: string;
  options: readonly (readonly [value: string, text: string])[];
  onChange: (value: string) => void;
}) {
  return (
    <label className="edit-field">
      <span>{label}</span>
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        {options.map(([key, text]) => (
          <option key={key} value={key}>
            {text}
          </option>
        ))}
      </select>
    </label>
  );
}

/**
 * Suggestions from a run (part of Edit boxes): the boxes a run of this scene predicted at the
 * sample on screen, offered for one agent. The server says which can be added, where each is
 * and why another is not offered. None is ticked at first and nothing is written before Add;
 * the boxes of one Add are one step of undo, and each records the run it came from.
 */
export default function AnnotationSuggestPanel(props: Props) {
  const { sceneId, open, frame, agents, names, runs, runNote, shownRun, token, note, busy, run, change, onDone, onBehind, onError } = props;
  const [kept, setKept] = useState<SuggestFields>(EMPTY);
  const [errors, setErrors] = useState<SuggestErrors>({});
  const [shown, setShown] = useState<Shown | null>(null);
  const titleId = useId();
  const titleRef = useRef<HTMLHeadingElement | null>(null);
  const headRef = useRef<HTMLHeadingElement | null>(null);
  const showRef = useRef<HTMLButtonElement | null>(null);
  // The list that takes the focus once it is drawn. It is named, not only marked: the effect of an
  // earlier render can still run after the answer came, and it would use up a mark too early.
  const focusPlan = useRef<Shown | null>(null);
  // Where focus goes once the list is gone: never to the page.
  const focusNext = useRef<"button" | null>(null);
  const focusInside = useRef(false);
  // Counts the questions: an answer that comes after the form changed is dropped.
  const question = useRef(0);

  // The list holds for the log and the sample it was read for.
  const current = shown && shown.plan.entries === open.entries && shown.plan.time_us === frame?.time_us ? shown : null;
  useEffect(() => {
    if (shown && focusPlan.current === shown) {
      // Used up even if the answer is not for what is on screen now: a list that comes back later
      // must not take the focus from where the user is then.
      focusPlan.current = null;
      if (current) {
        titleRef.current?.focus();
        return;
      }
    }
    const target = focusNext.current ?? (!current && focusInside.current ? "button" : null);
    if (target === null) return;
    focusNext.current = null;
    if (!current) {
      focusInside.current = false;
      (showRef.current ?? headRef.current)?.focus();
    }
  });

  const agentIds = agents.map((agent) => agent.agent_id);
  const fields = fitFields(kept, runs ?? [], agentIds, shownRun);
  const picked = runs?.find((item) => item.run_id === fields.run) ?? null;
  const drawn = isDrawn(frame, open);
  const waiting = busy || !drawn;
  /** Another question: the list on screen answers the old one, so it goes away. Another
   *  output starts as suggestions for its own agent. */
  const ask = (changed: Partial<SuggestFields>) => {
    question.current += 1;
    setKept({ ...fields, ...changed });
    setErrors({});
    setShown(null);
  };
  const set = (name: keyof SuggestFields) => (value: string) => ask({ [name]: value });

  const show = () => {
    if (waiting || !frame) return;
    const asked = askOf(fields, frame.time_us);
    setErrors(asked.errors);
    const sent = asked.ask;
    if (!sent) return;
    setKept(fields); // from here on another choice in the Predictions card changes nothing here
    const number = ++question.current;
    void run(async () => {
      const answer = await readSuggestions(sceneId, open.patch_id, sent, token);
      if (number !== question.current) return;
      if (!answer.ok) {
        onError(answer.message);
        return;
      }
      const plan = answer.body;
      if (plan.entries !== open.entries) {
        const message = `Patch ${open.patch_id} changed after it was read: its log has ${plural(plan.entries, "entry", "entries")} now, and the viewer had read ${open.entries}. Nothing was written.`;
        await onBehind(message);
        return;
      }
      const next = { plan, ask: sent, chosen: new Map() };
      focusPlan.current = next;
      setShown(next);
    });
  };

  const accept = current ? acceptedRows(current.plan, current.chosen) : [];
  const write = () => {
    if (busy || !current || accept.length === 0) return;
    const { plan } = current;
    void run(async () => {
      const body = await change((expected) =>
        acceptSuggestions(sceneId, open.patch_id, current.ask, plan.boxes_sha256, accept, note, expected, token),
      );
      if (!body) return;
      focusNext.current = "button";
      setShown(null);
      onDone(`Added ${plural(accept.length, "box", "boxes")} from run ${plan.run_id} in one step. Undo takes it back whole.`);
    });
  };
  const choose = (chosen: ReadonlyMap<number, string>) => {
    if (current) setShown({ ...current, chosen });
  };
  const tick = (row: number, on: boolean, track = "") => {
    const chosen = new Map(current?.chosen);
    if (on) chosen.set(row, track);
    else chosen.delete(row);
    choose(chosen);
  };

  const offered = current?.plan.suggestions.filter((item) => item.reason === null) ?? [];
  const bulk = current ? bulkRows(current.plan) : [];
  const others = current?.plan.suggestions.filter((item) => item.reason !== null) ?? [];
  const agentOptions = agents.map((agent) => [agent.agent_id, names.get(agent.agent_id) ?? agent.agent_id] as const);
  return (
    <section aria-label="Suggestions from a run">
      <h4 className="edit-history-head" ref={headRef} tabIndex={-1}>
        Suggestions from a run
      </h4>
      {!picked ? (
        <p className="muted">
          {runs === null ? "Reading the scene's runs…" : `There is no run to take suggestions from: ${runNote || "no run is listed."}`}
        </p>
      ) : (
        <>
          <p className="muted">
            Boxes a model predicted are not labels: check each one against the points. Nothing is added until you choose boxes and press Add.
          </p>
          <Choice label="Run" value={fields.run} options={(runs ?? []).map((item) => [item.run_id, item.run_id])} onChange={set("run")} />
          <p className="muted edit-step">{lookHint(picked, shownRun)}</p>
          <Choice label="Output of agent" value={fields.agent} options={agentOptions} onChange={(value) => ask({ agent: value, target: value })} />
          <Choice
            label="Source"
            value={fields.source}
            options={Object.entries(picked.run.sources).map(([name, about]) => [name, about ? `${name} (${about})` : name])}
            onChange={set("source")}
          />
          <Choice label="Add for agent" value={fields.target} options={agentOptions} onChange={set("target")} />
          <Choice
            label="Predicted class"
            value={fields.category}
            options={[["", "Every class"], ...picked.run.categories.map((name) => [name, name] as const)]}
            onChange={set("category")}
          />
          <Field name="min-score" label="Minimum score (empty: every score)" value={fields.score} error={errors.score} onChange={set("score")} />
          <p className="muted edit-step">Scores of this run: {picked.run.score_note}</p>
          <Field
            name="overlap"
            label="Already has a box from BEV IoU (empty: the evaluation's threshold)"
            value={fields.overlap}
            error={errors.overlap}
            onChange={set("overlap")}
          />
          <div className="edit-actions">
            <button ref={showRef} type="button" className="ghost" aria-disabled={waiting} onClick={show}>
              Show suggestions…
            </button>
          </div>
        </>
      )}
      {current ? (
        <div
          className="edit-plan"
          role="group"
          aria-labelledby={titleId}
          onFocus={() => {
            focusInside.current = true;
          }}
          onBlur={() => {
            focusInside.current = false;
          }}
        >
          <h5 id={titleId} ref={titleRef} tabIndex={-1}>
            {suggestTitle(current.plan, names)}
          </h5>
          <p>{suggestSummary(current.plan, names, accept.length)}</p>
          {current.plan.notes.map((text) => (
            <p key={text} className="edit-message">
              {text}
            </p>
          ))}
          {offered.length > 0 ? (
            <>
              <p className="muted">
                An added box gets no track id unless you give it one: the track ids in a run are the model's own, not the dataset's.
              </p>
              <div className="edit-actions">
                <button type="button" className="ghost" onClick={() => choose(new Map(bulk.map((row) => [row, current.chosen.get(row) ?? ""])))}>
                  Choose all {bulk.length}
                  {bulk.length < offered.length ? " that do not overlap each other" : ""}
                </button>
                <button type="button" className="ghost" onClick={() => choose(new Map())}>
                  Choose none
                </button>
              </div>
              {/* Each list is a stop of its own for Tab: a long one scrolls. */}
              <ul className="edit-places" aria-label="Suggested boxes" tabIndex={0}>
                {offered.map((item) => (
                  <li key={item.row}>
                    <label className="edit-check">
                      <input type="checkbox" checked={current.chosen.has(item.row)} onChange={(event) => tick(item.row, event.target.checked)} />
                      <span>{suggestionText(item)}</span>
                    </label>
                    {current.chosen.has(item.row) ? (
                      <Field
                        name={`track-${item.row}`}
                        label={`Track id for the box of row ${item.row} (optional)`}
                        value={current.chosen.get(item.row) ?? ""}
                        numeric={false}
                        onChange={(value) => tick(item.row, true, value)}
                      />
                    ) : null}
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          {others.length > 0 ? (
            <>
              <h6>Not offered</h6>
              <ul className="edit-places" aria-label="Boxes not offered" tabIndex={0}>
                {others.map((item) => (
                  <li key={item.row}>
                    {suggestionText(item)}. <span className="muted">Not offered: {item.reason}</span>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          <div className="edit-actions">
            <button type="button" className="ghost" aria-disabled={busy || accept.length === 0} onClick={write}>
              Add {plural(accept.length, "suggested box", "suggested boxes")}
            </button>
            <button
              type="button"
              className="link"
              onClick={() => {
                focusNext.current = "button";
                setShown(null);
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : null}
      {picked && frame && !drawn && !busy ? (
        <p className="muted edit-step">Suggestions wait until this sample is drawn with the patch as it is now.</p>
      ) : null}
    </section>
  );
}
