# v0.2 item A5: ablation grids

Written on 2026-12-22 against `release/v0.2.0` at `2e18f74`, the commit code is cited from,
and brought up to date when part a5a was merged with `747cf4e`, which adds the job spec that
every planned job writes beside its script (item A1, `coperceive/models/jobspec.py`).
The plan for the whole item; later parts keep it up to date. **Unverified** marks what
neither the code nor a recorded run settles.

The item: a grid of runs (for example fusion method × pose noise × agent count) is submitted
as one Slurm job array, with its limits shown first. The app shows the results as a matrix; a
cell opens its run and that run's failure groups. Verified with a real grid of at least 2 × 2.

## What exists today

- **A grid model**: `coperceive robustness sweep` crosses perturbation axes with seeds
  (`coperceive/robustness/sweep.py:62` `AXES`, `:111` `SweepGrid`), caps the cells (`:59`
  `DEFAULT_MAX_CELLS` = 64, `:184` `check_cell_limit`, `--max-cells`), gives each cell a
  stable run id (`:442` `run_id_for`) and writes `sweep.json` (`:578` `_document`).
- **One job script per cell**: `--slurm` plans each cell as a model run (`sweep.py:399`
  `emit_slurm`, `coperceive/models/slurm.py:591` `plan_sbatch`, `:978` `write_plan`) and
  submits nothing; the command had no `--submit` (`coperceive/robustness/commands.py:107`),
  `model run --slurm --submit` has one (`slurm.py:995`).
- **Header rules**: partition, own GPU request and node features (`slurm.py:113`, `:124`),
  CPUs, memory, `--time` from the estimate (`:382`), the module guard (`:176`), a job-owned
  scratch folder with an exit trap.
- **Job arrays only for dataset preparation**, in the app
  (`src-tauri/src/dataset_jobs.rs:350`), with one collapsed state for the whole array
  (`src-tauri/src/job_watch.rs:298`). The command line had no array.
- **Job states**: `coperceive/hpc/scheduler.py:87` `JobState`, `:464` `_slurm_state`. Nothing
  read the state of one array task.
- **Missing**: a grid over anything but perturbations, a status command for a sweep, a sweep
  or matrix view in the app. The experiment commands (A3) and the per-agent fault fields as
  sweep axes (A6) are not on this base.

## Parts

| Part | What it adds | Needs |
| --- | --- | --- |
| a5a (done, below) | This note. For the grid that exists (the robustness sweep): one job array from the command line with a task map, the limits printed first, `--submit`, the array recorded in `sweep.json`, and `robustness status` per cell. | nothing |
| a5b (done, below) | `coperceive experiment grid` and `grid-status`: a grid file names a base experiment and axes over the model (a fusion method is a model), the fault seed and fields (`max_agents` is the agent count) and per-agent fault fields. A cell is an experiment; one job array, whose task map (version 2 when the models of a model axis take a checkpoint file, otherwise version 1) carries each cell's run id, model, fault spec and checkpoint file; per-cell staging of the checkpoint; refusal of cells that need another header or other staged files; the grid's record; status per cell. Communication range is refused as an axis. | the experiment commands (A3d), the version 2 fault spec (A6a) |
| a5c (done, above) | The app's job side: its renderer of the array's command with a parity case against the command line, and the confirmation dialog with the limits. Each task's state is shown on the server by `coperceive robustness status`, whose command the page gives. | a5a, the confirm dialog (A3) |
| a5c2 (done, above) | The app's results side: per-task status read by the app's job watcher (held to the command line's reader by one vector file), the results matrix of the cells by their fault values, whose cells open their run in the viewer (whose Failures section lists the run's failure groups once the cell is scored), and submitted sweeps kept on the computer so a sweep can be opened again after a restart. Moved out of a5c to keep a5c under the size limit. | a5c, failure groups (B2) |
| a5d (this part, below) | What the real arrays showed, what is still not seen, and the one defect they exposed: scoring a finished array after an update no longer runs its cells again. | a5a, a5b, a5c2; a real sweep over a per-agent fault (A6) |
| a5e (done, below) | A capsule for every run of a job array: the job spec of each task, the `array` block that says which task of which array a run was, and `repro rerun` of it as a single job, from the command line and from the app. `experiment fetch` for the cells of a grid. | a5b |
| a5f (done, below) | The scores of a sweep in the app's results matrix, and one scoring job for a finished sweep (`--score-only`), from the app and from the command line. | a5c2, a5d |
| a5g (done, below) | A grid over several models from the app's Sweeps page, alone or with one fault field: written and submitted by `experiment grid`, its scores collected by `experiment grid-scores`. | a5b, a5c2, a5f |

**The app side is parts a5c and a5c2.** a5a changes no app code: the app cannot emit or submit an
array before a5c, and no app/CLI parity case exists for it until then. The command line
stays the reference renderer, as for model runs (ADR 0021).

## a5c in detail

**The app renders the command; coperceive writes the job** ([ADR 0030](../adr/0030-app-sweep-arrays-run-the-cli.md)).
`sweep_argv` (`src-tauri/src/sweep_array.rs`) builds `<profile's coperceive command>
robustness sweep '<definition>' --manifest M --model K --scenes S [...] --out <results
root>/sweeps/<run id> --run-id <run id> --slurm --slurm-array --slurm-array-limit N` with the
profile's partition, results folder and scratch template, the optional GPU request and node
features, and `--submit` for the second step. The definition is a JSON text of the varied
fields in coperceive's order (`AXES`, held equal by tests in Rust and TypeScript) with the
numbers as typed (digits, at most one point), then `seeds`; the command line reads text that
starts with `{` (after any leading white space), or that cannot be looked up as a file, as the
definition itself. The app
writes no cell's run id (a digest) and no fault spec text. Every folder is absolute and inside
the profile's folders, never `~`; every word is quoted with the shared `shell_quote`.

