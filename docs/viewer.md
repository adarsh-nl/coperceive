# Viewer

Phase 5 draws a schema 1 scene in the local page and can write the same samples to a Rerun `.rrd`. The desktop shell is a plan in [ADR 0007](adr/0007-desktop.md). It is not built.

## Page

```bash
coperceive serve --root /path/to/scene-parent --maps /path/to/maps --predictions /path/to/predictions
```

Open `http://127.0.0.1:8731/`. The Viewer tab is the default. Scene directories are the direct children of `--root` that contain `manifest.json`. Two more flags exist for a staged dataset: `--static DIR` serves a web build from that directory instead of the packaged `coperceive/app/static` (a directory without `index.html` exits 2), and `--media-root DIR` (repeatable) names a directory a scene's image links may resolve into, so a scene that links its `vehicle-side/camera` to the dataset copy serves those files; without it an image outside the scene directory is 400 as before. Both are described under [Staging the val scenes for the viewer](datasets/griffin-details.md#staging-the-val-scenes-for-the-viewer).

The page shell is a light control surface (`#F4F4ED`, borders `#D8D8C7`) around a dark rounded viewport. A dark theme keeps the same viewport and darkens the panels. The choice is stored with the other view settings. Light is the default. Geist is the UI face and Geist Mono is used for changing numbers. The top bar holds the scene, the Viewer and Desk tabs, export, the theme, and a settings popover for the bearer token. The token stays in `sessionStorage`.

The left panel has layers, agents, classes, and display settings. The right panel shows speed, heading, altitude for a UAV, and the point count. Agents are labelled by their `display_name` (`Vehicle 1`, `Drone 1`, `RSU 1`, generated at ingest) in the agent list, the telemetry cards, the camera strip and the split view; the raw `agent_id` is the hover text there and is printed in the selected-box card, and a scene without names shows the raw id. The timeline under the view has a `#DE3B21` playhead, ticks, sparklines for points, speed, and visible boxes, and markers when a sweep gap is wider than 150 ms or an agent enters or leaves an 80 m horizontal range of the vehicle.

Lidar, box wires, and agent trails are on a bloom layer (`UnrealBloomPass`). The map and the ground grid stay matte. A UAV gets a vertical line to `z = 0` and an HTML label with its id and altitude. Viewpoint changes ease with a 0.48 s time constant. Pressing Chase again returns to orbit. `prefers-reduced-motion: reduce` still snaps.

Cameras live in a strip docked between the 3D view and the timeline, 96 px tall, one thumbnail per camera grouped by agent with the agent's colour on the group's edge; `C` collapses it to a one-line bar. Only thumbnails that are on screen request their file, at 160 px, and nothing is requested when the scene summary says no image is staged. Clicking a thumbnail opens a split view: the 3D view on the left at its full height, the camera on the right with the Boxes and Lidar overlays, a compass, speed, heading and timestamp, and a draggable divider between them (30–80 %). `Esc`, the close button or the same thumbnail closes it. The thumbnail and the split pane share one download per file. The strip and split state (`stripOpen`, `splitCamera`, `splitRatio`) are stored in `coperceive-view`. Nothing floats over the 3D view: the status pill, legend and missing-data pill are pointer-transparent, and the browser tests check that the canvas centre and corners hit the canvas. When the browser gives no WebGL context (blocked GPU, remote desktop), the viewport shows a notice naming the reason instead of a blank page; the scene list, timeline and tables keep working, and a browser test launches Chromium with WebGL disabled to check it. Export is one dialog for a sequence, a still, the bird's-eye plot, the camera overlay, and Rerun.

The scrubber steps through recorded pose times. A time that is not a sample is omitted. Poses use `max_gap_us` 0, so the page does not interpolate. Play shows the sample that matches elapsed time at `(t[i+1] − t[i]) / speed`. Image decoding does not schedule steps. A draw that runs long skips to the sample the clock has reached. The sample index does not run ahead of that clock. Speeds are 0.25×, 0.5×, 1×, 2×, and 4×. A non-positive gap uses 100 ms. Loop waits one gap on the last sample, then wraps. Without loop, playback pauses on the last sample. Left and Right step one sample and pause. Hiding an agent does not drop the cache.

## Link to a place

The viewer's address names the place it shows, after `#/viewer?`. Opening such an address, or changing it while the viewer is open, moves the viewer there without a reload:

```text
http://127.0.0.1:8731/#/viewer?scene=Town03-000&time_us=200000&predictions=run-a&output=vehicle%7Cfused&compare=run-b
```

