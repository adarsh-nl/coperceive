// SPDX-License-Identifier: Apache-2.0
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FrameCache } from "./cache";
import { createUpdateGate, nearestIndex, updateIntervalFor } from "./charts";
import { Menu } from "./controls";
import LineChart from "./LineChart";
import { formatClock } from "./playback";
import { loadAllPoses, type PoseLoadResult } from "./poseLoader";
import {
  POSE_CHANNELS,
  POSE_CHANNEL_ORDER,
  POSE_CONVENTION,
  buildPoseSeries,
  channelRuns,
  channelSummary,
  loadedText,
  missingText,
  unloadedSpans,
  type PoseSeries,
} from "./poseSeries";
import type { SceneSummary } from "./types";
import { chasedAgent, type PoseLog } from "./viewGoals";

type Props = {
  /** The scene on screen, or null while none is loaded: nothing is open, or the chosen scene is still loading. */
  summary: SceneSummary | null;
  /** The current sample. */
  index: number;
  /** Every pose the viewer has loaded for this scene. */
  log: PoseLog;
  /** The viewer's frame cache, as its ref: it is read when "Load all poses" runs, not while drawing. */
  cache: { readonly current: FrameCache };
  token: string;
  /** Seek the viewer to a sample. */
  onIndex: (index: number) => void;
};

/** The agent chase follows (the scene's first vehicle), else the scene's first agent. */
function defaultAgent(summary: SceneSummary): string {
  const types = new Map(summary.agents.map((agent) => [agent.agent_id, agent.agent_type]));
  return chasedAgent(types) ?? summary.agents[0]?.agent_id ?? "";
}

/** What the charts show: one agent's series as of one version of the log, and the current sample. */
type View = { index: number; version: number; agentId: string; series: PoseSeries };

/** The view for now; `previous` is returned as it is when nothing it shows has changed. */
function readView(log: PoseLog, summary: SceneSummary, agentId: string, index: number, previous?: View): View {
  const version = log.version;
  if (previous && previous.version === version && previous.agentId === agentId) {
    return previous.index === index ? previous : { ...previous, index };
  }
  const sceneId = summary.scene_id;
  const series = buildPoseSeries(summary.times_us, log.poses(sceneId, agentId), log.loadedTimes(sceneId));
  return { index, version, agentId, series };
}

