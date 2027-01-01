// SPDX-License-Identifier: Apache-2.0
import { useId, useMemo, useState, type ReactNode, type RefObject } from "react";
import { canAskStudioJob } from "../desktop/local";
import type { AgentInks } from "./agentPalette";
import { EyeToggle, Segmented } from "./controls";
import FaultRecompute from "./FaultRecompute";
import {
  AGENT_FIELDS,
  ALL_AGENT_FIELDS,
  AXES,
  EMPTY_DRAFT,
  SEED_FIELD,
  agentLine,
  buildSpec,
  calibrationField,
  checkField,
  cleanRuns,
  faultedRunsFor,
  firstFaultable,
  hasFaults,
  lidarsOf,
  modelChoices,
  noModelTexts,
  repairChoices,
  repairText,
  unreadablePlugins,
  withAgent,
  withValue,
  type Field,
  type ShowMode,
  type StudioDraft,
} from "./faultStudio";
import "./faultStudio.css";
import { perturbationSummary } from "./perturbationSummary";
import type { RunInfo } from "./predictionTypes";
import { draftFromSpec } from "./studioRecompute";
import type { SceneSummary, SensorRow } from "./types";
import { useFaultModels, useFaultOverlay, usePreview, type EgoSeen, type FaultStage, type LoadPoints } from "./useFaultPreview";

type Props = {
  sceneId: string;
  /** The sample on screen; the preview is of this sample. */
  timeUs: number | null;
  token: string;
  agents: SceneSummary["agents"];
  sensors: SensorRow[];
  name: (agentId: string) => string;
  stageRef: RefObject<FaultStage | null>;
  loadPoints: LoadPoints;
  hidden: Record<string, boolean>;
  pointsOn: boolean;
  pointSize: number;
  inks: AgentInks;
  runs: RunInfo[] | null;
  /** Show the two runs in the Predictions block and turn Model comparison on. */
  onCompare: (cleanRunId: string, faultedRunId: string) => void;
};

const SHOW_OPTIONS = [
  { value: "both", label: "Both" },
  { value: "sent", label: "As sent" },
  { value: "recorded", label: "Recorded" },
] as const;

/** A list with its own label element, so the label's text is its whole accessible name. */
function Choice({ label, value, disabled = false, onChange, children }: { label: string; value: string; disabled?: boolean; onChange: (value: string) => void; children: ReactNode }) {
  const id = useId();
  return (
    <div className="fault-field">
      <label htmlFor={id}>{label}</label>
      <select id={id} value={value} disabled={disabled} onChange={(event) => onChange(event.target.value)}>
        {children}
      </select>
    </div>
  );
}

function NumberField({ field, text, disabled = false, onChange }: { field: Field; text: string; disabled?: boolean; onChange: (text: string) => void }) {
  const id = useId();
  const hint = useId();
  const { error } = checkField(field, text);
  return (
    <div className="fault-field">
      <label htmlFor={id}>
        {field.label} <span className="muted">({field.unit})</span>
      </label>
      <input
        id={id}
        type="text"
        inputMode="decimal"
        value={text}
        placeholder="off"
        disabled={disabled}
        aria-invalid={error ? "true" : undefined}
        aria-describedby={error ? hint : undefined}
        onChange={(event) => onChange(event.target.value)}
      />
      {error ? (
        <span id={hint} className="fault-error">
          {error}
        </span>
      ) : null}
    </div>
  );
}

