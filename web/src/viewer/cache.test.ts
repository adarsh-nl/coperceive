// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import { createFrameCache, framePath, isAbortError } from "./cache.ts";
import type { FrameDocument } from "./types.ts";
import { createStreamBuffer, type StreamBuffer } from "./streamBuffer.ts";
import { PoseLog, chaseTarget } from "./viewGoals.ts";

/**
 * The cache talks to `apiBase()` (which reads `document`) and `fetch`. Node has
 * no document, so this file installs one for its own process (node --test runs
 * each file in its own process) and stubs `fetch` per test.
 */
const scope = globalThis as unknown as {
  document?: { baseURI: string };
  fetch?: typeof fetch;
};

const BASE = "http://127.0.0.1:8000/";
scope.document = { baseURI: BASE };

function frameDocument(sceneId: string, timeUs: number) {
  return {
    scene_id: sceneId,
    time_us: timeUs,
    agents: [],
    boxes: [],
    frustums: [],
    point_sensors: [{ agent_id: "vehicle", sensor_id: "lidar_top", count: 8 }],
  };
}

type Pending = {
  url: string;
  signal: AbortSignal | undefined;
  respond: (response: Response) => void;
  fail: (error: unknown) => void;
};

/** A fetch stub whose responses the test makes one by one. */
function deferredFetch(): Pending[] {
  const pending: Pending[] = [];
  scope.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
    return new Promise<Response>((resolve, reject) => {
      const signal = init?.signal ?? undefined;
      const entry: Pending = {
        url: String(input),
        signal,
        respond: (response) => resolve(response),
        fail: (error) => reject(error),
      };
      pending.push(entry);
      if (signal?.aborted) {
        reject(new DOMException("Aborted", "AbortError"));
      }
      signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
    });
  }) as typeof fetch;
  return pending;
}

function respondFrame(entry: Pending | undefined, sceneId: string, timeUs: number) {
  assert.ok(entry, "a frame request was made");
  entry.respond(new Response(JSON.stringify(frameDocument(sceneId, timeUs)), { status: 200 }));
}