function PoseCharts({ summary, index, log, cache, token, onIndex }: Props & { summary: SceneSummary }) {
  const sceneId = summary.scene_id;
  const times = summary.times_us;
  const last = Math.max(times.length - 1, 0);

  // The log is mutable and playback moves `index` at the scene's rate, so both reach the
  // charts through one gate: at most ten redraws per second, always ending on the latest.
  // The end of a "Load all poses" run goes through it too, so the count and the button agree.
  const [view, setView] = useState(() => readView(log, summary, defaultAgent(summary), index));
  const [run, setRun] = useState<{ running: boolean; result: PoseLoadResult | null }>({ running: false, result: null });
  const latest = useRef({ index, onIndex });
  const ended = useRef<PoseLoadResult | null>(null);
  const gateRef = useRef<{ request: () => void } | null>(null);
  useEffect(() => {
    latest.current = { index, onIndex };
  });
  useEffect(() => {
    const gate = createUpdateGate(() => {
      const at = latest.current.index;
      setView((previous) => readView(log, summary, previous.agentId, at, previous));
      if (ended.current) {
        setRun({ running: false, result: ended.current });
        ended.current = null;
      }
    }, updateIntervalFor(summary.times_us.length));
    gateRef.current = gate;
    const stop = log.subscribe(gate.request);
    gate.request();
    return () => {
      stop();
      gate.cancel();
      gateRef.current = null;
    };
  }, [log, summary]);
  useEffect(() => gateRef.current?.request(), [index]);

  const { agentId, series } = view;
  const drawn = useMemo(
    () => ({
      domain: { min: times[0] ?? 0, max: times[last] ?? 0 },
      marks: series.missing.map((item) => times[item] ?? 0),
      shaded: unloadedSpans(series),
      runs: POSE_CHANNEL_ORDER.map((channel) => channelRuns(series, channel)),
    }),
    [series, times, last],
  );
  const seek = useCallback(
    (timeUs: number) => {
      const nearest = nearestIndex(times, timeUs);
      if (nearest >= 0) latest.current.onIndex(nearest);
    },
    [times],
  );
  const stepBy = useCallback(
    (delta: number) => latest.current.onIndex(Math.min(last, Math.max(0, latest.current.index + delta))),
    [last],
  );
  const jump = useCallback((step: number) => latest.current.onIndex(step), []);

  const abortRef = useRef<AbortController | null>(null);
  useEffect(() => () => abortRef.current?.abort(), []);
  const loadAll = () => {
    const controller = new AbortController();
    abortRef.current = controller;
    setRun({ running: true, result: null });
    void loadAllPoses({
      times,
      isLoaded: (timeUs) => log.loadedTimes(sceneId).has(timeUs),
      // A prefetch: playback's own request for a sample keeps priority and survives a cancel here.
      // The cache tells the log about a frame it fetches, not about one it still holds, so the
      // frame is recorded here too (recording twice changes nothing). Not after this run was
      // let go: by then the viewer may be on another scene.
      load: async (timeUs, signal) => {
        const frame = await cache.current.loadFrame(sceneId, timeUs, token, { needed: false, signal });
        if (!signal.aborted) log.record(frame);
      },
      signal: controller.signal,
    }).then((result) => {
      if (abortRef.current !== controller) return;
      abortRef.current = null;
      ended.current = result;
      gateRef.current?.request();
    });
  };

  if (summary.agents.length === 0 || times.length === 0) {
    return <p className="muted">This scene has no agent poses to chart.</p>;
  }
  const at = Math.min(view.index, last);
  const timeUs = times[at] ?? 0;
  const complete = series.loadedCount >= times.length;
  const failed = run.result && run.result.failed > 0 ? run.result : null;
  return (
    <div className="pose-body" data-loaded={series.loadedCount} data-missing={series.missing.length}>
      <Menu
        id="pose-agent"
        label="Agent"
        value={agentId}
        options={summary.agents.map((agent) => ({ value: agent.agent_id, label: agent.display_name || agent.agent_id }))}
        onChange={(next) => setView((previous) => readView(log, summary, next, previous.index, previous))}
      />
      {POSE_CHANNEL_ORDER.map((channel, item) => {
        const info = POSE_CHANNELS[channel];
        const text = channelSummary(series, channel, at);
        return (
          <LineChart
            key={channel}
            name={`${info.label} over time`}
            label={info.label}
            help={channel === "speed" ? info.help : `${info.help} ${POSE_CONVENTION}`}
            now={text.now}
            range={text.range}
            summary={`${text.text} At ${formatClock(timeUs)}, sample ${at + 1} of ${times.length}.`}
            runs={drawn.runs[item] ?? []}
            domain={drawn.domain}
            minSpan={info.minSpan}
            cursor={timeUs}
            marks={drawn.marks}
            shaded={drawn.shaded}
            step={at}
            lastStep={last}
            onSeek={seek}
            onStep={stepBy}
            onJump={jump}
          />
        );
      })}
      <p className="pose-legend">
        <i className="pose-key-mark" aria-hidden="true" /> <span className="pose-missing">{missingText(series.missing.length)}</span>
        {complete ? null : (
          <>
            {" · "}
            <i className="pose-key-shade" aria-hidden="true" /> not loaded yet
          </>
        )}
      </p>
      <div className="pose-load">
        {run.running ? (
          <>
            <progress max={times.length} value={series.loadedCount} aria-label="Poses loaded" />
            <span className="pose-loaded num">
              Loading poses: {series.loadedCount} of {times.length} samples.
            </span>
            <button type="button" className="ghost" onClick={() => abortRef.current?.abort()}>
              Cancel
            </button>
          </>
        ) : (
          <>
            <span className="pose-loaded num">
              {run.result?.cancelled && !complete ? "Stopped. " : ""}
              {loadedText(series.loadedCount, times.length)}
            </span>
            {complete ? null : (
              <button type="button" className="ghost" onClick={loadAll}>
                Load all poses
              </button>
            )}
          </>
        )}
      </div>
      {failed && !run.running && !complete ? (
        <p className="pose-error" role="alert">
          Could not load {failed.failed} of {failed.total} samples: {(failed.error ?? "no reason was given").replace(/\.$/, "")}.
          Check that the server is still running, then choose Load all poses again.
        </p>
      ) : null}
      <details className="pose-help">
        <summary>What the angles mean</summary>
        <p>{POSE_CONVENTION}</p>
        <ul>
          {POSE_CHANNEL_ORDER.map((channel) => (
            <li key={channel}>{POSE_CHANNELS[channel].help}</li>
          ))}
        </ul>
      </details>
    </div>
  );
}

/**
 * The side-panel section "Pose over time": roll, pitch, yaw and speed of one
 * agent over the whole scene, from the poses the viewer has loaded. Closed
 * until asked for, and it does no work while closed.
 */
export default function PoseInspector(props: Props) {
  const [open, setOpen] = useState(false);
  const { summary } = props;
  return (
    <section className="side-card pose-card" aria-label="Pose over time">
      <h3>
        Pose over time
        <button type="button" className="link side-card-action" aria-expanded={open} onClick={() => setOpen((current) => !current)}>
          {open ? "Hide" : "Show"}
        </button>
      </h3>
      {!open ? null : summary ? (
        <PoseCharts key={summary.scene_id} {...props} summary={summary} />
      ) : (
        <p className="muted">No scene is loaded yet. The charts appear once a scene has loaded.</p>
      )}
    </section>
  );
}
