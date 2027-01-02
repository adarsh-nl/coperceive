# Evaluate a model on the HPC from the app

This guide walks through evaluating a built-in model plugin or custom pipeline on a Slurm cluster from the desktop app (`web/src/desktop/`), from setting up a server profile to reviewing scores in the viewer.

> **Status on `release/v0.1.2`:** Per-run **AP protocol** selection (`PR #211`), **Plugin interpreter (optional)** (`PR #244`), in-job scoring for built-in models (**Score the run after it finishes**, `PR #245`), and streaming **Open predictions** (`PR #247` / `PR #250`) are all landed on `release/v0.1.2`.

## End-to-end flow

1. **Servers** — configure an SSH cluster profile, shared results folder, and optional per-server plugin interpreter default.
2. **Datasets** — index and prepare the cluster dataset split into schema 1 scenes.
3. **New evaluation** — build, contract-check, and save a run plan (`Plan <id>`).
4. **Submit this run** — review the generated Slurm script, confirm, and submit.
5. **Job watch** — monitor live status, tails, predictions, and terminal report/scoring.
6. **Run history** — inspect past runs, re-run, show and save a run's capsule, export result bundles, or open predictions.
7. **Viewer** — inspect boxes and `mAP@0.5` / `mAP@0.7` with the run's AP protocol label and compare compatible runs.

---

## 1. Servers (and Settings → Model runs)

Open **Servers** in the sidebar (`HpcServers`) to add or test your SSH profile:

