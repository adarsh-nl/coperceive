// SPDX-License-Identifier: Apache-2.0
/** The chart arithmetic: extents, scales, paths with gaps, seeking and the update-rate gate. */
import assert from "node:assert/strict";
import test from "node:test";
import {
  CHART_UPDATE_INTERVAL_MS,
  MAX_RUN_VERTICES,
  createUpdateGate,
  extentOf,
  nearestIndex,
  paddedDomain,
  percentAt,
  runsPath,
  scaleLinear,
  thinRun,
  ticksPath,
  updateIntervalFor,
  valueAtPointer,
  type ChartPoint,
  type GateClock,
} from "./charts.ts";

const identity = (value: number) => value;

test("extentOf skips nulls and non-finite values, and is null without a value", () => {
  assert.deepEqual(extentOf([3, null, -2, Number.NaN, undefined, 7, Infinity]), { min: -2, max: 7 });
  assert.deepEqual(extentOf([4]), { min: 4, max: 4 });
  assert.equal(extentOf([null, Number.NaN]), null);
  assert.equal(extentOf([]), null);
});

test("paddedDomain keeps a flat series flat and pads a wide one by 8 %", () => {
  const flat = paddedDomain({ min: 5, max: 5.01 }, 1);
  assert.ok(Math.abs(flat.min - (5.005 - 0.54)) < 1e-12 && Math.abs(flat.max - (5.005 + 0.54)) < 1e-12, "minSpan wins");
  const wide = paddedDomain({ min: -10, max: 30 }, 1);
  assert.ok(Math.abs(wide.min - -11.6) < 1e-12 && Math.abs(wide.max - 31.6) < 1e-12);
  assert.deepEqual(paddedDomain(null, 2), { min: -1.08, max: 1.08 });
});

test("scaleLinear maps a domain onto a range, either way up, and a zero-width domain to the middle", () => {
  const up = scaleLinear({ min: 0, max: 10 }, 40, 0);
  assert.equal(up(0), 40);
  assert.equal(up(10), 0);
  assert.equal(up(2.5), 30);
  assert.equal(scaleLinear({ min: 3, max: 3 }, 0, 100)(3), 50);
  assert.equal(percentAt(150, { min: 100, max: 300 }), 25);
});

test("runsPath never joins two runs and draws a lone vertex as a dot", () => {
  const runs: ChartPoint[][] = [
    [
      [0, 1],
      [1, 2],
    ],
    [[5, 3]],
    [],
    [
      [8, 0],
      [9, -1],
    ],
  ];
  assert.equal(runsPath(runs, identity, identity), "M0.00 1.00 L1.00 2.00 M5.00 3.00 h0 M8.00 0.00 L9.00 -1.00");
  assert.equal(runsPath([], identity, identity), "");
});

test("thinRun keeps a spike and the order, and leaves a short run alone", () => {
  const short: ChartPoint[] = [
    [0, 0],
    [1, 1],
  ];
  assert.equal(thinRun(short, 10), short);
  const long: ChartPoint[] = Array.from({ length: 20_000 }, (_, item) => [item, Math.sin(item / 50)] as const);
  long[12_345] = [12_345, 99];
  long[4_321] = [4_321, -77];
  const thin = thinRun(long, 600);
  assert.ok(thin.length <= 600, `${thin.length} vertices`);
  assert.ok(thin.some((point) => point[1] === 99) && thin.some((point) => point[1] === -77), "both spikes survive");
  thin.slice(1).forEach((point, item) => assert.ok(point[0] > (thin[item]?.[0] ?? -1), "x still ascends"));
});

test("runsPath caps the vertices of a long run, so one redraw stays small", () => {
  const long: ChartPoint[] = Array.from({ length: 20_000 }, (_, item) => [item, item % 7] as const);
  const commands = runsPath([long], identity, identity).split(" ").filter((part) => /^[ML]/.test(part));
  assert.ok(commands.length <= MAX_RUN_VERTICES, `${commands.length} vertices`);
  assert.ok(commands.length >= MAX_RUN_VERTICES / 2);
});

test("ticksPath is one path for every marker", () => {
  assert.equal(ticksPath([1, 2.5], (value) => value * 10, 40, 44), "M10.00 40V44 M25.00 40V44");
  assert.equal(ticksPath([], identity, 0, 1), "");
});

