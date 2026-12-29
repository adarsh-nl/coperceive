import { IconPlay, IconStep } from "./controls";
import { SPEEDS, formatClock, type Speed } from "./playback";
import type { EvalSeries } from "./predictionTypes";
import { histogram } from "./sceneStats";

export type Marker = { index: number; label: string };

/** A sample is flagged when its recall is below the scene median by more than this. */
const RECALL_DROP = 0.3;

/** Like `sparkPaths`, with a shared ceiling so two runs or two series sit on one scale. NaN draws as 0. */
function scaledPath(values: readonly number[], height: number, max: number): string {
  if (values.length < 2) {
    return "";
  }
  const top = height - 1;
  const ceiling = max > 1e-6 ? max : 1e-6;
  return values
    .map((value, item) => {
      const x = (item / (values.length - 1)) * 100;
      const safe = Number.isFinite(value) ? Math.max(0, value) : 0;
      const y = top - (safe / ceiling) * (top - 1);
      return `${item === 0 ? "M" : "L"}${x.toFixed(2)} ${y.toFixed(2)}`;
    })
    .join(" ");
}

function finiteMax(...lists: readonly (readonly number[])[]): number {
  let max = 0;
  for (const list of lists) {
    for (const value of list) {
      if (Number.isFinite(value) && value > max) {
        max = value;
      }
    }
  }
  return max;
}

/** Contiguous sample ranges where recall is below the scene median by more than RECALL_DROP. */
function recallDropRanges(recall: readonly number[]): { start: number; end: number }[] {
  const known = recall.filter((value) => Number.isFinite(value)).sort((a, b) => a - b);
  if (known.length === 0) {
    return [];
  }
  const middle = Math.floor(known.length / 2);
  const low = known[middle - 1];
  const high = known[middle];
  const median = known.length % 2 === 1 ? (high ?? 0) : ((low ?? 0) + (high ?? 0)) / 2;
  const ranges: { start: number; end: number }[] = [];
  recall.forEach((value, index) => {
    if (!Number.isFinite(value) || value >= median - RECALL_DROP) {
      return;
    }
    const last = ranges[ranges.length - 1];
    if (last && last.end === index - 1) {
      last.end = index;
    } else {
      ranges.push({ start: index, end: index });
    }
  });
  return ranges;
}

type TimelineProps = {
  length: number;
  index: number;
  timeUs: number | null;
  times: readonly number[];
  playing: boolean;
  /** Playback is holding on a sample until its point clouds arrive. */
  buffering?: boolean;
  /** Media time (µs) buffered ahead of the playhead, for the buffer bar. */
  bufferedAheadUs?: number;
  /** Media time (µs) the buffer target asks for, for the buffer bar's tooltip. */
  bufferTargetUs?: number;
  speed: Speed;
  loop: boolean;
  disabled: boolean;
  /** Boxes drawn at each sample (agents and classes shown), for the histogram. */
  boxes: number[];
  markers: Marker[];
  /** Samples where the scene has lidar but no sweep arrived. */
  sweepGaps?: readonly number[];
  /** Per-sample precision, recall and FP count of the selected output of run A. */
  evalSeries?: EvalSeries | null;
  /** The same for run B in compare mode, drawn thinner. */
  evalCompare?: EvalSeries | null;
  /** Samples with an agent-disagreement score above 0, drawn as tall notches. */
  disagreementMarks?: readonly number[];
  /** Runs of samples with a feature map, drawn as a band under the track. */
  featureRanges?: readonly { start: number; end: number }[];
  /** The first sample after the maps stop, and why: drawn as an open diamond. */
  featureStop?: { sample: number; text: string } | null;
  onIndex: (index: number) => void;
  onStep: (delta: number) => void;
  onToggle: () => void;
  onSpeed: (speed: Speed) => void;
  onLoop: () => void;
};