- **Results folder (`results_root`)**: required before checking a plan (`"Set the server profile's shared results folder first."`), and must be an absolute path without spaces, `#`, quotes, backslashes, or control characters (`src-tauri/src/hpc.rs`).
- **Data roots (`data_roots`)** and **Code roots (`code_roots`)**: all checkpoint, split, raw, media, and custom-script paths must stay inside these folders.
- **Per-user scratch folder (`scratch_template`)**: the folder on the compute node that each job makes for itself, for example `/scratch/$USER/$SLURM_JOB_ID`. See [The scratch folder](#the-scratch-folder) for what the app can check of it.
- **Environment**: default modules, `conda`, `Python virtualenv`, or `Container (Apptainer/Singularity)` used unless overridden per plan.
- **Plugin interpreter default (optional, `PR #244`)**: in **Settings → Model runs** (`ModelRunSettings.tsx`), choose a server and set **Plugin interpreter for built-in models** (e.g. `/path/to/envs/<env>/bin/python`). **New evaluation** prefills **Plugin interpreter (optional)** with this per-server value.

### What the app says about the cluster's coperceive

**Test connection** and every plan check ask the server's coperceive command for its version, read-only and on the login node. When no version comes back, the line **Coperceive on the cluster** keeps these cases apart:

| What happened | What the app says | What to do |
| --- | --- | --- |
| No answer in time (10 seconds in Test connection, 8 in a plan check) | "coperceive did not answer within … seconds". It may well be installed: the app does not know. | Try again in a minute; the login node may be busy. If it stays like this, run the command with `--version` in Terminal on the login node and see how long it takes. |
| The command, or coperceive in its Python, is not there | "coperceive was not found …" | Install coperceive, or correct the command in the server's environment settings. |
| It is there but stops with an error | "… but does not start:" and the error line | Run the command with `--version` on the login node to see the whole message, then repair that install. |

The error line is the one that names the error (for a Python traceback, its last part). The server's names and your account name (from its settings and its last **Test connection**), home folders and anything that looks like a secret are taken out of it. In each of these cases the plan cannot be saved.

When the server's own coperceive command is there but fails, **Test connection** says so even if another copy on the login node works: jobs use only the command in the server's settings.

### The scratch folder

`$USER` and `$SLURM_JOB_ID` in the scratch folder are filled in inside the job, so before a job runs no folder of that name exists. **Test connection** and every plan check look, read-only and on the login node, at the part before `$SLURM_JOB_ID`, with your account name for `$USER`: for `/scratch/$USER/$SLURM_JOB_ID` that is `/scratch/<you>`. A job makes missing folders itself, so the check looks at the deepest folder of that path that exists. A folder that is literally called `$SLURM_JOB_ID` or `$USER` is never looked at.

| What the login node has | What the app says |
| --- | --- |
| That folder, and your account can write to it | Passed, with the folder's name. **Test connection** also shows its free space. |
| That folder, but your account cannot write to it, or a file in its place | Needs attention: the plan cannot be saved. Correct the scratch folder in the server profile. |
| Nothing of the path (for example `/local/$SLURM_JOB_ID` where only compute nodes have `/local`) | Not checked: the plan can be saved, and **Test connection** marks the line "(not checked)" and does not count it as a failure. It may be a disk of the compute nodes, or a misspelt path; in the second case the job stops at its first step, before the model runs. |

The login node speaks only for itself. If a compute node has another disk under the same name, the check can pass or fail where the job would not. The same holds on a cluster that makes the job's folder itself before the job starts: the job then needs no write access to the folder above it, but the login node cannot know that, so where it has that folder and your account cannot write to it, the app refuses the plan. `coperceive experiment plan` and `coperceive model run --slurm`, run on the cluster, do not test the scratch folder and can plan the run there.

---

## 2. Datasets (index, prepare, and stale detection)

Open your raw dataset from the **Servers** sidebar (`DatasetView.tsx`):

- Run indexing and click **Prepare whole dataset** or **Prepare remaining** (`PR #220` / `#236` — submits only `not_prepared`, `failed`, and `stale` scenes, skipping `ready` and live `preparing` scenes).
- **Stale scenes (`PR #209`)**: scenes prepared with an older adapter manifest (for example, `v0.1.1` OPV2V, V2XSet, or V2V4Real scenes before `PR #207` geometry fixes) are marked **Stale** with **Re-prepare** and the explanation `"Coperceive now converts this dataset differently than when this scene was prepared (adapter manifest changed). Re-prepare it to view it with the current conversion."` For OPV2V, V2XSet and V2V4Real it adds that scenes prepared before v0.2.0 have LiDAR intensity 0 ([what to do](../datasets/opv2v.md#scenes-prepared-before-v020)).
- **Large splits (`PR #219`)**: if the raw-file walk hits its entry or time bound, **Datasets** shows `"Raw check incomplete: the cluster could not check every raw file in time, so prepared scenes stay ready and a change to the raw files may not show here."` Ready scenes are never marked stale from a truncated walk.

---

## 3. New evaluation (plan builder)

Open **New evaluation** (`NewEvaluation.tsx`) in the sidebar. The right-hand **Run plan** inspector tracks progress (`"Ready to save"` / `"<N> of 6 steps complete"`). Nothing is submitted while building or saving a plan.

### Step 1: Server

Choose a saved profile from **Server**. Selecting a server loads its installed model plugins (`coperceive model list --json`) and prefills its **Plugin interpreter (optional)** default.

### Step 2: Pipeline

Choose an installed plugin (`(installed plugin)`) or load a **Custom pipeline script on the cluster** (`(custom)`) with **Load pipeline** (requires a readable `coperceive-pipeline.json` beside the script).

"No installed plugins found" means that the cluster answered and lists none. When the list could not be read, the step gives the reason instead (no answer in time, coperceive not found, or its error line); **Look again** reads it again and keeps a custom pipeline you loaded meanwhile.

For an installed built-in plugin (`selectedPipeline.source === "builtin"`), fill in:

- **Model key** (`vehicle-side` placeholder) — must match a model key in the plugin manifest.
- **Raw root** (`/data/griffin-release` placeholder) — required when the model manifest declares `inputs.raw`; when it does not (`PR #228`), a note says `"Optional: this model declares no raw inputs. Leave it empty and the job passes no --raw-root."`
- **Checkpoint root (`ckpt_root`)** (`/data/griffin/ckpts` placeholder) — shown when the model declares `ckpt_root` (such as Griffin, `PR #204`), with note `"Required: the released checkpoints folder. The model declares no default."`
- **Media root** (`/data/griffin-release` placeholder) — `"Optional: leave it empty and the job passes no --media-root, as the CLI does."` (`PR #203`)
- **AP protocol** (`PR #211`):
  - **Default** *(preselected)*: `"OpenCOOD-style: per-frame ranking, ground truth from every connected agent within 70 m"`
  - **Legacy (v0.1.1)**: `"for numbers comparable to v0.1.1"`
  - Note: `"Recorded with the run; a later eval run uses it unless told otherwise."` (`model run --protocol legacy` writes `provenance.eval_protocol` into `run.json`).
- **Plugin interpreter (optional)** (`PR #244`):
  - Note: `"A full path on the cluster, passed as --plugin-python. Empty: the model's manifest environment. The default is per server (Settings → Model runs)."`
- **Score the run after it finishes** (`PR #245`):
  - Checkbox (on by default) with note: `"The job runs eval run on the run under the AP protocol above, as coperceive model run --evaluate does, and writes metrics.json per scene and evaluation.json. If scoring fails after the model finished, the job exits 5."`
  - Review row **Scoring**: `"In the same job, after the run (eval run)"` or `"Not scored in the job"`.
- **Evaluation preset (optional)**: a locked set of scoring rules the job's scoring step names (`eval run --preset <id>`), recorded with the result. See [Evaluate](../eval.md) for what a preset locks.
  - The list comes from the cluster: the app reads `coperceive eval presets list --json` with the profile's coperceive command (read-only, over SSH) when you choose a built-in model, and offers only the ids it lists. Each entry reads `<id>: <title>`, with `(an approximation)` for a preset that stands in for another toolkit's protocol.
  - **None: score under the AP protocol alone** is the default. With it the plan request has no preset and the job script is the one it was before.
  - With **Legacy (v0.1.1)** chosen, presets whose rules contradict that protocol are not offered (the job passes `--protocol legacy`, and `eval run` refuses a preset that ranks per frame or takes ground truth from every connected agent). The note then says so.
  - Off when **Score the run after it finishes** is unchecked: a preset applies only to a scored run.
  - The list is read once each time you choose a server: the first time one of its built-in models is chosen. Going back to a built-in model from a custom pipeline keeps the list and the choice; choosing another server (or the first one again) reads that server's list again and clears the choice.
  - A cluster whose coperceive lists no presets gets no list and the note `"The cluster's coperceive lists no evaluation presets, so the run is scored under the AP protocol alone."`
  - When the list cannot be read, the note is the error below, followed by `"No preset can be chosen until they are read."`
  - A cluster whose coperceive is too old to list presets gets no list and this note: ``"No evaluation preset can be chosen: the cluster's coperceive is too old to list them (it has no `coperceive eval presets list --json`), so the run is scored under the AP protocol alone. To choose one, update coperceive on the cluster (the profile's coperceive command) to v0.2 or later, then try again."``
  - Review row **Evaluation preset**: the id, or `"None: scored under the AP protocol alone"`.
- **Save feature maps** (off by default): the job's `model run` line gets `--capture-features`, as `coperceive model run --capture-features --slurm` writes it, and the run saves each frame's [feature maps](../models/opencood.md#capture-feature-maps) beside its boxes (OpenCOOD intermediate-fusion models; another model records why it has none, and its boxes are the same). It can be used with registered code and with config overrides. Registered code has maps only when its model class has the name of an OpenCOOD class the plugin knows; the note under the box then says so ([Save feature maps](own-model.md#save-feature-maps) of registered code).
  - **Feature-map budget in MiB (optional)**: sent as `--capture-max-bytes <MiB × 1,048,576>`; empty means the default, 256 MiB. A value that is not a whole number above 0 is refused before a plan is checked.
  - Review row **Feature maps**: `"Not saved"`, or the budget the job passes.
- Any extra pipeline-schema arguments appear below these fields.

### Step 3: Checkpoint & Step 4: Test split

- **Checkpoint**: required when the built-in model declares a `checkpoint` option (e.g. OpenCOOD) or a custom pipeline declares a `checkpoint` argument; otherwise shows `"This pipeline takes no checkpoint."`
- **Test split**: for built-in models, enter the prepared scenes folder on the cluster; for custom pipelines without a `test_data` argument, shows `"This pipeline takes no test split."`

### Step 5: Environment

Uses the server profile's environment by default, or check **Override the environment for this plan (otherwise the server profile's environment is used)** to choose **No special environment**, **Environment modules**, **conda**, **Python virtualenv**, or **Container (Apptainer/Singularity)**.

### Step 6: Contract check & Save plan

1. Click **Check plan**. The app validates inputs locally and on the login node over SSH, fingerprints the checkpoint (`sha256`) and split (`listing sha256`), and renders:
   - **Typed argv — one element per line, never a shell string**
   - **Contract-check Slurm script — shown in full, NOT submitted**
2. Verify all checks pass (`Contract check`: `passed`) and click **Save plan to cluster**. The plan is saved to `<results_root>/plans/<plan_id>.json` (`"Saved to <path>. Nothing was submitted."`).

---

## 4. Submit this run

Once the plan is saved, the **Submit this run** card appears below the plan review:

1. Check the walltime summary (`"Walltime <HH:MM:SS> (coperceive model run --slurm estimates <HH:MM:SS>)"` or `"(no estimate: enter one under Advanced)"`).
2. Click **Advanced** if you need to adjust **Walltime**, **CPUs per task**, **GPU** (`No GPU (CPU-only)` or a discovered partition GRES) or **Node features**.
   - **Node features** is optional. Type the feature names of the nodes this run may use, joined by `&` (all of them) or by `|` (any of them), for example `feata|featb` (placeholders: use the names your cluster lists). The job then asks for them with `--constraint`, in place of the model's own setting. Leave the field empty to keep the model's own setting.
   - Use it together with a typed **GPU** choice when your environment needs one class of GPU. A GPU type you choose beside the model's own constraint must be a type that constraint names; a pair you set yourself is not checked, the scheduler judges it.
   - The same two values exist on the command line as `--slurm-gres` and `--slurm-constraint` ([Slurm mode](../models.md#slurm-mode-and-provenance-timings)), with the same rule for what may be written.
3. Click **Generate submission script** to render and verify the full Slurm batch script against the saved plan and fingerprints on the cluster.
4. Read the script, then click **Submit job…**. Nothing is sent yet: a confirmation dialog opens.
5. In the dialog, check what will run and where:
    - One sentence names the server and says the script will be sent to the scheduler as one batch job, with the job's name.
    - Below it is the line that stands above the script on the page (the partition, the walltime, the GPU request, the node features when the job asks for some, and the job's name), and the same script as on the page, as plain text. **Copy** puts that exact text on the clipboard.
    - The focus starts on **Cancel**, so `Enter` or `Esc` closes the dialog and submits nothing. `Tab` moves between **Copy**, the script, **Cancel** and **Submit job** and stays inside the dialog. Key presses do not reach the page behind the dialog, so the page's own shortcuts (for example the one for Settings) do nothing while it is open; shortcuts of the menu bar, such as Quit, still work.
    - Each time the dialog opens, the app asks the scheduler once (`squeue`, read only) whether a job with this exact name is already queued or running. The name holds the plan's id, so such a job is the same run, and a second one would write into the same run folder. **Submit job** waits for the answer, at most 10 seconds, and can be used whatever the answer is:
        - a job is found: the dialog names it, `"Job <job_id> (<job_name>) of this same run is already queued on <server>. ..."` (or `running`). Choose **Cancel** to keep that one job, or **Submit job** to submit a second one;
        - no job is found: the line goes away. No job of this run is in the queue; one that has already ended is in **Run history**;
        - no answer: `"The app could not find out whether a job of this run is already queued or running. You can still submit. ..."`. To be sure, choose **Cancel**, wait a minute and open the dialog again.
    - This is a warning, not a lock. A job submitted after the answer came, for example from another window, is not seen. Neither is the same evaluation under another plan: **Check plan** makes a new plan id each time, so its job has another name.
6. Click **Submit job** in the dialog to submit. The dialog stays open, with both buttons disabled, until the scheduler has answered; one dialog submits at most one job, however often the button is clicked. When the job is accepted the dialog closes and **Job watch** opens on the page. When it is refused the dialog stays open, shows the reason and moves the focus to **Cancel**; choose **Cancel** to go back to the page, where the reason stays under **Generate submission script**. For `"The rendered script changed since you reviewed it. Preview it again before submitting. Nothing was submitted."`, generate the script again and read it before you submit. When the cluster does not answer the submission within 30 seconds, the job may be queued all the same: choose **Cancel**, wait a minute, because the scheduler can still take the job, and open the dialog again, which then names the job if it is queued or running.

The app sends a submission only with this confirmation and with the fingerprint of the script that was shown. Before it calls `sbatch` it reads the saved plan again, renders the script again and refuses when the fingerprint differs.

### What the job runs

A job that loads environment modules first checks that its shell has the `module` command. If it has not, the job stops with exit 1 and says so in its error log, instead of failing with `module: command not found` (exit 127). The plan's environment check tests the same thing on the login node before you save the plan, so a job that still stops this way ran in a batch shell that differs from the login node's: ask the cluster's administrators how batch shells get `module`. The contract-check script shown with the plan has the same check. A job that loads no modules has no module line.

1. Runs `coperceive model run ...` (with `--protocol legacy` if Legacy was chosen, and `--plugin-python <path>` last if set), writes `environment.json`, and copies `work/` logs and non-transient artefacts home.
2. **Scoring step (`PR #245`)**: when **Score the run after it finishes** is checked, if `<output_dir>/<plan_id>/run.json` exists, the job runs `<python> -m coperceive eval run <plan_id> --root <scenes> --predictions "$OUT_DIR"` (adding `--protocol legacy` for legacy plans, `--preset <id>` last when the plan names an evaluation preset, and wrapped in `apptainer exec` for container plans). If `run.json` is missing, it logs `eval run skipped: no run.json for <plan_id>` to stderr and sets `EVAL_RC=1`. The model's own non-zero exit code always wins; only if `RC=0` and `EVAL_RC!=0` does the job exit `5`.
3. If **Score the run after it finishes** was unchecked, score the run later on the cluster with:
   ```bash
   coperceive eval run <plan_id> --root <scenes> --predictions <output_dir>
   coperceive eval report <plan_id> --root <scenes> --predictions <output_dir>
   ```
4. Verifies `run.json` (and `boxes.parquet` when `boxes_written` is non-zero) and exits with `$RC`.

### At the time limit or after a cancel

- **What happens.** The scheduler signals the job before its time limit: a tenth of the limit before it, at least 60 and at most 300 seconds (no signal for a limit below 5 minutes). The job passes the signal on. The run stops within seconds, drops the scene it is in, and writes `run.json` with the status `partial`.
- **What is kept.** Every finished scene, with the logs. Nothing is scored in that job: the error log says `eval run skipped: the job was asked to stop`.
- **What you see.** The job ends with exit 4 and the output log has `model run exit 4`. The error log has `stop requested: this job ends early, its finished scenes are kept`. After a cancel, Slurm may kill the job before it has written these lines; the finished scenes are kept all the same.
- **What to do.** Use **Re-run with same plan** ([Run a job again](#run-a-job-again)). It runs only the scenes that are missing, and scores the run when the plan scores.

---

## 5. Job watch

After you confirm **Submit job** in the dialog, **Job watch** (`JobWatch.tsx`) opens inline and polls `squeue`/`sacct` every 10 s while `pending` or `running`:

- Shows `Job <job_id>`, state (`PENDING — waiting in the queue...`, `RUNNING · <elapsed> · <left>`), `on <node>`, `AP protocol: <label>`, and for a scored run `Evaluation preset: <id>` (or `None: scored under the AP protocol alone`), as the plan names it.
- Controls: **Refresh now**, **Tail stdout (50 lines)**, **Tail stderr (50 lines)**, and **Cancel job…** while the job is pending or running. A dialog shows the exact command, `scancel <job_id>`, with the focus on **Cancel**; Esc or **Cancel** leaves the job alone. **Stop job** first asks Slurm whether this is still your active job of this plan, then runs the command once. When that is refused, the dialog stays open with the reason.
- While active, **Live output** counts streamed predictions (`<N> new prediction(s)`).
- When ended:
  - **Custom pipelines**: **Run report** reads `metrics.json` or shows `"The pipeline wrote no metrics.json, so the run is incomplete or partial. The contract requires metrics.json before a successful exit."` On failure (`state === "failed"`), shows **Run failed.**, the last 50 stderr lines, and `"Next action: Open the stderr tail above, fix the reported cause (checkpoint, environment, or split), then submit a new run from this plan."`
  - **Built-in runs that stopped early** (a failed job with exit `4`): `The model run stopped before every scene was done: it reached a time limit or was cancelled.`, the last 50 stderr lines, and `Next action: The finished scenes are kept. In Run history, choose "Re-run with same plan" to run only the missing ones.` Any other failure of a built-in run shows **Run failed.** as above.
  - **Built-in runs — Scoring panel (`PR #245`)** (when **Score the run after it finishes** was enabled):
    - `Reading the scoring record…` while reading `evaluation.json`.
    - `Scored.` — shows `AP protocol: <protocol>`, `Evaluation preset: <id> (sha256 <first 12 characters>)` when `evaluation.json` records one, `<N> scene(s) scored[, <N> skipped][, <N> failed to score]`, and `"Per-scene AP is in each scene's metrics.json; the run's pooled AP is what coperceive eval report prints."`
    - `Model finished, scoring failed.` (red, on exit `5`) — shows the `evaluation.json` error (or `"No evaluation.json was written (the run left no run.json to score, or the job was asked to stop before the run was scored); the stderr tail below says why."`), up to 5 failing scenes, protocol/counts, and `"The model run itself completed."` below. When the run had been scored before, the reason comes from `evaluation.failed.json` and `The earlier scores are still there, from <time>:` stands above the protocol and counts, which are those of the earlier scoring.
    - `The last scoring failed. The earlier scores are still there.` (red) — a later scoring of the run failed and replaced nothing; its reason, then the facts of the earlier one.
    - `The model's finished scenes were scored.` — partial model run (exit `3`) whose finished scenes were scored; keeps the failure panel below.
    - `The run stopped early. It has scores, perhaps from an earlier job.` — the job ended with exit `4`, was cancelled or reached its time limit, and the run has an `evaluation.json`. The next line says when it was scored: a job that was asked to stop is not scored, so the scores can be older than the scenes it finished.
    - `Not scored: the model did not finish, so the job did not score it.` — model failure or timeout with no `evaluation.json`.
    - `Not scored: the job wrote no evaluation.json.` (red) — job exited `0` without writing `evaluation.json`.
    - `Scoring had errors.` / `Scoring failed.` — `evaluation.json` recorded `status: "errors"` or `"failed"`.
    - Unscored built-in run: `"Run finished. Not scored in the job: score it with coperceive eval run on the cluster."`
- **Open predictions** (`PR #247` / `PR #250`):
  - Opens the run directly in the app's SSH stream viewer (`#/viewer?predictions=<plan>&scene=<first scene>`) with no Slurm viewer job and no separate remote session. If the dataset is already open in the viewer, that stream server is reused; otherwise the app starts one for the run's scenes.
  - Copies only `run.json`, `perturbation.json`, `contribution.json`, `capsule.json` and per-scene `boxes.parquet`, `metrics.json`, `matches.parquet`, `outcomes.json` and `transmitted.json` over SSH (capped at `512 MiB`). Each copy replaces `contribution.json` (the [agent contribution](agent-contribution.md#a-run-on-a-cluster) report) and `capsule.json` on this computer, or removes them when the cluster has none, so write them on the cluster.
  - For a custom pipeline (`predictions.jsonl`), the plan does not record which dataset it ran on: open that dataset in **Datasets** first so **Open predictions** can import `predictions.jsonl` into `<output_dir>/viewer-predictions` on the cluster before streaming. The import writes on the cluster and replaces an earlier import of the run, so a dialog shows the exact `coperceive predictions import` command first, with the focus on **Cancel**, and nothing is imported until you confirm it. A built-in run is only read and opens at once. On success, shows `"Opened the viewer on run <run_id>."`

### Notifications when a job ends

From v0.2, **Settings → General → Notify me when a cluster job finishes** (off by default) shows a system notification when a cluster job that the app is watching finishes, fails or is cancelled.

**It only works while Coperceive is open, and only for a job whose view you opened in this session and left open:**

- a run submitted from **New evaluation**, from **Submit job** until you build another plan there, submit the same plan again, or choose **Evaluate…** beside a training's checkpoint and it opens in New evaluation (its **Job watch** panel is what watches it, and it watches one job at a time);
- a run submitted from **New experiment**, from **Submit job** until Coperceive closes: that page watches every job you submitted from it, each in its own **Job watch** panel;
- a prepare job, while the dataset you submitted it from stays open in **Datasets**;
- a training, from **Submit training** on. One submitted before a restart counts again once you open **Training**, if the app then still sees it waiting or running.

A run or prepare job from an earlier session, or one you only see in **Run history**, is not announced. A job can also end unannounced when the scheduler could not report its state: a run whose state was unknown right after the submit and that had ended by the next read, or a prepare job whose state reads as unknown (the dataset view then says it ended `unknown` and stops reading it). The app adds no checks on the cluster for this: it uses the state those views read anyway (a run every 10 s, a prepare job every 5 s, a training every minute until it ends). Nothing runs when the app is closed.

What you get:

- One notification per job, titled `Coperceive`: `Job <job_id>: finished`, `Job <job_id>: cancelled`, or `Job <job_id>: failed. Open the job in Coperceive to see its error output.` A prepare job is named `Preparation of <DATASET · split> (job <job_id>)`, and its failure reads `… failed. Check the job log on the cluster, then prepare again.` A training is named by its run id, `Training train-<number>: finished`, and its failure reads `… failed. Open the training in Coperceive to see where its logs are.`
- Nothing for a job that had already ended when the app first saw it, and nothing twice: not when two views show the same job, and not after a restart.
- The text holds the job's name and its state only. It is put together from the job number, the dataset's adapter name, the split folder's name and fixed sentences, so it holds no folder, server name or user name. The notification is handed to your own system; nothing is sent over the network.
- The messages inside the app (the job panel's state, `"<DATASET · split>: preparation finished, <N> scenes ready."`) appear as before.
- **Clicking the notification** brings Coperceive forward at that job: **New evaluation** or **New experiment**, whichever you submitted it from, with the job's panel, the dataset, or the **Training** page at that training. This depends on your system telling the app about the click. Windows does so only while the notification is still on screen, not from the notification list; where the system says nothing, you get the system's own behaviour and can open the job from the HPC workspace.

**Allowing notifications.** Coperceive does not show a permission dialog of its own on macOS, Windows or Linux; whether a notification appears is decided by the system's settings:

- **macOS:** System Settings → Notifications → Coperceive. The system may ask you the first time a notification arrives.
- **Windows:** Settings → System → Notifications, and Coperceive in the list of apps.
- **Linux:** your desktop's notification settings. A notification service must be running, as it is on the common desktops; without one nothing is shown and the app carries on.

A focus or do-not-disturb mode hides notifications on every system. If the setting is on and nothing appears, check these first; the job's own view in the app always shows how it ended.

---

## 6. Run history

Open **Run history** (`RunHistory.tsx`) in the sidebar to inspect jobs from `sacct` over the last 30 days:

- Filter chips: **All**, **Running**, **Pending**, **Completed**, **Failed**, **Cancelled**.
- Columns: **Job**, **Plan**, **AP protocol** (`Default` or `Legacy (v0.1.1)`), **State**, **Time used / limit**, **Started**.
- **Run again from a capsule…** in the toolbar plans the job a capsule records under a new plan (see [Run a job again](#run-a-job-again)).
- Inspector actions for the selected job:
  - **Open predictions** (for `completed` or `failed` jobs with a saved plan)
  - **Show capsule** (for `completed` or `failed` jobs with a saved plan; see [Show a run's capsule](#show-a-runs-capsule))
  - **Re-run with same plan** (for a job that ended before every scene was done: submits the saved plan again into the same run folder, after the confirmation dialog; see [Run a job again](#run-a-job-again))
  - **Export bundle…** (creates a `.cpbundle` archive)
  - **Cancel job…** (for active jobs; the same dialog as in [Job watch](#5-job-watch))

If the runs cannot be read, the page gives the reason and a **Try again** button; it does the same when the app does not answer for the saved servers. If only a refresh fails, the runs read before stay on screen and the page says so. The runs of one server are never shown under the name of another.

### Show a run's capsule

**Show capsule** is in the inspector of Run history and in Job watch once the job has finished. It shows what the run did in plain language, under five headings: **What ran** (model, checkpoint, faults, scenes and frames, the Slurm job), **On what data** (dataset, split, how it was scored), **Which code** (the coperceive that wrote the capsule, the coperceive commit the run used and whether that code had changes that are not in it, when the run recorded them, the plugin's commit, a registered model codebase), **Fingerprints** (the checkpoint's sha256, how many box files were fingerprinted, and, when the capsule records a job, the sha256 of the job script and of the listing of the staged scene files) and **Results** (the pooled mean AP at each threshold). Below them it says whether the run can be run again from the file, and lists every field that is not recorded.

- **A built-in model run** gets a capsule ([repro card version 2](../spec/repro-card.md#version-2-the-capsule)). It is built on the cluster by the cluster's own `coperceive repro export --capsule`, because the files it fingerprints (the box files and the checkpoint) stay there. A dialog shows the exact SSH command first, with the focus on **Cancel**; Esc or **Cancel** runs nothing, **Build capsule** runs it once. The command reads the run and prints the capsule; it writes nothing on the server. A run the app submitted has its job spec beside it, so its capsule records the job and can be run again. The confirmation dialog of the submission shows that job spec, or one line that says why the run has none: a repair that the cluster's coperceive is too old to describe, a container, an environment or an account of the run's own, a memory that is not a whole number of GB, a model option that names a path that does not exist on the cluster, or another value the format cannot hold. Such a run, and one an earlier version of the app submitted, gets a capsule that describes the run but cannot run it again. A run with a repair and no job spec gets no capsule, because only the job block names the repair: **Show capsule** says so and runs nothing.
- **A custom pipeline's run** gets its version 1 repro card, built on this computer from the run's small files, as before. No command runs on the cluster.

**Save capsule** (or **Save repro card**) opens the system save dialog and writes the exporter's text unchanged. The capsule holds no data, weights, paths, host names or account names. If the cluster's coperceive is older than 0.2.0, the dialog says so and asks you to update it. If the checkpoint is very large and the command takes longer than two minutes, run the same command in a short batch job with `--out capsule.json` instead of `--stdout`; that file is the capsule.

### Run a job again

Run history has two ways to run a job again. Both show the exact job script in the confirmation dialog first, with the focus on **Cancel**; Esc or **Cancel** submits nothing, and **Submit job** submits it once, as **Submit this run** does. The dialog also asks the scheduler whether a job of the same run is already queued or running, and names it ([step 5](#4-submit-this-run)).

**Run again from a capsule…** plans the job a [capsule](../eval.md#capsule-of-a-cluster-run) records as a new run, under a new plan id, on the server profile chosen in the toolbar. It is the app's side of `coperceive repro rerun` and writes the same job, apart from the lines that always differ between the app's job and the command line's (the app runs in place and names its job after the plan; [ADR 0021](../adr/0021-app-model-runs-follow-the-cli-slurm-job.md)).

1. **Choose capsule…** opens a capsule file on this computer, for example one that **Save capsule** saved. The app's own coperceive checks it as `coperceive repro check` does (schema, ids, the scan for paths and account names); a file that fails is refused with the first problem. A capsule that records no job (`job` is `null`, as for a run an earlier version of the app submitted) cannot be run again from the file: plan such a run again in New evaluation, or, when it stopped part-way, finish it with **Re-run with same plan**.
2. The page shows the capsule in plain language and every name of its job. The server profile gives six of them: the plugin manifest (from the cluster's model list), the interpreter and the coperceive of the profile's command, a new run folder under the profile's results folder, the logs folder in your home folder, and the job's results folder, which the app's job does not need because it writes the run in place. For each other name (the scenes folder, the raw and media folders, the plugin's interpreter, a model option that names a path such as the checkpoint) you type the path on the cluster. The app never guesses one: **Plan the rerun** stays off until every name has a path. A name a job from the app cannot take (an artifacts folder, an evaluation config file, a second media folder) is refused.
3. **Plan the rerun** builds, checks and saves the plan as New evaluation does (read-only checks over SSH), with the job's own model, model options (in the job's order), scene selection, fault spec text, protocol, evaluation preset and saved feature maps with their budget, and the job's own time limit, GPU request, CPUs and node features. Then it holds the plan against the capsule and refuses, naming the value and what to do, when the checkpoint the cluster hashes is not the one the run loaded (its sha256), or when the script would ask the scheduler for another partition, GPU request, CPU count, memory, time limit or node features, load other modules, use another scratch folder, or pass the model options in another order. [Config overrides](experiments.md#config-overrides) that the job carries run again exactly as recorded, as part of its model options, and the script in the dialog shows them; the app does not check them against the checkpoint's own config, and says so in a note: the model's plugin checks them when the job loads the model. Each **Plan the rerun** saves a new plan file on the cluster under the profile's results folder, as **Save plan** does in New evaluation; a plan you plan again or do not submit stays there, unused, like any saved plan. Facts the app does not check (the manifest's and the dataset's hashes, the scene listing's hash, the coperceive commit) are listed under **Not checked by the app**; `coperceive repro rerun` on the cluster checks them.
4. **Submit rerun…** opens the confirmation dialog with the script. For a job the app wrote, the page also says whether the script is the recorded one but for the plan id. The new run appears in Run history like any run.

A capsule whose job was planned with a flag a job from the app never passes (`--force`, `--no-cache`, `--hash-inputs`, `--no-auto-dependencies`, `--agents`, `--source`, `--frame-timeout`, `--run-timeout`) is refused; run it again on the cluster with `coperceive repro rerun`. (That command takes jobs the command line wrote, not jobs the app wrote.)

**Re-run with same plan** submits the selected run's saved plan once more, with the time limit that job had (from Slurm accounting; when it gives none, the plan's estimate). It runs under the same plan id and writes into the same run folder: `coperceive model run` skips each scene that already has its boxes and runs the missing ones, so a run that stopped part-way (for example at its time limit, or cancelled) is completed, and scored when the plan scores. When every scene already has its boxes, `model run` stops with exit 1 and the message `run ... already has every selected scene; use --force to redo it`, so the job ends failed in Run history (with scoring on, the run is scored again first). That is why the action is not offered for a completed job; Run history says so, and that a new run is planned again in New evaluation. It is not offered while the job is pending or running either, because the new job would write the same run folder at the same time: wait until it ends, or cancel it. The list can be older than the queue, so the confirmation dialog asks the scheduler again and names a job of the plan that was submitted since. When the plugin's manifest changed since the first job, `model run` refuses to add to that run and the job ends with its message. The GPU request and node features are the plan's defaults; what was set under **Advanced** at the first submit is not kept. The new submission writes its own job spec; the one of the script before it is kept as `<plan id>.job.json.before` and is put back when the new job is not submitted. For a new run in its own folder, plan it again in New evaluation, or use **Run again from a capsule…**.

---

## 7. Viewer (AP and protocol labels)

In the viewer's **Predictions** panel (`web/src/viewer/predictions.tsx`):

- **Run** selects an evaluated run (or marks unevaluated runs `<run_id> (not evaluated)`).
- Scores (`mAP@0.5`, `mAP@0.7`, precision, recall) appear alongside the run's protocol label (for example `ranking per_frame, ground truth connected_union (70 m)` or `legacy (pooled, ego-only)`, matching `coperceive eval report`).
- A run whose scene was scored under an evaluation preset shows `evaluation preset: <id>` under the run, and the scores panel shows the same id under the protocol line (`· B: <id or none>` for a compared run).
- **Compare** lists only runs evaluated under the same `ranking_scope`, `gt_scope`, and `comm_range_m`. If incompatible runs exist, the panel prints:
  `"Only runs evaluated under the same protocol can be compared. <run_ids> was/were evaluated under another protocol, so the numbers cannot be compared; run coperceive eval run again with one config."`
- When the compared run's evaluation preset differs (another id, the same id with another hash, or a preset on one side only), both runs stay compared and the panel shows a warning worded as `coperceive eval compare` words it, starting with `warning: runs '<a>' and '<b>'`, from the presets of the scene on screen. For a pair `eval compare` accepts, scored under one preset in every scene, it is the line `eval compare` prints. For a pair `eval compare` refuses (different threshold lists), the viewer still shows both runs and this warning, while `eval compare` prints its refusal. See [Viewer](../viewer.md).

---

## Error messages reference (verbatim from code)

### Pre-flight validation (`NewEvaluation.tsx` & `runPlan.ts`)

- `"Choose a server profile first."`
- `"Choose a server profile and a pipeline first."`
- `"Save the plan before preparing a submission."`
- `"Check the plan again before saving it."`
- `"Choose the checkpoint and the test split on the cluster for this pipeline."`
- `"Choose the test split on the cluster for this pipeline."`
- `"Choose the model key and raw root for this built-in model."`
- `"Choose the ckpt_root parameter (the released checkpoints root) for this built-in model."`
- `"“<name>” is required. <help>"`
- `"“<name>” must be a whole number."`
- `"“<name>” must be a number."`
- `"“<name>” must be one of: <choices>."`
- `"--plugin-python: the interpreter path contains a line break or another control character."`
- `"--plugin-python: give a full path (got <path>)"`
- `"Enter the walltime for this run: the plan has no time estimate."`
- `"The walltime <text> is longer than the partition's time limit <limit>; enter <limit> or less."`

### Plan build, check, and save (`src-tauri/src/run_plan.rs`)

- `"Choose a <what> path."` / `"The <what> path contains a control character."`
- `"The <what> path may not contain '..'. Paths must stay inside the server profile's data and code folders."`
- `"The <what> path must be an absolute path on the cluster (it may start with ~)."`
- `"The <what> path <path> is outside this server's data and code folders. Pick a path under <roots>."`
- `"Argument <name> must not be empty."` / `"Argument <name> must be text."` / `"Argument <name> must be a whole number."` / `"Argument <name> must be a number."` / `"Argument <name> must be true or false."` / `"Argument <name> must be one of: <choices>."`
- `"Unknown pipeline argument <key>."` / `"Argument <name> is required. <help>"`
- `"--plugin-python: the interpreter path contains a line break or another control character."`
- `"--plugin-python: give a full path (got <path>)"`
- `"This built-in model has no pipeline manifest. Reinstall the model or choose a custom pipeline."`
- `"Set the server profile's shared results folder first."`
- `"The interpreter's pyvenv.cfg names the Python <found>, which is not a module name coperceive can load in the job. Check the venv's pyvenv.cfg on the cluster."`
- `"The interpreter <target> contains a line break or another control character. Fix the server profile's coperceive command or interpreter."`
- `"The Slurm log folder <logs_dir> is not an absolute path without spaces or control characters; #SBATCH --output/--error cannot hold it."`
- `"<python> on the cluster could not import coperceive, so coperceive model run could not start with it either: <stderr>. Check the server profile's coperceive command."`
- `"<python> reports its coperceive under <root>, which is not an absolute path without control characters, so it cannot be written as the job's PYTHONPATH."`
- `"The model <plugin> <key> needs the ckpt_root parameter (the released checkpoints root): choose it on the cluster before checking the plan. It is the folder that holds griffin_50scenes_25m."`
- `"The model <plugin> <key> has no ckpt_root option in its manifest. Clear the checkpoint root field and check the plan again. Options it declares: <declared>."`
- `"The model <plugin> <key> has no checkpoint option in its manifest (it loads its own weights), so it cannot take the checkpoint <checkpoint>. Clear the checkpoint field and check the plan again. Options it declares: <declared>."`
- `"The model option <text> must be KEY=VALUE."`
- `"The model <plugin> <key> has no option <key> in its manifest. Options it declares: <declared>."`
- `"The model <plugin> <key> needs a GPU (gpu: true in its manifest), but the server's discovery found no GPU on partition <partition>. Choose a GPU partition in the server profile, or check the server again if it has GPUs now."`
- `"The models of the plugin <plugin> depend on each other in a loop (<cycle>), so no model can run first. Fix depends_on in the plugin's manifest, then reload the pipeline list."`
- `"Choose the model from the plugin manifest before checking the plan."`
- `"Choose the AP protocol for this run: one of default, legacy."`
- `"Could not list the evaluation presets on the cluster: <the last line the command printed>. Check the profile's coperceive command, then try again."` (or `"... on the cluster: the command failed without printing a message. ..."` when it printed nothing). New evaluation reads the presets again when you choose a server; New experiment when you choose **Look again**.
- ``"The cluster's `coperceive eval presets list --json` did not answer with the evaluation preset list (<error>). Check the profile's coperceive command."``
- `"The cluster's evaluation preset list has format <format> <version>, which this app does not read. Update the app or the cluster's coperceive so they match."`
- `"The cluster's evaluation preset list names <id> with hash <hash>, which is not a preset id and a SHA-256. Update the app or the cluster's coperceive so they match."`
- `"Choose the raw root on the cluster before checking the plan."`
- `"The cluster did not report where the <what> resolves to, so coperceive cannot check that it stays inside your folders. Choose a path inside the profile's folders, or ask your administrators for a shell with realpath/readlink -f."`
- `"The checkpoint resolves to <real_path>, which is outside this server's data and code folders. Pick a checkpoint inside them."`
- `"The checkpoint resolves to <real_path>, which is outside this server's data and code folders and outside <results folder>/training-packages, where the app packages the checkpoints of trainings. If the results folder is reached through a link, give it by its real path in the server's settings, then choose the checkpoint by its real path here."` (for a checkpoint chosen in that folder)
- `"The test split resolves to <real_path>, which is outside this server's data and code folders. Pick a split inside them."`
- `"The contract-check script contains <forbidden>, but this server's compute nodes have no internet. Remove installs/downloads from the pipeline."`
- `"The cluster did not answer within 8 seconds, so its model plugins were not read. The login node may be busy; try again in a minute."`
- `"coperceive was not found on the login node, so its model plugins were not read. Check the profile's coperceive command, then try again."`
- `"Could not list the installed models on the cluster: <error line>. Check the profile's coperceive command, then try again."`
- `"The app could not ask the cluster for its model plugins: <SSH's error line>. Run Test connection under Servers, then try again."`
- `"The cluster's model list has format <format> <version>, which this app does not read. Update the app or the cluster's coperceive so they match."`
- `"Type the path of the pipeline script on the cluster."`
- `"No readable coperceive-pipeline.json next to the script at <script>. Add one so the pipeline's typed arguments can be shared, or fill the fields in yourself."`
- `"This plan id is not one coperceive generated; refusing to save it."`
- `"Choose the installed pipeline to run."`
- `"The pipeline argument <name> collides with coperceive's own --output-dir; rename it."`
- `"The <what> <path> is no longer on the cluster. Fix the path and rebuild the plan."`
- `"The test split resolves to <real_path>, which is outside this server's data and code folders. Pick one inside them."` (a checkpoint is refused with the messages above)
- `"The <what> folder <path> lists no files, so it has no fingerprint and the plan cannot be saved (the submit step compares that fingerprint with the cluster again). Choose the folder that holds the scenes."`
- `"The cluster no longer reports a sha256 for the <what>, so the plan cannot be saved (the submit step compares that sha256 with the cluster again)."`
- `"The cluster's checks no longer pass (<label>): <detail>. Rebuild the plan, fix the item and try again."`
- `"coperceive did not answer within 8 seconds, so its version was not checked. The plan was not saved. The login node may be busy; save it again in a minute."`
- `"<folder> is not a folder your account can write to on the login node. A job that has to make its own folder there, from the template <template>, would stop at its first step."` (see [The scratch folder](#the-scratch-folder))
- `"The login node cannot check <template>: nothing of <folder> exists there. ..."` (a note, not an error)
- `"This plan claims a job was submitted; a plan is saved before submission."`
- `"This plan belongs to a different server profile."`
- `"This plan predates the model/raw fields; rebuild this plan before saving."`
- `"The rebuilt command arguments are empty or contain a line break."`
- `"The run plan contains <found>; refusing to save it. Secrets must come from the environment, never from a plan."`
- `"Could not write the plan to <final_path>. <stderr>"`
- `"The plan was written to <final_path>, but it could not be read back for verification."`
- `"The saved plan read back with a different id."`

### Submission & script verification (`src-tauri/src/job_submit.rs` & `run_plan.rs`)

- `"The saved plan records no fingerprint for the <what> <path>, so it cannot be checked before submitting. Rebuild and save the plan. Nothing was submitted."`
- `"Could not check the <what> <path> on the cluster before submitting: <stderr>. Nothing was submitted."`
- `"The <what> <path> is no longer on the cluster. Nothing was submitted."`
- `"The <what> <path> changed since the plan was saved (<detail>). Nothing was submitted. Check the <what>, then rebuild and save the plan."`
- `"No readable saved plan at <path>. Save the plan first, then submit it."`
- `"The saved plan has a different id than the one requested."`
- `"This plan records a submission; it cannot be submitted again."`
- `"This saved plan predates the model/raw/work fields. Rebuild this plan before submitting."`
- `"This saved plan records an unknown AP protocol. Rebuild this plan before submitting."`
- `"This saved plan has no ckpt_root value, but its model declares the required ckpt_root parameter. Rebuild this plan before submitting."`
- `"This saved plan was made before built-in runs used coperceive model run's own output flags, and it would fail on the cluster. Rebuild this plan before submitting."`
- `"The plan's command arguments are empty or contain a line break."`
- `"The model <model> needs a GPU (gpu: true in its manifest), so it cannot be submitted without one. Keep the plan's GPU request (<gres>) or choose another GPU. Nothing was submitted."`
- `"The walltime <walltime> is longer than partition <partition>'s time limit <limit>, so Slurm would refuse the job. Enter <limit> or less. Nothing was submitted."`
- `"The GPU request <gres> asks for <gpu_type>, but the model's manifest pins the GPU with --constraint=\"<constraint>\", which does not name it, so no node may fit. Choose gpu:1 (the constraint picks the type) or a type it names; if this site names GPU types and node features differently, set the node features for this run as well (Advanced). Nothing was submitted."`
- `"The GPU request <gres> is not one coperceive writes into a job script. Use gpu:<count> or gpu:<type>:<count>, for example gpu:1 or gpu:typea:1. A type is up to 64 letters, digits, '_', '.' or '-', starting with a letter or digit; a count is 1 to 999. Nothing was submitted."`
- `"The node feature constraint <constraint> is not one coperceive writes into a job script. Use node feature names joined by '&' (all of them) or by '|' (any of them), not both, for example feata|featb. A name is up to 64 letters, digits, '_', '.' or '-', starting with a letter or digit; at most 16 names. Nothing was submitted."`
- `"The saved plan's coperceive root <root> is not an absolute path without control characters. Rebuild this plan before submitting."`
- `"The saved plan names a transient artefact <item> that is not <model>/<name>. Rebuild this plan before submitting."`
- `"The saved plan's GPU constraint <constraint> is not a Slurm feature expression coperceive can write. Check slurm_constraint in the model's manifest, then rebuild this plan."`
- `"The saved plan's interpreter <value> contains a line break or another control character, which cannot go into the job script. Fix the server profile, then rebuild this plan."`
- `"The saved plan records the interpreter as found by <source>, which this app does not write. Rebuild this plan before submitting."`
- `"This saved plan's run line does not pass --plugin-python as the plan records it (<path>). Rebuild this plan before submitting."`
- `"This saved plan's run line and the model code it records do not agree. Rebuild this plan before submitting."`
- `"The model code <url> at commit <commit> is no longer in this server's list. Register it again under "Bring your own model", then check the plan again. Nothing was submitted."`
- `"The model code <url> at commit <commit> has another package or interpreter in this server's list now. Choose it again under "Bring your own model", then check the plan again. Nothing was submitted."`
- `"This saved built-in plan does not run coperceive model run. Rebuild this plan before submitting."`
- `"This saved plan passes <flag> in the <flag>=VALUE form, which coperceive does not write. Rebuild this plan before submitting."`
- `"This saved plan runs model run with <flag> <value>, but the plan's <what> is <expected>. Rebuild this plan before submitting."`
- `"This saved plan runs model run without <flag>. Rebuild this plan before submitting."`
- `"The scheduler returned <stdout>, which is not a job id. Nothing was submitted by coperceive."`
- `"Confirm the full job script in the confirmation dialog before submitting. Nothing was submitted."`
- `"The rendered script changed since you reviewed it. Preview it again before submitting. Nothing was submitted."`
- `"Could not make the log folder <logs>: <stderr>. Nothing was submitted."`
- `"The scheduler rejected the submission: <stderr_or_stdout>"`
- `"The cluster did not answer within 30 seconds, so the job may or may not have been submitted. Choose Cancel if this confirmation is still open, wait a minute, then open it again: it names job <job_name> if that job is queued or running."`
- `"This saved built-in plan does not run coperceive model run."`
- `"This saved built-in plan's run line names no --scenes to score. Rebuild this plan before submitting."`

### Job watch, report, predictions, and history (`job_watch.rs`, `job_report.rs`, `job_history.rs`, `main.rs`, `RunHistory.tsx`)

- `"<job_id> is not a Slurm job id; refusing to query or act on it."`
- `"Job <job_id> is <raw_name>, not this app's job (<expected_name>)."`
- `"Job <job_id> belongs to user <raw_user>, not <expected>; refusing to watch it."`
- `"Slurm returned no state for the job."`
- `"Slurm has no record of job <job_id> for plan <plan_id>. It may have been purged from the accounting database; the run is not running any more."`
- `"<other> is not a log stream; use stdout or stderr."`
- `"The job log path <normalised> escapes its log folder <root>; refusing to read it."`
- `"Ask for between 10 and 200 log lines, got <lines>."`
- `"No log lines yet. The scheduler may not have created the file; try again once the job starts."`
- `"The command that cancels job <job_id> was not confirmed. Nothing was cancelled. Open the confirmation dialog again and confirm the command it shows."`
- `"Job <job_id> is <state>, so there is nothing to cancel."`
- `"Slurm refused the cancellation: <detail>"`
- `"The run output directory <output_dir> escapes results_root <root>."`
- `"The run output <path> escapes results_root."`
- `"No predictions.jsonl yet. The pipeline has not written its first prediction."`
- `"metrics.json does not declare the coperceive-pipeline-metrics schema; the pipeline output does not meet the contract."`
- `"metrics.json does not declare version 1."`
- `"This saved built-in plan's run line names no --scenes."`
- `"This run is from a custom pipeline, whose plan does not record the dataset it ran on. Open that dataset in Datasets first, then Open predictions again."`
- `"Could not read the run: <error>"` / `"Could not copy the predictions: <error>"`
- `"Run <plan_id> at <store>/<plan_id> has no scene with predictions (no boxes.parquet)."`
- `"The run's <what> path contains a control character."` / `"The run's <what> path <path> is not an absolute path."` / `"The run's <what> path <path> may not contain '..'."` / `"The run's <what> path <path> is outside this server's data, code and results folders; Open predictions will not stream it."`
- `"This run has no predictions on the cluster: <at> does not exist. The job may not have started writing yet, or its output was removed."`
- `"This run's predictions folder <at> has no run.json yet, so it is not a finished prediction run."`
- `"The run's predictions are larger than 512 MiB; Open predictions copies at most that."`
- `"The cluster did not finish sending the predictions within 300 seconds."`
- `"The cluster sent a file Open predictions does not read: <path>."`
- `"Could not copy the predictions from <at>: <detail>"`
- `"<data_root> is not one of this profile's data roots; refusing to import predictions there."`
- `"The predictions root escapes the data root."`
- `"predictions.jsonl is empty or missing. Wait for the run to write its first predictions, then try again."`
- `"predictions.jsonl has no scene_id and metrics.json is not written yet. Wait for the run to finish, then open predictions."`
- `"predictions.jsonl has no scene_id and the run covers several scenes. Ask the pipeline to include a scene_id key; coperceive will not guess."`
- `"Opening this run first imports its predictions on the server, and that command was not confirmed. Nothing was imported. Choose Open predictions again and confirm the command in the dialog."`
- `"The command changed after it was shown (the server profile, the open dataset or the run's output changed). Nothing was imported. Choose Open predictions again to see the new command."`
- `"coperceive predictions import failed: <detail>"`
- `"The plans directory escapes results_root."`
- `"The scheduler did not return the run history. Check that sacct is available on this server."`
- `"The saved servers could not be read. <reason> Nothing was changed."`
- `"The runs on <server> could not be read. <reason> You can try again, or check the server under Servers."`
- `"The list could not be refreshed. <reason> The runs below are shown as they were last read."`
- `"Could not read evaluation.json: <error>"` / `"evaluation.json is not valid JSON: <error>"` / `"evaluation.json is not a coperceive-evaluation format 1 record."` / `"evaluation.json has an unknown status <status>."` / `"evaluation.json records an evaluation preset without a string id and sha256; score the run again with coperceive eval run."` / `"Could not read the scoring record: <error>"`

## More detail

- [Evaluate predictions](evaluate.md)
- [Run a model](../models.md)
- [Cluster contract](../datasets/cluster-datasets.md)
- [Desktop settings](../desktop/settings.md)
- [Desktop HPC and viewer](../desktop/hpc-and-viewer.md)
