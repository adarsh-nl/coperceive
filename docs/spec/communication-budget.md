# Communication budget, version 1

`coperceive eval budget RUN RUN ... --out DIR` writes these files into `DIR`. The steps are in the guide [Communication budget](../guides/communication-budget.md).

| File | Content |
| --- | --- |
| `communication-budget.json` | The document described here ([schema](communication-budget.schema.json)). The other files are made from it. |
| `communication-budget.csv` | One row per run, unrounded values, an empty cell for a value that is not known. |
| `communication-budget.md`, `.tex` | The table for a note or a paper, with the caption and, in Markdown, the notes. The LaTeX table needs `booktabs` and `graphicx`; it has the remarks as notes under the table, each once with the numbers of its runs, and fits a wide float (`table*`) best. |
| `communication-budget.pdf`, `.svg`, `.png` | The plot of accuracy against mean bytes per frame. Not written, and an earlier one is removed, when matplotlib is missing or no run has both numbers. |

The JSON, CSV, Markdown and LaTeX files hold no path, no time and no version of Coperceive; the `model` text of a run may name its plugin's version. The PDF and SVG files name the matplotlib version that drew them, and the SVG file has a fixed date: 1970-01-01, or the one in the environment variable `SOURCE_DATE_EPOCH`. The same runs give the same bytes, in whatever order they are named; the plot files also need the same matplotlib version and the same `SOURCE_DATE_EPOCH`, if it is set.

**The number of a run** in the CSV, Markdown and LaTeX tables and in the plot is its place, from 1, by `bytes_per_frame.mean`, then by run id; runs without a size come last. The JSON document lists `runs` by id and does not store the number: a reader that shows it sorts in this way.

**CSV columns**, in this order: `number`, `run`, `model`, `payload`, `payload_from`, `bits`, one `mAP@<threshold>` per threshold, `bytes_per_frame_mean`, `bytes_per_frame_median`, `bytes_per_frame_maximum`, `total_bytes`, `frames`, `frames_without_sender`, `not_measured`, `faulted`, `input_noise`, `scored_output`, `checkpoint_md5`, `evaluation_preset` (`none` without one, a comma between several), `protocol`, `same_config`. The file is UTF-8 with a header row and `\n` line ends; `faulted` and `same_config` are `true` or `false`. Text is changed for spreadsheets: a cell that begins with `=`, `+`, `-` or `@` gets an apostrophe before it, and a character that does not print becomes U+FFFD. A run id read from the CSV can therefore differ from the real one; read the JSON document for ids.

## Bytes per frame

A **scored frame** is one scene, one receiving agent and one sample that `metrics.json` lists for the scored output. Its bytes are what the other agents sent that receiver. The receiver's own data is not counted, as in [transmitted features](transmitted-features.md). A frame in which no other agent sent anything counts as 0, and `frames_without_sender` says how many there are. `mean`, `median` and `maximum` are over every scored frame.

| `payload.kind` | For | Read from | Scored output |
| --- | --- | --- | --- |
| `features` | intermediate fusion | The run's `transmitted.json` files. Each must have the hash that `provenance.transmitted_features` in `run.json` lists, and say the same width, frames and total as its entry. | `fused` |
| `boxes` | late fusion | The run's `single` boxes, packed as 46 bytes each ([What agents send](../viewer.md#what-agents-send)). | `fused` |
| `raw_points` | early fusion | The sizes in the scene's `point_index.parquet`: 16 bytes a point. | `fused` |
| `none` | a single agent | Nothing is sent: 0 in every frame. | `single`, or `fused` when the run has no `single` output |

For boxes and raw points the senders are every other agent of the scene with a pose at the frame, limited to the run's recorded `provenance.agents` when it lists any. `run.json` does not say which of them a model left out, for their type or their distance for example, so the size can be larger than what the model used. A note says this for every such run.

**Who says what was sent.** `payload.from` is `run.json` when the run has `provenance.transmitted_features` (features) or its `provenance.agents` is one agent (none). Otherwise it is `option`: the `--payload RUN=KIND` of the command. A run that records neither and has no option is refused, and so is an option that contradicts the record. No name is ever read for it.