**Two confirmed steps.** Write runs the command without `--submit`: coperceive prints the three
limit lines first, any `warning: ...` on standard error, and writes the files; the app reads
the script and task map back from `<out>/.slurm/` (`head -c`, at most 1 MiB, the task map by a
strict reader whose count must be the limits'). Submit runs it with `--submit`: coperceive plans
again, submits once and records the job id. Its dialog shows the limits of the written files,
so limits that moved are known only after the submission, and the page says so then. Each step
runs only after the shared dialog showed its exact command (Cancel focused) and only if the
command built again is the confirmed text.

**What is shown.** One row per task: its `--perturb=` argument and its run id. A submitted
sweep stays on the page while the app is open, with its job id and the command that shows each
task's state on the server (`robustness status` of the profile's coperceive command, for the
sweep's `--out` and run id); a form edit starts a new sweep. The app reads no task state in
a5c; part a5c2 (below) adds it.

## a5c2 in detail

**Per-task status, from the command line's data.** **Refresh task states** calls
`watch_array_tasks` (`src-tauri/src/job_watch.rs`) over the app's read-only SSH runner: the
questions `robustness status` asks, `sacct -j <id> -n -X -P -o JobID,State` then `squeue -h -r
-j <id> -o '%i|%T'`, with the job name and user added after the state so every line's owner is
checked (the array's own job name, the profile's user; any other is refused). The queue wins
for a task both list; a grouped accounting line (`<id>_[1-3%1]`) gives its state to each task
it names that has no line of its own; a task neither lists is unknown, with no word. The app's
`parse_array_task_states` and the Python one (`coperceive/hpc/scheduler.py`) are held to one
vector file, `tests/fixtures/slurm_array_task_states.json`, which both test suites read, and
words are mapped by the one Slurm mapping both already share. A Python test reads the app's
two command strings from `job_watch.rs` and checks that each is the command line's argv,
joined, with only the job name and user added to the output fields and the error stream
dropped, so a flag changed on one side alone fails. The page says a state in the words
`robustness status` prints (`pending`, ..., then `(the scheduler says <word>)` or `(the
scheduler lists no such task)`), and after each refresh it says that command's count line
(`pending 1, running 2`, in its order) in a live region; both are held to that command's
source by web tests. A failed question is a program that gave no answer on both sides: an
ended array is an "Invalid job id specified" to `squeue`, with a nonzero exit, so both readers
list `squeue` as unanswered and keep the accounting's states. The page says only the note
`robustness status` prints after its count line, which is for a silent `sacct` alone; it adds
none for the queue, which fails for every finished sweep. The vector file's `answers` (each
program's output, error stream and exit status, with the states, the unanswered programs and
the printed notes) hold the command line's `SlurmAdapter.array_task_states` with its own runner,
the app's `watch_array_tasks` and the page's notes to the same cases. Nothing is inferred from files or from other tasks, and nothing runs
without the click.

