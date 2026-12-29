# Fault studio

Set faults on one scene in the viewer, see at once what a model would be sent, then recompute the detections with a cluster job and look at them beside the clean run. The [viewer page](../viewer.md#fault-studio) describes every field; this page is one walk from a scene to the comparison.

Two things take very different times, and the panel says which is which:

- The **preview** (moved sweeps, sent poses, each agent's line) is instant. It runs no model.
- **Detections** under the faults are a cluster job of minutes, for every model. No model runs on your computer. The OpenCOOD models can take faults and run as a cluster job; faults cannot be applied to the Griffin models, which read raw files.

## Before you start

- In the desktop app, turn on **Settings → Viewer → Fault studio (preview)** and **Settings → General → Experiment builder (preview)**. Both are off by default.
- The scene must be prepared on the cluster, in a dataset the app has indexed ([Open a dataset on a cluster](cluster.md)). Open it from the dataset view, so that the app knows its server.
- The cluster's coperceive needs the model plugin and its checkpoint ([Run a model](run-a-model.md)).

## One walk through

1. **Set the faults.** Open the scene in the viewer, open **Fault studio** in the left panel and turn on **Show fault studio**. Choose an agent under **Agent to fault** (never the ego) and type, for example, `1` in **Pose offset x**. The dashed line and the grey sweep show where the model would see that agent.
2. **Set up the job.** Under **Detections of these faults**, choose **Set up a job for these faults…**. The main window comes forward on **New experiment** with the server, dataset, scene, model, fault spec and repair filled in; a banner says so. When the panel has no model to choose, or a value could not be found, the banner or the step says it, and you choose there. If the viewer shows a cluster dataset that the app has not indexed, the scene is not looked for in another dataset: the banner asks you to open the dataset's folder first. The box that lets a checkpoint's pickled objects load is off, unless you had ticked it for this same model on this same server. The panel hands over no config overrides and no registered code. What New experiment already holds of these is not dropped silently: config overrides stay in their step and need a new check on the cluster, registered code stays for the same model on the same server and is left out otherwise, and the banner says which.
3. **Complete it.** Enter the checkpoint file if the model takes one, and the GPU request if the server's default is not right. Choose **Check plan**, then **Save plan and show the job script**, then **Submit job…**. The dialog shows the exact script with **Cancel** in focus. Nothing is submitted before **Submit job** in that dialog.
4. **Follow it.** The panel's line of the job reads queued (with the reason), running, finished, failed or cancelled, as Job watch in New experiment reads it; while the job is queued or running it also says when that was read. **Show the job page** goes there. You can close the viewer and open it again. New experiment follows its jobs only while it stays open: if the main window shows its own viewer or its page is loaded again, or the server cannot be reached, the line says that the job is not followed now and when it was last read. After the app is restarted the line is gone. In both cases the job is in **Run history**, which can open its predictions too.
5. **Bring the run home.** When the job has finished, choose **Open predictions** on the job's page or in **Run history**. The viewer opens on that run. Turn **Show fault studio** on again and choose **Load the faults of job …**: the page was loaded again, so its fields are empty.
6. **Compare.** The panel names the run that has exactly these faults. If it also finds a clean run of the same model, checkpoint, options and evaluation protocol, **Show the faulted run beside the clean run** opens both in [Model comparison](../viewer.md#model-comparison). If it finds none, choose **Set up the clean job for …**: the same steps, without faults, and the checkpoint you entered is still there. If the faulted run was made with config overrides or with model code of its own, the panel says that the clean job needs the same: set them in New experiment if they are not there any more. Open its predictions too, then compare.

## What counts as the same

A run is offered as the result only when it is of this scene and its `run.json` records the fault spec on screen (every value and the seed), the chosen model, and the chosen repair with its default options, and says the run is complete and scored. Its name does not matter. A run that stopped early, is not scored, was run with another ego than the preview's (`--option ego_agent`), or whose `run.json` says that this scene was made with other settings (`scenes_with_other_settings`) is named with the reason. A clean run whose `run.json` says so is not taken either. You can still look at the boxes of a run that is not offered: choose it as **Run** in the Predictions block. It also draws a run that is not scored, whose boxes were compared with nothing. If you change a fault after submitting, the job's line says that it is not for what is on screen.

With **No model** in the panel, which is the only choice in the packaged app, neither the model nor the repair is compared. The panel then offers the newest run with exactly these faults and no repair, and after it the newest one with a repair (**Show the repaired run beside the clean run**). It says which model each is of and how its poses were repaired. Look at the unrepaired one for the effect of the faults: a repair can take most of it away. The same helps with a repair whose options you typed in New experiment, because the panel can choose a repair only with its default options: the job's line says so, and **Load the faults of job …** then takes No model.

The clean run has neither faults nor a repair, and the same model version, checkpoint file (by its MD5), evaluation protocol and settings (thresholds, range and the like, which a preset sets), `--agents`, `--source` (when both runs record one) and model options as the faulted run, so that the difference between the two is the effect of the faults. These options are left out of the comparison, because they do not change a box: `device`, `trust_checkpoint_pickle` and `max_checkpoint_bytes`; and the paths `checkpoint` and `code_dir` when both runs record the same MD5 or the same code commit. One code folder at two commits counts as different. When only options (`score_threshold`, `ego_agent`, `config_overrides` and so on) or the evaluation settings keep a clean run from being taken, the panel names the run and what differs.

## More than one scene

Agent ids belong to a scene, so faults on a named agent are a job for this scene. If you tick more scenes in New experiment, the step and the confirmation warn you: coperceive checks the spec against every selected scene first, and refuses the whole job, before the model starts, when a scene lacks a named agent or has it as its ego. Faults under **Every cooperating agent** name no agent and fit any scene.

## Without the app

Under **The same run as a command** the panel gives the run as `coperceive model run … --perturb=… --repair=… --evaluate`, quoted for a shell. Replace the words in capitals (folders, run id, checkpoint). Run it where the model runs. A page that `coperceive serve` serves has no job button, and in this version it does not show the panel, because the setting is the app's; the command works the same from a terminal.
