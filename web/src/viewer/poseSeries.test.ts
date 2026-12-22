// SPDX-License-Identifier: Apache-2.0
/**
 * "Pose over time" as data: which samples have a pose, which have none and
 * which are not loaded; the four series; the markers, their count and each
 * chart's text alternative. Synthetic poses only.
 */
import assert from "node:assert/strict";
import test from "node:test";
import { MAX_RUN_VERTICES, runsPath } from "./charts.ts";
import {
  POSE_CHANNELS,
  POSE_CHANNEL_ORDER,
  POSE_CONVENTION,
  buildPoseSeries,
  channelRuns,
  channelSummary,
  formatChannel,
  loadedText,
  missingText,
  unloadedSpans,
} from "./poseSeries.ts";
import type { FrameDocument, Pose } from "./types.ts";
import { PoseLog } from "./viewGoals.ts";

const RAD = Math.PI / 180;

/** A pose at (x, 0, 0) with the given yaw and pitch (Rz · Ry), optionally as −q. */
function pose(x: number, yawDeg = 0, pitchDeg = 0, flip = false): Pose {
  const cy = Math.cos((yawDeg * RAD) / 2);
  const sy = Math.sin((yawDeg * RAD) / 2);
  const cp = Math.cos((pitchDeg * RAD) / 2);
  const sp = Math.sin((pitchDeg * RAD) / 2);
  const sign = flip ? -1 : 1;
  return { qw: sign * cy * cp, qx: sign * -sy * sp, qy: sign * cy * sp, qz: sign * sy * cp, tx: x, ty: 0, tz: 0 };
}

function frame(timeUs: number, agents: Record<string, Pose | null>): FrameDocument {
  return {
    scene_id: "s",
    time_us: timeUs,
    agents: Object.entries(agents).map(([agent_id, p]) => ({ agent_id, pose: p })),
    boxes: [],
    frustums: [],
    point_sensors: [],
  };
}

/** Ten samples, 0.1 s apart. */
const TIMES = Array.from({ length: 10 }, (_, item) => item * 100_000);

/**
 * Samples 0 to 6 are loaded and 7 to 9 are not. Agent "1" moves 0.5 m per
 * sample (5 m/s) and has no pose at samples 2 and 5.
 */
function partlyLoaded(): PoseLog {
  const log = new PoseLog();
  for (let item = 0; item <= 6; item += 1) {
    const absent = item === 2 || item === 5;
    log.record(frame(item * 100_000, { "1": absent ? null : pose(item * 0.5, item * 10, item - 3) }));
  }
  return log;
}

function seriesOf(log: PoseLog, agentId = "1") {
  return buildPoseSeries(TIMES, log.poses("s", agentId), log.loadedTimes("s"));
}

test("T3: each sample is a pose, a sample without a pose, or not loaded; markers and count follow", () => {
  const series = seriesOf(partlyLoaded());
  assert.deepEqual(series.state, [
    "pose", "pose", "missing", "pose", "pose", "missing", "pose", "unloaded", "unloaded", "unloaded",
  ]);
  assert.deepEqual(series.missing, [2, 5], "one marker per loaded sample without a pose");
  assert.equal(missingText(series.missing.length), "2 samples without a pose");
  assert.equal(series.loadedCount, 7);
  assert.equal(loadedText(series.loadedCount, TIMES.length), "Loaded 7 of 10 samples.");
  // The unloaded tail is not counted as missing and has no values: nothing is invented for it.
  for (const channel of POSE_CHANNEL_ORDER) {
    assert.deepEqual(series.values[channel].slice(7), [null, null, null], channel);
    assert.deepEqual([series.values[channel][2], series.values[channel][5]], [null, null], channel);
  }
});

test("T3: the count text is singular, plural and zero", () => {
  assert.equal(missingText(12), "12 samples without a pose");
  assert.equal(missingText(1), "1 sample without a pose");
  assert.equal(missingText(0), "No samples without a pose");
  assert.equal(loadedText(10, 10), "All 10 samples loaded.");
  assert.equal(loadedText(0, 10), "Loaded 0 of 10 samples.");
  assert.equal(loadedText(0, 0), "This scene has no samples.");
});