**The results matrix, from the task map.** The cells are the task map coperceive wrote,
read by a5c's strict reader. Each cell's values are read from its one `--perturb=` argument
(`field=value` pairs, coperceive's canonical text); the first field that varies, in
coperceive's order with the seed last, gives the rows, the second the columns, and every
other varied value and the seed are written in the cell. The JSON of per-agent faults is laid
out too, since the page can make such sweeps ([section 14 of the fault studio
note](v02-b1-fault-studio.md#14-make-this-a-sweep-b1d2)). A fault text in any other form is not
laid out: the page says so, and the task table lists every task with its own **Open run** (the
same rule: a completed task only). No value is computed by the app, and none is rounded in a
sweep without per-agent faults.

**Open run.** A completed cell's button calls `open_sweep_cell`: `sweep_array::cell_paths`
refuses any name that is not `<sweep run id>-<10 hex>` of that sweep, then checks the sweep's
`--out`, scenes and raw folder as the viewer's stream checks a path; the run is copied by the
same bounded copy as **Open predictions** (`run_predictions::copy_run`, whose name rule now
also accepts a sweep cell's run id) into the app's own predictions folder for that dataset, and
the viewer opens on it. Its Failures section asks the local server for the run's failure
groups, which are `coperceive eval failures --from-scores` on the copied files. The copy
therefore brings every file that grouping reads: besides `run.json` and each scene's boxes,
scores and match table, each scene's `outcomes.json` (the objects' distances; without it every
distance is unknown and the groups differ from the command's on the cluster) and the run's
`perturbation.json` (its fault, when `run.json` records none). This applies to every Open
predictions copy, not only a sweep's cell. An array task
runs the model only (its run is not scored: no `metrics.json`), and a cell is scored by the
sweep command run once more without the Slurm flags. So the copy also reports whether a copied
scene has `metrics.json` (`run_predictions::copy_run_scored`), and the page says either that
the failure groups are in the Failures section or that the run is not scored yet, with what
to run and that **Open run** copies it again afterwards. Nothing is written on the cluster,
and nothing outside the app's own run folders.

**Submitted sweeps on this computer.** After a submission (or a write that found the sweep
already submitted), the page keeps the request and the plan it showed in the app window's
storage (`coperceive-sweep-arrays`): at most 20, newest first, one per profile and run id; a
damaged entry is left out; when the storage is full the oldest go first, and the page says when
even the new one could not be kept. **Show** puts a kept sweep back on the page; its states are
always asked again, never stored.

**Options.** (a) Read the states by running `robustness status` on the server and parsing its
lines: one more reader of a printed format, and the app could not check each line's owner. (b)
The scheduler's lines, read by one rule in both languages, held by shared vectors. Chosen: (b),
the way the app's job watcher already reads a whole job. For the matrix: (a) parse the
definition the app wrote; (b) read the task map's `--perturb=` text. Chosen: (b), what each
task actually runs, with one producer.

**Plan parity.** `tests/fixtures/plan_parity/sweep_array_cases.json`: a 2 x 2 grid; a hostile
case (space, quotes, `$`, backtick, leading `-`, non-ASCII, own GPU request, two seeds); a
48-value case whose definition is longer than 255 bytes. The Rust test holds `sweep_argv` to
each `app_argv`; `tests/test_sweep_array_app_parity.py` runs `app_argv` and the same sweep typed
in a sweep file and requires the same files and printed lines, `limits_lines` first. A
capsule describes one run, never a whole array, so the cases have no rerun entry
(`rerun_cases.json` says why); a5e holds the rerun of one cell in its own fixture.

## a5d in detail

**The defect.** A cell's run id is a digest of the plugin manifest's SHA-256, the model, the
fault spec, the scenes and the options. When an update of coperceive or of the plugin changes
the manifest file between a finished array and its scoring step (the same command without the
Slurm flags), every run id changes, no finished cell is recognised, and the command ran the
model for every cell on the machine where it was typed. It happened twice in the real
verification (jobs 914016 and 920016): each time a CPU job ran a GPU model until its time
limit, and nothing said why.

`--force` has the same effect with nothing changed. It writes complete runs again, and the
cache does not answer for a run that a task with a checkpoint file brought home: the file
`run.json` names is the copy in the job's scratch folder, which is gone, and its path is one
of the options the cache entry was made with. The array 919167 below has such records.

**The rule** (`_check_recorded_array`, `coperceive/robustness/sweep.py`). Before a scene is
read, the sweep lists the cells that would run here: those without a complete run (a
`boxes.parquet` for every selected scene), and with `--force` every cell. That is the test the
run itself uses to skip a scene. If there are none, no model runs and nothing is checked.
Otherwise the array's record of this run id is read:

- no record: nothing to hold to, as before;
- every such cell is a task of the array: the sweep runs them here, as the user page says it
  does for a run that did not come home, after one `warning:` line that says how many, or that
  `--force` writes them all again and has to go to only score;
- one of them is not a task: refused, exit code 1, nothing read, run or written;
- the record or the task map is damaged: refused with the advice `status` gives.

**What the refusal can say.** The task map holds each task's fault text, so fault values the
array does not have are named. For the rest the record gains `made_from`: the version of
coperceive, the manifest's SHA-256, and a digest of each other part of the run id, one per
model option (digests, because the values hold folders and the record names none). Only parts
whose value differs are named. The format stays version 1: an earlier reader ignores the key,
and `sweep.json`'s `slurm_array` does not repeat it. A record without it (a grid of
experiments, or one written earlier) gives a message that names the fault values if they
differ and always says that the rest is not recorded.

**What is not noticed.** The version of coperceive and the plugin's code are no part of a run
id. After an update that leaves the manifest file as it was, the finished cells are found and
scored with the coperceive that is installed now, without a word; the record's version is
named only in a refusal. The user pages say so, and a test holds it.

**Decisions.**

- *Refuse on which cells?* (a) Whenever the command's cells are not exactly the record's.
  (b) Only when a cell that would run here is not the record's. Chosen: (b). (a) would refuse
  a grid submitted row by row and then scored as one sweep, which is how the real 2 × 2 grid
  ran, although no model runs for it.
- *`--force`?* (a) A plain rerun, as before, with only a warning. (b) Every cell counts as one
  that would run here: refused when it is not the array's, a warning when it is. (c) Refused
  whenever an array is recorded. Chosen: (b). (a) keeps the silent rerun after an update for
  anyone who scores with the words of an array written with `--force`; (c) takes away a rerun
  that was asked for by name. The cost of (b): a grid submitted row by row cannot be forced as
  one sweep, only scored. The line printed after an emission with `--force` now says to score
  without it.
- *A flag that overrides?* None. Options were a flag on the sweep, or the way out the
  neighbouring refusals already give: another `--run-id`, or deleting the record once no task
  waits or runs. A flag could end up in a saved command and bring the silent rerun back; the
  smaller surface is chosen, and a flag can still be added.
- *Never start a model in the scoring step unless asked?* No. A cell of the array whose run
  did not come home still runs here, as documented; the new warning line makes it visible.
- *The per-cell form* writes no record of the sweep, so it cannot be checked; the user page
  says so.

**The neighbours.** `robustness status` and `experiment grid-status` read the records and the
scheduler only and compute no run id, so an update does not affect them. A grid's cells are
named by their experiment id, which does not include the manifest as it is on disk, each task
scores its own run in the job, and no form of `experiment grid` runs a model on the machine
where it is typed: it cannot meet this defect. Emitting a submitted sweep's array again after
an update was already refused. The app has no scoring button: after **Open run** on an
unscored cell the Sweeps page says to run the sweep command once more without the Slurm flags
on the cluster. That is the command that now refuses, in the user's terminal, with the reason;
the page's text stays right and the app is unchanged.

## a5a in detail

### The array script

`robustness sweep --slurm --slurm-array` writes `<out>/.slurm/<run-id>.array.sbatch` by
the same planner as a cell's own script (`plan_sbatch` with an `ArrayJob`). It differs from
a cell's script in exactly these places, held by a line-for-line test:

- `#SBATCH --array=0-<cells-1>%<limit>` and log names `%x-%A_%a` (array job id, task index);
- the job name and file names carry the sweep's run id, not a cell's;
- where a cell's script has `RUN_ID=<its id>`, the array has the lines that read the task's
  run id and arguments from the task map; the `model run` line takes `--run-id "$RUN_ID"`
  and ends in `"${CELL_ARGV[@]}"`; the copy-home paths end in `"$RUN_ID"`;
- `--time` is the longest of the cells' own estimates. Each cell is planned first exactly
  as the per-cell form plans it, so every refusal of that form applies to the array too.

The per-cell form stays the default; a golden test that also passes on the base pins it.

### The task map

`<out>/.slurm/<run-id>.array.tasks.txt`, format `coperceive-array-tasks`, version 1:

```text
coperceive-array-tasks 1
task<TAB>0<TAB><run id of cell 0><TAB>1
--perturb=latency_frames=0,pose_noise_xy=0,seed=0
```

A header line; then per task one line `task`, index, run id, argument count, followed by
that many lines, one argument each, exactly as the run receives it. Rules:

- The writer refuses a value with a line break or another control character, an invalid or
  repeated run id, and a task without arguments. Any other character is allowed.
- The job's shell reads the file with `read -r` only. A line becomes one array element and
  is used inside double quotes. Nothing from the file is evaluated, expanded or split.
- The shell checks the index, the count and the run id against fixed patterns before it
  uses them. A task index outside the map, a missing file, a damaged header, task line,
  number or run id, a missing line, and a start without a task index each stop with a
  message before the scratch folder is made. For a map that is missing, damaged or of
  another array, the message says to delete the record (`<run-id>.array.json`, named by
  its path) once no task of the array is waiting or running, and then to emit the job
  again: while the record holds a job id, the array's files are not written again.
- The Python reader is stricter: it also refuses extra tabs in a task line, indices that
  are not 0, 1, 2, ..., a repeated run id and a control character in an argument. The shell
  would pass those on as data; it never evaluates what it reads.
- An argument is one word (`--perturb=<text>`): a value that starts with `-` stays a value.

### Limits

Three lines are printed before anything is written, and again by a run with `--submit`:
the cells and how many run at once, the time limit per task, and an upper bound (the user
page shows them: `docs/robustness.md`, "One job array").

- Upper bound = cells × time limit per task × what one task holds: the GPUs of its request
  when it asks for one (GPU hours), else its CPUs (CPU hours), rounded up to the next
  hundredth of an hour. It is the most the array can be charged, not an estimate.
- Cells: the existing cap (`--max-cells`, default 64). Running at once: `--slurm-array-limit`,
  default 1, at most 8 (above the cell count: the cell count). Both refusals say what to
  change, and nothing is written.

### Submission and the record

- `--submit` runs `sbatch` on the written script once, only in the array form (the per-cell
  form refuses it). It writes a marker file first and removes it when the record holds the
  job id: if the record cannot be written after `sbatch` has answered, the id is already
  printed, the error says what to do, and the marker stops every later write, submission
  and status for that run id until the user has dealt with the job. The scoring run (the
  sweep without the Slurm flags) stops at it too, before it runs or scores anything: it
  would otherwise run the model itself for every cell that is not home, while the array may
  be queued, and copy a record without the job id into `sweep.json`.
- `<out>/.slurm/<run-id>.array.json` (`coperceive-sweep-array` version 1): the script and the
  task map (relative to `--out`), task count, limit, time limit, and the job id once
  `--submit` has submitted it. An array submitted by hand is neither tracked nor protected.
- Each file is written beside its place and renamed onto it, the task map before the
  script, the record last: a write that fails leaves the earlier file whole.
- A submitted array's files are not replaced (a waiting task reads the map at its start).
  The same sweep is the same tasks, run ids and arguments in order, not the same script
  text: the estimate follows the newest run under `--out` and moves when a cell comes home.
  The same sweep keeps the files and shows the submitted array's own limits; a second
  `--submit` and another sweep under the run id are refused. A single `model run --slurm`
  refuses a run id that ends in `.array`, whose files would be an array's.
- `sweep.json` gains the optional `slurm_array` (the record's fields) when the record's task
  map names exactly the sweep's cells: this array was emitted for these cells, which is not
  proof that a cell ran in it. Format version 1 stays; other documents are unchanged.

### No job spec for the array

*Superseded by [a5e](#a5e-in-detail), which adds the array block this section left open. The
options and the reason it was put off are kept as they were written.*

Every planned job writes a job spec, `<run_id>.job.json`, beside its script (item A1): the
values the script was rendered from, for a capsule that can run it again. The per-cell form
keeps doing so for each cell. The array form writes none, and `plan_sbatch` makes none for
an array plan.

- Options. (a) No job spec for an array. (b) One job spec beside the array's script, holding
  what the tasks share: the format describes one run (`run_id`, one fault spec, the hash of
  a script that runs only that run), so it would name a run directory that does not exist
  and a rerun from it would render a single job, not the array; making it true needs an
  array block in the format, a schema change in both copies. (c) The per-cell job spec of
  every cell: each would hash a per-cell script that never ran, and the array's set of files,
  which a submitted array keeps, would grow by one file per cell.
- Chosen: (a). It is the smallest and it is reversible: nothing reads or writes an array's
  job spec today, so a later part can add an array block to the format and start writing one
  without breaking a file that exists. It follows A1's rule that a job spec is written only
  when the format can hold the job. No line is printed for it, unlike a single job whose
  job spec cannot be written, because an array never has one; the `--slurm-array` help and
  the user page say so, and the array form's printed lines stay as they are.
- Consequence: a run that came from an array has no job spec, so a capsule of it cannot be
  used to run it again. A `<cell>.job.json` left by an earlier per-cell emission of the same
  sweep describes that cell's own script, not the array task that ran; whatever builds a
  capsule from a run folder and its job spec has to tell the two apart (the array's task
  map names the run ids of its tasks).

### Status

`coperceive robustness status --out <out> [--run-id <id>]` asks the scheduler twice, read
only: the accounting (`sacct -j <id> -n -X -P -o JobID,State`) and the queue
(`squeue -h -r -j <id> -o "%i|%T"`); the queue wins for a task both list. Each cell is
printed with its run id as pending, running, completed, failed or cancelled by the one
shared table (`_slurm_state`, which `experiment status` uses too; the desktop app's
`map_slurm_state` lists the same words, and a test holds the two equal: `COMPLETING` is
running, `OUT_OF_MEMORY` failed); any other word, and a task
neither lists, is `unknown` with the scheduler's word beside it. Nothing is inferred from
files or from other tasks. (`sweep status` was not possible as a name: `sweep` takes the
definition as its first word.)

## a5b in detail

Brought up to date on 2026-12-25 against `release/v0.2.0` at `6be9d11`, which has the
experiment commands (A3d) and the version 2 fault spec (A6a, A6b).

- **The grid file** (`coperceive-experiment-grid` version 1, `docs/spec/experiment-grid.md`):
  `experiment` (an experiment file beside the grid file, or the block itself) and `axes`, a
  list of `{name, values}` with `agent` for a per-agent field and `sensor` for
  `sensor_dropout`. Names: `model`, `seed`, the seven fault fields of a sweep, and
  `pose_offset_x|y|z|yaw`, `time_offset_ms`, `sensor_dropout` per agent. Each value is checked
  by the fault spec's own rules when the file is read.
- **Cells.** The product of the axes, the first axis outermost, the values in the file's
  order. A cell is the base experiment with its values: a model value replaces `model.key`
  (another model gets the file name and size of its own checkpoint, no hashes, no
  `model.code` and no `config.base_sha256`; the base's config overrides stay); a fault value
  goes into the fault spec, whose seed is `seeds.fault`. A cell's run id is the grid's run id
  and the 12 hex digits of its experiment id.
- **Planning.** Each cell is planned exactly as `experiment plan` plans it (the `model run`
  argv, `run_arguments`, `prepare_run`, `check_bound`, the check of the config overrides,
  once per model, and the single job's `plan_sbatch`),
  so every refusal of one run holds for each cell; nothing is written until every cell and
  the array are planned. `plan_slurm` was split into `plan_job` (no files) and the write.
- **One array.** The cells must share the header and the staged files (partition, GPU
  request, node features, CPUs, memory, modules, interpreter module, scene and raw file
  lists) and take a checkpoint through the same option; otherwise the grid is refused with
  the two cells and what differs, and the user splits it. This is the risk below, honoured.
  The transient artefacts of every task's model are left out of the copy home (the
  script's rsync filter names them all: model keys and artefact names are manifest names,
  not cell values), so a task copies home what its model's own job would.
- **What differs per cell is data.** With a model axis the run line has no `--model`; each
  task's arguments are `--model=<key>` and `--perturb=<canonical text>`, and, when the
  models take a checkpoint file, that file is one more line of the task map
  (`coperceive-array-tasks 2`; models without one keep version 1). The shell reads it with
  `read -r`, checks it is an absolute path that does not end in `/`, stages it with
  `rsync -a "$CELL_CHECKPOINT" ...`, and the run reads it through
  `--option "checkpoint=$SCRATCH/checkpoints/checkpoint/$CELL_CHECKPOINT_NAME"`. Without a
  model axis the map and the script are version 1, as a sweep's. A model with dependencies
  cannot be on a model axis (its dependency runs and copy lines are its own).
- **Records.** The array's record and status are a5a's (`<run-id>.array.json`,
  `robustness.array`). The grid's record `<out>/<run-id>.grid.json`
  (`coperceive-experiment-grid-record` version 1) holds the base experiment, the axes, and per
  cell its values, run id, model (key, the manifest's `zoo.fusion` and `zoo.method`) and
  experiment, plus `slurm_array` (the record's fields), rewritten with the job id after a
  submission. No path but the array's files, relative to `--out`.
- **Submission** as `experiment submit`: `--submit` asks on a terminal (`--yes` elsewhere),
  refuses a second submission and any cell whose run folder exists, then uses a5a's marker
  protocol. **Status**: `grid-status` prints a5a's status lines with each cell's values.

### a5b decisions

- **Boundary with a6c.** a5b varies per-agent fault fields only through the experiment's
  fault spec (the grid's own axes). The robustness sweep's axes for the per-agent fields,
  the `sweep.json` schema for them, `eval failures` and per-agent time offsets, and the
  capsule's fault field stay a6c's.
- **Agent count is `max_agents`.** It is the fault spec's existing field (the ego included,
  scene order kept); a second name for it would be two spellings of one value.
- **Fusion method is the model axis.** In the zoo a fusion method is a model entry; a
  `fusion` axis is refused with that advice, and the record names each cell's fusion.
- **Communication range is refused, not faked.** The OpenCOOD plugin takes the range from the
  OpenCOOD installation it runs (its datasets module's constant) and declares no option; an
  experiment records no plugin options either, so a cell could not record a range. Options
  were a recorded axis that a plugin must declare (needs a manifest key and an experiment
  field, a format change in two schemas) or the refusal. Chosen: the refusal with the
  reason; reversible.
- **Checkpoints per model by `--checkpoint MODEL=PATH`.** An experiment holds no paths; one
  `--bind option-checkpoint` cannot be every model's file, so with a model axis it is refused.
  In every grid, `--checkpoint` and `--bind option-<option>` for the same model are refused
  together: one of the two values would be dropped.
- **Task map version 2 only when needed.** Options were a second per-task file, a staging
  line in shell code per cell, or one more line per task in the map. Chosen: the map, read
  with `read -r` like every other value; version 1 stays byte-identical for sweeps.
- **No job spec per task** in a5b (as a5a): a5e, below, adds them.
- **The app's arrays (a5c, a5c2) are robustness sweeps.** The app writes and submits a grid
  since [a5g](#a5g-in-detail), below; the command line stays the reference renderer.

## a5e in detail

Written on 2026-12-27. A cell's run could be scored and compared, but its capsule had no job,
and the runs of a grid had to be copied home by hand.

### What a cell's capsule says, and what its rerun gives

- Options. (a) A capsule per cell, whose job is that cell as a single job, with a block that
  names the array it ran in. (b) A capsule of the whole array, whose rerun submits every cell
  again. (c) Both.
- Chosen: (a). A capsule describes one run: one run id, one experiment, one set of results and
  box hashes. An array has many of each, so (b) needs a second document type with its own ids,
  check, summary and app reader. It is not small, and its use, running the grid again, is
  already served by the grid file or the sweep definition, which is short and holds no path.
  (b) stays possible: the block names the array, so a later document could list its cells.
- `repro rerun` of a cell's capsule gives a job that runs that cell with the model command its
  task ran: scenes, options, fault, seed, evaluation and resources. It is a job of its own,
  submits no other cell, and its own job spec has no `array` block. The command and the app's
  page say which task of which array the run was, so nobody takes the new script for the one
  that ran.
- The block is `job.array`: `kind` (`sweep` or `grid`), the sweep's or grid's `run_id`,
  `task_index`, `tasks`, `job_id` (the array's job number) and `script_sha256` (the array's
  script). Names, numbers and a hash: no path, host, account or partition. `job.script_sha256`
  is `null`, because no script of that run alone existed, and `run.scheduler.array_task_id`
  repeats the index, also in a capsule without a job. The capsule check holds them to each
  other.
- To reverse: stop writing the block. A capsule that has one stays readable.

### An optional key in version 2, not a version 3

- Options. (a) A new version of the format. (b) An optional key inside version 2. (c) No
  key, and a line in `unknown` or in a note.
- Chosen: (b). The format's rule is that version 2 may change until v0.2.0 is released, and
  that a key which is left out when it says nothing keeps every earlier file's bytes and ids
  (`eval_preset`, `code.package`, `train` and `training` were added so). A capsule without an
  array is written as before. (c) would let a reader drop the fact.
- An older reader. v0.1.x reads a version 2 file as an envelope only and shows no job. A
  development build of version 2 from before this part refuses a capsule that has the block,
  because the schema takes no unknown key, and says so; it cannot read it and leave the
  array out.
- Both schema copies are the same bytes, and the app checks a capsule with the command line's
  own check before it reads it.
- To reverse: remove the key before the release; after it, that would be version 3.

### Where a task's job spec comes from

- Options. (a) Derive it at export from the array's script, record and task map. (b) One
  `<cell>.job.json` per cell at planning. (c) One file per array at planning, a line per cell.
- (a) fails on what those files do not hold: the scratch template as segments, which option
  names a path, whether the GPU request was the run's own, the estimate, the manifest's hash
  and the commit. Reading them back out of a shell script would be a second, weaker renderer.
- (b) adds a file per cell (up to a thousand) and takes the very names that a sweep planned
  with one script per cell uses, so the two could not be told apart.
- Chosen: (c), `<id>.array.jobs.jsonl`. Planning an array already plans every cell as its own
  job, to refuse what a cell cannot do and to find the slowest limit; the job spec of that
  plan is what is kept, with the array's time limit and the block. There is no second
  renderer. A few kilobytes per cell in one file; the script, the task map and the record keep
  their bytes. The file is written after the script and before the record, and a submitted
  array's file is kept like the others.
- The first line holds the sha256 of the script and of the task map, and a reader refuses a
  file that does not match the ones beside it, or whose lines do not agree with the first.
- **Which array a run belongs to** is asked of the run, not guessed from names: `run.json` now
  records `slurm_array` (the array's job number and the task's index, or `null` in a single
  job). The exporter then takes the job spec only from the array's file, and only when the
  array's record names the same job number and the task at that index has the run's id. A
  `<cell>.job.json` from an earlier per-cell emission is not looked at.
- **A record without a job number, or no record, is refused.** The hashes only tie the file to
  the files beside it, and planning again replaces them all together. The cells' ids do not
  protect either: a grid's do not contain the `--option` values. So the number in the record is
  the only thing that ties the files to a run. Options were to accept such a record (it is the
  state after a submission by hand, but also after the record was deleted and the array
  planned again), or to refuse it. Chosen: refuse. After a submission by hand the user puts the
  number `sbatch` printed into the record, which also protects the files from a later plan. A
  user who deletes the record to use the id again exports the capsules first; the messages that
  offer the deletion for that purpose say so.
- **What `run.json` records is compared too**: the model, the manifest's hash, every option the
  job spec gives as text, the config overrides, the fault spec, the agents and, when the job
  names them, the scenes. A difference is refused. `experiment fetch` applies the same rules
  before it writes a `job.json`.
- **Scoring keeps the answer.** The sweep command without the Slurm flags scores the runs and
  writes each `run.json` again, although it runs no model. Such a command keeps the recorded job
  number, `slurm_array` and scenes, which describe the boxes; otherwise every scored cell would
  look like a run of the scoring process. The checkpoint and environment records stay too, so
  the capsule of a scored cell still names its checkpoint. Before anything is written, `model
  run` compares the settings with the recorded ones and refuses a cell that was made with others
  ([Run records](v02-fix-run-records.md)).
- **Runs made before this part** have no `slurm_array`. When an array beside such a run has a
  task of its id, it cannot be told whether the array or a single job made the run, and the
  exporter refuses to choose; `--allow-no-job-spec` writes the capsule without a job. The
  alternative, to take the array's files when the cell is in the task map, would be right most
  of the time and wrong without a word otherwise.
- **What is left.** A user can put a job number into the record of files that another plan
  wrote: planned, submitted by hand, planned again, and only then the first number entered. A
  second plan that differs in something `run.json` is compared on is still refused. One that
  differs only in the Slurm request, the evaluation flags, the interpreter, or an option that
  the second plan leaves out (it could be the manifest's default) is not noticed. The message that
  asks for the number says to enter it only if the array was not planned again since.
- To reverse: stop writing the file; the exporter then refuses as it does for an old array.

### Fetch for the cells of a grid

- `experiment fetch <grid run id>` reads the grid's own record (which names every cell and its
  experiment) and the status reader of `grid-status`. Without a job number in the record
  (submitted by hand) it asks for `--job-id`; for a run id it does not know it says what to
  pass. Options were a new command, `grid-fetch`, or the same one. Chosen: the same one, since
  what it brings home is the same three blocks per run.
- A task copies its run home to `<out>/<cell run id>/`, so that is the source. The rules for
  files are those of one run (kinds, 256 MiB per file, no link followed). The boxes stay
  behind unless `--predictions` is given: a grid has many runs. The fetch of one run still
  copies them, so its output does not change.
- Only a completed task is copied. A failed one is named with the folder that holds what it
  left, because a partial run among finished cells would be read as a result.
- `job.json` is written by the exporter's rules above. A grid fetched with `--job-id` has no
  number in its record, so its cells come without `job.json` and the command says what to do.
- A run whose `run.json` has no `slurm_array` was made by an earlier coperceive. Options: refuse
  it as the exporter does, or take its results without saying which task it was. Chosen: take
  them, with a warning, `array_task_id` `null` and no `job.json`. The results are the user's
  and nothing false is written. A run made outside Slurm, or by another job, is refused.
- The fetch is repeatable. Options for a file that is already there: refuse the cell as the
  fetch of one run does (then a half-finished grid could be fetched only once), write over it,
  or compare. Chosen: compare. The same bytes are left, a missing file is added, a different
  one leaves the whole cell untouched and is named. Files are moved into place whole.
- The command ends with an error only when a completed cell could not be taken; cells that are
  unfinished or failed are states, not errors of the fetch.
- To reverse: remove the branch in `fetch`; no file format depends on it.

### Both sides

The app is part of a5e: its rerun reads the same job shape, so a cell's job needs no new code
there, only the page's words. `tests/fixtures/plan_parity/array_cell_cases.json` holds a cell
of a sweep with a fault, and a cell of a grid that runs another model than the first cell with
its own options and config overrides. Python plans the real array, holds the kept job spec to
the fixture and compares the command line's rerun with the app's script through the listed
differences; Rust runs the same job spec again in the app and compares the script byte for
byte.

## a5f in detail

**Where scoring runs.** It is one short CPU job. On a login node it would be heavy work: it
reads every scene and matches every box of every frame of every cell in one Python process,
and a missing run would start the model there. Scoring inside the array's own tasks would not
help a sweep that has already run, would change the array's script, and `sweep.json` needs all
cells anyway. `--score-only` closes the way to the model: it applies the test `run_batch`
applies to skip a scene, before anything is written. The job runs the user's own command with
that flag, so there is no second way to score, and a run that only skips finished scenes keeps
its stored job ids. Two scoring jobs would write the same files, so a second submission needs
the scheduler's word that the first has ended; no answer is not that word, and a marker file
stands for a submission whose job id was not recorded.

**What the app reads.** `sweep.json`, at most 4 MiB, and `<run-id>.score.json`, which names the
scoring job. Names are closed, a link is not followed, and a file that is cut short, foreign, of
another version, or about other cells than the task map's shows no number and says why. The
thresholds must follow the config loader's own rules, and a file with more than 64 metrics is
refused before any number is looked at, so a damaged file cannot fill the page. A file that
names a preset must hold that preset's one config, so no other numbers get its name. The
numbers are those of `sweep.json`: scoring one cell again by itself does not change them.
`tests/fixtures/sweep_scores/vectors.json` holds the reader and the command line together: the
document, the protocol lines and the scoring command, which `tests/test_sweep_array_app_parity.py`
runs beside the same sweep typed by hand.

**What a cell says.** Its number with the metric; the criterion, threshold, classes, preset or
config, limits on range and visibility and protocol stand once above the matrix, because they
are the same for every cell. The score threshold is not among them: it sets precision and recall
and does not change a mean average precision. No cell is marked best. The chart under the matrix
came later ([section 15 of the fault studio
note](v02-b1-fault-studio.md#15-the-chart-and-the-studio-on-by-default-b1d2b)).

## a5g in detail

Written on 2026-12-31. A comparison of fusion methods needed a grid file and the command line.

- **What the page takes.** Several models of one plugin, alone or with one fault field and its
  seeds: the matrix has the models as rows and the values as columns. A fusion method is a model
  of the plugin (a5b). Per-agent axes came later, from the viewer's fault studio (b1d2); several
  values in more than one fault field and models that need separate arrays stay on the command
  line.
- **No experiment file.** Options: (a) the app writes two files on the cluster, then runs the
  command; (b) the grid is one JSON word of the command, as a sweep's definition is. Chosen:
  (b): the confirmed command holds everything and no file can change between the two steps. The
  base experiment names the plugin, the first model and the scene selection; every other fact is
  null, because the app has read none.
- **Each model's checkpoint** is typed beside the model and passed as `--checkpoint MODEL=PATH`.
  `model list --json` says which option names it (`checkpoint_option`), so a model that declares
  one cannot be ticked before it is named. Weights that come from another option (`ckpt_root`)
  are the user's to give under the model options, and the model's row says so.
- **Which models fit the dataset.** The page has a scenes folder and not its dataset, so the
  user filters by the training dataset of each model's `zoo` block, and chosen models with
  different ones get a warning. coperceive checks sensors and resources when it writes.
- **The files that were shown.** `--files-sha256` (script, then task map) lets coperceive refuse
  before it submits. It covers their text (paths, resources, number of samples, cells), not the
  list of staged scene files nor what a checkpoint holds: a cell's id has a checkpoint's size only
  for a model other than the base experiment's. A run records the MD5 of the one it loaded, and
  the coperceive commit that ran it, which the hash does not cover either.
- **One request type.** `SweepArrayRequest` gains `models`, `plugin` and `files_sha256`, left
  out when empty, so a saved sweep and its command are unchanged.
- **Scores.** Each task scores its own run, so there is nothing to submit. Options: (a) the app
  pools every cell's `metrics.json`; (b) a command pools them with `eval report`'s functions.
  Chosen: (b): one producer of every number, also for a user of the command line. A cell without
  a whole scored run is named with the reason and never has a number.

## Decisions

- **One renderer.** The array is a form of the existing script: one planner, one set of
  header rules. **The cell is chosen by a data file**: a `case` over cells would put every
  cell's values into shell code, and a `run-cell` command needs the experiment layer.
- **`--submit` on the sweep, for the array form only**, and **one task at a time by
  default**: how a site counts array tasks against a per-user limit is the site's rule.
- **`--slurm-gres`, `--slurm-constraint` and `--plugin-python` on the sweep** (both forms,
  flags only, as `model run`): without them no GPU array can be written where the model's
  environment needs a GPU type or its own interpreter. Scripts without them are unchanged.
- **One mapping of Slurm states.** A task's word maps by the same table as a whole job's
  (`_slurm_state`): an array task is a job allocation of its own with the same state words,
  so nothing calls for a different reading. A word outside the table is `unknown` and shown.

## Risks

- **Scheduler facts.** Seen on a real cluster: each array task has its own `SLURM_JOB_ID`
  (the scratch and results folders depend on it), the `%A_%a` log names, and both status
  questions for tasks that have ended. Still **unverified**: the status lines of waiting and
  running tasks, including the accounting's one line for several waiting tasks
  (`<id>_[2-3%1]`). They follow Slurm's documentation; tests use stand-ins.
- **A task runs the coperceive folder that wrote the job, as it is when the task starts.** An
  update while tasks wait changes what they run; the first real attempt was void for this
  reason. The user page says not to update in between; nothing checks it.
- **All cells share one header.** A sweep's cells differ only in perturbation. Cells over
  models (a5b) stage their own checkpoint (task map version 2); every other header value and
  staged file must be the same, and a grid that needs more is refused (a grid over models
  with different GPU needs is split by the user). Zoo entries of one plugin share their
  resources today, so they can share an array.
- **A task's checkpoint path is read at task start** (as the rest of the map): a file moved
  after the array was submitted stops that task at its `rsync`, with the error in its log.
- **A task map is read at task start.** The script stops on a missing or damaged file, not
  on a well-formed different one: a hand edit is the user's own.
- **A job killed at `--time` loses its run**, as a per-cell job does: the run is copied
  home only after the model returns.

## Real verification (a5d)

Everything here ran on one real Slurm cluster, from 2026-12-23 to 2026-12-26, through the
command line of the part named, on two prepared V2XSet test scenes per run. Every GPU task had
one NVIDIA A40-class GPU, 8 CPU cores and 16 GB. The scores are for checking that the cells
run what they record; they are not benchmark results. The scenes were prepared before LiDAR
intensity was read from the files, so every point had intensity 0 and the scores are not
comparable with runs on scenes prepared now
([what to do](../datasets/opv2v.md#scenes-prepared-before-v020)). The pull requests of the parts
have the commands and the full tables.

Later both models used below, CoBEVT and F-Cooper, ran on one V2XSet test scene prepared both ways,
and both scored lower with intensity 0. The runs of this section were not made again. So:

- **What this section shows:** that each cell ran its own model and fault, that the scoring read
  the right run, and how the scores of one grid compare on that input. The states and every
  "equal" and "byte-identical" do not rest on the intensity.
- **What the scores do not show:** the accuracy of these models on scenes prepared now, which may
  well be higher; or how much a fault costs, or a further agent adds, on such scenes. Do not
  quote them for that.

**The 2 × 2 sweep (a5a).** Pose noise 0 and 0.4 m × latency 0 and 1 frame, one seed, the zoo's
CoBEVT LiDAR model. A job array counts one job per task, so the grid ran as two 2-task arrays
under one run id, one row after the other: 914203 and 914692.

- The limits came first and were the header's: 2 cells, at most 1 at once, 00:20:00 per task,
  0.67 GPU hours at most. The four tasks took about 1 min 45 s to 1 min 50 s of model run each.
- Each task had its own job id, scratch folder and log pair, ran its own cell of the task map
  (144 frames, nothing from the cache) and brought its run home. The two tasks of a row did
  not overlap.
- Row 914692 was submitted with `--submit`: the id was printed, then recorded, and no marker
  stayed. Row 914203 was queued by hand from the written script, so its record has no job id.
- Scoring each row, then the whole grid (jobs 914561, 914787, 914799), ran no model. The rows'
  `sweep.json` have the `slurm_array` block; the grid's has none, because no one array names
  all four cells.

| Latency | Pose noise 0 m: mAP@0.5 / mAP@0.7 | Pose noise 0.4 m: mAP@0.5 / mAP@0.7 |
| --- | --- | --- |
| 0 frames | 0.811 / 0.579 | 0.773 / 0.438 |
| 1 frame | 0.766 / 0.502 | 0.711 / 0.398 |

**The 2 × 2 grid over models (a5b).** Two zoo models (CoBEVT LiDAR, and F-Cooper LiDAR with a
checkpoint trained on OPV2V, so a cross-dataset check) × `max_agents` 2 and 3, as two 2-task
arrays: 917922 and 918559. Each task staged its own checkpoint from the version 2 task map
(the recorded md5 differs between the models and is the same in both rows), ran its own model
and scored it in the job; the four tasks took 1 min 58 s to 2 min 9 s. A second `--submit` was
refused. `grid-status`, read after each array had ended, gave each cell's values and
`completed`. On the scene with three agents both models' boxes and scores rise from
`max_agents` 2 to 3; on the scene with two agents they are the same.

**The app's results side (a5c2, job 919602, CPU only).** The app's own functions, over a local
shell instead of SSH, read the two sweep arrays: task states, scheduler words and notes equal
those of `robustness status`, the matrix lays the four cells out as 2 × 2, and the failure
groups of a copied cell equal the command's. An earlier run (job 919260) had found two
defects: a note about `squeue` under every ended array, and a copy that lacked the files the
failure groups read. Both were fixed in that part, and job 919602 passed after the fixes. An
ended array is "Invalid job id specified" to `squeue`.

**A sweep over one agent's fault (A6, array 919167).** `pose_offset_x` 0 and 1 m on one agent,
version 2 of the fault spec in the task map. Both tasks completed in 2 min 8 s and 2 min 4 s;
the offset was in the pose the model got for that agent in every frame of the faulted cell,
and no other agent's pose changed. The faulted cell again (919671) gave byte-identical boxes.
Job 920092 scored both cells: mAP@0.5 0.673 without the offset and 0.611 with it.

**An array made and scored by a5d (array 921183).** The same two cells again, written, run and
scored by this part's code: both tasks completed in 2 min 18 s. The scoring command found both
cells home and ran no model, and its mAP values equal those of array 919167 to the last digit.
With `--option score_threshold=0.25` added it stopped, ran nothing and named that option (job
921233). For array 919167 itself, whose manifest had changed since, it stopped after 1 s with and
without `--force`, and made no file (job 920954).

**What went wrong.** In the first attempt at the sweep the checkout was updated while a task
waited: the two tasks ran different code, and the scoring step (job 914016) found no cell and
ran the model on a CPU until its limit. The first scoring of the A6 array (job 920016) did the
same after a newer manifest was merged. The first is the user's to avoid (Risks); the silent
rerun is what this part fixes.

**Still not seen on a real scheduler (unverified):**

- `%N` at work: an array with more tasks than N, with the scheduler holding tasks back. The
  two rows with `%1` show it by their run times only; `%2` on 2 tasks limits nothing. A
  4-task array ran on stand-in schedulers only.
- `robustness status`, `grid-status` and the app's states while tasks wait, run, fail or are
  cancelled: every real reading came after the array had ended.
- The same command, and a second `--submit`, while a sweep's array waits (stand-ins only; for
  a grid the second `--submit` was refused on the cluster).
- An array submitted from the app's page over SSH.
- The warning line of a5d on a real array: it would start a model on the machine where it is
  typed; unit tests only.