**The scene must be the one that was scored.** The samples come from the evaluation and the senders of boxes and raw points from the scene, so the two must belong together. Every pose of a receiver must be one of its samples, every scored box and every sender of features must belong to an agent with a pose at that time, and every ground-truth box must be where it was scored. Otherwise the scene was prepared again and the run is refused. The evaluations also record the scene ([the recorded scene](predictions.md#the-recorded-scene)). When two runs differ there, or only one records it, the report is made and holds the warning of `eval compare`. The report does not compare that record with the scene as it is now, so some changes after all runs were scored are not seen: a ground-truth box added after the others, poses that another agent gained, poses it lost at a frame where no box, ground truth or transmitted size of the named runs mentions it, and a sweep with another number of points when the ground truth stays the same. Evaluate again after you prepare a scene again.

**Not measured.** When one scored frame has no size, the run has none: `bytes_per_frame` is null and `not_measured` is the reason. The accuracy stays. This is the case for features of a run without transmitted sizes, a scored frame its sizes do not cover, an agent without `single` boxes, a frame in which no agent has a `single` box (nothing says that it was processed), a missing sweep, and the boxes or raw points of a run with a fault spec.

## Document

| Key | Meaning |
| --- | --- |
| `format`, `format_version` | `coperceive-communication-budget`, `1`. A reader refuses another version. |
| `evaluation` | `protocol` as in [compare.schema.json](compare.schema.json), `thresholds`, `plot_threshold` (the one the plot shows), and `same_config`: false when the configs differ in another key, which `notes` then names. |
| `frames`, `scenes` | The number of scored frames, and per scene its id, receivers and frames. They are the same for every run. |
| `runs` | One object per run, in the order of their ids: below. |
| `lines` | Lists of run ids that may be joined, each in order of width. Runs in no line must not be joined. |
| `notes`, `warnings` | Sentences to show with the numbers; `warnings` are those of `eval compare`, for another evaluation preset and for a scene that was prepared again between the runs. |
| `caption` | The caption of the table. It names the protocol, a difference in config, preset or preparation of a scene, runs with a fault spec or with input noise, and runs without a point. |

| Key of a run | Meaning |
| --- | --- |
| `run_id`, `model`, `checkpoint_md5` | From `run.json`; the hash is null when no checkpoint is recorded. |
| `faulted` | The run has a fault spec. |
| `input_noise` | The noise the plugin itself added to its inputs, as `provenance.eval_noise` in `run.json` names it. Null when that is `none` or not recorded, and for a run with a fault spec. |
| `scored_output`, `map`, `ground_truth` | The output, its pooled mAP per threshold (the value of `eval report`, null without ground truth), and the ground-truth boxes that count. The keys of `map` are the values of `evaluation.thresholds`, in the same order, as text with at least one decimal: `"0.5"`, `"2.0"`. |
| `payload` | `kind`, `from`, `bits` (per value, for measured features), `layers`, and `senders`: the agents that sent in at least one scored frame. |
| `bytes_per_frame` | `mean`, `median`, `maximum`, `total`, `frames_without_sender`; null when not measured. |
| `not_measured` | The reason, or null. |
| `presets` | The evaluation presets its scenes record; null in the list stands for none. |

To find the accuracy the plot shows, take the key of `map` whose number equals `plot_threshold`. Do not make the key from the number: JavaScript writes `2.0` as `"2"`, which is not a key.

## Lines

Two runs are in one line only when both have measured features, their checkpoints have the same MD5, their widths differ, they were scored with the same config and preset, and these records of `run.json` `provenance` are equal: `plugin`, `plugin_version`, `model`, `manifest_sha256`, `loaded_model`, `code_commit`, `git_commit`, `agents`, `perturbation`, `repair`, `eval_noise`, `plugin_python`, `dependencies`, `environment.opencood` (the installed OpenCOOD version) and every option except `transmit_bits`.

Not compared: the path of the checkpoint, because a cluster job records its own copy; the rest of `environment` (Python, PyTorch, CUDA, GPU and the folder of the installed OpenCOOD); `coperceive_version`, `coperceive_commit` and `coperceive_changed`; `trained_with_noise`, which belongs to the checkpoint; `feature_capture`, which changes no box; `eval_protocol` (the config that was used is compared); and the host, job, times and counts. An OpenCOOD installation that states no version is recorded as `unknown-version` and without a commit, so two of them with different code are joined: keep one installation for a sweep.

Runs of one checkpoint that repeat a width are not joined, and a note names them. A run whose fault spec is only in its `perturbation.json`, and not in `run.json`, is never joined.

## What is refused

- Fewer than 2 or more than 32 runs, or a run named twice.
- A run without an evaluation, or whose scored predictions are not those in its `boxes.parquet`: agent, output, time, class, score, and the size, centre and rotation of the box as the evaluation places it.
- A run whose scene was prepared again after the evaluation (above). All runs are therefore scored on the same frames once their scenes and receivers are the same.
- Different thresholds or protocols, with the sentences of `eval compare`. As there, another difference between the configs is a note, and another evaluation preset or another preparation of a scene is a warning.
- Different matching criteria (`iou_bev` and `centre`), also at equal thresholds. `eval compare` only has a note for this; here one axis would show two quantities.
- Different box classes, scenes, receivers or ground truth.
- A run whose scenes have different widths or layers, where only some scenes have sizes, or whose `transmitted.json` is missing, changed, a link, or larger than 64 MiB.

## The plot

The x axis is the mean bytes per frame, logarithmic when the largest is at least 10 times the smallest that is not 0; the axis says so. On a logarithmic axis a run that sent 0 bytes is drawn left of a dashed line, at a tick named `0 B`. The y axis is the mAP at `plot_threshold` and does not start at 0. The marker's shape is the payload, its colour the checkpoint, and a hollow marker is a run with a fault spec. There are eight colours and four line styles, so the ninth checkpoint has the colour of the first and the fifth line the style of the first. The number at the point decides: each point has its number and its width beside it, and the key gives the run, payload, width, faults and input noise for each number. The text under the plot says when the runs were not scored with one config or one preset. A long name is shortened in the plot only. The figure is made for the full text width of a page, about 17 cm; in one column of a two-column page its 8 pt text is too small to read.
