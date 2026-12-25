# Robustness sweeps

A sweep runs one model over one scene split on a grid of seeded input perturbations, then scores every cell. Ground truth is not perturbed.

## Steps

1. Write a sweep file. The keys and the cell cap are in [the longer note](../robustness.md) and in [`robustness-sweep.schema.json`](../spec/robustness-sweep.schema.json).
2. Run it. `coperceive robustness sweep --help` takes the sweep file plus the model and scene flags. The longer note's demo invocation is:

    ```bash
    coperceive demo create /data/demo
    coperceive robustness sweep sweep.yaml \
      --manifest tests/fake_model_plugin/sweep-model.yaml \
      --scenes /data/demo/scenes --out /data/sweep --run-id demo
    ```

Numbers from that fake plugin are fixture numbers. They are not a detector's scores.

A single perturbed model run, without a grid, is `coperceive model run ... --perturb`. The help example is `latency_frames=2,pose_noise_xy=0.2,seed=7`.

## On a cluster, as one job array

Add `--slurm --slurm-array` (with the partition and scratch template your cluster needs) to
write one Slurm job array over the cells instead of running them. The command prints the
limits first: the number of cells, how many run at once (`--slurm-array-limit`, default 1,
at most 8), the time limit per task, and an upper bound in GPU or CPU hours. Read them and
the script, then run the same command with `--submit` to submit it:

```bash
coperceive robustness sweep sweep.yaml --manifest det.yaml --scenes /data/scenes \
  --out /data/sweep --run-id noise --slurm --slurm-array \
  --slurm-partition <partition> --slurm-scratch-template '/scratch/$USER/$SLURM_JOB_ID'
coperceive robustness status --out /data/sweep --run-id noise
```

`status` prints the scheduler's state of every cell. When all are completed, run the sweep
command once more without the Slurm flags to score the cells and write `sweep.json`. The
task map, the upper-bound formula and the status words are in
[the longer note](../robustness.md#one-job-array).

## Faults for one agent

To fault one named agent, pass the spec as JSON with an `agents` block. This moves the pose of `car-2` half a metre along world x and drops its `lidar` sweep in half of the frames:

```bash
coperceive model run ... --perturb '{"seed": 7, "agents": {"car-2": {"pose_offset_x": 0.5, "sensor_dropout": {"lidar": 0.5}}}}'
```

The per-agent faults are a fixed pose offset (x, y, z, yaw), a time offset, sensor dropout and a LiDAR calibration offset and drift. The ego cannot be faulted, and the ids must exist in every scene of the run; a run or a job script with a wrong id is refused before it starts. Each fault is defined, with a worked example, in [Perturbations](../spec/perturbations.md#per-agent-faults-version-2). A sweep file can vary them for a named agent, with an `agents` block: `agents: {'car-2': {pose_offset_x: [0, 0.5]}}` is one axis over car-2's offset ([Axes over one agent's faults](../robustness.md#axes-over-one-agents-faults)).

## Which models can be perturbed

A perturbation changes the frames a model is sent. A model that reads the raw files itself would not notice, so coperceive refuses it:

- The OpenCOOD models read the poses and LiDAR sweeps of their frames. They run with `--perturb` and in a sweep. The ego that is left untouched is the model's own: `--option ego_agent`, else the first vehicle, also on a scene that lists a roadside unit first.
- The Griffin models read the staged raw files. `model run --perturb` and `robustness sweep` stop before anything starts and say so.
- For a plugin whose manifest does not say what it reads, the run goes ahead with one `warning:` line. Check that the detections changed before you read the numbers.

[Perturbations](../spec/perturbations.md#models-and-faults) has the rule.

## More detail

- [Robustness sweeps](../robustness.md)
- [Perturbations](../spec/perturbations.md)
