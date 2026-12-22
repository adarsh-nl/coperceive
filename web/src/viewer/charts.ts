// SPDX-License-Identifier: Apache-2.0
/**
 * Shared arithmetic for the viewer's hand-drawn SVG charts: extents, scales,
 * line paths with gaps, seeking by pointer position and an update-rate gate.
 * No chart library and no DOM here, so every function is unit-tested in Node.
 * `LineChart.tsx` draws with these.
 */

/** One vertex of a line, in data units. */
export type ChartPoint = readonly [x: number, y: number];
/** Vertices joined by one unbroken line. A chart draws several runs with gaps between them. */
export type ChartRun = readonly ChartPoint[];
export type Extent = { min: number; max: number };

/** The smallest and largest finite value, or null when there is none. */
export function extentOf(values: Iterable<number | null | undefined>): Extent | null {
  let min = Infinity;
  let max = -Infinity;
  for (const value of values) {
    if (typeof value !== "number" || !Number.isFinite(value)) continue;
    if (value < min) min = value;
    if (value > max) max = value;
  }
  return min <= max ? { min, max } : null;
}

/**
 * A y domain for drawing: the extent, widened about its middle to at least
 * `minSpan` (so a flat series is a level line, not noise blown up to full
 * height) and padded by 8 % so the line never sits on the frame.
 */
export function paddedDomain(extent: Extent | null, minSpan: number): Extent {
  const middle = extent ? (extent.min + extent.max) / 2 : 0;
  const span = Math.max(extent ? extent.max - extent.min : 0, minSpan, 1e-9);
  const half = (span / 2) * 1.08;
  return { min: middle - half, max: middle + half };
}

/** Maps `domain` onto `[from, to]`; a domain without width maps to the middle. */
export function scaleLinear(domain: Extent, from: number, to: number): (value: number) => number {
  const width = domain.max - domain.min;
  if (!(width > 0)) {
    return () => (from + to) / 2;
  }
  return (value) => from + ((value - domain.min) / width) * (to - from);
}

/**
 * At most `limit` vertices of a run: it is cut into equal parts and each part
 * keeps its lowest and its highest vertex, in order, so a spike survives.
 */
export function thinRun(run: ChartRun, limit: number): ChartRun {
  const parts = Math.floor(limit / 2);
  if (run.length <= limit || parts < 1) {
    return run;
  }
  const kept: ChartPoint[] = [];
  for (let part = 0; part < parts; part += 1) {
    const start = Math.floor((part * run.length) / parts);
    const end = Math.floor(((part + 1) * run.length) / parts);
    let low: ChartPoint | undefined;
    let high: ChartPoint | undefined;
    for (let item = start; item < end; item += 1) {
      const point = run[item];
      if (!point) continue;
      if (!low || point[1] < low[1]) low = point;
      if (!high || point[1] > high[1]) high = point;
    }
    if (!low || !high) continue;
    if (low === high) kept.push(low);
    else if (low[0] <= high[0]) kept.push(low, high);
    else kept.push(high, low);
  }
  return kept;
}

/** Default vertex cap per run: more than a side-panel chart has pixels across. */
export const MAX_RUN_VERTICES = 600;

/**
 * The SVG path of every run. Runs are not joined to each other, and a run of
 * one vertex is a zero-length segment, which a round line cap shows as a dot.
 */
export function runsPath(
  runs: readonly ChartRun[],
  x: (value: number) => number,
  y: (value: number) => number,
  maxVertices = MAX_RUN_VERTICES,
): string {
  const parts: string[] = [];
  for (const run of runs) {
    const points = thinRun(run, maxVertices);
    points.forEach((point, item) => {
      parts.push(`${item === 0 ? "M" : "L"}${x(point[0]).toFixed(2)} ${y(point[1]).toFixed(2)}`);
    });
    if (points.length === 1) parts.push("h0");
  }
  return parts.join(" ");
}

/**
 * A vertical tick from `top` to `bottom` at each x, as one path. Markers that
 * round to the same whole unit of the drawing would be drawn on top of each
 * other, so only the first of each is kept: a chart `width` units wide never
 * gets more than `width + 1` ticks, however many markers it is given.
 */
export function ticksPath(xs: readonly number[], x: (value: number) => number, top: number, bottom: number): string {
  const columns = new Set<number>();
  const parts: string[] = [];
  for (const value of xs) {
    const at = x(value);
    const column = Math.round(at);
    if (columns.has(column)) continue;
    columns.add(column);
    parts.push(`M${at.toFixed(2)} ${top}V${bottom}`);
  }
  return parts.join(" ");
}

/** The index of the value nearest to `target` in an ascending list (the earlier one on a tie); −1 when empty. */
export function nearestIndex(sorted: readonly number[], target: number): number {
  if (sorted.length === 0) return -1;
  let low = 0;
  let high = sorted.length - 1;
  while (low < high) {
    const middle = (low + high) >> 1;
    if ((sorted[middle] ?? Infinity) < target) low = middle + 1;
    else high = middle;
  }
  const after = sorted[low] ?? Infinity;
  const before = low > 0 ? (sorted[low - 1] ?? -Infinity) : -Infinity;
  return low > 0 && target - before <= after - target ? low - 1 : low;
}

/** The data x under a pointer: `clientX` within a plot that starts at `left` and is `width` wide. */
export function valueAtPointer(clientX: number, left: number, width: number, domain: Extent): number {
  const ratio = width > 0 ? Math.min(1, Math.max(0, (clientX - left) / width)) : 0;
  return domain.min + ratio * (domain.max - domain.min);
}

/** Where a value sits across a domain, as a percentage for CSS `left`. */
export function percentAt(value: number, domain: Extent): number {
  return scaleLinear(domain, 0, 100)(value);
}

export type GateClock = {
  now: () => number;
  setTimeout: (run: () => void, ms: number) => unknown;
  clearTimeout: (handle: unknown) => void;
};

const SYSTEM_CLOCK: GateClock = {
  now: () => performance.now(),
  setTimeout: (run, ms) => setTimeout(run, ms),
  clearTimeout: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
};

/** Charts redraw at most this often: 100 ms apart, ten times per second. */
export const CHART_UPDATE_INTERVAL_MS = 100;

/**
 * The interval for a chart over `samples` points: 100 ms, and longer for a very
 * long series (1 s for 20,000 samples). Rebuilding a series costs time in
 * proportion to its length, so this keeps that work a small, steady share.
 */
export function updateIntervalFor(samples: number): number {
  return Math.max(CHART_UPDATE_INTERVAL_MS, Math.ceil(samples / 20));
}

/**
 * Runs `update` at most once per `intervalMs`. A request that comes too soon is
 * not dropped: one update runs when the interval is over, however many
 * requests arrived meanwhile, so the chart always ends on the latest state.
 */
export function createUpdateGate(
  update: () => void,
  intervalMs = CHART_UPDATE_INTERVAL_MS,
  clock: GateClock = SYSTEM_CLOCK,
): { request: () => void; cancel: () => void } {
  let last = -Infinity;
  let timer: unknown = null;
  const run = () => {
    timer = null;
    last = clock.now();
    update();
  };
  return {
    request() {
      if (timer !== null) return;
      const wait = last + intervalMs - clock.now();
      if (wait <= 0) run();
      else timer = clock.setTimeout(run, wait);
    },
    cancel() {
      if (timer !== null) clock.clearTimeout(timer);
      timer = null;
    },
  };
}
