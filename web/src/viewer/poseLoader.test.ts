// SPDX-License-Identifier: Apache-2.0
/**
 * T5: "Load all poses" against the real frame cache with a stubbed `fetch`:
 * progress, cancel, and cache reuse (no sample is ever requested twice).
 */
import assert from "node:assert/strict";
import test from "node:test";
import { createFrameCache, type FrameCache } from "./cache.ts";
import { loadAllPoses, type PoseLoadProgress, type PoseLoadResult } from "./poseLoader.ts";
import type { FrameDocument } from "./types.ts";
import { PoseLog } from "./viewGoals.ts";

// The cache reads `document.baseURI` and `fetch`; node --test gives each file its own process.
const scope = globalThis as unknown as { document?: { baseURI: string }; fetch?: typeof fetch };
scope.document = { baseURI: "http://127.0.0.1:8000/" };

type Pending = {
  timeUs: number;
  signal: AbortSignal | undefined;
  answered: boolean;
  respond: (response: Response) => void;
};

/** A fetch stub whose responses the test makes one by one. */
function deferredFetch(): Pending[] {
  const pending: Pending[] = [];
  scope.fetch = ((input: RequestInfo | URL, init?: RequestInit) =>
    new Promise<Response>((resolve, reject) => {
      const signal = init?.signal ?? undefined;
      const timeUs = Number(new URL(String(input)).searchParams.get("time_us"));
      pending.push({ timeUs, signal, answered: false, respond: resolve });
      const abort = () => reject(new DOMException("Aborted", "AbortError"));
      if (signal?.aborted) abort();
      signal?.addEventListener("abort", abort, { once: true });
    })) as typeof fetch;
  return pending;
}

function frameDocument(timeUs: number): FrameDocument {
  const pose = { qw: 1, qx: 0, qy: 0, qz: 0, tx: timeUs / 100_000, ty: 0, tz: 0 };
  return { scene_id: "scene", time_us: timeUs, agents: [{ agent_id: "1", pose }], boxes: [], frustums: [], point_sensors: [] };
}

