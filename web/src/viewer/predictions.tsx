import { IconInfo, Menu, Slider } from "./controls";
import PanelState from "../desktop/PanelState";
import { sameEvalProtocol } from "../desktop/runPlan";
import { PANEL_DEFINITIONS } from "../desktop/panelStates";
import { COOPERATIVE_VIEWS, STATUS_CHIPS, STATUS_STYLES, STATUS_WORDS, type LineKind, type StatusChip } from "./predictionLayer";
import { noiseLabel } from "./noiseLabel";
import { perturbationSummary } from "./perturbationSummary";
import { presetLabel, presetWarning } from "./presetWarning";
import RunCapsule from "./RunCapsule";
import { outputKey, type CooperativeCounts, type CooperativeView, type RunInfo, type RunTag } from "./predictionTypes";

const COOPERATIVE_WORDS: Record<CooperativeView, string> = {
  recovered: "Recovered",
  lost_by_fusion: "Lost by fusion",
  only_other_agent: "Only other agent",
  nobody: "Nobody",
};

/** The score slider's range and step (`scoreRange` in predictionLayer.ts). */
type ScoreRange = { min: number; max: number; step: number };

type PredictionsBlockProps = {
  /** null while the run list loads; [] when the scene has none. */
  runs: RunInfo[] | null;
  /** Shown when there are no runs, or when the frame could not be read. */
  note: string;
  runId: string;
  onRun: (runId: string) => void;
  compareId: string;
  onCompare: (runId: string) => void;
  /** `agent_id|source` of the output the card and the sparklines follow. */
  outputKey: string;
  onOutput: (key: string) => void;
  sources: readonly string[];
  hiddenSources: ReadonlySet<string>;
  onToggleSource: (source: string) => void;
  hiddenStatuses: ReadonlySet<StatusChip>;
  onToggleStatus: (chip: StatusChip) => void;
  cooperative: ReadonlySet<CooperativeView>;
  onToggleCooperative: (view: CooperativeView) => void;
  /** Rows drawn per status at this sample after the filters; null before the first frame. */
  counts: Record<StatusChip, number> | null;
  /** Boxes of a run that is not evaluated drawn at this sample; null before the first frame. */
  unscoredCount: number | null;
  /** Scene counts of the selected output, from `metrics.json`. */
  cooperativeCounts: CooperativeCounts | null;
  /** The score the slider is at, and the run's `score_threshold` it starts from. */
  score: number;
  /** The score the user has set; null when none is set. */
  chosenScore: number | null;
  scoreDefault: number | null;
  scores: ScoreRange;
  onScore: (value: number | null) => void;
  /** The server's bearer token, for the run's capsule. */
  token: string;
};

/** A 24 px line in a status style, the same dash and width ratios as the data layer. */
export function LineSample({ chip, tag = "A" }: { chip: LineKind; tag?: RunTag }) {
  const style = STATUS_STYLES[chip];
  const scale = 10;
  const dash = style.dash ? `${style.dash[0] * scale} ${style.dash[1] * scale}` : undefined;
  const offset = tag === "B" && style.dash ? ((style.dash[0] + style.dash[1]) * scale) / 2 : 0;
  return (
    <svg className="line-sample" width="24" height="6" viewBox="0 0 24 6" aria-hidden="true">
      <line
        x1="0"
        y1="3"
        x2="24"
        y2="3"
        stroke={`var(--eval-${chip})`}
        strokeWidth={1.5 * style.width}
        strokeDasharray={dash}
        strokeDashoffset={offset}
        opacity={style.opacity}
      />
    </svg>
  );
}

function Chip({
  on,
  label,
  count,
  tone,
  onClick,
}: {
  on: boolean;
  label: string;
  count?: number | null;
  tone?: string;
  onClick: () => void;
}) {
  return (
    <button type="button" className={tone ? `chip chip-${tone}` : "chip"} aria-pressed={on} onClick={onClick}>
      {label}
      {typeof count === "number" ? <span className="num">{count}</span> : null}
    </button>
  );
}

/** The controls of boxes that were compared with nothing: a run that is not evaluated for the
 * scene, or the detectors of a live session. */
