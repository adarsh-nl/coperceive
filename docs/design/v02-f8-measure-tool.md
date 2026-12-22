# v0.2 F8: measure tool in the viewer

Written on 2026-12-21 against `release/v0.2.0` at `fb530b8`; the branch now includes the base at `11c31a0`, which added the Pose over time section. Its charts change the time through the same frame effect as the timeline, so the follow-or-clear rule below applies to a chart click, drag or key with no extra wiring, and a chart press takes pointer capture, so it never reaches the 3D view as a pick. User documentation: [Viewer, Measure](../viewer.md#measure).

## What the feature is

A **Measure** button in the top bar and the `M` key. The user picks two ends in the 3D view (a box's centre, or the lidar point nearest to the click within 8 px) and reads the 3D distance, the ground (XY) distance and the height difference (B − A) in metres, world frame. A line and two lettered markers are drawn. Two tracked boxes are followed through time; any other measurement is cleared when the time changes, and the card says which. `Esc` clears. The keyboard can do the same with `Tab` and `Enter`. Out of scope: areas, angles, saving, exporting.

## What existed on the base

- One ray-caster, inline in the pointer-up handler of `web/src/viewer/Viewer.tsx`, hitting invisible pick meshes for ground-truth boxes, prediction rows and camera frustums (`picks.ts`). The lidar cloud was never picked.
- `inspect.ts`: `PickRecord` (agent, category, track id, world centre, size, index), `toPick`, `boxCenter`, `followPick`.
- Keys in one `window` listener: Space, arrows, `L`, `C`, `F`, `Esc` (leave full screen, else close the split camera), `[`, `]`, `N`, `P`, `1` to `5`. `M` was free.
- Nothing that lists "the boxes in view" of the 3D camera (`sceneStats.boxesInView` counts boxes inside one camera sensor's image, a different thing).

## Where the specification and the code differ

| Specification says | Code says | What was done |
| --- | --- | --- |
| Picking reuses the pick code in `inspect.ts`; no second ray-caster | `inspect.ts` has no ray-caster; the only one is inline in `Viewer.tsx` | The inline pick moved into one function, `pickScene` (`scenePick.ts`), used for selecting and for measuring. `Viewer.tsx` still constructs the only `THREE.Raycaster`; a source-level test holds that. |
| Tab cycles through "boxes in view" | No such list exists | New pure helper `tabOrder`. |
| Four viewpoints (orbit, bird's-eye, chase, camera) | Five: there is also Drone | Nothing depends on the viewpoint; all five work. |
| "Follows the tracks" (the existing follower is `followPick`) | `followPick` falls back to the box's index when the track is absent, which is not tracking | Not used. A tracked end is found by agent and track id only. |

## Modules

| File | Role |
| --- | --- |
| `web/src/viewer/measure.ts` | Pure, no three.js, no DOM: `measure(a, b)`, two-decimal formatting, the state and its transitions (`addEnd`, `advance`, `escaped`, `toggled`, `cleared`), `liveMeasure` (where the ends are at a sample), `tabOrder` / `stepCursor` / `pickOffered`, `nearestPointWithin`, and the card's sentences. |
| `web/src/viewer/scenePick.ts` | `pickScene(raycaster, camera, rect, x, y, layers)` returns a box, a prediction row, a frustum, a lidar point or null. |
| `web/src/viewer/measureLayer.ts` | The three.js objects: line, markers A and B, distance label, Tab outline (the twelve edges of the box). Each line is light dashes over a dark solid line. |
| `web/src/viewer/useMeasure.ts` | React hook: owns the state, reads the stage, draws the layer, and gives the viewer four handlers (click hit, key, Esc, a newly drawn sample). Off for a viewer without controls (the landing page's poster). |
| `web/src/viewer/MeasurePanel.tsx` | The Measure card in the right panel, and the line that stands in for it on the stage in full screen. |
| `web/src/viewer/Viewer.tsx` | Wiring only: the hook call, the layer in the scene, the pick call, two key branches, one call when a sample has been drawn, the button, the card, the full-screen line, and which agent's sweep each run of merged lidar points came from (`points.userData.sweeps`). |

## State and rules

```ts
type MeasureEnd = { kind: "box" | "prediction" | "point"; world: [x, y, z]; agentId: string | null; what: string; trackId: string | null };
type MeasureState = { active: boolean; a: MeasureEnd | null; b: MeasureEnd | null; timeUs: number | null; cursor: Cursor | null; note: string; announce: boolean };
```

- **Picks.** First pick is A, second is B, a third starts a new measurement. In measure mode a click never changes the selection and frustums are not offered to the pick. A box under the pointer wins over a lidar point.
- **Numbers.** `distance3d = |B − A|`, `ground = hypot(dx, dy)`, `height = B.z − A.z`, from world coordinates in metres with +Z up. Screen space is used only to choose which lidar point a click meant and which boxes Tab offers.
- **Time.** "Tracked" means the end is a ground-truth box whose `trackId` is not null. If every end is tracked, the state is kept and `liveMeasure` looks each end up in the sample on screen by agent and track id; a track without a box there gives no numbers and a sentence naming the end, and the numbers return with the box. Otherwise `advance` clears the ends when the sample's time differs from the time of the last pick, and leaves a note naming the end without a track. The time of a pick is the stage's `shownTimes.boxes` (what is drawn), so a pick made between a draw and React's next render is not mistaken for a stale one. For the same reason `advance` is not derived from the rendered frame: the viewer calls it from the place that sets the frame after a draw, so the state and the frame change in one render and no effect sets state. A scene change clears the measurement during render, guarded by the last scene id.
- **Esc.** Full screen first (unchanged). Then `escaped`: a measurement or an offered box is cleared; with nothing to clear, measure mode ends; with measure mode off, Esc goes on to close the split camera (unchanged). While a modal dialog or a menu is open, Esc is left to it and `M` is ignored. Whether one is open is read by a capture-phase `keydown` listener on `window`, because the dialog's and the menu's own handlers run before the viewer's listener and have taken them out of the page by then.
- **Tab order.** The shown boxes (the pick meshes are the record of what is shown) whose centre is inside the camera's view volume; sorted by agent in the legend's order, then tracked boxes by track id (whole numbers numerically, then by code point), then untracked boxes by index. The order depends on the camera only through membership. Tab and Enter are handled only when measure mode is on and the canvas has focus. The cycle has two ends and does not wrap: Tab after the last box, Shift+Tab before the first or with no box offered, and Tab with no box in view are not intercepted, so focus moves on with the measurement kept and every control (Clear on the card included) is reachable. An offer lasts while the canvas has focus and the sample does not change (a box without a track id is keyed by its place in the sample), and Enter picks it only if it is still in view. `M` and Clear move focus to the canvas; the card (the canvas's `aria-describedby`) says how to leave.

## Lidar point picking

`nearestPointWithin` projects every drawn point with the camera's view-projection matrix and keeps those within 8 CSS pixels of the pointer; the nearest wins, and among points within one pixel of the nearest distance, the one closest to the viewer (several points often land on one spot, and the front one is the one drawn). The result is the point's world position. It is one linear pass on the main thread, without a division or an allocation for a point out of reach.

The cost is measured by a unit test on a synthetic cloud of 640,000 points (the real-scale sample of ADR 0020). The figure measured for this change is in the pull request. No chunking or decimation was added: the scan is exact, and a decimated index would make "nearest" approximate.

## Accessibility

- The button is a toggle with `aria-pressed` and `aria-keyshortcuts="M"`; its pressed look is a border and an underline, not a colour.
- End A and end B are told apart by letter in the scene and on the card.
- The card has three `role="status"` regions, so that only the sentence that changed is read: the follow rule or cleared note, the offered box, and (visually hidden) the three numbers as one sentence from the pick of end B until the time changes. The numbers on the card are outside them, so playback does not flood a screen reader. Not yet heard with a real screen reader.
- Markers and labels in the 3D view carry their own light-on-dark ink because the view is dark in both themes and in the dark-only viewer styles; the card uses the theme tokens. A light line alone is lost across light lidar points, so every line has a dark one under its dashes.

## Risks and limits

- A click's scan grows linearly with the number of drawn points; a cloud several times the measured size on a slow machine could exceed one frame. Moving the scan to a worker would remove that; it is not done here.
- In full screen the right panel is hidden. A line under the stage chips then shows the three numbers, "Metres, world frame" and the card's status sentence; the names of the ends and the Tab announcement are not shown there.
- A box hidden by a layer or class filter after it was picked still carries the measurement; the line then ends at a place where no box is drawn.
- After a camera move the card's "Box 2 of 5 in view" keeps the count of the last Tab until the next Tab or Enter; Enter never picks a box that has left the view.
- Esc inside the export dialog or an open menu also reaches the viewer's key handler (it already closed the split camera before this change); the measure tool ignores Esc while either is open.
