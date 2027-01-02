# Feature capture, formats 1 and 2

`coperceive model run --capture-features` asks a model plugin to save, for every frame the model runs, a small picture of what the network computed: one bird's-eye-view map per agent before fusion, one map of the fused features and, for models whose fusion has one, each agent's share in the fusion. This page is the contract for those files: the reduction, the quantisation, the grid, the two files of a frame, the scene index, the entry in `run.json`, and the byte budget. The protocol keys that carry the request are in the [model-plugin spec](model-plugin.md#protocol). The OpenCOOD plugin is the first writer ([its page](../models/opencood.md#capture-feature-maps)).

No raw feature tensor is written: the reduction below runs inside the plugin, on the tensor a forward hook receives, and only its result is kept. Nothing is captured unless the option is given, and the run's boxes are the same with and without it.

## Layout

```text
<predictions root>/<run_id>/<scene_id>/
  boxes.parquet
  features/
    index.json                    the scene index, written by the parent when the scene is complete
    <time_us>.features.json       one frame's index
    <time_us>.features.bin        that frame's planes
```

`features` is a fixed folder name inside a scene's folder of a run ([predictions spec](predictions.md#layout)). A frame exists when its `.features.json` exists: the planes file is written first and the index last, each under a temporary name ending in `.part` and then renamed, so a frame is on disk whole or not at all. A reader ignores a `.features.bin` without its index and any `.part` name. A frame the model did not run (the fusing agent has no data at that time) has no files.

## A plane

A plane is one 2-D map, `rows × cols` cells, one byte per cell.

- **Reduction, `mean_abs`.** For a feature tensor `f` with `C` channels, the value of the cell at row `r`, column `c` is `m[r][c] = (1 / C) · Σ_k |f[k][r][c]|`, computed in 32-bit floats. Its unit is the network's own activation unit: it has no physical unit, and values are comparable only between planes of the same model and layer.
- **Quantisation, `uint8`.** `scale = max(m) / 255` over the plane's finite values, and the stored byte is `q = round(m / scale)`, rounding halves to even, limited to 0 to 255. A reader recovers `m ≈ scale · q`; the error is at most `scale / 2`. A value that is not finite is stored as 0 and counted in `non_finite`. A plane with no positive value is all zeros with `scale` 0.
- **Scales are per plane.** Compare two planes by `scale · q`, never by `q`.

## Fusion weights

Format version 2 adds one more kind of plane, `weight`: for each agent, at each cell of the fused map, its share in the fusion. A share is a number from 0 to 1, and the agents' shares at a cell add up to 1; for a frame with one agent, every cell is 1. The stored byte is `q = round(255 · share)`, halves to even, so `scale` is always 1/255, whatever the plane holds, and planes of different agents and frames compare byte for byte. Rounding moves each share by at most 1/510, so the stored shares of `A` agents add up to 1 within `A / 510`, plus the 0.001 a writer allows before rounding (**Not available**, below).

What the share is a share of depends on how the model fuses. The index names one of three measures in `model.weights.measure`, and the module it was read from in `model.weights.layer`. For `A` agents, the agent `j`, and the cell `(r, c)`:

| Measure | Models | Definition |
| --- | --- | --- |
| `fused_share` | PointPillar attentive fusion, first scale (the one whose fused map is stored) | The fusion is scaled dot-product attention among the agents' feature vectors `x_1 … x_A` at one cell, and the row kept as the fused value is that of the agent the model fuses into, `x_1`. The share is that row's weight, `w_j = exp(x_1 · x_j / s) / Σ_k exp(x_1 · x_k / s)`, with `s` the module's own scale. The fused value at the cell is exactly `Σ_j w_j · x_j`. There is one head and no window. The model fuses again at its coarser scales with weights of their own, which are not stored. |
| `attention_share` | CoBEVT with its agent mask on | The last fusion block's **window** attention, whose tokens are the cells of one window in every agent slot. The softmax gives a weight from each token to each token. The share is the weights averaged over the heads, added up over all cells of the window for the agent `j`, and averaged over the agent slots of the cell `(r, c)`, because the model averages those slots into the fused map. It is a share of attention, not of the fused value: the residual connections, the feed-forward layers, the grid attention after it and the earlier blocks also shape that value and are not counted. |
| `channel_share` | F-Cooper | The fusion keeps the largest value per channel and has no weights. The share is the part of the channels whose fused value is the agent's own; a channel in which `n` agents hold the largest value counts `1 / n` for each. A channel that is 0 for every agent is such a tie. |

The window attention is used rather than the grid attention of the same block because its weights stay within the window around the cell, so the share belongs to the place it is drawn at; the grid attention's weights go to cells spread over the whole map.

**A share is not a proof that the agent helped.** `fused_share` and `channel_share` say which agents the fused value at a cell comes from; `attention_share` says only where one attention layer looks, not where the fused value comes from. An agent can have a large share where it adds nothing to the boxes, and an agent without data at a cell can still have a share there: attentive fusion has no mask, so an agent whose features are all 0 gets the weight `exp(0)` like any other score. What an agent adds is measured by leaving it out ([agent contribution](../guides/agent-contribution.md)).

**Not available.** When the plugin does not know the model's fusion, or a frame's weights do not pass its checks (every share 0 or more, adding up to 1 within 0.001 before rounding; for `fused_share`, the weighted sum must also give the module's own output), the frame has no `weight` plane and `model.weights.reason` says why. Its other planes are stored as before, and capture goes on.

## The planes file

`<time_us>.features.bin` is the frame's planes one after another in the order the index lists them, each row by row (row 0 first, column 0 first), with no header and no padding. Its length is the sum of `rows · cols` over the planes.

It is plain bytes and not `.npy` because a plane has nothing to describe that the index does not already say, a browser can view a plane as a byte array at an offset without a parser, and no reader ever needs a general array loader (and so never one that can unpickle objects). Nothing in the format is pickled.

## The frame index

`<time_us>.features.json` is one JSON object with exactly these keys; a reader refuses any other key, type or value (`coperceive.models.capture.parse_frame_index`).

| Key | Type | Meaning |
| --- | --- | --- |
| `format`, `format_version` | str, int | `coperceive-features`, `1` or `2` (§Versions). |
| `scene_id`, `time_us` | str, int | The scene and the sample time of the frame. |
| `reduction`, `dtype` | str | `mean_abs`, `uint8`: the only values. `mean_abs` is the reduction of the `agent` and `fused` planes. |
| `planes_file` | str | `<time_us>.features.bin`: the file beside this one, never a path. |
| `planes_bytes`, `planes_sha256` | int, str | The planes file's length and SHA-256 (64 lowercase hexadecimal characters). |
| `model` | object | `class`, `agent_layer`, `fused_layer`: the model class and the two modules whose outputs were reduced, as the plugin names them. For people; nothing is placed by them. In version 2 also `weights`, exactly `{measure, layer, reason}`: the measure and its module with `reason` `null`, or `measure` and `layer` `null` with the `reason` the frame has no weights. |
| `grid` | object | Where the planes lie (§The grid). |
| `planes` | list | One object per agent, each agent once, then the fused plane. In version 2, when `model.weights.measure` is not `null`, one `weight` plane per agent follows, in the same agent order and with the fused plane's rows and columns. |

Each plane: `kind` (`agent`, `fused` or, in version 2, `weight`), `agent_id` (the scene's agent id, `null` for the fused plane), `rows`, `cols`, `scale` (a finite number, 0 or more) and `non_finite` (how many cells were not finite). A `weight` plane has `scale` 1/255 and `non_finite` 0.

## The grid

All planes of a frame cover the same rectangle. It is given in the **body frame** of the agent `grid.agent_id` at `time_us`, in the schema's own axes ([format](format.md): x forward, y left, z up, right-handed, metres), so a reader never mirrors anything. For a left-handed source such as OpenCOOD's the writer has already applied the reflection of [ADR 0012](../adr/0012-left-handed-sources.md).

| Key | Meaning |
| --- | --- |
| `frame` | `body`: the only value. |
| `agent_id` | The agent whose body frame the rectangle is in (the agent the model fuses into). |
| `world_from_body` | That agent's pose as the plugin received it for this frame, `{qw, qx, qy, qz, tx, ty, tz}` as in the protocol. It is the pose the frame's boxes were placed with, so `p_world = world_from_body · p_body` puts the planes where the boxes are. |
| `corner_xy_m` | `[x, y]` of the outer corner of the cell at row 0, column 0. |
| `col_edge_xy_m` | `[x, y]` of the vector from that corner along increasing column, across the whole width. |
| `row_edge_xy_m` | `[x, y]` of the vector from that corner along increasing row, across the whole height. |
| `z_range_m` | `[z_min, z_max]` of the points the grid was built from. A plane has no height: where to draw it is the viewer's choice. |

A plane with `R` rows and `C` columns has cells of `|col_edge| / C` by `|row_edge| / R` metres, and the centre of its cell `(r, c)` is `corner + ((c + 0.5) / C) · col_edge + ((r + 0.5) / R) · row_edge`. Planes of one frame may differ in `R` and `C`; the rectangle is the same.

**Worked example.** A model whose source frame is left-handed covers x from -8 to 8 m and y from -3 to 3 m there, with planes of 3 rows and 4 columns whose row index grows with the source y. The writer mirrors y once, so the index says `corner_xy_m` `[-8, 3]`, `col_edge_xy_m` `[16, 0]` and `row_edge_xy_m` `[0, -6]`. A cell is 16 / 4 = 4 m along x by 6 / 3 = 2 m along y. The centre of cell `(0, 0)` is `(-8 + 0.5 / 4 · 16, 3 - 0.5 / 3 · 6)` = `(-6, 2)`, and that of the last cell `(2, 3)` is `(6, -2)`. Row 0 is the row at the largest body y: the fusing agent's left side.

A reader refuses a grid it could not draw: a `world_from_body` whose quaternion is not of unit length within 1e-6 (the tolerance of the box checks), edge vectors whose cross product is 0 (a zero-length edge, or two parallel ones), a `z_range_m` whose first number is above its second, and a `grid.agent_id` that is not the agent of one of the frame's planes.

## The scene index and `run.json`

`features/index.json` (`coperceive-feature-index`, `format_version` 1) is written by the parent when the scene is complete: `scene_id` and `frames`, in time order, each `{time_us, index, index_sha256, planes, planes_sha256, bytes}` where `index` and `planes` are the two file names and `bytes` is the sum of their sizes.

`run.json` `provenance.feature_capture` describes the whole run folder, not one invocation of the command. It is present when the invocation that wrote `run.json` asked for capture, or when the run folder still holds a scene listed by an earlier one:

| Key | Meaning |
| --- | --- |
| `format`, `format_version` | `coperceive-features`, `1`: the version of this block, not of the frames, whose own indexes say theirs. |
| `scenes` | One entry per scene that completed while capture was asked for, in the order they were stored; the keys of an entry are under this table. A scene that failed, or that was written without the option, has no entry and no `features` folder. |
| `status` | `complete`: capture did not stop in any listed scene, nor in this invocation. `partial`: it stopped somewhere, so at least one listed scene has not all of its frames, or a scene of this invocation failed after capture had stopped. `unavailable`: no scene has features because the plugin or model cannot be captured. The run's own `status` is separate and is never changed by capture. |
| `reason` | `null` when `complete`; else the first reason in the order of `scenes`, then this invocation's own. It starts with `byte budget reached` when the budget stopped capture. |
| `max_bytes`, `bytes`, `frames` | The budget of the invocation that last asked for capture, and the bytes and frames stored over all listed scenes. |

A scene's entry: `index` (the scene index, relative to the run folder), `index_bytes`, `index_sha256`, `frames`, `bytes`, `status` and `reason`. Its `status` is `complete` when capture ran through the whole scene, and otherwise `partial` or `unavailable` with the `reason` capture stopped; a scene without a stored frame (it completed after capture had stopped, or capture stopped before its first frame) is listed with `frames` 0, `bytes` 0 and `index` and `index_sha256` `null`, so `run.json` says for every such scene why it has no maps. Within a `complete` scene, a frame the model did not run still has no files.

So `run.json` lists each scene's index with its size and hash, and the index lists every file with its hash. Rules across invocations on one run id:

- A scene that is run again loses its features and its entry first (they belonged to the earlier boxes), with or without the option. Nothing is removed through a link: a `features` folder that is a link loses only the link, and a scene folder that is itself a link is left as it is, with everything it leads to. Capture never stores into a scene folder that is a link; it stops with the reason instead.
- Every other listed scene keeps its entry, whether or not the invocation selects it and whether or not it asks for capture, as long as the scene's folder is there and its index is still the recorded file (same SHA-256). An entry that no longer matches is dropped from the listing; the files are not touched.
- The kept entries count against the budget, and their `status` and `reason` stay: running the same command again on a `partial` run writes the same block.
- Capture is not one of the settings a run id is held to ([model-plugin spec](model-plugin.md#cli)), because the boxes are the same with and without it. A finished scene is skipped as it is, with or without maps; `--force` runs it again.
- A job written with `model run --slurm` copies the run folder into its scratch folder first and follows the rules above. With `--force` it runs in an empty scratch folder and sees no earlier scene. Its budget is its own, and its `run.json` replaces the one in the run folder, so the maps of earlier scenes are no longer listed there. Their files stay on disk, because the job's copy home removes nothing. The desktop app's job writes in the run folder itself and follows the rules above.

Capture stops for the rest of an invocation at the first thing it cannot store: the budget, a frame whose files are refused, or a frame the plugin cannot describe (for example a model that kept fewer agents than were sent, so its feature rows cannot be matched to agents). Later frames and scenes of that invocation have boxes and no maps.

## Versions

- **1** has the `agent` and `fused` planes. **2** adds `model.weights` and the `weight` planes; everything else is the same. The scene index and the block in `run.json` are the same for both and keep their version 1.
- A reader of version 2 reads every version 1 file. Such a frame has no word on fusion weights.
- A reader of version 1 refuses a version 2 frame by its version: `the frame index is not coperceive-features version 1`. The top-level keys are the same in both, so it gets as far as the version. An older coperceive cannot show the maps of such a run; its boxes are not affected.
- The parent says the highest version it reads in its request (`configure.capture.features.format_version`), and the plugin writes version 2 only when asked for 2 or more. So an older coperceive with a newer plugin still gets version 1, and a newer coperceive with an older plugin gets version 1 and reads it.

## Byte budget and sizes

- **Budget.** A run folder stores at most `--capture-max-bytes` bytes of frame files, 268,435,456 (256 MiB) by default. The two files of every stored frame count, those of scenes stored by earlier invocations on the same run id included; the scene indexes do not. A frame is taken whole or not at all: when the next frame does not fit, capture stops for the rest of the run, the run goes on, and `status` is `partial`. The plugin stops writing, and the parent refuses a frame that does not fit whatever the plugin does. A later invocation whose budget is below what the run folder already stores adds nothing and removes nothing. To capture what did not fit, give a larger budget and run those scenes again with `--force`: a scene that already has its boxes is skipped otherwise.
- **Size of a frame.** `A · R · C + R_f · C_f + index_bytes` bytes, for `A` agents in the frame, per-agent planes of `R × C` cells and a fused plane of `R_f × C_f`. The grid is the model's own (nothing is resampled), so the worst case for a model is `A_max · R · C + R_f · C_f + 65,536` with `A_max` the most agents it fuses. As an illustration of the arithmetic, not a measured shape: 5 agents on a 100 × 352 grid with a fused map of the same size would be 6 × 35,200 = 211,200 bytes of planes per frame.
- **Fusion weights** add `A · R_f · C_f` bytes, and count against the budget like every other plane. With planes of one size a frame grows from `A + 1` to `2A + 1` planes, less than twice as many: by the same arithmetic, two agents on 100 × 352 cells go from 105,600 to 176,000 bytes. They are stored whenever the model has them, without an option of their own; the budget bounds the run as before, and is reached after fewer frames.
- **Limits a reader enforces.** `rows` and `cols` at most 4,096, a plane at most 1,048,576 cells, at most 65 planes in version 1 and 129 in version 2, an index of at most 65,536 bytes, text values of at most 300 characters.

## What the format does not hold

Single channels, single attention heads, more than one layer per kind, and resampled grids. A later version adds them as new plane kinds or keys under a higher `format_version`; a reader refuses a version it does not know.