export function UnscoredControls({
  sources,
  hiddenSources,
  onToggleSource,
  count,
  score,
  scores,
  onScore,
}: {
  sources: readonly string[];
  hiddenSources: ReadonlySet<string>;
  onToggleSource: (source: string) => void;
  /** Boxes drawn at this sample; null before the first frame. */
  count: number | null;
  /** The lowest score drawn; null draws every box. */
  score: number | null;
  scores: ScoreRange;
  onScore: (value: number | null) => void;
}) {
  return (
    <>
      <div className="chip-row" role="group" aria-label="Sources">
        {sources.map((source) => (
          <Chip key={source} on={!hiddenSources.has(source)} label={source} onClick={() => onToggleSource(source)} />
        ))}
      </div>
      <Slider
        label={score === null ? "Every score" : `Score ≥ ${score.toFixed(2)}`}
        value={score ?? scores.min}
        {...scores}
        valueText={score === null ? "every score" : score.toFixed(2)}
        onChange={onScore}
      />
      {score === null ? null : (
        <button type="button" className="ghost" onClick={() => onScore(null)}>
          Show every score
        </button>
      )}
      <ul className="eval-legend" aria-label="Status legend">
        <li>
          <LineSample chip="unscored" />
          <span>{STATUS_WORDS.unscored}</span>
          {count === null ? null : <span className="num">{count}</span>}
        </li>
      </ul>
    </>
  );
}