test("an agent nobody has loaded yet has no missing samples, only unloaded ones", () => {
  const series = seriesOf(new PoseLog());
  assert.ok(series.state.every((state) => state === "unloaded"));
  assert.deepEqual(series.missing, []);
  assert.equal(series.loadedCount, 0);
  assert.deepEqual(unloadedSpans(series), [{ min: 0, max: 900_000 }]);
  assert.deepEqual(channelRuns(series, "yaw"), []);
});

test("angles and speed have the right values, and speed spans a sample without a pose", () => {
  const series = seriesOf(partlyLoaded());
  const close = (actual: number | null | undefined, expected: number, what: string) =>
    assert.ok(typeof actual === "number" && Math.abs(actual - expected) < 1e-9, `${what}: ${actual}`);
  close(series.values.yaw[4], 40, "yaw at sample 4");
  close(series.values.pitch[4], 1, "pitch at sample 4");
  close(series.values.pitch[0], -3, "pitch at sample 0");
  close(series.values.roll[4], 0, "roll at sample 4");
  assert.equal(series.values.speed[0], null, "the first pose has no pose before it");
  close(series.values.speed[1], 5, "0.5 m in 0.1 s");
  close(series.values.speed[3], 5, "1.0 m in 0.2 s, across the sample without a pose");
  close(series.values.speed[4], 5, "0.5 m in 0.1 s again");
});

test("lines join an agent's poses across samples without a pose and stop where nothing is loaded", () => {
  const log = partlyLoaded();
  log.record(frame(900_000, { "1": pose(4.5, 90, 6) })); // sample 9 loaded; 7 and 8 still are not
  const series = seriesOf(log);
  const yaw = channelRuns(series, "yaw");
  assert.deepEqual(yaw.map((run) => run.map((point) => point[0])), [[0, 100_000, 300_000, 400_000, 600_000], [900_000]]);
  // Speed needs the pose before it in the same line: none at sample 0, none at the lone sample 9.
  const speed = channelRuns(series, "speed");
  assert.deepEqual(speed.map((run) => run.map((point) => point[0])), [[100_000, 300_000, 400_000, 600_000]]);
  assert.equal(series.values.speed[9], null, "no speed across the part that is not loaded");
  assert.deepEqual(unloadedSpans(series), [{ min: 650_000, max: 850_000 }]);
});

test("the unloaded parts are spans around their samples, at either end too", () => {
  const log = new PoseLog();
  for (const item of [2, 3, 6]) log.record(frame(item * 100_000, { "1": pose(item) }));
  assert.deepEqual(unloadedSpans(seriesOf(log)), [
    { min: 0, max: 150_000 },
    { min: 350_000, max: 550_000 },
    { min: 650_000, max: 900_000 },
  ]);
  const full = new PoseLog();
  for (const timeUs of TIMES) full.record(frame(timeUs, { "1": null }));
  const series = seriesOf(full);
  assert.deepEqual(unloadedSpans(series), []);
  assert.equal(missingText(series.missing.length), "10 samples without a pose");
});

test("T2: yaw crossing ±180° with sign-flipped quaternions is drawn without a spike", () => {
  const log = new PoseLog();
  TIMES.forEach((timeUs, item) => {
    log.record(frame(timeUs, { "1": item === 4 ? null : pose(item, 150 + item * 12, 0, item % 2 === 1) }));
  });
  const yaw = seriesOf(log).values.yaw;
  const known = yaw.filter((value): value is number => value !== null);
  assert.equal(known.length, 9);
  assert.ok(Math.abs((yaw[0] ?? 0) - 150) < 1e-9 && Math.abs((yaw[9] ?? 0) - 258) < 1e-9, `${yaw[0]} to ${yaw[9]}`);
  known.slice(1).forEach((value, item) => {
    const step = value - (known[item] ?? 0);
    assert.ok(step > 11.9 && step < 24.1, `step ${step}: 12° per sample, 24° across the sample without a pose`);
  });
});

