# Repro card

A repro card is one small JSON file that says what a coperceive run was, so someone else can repeat it on their own cluster. It is the file behind **Show capsule** in Run history and Job watch and behind `coperceive repro export`.

The machine-readable contract is [`repro-card.schema.json`](repro-card.schema.json) (`schema_version` 1). This page is the meaning of the fields. `schema_version` 2, the capsule, adds the blocks a rerun needs; it is described in [Version 2: the capsule](#version-2-the-capsule). `coperceive repro rerun` plans the cluster job of a capsule again; see [Running a capsule's job again](#running-a-capsules-job-again). Cards are not signed and are not uploaded; export writes a local file only.

## Envelope

| Field | Meaning |
| --- | --- |
| `schema` | Always `coperceive-repro-card`. |
| `schema_version` | `1` for this document. A later version may add fields. `coperceive repro check` validates versions 1 and 2 against their schemas. A higher integer version is accepted as an envelope (name, id, created time) and is still scanned for secrets and absolute paths; fields this version does not know are left untouched. |
| `id` | `card-` plus 12 hex digits. Identifies this export, not the run. |
| `created_utc` | When the card was written, UTC, `YYYY-MM-DDTHH:MM:SSZ`. |
| `unknown` | Dotted field names that could not be filled. A missing fact is `null` and listed here. The card never invents a value. |

`perturbation` is `null` when the run has no perturbation spec. That absence is not listed in `unknown`. The same is true of `pipeline_report` when the pipeline wrote no free-form report.

## What was run

`coperceive` is the version of coperceive that wrote the card (`version`) and, when this checkout is a git repository, its `git_commit` (40 hex digits).

`dataset` is `id`, `version`, and `manifest_sha256` of a `dataset.json` object sitting next to the scenes (`{"id", "version"}`). The hash is the sha256 of that file's bytes. Without the file the three fields are `null`.

`split` is the split's file name (never its directory), `scene_ids` in the run, and `split_file_sha256` when the split is a file whose sha256 was recorded. Scene ids come from the evaluated scenes, from `predictions.jsonl`, or from a split file that lists one scene id per line.

`pipeline` is the pipeline name, the sha256 of the `coperceive-pipeline.json` registration (ADR 0015 §3c), and `arguments`: one entry per flag with `name`, `role` (`checkpoint`, `test_data`, `config`, `output`, `other`, or `null` when the registration did not say), and `value`. Path values are stored with a `paths` entry, not as a site path. A bool flag that was passed is `true`.

`checkpoint` is `file_name`, `sha256`, and `size_bytes`. The file name is the last path segment. The absolute path is never stored. A digest that is only an md5 (as in some model-plugin provenance) is not copied into `sha256`.

`code.git_commit` is the commit recorded on the run (`run.json` `provenance.git_commit`) when that value is 40 hex digits. It is not guessed from the coperceive checkout.

`resources` is what the job asked the scheduler for: `gpus` (the GRES string), `time`, and `memory`, as plain text. Values that were not recorded stay `null`.

## Paths

`paths` is a list of `{role, relative}`. `role` is `data_roots`, `code_roots`, or `results_root`: the profile root the path sits under (ADR 0015). `relative` has no leading slash and no `..` segment. A path that is not under one of those roots is omitted. The card then keeps the file name only where a name is required (the checkpoint) and lists the path field in `unknown`.

## Environment

`environment` is what the job wrote to `environment.json` in the run directory, filled in with the modules or container digest declared on the profile when the file does not carry them.

| Field | Meaning |
| --- | --- |
| `python` | `python -V` style version (`3.12.1`). |
| `key_packages` | Versions of a fixed set of libraries when they are installed (`numpy`, `pyarrow`, `torch`, `pillow`, `pyyaml`). |
| `pip_freeze_sha256` | sha256 of `pip freeze` output. The freeze text itself is not stored: it can contain file URLs. |
| `modules` | Module names declared on the profile or reported by the job (`LOADEDMODULES`). |
| `container_image_digest` | A `sha256:…` digest. An image path is not a digest and is not copied. |
| `cuda`, `driver` | From `nvidia-smi` on the compute node, when that command exists. |

The job script writes `environment.json` with `python3 - <<'PY'` (a fixed program, no interpolated secrets) before the pipeline command. A failure to write the file does not fail the job. The desktop reads the file back with the same bounded read it uses for other run outputs. No environment variable values are copied except the module list and a container digest that already looks like `sha256:`.

## Scores

`metrics` is the authoritative score. It is present only when `coperceive eval run` wrote `metrics.json` (ADR 0015 §3d, ADR 0010). The shape is:

```json
{
  "source": "coperceive eval run",
  "authoritative": true,
  "by_scene": {
    "<scene_id>": "<the metrics.json object, unchanged>"
  }
}
```

`by_scene.<scene_id>` is the file `coperceive eval run` wrote for that scene. A card check compares those objects to the files when a predictions root is available. There is no second scoring pass.

`predictions_sha256` is the sha256 of the bytes of `predictions.jsonl`. When that file is not on the machine that builds the card but a `predictions.sha256` sidecar (one hex line) was recorded, the sidecar is used and `unknown` does not list the field. When neither exists the field is `null`.

`pipeline_report` is the pipeline's own `metrics.json` when it is not the eval file. It is always labelled:

```json
{
  "authoritative": false,
  "label": "Pipeline report. Not the coperceive score.",
  "content": {}
}
```

The app may display `content`. It is not the score.

## Perturbation

When a run records a perturbation spec, the card carries it on `perturbation`. The spec is read from `run.json` `provenance.perturbation` when that value is an object, otherwise from `<run>/perturbation.json`. This matches the field draft PR #94 adds; the card does not require that code. Secrets inside the object are removed. When both are missing, `perturbation` is `null`.

## What a card must not contain

No token, password, key, cookie, or other credential. No environment-variable dump. No username, no hostname, no absolute path, no `~` path. `coperceive repro export` drops secret-shaped keys, replaces token-shaped values with `null`, and rewrites or drops paths before it writes the file. `coperceive repro check` fails if any of those remain.

A path also counts when it starts inside a value, as in `checkpoint=/data/lab/a.pth`, `root=~/weights`, `note="/srv/lab/x"`, `a=/x,b=/y`, `(/x)`, `file:///x`, `C:\x` or `\\server\share\x`. A path starts only at the start of the value or right after `=`, `:`, white space, a quote, a comma or an opening bracket (`(`, `[`, `{`); there a `/`, a `~/`, a `~name/`, a drive letter with `:\` or `:/`, or `\\name\` starts one. Such a value is dropped (`null`, listed in `unknown`) and the check reports it. A `/` after any other character starts no path (`km/h`, `1/2`, `v1.2/x`, `data_/x`, `(a+b)/2`, `50%/50%`, `[redacted]/x`, `<path>/x`), and neither does a `/` that white space, a quote or the end of the value follows (`a / b`). A `/` after white space does start one, so `IoU 0.5 /0.7` is dropped too. A URL with a scheme other than `file` (`https://host/o/r.git`) is not a filesystem path: its host name is redacted as before and the rest is kept. A URL runs from its scheme to the next white space, quote or comma, so a path after one of those is still found (`url=https://host/x,root=/data/lab` is dropped). This is a limit of the rule: a path inside the URL itself, in its parameters or its query, is not looked for, so `url=https://host/x;root=/data/lab`, `url=https://host/x?root=/data/lab` and `url=https://host/x?a=1&root=/data/lab` are kept, with only a host name redacted. That includes a home folder of another account in that place, with its account name; the account name and home folder of the machine that exports are still found anywhere in a value. The bundle exporter's stricter text rules do rewrite such a path, so in a bundle a version 1 card loses it and a capsule that holds one is refused, naming the field (see [A capsule in a bundle](#a-capsule-in-a-bundle)). The values `repro export` keeps always pass the check.

## Version 2: the capsule

A capsule is a repro card with `schema_version` 2. It keeps every version 1 field and adds four blocks: `experiment` (what was asked for), `run` (what happened), `job` (the cluster job, written so the same job script can be made again) and `results` (the pooled scores). It holds no data and no weights. The contract is [`repro-card-v2.schema.json`](repro-card-v2.schema.json). It is strict: a key the schema does not name is refused.

`coperceive repro export` writes version 1 unless it is given `--capsule`; with it, it writes a capsule of a finished run (see [Exporting a capsule](#exporting-a-capsule)). The `job` block is written first, at planning time: `coperceive model run --slurm` writes it beside the job script as a job spec (see [The job spec file](#the-job-spec-file)). `coperceive experiment fetch` writes the `run` block of a fetched run as `run-record.json` ([Run an experiment on a cluster](../guides/experiments.md)). `coperceive repro check` and opening a bundle check a version 2 card against the version 2 schema, and then check the rules the schema cannot state (see [What the check adds to the schema](#what-the-check-adds-to-the-schema)). The four blocks can also be checked alone, for example a job spec saved beside a job script (`validate_experiment`, `validate_run`, `validate_job` and `validate_results` in `coperceive/repro/schema.py`). Checked alone, a job spec must be the job object: `null` is accepted only as the `job` of a card.

### Version 1 fields in a capsule

Every version 1 field is still required and still means what this page says above, so a reader that knows version 1 finds the same facts in the same places. Three things differ:

- `checkpoint` may carry `md5`, the digest a model plugin records. It is never copied into `sha256`. The key is optional here and required in `experiment.checkpoint`.
- `metrics.by_scene` may be left out when `results.summary` is present. A capsule for a whole test split then stays small.
- `checkpoint.file_name` and `paths[].relative` follow the stricter rules under [What a capsule must never contain](#what-a-capsule-must-never-contain).

### Ids

A capsule's `id` and its `experiment.id` come from the content. `experiment.id` depends only on the `experiment` block. The block holds no path and no machine name, but it holds hashes of files: the dataset file, the scenes listing, the plugin manifest, the base config, the checkpoint. Two sites get the same `experiment.id` only when every one of those hashes is equal, and a plugin manifest, for example, may name a site's own interpreter. Equal ids across two sites are unverified: nobody has yet computed the id of one experiment on two machines. `id` is the same when the same run is exported twice by the same coperceive against the same profile roots; it changes when anything in the card changes.

- Canonical JSON is the text Python's `json.dumps(value, sort_keys=True, separators=(",", ":"))` writes, encoded as UTF-8. It is the rule `evaluation.json` already uses for `config_sha256`. The exact text is part of an id: `64` and `64.0` give different ids, a float is written the way Python's `repr` writes it, and a character outside ASCII is written as a `\uXXXX` escape. A reader written in another language, or a capsule saved again by one, has to produce the same text to check an id.
- `experiment.id` is `exp-` plus the first 12 hex digits of the sha256 of the canonical JSON of the `experiment` object without its `id`.
- `id` is `card-` plus the first 12 hex digits of the sha256 of the canonical JSON of the whole card without `id` and `created_utc`.

A capsule holds JSON values only. Python reads and writes `NaN` and `Infinity` as numbers, but they are not JSON, no other reader accepts them, and they have no canonical text. So the check refuses a capsule, or one of its blocks, that holds a number that is not finite, wherever it is, also inside `metrics.by_scene` or `experiment.fault`. Version 1 cards are checked as before.

A version 1 `id` identifies one export; a version 2 `id` identifies the content. The schema checks the shape of an id, not its value. `coperceive repro check` computes both ids again and refuses a capsule whose `id` or `experiment.id` is not the one its content gives, so a capsule that was edited by hand no longer checks out.

### `experiment`

| Field | Meaning |
| --- | --- |
| `dataset` | `id` and `version` of the dataset, the sha256 of its `dataset.json` (`manifest_sha256`) and the `adapter` that read it. |
| `split` | `name`, the number of scenes (`scene_count`), the scene ids or `null`, `scene_ids_sha256` (the sha256 of the sorted scene ids as UTF-8 text, one per line, each followed by a line feed; half of a surrogate pair, which a JSON file can hold although it is not text, is hashed as the three bytes the same encoding rule gives for it), and `listing_sha256` (a hash of the scenes folder's file listing, when one was recorded). A capsule can leave `scene_ids` out and keep the two hashes, for a dataset whose scene names should not be shared. |
| `model` | The plugin (`plugin`, `plugin_version`), the model `key`, the sha256 of the plugin manifest, and `code`: where the model's code came from, or `null`. |
| `model.code` | `{forge, owner, name, commit}`. `forge` is a short name such as `github`, never a host name. `owner` and `name` are letters, digits, `_` and `-`; a repository whose owner or name has a dot or a slash cannot be written here and stays `null`. `commit` is 40 hex digits. No URL is stored. `package` is optional: for a codebase registered with `coperceive model clone`, the top-level Python package it is imported as (letters, digits and `_`, no dot). A capsule written without it keeps its JSON and its ids. The exporter reads all of it from the run's `code_dir` and `code_package` options, only when the folder's commit is the `code_commit` the worker reported; otherwise the field is `null` and listed in `unknown`. `package` is left out when the run did not name one. The folder itself is never written. |
| `checkpoint` | `file_name`, `sha256`, `md5`, `size_bytes`, all four required. Never a path. |
| `config` | `base_sha256` of the model's base config, and `overrides` in the order they are applied. Each override is `{path, value}`: `path` is the list of keys from the top of the config (`["model", "args", "max_cav"]`), `value` is a scalar or a list. |
| `eval` | `preset` (`{id, sha256}` or `null`), `protocol` (`default`, `legacy` or `null`) and the `config_sha256` the scoring recorded. |
| `fault` | The perturbation spec as the run recorded it, or `null`. |
| `seeds` | `fault`: the seed of the fault spec, or `null`. `model`: one line that states the plugin's own seeding rule. It is a fact about the plugin version, not a value a user sets. |
| `train` | Only in an experiment that trains a model (`coperceive experiment train`); left out of one that evaluates, so an experiment written without it keeps its JSON and its id. `epochs` (all epochs, finished ones included, at least 1, or `null` for the training config's own number), `seed` (0 to 4294967295, or `null`) and `resume` (`true` when the training continues from the checkpoint the `checkpoint` block names). A training's `config.overrides` are its `--override` values (a section and a key below it; a number, `true` or `false`) and `config.base_sha256` the hash of its training config; in an evaluation both speak of the config inside the checkpoint. |

### `run`

| Field | Meaning |
| --- | --- |
| `run_id`, `status` | The run's id and `complete`, `partial` or `failed`. |
| `started_utc`, `ended_utc` | As `created_utc`. |
| `scheduler` | `kind` is `slurm` or `local`. `job_id` is the scheduler's job number as digits, `array_task_id` the task of a job array. |
| `hardware.gpu` | The GPU model name, in general terms. The name of the machine is never stored. |
| `code` | `coperceive_commit`: the commit of the coperceive code that made the run, as the run recorded it (`provenance.coperceive_commit`, see [Model plugin](model-plugin.md)), or `null` and listed in `unknown`: a run of a package that was not installed from a git address, or of a coperceive that did not record it. `coperceive_changed`: `true` when that code had changes that are not in the commit, `false` when it had none; the key is left out when that is not known, and listed in `unknown` when the commit is known. `plugin_commit`: the commit the plugin reported. |
| `counts` | `scenes`, `frames_run`, `cache_hits`, `boxes_written`. A rerun that proves anything has `cache_hits` 0 and `frames_run` above 0. |
| `timings` | Seconds: `staging_s`, `conversion_s`, `inference_s`, `per_sample_s` and `wall_s`, each a number or `null`. No other key is accepted. A timing that a plugin reports under a name of its own is left out, because that name would be a JSON key the plugin chose. |
| `outputs.boxes` | One `{scene_id, sha256, rows}` per scene: the sha256 of that scene's `boxes.parquet` and its row count. `null` when the files were not hashed. |
| `eval_noise`, `trained_with_noise` | What the plugin reported (see [Model plugin](model-plugin.md)). `trained_with_noise` is a list of `{name, value}` rows. A plugin that reported nothing leaves the field `null` and listed in `unknown`. A plugin that reported that the checkpoint states nothing leaves `trained_with_noise` `null` and not listed. |
| `loaded_model` | The model the plugin says it loaded from the checkpoint (`provenance.loaded_model`; for an OpenCOOD checkpoint, the model its config names), or `null` when the plugin did not say; `repro export --capsule` then lists it in `unknown`, as it does for the two fields above. A model key is only a label, so this is where a run under the wrong key shows. |
| `training` | Only in the record of a training run (`coperceive experiment fetch` of a training); left out otherwise. `metric` and `better` are the plugin's validation rule; `checkpoints` lists each checkpoint file of the run folder by epoch, `{epoch, file_name, size_bytes, validation}`, where `epoch` is the number in the file name as the plugin writes it (0 included), with the validation value the curve file holds for that epoch or `null`; `best` is the checkpoint the plugin's rule chooses, or `null` when none can be; `files` are the run folder's files the plugin packages with a checkpoint, `{file_name, sha256}`; `curve` is the curve file's `sha256` with its `train_points` and `validation_points`, or `null` without a curve file. The status of such a record is `complete` for a completed job that wrote at least one checkpoint, `partial` for a job that ended otherwise after writing one, and `failed` for a training that wrote none, however its job ended. In such a record `counts`, `timings`, `outputs.boxes`, `hardware.gpu`, `code.plugin_commit` and the noise fields are `null`: a training does not record them. `code` says which coperceive trained, from the run folder's `coperceive-code.json`; when the folder was continued by a coperceive at another commit, or its training was resumed from a checkpoint of another run folder that was trained at another commit or says none, no one commit made it and the value is `null`. The training's data folders have no fingerprint. |

### `job` and its bindings

`job` is `null` when no job was recorded, for example a run on this machine or an older run. Such a capsule describes a run but cannot make its job script again. The command line records a job (`coperceive model run --slurm` and `coperceive robustness sweep --slurm`), and so does the desktop app for each built-in model run it submits (renderer `app`, see [The job spec file](#the-job-spec-file)). A run that has no job spec, such as one an earlier version of the app submitted, gets a capsule with `job` `null`; it is exported with `--allow-no-job-spec` (see [Exporting a capsule](#exporting-a-capsule)). A run made with `--repair` gets none without its job spec.

| Field | Meaning |
| --- | --- |
| `kind` | `model-run`: a `coperceive model run` job. |
| `renderer` | `name` is `cli` or `app`: which side wrote the job script. The CLI is the reference (ADR 0021). For `cli`, `coperceive_commit` is the commit of the tree that wrote the script. For `app`, it is the commit of the cluster's coperceive tree that the job runs, read when the plan is saved; the app's own version is not recorded. `null` when that tree is not a git checkout. |
| `run_id`, `model` | The run id and the key of the model that was planned. The CLI always writes the key, also when `--model` was left out because the plugin has one model. |
| `scene_ids`, `agents`, `source` | The selection, as given. `null` means the flag was not given. |
| `options` | The model options in the order given, each `{name, value}`. `value` is the option's text, or `{"binding": "<name>"}` when the option names a file or a folder. An option name has at most 64 characters and a binding name at most 128, so `option-<name>` always fits. |
| `flags` | `evaluate`, `eval_protocol`, `cache`, `hash_inputs`, `auto_dependencies`, `force`, `frame_timeout_s`, `run_timeout_s`, and `eval_preset` when one was given. `force` is true when the job was planned with `--force`, which writes over a run that already exists. It is recorded because it is part of the job script. `eval_preset` is the evaluation preset of `--eval-preset`, which the scoring step of the script names; the key is left out when the job has none, so a job spec written before the key existed keeps its bytes and its ids. `capture` is there only for a job planned with `--capture-features`: `{"max_bytes": <bytes>}` for `--capture-max-bytes`, or `{"max_bytes": null}` for the default budget; it is left out otherwise, for the same reason. |
| `perturbation` | The canonical text of the fault spec the job was given, or `null`: the `key=value` text of a version 1 spec, or the one-line JSON of a version 2 spec, exactly as the job script passes it to `--perturb`. Its rule is the rule for free text with one exception, see below. |
| `slurm` | `job_name`, `partition`, `gres`, `constraint`, `cpus`, `mem_gb`, `time`, `modules`, `interpreter_module`, `scratch_template`: the resolved values of the job header. `time` is pinned as `HH:MM:SS` or `D-HH:MM:SS`; it is not estimated again. `own_gres` and `own_constraint` are `true` when the run passed its own GPU request or node features (`--slurm-gres`, `--slurm-constraint` or their environment variables) and `false` when the value is the model manifest's: the script's header carries one comment line for each value the run set itself, also when it equals the manifest's, so the value alone does not say whether the line is there. `estimate` is what the script's opening comment says that limit was computed from (see below). |
| `script_sha256` | The sha256 of the job script that was written. `null` for a task of a job array: no script of that run alone was written. |
| `array` | Only for a run that was one task of a job array; the key is left out for every other job, so their job specs keep their bytes and ids. `kind` is `sweep` (a robustness sweep) or `grid` (a grid of experiments) and `run_id` is that sweep's or grid's run id, `task_index` the task, counted from 0, `tasks` how many the array had, `job_id` the array's job number (`null` until a run is matched to it), and `script_sha256` the sha256 of the array's script, the one that ran. Every other field of `job` plans this one run, as a job of its own. |
| `repair` | Only for a job planned with `--repair`; the key is left out for every other job, so their job specs keep their bytes and ids. `name` is the method and `version` its version when the job was planned. `options` is every option of the method as it checked them, defaults included, one `{name, value}` per option in name order: with `name` and `version`, what `run.json` records as `provenance.repair`. `given` is the options of `--repair-option` in the order of the command, so a rerun writes the same words. The values follow the rule for free text. The `experiment` block does not name the repair, so a run with one and a run without it can have the same `experiment.id`: compare `job.repair` too. |

`slurm.scratch_template` is a list of path segments with the leading `/` implied: `["scratch", "$USER", "$SLURM_JOB_ID"]` stands for `/scratch/$USER/$SLURM_JOB_ID`. It is a list because a string that starts with `/` is an absolute path to every reader's leak scan.

A job spec is written only when every value of the job fits the schema. For the scratch template that means: it starts with `/` and has no empty segment and no `.` segment (so no doubled `/` and no `/` at the end). The job script accepts other templates, for example one without the leading `/`. Recording such a template as segments would make a rerun use, and clean up, a different folder, so planning then says which value does not fit and writes no job spec, and a capsule of that run has `job` `null`.

`slurm.estimate` is `{samples, models}`. The job script opens with a comment that says where `--time` came from: the number of samples, and for each model the job runs the seconds for staging, for conversion and for one sample. Those seconds are the plugin manifest's own, or the timings of the newest earlier run of that model under `--out`, so the same command gives another comment once such a run exists. The comment is part of the script and of `script_sha256`, so the job spec records what it was written from:

- `samples` is the number of samples the plan counted in the selected scenes.
- `models` has one entry for each model the job runs, in the order it runs them (a model's dependencies come first): `model` is its key, `source` is `manifest` or `earlier-run`, and `staging_s`, `conversion_s` and `per_sample_s` are the seconds that model adds. The comment's totals are their sums in that order.

`time` stays the limit itself. A rerun writes the comment from `estimate` and the limit from `time`, and computes neither again.

`bindings` lists every path the plan was given: the folders and files named on the command line, and the coperceive tree. A capsule never stores the path. Each binding is `{name, kind, role, relative, file_name, sha256}`:

- `kind` is `file`, `dir` or `interpreter`.
- `role` and `relative` say where the path sits under a profile root (`data_roots`, `code_roots`, `results_root`), as in `paths`. Planning knows no profile, so in a job spec file both are always `null`; whatever builds a capsule with a profile at hand fills them. For a path under no profile root both stay `null`.
- `file_name` is the last segment of a file's path. `sha256` is the file's hash, or the listing hash of a scenes folder.

A path that is written inside the plugin manifest is not an input of the plan and has no binding of its own. The one case today is a checkpoint option whose value is the manifest's default: the job stages that file, and what names it is the manifest, which is the `manifest` binding with its hash.

Whoever reruns the job says where each name is on their cluster. A binding with a `sha256` can be checked before anything is submitted. A name is lower-case letters, digits, `_` and `-`, with no dot: a dotted name such as `option.net` looks like a host name. A name appears once in `bindings`.

| Binding | Kind | What it stands for |
| --- | --- | --- |
| `manifest` | file | The plugin manifest (`--manifest`). |
| `scenes` | dir | The scenes folder (`--scenes`). |
| `out` | dir | The predictions root (`--out`). |
| `python` | interpreter | The interpreter the job runs (`--slurm-python`). |
| `logs`, `results` | dir | The Slurm log folder and the per-job results root (`--slurm-logs`, `--slurm-results`). |
| `coperceive` | dir | The coperceive tree the job puts on `PYTHONPATH`. `renderer.coperceive_commit` is its commit, for both renderers. |
| `raw` | dir | `--raw-root`, when it was given. |
| `media-<n>` | dir | The `--media-root` folders in the order given. `media-1` is the first. |
| `artifacts` | dir | `--artifacts`, when it was given. |
| `eval_config` | file | `--eval-config`, when it was given. |
| `plugin_python` | interpreter | `--plugin-python`, when it was given. |
| `option-<name>` | file or dir | A model option whose value names a file or a folder. |

### The job spec file

`coperceive model run --slurm` writes the job spec to `<out>/.slurm/<run_id>.job.json`, beside `<run_id>.sbatch`, and prints where. The file is the `job` object described above, as indented JSON with sorted keys. It is what a capsule of the run later carries in `job`, and it can be checked alone with `validate_job`. The desktop app writes the same two files (the job spec and the scenes listing beside it) for each built-in model run it submits, at `<results>/runs/<plan id>/.slurm/`, in the step that makes the log folder just before the job is submitted. It differs from the command line's for the same request only in `renderer`, `script_sha256`, `slurm.job_name` and the manifest's `sha256`, which is `null` because the app does not hash the manifest (`tests/fixtures/plan_parity/app_job_specs.json` lists each with its reason). Planning a robustness sweep with `--slurm` writes one for each cell; the sweep prints how many cells got one, and for each cell that got none the line that says why.

Together with the files its bindings stand for (the manifest and the scenes among them), the job spec holds what the job script was written from, so the same bindings and the same run id give the same script, byte for byte, and `script_sha256` can confirm it.

- **It holds no path.** Every path is a binding. The job script beside it still holds the paths, as it always did.
- **Header values come from the plan.** `slurm` repeats what the script's `#SBATCH` lines say, whichever flag, variable or manifest value they were resolved from. `time` is the limit that was written, so a later rerun does not estimate it again.
- **Which option is a binding.** A checkpoint option that was given and that the job stages into scratch is always a `file` binding. Any other option is a binding only when its value is an absolute path (or starts with `~`) that exists on the machine that plans the job: a file gives `file`, a folder gives `dir`. The desktop app asks the cluster, with the run's own python, when the plan is saved. Every other value is kept as the text that was given, a relative path included, because the job passes it on unchanged.
- **Which hashes are taken.** Planning hashes the two small files, the manifest and the evaluation config. It does not hash the checkpoint or the scenes: `sha256` of `scenes`, `option-<name>` and the other bindings is `null` in the job spec.
- **`file_name` is a hint.** A file or an interpreter keeps the last segment of its path when that segment fits the rule for a name; otherwise `file_name` is `null` and the binding is still written. A folder never keeps a name.
- **`script_sha256`** is the sha256 of the job script's bytes as written, the opening comment included.
- **`renderer.coperceive_commit`** is the commit checked out in the coperceive tree that planned the job, or `null` when that tree is not a git checkout. For a job the app wrote, that tree is the one on the cluster that the job runs: the app renders the script itself, and its own version is not recorded. Planning does not look for changes that are not committed, so with such changes the commit alone does not say which code wrote the script; `script_sha256` does not depend on it.

The rule is general: when any value of the job does not fit the schema, or a file the job spec needs cannot be read, no job spec is written. The job script is written exactly as before. The command prints one line that starts with `no <run_id>.job.json written:`, names the value, says why (for a text the format refuses, in the words of the schema's rule) and ends with what to change. A job spec left there by an earlier plan of the same run id is removed, because it would describe another script. A capsule of such a run has `job` `null`, except that a run with a repair then gets no capsule. The desktop app does the same for a plan it submits again, except that it moves the earlier job spec to `<plan id>.job.json.before` and puts it back when the new job is not submitted; `<plan id>.job.json.step` beside it names the submission that wrote last. The earlier spec then describes the last job that was submitted.

Some examples: a scratch template that is not `/` followed by plain segments (see above), or with more than 16 segments; a module name with `@`; an option whose value has a backslash, an `@`, a control character, a numeric address with a port, or a `/` or `~` that does not follow a letter or digit; an option spelled as an absolute or `~` path that does not exist on the machine that plans the job, because it is then not known to be a file or a folder; an option name longer than 64 characters; a scene id, an agent id or a source that the rule for a name refuses; a fault spec whose text the rule of `perturbation` refuses (an agent or sensor id that looks like a path, holds an account name (`@`) or is an address with a port, or a text over 2048 characters); a GPU request or a node constraint that the rule for free text refuses; a time-out that is negative or not a finite number; a manifest or an evaluation config that cannot be read for its hash.

**The tasks of a job array.** `coperceive robustness sweep --slurm-array` and `coperceive experiment grid` write one script for all their cells, and keep the cells' job specs in one file beside it, `<out>/.slurm/<sweep or grid run id>.array.jobs.jsonl`, however many cells there are. Its first line names the format (`coperceive-array-jobs`, version 1), the run id, the number of tasks and the sha256 of the array's script and of its task map; then comes one line per task, in task order: `{"run_id", "job", "note"}`, where `job` is the job spec above with its `array` block (`job_id` `null`), or `null` when the format cannot hold the cell's job, and `note` then says why. A job spec's `slurm.time` is the array's limit, which is that of its slowest cell. A file that was written for another script or task map than the ones beside it, or whose lines do not agree with the first, is refused. A sweep that the desktop app sends as one job array has this file too, because the app runs the first of these commands on the cluster.

The job spec can never stop a plan. If the file itself cannot be written, or an earlier one cannot be removed, the script is still written and printed, and the line says what happened to the file.

### `results`

`results.summary` is `null` when the run was not scored. Otherwise it repeats the pooled lines of `coperceive eval report`, as numbers:

- `criterion`, `ranking_scope`, `gt_scope` and `run_status` as the scoring recorded them, and `scenes_evaluated`.
- `rows`: one row for each output (`agent_id`, `source`), and one row with both `null` for all outputs pooled. A row has the counts `gt`, `predictions`, `tp`, `fp`, `miss`, `recovered`, `lost_by_fusion`, then `precision`, `recall` and `scores`.
- `scores`: one entry per threshold, in the config's order: `threshold` (a number), `map_all`, `map_model`, and `classes`, a list of `{category, ap}`. A value that does not exist is `null`, never 0. `threshold` is the global threshold at that position. A class with its own entry in the evaluation config's `class_thresholds` is scored at its own value there, and that value is recorded only through `experiment.eval.config_sha256`.

### What a capsule must never contain

Everything under [What a card must not contain](#what-a-card-must-not-contain) holds. In version 2 the schema itself refuses the shapes that carry such data:

- A name (`run_id`, a scene, a file name, a class) has no `/`, no `\` and no `@`, and no space at its start or end.
- Free text (a GPU name, a module, an option value) has no `\` and no `@`. A `/` or a `~` may only come straight after an ASCII letter or digit. So free text cannot start with one, and cannot hold a path after a space, a quote, `=`, `:` or `|`, a `://`, or a drive letter with a path. A numeric address with a port (`192.0.2.1:8080`) is refused too.
- `job.perturbation` follows the rule for free text, except that a `\` may start one of the escapes canonical JSON writes: `\"`, `\\`, `\b`, `\f`, `\n`, `\r`, `\t`, or `\u` and four lower-case hex digits for a control character, DEL or a character outside ASCII. The text of a version 2 fault spec writes a quote, a backslash, a control character and every character outside ASCII in an agent or sensor id that way (`car "2"` is `car \"2\"`, `é` is `\u00e9`), so such a spec fits. The field is checked as written, so the rule counts each escape as what it stands for, a character that is not an ASCII letter or digit: a `/`, a `~`, an escaped backslash (`\Users\me` is written `\\Users\\me`), and a drive letter followed by an escaped backslash, are refused at the start, after a character that is not an ASCII letter or digit, and straight after an escape (`é/data` is `\u00e9/data`, a tab and `~me` is `\t~me`; both are refused). Refused anywhere: a `\` that starts no such escape, a `\u` escape of a printable ASCII character (`\u002f` for `/`, `\u0040` for `@`, which canonical JSON never writes), two backslashes in a row in an id (`\\server\share` is written `\\\\server\\share`), an `@` and an address with a port. So an id that looks like a path (`/data/x`, `~me`, `C:\data`, `\Users\me`, `\\server\share`), holds an account (`me@host`) or is an address with a port does not fit. The bound stays 2048 characters of the text as written, escapes included. Every text the field took before still fits, so a capsule written before keeps its bytes and its ids, and `schema_version` stays 2.
- None of them holds a line break or another control character (the C0 and C1 ranges, DEL, and the Unicode line and paragraph separators), and no pattern accepts a line feed at the end. These values are written into a job script.
- A relative path has no `..` segment (also not with spaces around it), no `\`, no `@`, no space at its start or end, does not start with `/`, `~` or a drive letter, and has no `/` or `~` straight after a space, a quote or one of `= , : ; | ( [ { <`.
- A name chosen by a user or a plugin (an option, a config key, a noise setting) is never a JSON key. It is the `name` or `path` of a row. A version 1 reader drops any key that contains a word such as `token`, so a key like `max_tokens` would be lost.

No field needs a URL, a host name, an account name, an absolute path or a `~` path. So a capsule can always be written that passes the leak scan of a reader that only knows version 1, and that reader then accepts it as an envelope. The schema does not prove this for a given file. A value can fit its pattern and still be refused by the scan: a run id or a file name that looks like a host name (`fusion.v2.io`, `weights.io`), or any value that holds the user or host name of the machine that runs the scan. Whatever writes a capsule therefore runs the leak scan before it writes, and `coperceive repro check` runs it on every card, whatever the schema says.

The schema cannot tell a bare numeric address (four numbers with dots) from a version number with four parts, so it accepts both.

### What the check adds to the schema

The schema checks one field at a time. `coperceive repro check` and opening a bundle also refuse a capsule when one of these does not hold, and say which:

- Every `{"binding": "<name>"}` in `job.options` is a name in `job.bindings`, and no name is listed there twice.
- `job.run_id` equals `run.run_id`.
- When `job.repair` is there, `job.perturbation` is not `null` (a repair needs a fault spec), and neither `options` nor `given` lists an option twice.
- `run.scheduler.array_task_id` and `job.array` name the same task: with a `job`, one is there only with the other. `job.array.task_index` is less than `tasks`, `job.run_id` is a cell id of `job.array.run_id` (that id, `-`, and 10 hex digits for a sweep or 12 for a grid), and `job.script_sha256` is then `null`. A capsule without a `job` may still name the task.
- When there is a `job`, it carries the experiment's config overrides: the option `config_overrides` in `job.options` is the canonical JSON of `experiment.config.overrides`, and is absent or empty when there are none. A capsule without a `job` is not held to this. A training has none (the `job` block describes `model run` jobs), so its `config.overrides` stand alone.
- `checkpoint` agrees with `experiment.checkpoint` on `file_name`, `sha256`, `size_bytes` and, when the top-level `md5` is present, `md5`. `perturbation` equals `experiment.fault`. `split.scene_ids` equals `experiment.split.scene_ids`. Two values are equal here when their canonical JSON is the same text, the rule the ids use: `1` and `1.0` are not equal.
- When `experiment.split.scene_ids` is present, `scene_count` is its length and `scene_ids_sha256` is its hash.
- `metrics.by_scene` is left out only when `results.summary` is present.
- `experiment.id` and `id` are the ids their content gives.
- An experiment with a `train` block has `eval` all `null`, and `fault` and `seeds.fault` `null`: a training scores nothing and injects no fault. Its `train.resume` is `true` exactly when `checkpoint.file_name` names a checkpoint.
- `run.training.best`, when set, is one of `run.training.checkpoints`, and no epoch is listed twice.

A message of this check tells the user to export the capsule again, with `coperceive repro export --capsule` from the run folder.

These rules are checked only on a capsule the schema accepts. The functions are `capsule_problems`, `experiment_id` and `card_id` in `coperceive/repro/capsule.py`. The dataclasses in `coperceive/repro/experiment.py` (`Experiment`, `RunRecord`, `JobSpec`) read and write the three blocks: `from_json` and `to_json` ask the schema, so a block they hand out is one the schema accepts.

### Exporting a capsule

`coperceive repro export <run_id> --capsule --root <scenes> --out capsule.json` writes the capsule of a finished `coperceive model run`. It reads these files and nothing else:

- the run folder `<predictions>/<run_id>`: `run.json`, and for each scene `boxes.parquet`, `metrics.json` and `matches.parquet`;
- the job spec beside the job script, `<predictions>/.slurm/<run_id>.job.json` (`--job-spec` names another file), and the scenes listing beside it, `<run_id>.scenes.txt` (and `<run_id>.raw.txt` when the job staged raw files). For a run that was a task of a job array they are the array's: the task's line of `<id>.array.jobs.jsonl`, `<id>.array.scenes.txt` and `<id>.array.raw.txt`, with the array's record, script and task map read to check that they belong together;
- the checkpoint the run loaded, at the path `run.json` records, or the copy `--checkpoint` names;
- for the version 1 fields, what `repro export` reads without `--capsule`: the scenes folder's `dataset.json` and the run folder's small files (such as `environment.json`).

A run without a job spec is refused, with what to do: plan it with `coperceive model run --slurm`, name the file with `--job-spec`, add `--allow-no-job-spec`, or export a version 1 card without `--capsule`. With `--allow-no-job-spec`, a run that has no job spec at the default place gets a capsule with `job` `null`: no job spec and no scenes listing are read, `job` and `experiment.split.listing_sha256` are `null` and both listed in `unknown`, and `resources` come from `--time-limit`, `--gpus` and `--memory`, as for a version 1 card. A job spec at the default place is still used, and its values win over those three flags; a job spec named with `--job-spec` must be there. Everything else (fingerprints of the boxes and the checkpoint, the summary, the checks before writing) is the same. So is a job spec of another model, or one whose plugin manifest hash is not the one the run recorded. A job spec whose `repair` is not the one `run.json` records (another method, version or checked option, or a repair on one side only) is refused too, and the message names both. A run made with `--repair` always needs its job spec, also with `--allow-no-job-spec`: only `job.repair` says that the poses were repaired, so a capsule with `job` `null` would describe another run. `--capsule` reads a run on this machine, so it takes `--root` (and `--predictions`), not `--profile`. The scheduler request comes from the job spec, so `--time-limit`, `--gpus` and `--memory` are refused with it, unless `--allow-no-job-spec` is given.

**A task of a job array.** `run.json` says which task of which array the run was (`provenance.slurm_array`). Its job spec is then taken only from the array's own file, and only when the array's record holds that array's job number, the file still belongs to the script and the task map beside it, the task at that index is this run, and the job spec plans what `run.json` records: the model, the manifest's hash, each option given as text, the config overrides, the fault spec, the agents and, when the job names them, the scenes. A record without a job number, and files without their record, are refused: planning an array again replaces all its files, and a grid's cells keep their run ids then. After submitting a script by hand, put the number `sbatch` printed in place of `null` in `<id>.array.json` (`"job_id": "<digits>"`), and only if the array was not planned again since. A `<run_id>.job.json` of the same cell, left by planning the sweep with one script per cell, describes another job and is not read, and a file named with `--job-spec` must hold an `array` block of this very task (`experiment fetch` writes one as `job.json`). A run whose `run.json` has no `slurm_array` (an earlier coperceive wrote it, or it ran outside Slurm), beside an array that has a task of the same id, is refused too, because it cannot be told what made it. In each of these cases the message says what is wrong, and `--allow-no-job-spec` writes the capsule with `job` `null`, except for a run made with `--repair`. One case is not noticed: a number entered by hand into the record of files that a second plan wrote, when that plan differs only in the Slurm request, the evaluation flags, the interpreter, or an option it leaves out. `--submit` records the number itself and keeps the files.

**Fingerprints.** Each file is read in chunks of 1 MiB, with an upper bound on its size; a larger file is refused, never read in part. No scene file is opened.

| Field | What is hashed | Bound |
| --- | --- | --- |
| `run.outputs.boxes` | For each scene folder of the run that has a `boxes.parquet`, in name order: the sha256 of that file and its row count, read from the file's footer. A scene with no detection has no such file and is left out; a scored scene whose `metrics.json` counts predictions but whose `boxes.parquet` is gone is refused. | 2 GiB per file |
| `experiment.split.listing_sha256` and the `sha256` of the `scenes` binding | The sha256 of `<run_id>.scenes.txt`: the scene files the job staged, relative to the scenes folder, one per line. Its first segment is the scene id. The files themselves are not read. | 64 MiB |
| the `sha256` of the `raw` binding | The sha256 of `<run_id>.raw.txt`, when the job staged raw files. | 64 MiB |
| `experiment.checkpoint`, `checkpoint`, and the `sha256` of the staged checkpoint's `option-<name>` binding | The sha256, md5 and size of the checkpoint file. The md5 and the size must be the ones `run.json` recorded when the run loaded it, which shows the hashed bytes are those bytes; otherwise the export is refused. `file_name` is the last segment of the path the run recorded. | 64 GiB |

A job on a cluster loads its checkpoint from a copy in its scratch folder, which is gone after the job. Pass `--checkpoint` with the file the job copied there; the message says which md5 it must have.

**The blocks.** The version 1 fields are what `repro export` writes without `--capsule`, with `resources` taken from the job spec (`gres`, `time`, and `mem_gb` as `<n>G`). `metrics` leaves `by_scene` out when a summary is written. `perturbation` and `experiment.fault` are both the run's `provenance.perturbation`, as recorded: a value the scrubber would drop there is not dropped but refused, because a rerun reads it. `experiment` and `run` are filled field by field from `run.json` through an allow list; a field the format does not name is never copied, so the compute node's name, the checkpoint's path and the option values in `run.json` stay out. A value that does not fit its field is `null` and listed in `unknown`. These are `null` because a run does not record them: `experiment.dataset.adapter`, `experiment.config.base_sha256` (`overrides` is filled from the run's option `config_overrides`) and `experiment.seeds.model`. `run.code.coperceive_commit` is the commit the run recorded, and `null` when it recorded none; the exporter's own commit is `coperceive.git_commit`. `run.scheduler.array_task_id` is the task's index for a run that was a task of a job array, else `null`. `run.code.plugin_commit` is the commit the plugin reported, and `run.loaded_model` the model it said it loaded (`provenance.loaded_model`). `experiment.eval` is the preset and the hash of the evaluation config the scenes' `metrics.json` files record, and the protocol they were scored under; scenes scored with different configs or presets are refused. `job` is the job spec, with the hashes above filled in. `results.summary` is built from the run folder with the code of `coperceive eval report`.

**The same run gives the same file.** `created_utc` is the newest time among the run's `created_utc`, its `provenance.ended_utc` and the scenes' `metrics.json` `created_utc`, not the time of the export; the ids come from the content; the file is indented JSON with sorted keys and a final line feed. Two exports of one run with the same coperceive are byte-identical. Another version or commit of coperceive gives another file, because the capsule records the exporter's `coperceive.version` and `coperceive.git_commit`, and the id hashes them.

**Nothing is written before the check.** The finished document goes through the whole card check (schema, the leak scan, and the rules above) before the file is opened. A refusal names the field (for example `$.run.hardware.gpu contains a runtime identifier`) and says what to do.

### A capsule in a bundle

`coperceive bundle export ... --capsule` puts the run's capsule at `repro/card.json`, with the same bytes `repro export --capsule` writes. The bundle exporter scrubs every other text file in place with its own, stricter text rules and the extra `--marker` values. It does not rewrite the capsule: its ids are hashes of its content, so a rewritten capsule would fail its check when the bundle is opened. It applies the same scrub to the capsule as a check instead, and refuses the bundle, naming the field, when the scrub would change anything. Without `--capsule` the bundle carries a version 1 card as before.

## Running a capsule's job again

`coperceive repro rerun <capsule> --bind NAME=PATH ...` writes the job script of a capsule's run again, with the renderer of `coperceive model run --slurm` (the reference, ADR 0021), and prints it. It submits the job only with `--submit`. It is not `coperceive export rerun`, which writes a recording for the Rerun viewer and runs nothing.

**Bindings.** Every name in `job.bindings` needs a path, given with `--bind NAME=PATH`, one flag for each name. A name that is not bound is refused, and the message lists every missing name with its kind and, for a file, the file name it had when the job was planned; a rerun never guesses a path. A name the job does not have is refused too. A path must be of the binding's kind: a file for `file`, a folder for `dir`. The folders the job writes (`out`, `logs`, `results`) need not exist yet. The node's interpreter (`python`) is passed on as typed and is not looked at, as `model run --slurm` does; the plugin's interpreter (`plugin_python`) must be an executable file given by its full path, as `--plugin-python` requires. A model option recorded as a binding must be bound to an absolute path, because the job passes an option's value on as typed. A leading `~` in a bound path is expanded once (a shell leaves it in `NAME=~/x`), and the checks and the script both use the expanded path.

**Fingerprints.** Before anything is written, the facts the capsule records about the job's inputs are compared with what the bound files, and this coperceive, give now:

| Recorded | Compared with | Binding |
| --- | --- | --- |
| the `sha256` of a file binding (the manifest, an evaluation config, a staged checkpoint) | the sha256 of the bound file | that binding |
| `experiment.model.manifest_sha256` | the sha256 of the bound manifest | `manifest` |
| `experiment.dataset.manifest_sha256` | the sha256 of `dataset.json` in the bound scenes folder (nothing, when there is none) | `scenes` |
| `experiment.checkpoint` `sha256`, `md5` and `size_bytes` | the file the job stages as its checkpoint: the bound option, or the file the manifest names when the option was not given | the option's binding, or `manifest` |
| the `sha256` of `scenes` and `raw`, and `experiment.split.listing_sha256` | the sha256 of the listing of files a new plan of the bound folder stages | `scenes`, `raw` |
| `job.slurm.estimate.samples` | the samples of the bound scenes | `scenes` |
| `job.renderer.coperceive_commit` | the commit checked out in the bound coperceive tree | `coperceive` |
| `job.slurm.job_name`, `cpus`, `mem_gb`, `modules`, and `gres` and `constraint` when the run did not set them itself | what the new plan takes from the bound manifest | `manifest` |
| `job.slurm.interpreter_module` | what the new plan reads beside the bound interpreter | `python` |
| `experiment.eval.preset` and `experiment.eval.config_sha256`, when the job scores the run | the preset (`{id, sha256}`) and the sha256 of the evaluation config that this coperceive gives the job's scoring step, from `job.flags` and the bound evaluation config | `evaluation` (not a binding) |
| `job.repair.version` and `job.repair.options`, when the job has a repair | the version of the method installed here, and its options as it checks `job.repair.given` | `repair` (not a binding) |

A repair method that is not installed here, or that refuses an option, refuses the rerun with the message `model run` gives; `--accept-changed` does not apply.

The scoring step is checked first, as `model run --slurm` checks it before it writes a job: a preset this coperceive does not know, or a config or protocol that disagrees with the preset, refuses the rerun, and `--accept-changed` does not apply, because the job would fail when it scores. Scores that name a preset while `job.flags.eval_preset` is absent are refused under `evaluation`, because the rerun would score without the preset; this is a job spec written before the key existed by a job planned with `--eval-preset`, or a run that was scored again later with a preset. The preset and the config are this coperceive's; the job itself scores with the bound coperceive tree, whose commit is compared above.

A recorded value that is `null` is not compared. A difference refuses the rerun, names each field with the recorded and the found value, and writes nothing. `--accept-changed NAME` plans the job with what is bound to `NAME` anyway (`evaluation` for the scoring step, `repair` for the repair method); each accepted difference is printed as a warning and written into the rerun record. A fingerprint that cannot be compared here is printed as a note and listed in the record under `unchecked`: the hash of a folder other than the scenes and raw folders, the checkpoint of a model whose checkpoint is not a file the job stages, `experiment.eval` when the job does not score the run (the run was scored afterwards), `experiment.model.code` when it is set, and `experiment.config` when it records a base config hash or overrides. `experiment.eval.protocol` is not compared on its own: it is read from the config, whose hash is. `experiment.split.scene_count`, `scene_ids` and `scene_ids_sha256`, and the version 1 `split.split_file_sha256`, are not compared: they describe the run's scenes as exported, while the job's selection is `job.scene_ids` and the files it stages are compared through the listing. The coperceive commit of the run (`run.code`) is not a fingerprint of the job and refuses nothing, but the command prints a `note:` line, and lists it in the record under `notes`, when the bound coperceive tree is at another commit or its commit is not known, and when the code of the run or the bound tree has changes that are not in its commit. A capsule without that commit gives no such line. What else the capsule records about the run as it ran (`run`, `results`, `metrics`, `predictions_sha256`, `pipeline_report`, `code`, `pipeline`, and `environment` with its `pip_freeze_sha256` and `container_image_digest`, which the job writes on the compute node) is not an input of the job; compare the new run's records with it after the job has run. The version 1 `dataset` and `checkpoint` blocks hold the values the exporter also writes into `experiment.dataset` and `experiment.checkpoint`, and are compared through those.

**The job.** The options of `model run` are rebuilt from `job` (the selection, the options in order with each binding replaced by its path, the flags, the fault spec, the repair with the options of `job.repair.given`), and the header values from `job.slurm`: the partition and the scratch template as recorded, the GPU request and the node features only when the run set them itself (`own_gres`, `own_constraint`; otherwise the manifest gives them, as when the job was planned). `--time` is `job.slurm.time`, and the opening comment is written from `job.slurm.estimate`; neither is estimated again, and the runs that lie under the bound `out` folder are not read. `--force` is written only when `job.flags.force` is true. A capsule whose job was written by the desktop app (`renderer.name` `app`) is refused: the app's script differs from the command line's on the lines ADR 0021 lists.

**The run id.** By default the rerun gets a new run id, the capsule's run id followed by `-rerun-<n>` with the smallest `n` that names no run and no file of a plan (its job script, job spec, scene list or rerun record) under the bound `out` folder. An empty `--run-id` is refused. Then only the tokens that hold the run id differ from the job script the capsule records: the job name, `RUN_ID`, `--run-id`, the listing's file name and the run's output folder. `--run-id` chooses the id; with the capsule's own run id and the same bindings, the script is the one the capsule records, byte for byte, and the command says so after comparing its sha256 with `job.script_sha256` (or warns that it is not).

**A task of a job array.** The rerun is a single job that runs that one cell, with the model command its task ran: the same scenes, options, fault spec, seed, evaluation and resources, under a new run id. It submits no other cell, and its script is not the array's, so `same_script` is `null`; the command prints which task of which array the run was. To run the whole sweep or grid again, plan it again.

**What it writes.** Under `<out>/.slurm/`, as `model run --slurm` does: `<run_id>.sbatch`, `<run_id>.scenes.txt` (and `<run_id>.raw.txt`), and the new run's job spec `<run_id>.job.json`, so the new run can be exported as a capsule in turn. Beside them, once they are written, it writes the rerun record `<run_id>.rerun.json`. A rerun never replaces a file that holds something else: when a file of one of those names exists with other bytes, nothing is written and the message says to leave out `--run-id` or move the file. With `--submit`, a folder of that run id that already exists under the bound `out` folder is refused before anything is written, also one without `run.json`, because the job would copy its results into it. A job that is still waiting in the queue has made no such folder yet, so the command cannot see it: do not submit again under the run id of a job that may still be queued.

The rerun record is indented JSON with sorted keys. It holds ids, hashes and field names, never a path (an option value of a changed repair method that is not free text, such as a path, is `null`):

| Field | Meaning |
| --- | --- |
| `schema`, `schema_version` | `coperceive-rerun` and `1`. |
| `capsule_id`, `experiment_id` | The capsule the run was planned from. |
| `rerun_of`, `run_id` | The capsule's run id and the new run's. |
| `script_sha256` | The sha256 of the script that was written. |
| `same_script` | `true` or `false` when the run id is the capsule's: whether the script is the one the capsule records. `null` for a new run id. |
| `accepted_changes` | One `{binding, field, recorded, found}` for each difference accepted with `--accept-changed`. |
| `unchecked` | One line for each recorded fingerprint that could not be compared. |
| `notes` | Only when there are any: what differs, or is not known, between the coperceive code of the capsule's run and the bound tree. |

The rerun record stays beside the new job spec. `repro export --capsule` of the new run does not read it, so a capsule exported from the rerun does not say which capsule it was run from or which changes were accepted; keep the record with that capsule when an accepted change matters.

**From the desktop app.** **Run again from a capsule…** in Run history plans a task of a job array as a single job too, and the page says which task of which array the run was. It reads the same `job` block (a job of renderer `cli` or `app` and kind `model-run`) and plans it as an app plan under a new plan id: `job.model`, the options in the job's order (each binding replaced by its path), `job.scene_ids`, `job.perturbation` as written, the repair of `job.repair`, `job.flags.evaluate`, `eval_protocol`, `eval_preset` and `capture`, and `job.slurm.time`, `cpus`, `gres` and, when the run set them itself, `constraint`. The server profile gives `manifest`, `python`, `coperceive`, `out`, `logs` and `results`; the user gives a path for every other name, and a name an app job cannot take (`artifacts`, `eval_config`, a second media root) is refused, as are the flags an app job never passes. The job's `config_overrides` option is passed on as recorded, like every option that names no path, with a note that the app does not check it against the checkpoint's own config. Once the plan is built, the checkpoint's sha256 is compared with `experiment.checkpoint.sha256`, and the rendered header (partition, GPU request, CPUs, memory, time limit, node features), the modules it loads and the profile's scratch folder with `job.slurm`, the order of the model options on the run line with `job.options`, and the repair method the cluster's coperceive has with `job.repair`; a difference refuses the rerun. There is no `--accept-changed` in the app, and the app writes no rerun record: its plan is saved as any plan of New evaluation. The other fingerprints of the table above are listed as not checked. The app's script differs from the command line's only on the lines ADR 0021 lists; the plan parity cases hold that for every rerun case. The rerun of a job the app wrote gives the recorded script again but for the plan id, and the page says whether `script_sha256` agrees; it does not agree when, for example, a path, a profile setting or the app's version is another one. `coperceive repro rerun` refuses a job of renderer `app`: its own script would be the same run line in another script.

## Commands

```bash
coperceive repro export <run_id> --out card.json --root <scenes>
coperceive repro export <plan_id> --out card.json --profile <profile.json>
coperceive repro export <run_id> --out card.json --markdown card.md
coperceive repro export <run_id> --capsule --root <scenes> --out capsule.json
coperceive repro export <run_id> --capsule --root <scenes> --checkpoint <copy of the checkpoint> --out capsule.json
coperceive repro export <plan_id> --capsule --allow-no-job-spec --root <scenes> --predictions <run output folder> --time-limit 01:00:00 --stdout
coperceive repro check card.json
coperceive repro check card.json --run-dir <run directory>
coperceive repro check capsule.json --predictions <scenes>/predictions --run-id <run_id>
coperceive repro rerun capsule.json --bind manifest=<manifest> --bind scenes=<scenes> --bind out=<predictions> ...
coperceive repro rerun capsule.json --bind ... --run-id <run_id>
coperceive repro rerun capsule.json --bind ... --accept-changed option-checkpoint --submit
```

`--root` is a local scenes directory whose predictions root holds the run (`--predictions` overrides it), the same pair `coperceive eval run` uses. `--profile` is a server profile JSON. The plan is `<results_root>/plans/<id>.json` and the run output is `<results_root>/runs/<id>/`. A profile's `results_root` may be a directory on this machine (a copy, or a test fixture); nothing in the card is specific to one cluster.

`--markdown` writes a short companion rendered from the JSON.

`coperceive repro check` validates the schema (version 1 or 2), checks that `metrics.authoritative` is true and `pipeline_report.authoritative` is false, and scans for secrets and absolute paths. For a version 2 card it also applies the rules under [What the check adds to the schema](#what-the-check-adds-to-the-schema). With `--run-dir`, it also recomputes the sha256 of `predictions.jsonl` in that directory and fails when the file no longer matches `predictions_sha256`.

With `--predictions` and `--run-id`, the embedded scores are compared with each scene's `metrics.json`. A capsule that left `by_scene` out has nothing per scene to compare, so its summary is built again from the run folder, the way the exporter built it, and compared:

- `scenes_evaluated` must be the number of scored scenes in the run folder: each scene folder with a `metrics.json`, also one whose `metrics.json` lists no output (the exporter counts the same way);
- `criterion`, `ranking_scope`, `gt_scope` and `run_status` must be what the scenes' `metrics.json` files record;
- there is exactly one row for every output the scenes score and one for all outputs pooled; a row for an output the run does not score, and a row given twice, are refused and named;
- the counts (`gt`, `predictions`, `tp`, `fp`, `miss`, `recovered`, `lost_by_fusion`) must be equal;
- `precision`, `recall`, and at each threshold `map_all`, `map_model` and every class's `ap` must be equal within 1e-9, and `null` only matches `null`. The thresholds and the classes must be the same, in the same order.

Why 1e-9: these values are a deterministic function of the match files. The pooled walk visits the records in one documented order and the class mean adds with `math.fsum`, and a JSON number reads back as the float that was written, so the same files and the same coperceive give the same value exactly. On one GPU model, two runs of the same job wrote byte-identical box files (measured on one model and one GPU type; other GPU types are not measured). The tolerance only leaves room for another release of the scoring code that adds the same numbers in another order, which moves a value in its 16th digit. A real change of a match file moves an AP far more, and the report prints three decimals.

`coperceive repro leaderboard prepare|check|build` writes and checks the leaderboard form of a capsule: `job` `null`, no scheduler request, module, path or job number, no pipeline arguments and no pipeline report, and no scene names (`scene_count` and `scene_ids_sha256` stay). The rules are in [Submit to the leaderboard](../guides/leaderboard.md).

`--time-limit`, `--gpus`, and `--memory` record scheduler resources the caller already knows (for example the time limit in Run history). They are plain strings. They are not read from the environment.

## Run history

On a finished run, and in Job watch once a job has finished, **Show capsule** shows the run's document in plain language: what ran, on what data, which code, the fingerprints, the scores, whether it can run again, and every field that is unknown. Saving uses the system save dialog and writes the exporter's text unchanged. A control offers to show the file in the file manager. The app has no capsule writer of its own:

- For a built-in model run the app runs, on the cluster and over SSH, the profile's coperceive command with `repro export <plan_id> --capsule --root <the run's --scenes> --predictions <the plan's output folder> [--checkpoint <the run's checkpoint option>] [--time-limit <the run's time limit>] --allow-no-job-spec --stdout`, and keeps what it printed. The app first looks whether the run has its job spec; when it does, the command has neither `--allow-no-job-spec` nor `--time-limit`, because the job spec records the limit. For a run with a repair that has no job spec the app shows no command and says why there is no capsule. The time limit is the one value the page supplies: Run history passes the limit Slurm accounting recorded, and Job watch the walltime the job was submitted with. It is passed only when it is a Slurm duration (`UNLIMITED` is left out) and always in the form `HH:MM:SS`, or `D-HH:MM:SS` from one day on, so `240`, `4:00:00` and `04:00:00` give the same capsule. The exact command is shown in a confirmation dialog first and runs only when the user confirms it; the app builds it again from the saved plan and runs nothing if it differs from the one shown. It may run for up to two minutes. The capsule is built where the run's files are, so the scrubber also knows the cluster's own account and host names.
- For a custom pipeline's run the app copies the small files it can read into a local mirror and runs the bundled exporter, which writes a version 1 card, as before. The time limit it passes as `--time-limit` follows the same rule as the capsule's (a Slurm duration only, in the form `HH:MM:SS` or `D-HH:MM:SS`; `UNLIMITED` and zero are left out), so Run history and Job watch give the run the same card.

The shared cases of the command are in `tests/fixtures/capsule_command/cases.json`: the app's Rust tests build each one, and a Python test parses each one with the command line and splits its quoted line with a POSIX shell.
