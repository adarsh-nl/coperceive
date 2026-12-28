# v0.2 fix: what `run.json` says about a run stays true when the run id is asked for again

Written on 2026-12-27 against `release/v0.2.0` at `f731df1`. It continues [the fix for `--agents`](v02-fix-agents-cache.md).

## The problems

These are in `model run`; each was reproduced by a test before it was fixed, but for another `--model`, which a review found by reading the code. The diagnostics archive and the smoke test have their own sections below.

| Command | What happened |
| --- | --- |
| `--manifest plugin/model.yaml` (a relative path) | The child starts in the work folder, where the plugin's relative folder does not exist: "child exited with code 2". |
| another `--source`, with `--force` | The boxes of the earlier source came from the scene cache. `run.json` did not record the source. |
| another `--option` or `--perturb`, without `--force` | Every scene was skipped, and `run.json` and `perturbation.json` were rewritten with the new values: a clean run recorded as a faulted one. |
| another `--model`, without `--force` | Every scene was skipped, and `run.json` then named a model that had not made the boxes. |
| the same command again | `completed_scenes` became an empty list. |
| `--agents ,` | A local run asked the model for no agent; a job script left the flag out, so the job ran every agent. |

## The manifest path

`load_manifest` stores the absolute path, so every reader of `Manifest.source` gets one. It is `Path.absolute()` and not `resolve()`. With an absolute path to a linked manifest, the plugin's folder is the folder that holds the link; `resolve()` would move it to the linked file's folder and break such a setup. Error messages of `load_manifest` keep the path as it was typed.

## The source

The source gets the rules of the agents: it is recorded in `provenance.source` when it holds for every finished scene, compared before anything is written, and part of what a cached scene is compared on (`run.source`). The name that is used is compared, so naming the first source is the same request as naming none.

A model with one source is an exception. Its boxes can have no other source, so a run without the record is not unknown, and its cache entries do not get the key: every entry on disk stays usable. Every model of the two shipped plugins has one source, so only other plugins could meet this defect.

## Model, options and faults

`run.json` has one model, one set of options and one fault spec for the folder. Three ways to deal with a second set were considered.

| Option | Verdict |
| --- | --- |
| Record settings per scene | Rejected: every reader of `provenance.options` and `provenance.perturbation` would have to change, and a metric over scenes with different faults has no meaning. |
| Run the scenes again without being asked | Rejected: it deletes finished work because of a mistyped flag. |
| Refuse, and name what differs | **Chosen.** This is what the agents and the repair already do. |

What counts as the same request:

- The model has the same key. The options of two models are not compared.
- Options are compared after typing and defaults, so `1` and `1.0` of a float are equal.
- An option that the manifest gained since the run is no difference at its default value. The model is then asked for what it was asked for before. In a local run the changed manifest is refused first; a job script reaches this rule.
- A declared checkpoint is compared by its MD5, not its path. A job records the copy it read in its scratch folder, which is gone afterwards. When path, size and time are as recorded, the file is not read; otherwise it is hashed once per process. A file overwritten in place is another checkpoint.
- A fault spec is compared by its set fields. A job gets the spec as its short text, which keeps six digits of a number, so a recorded spec also matches when it is what that text gives. The run then goes on with the recorded, rounded spec, for the scenes that are left too, so that the one record holds for all of them.

