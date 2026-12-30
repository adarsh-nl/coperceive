# A8: feature viewer

Design note for the v0.2 item "feature viewer": per-agent bird's-eye-view feature maps before and after fusion (and fusion or attention weights where a model exposes them), captured by a hook in the plugin during an evaluation run, saved compactly under a size cap, and drawn over the scene in the viewer in step with the timeline. It is engineering text, not user documentation. Citations are `path:line` at the base of the first part (`fb2198b`).

## 1. What exists

| Piece | Where | State |
| --- | --- | --- |
| An artefact list in the protocol | `coperceive/models/protocol.py:147` (`Result.artifacts`), `docs/spec/model-plugin.md:245` | decoded, never read by the parent |
| A work folder for artefacts | `docs/spec/model-plugin.md:288`; `coperceive/models/batch.py:832` | used only between dependent models |
| The cache copies the whole artefact folder per scene | `coperceive/models/batch.py:669`, `coperceive/models/cache.py:243` | would copy per-frame files again for every scene |
| The loaded OpenCOOD model | `plugins/opencood/coperceive_opencood_model/opencood_engine.py:565`, called at `:633` | a plain module object: forward hooks can be registered on it |
| Agent order of a frame | `plugins/opencood/coperceive_opencood_model/opencood_batch.py:186` | ego first, then by distance; not returned |
| The worker's result | `plugins/opencood/coperceive_opencood_model/worker.py:416` | boxes only |
| The plugin's frame mapping | `plugins/opencood/coperceive_opencood_model/opencood_convert.py:389` | a point of OpenCOOD's ego frame is `(x, -y, z)` in the schema body frame |
| Viewer: a layer builder and a textured plane | `web/src/viewer/predictionLayer.ts:192`, `web/src/viewer/frustumImages.ts:27` | patterns for the overlay |
| Viewer: per-sample fetch cache | `web/src/viewer/Viewer.tsx:234` | counts frames, not bytes |
| Desktop: files copied for a cluster run | `src-tauri/src/run_predictions.rs:35`, `:39` | a closed list of three scene files, 512 MiB for the run |
| Server routes for a run's frames | `coperceive/app/server.py:678` | none for features |

No model returns its features: every OpenCOOD `forward` read for this note returns only the detection head's outputs. No hook, feature file or feature route existed before this part.

## 2. Parts

| Part | Content |
| --- | --- |
| **a8a** | The format and its reader, the byte budget, the capture hooks in the OpenCOOD plugin, the option of `model run`, storage beside the boxes, `run.json`. |
| **a8b** | Server routes (an index and a per-frame binary route) checked by the store's reader; the option in the job script of both the CLI (`model run --slurm`) and the app (New evaluation), recorded in the job spec, with a parity case and its rerun entry; the viewer overlay driven by the timeline, which shows where maps exist and why they stop; and the setting that keeps the overlay off. |
| **a8b2** | How the desktop app fetches one scene's features for a cluster run on demand (per scene, outside the whole-run copy, through the existing SSH and confirm paths); then the setting is turned on by default and removed. Parked from a8b to keep a8b within one review's size. |
| **a8c** | Fusion or attention weights for the models that expose them (a new plane kind under a higher format version), and the write-up of the real run of one intermediate-fusion model through capture and overlay. |