export default function Timeline({
  length,
  index,
  timeUs,
  times,
  playing,
  buffering = false,
  bufferedAheadUs = 0,
  bufferTargetUs = 0,
  speed,
  loop,
  disabled,
  boxes,
  markers,
  sweepGaps = [],
  evalSeries = null,
  evalCompare = null,
  disagreementMarks = [],
  featureRanges = [],
  featureStop = null,
  onIndex,
  onStep,
  onToggle,
  onSpeed,
  onLoop,
}: TimelineProps) {
  const last = Math.max(length - 1, 0);
  const place = length > 1 ? (Math.min(index, last) / last) * 100 : 0;
  const stamp = timeUs === null ? "0.0 s" : formatClock(timeUs);
  const dropRanges = evalSeries ? recallDropRanges(evalSeries.recall) : [];
  const fpMax = evalSeries ? finiteMax(evalSeries.fp, evalCompare?.fp ?? []) : 0;
  const evalHeight = 28;

  function seek(clientX: number, target: HTMLElement) {
    const box = target.getBoundingClientRect();
    if (box.width <= 0 || length < 2) {
      return;
    }
    const ratio = Math.min(1, Math.max(0, (clientX - box.left) / box.width));
    onIndex(Math.round(ratio * last));
  }

  const ticks: { left: number; label: string; edge: "start" | "mid" | "end" }[] = [];
  if (length > 1) {
    const count = 2;
    for (let step = 0; step <= count; step += 1) {
      const at = Math.round((last * step) / count);
      const time = times[at];
      ticks.push({
        left: (at / last) * 100,
        label: typeof time === "number" ? formatClock(time) : "",
        edge: step === 0 ? "start" : step === count ? "end" : "mid",
      });
    }
  }
  const bars = histogram(boxes, 120);
  // The Netflix-style buffer bar: from the playhead to the end of what is loaded
  // ahead, as a fraction of the whole timeline. The tooltip names the seconds.
  const bufferedAhead = Math.max(0, bufferedAheadUs);
  // Both are media time; the tooltip speaks in playback seconds like the clock.
  const playbackSeconds = bufferedAhead / 1_000_000 / speed;
  const targetPlaybackSeconds = bufferTargetUs / 1_000_000 / speed;
  // The track maps samples to equal widths, so the bar ends at the last sample in
  // the buffered media run (its own recorded gaps, not an assumed frame rate).
  let bufferedEnd = Math.min(index, last);
  let bufferedMedi = 0;
  while (bufferedEnd < last && bufferedMedi < bufferedAhead) {
    const gap = (times[bufferedEnd + 1] ?? 0) - (times[bufferedEnd] ?? 0);
    bufferedMedi += gap > 0 ? gap : 100_000;
    bufferedEnd += 1;
  }
  const bufferedPercent = length > 1 ? (bufferedEnd / last) * 100 : 0;
  const total = times.length > 0 ? formatClock(times[times.length - 1] ?? 0) : "0.0 s";
  const speedChoices = SPEEDS.filter((item) => item <= 2 || item === speed);

  const isReplay = !playing && !loop && index >= last && length > 1;

  return (
    <section className="timeline" aria-label="Timeline">
      <div className="timeline-tools">
        <button
          type="button"
          className="icon ghost"
          disabled={disabled}
          aria-label="Step back"
          onClick={() => onStep(-1)}
        >
          <IconStep direction={-1} />
        </button>
        <button
          type="button"
          className="icon primary"
          onClick={onToggle}
          disabled={disabled}
          aria-label={playing ? "Pause" : isReplay ? "Replay" : "Play"}
          title={playing ? "Pause" : isReplay ? "Replay" : "Play"}
          data-replay={isReplay ? "true" : undefined}
        >
          <IconPlay playing={playing} replay={isReplay} />
        </button>
        <button
          type="button"
          className="icon ghost"
          disabled={disabled}
          aria-label="Step forward"
          onClick={() => onStep(1)}
        >
          <IconStep direction={1} />
        </button>
        <p className="clock num">
          <strong>{stamp}</strong>
          <span className="clock-total"> / {total}</span>
          <span className="clock-sample">
            {" "}
            · sample {length === 0 ? 0 : Math.min(index, last) + 1} / {length}
          </span>
          {buffering ? (
            <span className="buffering" role="status" title="Waiting for this sample's point clouds before moving on">
              {" "}
              · Buffering…
            </span>
          ) : null}
        </p>
        <span className="timeline-spacer" />
        <div className="seg speed-seg" role="group" aria-label="Speed">
          {speedChoices.map((item) => (
            <button
              key={item}
              type="button"
              aria-pressed={item === speed}
              aria-label={`Speed ${item}×`}
              onClick={() => onSpeed(item)}
            >
              {item}×
            </button>
          ))}
        </div>
        <button type="button" className="ghost loop-btn" aria-pressed={loop} aria-label="Loop" title="Loop (L)" onClick={onLoop}>
          Loop
        </button>
        <details className="keys">
          <summary>Keys</summary>
          <div className="keys-pop" role="region" aria-label="Keyboard shortcuts">
            <p>
              <kbd>Space</kbd> play or pause
            </p>
            <p>
              <kbd>←</kbd> <kbd>→</kbd> step
            </p>
            <p>
              <kbd>L</kbd> loop
            </p>
            <p>
              <kbd>[</kbd> <kbd>]</kbd> speed
            </p>
            <p>
              <kbd>P</kbd> <kbd>N</kbd> previous or next scene
            </p>
            <p>
              <kbd>1</kbd>–<kbd>5</kbd> viewpoints
            </p>
            <p>
              <kbd>3</kbd> toggles chase
            </p>
            <p>
              <kbd>C</kbd> camera strip
            </p>
            <p>
              <kbd>M</kbd> measure; then <kbd>Tab</kbd> and <kbd>Enter</kbd> pick boxes
            </p>
            <p>
              <kbd>Esc</kbd> clears a measurement, then closes the split camera
            </p>
          </div>
        </details>
      </div>
      <div className="timeline-body">
        <span className="hist-label">boxes in range</span>
        <div className="timeline-chart">
          <div className="ticks" aria-hidden="true">
            {ticks.map((tick) => (
              <span key={tick.left} className={`tick ${tick.edge} num`} style={{ left: `${tick.left}%` }}>
                {tick.label}
              </span>
            ))}
          </div>
          <div className="hist" aria-hidden="true" title="Boxes drawn at each sample">
            {bars.bars.map((value, item) => (
              <i
                key={item}
                className={bars.bars.length > 1 && item / (bars.bars.length - 1) <= place / 100 ? "past" : undefined}
                style={{ height: `${bars.max > 0 ? Math.max(4, (value / bars.max) * 100) : 4}%` }}
              />
            ))}
          </div>
          <div
            className="track"
            role="slider"
            aria-label="Sample"
            aria-valuemin={0}
            aria-valuemax={last}
            aria-valuenow={Math.min(index, last)}
            aria-valuetext={`${stamp}, sample ${length === 0 ? 0 : Math.min(index, last) + 1} of ${length}`}
            tabIndex={0}
            onPointerDown={(event) => {
              if (event.button !== 0) {
                return;
              }
              const track = event.currentTarget;
              track.setPointerCapture(event.pointerId);
              seek(event.clientX, track);
            }}
            onPointerMove={(event) => {
              if (!event.currentTarget.hasPointerCapture(event.pointerId)) {
                return;
              }
              seek(event.clientX, event.currentTarget);
            }}
            onKeyDown={(event) => {
              if (event.key === "ArrowLeft" || event.key === "ArrowRight" || event.key === "Home" || event.key === "End") {
                event.stopPropagation();
              }
              if (event.key === "ArrowLeft") {
                event.preventDefault();
                onStep(-1);
              } else if (event.key === "ArrowRight") {
                event.preventDefault();
                onStep(1);
              } else if (event.key === "Home") {
                onIndex(0);
              } else if (event.key === "End") {
                onIndex(last);
              }
            }}
          >
            <span className="track-fill" style={{ width: `${place}%` }} />
            {length > 1 ? (
              <span
                className="track-buffered"
                data-buffered-us={Math.round(bufferedAhead)}
                data-target-us={Math.round(bufferTargetUs)}
                data-buffered-fraction={(
                  Math.min(1, bufferTargetUs > 0 ? bufferedAhead / bufferTargetUs : 0)
                ).toFixed(3)}
                title={`${playbackSeconds.toFixed(1)} s buffered ahead${
                  bufferTargetUs > 0 ? ` of ${targetPlaybackSeconds.toFixed(1)} s` : ""
                }`}
                aria-label={`${playbackSeconds.toFixed(1)} s buffered ahead`}
                style={{
                  position: "absolute",
                  left: `${place}%`,
                  top: "6px",
                  height: "2px",
                  width: `${Math.min(100 - place, bufferedPercent)}%`,
                  borderRadius: "1px",
                  background: "color-mix(in srgb, var(--muted) 70%, transparent)",
                  pointerEvents: "none",
                }}
              />
            ) : null}
            {markers.map((marker) => (
              <span
                key={`${marker.index}-${marker.label}`}
                className="marker"
                style={{ left: `${length > 1 ? (marker.index / last) * 100 : 0}%` }}
                title={marker.label}
              />
            ))}
            {sweepGaps.map((gap) => (
              <span
                key={`gap-${gap}`}
                className="marker marker-gap"
                style={{ left: `${length > 1 ? (gap / last) * 100 : 0}%` }}
                title={`No lidar sweep at sample ${gap + 1}`}
              />
            ))}
            {disagreementMarks.map((mark) => (
              <span
                key={`disagree-${mark}`}
                className="marker marker-disagree"
                style={{ left: `${length > 1 ? (mark / last) * 100 : 0}%` }}
                title={`Agents disagree at sample ${mark + 1}`}
              />
            ))}
            {featureRanges.map((range) => (
              <span
                key={`feature-${range.start}`}
                className="marker marker-feature"
                style={{
                  left: `${length > 1 ? (range.start / last) * 100 : 0}%`,
                  width: `${length > 1 ? (Math.max(range.end - range.start, 0.5) / last) * 100 : 100}%`,
                }}
                title={
                  range.start === range.end
                    ? `Feature map at sample ${range.start + 1}`
                    : `Feature maps from sample ${range.start + 1} to ${range.end + 1}`
                }
              />
            ))}
            {featureStop ? (
              <span
                className="marker marker-feature-stop"
                style={{ left: `${length > 1 ? (featureStop.sample / last) * 100 : 0}%` }}
                title={featureStop.text}
              />
            ) : null}
            {dropRanges.map((range) => (
              <span
                key={`recall-${range.start}`}
                className="marker marker-range"
                style={{
                  left: `${length > 1 ? (range.start / last) * 100 : 0}%`,
                  width: `${length > 1 ? ((range.end - range.start) / last) * 100 : 0}%`,
                }}
                title={`Recall below the scene median by more than ${RECALL_DROP}`}
              />
            ))}
            <span className="track-thumb" style={{ left: `${place}%` }} aria-hidden="true" />
          </div>
          {evalSeries ? (
            <div className="sparks" aria-hidden="true">
              <div className="spark spark-eval">
                <span>Precision · Recall</span>
                <svg viewBox={`0 0 100 ${evalHeight}`} preserveAspectRatio="none">
                  {evalCompare ? (
                    <>
                      <path className="b" d={scaledPath(evalCompare.precision, evalHeight, 1)} fill="none" stroke="var(--eval-tp)" />
                      <path className="b" d={scaledPath(evalCompare.recall, evalHeight, 1)} fill="none" stroke="var(--eval-miss)" />
                    </>
                  ) : null}
                  <path d={scaledPath(evalSeries.precision, evalHeight, 1)} fill="none" stroke="var(--eval-tp)" />
                  <path d={scaledPath(evalSeries.recall, evalHeight, 1)} fill="none" stroke="var(--eval-miss)" />
                </svg>
              </div>
              <div className="spark spark-eval">
                <span>FP</span>
                <svg viewBox={`0 0 100 ${evalHeight}`} preserveAspectRatio="none">
                  <defs>
                    <linearGradient id="spark-eval-fp" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="0%" stopColor="var(--eval-fp)" stopOpacity="0.38" />
                      <stop offset="100%" stopColor="var(--eval-fp)" stopOpacity="0" />
                    </linearGradient>
                  </defs>
                  <path
                    d={`${scaledPath(evalSeries.fp, evalHeight, fpMax)} L100 ${evalHeight.toFixed(2)} L0 ${evalHeight.toFixed(2)} Z`}
                    fill="url(#spark-eval-fp)"
                  />
                  {evalCompare ? (
                    <path className="b" d={scaledPath(evalCompare.fp, evalHeight, fpMax)} fill="none" stroke="var(--eval-fp)" />
                  ) : null}
                  <path d={scaledPath(evalSeries.fp, evalHeight, fpMax)} fill="none" stroke="var(--eval-fp)" />
                </svg>
              </div>
            </div>
          ) : null}
          <span className="playhead" style={{ left: `${place}%` }}>
            <span className={place > 84 ? "flag num end" : "flag num"}>{stamp}</span>
          </span>
        </div>
        <span className="gap-legend num" title="Samples where the scene has lidar but no sweep arrived">
          {sweepGaps.length > 0 ? (
            <>
              <i aria-hidden="true" /> {sweepGaps.length} sweep {sweepGaps.length === 1 ? "gap" : "gaps"}
            </>
          ) : null}
        </span>
      </div>
    </section>
  );
}
