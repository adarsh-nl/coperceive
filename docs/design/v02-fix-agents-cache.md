# v0.2 fix: a rerun with other `--agents` never returns the earlier agents' boxes

Written on 2026-12-26 against `release/v0.2.0` at `5784e6e`.

## The problem

`coperceive model run --agents a,b` runs a model for some agents of a scene. The list was not part of what a cached scene is compared on, was not checked against the run already in the folder, and was not written to `run.json`. A second command with the same `--out` and `--run-id` and another list therefore

- with `--force`, got the earlier agents' boxes from the scene cache (`cache_hits: 1`, `frames_run: 0`);
- without `--force`, reported the scenes as already written;
- left no record from which the mistake could be seen.

## What a cached scene is compared on

| Option | Verdict |
| --- | --- |
| The list as typed (or null) | Rejected: naming every agent asks the model the same as naming none, and the two would not match. A scene that gained an agent since would still match null. |
| The agents the scene is run for, in scene order | **Chosen.** This is what the child receives in `configure.agents`. |
| A new path level per list | Rejected: it changes the documented cache location and lets the cache grow with every list. |

The agents go into the entry's `options` object under `run.agents`. An option name cannot contain a dot, so a model's own `agents` option does not collide. An earlier coperceive that reads a new entry sees options that differ and ignores it; a separate field would have been skipped silently and the entry used.

Entries already on disk have no `run.agents` and are never used. They cannot be told apart safely: the agents of the stored boxes are only those with a detection, and a fused model reports the ego alone. A rerun costs time once; a wrong answer costs trust.

## What the run record says

`provenance.agents` is the list asked for, sorted and each id once, or null for the model's own choice. It is written only when it holds for every finished scene in the folder. With `--force` it can stop holding: scenes that were not selected, not reached yet, or failed keep the boxes of the earlier list. The key is then absent, as in a record of an earlier version, and absent reads as unknown. Recording the new list there would let the next command take those scenes as its own.

## A run id that exists, without `--force`

| Folder | Asked | Result |
| --- | --- | --- |
| same agents | the same | goes on, finished scenes skipped |
| records other agents | anything else | refused; the message names both lists and `--force` or another `--run-id` |
| unknown | `--agents ...` | refused |
| unknown | no `--agents` | goes on with a warning; the record stays without `agents` |
| no finished scene | anything | goes on |

The row of an unknown folder without `--agents` could also be refused. It is not, because nearly every run made before this fix was made without `--agents` (the desktop app and `eval contribution plan` never pass it), and a refusal would make each of them run again only to be resumed. The warning says when `--force` is needed.

A sweep cell without the record counts as made with the sweep's agents, because they are in the digest of its run id. A list that the cell does record is compared like any other: a cell is a plain run, so `model run` can write it again under its run id with other agents. One case is not told apart: a cell of which `model run --force` rewrote only some scenes has no record either, and reads like a cell of an earlier version; the sweep then records its own list for it. `--force` on the sweep runs such a cell again.

## A Slurm job into a run folder that exists

The job runs in an empty scratch folder and copies its `run.json` over the one in the run folder. It cannot see the scenes that are already there, so the check inside `run_batch` cannot catch other agents, and the new record would claim the old scenes for its own list. `plan_slurm` therefore makes the check on `<out>/<run_id>` before anything is written (`check_job_agents`), for `model run --slurm`, `experiment plan` and `experiment submit`.

| Option for `--slurm --force` with other agents | Verdict |
| --- | --- |
| Allow | Rejected: the scenes the job does not run would be recorded with its agents. |
| Allow when the job runs every finished scene | Rejected: a scene that fails in the job keeps its earlier boxes, and the record would still claim them. |
| Refuse | **Chosen.** It costs another `--run-id`, or moving the folder away. |

A job without `--agents` into a folder that does not record its agents is planned with a warning, for the reason given above. Unlike a local run it cannot leave the record out, and the warning says so.

Known limits: a job that is still queued has made no run folder, so a second job with the same run id and other agents is not noticed. Sweep jobs and arrays are not checked when they are planned: each list has its own run ids, and scoring the sweep checks what came home. `experiment grid` is not checked either: its jobs never have `--agents`, and `--submit` refuses a cell folder that exists.

## Who else passes agents

| Caller | Could it get the wrong boxes? |
| --- | --- |
| `robustness sweep` | No. The list is in the digest of each cell's run id, so each list has its own folder and cache. A cell of an earlier version is therefore accepted without the record (`RunOptions.run_id_names_agents`), and an earlier sweep can still be scored. |
| `eval contribution` | Not by its own commands, which never pass `--agents`. A clean run that had met the defect could be compared without a refusal. The plan and the report now refuse a clean run that records a list, and the report a leave-one-out run that does. A run without the record is taken as the model's own choice, and one note names it. |
| `model run --slurm`, sweep jobs and arrays | Not in the job: it writes into its own empty scratch folder. The run copied home, with its cache, could meet it in a later command on the same run id, and a job of some scenes left the others with an earlier list's boxes. The job is now refused (above). |
| Capsule and `repro rerun` | No. The capsule's job holds the list, and a rerun is a job of its own, in an empty scratch folder; submitting it into a run folder that exists is refused. |
| Desktop app, `experiment` commands | No. They never pass `--agents` (an agent count is the fault spec's or the model's `max_agents`), and each run gets its own run id. |
| A model's `depends_on` run | No. It always runs for every agent. |
| `model check`, `robustness preview` | No. Neither has a run cache. |

`<run>/perturbed/<scene>/repair.json` of a cached scene is now also removed when the run that wrote it had other agents, since its corrections would describe other boxes.