| Parameter | Names | Accepted values |
| --- | --- | --- |
| `scene` | The scene, by its id. | A scene directory name as the server takes it: no slash or backslash, no `..`, not ending in `.partial`. Also not starting with `.`, no control characters, at most 255 characters. |
| `time_us` | The sample time in microseconds, the number the status line shows. | Digits only: no sign, fraction, exponent or leading zero. At most 9007199254740991. |
| `predictions` | The prediction run, by its run id. | A run directory name as the server takes it: no slash or backslash, not starting with `.`, no control characters. At most 255 characters. |
| `output` | One output of that run: the agent id, a vertical bar and the source. In an address the bar is written `%7C`, as in `vehicle%7Cfused` above. | Contains a vertical bar, no control characters, at most 511 characters. |
| `compare` | The run to compare with (run B), by its run id. | As `predictions`. |
| `viewpoint` | The viewpoint, as in the toolbar. | `orbit`, `bird` (Bird's-eye), `chase`, `drone` or `camera`. |
| `color_by` | What **Colour by** colours the boxes by. | `agent`, `class` or `seen` (Seen by). |
| `camera` | The camera of the Camera viewpoint: the agent id, a slash and the sensor id, as in `vehicle%2Fcam_front`. | Only with `viewpoint=camera`; ignored otherwise. Contains a slash with text on both sides, no control characters, at most 511 characters. |

Every parameter is optional, and the order does not matter. Values are percent-encoded; a `+` reads as a space. These eight names are fixed: the app's own lists and buttons that open the viewer somewhere use them too.

- **Scene.** Without `scene`, the place is for the scene the viewer shows (or opens first). A scene the library does not list is never an error page. The viewer shows the scene it would have shown anyway (when it opens) or stays where it is (while it is open), and the status line says `Scene <id> is not in this library. If it is being prepared, it opens here when it is ready.` The whole place waits: when the scene is listed, for example a cluster scene that was still being prepared, the viewer opens it at the place's time and run. Meanwhile the address names the scene that is shown, so the wait ends when the page is closed or reloaded.
- **Time.** The viewer pauses on the sample at that time, also when it was playing or waiting for the buffer ("Buffering…"). When no sample has that time it shows the nearest one (the earlier of two equally near) and the status line says, for example, `No sample at 170000 µs: showing the nearest one, 160000 µs.` The sentence is shown while the playhead is on that sample, until another place is asked for or another scene opens. A place wins over the saved playhead of the desktop app, also in the last seconds of a scene, where a saved playhead starts again from the first sample.
- **Run, output and compared run.** They are selected when the scene has them. A run named without an output shows that run's default output. What the scene does not have is said in the status line and the viewer's own choice stays: `Run <id> has no predictions for this scene; showing <other id>.`, `Run <id> has no output <key> for this scene.`, or `Run <id> cannot be compared with <other id>: they must be two runs evaluated under the same protocol.` These sentences are about the run, not about a sample: they stay in the status line while you step or play, until another place is asked for, another scene opens, or you choose a run, an output or a compared run in the Predictions block. A place without a time does not pause playback.
- **Viewpoint, colouring and camera.** They are applied when the scene's summary is read, as the time is, and win over the saved and the default viewpoint. What the scene does not have is said in the status line and the viewer keeps its own choice: `This scene has no Drone viewpoint, so the viewer keeps its own.`, `This scene does not have the camera that was asked for, so the Camera viewpoint shows the camera chosen in the viewer.` or `This scene has no Seen by data, so the boxes keep the viewer's colouring.` These sentences stay on every sample until another place is asked for or another scene opens. Once applied, they are the viewer's choices like any other: the toolbar changes them, and they are kept as a toolbar choice is (below).
- **No compared run.** A place can start a comparison but cannot end one: an address without `compare` leaves the compared run as it is. So after a link that named a compared run, Back returns to the place before and keeps the comparison; end it in the Predictions block.
- **Invalid values.** A value that breaks its rule is ignored and the rest of the address still applies. A parameter that is given twice is ignored, because the viewer cannot tell which value was meant. Parameters with other names are ignored. Nothing in an address can make the page fail to open.

The viewer keeps its address current. While it is paused, the address names the scene, the sample time, the run, the output and the compared run, written 0.4 s after the last change. It does not name the viewpoint, the colouring or the camera; **Copy link** below adds them. While it plays, the address names no time, so it never points at a sample that is no longer shown. The address is rewritten in place: stepping and scrubbing add nothing to the browser's Back history, and reloading the page opens the same scene, sample and runs again. After a reload the colouring is the one chosen last, because the viewer keeps it in the browser's storage. The viewpoint and the camera are kept only by the desktop app, in its settings file, for the next time it opens the viewer, and there a default viewpoint chosen under Settings wins over the last one. In a web browser a reload shows the viewpoint a scene starts in. Following a link, or choosing an entry of a list that opens the viewer, adds one history entry, so Back returns to the place before. The preview on the landing page ignores the address.

## Sharing a view

**Export → Copy link** puts a link to the place shown on the clipboard:

```text
coperceive://open?scene=Town03-000&time_us=200000&predictions=run-a&output=vehicle%7Cfused&compare=run-b&viewpoint=orbit&color_by=agent
```

Its query is the address above, written by the same code: the scene, the sample time, and the run, the output and the compared run when one is selected, then the viewpoint, the colouring and, in the Camera viewpoint, the camera. Unlike the address it always names the scene, the viewpoint and the colouring and, while the viewer plays, the sample on screen. The button is the first under the Export dialog's title, after **Close**, reached with Tab and pressed with Enter or Space. The line beside it then reads **Link copied.** When the clipboard refuses, or the place has no link (no scene is shown yet, a scene id a link does not take, or names too long for the 512 characters of a link), that line says so, with the link to copy by hand where there is one.

Opening such a link starts the desktop app, or brings it to the front, and opens that scene from the library at that place; when a scene is already open, or the main window is busy, on another page than the Library or has a dialog open, the app asks first with an **Open scene** button. The app takes a link only in the exact form **Copy link** writes and refuses anything else as a whole, with a notice in its main window; it says so too when the scene is not in the library. A link carries no data and cannot name a file, a server or a command. How the system hands a link to the app comes from reading the link plugin and the bundler and has not been tried on a Mac, a Windows or a Linux desktop yet. [Share a place with a link](guides/links.md) has the steps, the notices, the rules and how to check that links work on each system.

## Streaming buffer

The viewer requests samples until the playback buffer in Settings → Viewer → **Streaming buffer** is filled ahead (1, 3 or 5 s of playback, default 3 s; at 2× it buffers 3 s of playback = 6 s of recorded time). It uses the scene's own `times_us` gaps, so a 5 Hz scene needs half the samples of a 10 Hz one. The fetches are priority-ordered: the sample on screen first (its point clouds, then its frame document), then the point clouds of the samples ahead in order, then the remaining frame documents. Camera images stay with the camera strip and the split pane: they request only the thumbnails and the one large image on screen, and prefetching every camera of every sample is exactly the bandwidth mistake the strip already fixed. Requests are deduplicated, and a seek or a scene change aborts the requests whose samples the new position no longer wants (per-request, not only on a scene change). The old fixed four-frame horizon is gone for the stream; prediction-run prefetching keeps its own small horizon.

When playback is running and less than 0.25 s of playback is buffered ahead, the viewer pauses before the clock can stutter, shows the existing **Buffering…** label on the timeline, and resumes by itself once a full playback second is buffered again. The drawn-sample hold above is unchanged: the points and boxes on screen are always from the same sample. An explicit Pause or Play is never overridden — Play during an underrun resumes at once. Near the end of a scene the remaining scene time is the cap, so a fully buffered tail is not a stall.

The cache behind the buffer holds frame documents and point sweeps up to **Client memory limit** in Settings → Viewer: 256, 512 or 1024 MB, default 512 MB. It is byte-accounted: each frame document costs its JSON size, each sweep its `ArrayBuffer` size, and eviction goes to the entries behind the playhead first (farthest behind first), then the farthest ahead; the sample on the playhead is kept unless it is the only thing left. The buffer bar on the timeline shows the filled fraction of the target (from the playhead to the end of what is loaded ahead) and its tooltip names the buffered seconds; the buffer stats are exposed as `window.__COPERCEIVE_BUFFER_STATS__`.

With **Show streaming stats** on (Settings → Viewer; off by default), a small line under the status line shows the buffer ahead in seconds and the target, a rolling MB/s over the last two seconds of fetches, frame-load p50/p95 from the viewer's frame-timing log, and the cache size. The numbers are local to this page session: there is no server-side queue or bandwidth measurement behind them.

The stream settings are stored in state.json like the other preferences (`buffer_target_seconds`, `client_memory_limit_bytes`, `show_stream_stats`), applied live to an open viewer, and read back when the window gets focus. The Rust state layer validates them to those choices, so a hand-edited state.json cannot set a one-minute buffer or a multi-gigabyte cache (it falls back to the defaults).

Each camera with `fy` and `cy` is a frustum: vertical field of view `2 * atan(cy / fy)`, aspect `width / height` when both sizes are set, otherwise `cx / cy`. The lines are 12 m deep in the sensor frame, with +Z forward. Frustum images start off. The layer toggle and the opacity slider stay. Each camera can be turned on from the layer list, from its picture-in-picture chip, or by clicking that frustum. Only enabled cameras are decoded, at 360 px on a worker, and the texture is reused. The choice is stored in `coperceive-view`. The picture-in-picture panel stays. Looking through a camera hides that camera’s plane so it does not sit on the lens. The world is z-up. Each agent has its own colour, the same for its points, boxes, frustums, trail, radar dot, camera overlay, agent-list swatch and telemetry dot (one table, `web/src/viewer/agentPalette.ts`, which takes its colours from `coperceive/agent_palette.json`). The legend in the 3D view names each agent with its colour (at most eight, then "+N more (grey)"), then Lane, then the status chips of an evaluated run; when Color is "Seen by" it shows the seen-by colours instead. In the split view the lidar overlay is the camera's own agent's sweep only (another agent's sweep seen from the camera is a wall of points under the horizon), without points behind the camera or closer than 1 m, coloured by depth from orange near to blue at 60 m and beyond, as 1.6 px squares. A checkbox hides that agent's points, boxes, frustums, and axes. The status line counts points, boxes, and frustums for agents that are still shown.

The first visit to a scene, in orbit, places the camera on the vehicle pose, or on the median point when that pose is missing. Points farther than 80 m in the horizontal plane are left out of that frame. The target is the centre of the remaining box. The camera sits at `span` along x, `-span` along y, and `0.75 * span` along z, with `span = max(box diagonal * 0.55, 18)`. Later scrubs keep that orbit camera until the viewpoint changes. The town map is not part of the frame, so a map that spans hundreds of metres does not zoom the view out.

Viewpoints: orbit (free, `camera.up` world +Z), bird's-eye (48 m above the vehicle, `camera.up` world +Y), chase (12 m behind the agent's heading, which is body +X projected onto the ground plane, and 5 m up, looking 8 m ahead and 1 m up, so it always pitches down about 11.31°; the pose's pitch and roll are ignored. Chase follows the scene's first vehicle. At a sample without that vehicle's pose it holds the vehicle's last pose the viewer has loaded in this scene (an earlier sample, else the nearest later one) and the status line names the vehicle and that pose's time in seconds, as the timeline shows it; with none loaded yet it looks level from 12 m behind and 5 m above the scene centre, heading +X. It never keeps another view's camera), drone (2 m behind the UAV and 1 m up, looking at the vehicle), and camera (the sensor pose). The view direction is the sensor +Z axis. `camera.up` is the sensor −Y axis. On Town03-000 at 1118500000 µs the vehicle front camera's +Y in the world is (0, −0.005, −1), so −Y is up and the road sits at the bottom of that view. The vertical field of view is the frustum's. The near plane is 0.05 m. Orbit controls are off in every locked view. A mode change eases over a 480 ms time constant. A new scene snaps. `prefers-reduced-motion: reduce` snaps every frame. Keyboard: Space, arrows, `L`, `[` `]`, `1` through `5`, `C` for the camera strip, `M` to measure (see [Measure](#measure)) and `Esc` to close the split camera. While measure mode is on, `Esc` first clears the measurement and then leaves measure mode; [Measure](#measure) gives the full order. Keys are ignored in a text field, select, or while Space is repeating a focused button. Click the view first.

Lane centres (`#7dcea0`) and road edges (`#9aa7b2`) are drawn under the lidar when the scene's `map_name` resolves under the maps root. Pass `--maps`, or put the directories in `<root>/maps`. The page asks `GET /api/scenes/{id}/map` first, so each scene's map follows its own town: a Town06 scene after a Town03 scene draws Town06 or says so. A missing map leaves the status ending in `no map for Town06.` (the last segment of the scene's `map_name`), or `no map name in this scene.` when no agent names one. The page requests `./favicon.svg`. `GET /favicon.ico` returns that same SVG.

**Empty states.** When a pane has nothing to show, it says why instead of staying blank. The scene summary carries `point_sweeps`, `image_rows` and `images_staged` (whether a sample of the recorded image files exists; `null` without rows). A pill under the status pill in the viewport lists every gap, one per pane: `Points: no lidar staged.`, `Camera: no camera images staged.` or `Camera: no camera images in this scene.`, `Map: no map for Town06.`, `Predictions: no prediction runs for this scene.` or `Predictions: no predictions root; start the server with --predictions.` The Layers pane repeats the points and map lines under their toggles, the camera panel shows `No image: …` with the same wording (and then requests no image files for that scene, instead of one 404 per camera per sample), and the Predictions block shows the predictions line. A scene that has lidar, image files, a map and a run shows no pill.

The Predictions block in the left panel appears when a predictions root is found (`--predictions`, or `<root>/predictions` with a run in it). Run lists every run that has `boxes.parquet` for the scene; a run that was imported but not evaluated is named so and shows the `coperceive eval run` line instead of controls. For an evaluated run, Compare picks a second run as B, Output picks the `agent · source` the scene card and the timeline follow, and three chip rows filter what is drawn: sources (`single`, `fused`, …), statuses (`tp`, `fp`, `miss`, `ignored`, `below_threshold`, each with its count at the sample), and the four cooperative views (`Recovered`, `Lost by fusion`, `Only other agent`, `Nobody`, each with its scene count). The score slider starts at the run's `score_threshold` and hides predictions below it; a button returns to the run's value. The slider changes the frame counts, not AP. The legend draws each status line as it appears on the data layer, with the B pattern beside it in compare mode. Match rows are drawn with bloom like the ground-truth wires, in the colours and styles of [the predictions spec](spec/predictions.md#colours-and-styles); a matched ground-truth box is dimmed. Clicking a prediction fills the inspector with run, source, score, status, category, the matched track id and the pair's IoU, centre error and yaw error; clicking a ground-truth box adds its status per output and who else sees it. The timeline adds precision, recall and the FP count of the chosen output, with run B as a thinner line, and marks the samples whose recall is more than 0.3 below the scene median. The score is the only prediction setting stored in `coperceive-view`, as `predictionScore`. The commands behind the block are on [the evaluate page](eval.md) and [the models page](models.md); live streaming from a model plugin (`serve --model`) is designed in [ADR 0011](adr/0011-live-model-plugin.md) and deferred while batch mode is in use.

Lidar points are 2 CSS pixels and do not shrink with distance. A 6 pixel size filled the dense part of a Griffin vehicle sweep. The page talks to the server only over HTTP. Rebuild the static files from `web/` with `npm run build` after a UI change. `npm` needs `--legacy-peer-deps` because `openapi-typescript` 7.13.0 declares a TypeScript 5 peer and this app uses TypeScript 6. CI's `web` job rebuilds the bundle and fails when the committed `coperceive/app/static` differs from it, so the packaged page is the current `web/src`. To view a build without committing it, build elsewhere and serve it: `npx vite build --outDir /some/dir --emptyOutDir` then `coperceive serve --static /some/dir …`.

## Browser tests

`tests/test_viewer_browser.py` opens the page in headless Chromium through Playwright (the `dev` extra; run `playwright install chromium` once) against a server started in the test: two scenes in two towns, one with lidar, an image file, a Town03 map and an evaluated run, one with thirty 10 Hz samples and none of that. The tests check that Play moves the sample index with the clock and pauses on the last sample, that choosing the other scene re-reads its frames, retakes the timeline and follows its own town's map in both directions, that the Predictions block names the run and the status chips carry the sample's counts, and that each pane names what is missing. Four more are about places in the address. One opens the page at a place (a sample time, a run, an output and a compared run that are not the defaults). One changes the address of an open page: the playhead and the run follow, a time between two samples lands on the nearest one and says so, a sentence about a run stays while the viewer plays, and the address follows the place shown without adding history entries. One opens a link to a scene that is written into the library afterwards: the place waits and then opens with its time and run. One opens the landing page with a place in its address: the preview ignores it. Three hold a place together with something else that changes the time or the scene: a measurement (a place is a time change for it), a place for the scene just left while another scene still loads, and a place that arrives while the next scene loads after "continue to the next scene automatically". `tests/test_viewer_slow_points.py` serves point sweeps 300 ms apart (like a bandwidth-limited tunnel): the rendered points and boxes stay on the same sample, the timeline says "Buffering…", the buffer bar fills and playback resumes by itself after a stall (the target there is set to 1 s through the initial state), and a place asked for through the address while it buffers stays paused on its sample. One test opens **Pose over time**, compares the missing-pose count with the frame API, seeks by click, drag and arrow key, and counts chart redraws during 4× playback. Two tests open **What agents send**: one compares the route's sizes with the fixture's stored sweeps and the run's boxes, steps with the keyboard, reads the text read-out, the table and the exported CSV, and runs the accessibility checks in both themes; one switches scene while the route is still answering. The **Measure** tests start a second server with one small scene of their own (two tracked boxes that move, a box without a track id and two lidar points, at positions whose distances are exact): they check the three numbers in every viewpoint, the follow and clear rules when the time changes, the keyboard path, the `Esc` and `M` rules with a dialog or menu open, full screen, the landing page's poster viewer, and the tool together with the Pose over time charts. The **Agent disagreement** tests start a server with two synthetic scenes of their own (`tests/disagreement_fixture.py`): they check that the block is off and asks nothing until it is turned on from the keyboard, the line style of each kind of mark, the jumps and Back, the timeline notches, and an answer for the scene just left that arrives after another scene has opened. `COPERCEIVE_WEB_DIST` points the tests at a `vite build` directory; without it they use the packaged bundle, which may be stale. `COPERCEIVE_E2E_SHOTS` keeps the screenshots (`play.png`, `scene-switch.png`, `predictions.png`, `empty-states.png`, `what-agents-send.png`). Without Playwright, a browser that can start, or any bundle, the module is skipped and says why. CI's `e2e` job builds the bundle from `web/` and uploads the screenshots as an artifact.

## HTTP

| Method | Path | Body |
| --- | --- | --- |
| GET | `/api/scenes` | `{scene_id}` rows |
| GET | `/api/scenes/{scene_id}` | agents, sensors, `times_us`, `point_sweeps`, `image_rows`, `images_staged` |
| GET | `/api/scenes/{scene_id}/frame?time_us=` | poses, box lines, frustums, point-sensor counts |
| GET | `/api/scenes/{scene_id}/points?time_us=&agent_id=&sensor_id=` | little-endian float32 `x, y, z` in the world frame |
| GET | `/api/scenes/{scene_id}/image?time_us=&agent_id=&sensor_id=` | the image file recorded for that sample, or 404; a link that resolves outside the scene is 400 unless it lands under a `--media-root` |
| GET | `/api/scenes/{scene_id}/map` | whether a sidecar map is linked |
| GET | `/api/scenes/{scene_id}/map/lines` | world-frame polylines, or 404 |
| GET | `/api/scenes/{scene_id}/predictions` | `{runs: [{run_id, run, evaluated, config, outputs}]}`: every run under the predictions root with `boxes.parquet` for the scene |
| GET | `/api/scenes/{scene_id}/predictions/{run_id}/frame?time_us=&compare=` | `{run_id, time_us, display_threshold, score_threshold, rows, compare}`: the `matches.parquet` rows at that sample with `center`, `size_lwh`, `pose`, `lines`; 404 until `coperceive eval run` |
| GET | `/api/scenes/{scene_id}/predictions/{run_id}/series?compare=` | `{run_id, outputs: [{agent_id, source, times_us, tp, fp, miss, precision, recall}], compare}` from `metrics.json` |
| GET | `/api/scenes/{scene_id}/disagreement?time_us=` | `{scene_id, thresholds, score_rule, seen_by, agents, unlabelled_agents, boxes_unplaced, score, counts, id_pairs_beyond_gate, samples, time_us, sample, records, records_total, records_omitted, max_records}`: [`coperceive disagreement`](guides/agent-disagreement.md) on that scene, every sample's score, and the records at `time_us` (at most 1000, scored ones first), each as `{record, box_a, box_b, pair_gate_m}` with the index of its boxes in that sample's frame document. The command's six thresholds are query parameters with its defaults; a value it refuses is 400 with its message, an unknown parameter 422 |
| GET | `/api/scenes/{scene_id}/predictions/{run_id}/box-comparison?compare=` | the [box comparison](eval.md#two-runs-on-one-scene-box-by-box) of the two runs on the scene: every ground-truth box with its status in each run and a difference class; the page does not use it yet |
| GET | `/api/predictions/{run_id}/failures?group_by=&named_list=&against=&top=&weights=&latency_run=&distance_bins=&visibility_bins=&pose_bins=&timing_bins=` | `{failures, notes, against_without_agent}`: `failures` is the document `coperceive eval failures RUN --from-scores --json` prints with the same flags (`named_list` is `--list`, `weights` the JSON text of a `--weights` file), over the scenes of the library; `notes` are the `note:` and `warning:` lines the command prints on standard error; see [Failures](#failures). A run id that fails the name rule, or a request the command refuses, is 400 with its message; a run that is missing or has no evaluated scene in the library is 404; an unknown parameter is 422 |
| GET | `/api/scenes/{scene_id}/payload-sizes?run_id=` | per agent `raw_points` and `boxes` columns, one entry per sample: the measured bytes and what they count, or null with the reason; boxes from the run when `run_id` is given, else from the annotations; see [What agents send](#what-agents-send) |
| GET | `/favicon.ico` | `favicon.svg` as `image/svg+xml` |
| POST | `/api/scenes/{scene_id}/export/rerun` | `{path, samples}` |
| POST | `/api/scenes/{scene_id}/export/sequence` | `{path, frames, width, height, fps, format}` for one camera |
| POST | `/api/scenes/{scene_id}/export/view` | the same fields for uploaded canvas frames |
| POST | `/api/scenes/{scene_id}/export/bev` | bird's-eye PNG or SVG: `{path, format, time_us, width, height, map_drawn, points, boxes, predictions}`; an optional `run_id` draws that run's match rows |
| POST | `/api/scenes/{scene_id}/export/overlay` | camera image with projected boxes and lidar, same fields |

A scene id that is empty, contains a slash or backslash, or contains `..` is 400. A missing `manifest.json` is 404. Point bytes are empty when that sweep is absent. The server keeps one decoded scene in memory and replaces it when the path changes.

`POST` still requires `X-Coperceive-Request: 1`. When `--token` is set, `/api/*` requires `Authorization: Bearer`. Auth is checked before that header, so a POST with no token is 401 and a token without the header is 403. The export writes `exports/<scene_id>.rrd` under the server root, through `confine`.

## Rerun

```bash
coperceive export rerun /path/scene --out /path/scene.rrd
```

The recording uses the timeline name `coperceive`, in seconds. Transforms and boxes use Rerun's xyzw quaternion. The JSON pose on the HTTP API stays `(qw, qx, qy, qz)`. `rr.init` uses `spawn=False` and the application id `coperceive`. Before init, the command runs `rerun analytics disable` from the same environment when that binary is present. A missing `manifest.json` exits 2. A missing `viewer` extra exits 2 with `RerunUnavailable`.

`coperceive.viewdata` does not import Rerun. `export_rerun` imports it inside the function. The `[viewer]` extra is `rerun-sdk==0.22.1` and `viser==0.2.23`. viser is not the page.

## Map lines blob

Little-endian. A `uint32` polyline count, then for each polyline a `uint32` layer code, a `uint32` vertex count, and float32 `x, y, z`. Code 1 is the lane centre, code 2 is the road edge. The reference line is stored in the map directory and is not in this blob. The transform `world_from_opendrive` has already been applied.

## Camera images

The frame document's frustum rows also carry `image_width_px`, `image_height_px`, `fx`, `fy`, `cx`, and `cy`. The camera strip shows every camera at the current sample; the split view shows the chosen one large. `GET /api/scenes/{id}/image` resolves the path stored in `images.parquet` and confines it to that scene directory. A path that leaves the scene is 400. A missing row or a missing file is 404. The panel then says `No image file for this sample.`

Each visible thumbnail requests its file (and the next sample's) at 160 px; the split pane requests the chosen camera at 960 px from the same download; a collapsed strip requests nothing. (Requesting all nine Griffin cameras per sample queued behind the browser's six connections per host and, over a tunnel, held back the frame and scene requests for seconds.) Choosing another scene pauses playback at once for the same reason. The scene list shows about a dozen scenes before it scrolls. Boxes and lidar are drawn on the image in the browser. The pixel is `u = fx * x / z + cx`, `v = fy * y / z + cy`, with `z` the camera-frame depth. `z <= 0` is not drawn. Each file goes to a worker, which decodes a bitmap at the requested width. When that bitmap's size differs from `image_width_px` and `image_height_px`, the projected pixels are scaled onto the bitmap. The route still returns the original file. The 3D view redraws when the sample, the map, or the camera changes. It does not render a new frame on every display refresh while the view is still. The Boxes checkbox and the Lidar checkbox both start on. Hiding an agent hides that agent's boxes and points on the image as well. The next sample's images are requested after the current ones load, and a second request for the same file waits on the first. The strip keeps the last complete sample on screen until the next images arrive, so during play it can sit a sample or two behind the 3D view instead of flashing empty. A 404 is remembered until the scene changes, so a file that appears later needs a reload.

## Sequence export

Each recorded sample in the inclusive range is one frame. `fps` is the file's playback rate. It does not drop or repeat samples. On Griffin's 100 ms pose gap, 10 fps is the recorded pace. A non-positive gap is not resampled; the sample is still one frame.

```bash
coperceive export sequence /path/scene --out /path/front.mp4 \
  --agent vehicle --sensor front --start-us 1118500000 --end-us 1119400000 \
  --fps 10 --width 960 --height 540
```

`--format` is `mp4`, `gif`, or `png`. When it is omitted, `.mp4`, `.gif`, and `.png` select the format, and any other path is a directory of `frame_000001.png` onward. A `.png` file holds one frame. Width and height of 0 keep the image size. Both edges must be from 2 to 1920, and odd values are rounded down to an even size so MP4 can use `yuv420p`. The image path is confined to the scene directory. A missing file fails the export.

MP4 runs `ffmpeg` from `PATH` with `shell` false. GIF and PNG use Pillow. A missing `ffmpeg` leaves GIF and PNG working.

The page has the same camera export, plus **This view**, which steps the 3D canvas and posts those bitmaps. This view accepts at most 60 frames, because the bitmaps are uploaded. A camera export reads the files on the server and accepts 600. `POST /api/scenes/{id}/export/sequence` is the camera. `POST /api/scenes/{id}/export/view` is the canvas, with base64 PNG frames. Both write under `exports/` through `confine`, and both still require `X-Coperceive-Request: 1`. Rerun export is unchanged.

## View settings

The row under export toggles lidar points, boxes, frustums, the map, and agent axes. Color is by agent or by box class. Point size is 1, 2, 3, or 4 CSS pixels. Boxes are a wireframe or a translucent solid with the wire kept. Categories in the current sample can be hidden. Theme is dark or light. The choices are stored in `localStorage` under `coperceive-view`. That object has no token. The bearer token stays in `sessionStorage` under `coperceive-token`. Reset view restores the defaults: every layer on, color by agent, the Settings point size, wire boxes, no hidden class.

In the desktop app, Settings → Viewer holds the defaults that the toolbar overrides. These are display settings only, and none of them changes a stored result:

- **Point size** (1–4 px, default 2 px; state.json `viewer_point_size`) is the size used by a view whose Point size slider was never moved. Moving the slider marks that view as chosen (`pointSizeChosen` in `coperceive-view`), and the view then keeps its own size. A view saved before the marker existed keeps its size if it is not 2.
- **Camera view** (default **Last used**; `default_viewpoint`, absent means Last used) is the view a scene opens in: Last used (`last_viewpoint`, as before), Orbit, Bird's-eye, Chase, Drone or Camera. A view the scene cannot show opens in Orbit.
- **Theme** (System, Light or Dark, default System; `theme_override`, null means System) is the same setting that the toolbar's sun/moon button and the menu's **Toggle Theme** change.

All three apply live to an open viewer and are read back when the window gets focus. Each section of Settings (General, Viewer, Datasets, Updates) has **Reset to defaults**, which resets only that section. It never moves the local library folder, which has its own move flow in the Library.

Class color is used for boxes only. Points and frustums stay colored by agent, because a sweep has no class.

Agent colours come from an eight-colour palette: Okabe-Ito (the paper-figure palette in `coperceive/plot_style.py`) with black replaced by a light neutral, in the slot order yellow `#F0E442`, blue `#0072B2`, vermillion `#D55E00`, sky blue `#56B4E9`, orange `#E69F00`, bluish green `#009E73`, reddish purple `#CC79A7`, light grey `#C4C4C4`. The first two, three and four slots are the best-separated subsets. A slot depends only on the scene's agent set, never on which agents a frame has: agents sort by type (vehicle, drone, RSU, other) and then by id the way display names are numbered (integer ids numerically first, the rest after them), and the first eight take slots 0 to 7. The ninth and later agents share one grey, `#6E6E6E`. So an agent keeps its colour in every frame of a scene, and a scene with the same agent ids gives them the same colours: V2V4Real's `0` and `1` are always yellow and blue, and so are a Griffin scene's vehicle and drone (vehicles sort first). V2XSet and OPV2V ids are per-scene CARLA actor ids, so their colours follow the sort order, not the id. Every colour is at least 3:1 against the dark 3D view, radar, camera overlays and dark panels, and stays apart under protan, deutan and tritan simulation (`agentPalette.test.ts`). The 3D view is dark in both themes; on light-theme panels each agent swatch has a 1 px ring in the secondary text colour, which is at least 3:1 on the panel. The bird's-eye and camera-overlay exports read the same palette file, so they can colour agents the way this view does or by type; see "Bird's-eye and camera overlay" below. The photo strip keeps its own Boxes and Lidar checkboxes and does not read this row.

## Pose over time

The right panel has a section **Pose over time**. Choose **Show** to open it. It is closed by default and does no work while closed. It charts one agent's pose over the whole scene, so a jump in pitch, a flipped heading or a gap in the poses can be found without decoding poses by hand.

- **Agent** picks the agent. The default is the agent Chase follows (the scene's first vehicle), or the scene's first agent when it has no vehicle.
- Four charts share one time axis, from the scene's first sample to its last: **Roll**, **Pitch**, **Yaw** and **Speed**. A vertical line marks the current sample.
- Beside each chart's name are the value at the current sample and the minimum and maximum over the loaded samples, for example "now 1.2° · min -0.4° · max 3.0°". A screen reader reads the same text.
- Click or drag on a chart to go to the nearest sample. Like the timeline, this pauses playback. With a chart focused (Tab), Left and Right step one sample, and Home and End go to the first and the last sample. In [measure mode](#measure) a click on a chart still goes to that sample and is never taken as an end of the measurement, and `M` pressed with a chart focused moves focus to the 3D view.

| Value | Unit | Meaning |
| --- | --- | --- |
| Roll | degrees, −180 to 180 | Rotation about the body x axis (forward). Positive roll lifts the left side. |
| Pitch | degrees, −90 to 90 | Rotation about the y axis (left) after yaw and before roll; this is the body y axis only when roll is 0. Positive pitch is nose down. |
| Yaw | degrees, unwrapped | Rotation about the world z axis (up), counter-clockwise seen from above. Yaw 0 points along world +X. |
| Speed | metres per second | The straight-line distance from the agent's previous pose to this one, divided by the time between them. |

The angles are read from the agent's pose (`world_from_body`) as `R = Rz(yaw) · Ry(pitch) · Rx(roll)`: roll is applied first, then pitch, then yaw. This is the composition of `SE3.from_rpy_deg` and of [the conventions page](geometry/conventions.md): right-handed rotations, body axes x forward, y left, z up (FLU). For a dataset whose source is left-handed (OPV2V, for example) these are the angles of the stored pose, after the one reflection of [ADR 0012](adr/0012-left-handed-sources.md); they are not the angle fields of the source files. Hover the name of an angle chart for its line of this table and the order of the angles; **What the angles mean** under the charts has the same text for the keyboard.

- A quaternion and its negative are the same rotation and give the same angles, so a sign flip in the data is not a spike.
- Yaw is unwrapped: where the pose's yaw passes ±180° the curve continues instead of jumping by 360°. The read-out then gives the pose's own angle first: "now -150.0° (210.0° unwrapped)".
- Unwrapping starts again after a part of the scene that is not loaded yet, because the turns made in that part are not known: the curve goes on from the pose's own angle there. When that part loads, the unwrapped values after it, and with them the minimum and maximum, can move by whole turns (360°). Samples without a pose do not restart it.
- With the nose straight up or down (pitch ±90°) roll and yaw cannot be told apart. Roll is then shown as 0 and yaw carries the whole turn.
- This yaw is not the heading in Telemetry. That one is a compass heading: clockwise from world +Y, 0 to 360°.

The time axis holds every agent's sample times together, so an agent can have samples without a pose:

- At a sample where the chosen agent has no pose, each chart has a short tick on its axis, and the line under the charts counts them: "12 samples without a pose". Ticks that would fall on the same pixel are drawn as one; the count is always exact. The curve joins the agent's poses on either side of such a sample, and speed is taken between those two poses.
- The charts use the poses of the frames the viewer has loaded or prefetched. A part of the scene that is not loaded yet is hatched and has no curve: nothing is drawn for it, and it is not counted as "without a pose". With no scene loaded (none is open, or the chosen one is still loading) the section says "No scene is loaded yet." "Loaded 12 of 30 samples." says how much is there.
- While playback is paused the viewer reads every sample for the timeline, so the charts usually fill by themselves. **Load all poses** asks for the missing frames at once, also during playback: three at a time, through the same cache as playback, and never twice for the same sample. A progress bar shows how far it is and **Cancel** stops it; samples already loaded stay. If a frame cannot be loaded the section says how many failed and why, and **Load all poses** can be chosen again.
- The frames it loads count against the client memory limit like any others. The poses are kept apart from that cache, so a frame that is evicted later does not empty the charts.

The charts redraw at most ten times per second, also during playback, and less often on a scene of more than 2,000 samples (once per second at 20,000). Poses cannot be edited here and the charts are not exported.

## What agents send

The right panel has a section **What agents send**, closed until you choose **Show** (it asks the server for nothing while closed). For every sample it shows how many bytes each agent's raw points and each agent's own boxes take, so the cost of sharing points (early fusion) and boxes (late fusion) can be read per agent and per frame. The steps are in the guide [What agents send](guides/what-agents-send.md).

- **Payload** picks **Raw points** or **Boxes**. They are alternatives, so the chart never adds them.
- One bar per sample, stacked by agent, the first agent of the legend at the bottom; the line above the chart gives the byte count at its top. Each agent keeps its viewer colour and also gets a pattern (solid, stripes, dots, grid, cross-hatch, back stripes, lines, rings), so the first eight agents differ in shape as well as colour. From the ninth agent on, agents share the palette's grey and the patterns repeat, so two of them can look the same: use the read-out or the table there.
- A hollow mark under a column means that some agent whose payload is measured has no value at that sample, so a column with nothing measured never looks like a column of zeros.
- The read-out under the chart (also the chart's text for a screen reader) gives each agent's bytes and what they count, or why the value is missing, and the total of the measured agents. Click or drag on the chart, or focus it with Tab and use Left, Right, Home and End, to move to a sample; this pauses playback, like the timeline.
- **Show table** lists every sample, with — where a value is not measured and a total that says how many agents it sums when some are not measured; **Export CSV** saves both payloads (columns below).

| Payload | Size | Read from |
| --- | --- | --- |
| Raw points | The agent's lidar sweeps at exactly the sample time as the scene store keeps them: x, y, z, intensity as little-endian float32, 16 bytes a point, summed over its sensors. | The `nbytes` column of `point_index.parquet`; the point data is not read. |
| Boxes | One 46-byte record per box: centre, size and rotation quaternion as stored (10 float32), the score (float32, NaN for an annotation), the class as a uint16 index into the sorted class list. Little-endian, no header. | With a prediction run shown in the Predictions block: the run's `single` output of each agent (its own detections; `fused` is what it holds after receiving, so it is not counted). Only a scene with no prediction run shows the scene's annotations instead, because the Predictions block always shows one of a scene's runs. The line above the chart says which. |

These are sizes of stated layouts of data that exists: nothing is sent, there is no compression, and feature maps, message headers and the link are not measured. A value that cannot be measured is shown as missing, with the reason, never as zero:

- No point index: every agent's raw points are "not measured". An agent with no sweep in the scene, or no `single` box in the run, or no annotation: that payload of that agent is "not measured". Boxes of a run never fall back to annotations.
- No sweep of an agent at a sample: "no sweep at this sample". Neither a pose nor a box: "not recorded at this sample".
- A pose and no box counts as 0 bytes only when the source has boxes of some agent at that sample: for a run, a `single` box of some agent (its `fused` boxes there, or a record in `run.json` that it finished the scene, do not count); for annotations, an annotation of some agent. Otherwise it is missing: "the run has no single boxes of any agent at this sample" (a run made with `coperceive predictions import` may hold per-agent boxes at some samples only) or "no agent has an annotation at this sample". A sample where no agent detected or annotated anything is therefore missing too, not 0.

The CSV has a header line, CRLF line ends and one row per sample, payload and agent, in time order: `scene_id`, `sample` (1 for the first), `time_us`, `agent_id`, `kind` (`raw_points` or `boxes`), `bytes` and `items` (points or boxes; both empty when not measured), `sweeps` (raw points only), `boxes_from` (`run:<run id>` or `annotations`, boxes only) and `note` (why the value is missing). A text cell that a spreadsheet would read as a formula (starting with `=`, `+`, `@`, a tab, or a `-` that does not start a number) gets a leading `'`. If the scene's tables cannot be read, or its point index holds a sweep that is not 16 bytes a point, the section says so; prepare the scene again, then choose **Hide** and **Show**.

The same numbers are served at `GET /api/scenes/{scene_id}/payload-sizes` ([HTTP](#http)); per agent, `boxes.missing` gives the code of a missing sample (`not_recorded` or `not_covered`) when the agent's `note` is empty.

## Bird's-eye and camera overlay

```bash
coperceive export bev /path/scene --out /path/bev.svg --maps /path/maps --time-us 1118500000
coperceive export overlay /path/scene --out /path/front.png \
  --agent vehicle --sensor front --time-us 1118500000
```

`--format` is `png` or `svg`. When it is omitted, the `--out` suffix selects it. The bird's-eye axes are east (+X) to the right and north (+Y) up. The window is the shown agents' trails, the boxes, and lidar within 120 m, with padding. It is not the whole town. Lane centres and road edges are drawn when `--maps` (or `<scene>/../maps`) resolves the scene's `map_name`. The camera figure is the stored image with the pinhole projection on top. `z <= 0` is omitted. A path that leaves the scene directory is refused.

The page buttons are **Bird's-eye** and **Camera overlay**. They use the current sample and the view settings (layers, theme, colour, hidden classes, hidden agents). The file is written under `exports/` and downloaded. PNG and SVG are both offered. The 3D bird's-eye viewpoint is unchanged.

`POST /api/scenes/{id}/export/bev` and `POST /api/scenes/{id}/export/overlay` return `{path, format, time_us, width, height, map_drawn, points, boxes, predictions}`. Both still require `X-Coperceive-Request: 1`.

### Agent colours in the figures

A figure colours each agent in one of two ways.

| Choice | What it does |
|---|---|
| `type` | Every agent takes the colour of its type: vehicle, drone, roadside unit or other. This is the default on the command line, and a figure written with it is drawn exactly as before the choice existed. |
| `agent` | Every agent takes its own colour, the one it has in the viewer: the eight palette colours in the viewer's slot order, and one grey for the ninth and later agents. |

```bash
coperceive export bev /path/scene --out /path/bev.svg --colour-by agent
coperceive export overlay /path/scene --out /path/front.png \
  --agent vehicle --sensor front --colour-by agent
```

`--colour-by` is also accepted as `--color-by`. It is not `--color agent|class`: that flag only decides whether a box takes its agent's colour or a class colour, and the two combine (`--colour-by agent --color class` draws class-coloured boxes with agent-coloured points, trails and markers).

With `agent`:

- The bird's-eye legend lists the agents that are shown, by display name (`Vehicle 1`; the raw id when a scene has no display names), in the viewer's slot order. Agents after the eighth share one entry, `+N more (grey)`. With `type` the legend is unchanged: one line per trail, labelled with the raw id.
- A hidden agent keeps its slot, so hiding one agent never changes another agent's colour.
- The camera figure has no legend in either mode.
- On the light theme, the bird's-eye figure gives everything agent-coloured a thin dark edge: trails, box wires (a filled box gets an outline), legend lines and lidar points. The palette was chosen for the dark view: on the light figure background five of its eight colours are below 3:1 contrast (yellow 1.29, light grey 1.70, orange 2.20, sky blue 2.25, reddish purple 2.99), and the edge keeps them visible. The edge of a lidar point is very thin (0.3 pt), so a light-coloured sweep is still fainter there than on the dark theme; use the dark theme when the points are the subject of the figure. The camera figure draws on the image, not on the theme's background, and has no edges.

In the Export dialog, **Colour agents by** is next to the plot format and offers **Agent** and **Type**. It starts on **Agent**, because the viewer always colours agent by agent, so **Bird's-eye** and **Camera overlay** match the 3D view unless you choose **Type**. The toolbar's **Colour by** still decides the boxes: **Class** gives class-coloured boxes, and **Seen by** has no figure equivalent, so boxes take their agent's colour and the dialog says so. The Paper panel has its own **Colour agents by** for the qualitative frames; it appears when **Qualitative frames** is ticked.

The POST bodies take `agent_colors`, `"type"` (the default, so an existing client gets the figures it got before) or `"agent"`. Any other value answers 400 `agent colours must be type or agent (--colour-by on the command line, agent_colors in a request)`; the text names the option so that it is not mistaken for `color_by`, whose own refusal is `color must be agent or class`.

`coperceive export bev --run <run_id>` and a `run_id` in the bird's-eye POST draw the match rows of that evaluated run at the sample on top of the ground-truth boxes, in the status colours and line styles of [the predictions spec](spec/predictions.md#colours-and-styles); the legend names each status and a matched ground-truth box is dimmed to 40 %. The predictions root is `<scenes root>/predictions` when it holds a run, or `--predictions` (`coperceive serve --predictions`, `coperceive export bev --predictions`). Without one, the three prediction routes and a `run_id` answer 404 `no predictions root`.

## Measure

The **Measure** button in the top bar, or the `M` key, turns measure mode on. Click a first place (end A) and a second place (end B) in the 3D view:

- A click on a box takes the box's centre. Ground-truth boxes and the drawn boxes of an evaluated prediction run both count.
- A click on the lidar cloud takes the point drawn nearest to the pointer, if one is within 8 px. When several points are drawn on the same spot, the one closest to you is taken.
- A box under the pointer wins over a point. To pick a point inside a box, turn the Boxes layer off first.
- A click on empty space does nothing. A third click starts a new measurement.

While measure mode is on, a click measures instead of selecting: the Selected card keeps what it showed, and a click on a camera frustum does not switch its image on.

The scene shows a line between the two ends, a marker with the letter A or B on each end, and the 3D distance at the middle of the line. The line is drawn as light dashes over a dark line, so it shows on the dark ground and across lidar points of any agent's colour. A **Measure** card in the right panel names each end and the agent it belongs to (the agent that annotated the box, the agent whose lidar recorded the point, or the agent of the prediction output). The same object annotated by two agents is two boxes at nearly the same place, so the agent name tells you which one you picked. The card shows three numbers, in metres with two decimals:

| Number | Meaning |
| --- | --- |
| 3D distance | The straight-line distance from A to B. |
| Ground distance (XY) | The distance from A to B with height ignored: the length of the line as seen from straight above. |
| Height difference (B − A) | B's height minus A's height, with its sign: positive when B is higher than A. |

All three come from world coordinates: metres in the scene's world frame, +Z up. The card says "metres, world frame" and adds the frame's name when the scene has one (for example ENU). The numbers do not depend on the viewpoint, the zoom or the window size; they are the same in Orbit, Bird's-eye, Chase, Drone and Camera.

**When the time changes.** If both ends are ground-truth boxes with a track id, the measurement follows the two tracks: step or play, and the line and the numbers move with the boxes. A click, a drag or an arrow key on a [Pose over time](#pose-over-time) chart is a time change like any other. At a sample where one of the tracks has no box, the card says which end is missing and shows no numbers; they return when the box does. A box is followed by its track id only, never by its place in the sample's list. If either end has no track (a lidar point, a prediction box, or a box without a track id), the measurement describes only the sample it was made at. The card says so beforehand, and when the time changes the measurement is cleared and the card says which end had no track. A tracked end follows its box even when that box is no longer drawn because its agent, its class or the Boxes layer was hidden after the pick: the line then ends where no box is shown.

**Clearing.** `Esc` clears the measurement, and a second `Esc` leaves measure mode. The button or `M` leaves measure mode and clears the measurement in one step. **Clear** on the card clears it, stays in measure mode and puts focus back in the 3D view. `Esc` keeps its other uses, in this order: it leaves full screen first, then clears the measurement, then leaves measure mode, and only then closes the split camera view. While the Export dialog or a menu is open, `Esc` closes that and leaves the measurement alone, and `M` does nothing until it is closed. Opening another scene clears the measurement.

**Keyboard.** `M` turns measure mode on and moves focus to the 3D view. With focus there, `Tab` steps through the boxes that are shown and in view, and `Shift+Tab` steps back. The box on offer has a dashed outline with the label "Enter picks this box", and the card reads, for example, "Box 2 of 5 in view: car 42, Vehicle 1. Press Enter to pick it." `Enter` picks it as the next end. The order is fixed: agent by agent in the legend's order, then that agent's boxes with a track id (whole-number ids in numeric order, then the others), then its boxes without one in the order the sample lists them. Moving the camera changes which boxes are in view, never their order. The steps have a first and a last box and do not wrap around: `Tab` after the last box, and `Shift+Tab` before the first box or with no box on offer, move focus to the next or the previous control as they do anywhere else, and the measurement stays. That is how the keyboard reaches **Clear** on the card, the timeline or Export while a measurement is kept. In a sample with many boxes in view there is a shorter way out: `Shift+Tab` with no box on offer leaves the 3D view at once, and `Esc` clears the measurement as **Clear** does. Back in the 3D view, `Tab` starts again at the first box. A box stays on offer only while the 3D view has focus and the time does not change. If it has left the view when you press `Enter` (the camera moved, or its layer was hidden), nothing is picked and the offer goes. Lidar points and prediction boxes are picked with the pointer only.

In full screen the right panel is hidden, and the card with it. A line under the chips at the top of the 3D view then carries what the card would: the three numbers with "Metres, world frame", and one sentence that says what a time change will do, which tracked end has no box at this sample, or why the measurement was cleared. A measurement is not saved or exported; areas and angles are not measured.

Picking a lidar point looks at every drawn point once per click, on the page's main thread. `web/src/viewer/measure.test.ts` times that scan on a synthetic cloud of 640,000 points, the real-scale sample of [ADR 0020](adr/0020-viewer-at-real-scale.md) (four agents with about 160,000 points each), and prints the time.

## Failures

The right panel has a section **Failures**, closed until you choose **Show** (it asks the server for nothing while closed). It shows, for the run chosen in the Predictions block, what [`coperceive eval failures --from-scores`](eval.md#failure-groups-and-lists) prints: the run's worst frames, where its misses and false positives are, and named lists of frames. It covers every scene of the library the run evaluated, not only the scene on screen. A cause is a rule label for where a failure was counted, not a claim about why the model failed.

- **Group failures by** chooses the causes. The first four are read from the stored scores and open no scene; **Pose disagreement** and **Timing gap** read each evaluated scene's pose and box tables (never the points), which the server then keeps per scene until those files change. Each grouped cause gets a table of its buckets, worst first, with misses, false positives, badness and frames.
- **List** chooses the rows: **Worst frames** (the ranking), **Frames with a tag**, **Fusion made it worse** (fused output against the same agent's single output on the agent's own boxes), or **Worse than another run**, which compares with another evaluated run of the scene shown. Choosing a bucket in a table lists the frames in that bucket. **Rows** is `--top`.
- **Bins and weights** takes the bucket edges of each cause and the JSON of a weights file, for this request only. The answer echoes them; they are never saved. Edges apply to a cause that is grouped.
- **Show list** sends the request, each time you choose it: with the request unchanged it asks again, for example after a failed answer. Notes and warnings of the command (stored scores that disagree with `metrics.json`, a scene without `outcomes.json`, two runs scored with another config or preset) are shown above the results; a request the command refuses is shown with its message.
- **A row opens its frame**: its scene at its time, with the run and the row's output chosen, and for **Worse than another run** the other run as the compared run. It goes there as a [link to a place](#link-to-a-place) does: one entry in the browser's history, so Back returns to the sample before. When the row is in another scene, the section keeps its request and its rows while that scene opens, so you can work down one list across scenes; a scene without the run starts the section afresh.
- **Where adding an agent made it worse.** Compare a run with the run made without one agent (`coperceive eval contribution plan` prints the commands; such a run is named `<run>-without-<agent>`). When the other run's fault spec leaves out exactly one agent and this run applied none, the section names that agent. It does not check that both runs used one model, checkpoint and options; `coperceive eval contribution report` does.

## Agent disagreement

The **Agent disagreement** block in the left panel shows where the agents' own boxes disagree at the sample on screen. It is the analysis of [`coperceive disagreement`](guides/agent-disagreement.md), run by the server on the open scene with the command's default thresholds, which the block states. It is off until you turn on **Show disagreement**, it asks the server for nothing while it is off, and it is not saved: a new page starts with it off.

When it is on, each record of the sample is listed in words: what one agent has and the other has no box for, with what the other agent's list holds at its neighbouring label times; the distance, heading and size differences of a pair; the two class names; or the gap to the other agent's nearest label time. Agents are named as in the agent list. In the 3D view the records' boxes are marked by kind. Each kind has its own line style, so the colour is only a second cue:

| Kind | Mark in the 3D view |
| --- | --- |
| Pose or size (`geometry`) | A solid outline around both agents' boxes, and a solid line between their centres. |
| Class (`class`) | Long dashes around both boxes. |
| Only one agent (`presence`) | A dotted outline around the box, and a dotted ring of 1.5 m radius at its centre: the place where the other agent has no box. |
| Label time (`timing`) | None: there is no box to mark. The record is listed only. |

- **Hidden boxes.** A box whose agent or class is hidden, or every box when the Boxes layer is off, gets no outline. Rings and lines are still drawn.
- **Time changes.** The marks belong to the sample they describe, as the boxes do. When the time changes they go with the old boxes, and the new sample's marks and list appear when its records arrive; meanwhile the block says it is reading them. Opening another scene shows that scene's records; an answer for the scene just left is dropped.
- **Timeline.** Each sample whose score is above 0 has a hollow notch on the timeline, taller than the other marks. **Previous scored sample** and **Next scored sample** go to the nearest one before or after the sample shown.
- **Jumps.** A row of an "only one agent" record has buttons for the other agent's label time before and after; a label-time row has one for the other agent's nearest label time. Every jump, and the two buttons above, opens the viewer at that sample in the same way as a [link to a place](#link-to-a-place): it adds one entry to the browser's history, so Back returns to the sample before.
- **Same id, far apart.** Two boxes with a track id the scene shares are taken as one object at any distance (`shared_track`). When their centres are further apart than the pairing gate, `max(2 m, 0.5 × the longer box length)` (the gate the command uses for boxes without a shared id), the row says that they may be two objects, the line between them is dashed, and the legend counts such records in the scene. The count is of records, one per pair and sample: the same two boxes far apart at 50 samples count 50. On a dataset whose ids are each file's own, such as V2V4Real, this is how two objects that happen to share an id show. Nothing is paired again: the records are the command's.
- **Limits.** At most 1000 records of one sample are listed, scored ones first, and the block says how many more there are; the counts and scores cover all of them. When the scene records no observer, the block says that "only one agent" records are not looked up further and add nothing to the score.

Every control of the block is a button that `Tab` reaches. The legend's line samples are drawn on the dark ground of the 3D view, so they read the same in the light and the dark theme.

## What this phase does not do

It does not draw radar, semantic or instance labels, or depth colour, and it does not show exposure or provenance, because the Griffin-25m dev tier does not carry those fields. It does not open a second viewer port or package a Tauri or Electron app. It does not load Griffin recordings or OpenDRIVE bytes into the repository.