/** Answer one request with its frame (once). */
function ok(entry: Pending | undefined): void {
  assert.ok(entry, "a frame request was made");
  if (entry.answered) return;
  entry.answered = true;
  entry.respond(new Response(JSON.stringify(frameDocument(entry.timeUs)), { status: 200 }));
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

async function until(condition: () => boolean, what: string): Promise<void> {
  for (let round = 0; round < 500; round += 1) {
    if (condition()) return;
    await settle();
  }
  assert.fail(`waited for ${what}`);
}

/** Answer every request as it arrives until the run is over. */
async function drain(run: Promise<PoseLoadResult>, pending: Pending[]): Promise<PoseLoadResult> {
  let over = false;
  void run.then(() => {
    over = true;
  });
  await until(() => {
    for (const entry of pending) ok(entry);
    return over;
  }, "the run to end");
  return run;
}

const TIMES = [0, 100_000, 200_000, 300_000, 400_000, 500_000];
const DONE = { done: 6, total: 6, failed: 0, cancelled: false, error: null };

type Rig = {
  pending: Pending[];
  cache: FrameCache;
  log: PoseLog;
  progress: PoseLoadProgress[];
  controller: AbortController;
  start: (signal?: AbortSignal) => Promise<PoseLoadResult>;
};

/** The viewer's wiring: the cache feeds the pose log, and the loader goes through the cache. */
function rig(): Rig {
  const log = new PoseLog();
  const cache = createFrameCache(undefined, (frame) => log.record(frame));
  const progress: PoseLoadProgress[] = [];
  const controller = new AbortController();
  return {
    pending: deferredFetch(),
    cache,
    log,
    progress,
    controller,
    start: (signal = controller.signal) =>
      loadAllPoses({
        times: TIMES,
        isLoaded: (timeUs) => log.loadedTimes("scene").has(timeUs),
        load: (timeUs, own) => cache.loadFrame("scene", timeUs, "", { needed: false, signal: own }),
        signal,
        onProgress: (step) => progress.push(step),
      }),
  };
}

/** How many requests each sample time got. */
function requestCounts(pending: Pending[]): Record<number, number> {
  const counts: Record<number, number> = {};
  for (const entry of pending) counts[entry.timeUs] = (counts[entry.timeUs] ?? 0) + 1;
  return counts;
}

test("T5: only samples that are not loaded are requested, three at a time, with progress to the end", async () => {
  const { pending, cache, log, progress, start } = rig();
  // Playback loaded sample 0 through the cache; sample 100000 is in the log but its frame was evicted.
  const shown = cache.loadFrame("scene", 0, "");
  ok(pending[0]);
  await shown;
  log.record(frameDocument(100_000));
  const run = start();
  await until(() => pending.length === 4, "three requests");
  await settle();
  await settle();
  assert.deepEqual(pending.slice(1).map((entry) => entry.timeUs), [200_000, 300_000, 400_000], "three in flight, no more");
  assert.deepEqual(progress, [{ done: 2, total: 6, failed: 0 }], "starts from what is already loaded");
  ok(pending[1]);
  await until(() => pending.length === 5, "the next request");
  assert.equal(pending[4]?.timeUs, 500_000, "the next one starts as one finishes");
  assert.deepEqual(await drain(run, pending), DONE);
  assert.deepEqual(progress.map((step) => step.done), [2, 3, 4, 5, 6]);
  assert.deepEqual(requestCounts(pending), { 0: 1, 200_000: 1, 300_000: 1, 400_000: 1, 500_000: 1 });
  assert.equal(log.loadedTimes("scene").size, 6);
  assert.equal(log.poses("scene", "1").get(500_000)?.tx, 5, "the poses reached the log through the cache");

  // A second run has nothing to ask for.
  assert.deepEqual(await start(), DONE);
  assert.equal(pending.length, 5, "no duplicate fetch");
});

test("T5: a frame that playback already asked for is joined, not requested again", async () => {
  const { pending, cache, start } = rig();
  const shown = cache.loadFrame("scene", 200_000, ""); // in flight, not answered yet
  assert.deepEqual(await drain(start(), pending), DONE);
  assert.equal((await shown).time_us, 200_000);
  assert.deepEqual(requestCounts(pending), { 0: 1, 100_000: 1, 200_000: 1, 300_000: 1, 400_000: 1, 500_000: 1 });
});

test("T5: Cancel stops the requests in flight and starts no more; a later run asks only for the rest", async () => {
  const { pending, cache, log, progress, controller, start } = rig();
  const run = start();
  await until(() => pending.length === 3, "three requests");
  ok(pending[0]);
  await until(() => pending.length === 4, "the fourth request");
  controller.abort();
  assert.deepEqual(await run, { done: 1, total: 6, failed: 0, cancelled: true, error: null });
  assert.deepEqual(pending.slice(1).map((entry) => entry.signal?.aborted), [true, true, true], "the three in flight");
  assert.equal(cache.stats.cancelled, 3);
  await settle();
  await settle();
  assert.equal(pending.length, 4, "nothing new after Cancel");
  assert.deepEqual(progress.at(-1), { done: 1, total: 6, failed: 0 });
  assert.deepEqual([...log.loadedTimes("scene")], [0]);

  // Load again: the finished sample is not asked for again, the five others are.
  assert.deepEqual(await drain(start(new AbortController().signal), pending), DONE);
  assert.equal(requestCounts(pending)[0], 1);
  assert.equal(pending.length, 4 + 5);
});

test("T5: Cancel returns at once and does not take a frame away from playback", async () => {
  const { pending, cache, controller, start } = rig();
  const shown = cache.loadFrame("scene", 0, ""); // the sample on screen: a needed request
  const run = start();
  await until(() => pending.length === 3, "the run to join sample 0 and ask for two more");
  controller.abort();
  // The shared request for sample 0 is still unanswered, and the run is over all the same.
  assert.deepEqual(await run, { done: 0, total: 6, failed: 0, cancelled: true, error: null });
  assert.deepEqual(pending.map((entry) => [entry.timeUs, entry.signal?.aborted]), [
    [0, false],
    [100_000, true],
    [200_000, true],
  ]);
  ok(pending[0]);
  assert.equal((await shown).time_us, 0, "playback still gets its frame");
});

test("a run that is cancelled before it starts asks for nothing", async () => {
  const { pending, controller, start } = rig();
  controller.abort();
  assert.deepEqual(await start(), { done: 0, total: 6, failed: 0, cancelled: true, error: null });
  assert.equal(pending.length, 0);
});

test("a failed request is counted and named, and the other samples still load", async () => {
  const { pending, log, start } = rig();
  const run = start();
  await until(() => pending.length === 3, "three requests");
  const broken = pending[0] as Pending;
  broken.answered = true;
  broken.respond(new Response(JSON.stringify({ detail: "The scene file could not be read." }), { status: 500 }));
  assert.deepEqual(await drain(run, pending), {
    done: 5,
    total: 6,
    failed: 1,
    cancelled: false,
    error: "The scene file could not be read.",
  });
  assert.equal(log.loadedTimes("scene").has(0), false);
  assert.equal(log.loadedTimes("scene").size, 5);
});

test("emptying the cache (a scene change) ends the run quietly, without asking for the old scene again", async () => {
  const { pending, cache, start } = rig();
  const run = start();
  await until(() => pending.length === 3, "three requests");
  cache.clear();
  assert.deepEqual(await run, { done: 0, total: 6, failed: 0, cancelled: true, error: null });
  await settle();
  await settle();
  assert.equal(pending.length, 3, "no request after the cache was emptied");
});