test("R4: the text alternative gives the current value, the minimum and the maximum", () => {
  const series = seriesOf(partlyLoaded());
  assert.deepEqual(channelSummary(series, "pitch", 4), {
    now: "now 1.0°",
    range: "min -3.0° · max 3.0°",
    text: "Pitch: now 1.0°. Minimum -3.0°, maximum 3.0°.",
  });
  assert.equal(channelSummary(series, "speed", 4).text, "Speed: now 5.0 m/s. Minimum 5.0 m/s, maximum 5.0 m/s.");
  assert.equal(channelSummary(series, "roll", 2).text, "Roll: no pose at this sample. Minimum 0.0°, maximum 0.0°.");
  assert.equal(channelSummary(series, "yaw", 8).now, "this sample is not loaded yet");
  assert.equal(channelSummary(series, "speed", 0).now, "no speed here: it needs the pose before this one");
  assert.deepEqual(channelSummary(seriesOf(new PoseLog()), "yaw", 0), {
    now: "this sample is not loaded yet",
    range: "",
    text: "Yaw: this sample is not loaded yet. Nothing to draw yet.",
  });
});

test("values are written with one decimal and their unit, and never as minus zero", () => {
  assert.equal(formatChannel("pitch", -1.25), "-1.3°");
  assert.equal(formatChannel("roll", -0.04), "0.0°");
  assert.equal(formatChannel("yaw", 359.96), "360.0°");
  assert.equal(formatChannel("speed", 13.94), "13.9 m/s");
});

test("R4: an unwrapped yaw is read out as the pose's own angle too", () => {
  const log = new PoseLog();
  [170, 190, 210].forEach((yawDeg, item) => log.record(frame(item * 100_000, { "1": pose(item, yawDeg) })));
  const series = buildPoseSeries(TIMES.slice(0, 3), log.poses("s", "1"), log.loadedTimes("s"));
  assert.equal(channelSummary(series, "yaw", 0).now, "now 170.0°");
  assert.equal(channelSummary(series, "yaw", 2).now, "now -150.0° (210.0° unwrapped)");
  assert.equal(channelSummary(series, "yaw", 2).range, "min 170.0° · max 210.0°");
});

test("yaw unwrapping starts again after a part that is not loaded, and joins up once that part loads", () => {
  // A steady turn of 50° per sample from 100°. Samples 3 and 4 are not loaded at first.
  const yawAt = (item: number) => 100 + item * 50;
  const log = new PoseLog();
  for (const item of [0, 1, 2, 5, 6, 7, 8, 9]) log.record(frame(item * 100_000, { "1": pose(item, yawAt(item)) }));
  const close = (actual: readonly (number | null)[], expected: readonly (number | null)[]) => {
    assert.equal(actual.length, expected.length);
    actual.forEach((value, item) => {
      const want = expected[item] ?? null;
      if (want === null) assert.equal(value, null, `sample ${item}`);
      else assert.ok(value !== null && Math.abs(value - want) < 1e-9, `sample ${item}: ${value}, expected ${want}`);
    });
  };
  const partly = seriesOf(log);
  // Before the gap the curve passes 180° (200, not −160). After it nothing is known about the turns
  // made meanwhile, so it starts from the pose's own angle (−10: carrying the count would give 350)
  // and is unwrapped from there (190 at the last sample, not −170).
  close(partly.values.yaw, [100, 150, 200, null, null, -10, 40, 90, 140, 190]);
  assert.equal(channelSummary(partly, "yaw", 2).now, "now -160.0° (200.0° unwrapped)");
  assert.equal(channelSummary(partly, "yaw", 5).now, "now -10.0°", "no turn count is claimed across the gap");
  assert.equal(channelSummary(partly, "yaw", 5).range, "min -10.0° · max 200.0°");

  // A sample without a pose is known, not a gap: the count of turns carries across it.
  const known = new PoseLog();
  for (const item of [0, 1, 2, 4, 5, 6]) known.record(frame(item * 100_000, { "1": pose(item, yawAt(item)) }));
  known.record(frame(300_000, { "1": null }));
  close(seriesOf(known).values.yaw.slice(0, 7), [100, 150, 200, null, 300, 350, 400]);

  // Once the gap loads, the values after it move by a whole turn onto the one curve.
  for (const item of [3, 4]) log.record(frame(item * 100_000, { "1": pose(item, yawAt(item)) }));
  const full = seriesOf(log);
  close(full.values.yaw, TIMES.map((_, item) => yawAt(item)));
  assert.equal(channelSummary(full, "yaw", 5).now, "now -10.0° (350.0° unwrapped)");
});