A folder whose `run.json` has no provenance holds boxes that no `model run` wrote. Nothing says how they were made, so a command that names an option or a fault is refused, and one that names none goes on as before, unless the folder holds a `perturbation.json` (below). Every `model run` so far recorded its options, and a fault spec whenever it had one, so an absent spec does mean a clean run. What `run.json` of an earlier version cannot show is that a second command replaced those values; [Runs made before other settings were refused](../models.md#runs-made-before-other-settings-were-refused) says what to do.

A sweep's cells are named by a digest of all of this. A cell without a record is accepted (`RunOptions.run_id_names_request`); one that records something else is refused.

## Scenes that `--force` leaves behind

`--force` with other settings can leave finished scenes as they were: scenes that were not selected, not reached or failed. The record then describes only the scenes that ran. `provenance.scenes_with_other_settings` names the others, and is absent when there are none. A later run without `--force` that would skip such a scene is refused. Dropping `options` from the record, as is done with `agents`, was rejected because readers need it.

## Skipped scenes

`completed_scenes` is every finished scene of the folder, without those that failed in this invocation. When a run only skips scenes, the `checkpoint` and `environment` records are kept as they were: they describe the boxes, also when the file is gone or has changed. What the plugin reported (`eval_noise`, `trained_with_noise`, `loaded_model`, `code_commit`) stays with them when the file is gone, which is normal after a job: its checkpoint was a copy in the scratch folder. When the file is there with other content, the first three are left out, as before. The job number and the job array's task (`slurm_job_id`, `slurm_array`) are kept as well: they name the job that made the boxes.

## The run's own copy of the fault spec

Readers take `<run>/perturbation.json` for the run's fault when `run.json` names none, so a file left behind makes a clean run look faulted. A run without `--perturb` removes it when it uses `--force` or when the folder has no finished scene (a faulted run that was stopped leaves only this file).

A folder with finished scenes, a `run.json` that names no fault and this file is what the old defect left when a clean command skipped the scenes of a faulted run. A forced faulted run that is stopped before its first scene leaves the same, with clean boxes. Nothing tells the two apart, so a clean run without `--force` is refused there. Removing the file was rejected: it is the one sign that the boxes may be faulted, and the record would then call them clean for good. With `--force` on some scenes, the others are named in `scenes_with_other_settings`.

Beside boxes that no `model run` wrote, the file can be all that is known about them. A clean run that keeps those boxes is refused too: its record would say that they are clean, and the same command would then be refused the second time.

## A Slurm job

The job cannot see the scenes in the run folder, and its `run.json` replaces the one there. `check_job_run` therefore checks agents, source, repair, model, options and faults before the script is written, and refuses with `--force` too. A job copies its files over the folder and removes none, so a job without faults is also refused while the folder holds a `perturbation.json`.

## The diagnostics archive

The app wrote the zip in place. A save that was stopped left half an archive under the chosen name, an older archive was gone as soon as the new save began, and a reader that came too early got an incomplete file, as a macOS test once did. `save_zip_in` now writes `.coperceive-diagnostics-<process>-<number>.partial` in the same folder and renames it when the archive is finished. The content and its redaction are unchanged.

- Every save makes a new partial file, never an existing one, so two saves at the same time cannot mix.
- A save that fails removes its partial file and leaves an older archive as it was. A killed app leaves the hidden partial file behind; nothing removes it later.
- When the chosen name is a link to a file, the linked file is replaced and the link stays; the partial file is then in the linked file's folder. A link to nothing is replaced by the archive.

## The smoke test's folder

`test_smoke_test_sh_failing_run_leaves_no_temp_folder` compared all `coperceive-desktop-smoke-*` folders in `/tmp` before and after its run, so another run of the same script at the same time could fail it. The stand-in interpreter of the test now writes down the folder that its own run made, and the test asks whether that one is gone. `scripts/desktop/smoke_test.sh` is unchanged.

## Known limits

- `--raw-root`, `--media-root` and `--artifacts` are not compared.
- Sweep arrays and `experiment grid` are not checked when they are planned; scoring a sweep checks what came home.
- `scenes_with_other_settings` is read by `model run` only. `eval run`, the viewer and `repro export` still take the record for every scene of the folder.
- A folder that an earlier version recorded wrongly is recognised only when a clean command came after a faulted one, by the file above.
- A job runs the rounded value of a fault with more than six digits. When it writes into a folder whose scenes a local run made with the full value, its record names the rounded one for them too.
- A rerun that skips every scene still rewrites `git_commit`, `gpu`, `timings` and `dependencies`.
