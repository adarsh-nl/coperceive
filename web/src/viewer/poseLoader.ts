// SPDX-License-Identifier: Apache-2.0
/**
 * "Load all poses": ask for the frame of every sample that is not loaded yet,
 * a few at a time, through whatever `load` is given (the viewer passes the
 * frame cache, so a frame in the cache or already on its way is not requested
 * twice). Samples the pose log already has are never requested, even when the
 * cache has dropped their frames since.
 */
import { isAbortError } from "./cache";

export type PoseLoadProgress = {
  /** Samples loaded so far, counting those that were loaded before the run. */
  done: number;
  total: number;
  /** Samples whose frame could not be loaded in this run. */
  failed: number;
};

export type PoseLoadResult = PoseLoadProgress & {
  /** The run was stopped before it tried every sample. */
  cancelled: boolean;
  /** What the first failed request said, or null. */
  error: string | null;
};

export type PoseLoadOptions = {
  times: readonly number[];
  /** True when the pose log already has this sample. */
  isLoaded: (timeUs: number) => boolean;
  /** Loads one sample's frame; `signal` detaches this run from the request. */
  load: (timeUs: number, signal: AbortSignal) => Promise<unknown>;
  /** Cancel: no new request starts and the running ones are let go. */
  signal: AbortSignal;
  onProgress?: (progress: PoseLoadProgress) => void;
  /** Requests in flight at once. Three leaves the browser's other connections to playback. */
  concurrency?: number;
};

export async function loadAllPoses(options: PoseLoadOptions): Promise<PoseLoadResult> {
  const { isLoaded, load, signal, onProgress } = options;
  const times = [...new Set(options.times)];
  const queue = times.filter((timeUs) => !isLoaded(timeUs));
  const progress: PoseLoadProgress = { done: times.length - queue.length, total: times.length, failed: 0 };
  let error: string | null = null;
  let stopped = signal.aborted;
  let next = 0;
  const report = () => onProgress?.({ ...progress });
  report();
  // A request shared with playback outlives a cancel here, so Cancel does not wait for it.
  const cancelled = new Promise<never>((_, reject) => {
    const stop = () => reject(new DOMException("Loading the poses was cancelled.", "AbortError"));
    if (signal.aborted) stop();
    else signal.addEventListener("abort", stop, { once: true });
  });
  cancelled.catch(() => undefined);

  async function worker(): Promise<void> {
    while (!stopped && !signal.aborted && next < queue.length) {
      const timeUs = queue[next] as number;
      next += 1;
      if (isLoaded(timeUs)) {
        progress.done += 1; // playback loaded it meanwhile
        report();
        continue;
      }
      // Its own signal per request, so a cancel later never reaches a request that has finished.
      const own = new AbortController();
      const letGo = () => own.abort();
      signal.addEventListener("abort", letGo, { once: true });
      try {
        await Promise.race([load(timeUs, own.signal), cancelled]);
        progress.done += 1;
      } catch (reason) {
        if (signal.aborted || isAbortError(reason)) {
          // Cancelled here, or the cache was emptied (a scene change): stop quietly.
          stopped = true;
          return;
        }
        progress.failed += 1;
        error ??= reason instanceof Error ? reason.message : String(reason);
      } finally {
        signal.removeEventListener("abort", letGo);
      }
      report();
    }
  }

  const workers = Math.min(Math.max(1, options.concurrency ?? 3), queue.length);
  await Promise.all(Array.from({ length: workers }, () => worker()));
  const tried = progress.done + progress.failed;
  return { ...progress, cancelled: (stopped || signal.aborted) && tried < progress.total, error };
}