test("R2: the tooltips and the note state degrees, the order of the angles and the axes", () => {
  assert.match(POSE_CONVENTION, /degrees/);
  assert.match(POSE_CONVENTION, /R = Rz\(yaw\) · Ry\(pitch\) · Rx\(roll\)/);
  assert.match(POSE_CONVENTION, /roll is applied first, then pitch, then yaw/);
  assert.match(POSE_CONVENTION, /x forward, y left, z up, right-handed/);
  assert.match(POSE_CHANNELS.roll.help, /body x axis \(forward\), in degrees\. Positive roll lifts the left side/);
  assert.match(POSE_CHANNELS.pitch.help, /y axis \(left\) after yaw and before roll, in degrees\. Positive pitch is nose down/);
  assert.doesNotMatch(POSE_CHANNELS.pitch.help, /body y axis/, "the body y axis is the pitch axis only when roll is 0");
  assert.match(POSE_CHANNELS.yaw.help, /world z axis \(up\), in degrees, counter-clockwise.*0 points along world \+X/);
  assert.match(POSE_CHANNELS.speed.help, /metres per second/);
  assert.deepEqual(POSE_CHANNEL_ORDER.map((channel) => POSE_CHANNELS[channel].label), ["Roll", "Pitch", "Yaw", "Speed"]);
});

test("R3: one redraw of a 20,000-sample scene is bounded work (the time is printed, not asserted)", (t) => {
  const times = Array.from({ length: 20_000 }, (_, item) => item * 50_000);
  const log = new PoseLog();
  times.forEach((timeUs, item) => {
    log.record(frame(timeUs, { "1": item % 97 === 0 ? null : pose(item * 0.4, item * 3, Math.sin(item / 40) * 5, item % 5 === 0) }));
  });
  const redraw = () => {
    const started = performance.now();
    const series = buildPoseSeries(times, log.poses("s", "1"), log.loadedTimes("s"));
    const paths = POSE_CHANNEL_ORDER.map((channel) => runsPath(channelRuns(series, channel), (x) => x / 1e6, (y) => y));
    const spans = unloadedSpans(series);
    const texts = POSE_CHANNEL_ORDER.map((channel) => channelSummary(series, channel, 10_000).text);
    return { series, paths, spans, texts, ms: performance.now() - started };
  };
  const { series, paths, spans, texts, ms: first } = redraw();
  const later = Array.from({ length: 20 }, () => redraw().ms).sort((a, b) => a - b);
  t.diagnostic(
    `series, four paths and four summaries for 20,000 samples in Node: first ${first.toFixed(1)} ms, ` +
      `then median ${(later[10] ?? 0).toFixed(1)} ms and slowest ${(later[19] ?? 0).toFixed(1)} ms of 20`,
  );
  assert.equal(series.missing.length, Math.ceil(20_000 / 97));
  assert.deepEqual(spans, []);
  assert.equal(texts.length, 4);
  for (const path of paths) {
    const vertices = path.split(" ").filter((part) => /^[ML]/.test(part)).length;
    assert.ok(vertices > 0 && vertices <= MAX_RUN_VERTICES, `${vertices} vertices drawn for 20,000 samples`);
  }
});