function respondPoints(entry: Pending | undefined, bytes: number) {
  assert.ok(entry, "a points request was made");
  entry.respond(new Response(new ArrayBuffer(bytes), { status: 200 }));
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

async function withFetch(run: (pending: Pending[]) => Promise<void>): Promise<void> {
  const before = scope.fetch;
  const pending = deferredFetch();
  try {
    await run(pending);
  } finally {
    scope.fetch = before;
  }
}

test("frame documents and point sweeps are byte-accounted, hits do not double-count", async () => {
  await withFetch(async (fetch) => {
    const cache = createFrameCache();
    const body = frameDocument("scene", 100);
    const pendingFrame = cache.loadFrame("scene", 100, "token");
    assert.equal(fetch.length, 1);
    respondFrame(fetch[0], "scene", 100);
    await pendingFrame;
    const expectedFrameBytes = JSON.stringify(body).length;
    assert.equal(cache.stats.frame_bytes, expectedFrameBytes);
    assert.equal(cache.stats.total_bytes, expectedFrameBytes);
    assert.equal(cache.stats.frame_misses, 1);

    const points = cache.loadPoints("scene", 100, "vehicle", "lidar_top", "token");
    respondPoints(fetch[1], 64);
    await points;
    assert.equal(cache.stats.point_bytes, 64);
    assert.equal(cache.stats.total_bytes, expectedFrameBytes + 64);

    // A hit is served from the cache: no second request, no second charge.
    assert.deepEqual(await cache.loadFrame("scene", 100, "token"), body);
    assert.equal(fetch.length, 2);
    assert.equal(cache.stats.frame_hits, 1);
    assert.equal(cache.stats.frame_bytes, expectedFrameBytes);
  });
});

test("the memory limit evicts the oldest entries behind the playhead first", async () => {
  await withFetch(async (fetch) => {
    const body = frameDocument("scene", 100);
    const entryBytes = JSON.stringify(body).length;
    const cache = createFrameCache(entryBytes * 2);
    cache.setPlayhead(300);
    const load = async (timeUs: number) => {
      const pending = cache.loadFrame("scene", timeUs, "token");
      respondFrame(fetch[fetch.length - 1], "scene", timeUs);
      await pending;
    };
    await load(100);
    await load(200);
    assert.equal(cache.stats.total_bytes, entryBytes * 2);
    // A third entry does not fit: the farthest behind (100) goes first.
    await load(300);
    assert.equal(cache.stats.evicted, 1);
    assert.equal(cache.stats.total_bytes, entryBytes * 2);
    const requests = fetch.length;
    // 100 was evicted (a miss asks again); 300 stays (a hit asks nothing).
    const reload = cache.loadFrame("scene", 100, "token");
    respondFrame(fetch[fetch.length - 1], "scene", 100);
    assert.equal(fetch.length, requests + 1, "the evicted sample is re-requested");
    await reload;
    const requests2 = fetch.length;
    await cache.loadFrame("scene", 300, "token");
    assert.equal(fetch.length, requests2, "the playhead's sample is still cached");
  });
});

test("the sample on the playhead is not evicted while it has neighbours", async () => {
  await withFetch(async (fetch) => {
    const body = frameDocument("scene", 200);
    const entryBytes = JSON.stringify(body).length;
    const cache = createFrameCache(entryBytes);
    cache.setPlayhead(100);
    const load = async (timeUs: number) => {
      const pending = cache.loadFrame("scene", timeUs, "token");
      respondFrame(fetch[fetch.length - 1], "scene", timeUs);
      await pending;
    };
    await load(100); // the playhead's own sample
    await load(300); // ahead: evicted, not the current one
    assert.equal(cache.stats.evicted, 1);
    const requests = fetch.length;
    await cache.loadFrame("scene", 100, "token");
    assert.equal(fetch.length, requests, "the current sample is still cached");
  });
});

test("shrinking the memory limit evicts immediately", async () => {
  await withFetch(async (fetch) => {
    const body = frameDocument("scene", 100);
    const entryBytes = JSON.stringify(body).length;
    const cache = createFrameCache(entryBytes * 4);
    for (const timeUs of [100, 200, 300]) {
      const pending = cache.loadFrame("scene", timeUs, "token");
      respondFrame(fetch[fetch.length - 1], "scene", timeUs);
      await pending;
    }
    assert.equal(cache.stats.total_bytes, entryBytes * 3);
    cache.setPlayhead(300);
    cache.setMemoryLimit(entryBytes);
    assert.equal(cache.stats.total_bytes, entryBytes);
    assert.ok(cache.stats.evicted >= 2);
  });
});

test("a prefetcher's abort cancels its request, but a displaying caller keeps it alive", async () => {
  await withFetch(async (fetch) => {
    const cache = createFrameCache();
    const prefetch = new AbortController();
    const first = cache.loadPoints("scene", 100, "vehicle", "lidar_top", "token", {
      needed: false,
      signal: prefetch.signal,
    });
    assert.equal(fetch.length, 1);
    // A displaying caller joins the same in-flight request.
    const shown = cache.loadPoints("scene", 100, "vehicle", "lidar_top", "token");
    prefetch.abort();
    await settle();
    assert.equal(fetch[0].signal?.aborted, false, "the needed caller keeps the request alive");
    respondPoints(fetch[0], 32);
    assert.equal((await first).byteLength, 32);
    assert.equal((await shown).byteLength, 32);
    assert.equal(cache.stats.cancelled, 0);
    assert.equal(cache.stats.point_bytes, 32);
  });
});

test("an aborted prefetch request is cancelled, counted, and retried from scratch", async () => {
  await withFetch(async (fetch) => {
    const cache = createFrameCache();
    const prefetch = new AbortController();
    const pending = cache.loadFrame("scene", 100, "token", { needed: false, signal: prefetch.signal });
    const outcome = pending.then(
      () => null,
      (error: unknown) => error,
    );
    prefetch.abort();
    await settle();
    assert.equal(fetch[0].signal?.aborted, true);
    assert.equal(cache.stats.cancelled, 1);
    const error = await outcome;
    assert.ok(isAbortError(error), String(error));
    // A later display load of the same sample starts a new request.
    const shown = cache.loadFrame("scene", 100, "token");
    assert.equal(fetch.length, 2);
    respondFrame(fetch[1], "scene", 100);
    assert.equal((await shown).scene_id, "scene");
  });
});

test("cancelOutdated aborts only what nobody needs and that is not in the keep set", async () => {
  await withFetch(async (fetch) => {
    const cache = createFrameCache();
    // Discarded prefetches still count as handled activity: attach a catch.
    void cache.loadFrame("scene", 100, "token", { needed: false }).catch(() => undefined);
    void cache.loadFrame("scene", 200, "token", { needed: false }).catch(() => undefined);
    void cache.loadFrame("scene", 300, "token").catch(() => undefined);
    assert.equal(fetch.length, 3);
    const cancelled = cache.cancelOutdated(new Set(["scene|100"]));
    assert.equal(cancelled, 1);
    const aborted = fetch.filter((entry) => entry.signal?.aborted).map((entry) => entry.url);
    assert.equal(aborted.length, 1);
    assert.ok(aborted[0]?.includes("time_us=200"), aborted[0]);
    assert.equal(cache.stats.cancelled, 1);
  });
});

test("clear aborts everything and forgets the bytes; the estimate uses the cached average", async () => {
  await withFetch(async (fetch) => {
    const cache = createFrameCache();
    const pending = cache.loadFrame("scene", 100, "token");
    const points = cache.loadPoints("scene", 100, "vehicle", "lidar_top", "token").catch(() => undefined);
    respondFrame(fetch[0], "scene", 100);
    respondPoints(fetch[1], 64);
    await pending;
    await points;
    await settle();
    assert.equal(cache.estimateFrameBytes(), Math.round(cache.stats.total_bytes));
    cache.clear();
    assert.equal(cache.stats.total_bytes, 0);
    assert.equal(cache.bytes(), 0);
    // The cache starts from scratch after a scene change.
    const again = cache.loadFrame("scene", 200, "token");
    assert.equal(fetch.length, 3);
    respondFrame(fetch[2], "scene", 200);
    await again;
    assert.ok(cache.stats.total_bytes > 0);
  });
});

test("onFrame sees every fetched frame, a prefetch included, and not a cache hit twice", async () => {
  await withFetch(async (fetch) => {
    const seen: number[] = [];
    const cache = createFrameCache(undefined, (frame) => seen.push(frame.time_us));
    const prefetch = cache.loadFrame("scene", 100, "token", { needed: false });
    respondFrame(fetch[0], "scene", 100);
    await prefetch;
    const shown = cache.loadFrame("scene", 200, "token");
    respondFrame(fetch[1], "scene", 200);
    await shown;
    await cache.loadFrame("scene", 100, "token");
    assert.deepEqual(seen, [100, 200]);
  });
});

test("a prefetched frame's poses reach the chase pose log through onFrame", async () => {
  await withFetch(async (fetch) => {
    const log = new PoseLog();
    const cache = createFrameCache(undefined, (frame) => log.record(frame));
    const pose = { qw: 1, qx: 0, qy: 0, qz: 0, tx: 3, ty: 4, tz: 5 };
    // Sample 100 is only prefetched: the viewer never draws it.
    const prefetch = cache.loadFrame("scene", 100, "token", { needed: false });
    assert.ok(fetch[0], "a frame request was made");
    fetch[0].respond(
      new Response(
        JSON.stringify({ ...frameDocument("scene", 100), agents: [{ agent_id: "1", pose }] }),
        { status: 200 },
      ),
    );
    await prefetch;
    assert.deepEqual(log.lookup("scene", "1", 200), { pose, time_us: 100 });
    // Chase at a later sample without that vehicle's pose holds the prefetched one.
    const later: FrameDocument = {
      scene_id: "scene",
      time_us: 200,
      agents: [{ agent_id: "1", pose: null }],
      boxes: [],
      frustums: [],
      point_sensors: [],
    };
    const target = chaseTarget(later, new Map([["1", "vehicle"]]), log, null);
    assert.equal(target.kind, "held");
    assert.equal(target.kind === "held" && target.heldTimeUs, 100);
  });
});

test("an open patch's frames replace the scene's own; a new revision asks again, points stay", async () => {
  await withFetch(async (fetch) => {
    const cache = createFrameCache();
    const own = cache.loadFrame("scene 1", 100, "token");
    respondFrame(fetch[0], "scene 1", 100);
    await own;
    const points = cache.loadPoints("scene 1", 100, "vehicle", "lidar_top", "token");
    respondPoints(fetch[1], 64);
    await points;
    assert.equal(fetch[0]?.url, `${BASE}api/scenes/scene%201/frame?time_us=100`);

    cache.setFrameSource({ sceneId: "scene 1", patchId: "review-1", revision: "0" });
    assert.equal(cache.stats.frame_bytes, 0, "the scene's own frames are forgotten");
    assert.equal(cache.stats.point_bytes, 64, "the sweeps are the same with or without the patch");
    const patched = cache.loadFrame("scene 1", 100, "token");
    assert.equal(fetch[2]?.url, `${BASE}api/scenes/scene%201/patches/review-1/frame?time_us=100`);
    respondFrame(fetch[2], "scene 1", 100);
    await patched;
    await cache.loadPoints("scene 1", 100, "vehicle", "lidar_top", "token");
    assert.equal(fetch.length, 3, "a cached patched frame and the cached sweep ask nothing");
    await cache.loadFrame("scene 1", 100, "token");
    assert.equal(fetch.length, 3);

    // The same source again changes nothing; an append (a new revision) asks again.
    cache.setFrameSource({ sceneId: "scene 1", patchId: "review-1", revision: "0" });
    await cache.loadFrame("scene 1", 100, "token");
    assert.equal(fetch.length, 3);
    cache.setFrameSource({ sceneId: "scene 1", patchId: "review-1", revision: "1" });
    assert.equal(cache.stats.frame_bytes, 0, "the frames of the old revision are forgotten");
    const next = cache.loadFrame("scene 1", 100, "token");
    respondFrame(fetch[3], "scene 1", 100);
    await next;
    assert.equal(fetch[3]?.url, `${BASE}api/scenes/scene%201/patches/review-1/frame?time_us=100`);

    // Another scene is never read through the patch; closing the patch goes back to the scene's frames.
    const other = cache.loadFrame("scene-2", 100, "token");
    assert.equal(fetch[4]?.url, `${BASE}api/scenes/scene-2/frame?time_us=100`);
    respondFrame(fetch[4], "scene-2", 100);
    await other;
    cache.setFrameSource(null);
    const back = cache.loadFrame("scene 1", 100, "token");
    assert.equal(fetch[5]?.url, `${BASE}api/scenes/scene%201/frame?time_us=100`);
    respondFrame(fetch[5], "scene 1", 100);
    await back;
  });
});

test("a frame in flight when the source changes is asked again of the new source, never failed", async () => {
  await withFetch(async (fetch) => {
    const cache = createFrameCache();
    // An answer whose body reads at once, so the steps below need no timer but settle().
    const answer = (entry: Pending | undefined, timeUs: number) => {
      assert.ok(entry, "a frame request was made");
      entry.respond({ ok: true, status: 200, json: async () => frameDocument("scene 1", timeUs) } as unknown as Response);
    };
    const patched = (revision: string) => ({ sceneId: "scene 1", patchId: "review-1", revision });
    const url = (timeUs: number) => `${BASE}api/scenes/scene%201/patches/review-1/frame?time_us=${timeUs}`;

    // A sample the telemetry series (or the pose loader) is reading when the patch is opened.
    const scan = cache.loadFrame("scene 1", 200, "token");
    const prefetch = cache.loadFrame("scene 1", 200, "token", { needed: false });
    assert.equal(fetch.length, 1);
    cache.setFrameSource(patched("0"));
    await settle();
    assert.equal(fetch[0]?.signal?.aborted, true, "the old source's request is let go");
    assert.equal(fetch[1]?.url, url(200));
    assert.equal(fetch.length, 2, "one new request serves both callers");
    answer(fetch[1], 200);
    assert.equal((await scan).time_us, 200);
    assert.equal((await prefetch).time_us, 200);

    // An answer that arrived but was not read yet when an entry was appended is asked again.
    const late = cache.loadFrame("scene 1", 300, "token");
    answer(fetch[2], 300);
    cache.setFrameSource(patched("1"));
    await settle();
    assert.equal(fetch[3]?.url, url(300));
    answer(fetch[3], 300);
    assert.equal((await late).time_us, 300);
    assert.equal(cache.stats.cancelled, 0, "a source change cancels no caller");
    await cache.loadFrame("scene 1", 300, "token");
    assert.equal(fetch.length, 4, "the answer of the source in effect is kept");
    const again = cache.loadFrame("scene 1", 200, "token");
    assert.equal(fetch[4]?.url, url(200), "the answer of the old revision is not");
    answer(fetch[4], 200);
    await again;

    // A scene change still ends a request in flight.
    const gone = cache.loadFrame("scene 1", 400, "token");
    cache.clear();
    await assert.rejects(gone, (error: unknown) => isAbortError(error));
  });
});

test("the frame path quotes the scene and the patch id", () => {
  assert.equal(framePath("a/b", 5, null), "/api/scenes/a%2Fb/frame?time_us=5");
  assert.equal(
    framePath("a/b", 5, { sceneId: "a/b", patchId: "p 1", revision: "3" }),
    "/api/scenes/a%2Fb/patches/p%201/frame?time_us=5",
  );
  assert.equal(framePath("c", 5, { sceneId: "a/b", patchId: "p", revision: "3" }), "/api/scenes/c/frame?time_us=5");
});

test("playback stays buffered when the scene is larger than the cache, also when played again", async () => {
  const times = Array.from({ length: 60 }, (_, index) => index * 100_000);
  const sweepBytes = 10_000;
  const limit = 12 * sweepBytes; // about 11 samples with their documents; the target is 5 ahead
  const asked = new Map<string, number>();
  scope.fetch = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input));
    asked.set(url.href, (asked.get(url.href) ?? 0) + 1);
    const time = Number(url.searchParams.get("time_us"));
    return url.pathname.endsWith("/frame")
      ? new Response(JSON.stringify(frameDocument("a", time)))
      : new Response(new ArrayBuffer(sweepBytes));
  }) as typeof fetch;
  let stream: StreamBuffer | null = null;
  const cache = createFrameCache(limit, undefined, (timeUs) => stream?.forget(timeUs));
  stream = createStreamBuffer({
    source: {
      frame: async (index, options) => {
        const body = await cache.loadFrame("a", times[index], "", options);
        const pointSensors = body.point_sensors.map((item) => ({
          agentId: item.agent_id,
          sensorId: item.sensor_id,
          count: item.count,
        }));
        return { timeUs: body.time_us, pointSensors, cameras: [] };
      },
      points: (index, sensor, options) =>
        cache.loadPoints("a", times[index], sensor.agentId, sensor.sensorId, "", options),
    },
    maxConcurrent: 6,
  });
  stream.configure({
    sceneId: "a",
    epoch: 0,
    times,
    targetSeconds: 0.5,
    speed: 1,
    memoryLimitBytes: limit,
    sampleBytes: (timeUs) => cache.sampleBytes(timeUs),
    bytesPerFrame: cache.estimateFrameBytes(),
    wantsImages: false,
  });
  stream.setPlaying(true);
  for (const round of ["first", "again"]) {
    for (let index = 0; index < times.length; index += 1) {
      stream.setIndex(index);
      cache.setPlayhead(times[index]);
      for (let tick = 0; tick < 20; tick += 1) {
        await new Promise((resolve) => setImmediate(resolve));
        assert.ok(cache.bytes() <= limit, `${round} ${index}: ${cache.bytes()} bytes over the limit`);
      }
      const ahead = Math.min(500_000, times[times.length - 1] - times[index]);
      const progress = stream.progress();
      assert.ok(progress.bufferedAheadUs >= ahead, `${round} ${index}: ${progress.bufferedAheadUs} us ahead`);
      assert.equal(progress.stalled, false);
    }
  }
  // Each round asks once for each request: nothing is fetched, dropped and fetched again.
  assert.equal(asked.size, 2 * times.length);
  assert.ok(Math.max(...asked.values()) <= 2, JSON.stringify([...asked.values()]));
  stream.dispose();
});