test("ticksPath draws one tick per column of the drawing, so many markers stay bounded work", () => {
  // 4.2 and 4.4 share column 4, 4.6 and 4.8 share column 5: the first of each column stays, at its own x.
  assert.equal(ticksPath([4.2, 4.4, 4.6, 4.8, 5.6], identity, 40, 44), "M4.20 40V44 M4.60 40V44 M5.60 40V44");
  // Markers in different columns are never merged, in any order.
  assert.equal(ticksPath([30, 10, 20, 10.2], identity, 0, 4), "M30.00 0V4 M10.00 0V4 M20.00 0V4");
  // A slower agent on a long mixed-rate timeline: 19,000 of 20,000 samples have no pose.
  const width = 240;
  const x = scaleLinear({ min: 0, max: 19_999 }, 0, width);
  const marks = Array.from({ length: 20_000 }, (_, item) => item).filter((item) => item % 20 !== 0);
  const ticks = ticksPath(marks, x, 40, 44).split(" ").filter((part) => part.startsWith("M"));
  assert.ok(ticks.length <= width + 1, `${ticks.length} ticks for ${marks.length} markers`);
  assert.ok(ticks.length >= width, "every column that has a marker keeps a tick");
});

test("nearestIndex finds the closest sample, the earlier one on a tie", () => {
  const times = [0, 100, 200, 400];
  assert.equal(nearestIndex(times, -50), 0);
  assert.equal(nearestIndex(times, 0), 0);
  assert.equal(nearestIndex(times, 49), 0);
  assert.equal(nearestIndex(times, 50), 0);
  assert.equal(nearestIndex(times, 51), 1);
  assert.equal(nearestIndex(times, 200), 2);
  assert.equal(nearestIndex(times, 301), 3);
  assert.equal(nearestIndex(times, 9_999), 3);
  assert.equal(nearestIndex([7], 0), 0);
  assert.equal(nearestIndex([], 0), -1);
});

test("valueAtPointer turns a pointer position into a data x and clamps outside the plot", () => {
  const domain = { min: 1_000, max: 3_000 };
  assert.equal(valueAtPointer(150, 100, 200, domain), 1_500);
  assert.equal(valueAtPointer(20, 100, 200, domain), 1_000);
  assert.equal(valueAtPointer(900, 100, 200, domain), 3_000);
  assert.equal(valueAtPointer(150, 100, 0, domain), 1_000);
});

/** A clock the test moves by hand. */
function fakeClock(): GateClock & { advance: (ms: number) => void } {
  let now = 0;
  let timers: { at: number; run: () => void }[] = [];
  return {
    now: () => now,
    setTimeout: (run, ms) => {
      const timer = { at: now + ms, run };
      timers.push(timer);
      return timer;
    },
    clearTimeout: (handle) => {
      timers = timers.filter((timer) => timer !== handle);
    },
    advance(ms) {
      const end = now + ms;
      for (;;) {
        const due = timers.filter((timer) => timer.at <= end).sort((a, b) => a.at - b.at)[0];
        if (!due) break;
        timers = timers.filter((timer) => timer !== due);
        now = due.at;
        due.run();
      }
      now = end;
    },
  };
}

test("R3: the gate lets a chart update at most ten times per second, and never drops the last state", () => {
  assert.equal(CHART_UPDATE_INTERVAL_MS, 100);
  const clock = fakeClock();
  const ran: number[] = [];
  let latest = 0;
  let drawn = 0;
  const gate = createUpdateGate(
    () => {
      ran.push(clock.now());
      drawn = latest;
    },
    CHART_UPDATE_INTERVAL_MS,
    clock,
  );
  // 4x playback of a 100 Hz scene: a request every 2.5 ms for one second.
  for (let step = 1; step <= 400; step += 1) {
    latest = step;
    gate.request();
    clock.advance(2.5);
  }
  assert.equal(ran.filter((at) => at < 1_000).length, 10, `updates at ${ran.join(", ")}`);
  ran.slice(1).forEach((at, item) => assert.ok(at - (ran[item] ?? 0) >= 100, "at least 100 ms apart"));
  clock.advance(200);
  assert.equal(drawn, 400, "the last request is drawn once the interval is over");
  const settled = ran.length;
  clock.advance(1_000);
  assert.equal(ran.length, settled, "nothing runs without a request");
});

test("R3: a very long series redraws less often, so its cost stays a small share", () => {
  assert.equal(updateIntervalFor(0), 100);
  assert.equal(updateIntervalFor(30), 100);
  assert.equal(updateIntervalFor(2_000), 100, "ten times per second up to 2,000 samples");
  assert.equal(updateIntervalFor(2_001), 101);
  assert.equal(updateIntervalFor(20_000), 1_000);
});

test("the gate runs a lone request at once, and cancel drops a waiting one", () => {
  const clock = fakeClock();
  let runs = 0;
  const gate = createUpdateGate(() => (runs += 1), 100, clock);
  gate.request();
  assert.equal(runs, 1, "no delay when the chart has been idle");
  gate.request();
  gate.request();
  assert.equal(runs, 1);
  gate.cancel();
  clock.advance(500);
  assert.equal(runs, 1, "cancelled");
  gate.request();
  assert.equal(runs, 2);
});