export default function FaultStudioPanel(props: Props) {
  const { sceneId, timeUs, token, agents, sensors, name, runs } = props;
  const [on, setOn] = useState(false);
  // Faults belong to the scene they were set on (agent and sensor ids differ between
  // scenes): each scene keeps its own draft while the page is open, and starts with none.
  const [drafts, setDrafts] = useState<ReadonlyMap<string, StudioDraft>>(new Map());
  const [choice, setChoice] = useState("");
  const [chosenAgent, setChosenAgent] = useState("");
  const [mode, setMode] = useState<ShowMode>("both");
  const [repair, setRepair] = useState("");
  const [egoSeen, setEgoSeen] = useState<EgoSeen | null>(null);
  const [cleanId, setCleanId] = useState("");
  const [faultedId, setFaultedId] = useState("");
  const [copied, setCopied] = useState("");

  const { models, note: modelsNote } = useFaultModels(on, token);
  const choices = useMemo(() => modelChoices(models), [models]);
  const picked = choices.find((item) => item.value === choice && !item.disabled) ?? null;
  const noModels = models !== null && choices.every((item) => item.disabled) ? noModelTexts(canAskStudioJob()) : null;
  const plugin = picked?.plugin ?? "";
  const model = picked?.model.key ?? "";
  const egoKey = JSON.stringify([sceneId, plugin, model]);
  const seen = egoSeen?.key === egoKey ? egoSeen : null;
  const ego = seen?.ego;
  const draft = drafts.get(sceneId) ?? EMPTY_DRAFT;
  const setDraft = (change: (current: StudioDraft) => StudioDraft) =>
    setDrafts((current) => new Map(current).set(sceneId, change(current.get(sceneId) ?? EMPTY_DRAFT)));
  const agentIds = useMemo(() => agents.map((agent) => agent.agent_id), [agents]);
  const built = useMemo(() => buildSpec(draft, ego, { agents: agentIds, sensors }), [draft, ego, agentIds, sensors]);
  const { preview, note, pending } = usePreview(on ? sceneId : "", timeUs, built.text, plugin, model, token, setEgoSeen);
  // While the ego is not known no agent block is sent: that answer only names the ego.
  const finding = ego === undefined && built.withheld.length > 0;
  const shown = finding ? null : preview;
  // The spec does not depend on the sample: its canonical text stays known while the next
  // sample's preview is read, until the faults, the model or the scene change.
  const specKey = JSON.stringify([egoKey, built.text]);
  const [answered, setAnswered] = useState({ key: "", spec: "" });
  const answer = shown?.spec;
  if (answer !== undefined && (answered.key !== specKey || answered.spec !== answer)) setAnswered({ key: specKey, spec: answer });
  const spec = answer ?? (!finding && answered.key === specKey ? answered.spec : null);
  const overlayNote = useFaultOverlay(props.stageRef, shown, on ? mode : "recorded", {
    hidden: props.hidden,
    pointsOn: props.pointsOn,
    pointSize: props.pointSize,
    inks: props.inks,
    loadPoints: props.loadPoints,
  });

  const agentId = agentIds.includes(chosenAgent) && chosenAgent !== ego ? chosenAgent : firstFaultable(agentIds, ego ?? agentIds[0]);
  const agent = draft.agents.get(agentId);
  const lidars = lidarsOf(sensors, agentId);
  const repairs = repairChoices(models, picked);
  const chosenRepair = repairs.find((item) => item.name === repair) ?? null;
  const clean = cleanRuns(runs);
  const cleanRun = clean.find((run) => run.run_id === cleanId) ?? clean[0] ?? null;
  const faulted = faultedRunsFor(runs, cleanRun);
  const faultedRun = faulted.find((run) => run.run_id === faultedId) ?? faulted[0] ?? null;
  const setAgent = (change: Parameters<typeof withAgent>[2]) => setDraft((current) => withAgent(current, agentId, change));
  const copy = () => {
    if (!shown) return;
    void (async () => {
      await navigator.clipboard.writeText(shown.spec);
      setCopied("Copied the fault spec.");
    })().catch(() => setCopied("The clipboard refused the text: select it above and copy it."));
  };

  const status = !sceneId
    ? "Open a scene to preview faults on it."
    : built.errors.length > 0
      ? "Fix the fields named below; nothing is previewed until every value is valid."
      : note || (finding || pending ? "Reading the preview…" : shown ? `What a model would be sent at ${shown.time_us} µs, with no model run.` : "");

  return (
    <details open>
      <summary>Fault studio</summary>
      <div className="stack fault-studio">
        <EyeToggle on={on} label="Show fault studio" onChange={() => setOn((current) => !current)} />
        {!on ? (
          <p className="muted panel-note">
            Set faults per agent and see at once what a model would be sent at the sample shown: the poses and LiDAR sweeps as
            sent, from the same rules as <code>coperceive model run --perturb</code>. No model runs here.
          </p>
        ) : (
          <div className="fault-body">
            <p className="muted panel-note" role="status">{status}</p>
            <Choice label="Model" value={picked ? choice : ""} onChange={setChoice}>
              <option value="">No model: the first agent of the scene is the ego</option>
              {choices.map((item) => (
                <option key={item.value} value={item.value} disabled={item.disabled}>
                  {item.label}
                </option>
              ))}
            </Choice>
            {modelsNote ? <p className="muted panel-note">{modelsNote}</p> : null}
            {noModels && models?.plugins.length === 0 ? <p className="muted panel-note">{noModels.list}</p> : null}
            {unreadablePlugins(models).map((text) => (
              <p key={text} className="muted panel-note">
                {text}
              </p>
            ))}
            {choices
              .filter((item) => item.disabled)
              .map((item) => (
                <p key={item.value} className="muted panel-note">
                  {item.model.title ?? item.model.key}: {item.model.summary}. {item.model.reason}
                </p>
              ))}
            {picked ? (
              <p className="muted panel-note">
                {picked.model.summary}: detections under these faults come from a run on the cluster, not from this preview.
                {picked.model.reason ? ` ${picked.model.reason}` : ""}
              </p>
            ) : null}
            <Choice label="Agent to fault" value={agentId} onChange={setChosenAgent}>
              {agentIds.map((id) => (
                <option key={id} value={id} disabled={id === ego}>
                  {name(id)}
                  {id === ego ? " (ego: never faulted)" : hasFaults(draft.agents.get(id)) ? " (faults set)" : ""}
                </option>
              ))}
            </Choice>
            {ego !== undefined ? (
              <p className="muted panel-note">
                {name(ego)} is the ego ({seen?.rule}): faults are never applied to it, so it cannot be chosen.
                {built.withheld.includes(ego) ? ` The faults set on ${name(ego)} earlier are kept but not sent.` : ""}
              </p>
            ) : null}
            {agentId ? (
              <fieldset className="fault-group">
                <legend>Faults of {name(agentId)}</legend>
                <label className="fault-check">
                  <input type="checkbox" checked={agent?.drop ?? false} onChange={(event) => setAgent((item) => ({ ...item, drop: event.target.checked }))} />
                  Leave the agent out of every frame (drop; no other fault applies then)
                </label>
                {AGENT_FIELDS.map((field) => (
                  <NumberField
                    key={field.key}
                    field={field}
                    text={agent?.fields.get(field.key) ?? ""}
                    disabled={agent?.drop}
                    onChange={(text) => setAgent((item) => ({ ...item, fields: withValue(item.fields, field.key, text) }))}
                  />
                ))}
                {sensors
                  .filter((row) => row.agent_id === agentId)
                  .map((row) => (
                    <NumberField
                      key={row.sensor_id}
                      field={{ key: row.sensor_id, label: `Dropout of ${row.sensor_id}`, unit: `${row.modality}, fraction, 0 to 1`, min: 0, max: 1 }}
                      text={agent?.dropout.get(row.sensor_id) ?? ""}
                      disabled={agent?.drop}
                      onChange={(text) => setAgent((item) => ({ ...item, dropout: withValue(item.dropout, row.sensor_id, text) }))}
                    />
                  ))}
                {lidars.map((sensor) => (
                  <details key={sensor} className="fault-calibration">
                    <summary>LiDAR calibration of {sensor}</summary>
                    {(["offset", "drift_per_s"] as const).flatMap((part) =>
                      AXES.map((axis) => {
                        const field = calibrationField(part, axis);
                        return (
                          <NumberField
                            key={field.key}
                            field={field}
                            text={agent?.calibration.get(sensor)?.get(field.key) ?? ""}
                            disabled={agent?.drop}
                            onChange={(text) =>
                              setAgent((item) => {
                                const calibration = new Map(item.calibration);
                                calibration.set(sensor, withValue(item.calibration.get(sensor) ?? new Map(), field.key, text));
                                return { ...item, calibration };
                              })
                            }
                          />
                        );
                      }),
                    )}
                  </details>
                ))}
              </fieldset>
            ) : (
              <p className="muted empty-state">This scene has no agent besides the ego, so there is nothing to fault.</p>
            )}
            <fieldset className="fault-group">
              <legend>Every cooperating agent</legend>
              {ALL_AGENT_FIELDS.map((field) => (
                <NumberField
                  key={field.key}
                  field={field}
                  text={draft.all.get(field.key) ?? ""}
                  onChange={(text) => setDraft((current) => ({ ...current, all: withValue(current.all, field.key, text) }))}
                />
              ))}
              <NumberField field={SEED_FIELD} text={draft.seed} onChange={(text) => setDraft((current) => ({ ...current, seed: text }))} />
            </fieldset>
            {built.absent.length > 0 ? (
              <p className="muted panel-note">
                The faults set on {built.absent.join(", ")} are not sent: this scene has no such agent.
              </p>
            ) : null}
            <button type="button" className="ghost" onClick={() => setDraft(() => EMPTY_DRAFT)}>
              Reset faults and seed
            </button>
            {built.errors.length > 0 ? (
              <ul className="fault-errors" aria-label="Fields to fix">
                {built.errors.map((error) => (
                  <li key={error}>{error}</li>
                ))}
              </ul>
            ) : null}
            <Segmented label="Show" value={mode} options={SHOW_OPTIONS} onChange={(value) => setMode(value as ShowMode)} />
            <ul className="eval-legend" aria-label="Fault studio legend">
              <li>Both: the sweeps of the other agents as sent, in light grey and one pixel larger, over the recorded points.</li>
              <li>As sent: only what the model would receive, coloured by agent; the recorded points are hidden.</li>
              <li>Recorded: the scene as it is, with no mark.</li>
              <li>Dashed line: from an agent's recorded pose to the pose it sends. Solid line: the sent heading, 2 m long.</li>
            </ul>
            {overlayNote ? <p className="muted panel-note">{overlayNote}</p> : null}
            {shown ? (
              <>
                <ul className="fault-agents" aria-label="What each agent sends at this sample">
                  {shown.agents.map((item) => (
                    <li key={item.agent_id} data-agent={item.agent_id} data-state={item.state}>
                      <strong title={item.agent_id}>{name(item.agent_id)}</strong>: {agentLine(item)}
                    </li>
                  ))}
                </ul>
                {shown.warnings.map((warning) => (
                  <p key={warning} className="muted panel-note">{warning}</p>
                ))}
                <p className="muted panel-note">
                  The fault spec as <code>--perturb</code> takes it (coperceive's own text for it):
                </p>
                <code className="fault-spec">{shown.spec}</code>
                <button type="button" className="ghost" onClick={copy}>
                  Copy fault spec
                </button>
                {copied ? <p className="muted panel-note">{copied}</p> : null}
              </>
            ) : null}
            <Choice label="Repair" value={chosenRepair ? repair : ""} disabled={!picked || repairs.length === 0} onChange={setRepair}>
              <option value="">No repair</option>
              {repairs.map((item) => (
                <option key={item.name} value={item.name}>
                  {item.name}
                </option>
              ))}
            </Choice>
            <p className="muted panel-note">
              {!picked
                ? noModels?.repair ?? "Choose a model: a repair method must read what the model's frames carry."
                : repairs.length === 0
                  ? "No repair method reads what this model's frames carry."
                  : chosenRepair
                    ? `${repairText(chosenRepair)}. A run gets it with --repair ${chosenRepair.name}; the preview above is before any repair.`
                    : "A repair method corrects the sent poses in a run (model run --repair); the preview shows the faults before any repair."}
            </p>
            <FaultRecompute
              state={{ sceneId, spec, ego: ego ?? null, model: picked, repair: chosenRepair }}
              choices={choices}
              repairsOf={(item) => repairChoices(models, item)}
              runs={runs}
              onCompare={props.onCompare}
              onLoad={(faults, chosen) => {
                const loaded = draftFromSpec(faults);
                if (!loaded) return;
                setDraft(() => loaded);
                setChoice(chosen.model?.value ?? "");
                setRepair(chosen.repair?.name ?? "");
              }}
            />
            <fieldset className="fault-group">
              <legend>Clean against faulted run</legend>
              <Choice label="Clean run (no fault spec)" value={cleanRun?.run_id ?? ""} disabled={clean.length === 0} onChange={setCleanId}>
                {clean.map((run) => (
                  <option key={run.run_id} value={run.run_id}>
                    {run.run_id}
                  </option>
                ))}
              </Choice>
              <Choice label="Faulted run (same model and protocol)" value={faultedRun?.run_id ?? ""} disabled={faulted.length === 0} onChange={setFaultedId}>
                {faulted.map((run) => (
                  <option key={run.run_id} value={run.run_id}>
                    {run.run_id}: {perturbationSummary(run)}
                  </option>
                ))}
              </Choice>
              <button
                type="button"
                disabled={!cleanRun || !faultedRun}
                onClick={() => cleanRun && faultedRun && props.onCompare(cleanRun.run_id, faultedRun.run_id)}
              >
                Compare in Model comparison
              </button>
              {!cleanRun || !faultedRun ? (
                <p className="muted panel-note">
                  {!cleanRun
                    ? "No evaluated run without a fault spec on this scene."
                    : "No evaluated run of the same model and protocol with a fault spec on this scene."}{" "}
                  Run <code>coperceive model run --perturb</code> with the spec above, score it with <code>coperceive eval run</code>, and
                  it is listed here.
                </p>
              ) : null}
            </fieldset>
          </div>
        )}
      </div>
    </details>
  );
}
