# Desktop HPC and viewer behaviour

This note summarizes the `v0.1.2` desktop and remote-viewer changes across cluster datasets, geometry conventions, HPC model evaluation, and viewer job leases.

## Changes in v0.1.3

- **Cluster:** Browse lists one folder level at a time and takes a typed path; indexing shows progress; an older coperceive on the cluster is named with its update command. See [Open a dataset on a cluster](../guides/cluster.md#in-the-desktop-app).
- **Viewer:** one colour per agent, and chase holds the vehicle's last pose. See [View a scene](../guides/view-a-scene.md#colours-and-the-chase-view).
- **Version:** shown in Settings and in About Coperceive. See [Desktop settings](settings.md#updates).
- **Local server:** a private folder for each server, below.

### The local server's folder and files

The app starts a small local server whenever it shows data: a local folder, the demo, or a cluster dataset read over SSH. From v0.1.3 each server has its own folder in the temp folder (`$TMPDIR` on macOS, `/tmp` on Linux unless `TMPDIR` is set, `%TEMP%` on Windows):

```text
coperceive-local-<app process id>-<16 hex digits>/
    token-<id>.txt    the session's token; keep it private
    owner-<id>.txt    the owning app's pid and process creation time
    serve-<id>.log    the server's log (start-up messages and one line per request)
    port-<id>.txt     one line, port=<n>: the port the server listens on
```

- `<id>` is the folder's 16 hex digits. No file name contains the port any more; read it from `port-<id>.txt`.
- Only your account can use the folder (mode `0700` on macOS and Linux, an access list with your account alone on Windows).
- The folder is removed when the server stops: when you open another dataset, close the window or quit. Leftovers from an app that was killed are removed the next time the app starts.
- After a start that failed, the log is kept in that folder. One of the app's three ways of starting a server also copies it to the app's log folder, so look in both places. The copy is named `serve-<id>.log` (`~/Library/Logs/Coperceive` on macOS, `~/.local/state/coperceive` on Linux, `%LOCALAPPDATA%\Coperceive\logs` on Windows).
- Until v0.1.2 the folder was `coperceive-local-<app process id>` with `token-<port>.txt` and `serve-<port>.log`. A script that looked for those names needs the new ones, and any leftover v0.1.2 folders can be deleted by hand.
- The server now picks its own free port when it starts ([ADR 0023](../adr/0023-local-server-binds-its-own-port.md)), so the app can no longer lose the port to another program.

### Windows: "the local server does not start" after the folder could not be made private

On Windows the app sets the folder's access list with `icacls`, a program that is part of Windows. If that fails, the server is not started, because the folder would hold the session's token. The message ends with one of these:

| The message ends with | What it means | What to do |
|---|---|---|
| `Failed to run icacls: …` | Windows could not start `icacls`. | Check that `C:\Windows\System32` is on `PATH`, then start the app again. |
| `icacls failed: …` | `icacls` ran and refused. The text after the colon is its own message. | Check that the `USERNAME` variable is your account's name and that the temp folder (`%TEMP%`) is inside your own profile. If `TEMP` points somewhere you may not change permissions, set `TEMP` and `TMP` to a folder in your profile and start the app again. |
| `icacls check failed: …` | `icacls` could not read the folder's access list back. | The same as for `icacls failed`. |
| `the sidecar folder: File has loose permissions allowing …` | The folder is still open to Everyone, Users or Authenticated Users. | The same as above: use a temp folder inside your own profile. |

These steps come from reading the code. They have not been tried on a Windows machine with such a set-up.

## Shared links (`coperceive://`)

The desktop app is the program the system starts for `coperceive://open?…` links ([Share a place with a link](../guides/links.md)). What that adds to the app, and what it does not:

- **Registration** comes with the installers: the macOS bundle declares the scheme, the Windows installer registers it for your account, the Linux `.deb` names it in its desktop entry, whose `Exec` line ends in `%u` so that the desktop hands the link over. The app does not register anything while it runs. An AppImage that is only downloaded and run is not registered.
- **Who reads a link.** The desktop shell reads it, strictly, and hands the main window only the result: the place of a link that was read, or the fact that a link was refused. The main window looks the scene up in the library. No window is given a command of the link plugin, and the viewer window, a page of the local server, cannot ask for links at all. The plugin also sends each link as an event of its own; no page of the app listens for it, and the viewer window is not allowed to.
- **What a link changes.** Nothing by itself while a scene is open, or the main window is busy, on another page than the Library or has a dialog open: the main window then shows an **Open scene** button. Opening the scene, by that button or at once when nothing is open, is a click in the Library in every respect: the running local session stops, the viewer window is replaced, and the folder is saved as the last one opened.
- **At start.** A link that starts the app decides what opens: "Reopen last session" is skipped for that start.
- **While running.** macOS hands the link to the running app. Windows and Linux start a second copy of the app with the link; that copy handles it in its own windows.
- **Log.** A refused link leaves one line in `desktop.log`, with a word for the reason and never the link.

These points come from reading the code, the link plugin and the bundler. They have not been tried on a Windows or a Linux desktop, and not yet on a Mac.

## HPC model evaluation

- **Task guide**: see [Evaluate a model on the HPC from the app](../guides/evaluate-on-hpc.md) for the full **Servers → Datasets → New evaluation → Submit this run → Job watch → Run history → Viewer** flow and verbatim error messages.
- **New experiment (v0.2)**: the HPC workspace lists **New experiment** below **New evaluation**. It builds an experiment from a dataset the app has indexed, its prepared scenes, a model of the cluster's model list (by its `zoo` block), a checkpoint, optional config overrides (typed, or filled from an experiment file or a capsule on your computer, and checked on the cluster from their own confirmation dialog), an evaluation preset and an optional recorded fault spec with an optional repair method, plans it as New evaluation plans a run, shows the plan's notes and the job script, and submits it only from the confirmation dialog; Job watch follows the job. See [Run an experiment on a cluster](../guides/experiments.md#new-experiment).
- **Per-run AP protocol (`PR #211`)**: **New evaluation** offers **Default** (`"OpenCOOD-style: per-frame ranking, ground truth from every connected agent within 70 m"`) and **Legacy (v0.1.1)** (`"for numbers comparable to v0.1.1"`). The choice is saved in the plan, passed as `--protocol legacy` when Legacy is selected, shown in **Job watch**, **Run history**, and **Viewer**, and enforced by the viewer's **Compare** menu.
- **Plugin interpreter (`PR #244`, `PR #213`)**: **Settings → Model runs** stores an optional per-server `--plugin-python` default, and **New evaluation** exposes **Plugin interpreter (optional)** for built-in models.
- **In-job scoring for built-in runs (`PR #245`)**: **New evaluation** enables **Score the run after it finishes** by default (`coperceive eval run` after the model finishes, keeping the model's exit code and exiting `5` when the model succeeded but scoring failed); **Job watch** displays the **Scoring** status and `AP protocol` from `evaluation.json`.
- **Optional roots and required `ckpt_root` (`PR #203`, `PR #204`, `PR #228`)**: **Media root** is optional; **Raw root** is required only when the model manifest declares `inputs.raw`; Griffin models require **Checkpoint root (`ckpt_root`)**.
- **Run a job again (v0.2)**: **Run history → Run again from a capsule…** opens a capsule on this computer, checks it with the app's own coperceive, asks for a path on the cluster for each name of its job that the server profile does not give (it never guesses one), plans the same job under a new plan id and shows the exact job script in the confirmation dialog, with the focus on **Cancel**, before it submits. **Re-run with same plan** submits the selected run's saved plan again into the same run folder, with that job's time limit, after the same dialog, to run the scenes a job that stopped part-way did not finish; it is not offered for a completed job or one still pending or running. A built-in model run the app submits has its job spec written beside it (`<results>/runs/<plan id>/.slurm/<plan id>.job.json`, shown in the confirmation dialog), so its own capsule can be run again too. See [Run a job again](../guides/evaluate-on-hpc.md#run-a-job-again).
- **Open predictions over the SSH stream path (`PR #247`, `PR #250`)**: **Job watch → Open predictions** and **Run history → Open predictions** copy the run's viewer files (`run.json`, `perturbation.json`, `contribution.json`, `capsule.json`, `boxes.parquet`, `metrics.json`, `matches.parquet`, `outcomes.json`, `transmitted.json`, up to `512 MiB`) over SSH and open the viewer directly (`#/viewer?predictions=<plan>&scene=<scene>`) with no Slurm viewer job, reusing an already-open stream server for that dataset. Custom pipelines require opening the dataset in **Datasets** first so `predictions.jsonl` can be imported into `<output_dir>/viewer-predictions`. The app shows the exact import command, which replaces an earlier import of the run, in a confirmation dialog first; a built-in run is only read and opens at once. See [Cluster contract](../datasets/cluster-datasets.md#open-predictions-job-watch-run-history).
- **Sweeps (v0.2)**: **HPC Workspace → Sweeps** writes a robustness sweep as one Slurm job array and submits it with the server's own `coperceive robustness sweep ... --slurm --slurm-array`, each command shown first in the confirmation dialog (focus on Cancel). The page shows the limits coperceive prints (cells, how many run at once, the time limit per task, the upper bound), the script and the task map, then each task's state (read only, the questions `coperceive robustness status` asks, plus the job name and user to check the array is yours) and the results matrix of the cells by their fault values; **Open run** on a completed cell opens its run in the viewer. An array task does not score its run: **Score the cells…** submits one short job without a GPU that scores a finished sweep, and after the next refresh each cell shows its number for the metric you choose, and a chart under the matrix draws that metric against a fault field, with a table of its numbers. The viewer's Failures section lists a cell's failure groups once the sweep is scored; until then the page says the run is not scored yet. **Compare several models** makes models of one plugin, each with its own checkpoint, an axis alone or beside one fault field with several values: the array is then written by `coperceive experiment grid`, each task scores its run, and **Collect the scores…** reads them into the matrix without a job ([A grid from the desktop app](../guides/experiments.md#a-grid-from-the-desktop-app)). **Make this a sweep…** in the viewer's Fault studio fills the page in with the scene, the model, the repair and each fault with its one value, faults of single agents included ([Make it a sweep](../guides/fault-studio.md#make-it-a-sweep)). Submitted sweeps are kept on this computer (the last 20) and listed to show again. See [Robustness sweeps, from the desktop app](../guides/robustness.md#from-the-desktop-app).
- **Training (v0.2)**: **HPC Workspace → Training** writes a training of a model as one Slurm job and submits it with the server's own `coperceive experiment train`, each command shown first in the confirmation dialog (focus on Cancel). The page then shows the job's state, its checkpoints with the best one marked, and the loss and validation curves with a table of the same numbers: on **Refresh**, and every minute while the job runs and the page is in front. **Resume** continues from a checkpoint as a new run; **Evaluate…** packages one on the server, after the same dialog, and opens New experiment with it filled in, from where you can hand it on to New evaluation. A training that ends is announced like other jobs if you turned notifications on. See [Train a model, from the desktop app](../guides/train-a-model.md#from-the-desktop-app).

## Cluster datasets: stale detection and preparation

- **Manifest-change stale detection (`PR #209`)**: every prepared scene's `COMPLETE.json` records `manifest_sha256`. When a dataset's adapter manifest changes—such as `v0.1.2`'s OPV2V, V2XSet, and V2V4Real geometry fixes (`PR #207`)—cluster status marks previously prepared scenes **Stale** (`reason: "adapter manifest changed"`), **DatasetView** explains `"Coperceive now converts this dataset differently than when this scene was prepared (adapter manifest changed). Re-prepare it to view it with the current conversion."` with a **Re-prepare** action, and local `coperceive adapters ingest` rebuilds them instead of skipping. For OPV2V, V2XSet and V2V4Real the explanation adds that scenes prepared before v0.2.0 have LiDAR intensity 0 for every point ([what to do](../datasets/opv2v.md#scenes-prepared-before-v020)). Markers without a recorded digest are kept.
- **Truncated raw checks (`PR #219`)**: raw-file walks stop at `200,000` entries or `30 s`. An incomplete walk reports `raw_check.state = "incomplete"` and never marks ready scenes stale; the dataset view displays `"Raw check incomplete: the cluster could not check every raw file in time, so prepared scenes stay ready and a change to the raw files may not show here."`
- **Prepare remaining (`PR #220`, `PR #236`)**: **Prepare remaining** submits only `not_prepared`, `failed`, and `stale` scenes, excluding `ready` scenes and scenes held by live jobs.
- **Canonical cache path & job naming (`PR #221`)**: cluster dataset caches use one canonical path regardless of trailing slashes, `..`, or symlinks, and prepare array jobs are named per dataset with per-task exit codes.

## Geometry and generic-multiview conventions

- **Adapter convention fixes (`PR #207`)**: fixed `OPV2V` and `V2XSet` roll/pitch Euler signs (`OPV-6`, `OPV-13`) and camera extrinsic inversion (`parent_to_child`, `OPV-7`), plus `V2V4Real` body-frame boxes (`frame: body`, `V4R-7`). See [Geometry conventions](../geometry/conventions.md).
- **Generic-multiview conventions (`PR #223`)**: [Generic format](../spec/generic-multiview.md) documents the four implicit rules implemented by `GenericAdapter` (`frame_rate_hz` rounding, sensor-frame LiDAR points, 3D geometric box centre in world metres, and `length` along `+x` with right-handed `Rz(yaw_deg)`).

## CLI and remote viewer lease renewal (`PR #248`)

- `coperceive remote start` viewer jobs hold a lease file (`~/.coperceive/sessions/<uuid>.heartbeat`) watched with `COPERCEIVE_HEARTBEAT_TIMEOUT` (default `600` s; `0` disables the lease).
- `remote_serve.sbatch` passes `coperceive serve --heartbeat-file <lease>` when the lease is enabled (`#248`). While the served viewer answers authenticated `/api` requests (excluding `/api/health` and unauthenticated `401` or `OPTIONS` requests), it renews the lease file at most once every `10` s and never recreates a removed lease.
- `remote_serve.sbatch` starts the server with `--port 0 --port-file ~/.coperceive/sessions/<uuid>.port`: the server picks a free port itself, writes it to that file and serves on the same socket ([ADR 0023](../adr/0023-local-server-binds-its-own-port.md)), so no other program on the node can take the port in between. The job waits up to 60 seconds for the file, then writes the session file with that port; without a port report the job ends with an error and writes no session file. The port file is removed when the job ends.
- An idle viewer job stops renewing and still ends one lease after its last request. `coperceive remote heartbeat` remains available for manual renewal.
- Desktop **Datasets → Open scene** streams over SSH via `coperceive serve --remote-stream-argv` without a viewer job or lease. See [CLI reference](../reference/cli.md#coperceive-remote).

## More detail

- [Evaluate a model on the HPC from the app](../guides/evaluate-on-hpc.md)
- [Desktop settings](settings.md)
- [Cluster contract](../datasets/cluster-datasets.md)
- [Geometry conventions](../geometry/conventions.md)