The viewer side is behind a setting (Settings → Viewer → Feature maps (preview), `feature_maps` in the app's state file) that is off until a8b2 merges: without a8b2 the desktop app shows maps only for a run folder already on the computer. a8b2 turns it on and removes it. a8a adds no viewer code and its option is off by default, so it needs no flag.

## 3. Decisions of a8a

**The format** ([spec](../spec/feature-capture.md), `coperceive-features` version 1).

- One plane per agent before fusion and one fused plane per frame, each the mean over channels of the absolute activation (`mean_abs`), computed in the hook, so the raw tensor is never held past the forward pass or written. Options were the L2 norm, the maximum, or a few principal channels; the mean of absolute values is the easiest to state, to work by hand in a test and to compare between agents.
- `uint8` with one scale per plane. Sixteen bits would double every file for a heat map that is drawn with a colour ramp.
- Plain bytes plus a JSON index, not `.npy`: nothing to describe beyond rows and columns, readable in a browser at an offset, and no general array loader (so no pickle path) anywhere.
- The grid is written in the schema's right-handed body frame of the fusing agent, as a corner and two edge vectors, with that agent's pose as the plugin received it. The reflection of ADR 0012 is applied by the writer, once; the viewer never guesses a flip.
- Two files per frame, index last, each renamed into place: a frame is whole or absent.
- No JSON Schema file: the index has one reader, which checks every key by hand as the repository's other formats do.

**The cap.** A per-run byte budget, 256 MiB by default, `--capture-max-bytes` to change it. It is the run folder's: the store starts from the scenes earlier invocations on the same run id listed, so a second command that selects other scenes gets what is left, not a fresh budget. Enforced twice: the plugin stops before a frame that does not fit, and the parent refuses a frame that does not fit whatever the plugin does. Capture then ends for the run, the run continues, and `run.json` says `partial` with the reason. The grid is the model's own; a plane above the format's limits ends capture with the reason instead of being thinned. Options were a per-frame cap or silent subsampling of frames; one budget per run is what a user can reason about, and a stop at a frame boundary is never silent.

**The hook.** Forward hooks on the user's loaded model, registered when a `configure` asks, removed when capture ends, when a later `configure` does not ask, and when the run ends. A hook never raises and never returns a value, so the forward pass and the boxes are untouched. Modules are found by model class, from a list of classes whose `forward` was read (section 4), and then by the attributes that class has; a model of any other class, an early-fusion model, a checkpoint with `proj_first` false and a frame whose feature rows cannot be matched to the agents sent are reported as "capture not available" or end capture with the reason. Nothing is found by guessing attribute names: a class with the same attribute names as a known one is still refused.

**The switch and storage.**

- `coperceive model run --capture-features`, off by default. The request travels in an optional `configure.capture` key and the answers in optional `capture` keys of `configured` and `result`; without the option no message and no `run.json` key changes (pinned by tests). A plugin option was not used: it would enter the cache key and `provenance.options` of every run.
- Files live in `<run>/<scene_id>/features/`, not in a folder at the run's top level: readers walk a run folder's children as scenes, and a new reserved name there would change what a scene may be called.
- The child reports the two file names of a frame in `result.artifacts`. The parent derives the only two names it accepts from the frame's own time, reads them from the one folder it expects (no link, regular files, size-limited), checks them with the format's reader, and moves them. The child's copies are removed, so the result cache copies no feature file, and feature names are dropped from cached result lines.
- `run.json` lists each scene's index with size and SHA-256; the index lists every file with its SHA-256. Listing every file in `run.json` would add two entries per frame to a file many readers load.
- Status and reason are kept per scene, and the run's are derived from the entries (first reason first) plus the current invocation's own. Options were one status for the run that each invocation overwrites (a second command that skips everything would turn `partial` into `complete`) or one that only ever gets worse (a scene captured again in full would stay `partial`). A scene that completed after capture stopped is listed without features, so a re-run that skips it still says why. An entry is kept across invocations while its index is the recorded file, and dropped when its scene is written again.
- `features` is refused as a declared artefact name of a model that is run with the option: the parent clears that folder in the work directory.
- With the option the result cache is not read (features come only from a model that runs); it is still written.
- `--slurm` refuses the option: a job script that the CLI can write and the app cannot would break ADR 0018's rule that both write the same job. a8b adds it to both with a parity case. Inside a job the option works as it does locally.

## 3b. Decisions of a8b

**The routes** (`coperceive/app/feature_view.py`).

- An index route per run and scene, and a per-frame route that returns the planes file as bytes. The index lists every stored frame with its planes (kind, agent, rows, columns, scale, offset) and the four corners of its rectangle in the world, computed on the server from the grid and the pose (`p_world = world_from_body · p_body` at the bottom of the grid's height range). Options were the frame indexes as they are (the viewer would then do the pose arithmetic and parse the grid) or a third route per frame for its index; one index with world corners keeps the geometry in Python, where it is tested against the grid and pose each stored frame index records, and costs one request per sample shown.
- Every file is read with the store's own reader (`read_regular`, `parse_scene_index`, `parse_frame_index`, `read_planes`) and checked against what wrote it: the scene index against the SHA-256 `run.json` lists, each frame index against the scene index, the planes against the frame index. `run.json` itself, which decides which hashes are trusted, is read with `read_regular` too (at most 64 MiB) and parsed with the predictions format's own parser, not through the other routes' reader, which follows links. The predictions root is resolved once (the user configured it) and nothing below it may be a link: a run folder that is a link is 403, a scene or features folder or a file (`run.json` included) reached through a link is 409, as is any file that no longer matches. No error names a path: a missing `run.json` is 404 with the run id only, and the others give the reader's own words or an exception's type name. A frame is bounded by the format's limits.
- `stop` says why maps stop in a word the viewer can act on: `budget` (the reason starts with the store's "byte budget reached"), `stopped`, `unavailable`, `not_captured` (the run has no `feature_capture` block: it was made without the option) and `not_in_capture` (the run has the block but no entry for the scene: the scene did not complete, or was skipped as already done or not selected while the run captured). The two last differ because a user who ran the same run id again with the option but without `--force` would otherwise be told to do what they just did; both sentences say to run the scene again with `--capture-features` and `--force`. The viewer writes the sentence.

**The job option.** `model run --slurm` writes `--capture-features` and `--capture-max-bytes` on the job's run line, after the other options (the fault spec and its repair among them) and before `--plugin-python`; the planner checks them as `model run` does (a shared `check_capture`), so a bad budget is refused before the job is written. The job copies the run folder home whole, so the `features` folders come with it; nothing new is staged. The planner's check of a run id that has finished scenes (`check_job_run`) does not compare capture, as `model run` does not: the boxes are the same. A CLI job into a folder with maps replaces its `run.json`, so maps of scenes the job did not run are no longer listed; that is said in the format's rules rather than refused, as the job's other records of a folder behave the same way. The job spec records the capture as an optional `flags.capture` object (`{"max_bytes": <bytes or null>}`), absent without the option, so earlier job specs keep their bytes and ids and `repro rerun` writes the same line. The app's plan request and saved plan carry `capture_features` and `capture_max_bytes`; the app checks the budget as the CLI does (only with capture, above 0) and refuses capture for a custom pipeline. The CLI planner's third refusal, a model that declares an artefact named `features`, is not made by the app: the app's model list does not carry a model's declared artefacts, no shipped manifest declares that name, and `model run` refuses it on the node before any scene runs. The app writes them on the run line in the same place, and checks a saved plan's words again before it submits. New evaluation's **Save feature maps** takes the budget in MiB and sends bytes. Parity case `capture_features` (the OpenCOOD case with a 64 MiB budget) and its rerun entry hold the two scripts to the same run line.

**With registered code or config overrides.** Both are options of the run (`code_dir` and its companions, `config_overrides`), so they stand before the capture on the job's run line, and `--plugin-python` or `--no-recorded-python` stands after it, on both sides. A rerun from a capsule repeats the options and the capture, and a re-run of a saved plan renders the plan that records them. The plugin imports the registered package, builds the model from the overridden config (an override cannot name another model class), and then looks for its feature modules by class name; the grid and `proj_first` are read from the overridden config. `model run` cannot know the class before the model is loaded, so neither it nor the app refuses the pair: a class the plugin does not know ends as "capture not available" with the reason, and the boxes are the same. Options were a refusal of capture for every registered codebase, which would take the maps from code derived from OpenCOOD that kept its classes, or a check of the class at planning time, which would import that code on the login node. The note under **Save feature maps** says it when registered code is chosen. A registered class that kept a known name but changed its forward pass is not told apart; the guide says so.

**The overlay.**

- One plane at a time, the fused one by default, as a textured quad on the frame's rectangle, below the boxes and points, without writing depth. Row 0 is the texture's first row and column 0 its first column, so a cell lands where the grid says. A 0 byte is transparent. The ramp's lightness grows with the value at every step (a test holds it), so the map reads without colour; the legend states the range in numbers.
- The quad follows the timeline as the disagreement marks do: it is shown only over the sample whose boxes are on screen. The timeline gets a band along the bottom of the track for the samples with a map and an open diamond at the first sample after they stop, with the reason in its tooltip and in the block's note. Shape and place tell these apart from the other marks.
- The last frames read are kept, bounded at 32 MiB, oldest first.
- A live ROS 2 session has no Feature maps block and nothing is asked for it. Its detected boxes are drawn as predictions, but they come from messages; maps are files in the folder of a run that `model run` made, and the session has no such folder. A recording of the session does have a run folder, but its boxes are the detector's, so the block says that such a run has no maps and that a model has to be run on the scene.
- The setting is read by the viewer and written only by the main window (the viewer window's state patch refuses the key), as the job notification setting. The browser viewer (the sidecar opened without the desktop app) has no settings to read, so it offers no Feature maps block until a8b2 removes the setting.

## 3c. Decisions of a8c

**What a weight plane says** (`plugins/opencood/coperceive_opencood_model/opencood_weights.py`; the definitions are in the [spec](../spec/feature-capture.md#fusion-weights)).

- The question is "how much of the fused value at a cell comes from this agent". Only attentive fusion answers it exactly: its fused value is a weighted sum of the agents' values at the cell. CoBEVT and F-Cooper answer a nearby question. Options were to show weights for attentive fusion only, to give all three one name, or to name each for what it is. The last was taken: the index carries the measure, and the legend's sentence follows it.
- **Attentive fusion.** The softmax is a function call inside the attention module, so no module outputs the weights. Options were to patch the function (refused: it would change the user's library while it runs), or to work the weights out from the module's inputs, which a forward hook receives, and its scale. Only the kept row is computed, so the cost is one row of the attention, not the whole matrix. Each frame checks itself: the weighted sum of the values must give the module's own output, or the frame says the weights are not available. A changed attention in registered code is therefore refused, not drawn wrongly.
- **CoBEVT.** The softmax is a module of its own, so its output is read as it is. A token is a cell in one agent slot, and the reduction is: mean over heads, sum over the window's cells per agent slot, mean over the slots of the cell. The last block is used because it is the closest to the fused map, and its window attention because the weights stay near the cell. Attention rollout over all blocks was rejected: it treats the feed-forward layers as if they were not there and gives a number nobody could check by hand. Empty agent slots have weight 0 by the model's own mask; without the mask they take attention, the shares of the real agents do not add up to 1, and the weights are reported as not available.
- **F-Cooper.** A maximum has no weights. The share of the channels an agent wins is well defined and adds up to 1, so it is offered under its own name. Ties are split equally: a cell that is empty for all agents gives equal shares, which is honest, since the fused 0 comes from no one in particular.
- A share is not the agent's use to the detector. The block says so under every legend and links to the agent-contribution guide. That sentence is one for all three measures, so it says only what holds for all: a share describes one step inside the model. "Where the fusion takes its values from" would be wrong for CoBEVT, where the features also reach the fused value around this attention.

**The format.** Version 2 of the frame index: the same top-level keys, `model.weights`, and `weight` planes after the fused one. The range is fixed (byte 255 is a share of 1), so maps compare between agents and frames. A new top-level key was not used: an old reader checks the keys before the version and would have complained about a key instead of saying it is too old. The scene index and the block in `run.json` did not change and keep version 1. The request carries the highest version the parent reads, so either side can be older.

**No option.** The weights are stored whenever the model has them. They need less than twice the bytes of the maps alone (`2A + 1` planes instead of `A + 1`), the budget counts them, and an option would need a flag in the CLI, the app, the job spec and the rerun path for a saving that `--capture-max-bytes` already bounds.

**Failures.** Weights never end capture. A model or frame without them stores its other planes and the reason, the command prints one line, and the viewer shows it. The line is `fusion weights not available: …` only when no frame kept by this invocation has weights; otherwise it counts, `fusion weights missing for 1 of 144 frames; …`, with the reason at the first of them. The block's `status` stays about the maps.

**The viewer.** The weights are more entries of the same **Map** list, after the maps before fusion, on the same quad, with a ramp whose ends read 0 and 1. Maps saved without weights say so and how to get them. A choice that no sample of the run on screen has, such as a share after a change to a run without shares, falls back to the fused map, so the list always names what is drawn. New code is in `web/src/viewer/fusionWeights.ts`.

**The real run.** Attentive fusion (`pointpillar-attentive-lidar-opv2v`) and CoBEVT (`cobevt-lidar-v2xset`), with their real checkpoints, ran on two V2XSet test scenes with capture and without it, and on the first of them with the ego alone. A separate check then read the files of the run. For both models:

- every frame has the shares of all its agents, each share is within 0 and 1, and every cell adds up to 1 within the rounding of the stored steps;
- with the ego alone every cell is 1;
- the predicted boxes are byte for byte those of the run without capture;
- the viewer offers one share per agent and draws it with its legend.

The two maps look very different. Attentive fusion's shares range over the whole scale and follow the scene. CoBEVT's attention is nearly even: within one frame a share moves by only a few hundredths from cell to cell, so on the fixed scale from 0 to 1 its map looks almost flat. That is what the model does, not a fault of the capture, and the scale stays fixed so that two samples and two agents can be compared. The numbers are in the description of the pull request.

## 4. Names read from the installation at the pinned commit

Read from the user's OpenCOOD installation at the commit the zoo design note pins (`31ba160`); nothing was copied.

| Family (manifest methods) | Names relied on |
| --- | --- |
| Fusion module after the backbone (`point_pillar_cobevt`, `point_pillar_fcooper`) | classes `PointPillarCoBEVT`, `PointPillarFCooper`; attributes `backbone` (returns a mapping with `spatial_features_2d`), `shrink_conv` and `naive_compressor` (present only when the config asks for them, applied in that order), `fusion_net` |
| Fusion inside the backbone (`point_pillar_intermediate`) | class `PointPillarIntermediate`; `backbone.blocks`, `backbone.compression_modules` (only with compression), `backbone.fuse_modules`; the first scale is captured |
| Fusion weights, attentive | `backbone.fuse_modules[0]` of class `AttFusion`; its `att` of class `ScaledDotProductAttention` with `sqrt_dim`, called with query, key and value of shape (cells, agents, channels), the ego first |
| Fusion weights, CoBEVT | `fusion_net` of class `SwapFusionEncoder`; its `layers` of class `SwapFusionBlockMask` (`SwapFusionBlock` without the mask); `window_attention.fn` of class `Attention` with `window_size` (agent slots, rows, columns) and the module `attend`, whose output is the softmax |
| Fusion weights, F-Cooper | `fusion_net` of class `SpatialFusion`, called with the agents' features first |
| Early fusion (`point_pillar`) | none: no per-agent features exist; reported as not available |
| All | `EarlyFusionDataset` (a value of the config key `fusion.core_method`, already read by the plugin's engine); config keys `preprocess.cav_lidar_range` (six numbers, x y z minimum then maximum) and `fusion.args.proj_first` (absent means true); the scatter step lays rows along y and columns along x; one feature row per agent in the order of the frame's agents |

The order of a frame's agents is taken from the order in which the plugin's own frame builder reads their sweeps (ego first, then by distance); the builder is not changed. Two agents that share one sweep file cannot be told apart that way, and capture then ends with that reason.

**Measured** in the real run for the CoBEVT V2XSet entry, F-Cooper and attentive fusion: their tensor shapes and so their byte counts (other models' remain unmeasured). **Unverified**: that the attentive-fusion family's first scale is the useful one to show; time added per frame by the hooks; behaviour on a model with more agents in range than its own limit.

**Verified:** the row and column directions are as read. The real CoBEVT, F-Cooper and attentive-fusion models, with their real checkpoints and through the plugin's own worker, ran on two synthetic frames that differ only by dense blocks of points at known positions of the ego's body frame, some in the ego's sweep and one in the second agent's sweep (given in that agent's own frame). For each model, each agent's plane and the fused plane changed at the cells the recorded grid gives for those positions, at least three and a half times more than at the same cells with the rows, the columns or both flipped; an agent's plane did not change at the other agent's block; and every cell was square, so the rows run along y and the columns along x. A first check that compared the fused map's size at the model's own predicted boxes was dropped: the detection head scores a cell by a linear map of its channels, not by their mean absolute value, so that size is no test of orientation.

## 5. Risks

- **Size.** Shapes are measured only for the three models of the real run (per frame, all planes together: 26,374 to 34,934 bytes for CoBEVT, about 107,000 to 142,000 bytes for F-Cooper and attentive fusion); the budget bounds a run whatever they are.
- **A partial scene is not obvious in a viewer.** a8b shows where maps exist on the timeline (a band) and where and why they stop (a diamond, its tooltip and the block's note).
- **Cluster runs in the desktop app.** Until a8b2, the app's copy of a cluster run brings `run.json` but not the `features` folders. The index route then answers 404 with that reason and what to do (copy the run folder with them), and the setting stays off by default.
- **A share read as a proof.** A reader may take a large share for a useful agent. The legend, the viewer page and the format page say it is not, and link to the measurement that is.
- **Two writers of one format.** The plugin writes (Python 3.7, numpy only) and the parent reads; the round-trip test runs the real writer against the real reader.
- **Same-user child.** The child runs as the user: it can read and write what the user can. The parent writes only inside `<run>/<scene>/features/`, only under the two names it derives, and only bytes that pass the size limits and the index's hash; the content of a planes file is the child's. The parent's checks constrain where and how much it writes and keep it from waiting on or crashing over a child's files; they are not a sandbox.
- **One stop ends capture for the invocation.** A frame that cannot be labelled or stored ends capture for the remaining frames and scenes instead of being skipped; this keeps "partial" to one boundary per invocation. If real scenes show isolated unmatched frames, a later part skips them and counts them.
- **Tests without torch.** The hook logic is tested on a stand-in with the hook interface so it runs everywhere; three tests use torch itself and run in the CI `test` jobs, which install it.
