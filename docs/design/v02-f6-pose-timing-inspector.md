# F6: pose and timing inspector in the viewer

Design note for v0.2 item F6, against `release/v0.2.0` at `fb530b8`, in the same pull
request as the code. User documentation: [Viewer, "Pose over time"](../viewer.md#pose-over-time).

## Why

Finding the chase problem of v0.1.3 needed agent poses decoded by hand. The viewer already
holds every pose it loads; this item shows them: roll, pitch, yaw and speed of one agent
over the whole scene, with the samples where the agent has no pose.

## Audit: what exists

| What | Where | Used how |
| --- | --- | --- |
| Poses the viewer has loaded | `PoseLog`, `web/src/viewer/viewGoals.ts` | The data source. It kept poses only: it could not tell "frame loaded, agent has no pose" from "frame not loaded". |
| Who feeds it | the frame cache's `onFrame` (`cache.ts`, wired in `Viewer.tsx`) and the two draw paths | Unchanged. Prefetched frames are recorded too. |
| Frame cache | `createFrameCache` in `cache.ts`: joins a request already in flight, `needed: false` plus an `AbortSignal` for a cancellable prefetch | "Load all poses" goes through it. |
| The scene's samples | `summary.times_us`: every agent's pose times together (`coperceive/viewdata.py`, `pose_times`) | The time axis. A slower agent has no pose at most samples. |
| Frame document | `GET /api/scenes/{id}/frame`: one row per agent, `pose: null` when it has none | No new route is needed. |
| Speed | `speedMps` in `telemetry.ts` | Reused. |
| Sparklines | `sparkPaths` in `telemetry.ts`, `scaledPath` in `timeline.tsx` | Not reusable: both clamp negatives to zero. |
| Rotation to angles in `web/src` | none (`headingDeg` is a compass heading) | A new function. |
| Rotation to angles in Python | `SE3.from_rpy_deg` builds `R = Rz(yaw) · Ry(pitch) · Rx(roll)`; `se3.py` has no inverse. `validate.yaw_deg` reads yaw only. | The convention to match. |
| Chosen agent | `chasedAgent` (the first vehicle) | The default. |
| Side panel | `SceneCard`, `Inspector`, `Radar` in `SidePanel.tsx`; Radar's Show/Hide button | The section follows Radar's pattern. |
| Keys | one `keydown` listener on `window` in `Viewer.tsx` steps on Left and Right | A focused chart must stop those keys there, as the timeline track does. |

The viewer's telemetry effect reads every frame while playback is paused, so the log
usually fills without help. During playback it waits: then "Load all poses" matters.

## What is built

New modules under `web/src/viewer/`, each pure one with a `node:test` file:

- `poseEuler.ts`: `poseRpyRad(pose)` (roll, pitch, yaw in radians, or null for a
  quaternion without length), `unwrapDeg`, `wrapDeg`. Every term is a product of two
  quaternion components, so `q` and `−q` give identical angles.
- `poseSeries.ts`: `buildPoseSeries(times, poses, loaded)` gives each sample a state
  (`pose`, `missing`, `unloaded`) and the four series; `channelRuns` (lines to draw),
  `unloadedSpans`, `missingText`, `loadedText`, `channelSummary` (the text alternative)
  and the convention texts.
- `charts.ts`: chart arithmetic with no DOM: `extentOf`, `paddedDomain`, `scaleLinear`,
  `runsPath` (gaps, dots for lone points, a vertex cap that keeps spikes), `ticksPath`,
  `nearestIndex`, `valueAtPointer`, `percentAt`, `createUpdateGate`.
- `LineChart.tsx`: one small SVG line chart that is also a slider (`role="slider"`).
- `poseLoader.ts`: `loadAllPoses`, the run behind "Load all poses".
- `PoseInspector.tsx` and `poseInspector.css`: the section.

Changed: `PoseLog` records the sample time of every frame and gains `loadedTimes`,
`poses`, `version` and `subscribe`; `lookup` is untouched, so chase behaves as before.
`Viewer.tsx` gets one import and one element; `main.tsx` one style import.

## Interfaces

```ts
// viewGoals.ts
class PoseLog {
  get version(): number;                       // +1 per new sample time and per emptying
  subscribe(listener: () => void): () => void;
  loadedTimes(sceneId: string): ReadonlySet<number>;
  poses(sceneId: string, agentId: string): ReadonlyMap<number, Pose>;
}
// charts.ts: the shared chart module, first version. Later items add marks to it.
type ChartPoint = readonly [x: number, y: number];
type ChartRun = readonly ChartPoint[];         // one unbroken line
function runsPath(runs, x, y, maxVertices?): string;
function createUpdateGate(update, intervalMs?, clock?): { request(): void; cancel(): void };
// poseLoader.ts
function loadAllPoses(options: { times; isLoaded; load; signal; onProgress?; concurrency? }):
  Promise<{ done; total; failed; cancelled; error }>;
```

No on-disk format, HTTP route, setting or dependency is added. The only fixture is
`tests/fixtures/pose_euler/rpy_round_trip.json` (twenty synthetic angle triples).

## Decisions

1. **Parity with `se3.py` is a round trip.** `se3.py` has no inverse and gets none. The
   fixture holds angle triples and the quaternions `from_rpy_deg` builds from them;
   `tests/test_pose_euler_fixture.py` holds the file to `se3.py`, and
   `poseEuler.test.ts` holds the TypeScript function to the angles within 1e-6 rad.
2. **Three states per sample**, from the smallest change to `PoseLog`: a set of loaded
   sample times beside the poses.
3. **Lines join an agent's consecutive poses across samples without a pose and break at
   unloaded samples.** The timeline is the union of all agents' times, so joining only
   neighbouring samples would leave a slower agent without any line or speed. Speed is
   the distance between those two poses over the time between them.
4. **The x axis is time**, not the sample index (the timeline's), so uneven sampling shows.
5. **Its own agent menu**, default the chased agent. The spec's "selected agent" has no
   single counterpart in the viewer; the camera strip's focus agent is something else.
6. **Closed by default, not stored.** While closed nothing is subscribed or computed.
7. **Yaw only is unwrapped**, as specified, and afresh after each unloaded stretch (its
   turns are unknown). At gimbal lock roll is 0 and yaw carries the turn.
8. **Conventions are shown three ways**: a tooltip per chart name, a "What the angles
   mean" disclosure (a tooltip alone cannot be reached by keyboard), and the docs.
9. **One gate for redraws.** The current sample, the log's version and the end of a load
   run reach the charts through `createUpdateGate`: at most one redraw per 100 ms (per
   `samples / 20` ms above 2,000 samples), the last state never lost. The series is
   rebuilt only when the log or the agent changed; a cursor move reuses it.
10. **"Load all poses" uses `needed: false`**, three requests at a time, skips what the
    log has (the cache evicts), records each frame itself (the cache announces only what
    it fetches, not what it still holds) and stops quietly on any abort.
11. **Hand-drawn SVG, no chart library.** A run of more than 600 vertices is thinned to
    the lowest and highest vertex of each part; ticks are capped at one per drawing unit.

## Risks

- **Long scenes.** "Load all poses" is one frame request per sample; frames carry boxes
  too. The requests run three at a time and count against the client memory limit;
  eviction never empties the charts, because the log keeps the poses. Rebuilding the
  series is linear in the samples (timed in Node only, see the pull request): on a very
  long scene one rebuild can pass 16 ms, which is why such scenes redraw less often.
- **A stale scene.** A late frame of the old scene would make `PoseLog` switch back. The
  section unmounts when the chosen scene differs from the summary; that aborts the run,
  and a run that was let go records nothing.
- **Screen readers.** Four sliders add four tab stops. The loaded count is not a live
  region, because it changes many times per second.
- **Themes and hardware.** The plot uses only tokens the dark-only viewer styles also set;
  its contrast is computed from them. Rendering, pointer capture and focus: by hand.
