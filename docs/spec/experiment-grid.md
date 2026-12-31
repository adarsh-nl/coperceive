# Experiment grid

A grid file describes many experiments at once: one base experiment and the axes along which
its cells differ. `coperceive experiment grid` turns it into one Slurm job array
([Run an experiment on a cluster](../guides/experiments.md#a-grid-of-experiments)). This page
is the format; it holds no paths and no cluster names.

## The grid file

YAML or JSON, one mapping, format `coperceive-experiment-grid` version 1. The command also
takes the same mapping as its argument, as JSON text: an argument that starts with `{` is
always the grid itself, never a file name, and a file its `experiment` names is then relative
to the current folder.

```yaml
format: coperceive-experiment-grid
format_version: 1
experiment: cobevt-two-scenes.json   # an experiment file beside this one, or the block itself
axes:
  - name: model
    values: [cobevt-lidar-v2xset, fcooper-lidar-opv2v]
  - name: max_agents
    values: [2, 3]
  - name: pose_offset_x
    agent: "2"
    values: [0.0, 0.5]
```

| Key | Meaning |
| --- | --- |
| `format`, `format_version` | Required, exactly as above. |
| `experiment` | The base experiment: a file name relative to the grid file's folder, or the [experiment block](repro-card.md#experiment) itself. Every check of `experiment plan` applies to it, so an experiment with a `train` block is refused: a cell is an evaluation. |
| `axes` | At least one axis. Each is a mapping with `name` and a non-empty list `values`; a per-agent field also has `agent`, and `sensor_dropout` also `sensor`. |

An unknown key, an axis given twice (the same name, agent and sensor) and a value given twice
are refused. A file above 1 MiB is refused.

## Axes

| `name` | Values | Goes into the cell's experiment as |
| --- | --- | --- |
| `model` | model keys of the experiment's plugin | `model.key` |
| `seed` | integers from 0 | the fault spec's `seed`, and `seeds.fault` |
| `latency_frames`, `latency_ms`, `packet_loss`, `pose_noise_xy`, `pose_noise_yaw`, `agent_dropout` | numbers | that field of the fault spec |
| `max_agents` | integers from 1: the agent count, the ego included | the fault spec's `max_agents` |
| `pose_offset_x`, `pose_offset_y`, `pose_offset_z`, `pose_offset_yaw`, `time_offset_ms` (with `agent`) | numbers | that field of the agent's block, `agents.<agent>` |
| `sensor_dropout` (with `agent` and `sensor`) | probabilities | `agents.<agent>.sensor_dropout.<sensor>` |

Each value is checked by the rules of the [perturbation spec](perturbations.md) when the file
is read, with the same messages. A per-agent value of `0` adds no fault, so a cell whose
per-agent values are all `0` has a version 1 fault spec; the agent and sensor ids are
checked against each scene when the cells are planned.

These names are refused with the reason:

- `comm_range`: no model plugin of this version takes the communication range as an option
  (the OpenCOOD plugin uses the range of the OpenCOOD installation it runs), and an
  experiment records no plugin options, so a cell could not record the range it ran with;
- `fusion`: a fusion method is a model of the plugin; put those models on the `model` axis;
- `lidar_calibration` and `drop`: write them into the base experiment's fault spec.

## Cells

The cells are every combination of the axes' values: the first axis outermost, each axis's
values in the file's order. The example above has 2 × 2 × 2 = 8 cells; cell 0 is
(`cobevt-lidar-v2xset`, 2, 0.0) and cell 1 is (`cobevt-lidar-v2xset`, 2, 0.5).

A cell is the base experiment with the cell's values:

- a model other than the base's gets, as its `checkpoint` block, the file name and size of
  the checkpoint bound for it (`--checkpoint MODEL=PATH`), with `sha256` and `md5` null,
  `model.code` null and `config.base_sha256` null (the base's hash names its own model's
  config); a cell of the base's model keeps the base's blocks;
- the base's `config.overrides` stay in every cell, of every model: the plugin checks them
  against each model's own checkpoint before anything is written, and a model that cannot
  take them is refused with its name;
- a fault value goes into the base's fault spec (an empty one when the base has none); its
  `seed` is also `seeds.fault`;
- the cell's `id` is computed from its content, as for any experiment.

A cell's run id is the grid's run id, a `-`, and the 12 hex digits of the cell's experiment
id. Two cells that come out as the same experiment are refused: they would be one run.

## One job array

Every cell is one task of one job array, planned as `experiment plan` plans the cell's
experiment. Cells are refused when one array cannot carry them: a different partition, GPU
request, node features, CPUs, memory, environment modules or interpreter module, other staged
scene or raw files, a checkpoint taken through another option, or (with a `model` axis) a
model that needs other models to run first. The message names the two cells and what
differs; split the grid and plan each part with its own run id. Each task leaves the
transient artefacts of its own model out of what it copies home, as that model's own job
does.

What differs per cell is in the task map beside the script, never in shell code. Without a
`model` axis the map is version 1, as for a [robustness sweep](../robustness.md#one-job-array),
and each task's argument is its `--perturb=<canonical text>`. With a `model` axis the
script's run line has no `--model`; each task's arguments are `--model=<key>` and, when the
cell has faults, `--perturb=<canonical text>`. When the models of the `model` axis take a
checkpoint file, the map is version 2; when they take none, it is version 1 with those
arguments. A version 2 map:

```text
coperceive-array-tasks 2
task	0	grid-<time>-<digits>	2
--model=cobevt-lidar-v2xset
--perturb=max_agents=2,seed=0
/home/<you>/checkpoints/cobevt.zip
```

Version 2 adds one line after each task's arguments: the absolute path of the checkpoint file
the task stages. The task reads it with `read -r`, stops before it runs anything unless it is
an absolute path that does not end in `/`, copies that file into its scratch folder, and
points the model's checkpoint option at the copy. The task map holds paths of the cluster;
do not share it.

The cells' job specs, for capsules of their runs, are in one file beside the script
([Repro card](repro-card.md#the-job-spec-file)).

## The grid's record

`<out>/<run-id>.grid.json`, format `coperceive-experiment-grid-record` version 1:

| Key | Meaning |
| --- | --- |
| `run_id` | The grid's run id. |
| `experiment` | The base experiment block. |
| `axes` | The axes as in the grid file. |
| `cells` | One per cell, in order: `index`, `run_id`, `values` (one per axis, in axis order), `model` (`key`, and the `fusion` and `method` of the manifest's `zoo` block, or null) and `experiment` (the cell's experiment block). |
| `slurm_array` | The array's record: `script` and `task_map` relative to `out`, `tasks`, `limit`, `time_limit`, and `job_id` once `--submit` has submitted it, else null. |

The record names no path but the two files relative to `out`, so it can be shared with the
results. `coperceive experiment fetch` reads it to bring the cells' results home
([Experiments](../guides/experiments.md#fetch)); a record whose cell ids are not this grid's is
refused.

## The grid's scores

`<out>/<run-id>.scores.json`, written by `coperceive experiment grid-scores`, format
`coperceive-experiment-grid-scores` version 1:

| Key | Meaning |
| --- | --- |
| `run_id` | The grid's run id. |
| `eval` | One entry, the evaluation config every scored cell shares: `name` (`default`, the preset's id, or `config`), `path` (the config file the runs were scored with, or null) and the resolved `config`. |
| `preset` | The evaluation preset (`id` and `sha256`), or null. |
| `cells` | One per cell of the grid, in order: `index`, `run_id`, `eval` and `reason`. |

A scored cell's `eval` holds, under the config's `name`, the `criterion` and `mAP`: one
`mAP@<threshold> all` per threshold, pooled over the cell's scenes as `eval report` pools
them, or null when no class has ground truth. Its `reason` is null. A cell without a complete
scored run has an empty `eval`, and its `reason` says why in one line of printable text.
