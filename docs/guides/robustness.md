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
command once more without the Slurm flags (and without `--force`) to score the cells and
write `sweep.json`. Do not update coperceive or the plugin in between. If an update changed
the plugin's manifest file, or you changed the definition, the model, the scenes or an option,
the finished cells are not found under their run ids; the command then refuses to run them
here, says what differs from the array, and runs nothing
([Scoring a job array](../robustness.md#scoring-a-job-array)). An update that leaves the
manifest file as it was is not noticed: the cells are scored with the coperceive that is
installed now. The task map, the upper-bound formula and the status words are in
[the longer note](../robustness.md#one-job-array).

Scoring matches every box of every frame of every cell, so do not do it on a login node for a
large sweep. Add `--score-only` and keep `--slurm --slurm-partition <partition> --submit`: the
command then submits one short job without a GPU that scores the cells. With `--score-only`
the model never runs; a cell without a complete run is named and nothing is scored
([Scoring as a job](../robustness.md#scoring-as-a-job)).

## From the desktop app

**HPC Workspace → Sweeps** writes and submits the same job array from the app. The app
does not write the job itself: it builds the `coperceive robustness sweep ... --slurm
--slurm-array` command for your sweep and runs it with the server's coperceive, so the
script and the task map are exactly the ones the command line writes for that sweep.
The array uses the server's partition, results folder and scratch template; each task's
CPUs, memory and time limit are the ones coperceive sets on the command line. The server's
default account and QOS are not passed: `robustness sweep` has no option for them.

1. Choose the server, then **Read the cluster's models** and pick the plugin and model.
2. Give the prepared scenes folder (an absolute path inside the server's data, code or results
   folders; the app prepares scenes in the results folder),
   any scene ids and model options (`key=value`, one per line), the values of each fault
   field you vary, the seeds and how many tasks run at once (1 to 8, default 1). The
   plugin's own interpreter, a GPU request and node features are optional, as for
   `--plugin-python`, `--slurm-gres` and `--slurm-constraint`. The page offers the
   seven fault fields of a sweep definition, which are not tied to one agent. Fields for one
   agent's faults ([an `agents` block](../robustness.md#axes-over-one-agents-faults)) come from
   the viewer: set the fault in [Fault studio](fault-studio.md#make-it-a-sweep) and choose
   **Make this a sweep…**. **Repair method** and **Repair options** are `--repair` and
   `--repair-option`: every cell's faulted poses go through that method.
   **Compare several models** makes the models an axis: the job array is
   then a [grid of experiments](experiments.md#a-grid-from-the-desktop-app), and each task also
   scores its run.
3. **Write job array…** shows the exact command. It runs only when you choose
   **Write job array**; Cancel has the focus. The command writes the files and submits
   nothing. The page then shows the three limit lines coperceive printed (cells, how many
   run at once, the time limit per task and the upper bound), any warning it printed (for
   example a manifest that does not say whether the model reads its frames), the script and
   the task map.
4. **Submit job array…** shows the same command with `--submit` and the limits. Only
   **Submit job array** runs it. coperceive plans the sweep again, submits the array once
   and records its job id. The limits in this dialog are the ones of the written files: the
   app learns the limits of the new plan only after the submission. If they changed in
   between (for example the manifest on the server was edited), the page says so then;
   cancel the array with `scancel <job id>` on the server if you do not want it.
5. **Refresh task states** asks the scheduler for the state of every task, read only: the
   accounting (`sacct`), then the queue (`squeue`), whose answer wins for a task both list.
   These are the questions `coperceive robustness status` asks (plus the job name and the
   user, to check that the array is yours), and the app reads the answers by the same
   rule, so each task's state is the one that command prints for the cell: pending,
   running, completed, failed or cancelled, with the scheduler's own word when it says more
   (for example "Failed (the scheduler says OUT_OF_MEMORY)"). A task neither lists is
   unknown. When the answer is in, the page says the count line that command prints (for
   example "pending 1, running 1, completed 2"), and the same note that command prints when
   the accounting gave no answer. Once an array has ended, the queue no longer knows it
   (`squeue` answers "Invalid job id specified"); the states are then the accounting's, and
   neither the page nor that command adds a note for it. The page also shows that command,
   to run it on the server.
6. The **results matrix** lays the cells out by the values coperceive wrote in each task's
   `--perturb=` argument: the first field that varies gives the rows, the second the
   columns, and any other varied value and the seed are written in the cell. Each cell
   says its task number, its state in words and its run id. A
   [fault for one agent](#faults-for-one-agent) is named with its agent. coperceive leaves such
   a fault out of a cell where it is 0, and the matrix shows that cell under 0. A fault text in a
   form the page does not know is not laid out: the page says so, and the task table gives each
   task its score and its **Open run** instead.
   **Refresh task states** also reads the sweep's scores (`sweep.json` on the server, read
   only). Every cell then says its number with the metric, for example "mAP@0.5 0.712", or why
   it has none: "Not scored yet", "No score: its task failed" (or was cancelled), "No mAP@0.5:
   no class has ground truth", or "Score not shown, see above" when the file is damaged or
   belongs to other cells. **Metric in the cells** chooses among the metrics the file holds,
   and the line below it says what the number is: the threshold, the classes, a limit on range
   or visibility when the config sets one, the evaluation preset or config with its file, and
   the protocol. Under a preset it also says to quote a cell with a fault as a robustness
   result, not under the preset's name: the fault may contradict what the preset assumes
   ([Evaluation preset](../robustness.md#evaluation-preset)). Numbers have three decimals, or
   more when two different ones would look equal; **Show every digit** gives them as
   coperceive wrote them. The page ranks nothing: compare numbers of one metric only.
   Under the matrix a chart draws the same metric against one fault field, with a line per
   combination of the model and the other fields that vary. When several fields vary, **Fault
   field on the horizontal axis** chooses one. With several seeds a point is their mean, the
   mean `sweep.json` has in `aggregates`, and its bar goes from the lowest to the highest. A
   point is drawn only when every seed has a number; the notes or the table name each that is
   missing. Lines differ by dash and mark, not by colour. More than 8 lines are not drawn,
   because they could not be told apart; another field on the horizontal axis may give fewer.
   A table under the chart has the same points, also when the lines are too many to draw.
7. **Open run** on a completed cell copies that cell's run from the server into the app's
   own predictions folder and opens it in the viewer on the sweep's scenes, as **Open
   predictions** does for a run in Run history. Only a completed cell can be opened, and
   only a cell of that sweep: any other run name is refused before anything runs. A task
   of the array runs the model only; it does not score its run. The viewer's **Failures**
   section lists a run's failure groups only once the run is scored, so the page says
   which case you have: "Its failure groups are in the viewer's Failures section", or
   "This run is not scored yet". The copy brings the scores and each object's outcome, so
   the groups are the ones `coperceive eval failures --from-scores` gives for that run on
   the server. Once the sweep is scored (next step), press **Open run** again to copy the
   scored run: from a cell with a low number, **Open run**, then the viewer's **Failures**.
8. **Score the cells…** is offered once every task has completed and the sweep has no scores.
   It shows the exact command, `coperceive robustness sweep ... --slurm --score-only --submit`,
   with the focus on Cancel. **Submit scoring job** runs it once: coperceive checks that every
   cell has a complete run and submits one job with 1 CPU and no GPU, on the server's
   partition and with its time limit (4 hours when it has none). A site that refuses a job
   without a GPU on that partition needs the command in a terminal, with another
   `--slurm-partition`. No model runs. Refresh again when the job has ended to see the scores;
   until then the page says that the job is pending or running, and when it failed it names
   its log. If the server's coperceive or the plugin
   was updated since the array was written, the command may refuse and say what changed. The
   app scores with coperceive's default evaluation config; for a preset or another config, run
   the command in a terminal with `--preset` or `--config`, and the page shows those numbers.
   When a task failed or was cancelled, the sweep cannot be scored from the app, because the
   app cannot run a cell again. Run the sweep command without the Slurm flags inside a job on
   the cluster: it runs the model for the missing cells there and then scores the sweep. Or
   submit a new sweep.

Each row of the page's task table is one task: its fault as coperceive wrote it, its run
and its state. The app puts a sweep under `<results folder>/sweeps/<run id>` on the server
and names it `sweep-<number>`; each cell's run is `<results folder>/sweeps/<run id>/<cell's
run id>`. Each submitted sweep stays on the page while the app is open: editing the form or
choosing another server starts a new sweep and leaves the submitted ones as they are. The
app also keeps the last 20 submitted sweeps on this computer, one per server and run id,
and lists them under **Submitted sweeps on this computer**; **Show** puts one back on the
page to refresh its states and open its cells. The kept copy holds what the page showed
(the command, the limits, the script, the task map and the job id), never a task's state,
or a score, which are always asked again.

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

## Preview a fault before you run it

The app's server answers what a fault spec does to one sample of a scene without running a model: which agents are left out, delayed or lost, the pose each one sends next to its recorded pose, and where each sweep lands under the sent pose. The viewer's [Fault studio](fault-studio.md) is the panel for it. You can also call its two routes directly; they are described under [Fault preview](../viewer.md#fault-preview):

- `POST /api/scenes/{scene_id}/fault-preview` with the frame time and the same spec text as `--perturb`. Name a model (`plugin`, `model`) to get that model's ego.
- `GET /api/fault-studio/models` says, model by model, whether a fault can be applied and where a faulted run runs. The OpenCOOD models say "Runs as a cluster job"; the Griffin models say "Faults cannot be applied to this model", with the reason above.

The preview is computed at once and needs no model. In this version the fault studio recomputes detections under a fault only through a cluster job (`recompute: cluster_job`), whatever the model's `gpu` says; `coperceive model run --perturb` still runs wherever the model's plugin runs.

## More detail

- [Robustness sweeps](../robustness.md)
- [Perturbations](../spec/perturbations.md)