export default function PredictionsBlock({
  runs,
  note,
  runId,
  onRun,
  compareId,
  onCompare,
  outputKey: chosenOutput,
  onOutput,
  sources,
  hiddenSources,
  onToggleSource,
  hiddenStatuses,
  onToggleStatus,
  cooperative,
  onToggleCooperative,
  counts,
  unscoredCount,
  cooperativeCounts,
  score,
  chosenScore,
  scoreDefault,
  scores,
  onScore,
  token,
}: PredictionsBlockProps) {
  const run = runs?.find((item) => item.run_id === runId) ?? null;
  const others = (runs ?? []).filter((item) => item.run_id !== runId && item.evaluated);
  // eval compare refuses runs under different protocols; the menu offers only the
  // comparable ones and says plainly why the others are missing.
  const comparable = others.filter((item) => sameEvalProtocol(run?.config, item.config));
  const incompatible = others.filter((item) => !sameEvalProtocol(run?.config, item.config));
  // What the checkpoint was trained with, beside what the evaluation applied: no noise, or the run's fault spec.
  const noise = noiseLabel(run);
  const compareRun = run?.evaluated ? comparable.find((item) => item.run_id === compareId) ?? null : null;
  const compareNoise = noiseLabel(compareRun);
  // The evaluation preset this scene was scored under, and eval compare's warning when the
  // compared run's differs: shown beside the numbers, never a reason to hide them.
  const preset = run?.evaluated ? presetLabel(run.preset) : null;
  const comparePreset =
    run && compareRun
      ? presetWarning(run.run_id, [run.preset ?? null], compareRun.run_id, [compareRun.preset ?? null])
      : null;
  const isDemoRun = (item: RunInfo) => item.run_id === "demo";
  const runLabel = (item: RunInfo) => {
    if (isDemoRun(item)) {
      return "synthetic predictions";
    }
    return item.evaluated ? item.run_id : `${item.run_id} (not evaluated)`;
  };
  return (
    <details open>
      <summary>Predictions</summary>
      {runs === null ? (
        <PanelState
          compact
          kind="loading"
          title={PANEL_DEFINITIONS.predictions.loading.title}
          description={PANEL_DEFINITIONS.predictions.loading.description}
        />
      ) : null}
      {runs !== null && runs.length === 0 ? (
        <div className="pred-empty">
          <div className="pred-empty-row">
            <span>No run loaded</span>
            <button
              type="button"
              className="ghost"
              title="Open Evaluation, where finished prediction runs are imported or started"
              onClick={() => {
                if (typeof sessionStorage !== "undefined") {
                  try {
                    sessionStorage.setItem("coperceive-connect-tab", "remote");
                    sessionStorage.setItem("coperceive-hpc-tab", "evaluation");
                  } catch {}
                }
                window.location.hash = "#/connect/evaluation";
                window.dispatchEvent(new CustomEvent("coperceive-open-evaluation"));
              }}
            >
              Load run…
            </button>
          </div>
          <p className="muted">
            {PANEL_DEFINITIONS.predictions.empty.description} Overlay detections from a finished evaluation to
            compare single-agent and fused results.
          </p>
        </div>
      ) : null}
      {runs !== null && runs.length > 0 ? (
        <div className="stack">
          <Menu
            id="prediction-run"
            label="Run"
            value={runId}
            options={runs.map((item) => ({ value: item.run_id, label: runLabel(item) }))}
            onChange={onRun}
          />
          {perturbationSummary(run) ? <p>Perturbation {perturbationSummary(run)}</p> : null}
          {noise ? <p className="muted pred-noise">{noise}</p> : null}
          {compareNoise ? <p className="muted pred-noise">B: {compareNoise}</p> : null}
          {preset ? <p className="muted pred-preset">evaluation preset: {preset}</p> : null}
          {run && !run.evaluated ? (
            <PanelState
              compact
              kind="empty"
              icon={<IconInfo />}
              title={PANEL_DEFINITIONS.predictions.error.title}
              description={PANEL_DEFINITIONS.predictions.error.description}
            />
          ) : null}
          {run && !run.evaluated ? (
            <>
              <p className="muted">
                To score them against the scene's ground truth, run <code>coperceive eval run</code> with this
                run's name.
              </p>
              <UnscoredControls
                sources={sources}
                hiddenSources={hiddenSources}
                onToggleSource={onToggleSource}
                count={unscoredCount}
                score={chosenScore}
                scores={scores}
                onScore={onScore}
              />
              {note ? <p className="muted">{note}</p> : null}
              <p className="muted eval-note">
                {run.run.model} · score: {run.run.score_note}
              </p>
            </>
          ) : null}
          {run?.evaluated ? (
            <>
              <Menu
                id="prediction-compare"
                label="Compare"
                value={comparable.some((item) => item.run_id === compareId) ? compareId : ""}
                options={[{ value: "", label: "None" }, ...comparable.map((item) => ({ value: item.run_id, label: `B: ${isDemoRun(item) ? "synthetic predictions" : item.run_id}` }))]}
                onChange={onCompare}
              />
              {comparePreset ? (
                <p className="pred-warning" role="status">
                  {comparePreset.message}
                </p>
              ) : null}
              {incompatible.length > 0 ? (
                <p className="muted">
                  Only runs evaluated under the same protocol can be compared.{" "}
                  {incompatible.map((item) => (isDemoRun(item) ? "the synthetic run" : item.run_id)).join(", ")}{" "}
                  {incompatible.length === 1 ? "was" : "were"} evaluated under another protocol, so
                  the numbers cannot be compared; run <code>coperceive eval run</code> again with
                  one config.
                </p>
              ) : null}
              <Menu
                id="prediction-output"
                label="Output"
                value={chosenOutput}
                options={run.outputs.map((output) => ({
                  value: outputKey(output.agent_id, output.source),
                  label: `${output.agent_id} · ${output.source}`,
                }))}
                onChange={onOutput}
              />
              <div className="chip-row" role="group" aria-label="Sources">
                {sources.map((source) => (
                  <Chip key={source} on={!hiddenSources.has(source)} label={source} onClick={() => onToggleSource(source)} />
                ))}
              </div>
              <div className="chip-row" role="group" aria-label="Statuses">
                {STATUS_CHIPS.map((chip) => (
                  <Chip
                    key={chip}
                    on={!hiddenStatuses.has(chip)}
                    label={STATUS_WORDS[chip]}
                    count={counts ? counts[chip] : null}
                    tone={chip}
                    onClick={() => onToggleStatus(chip)}
                  />
                ))}
              </div>
              <div className="chip-row" role="group" aria-label="Cooperative views">
                {COOPERATIVE_VIEWS.map((view) => (
                  <Chip
                    key={view}
                    on={cooperative.has(view)}
                    label={COOPERATIVE_WORDS[view]}
                    count={cooperativeCounts ? cooperativeCounts[view] : null}
                    onClick={() => onToggleCooperative(view)}
                  />
                ))}
              </div>
              <Slider
                label={`Score ≥ ${score.toFixed(2)}`}
                value={score}
                {...scores}
                valueText={score.toFixed(2)}
                onChange={onScore}
              />
              {scoreDefault !== null && Math.abs(score - scoreDefault) > 1e-9 ? (
                <button type="button" className="ghost" onClick={() => onScore(null)}>
                  Back to the run's {scoreDefault.toFixed(2)}
                </button>
              ) : null}
              {note ? <p className="muted">{note}</p> : null}
              <ul className="eval-legend" aria-label="Status legend">
                {STATUS_CHIPS.map((chip) => (
                  <li key={chip}>
                    <LineSample chip={chip} />
                    <span>{STATUS_WORDS[chip]}</span>
                    {compareId ? <LineSample chip={chip} tag="B" /> : null}
                    {compareId ? <span className="muted">B</span> : null}
                  </li>
                ))}
              </ul>
              <p className="muted eval-note">
                {run.run.model} · score: {run.run.score_note}
              </p>
            </>
          ) : null}
          {run && !isDemoRun(run) ? <RunCapsule runId={run.run_id} token={token} /> : null}
        </div>
      ) : null}
    </details>
  );
}
