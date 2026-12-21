# Repro card

A repro card is one small JSON file that says what a coperceive run was, so someone else can repeat it on their own cluster. It is the file behind **Export repro card** in Run history and behind `coperceive repro export`.

The machine-readable contract is [`repro-card.schema.json`](repro-card.schema.json) (`schema_version` 1). This page is the meaning of the fields. `schema_version` 2, the capsule, adds the blocks a rerun needs; it is described in [Version 2: the capsule](#version-2-the-capsule). Feature 1b (import and rerun) consumes the same file and is not part of this page. Cards are not signed and are not uploaded; export writes a local file only.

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

## Version 2: the capsule

A capsule is a repro card with `schema_version` 2. It keeps every version 1 field and adds four blocks: `experiment` (what was asked for), `run` (what happened), `job` (the cluster job, written so the same job script can be made again) and `results` (the pooled scores). It holds no data and no weights. The contract is [`repro-card-v2.schema.json`](repro-card-v2.schema.json). It is strict: a key the schema does not name is refused.

`coperceive repro export` still writes version 1. `coperceive repro check` and opening a bundle check a version 2 card against the version 2 schema. The four blocks can also be checked alone, for example a job spec saved beside a job script (`validate_experiment`, `validate_run`, `validate_job` and `validate_results` in `coperceive/repro/schema.py`). Checked alone, a job spec must be the job object: `null` is accepted only as the `job` of a card.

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

A version 1 `id` identifies one export; a version 2 `id` identifies the content. The schema checks the shape of an id, not its value.

### `experiment`

| Field | Meaning |
| --- | --- |
| `dataset` | `id` and `version` of the dataset, the sha256 of its `dataset.json` (`manifest_sha256`) and the `adapter` that read it. |
| `split` | `name`, the number of scenes (`scene_count`), the scene ids or `null`, `scene_ids_sha256` (the sha256 of the sorted scene ids as UTF-8 text, one per line, each followed by a line feed), and `listing_sha256` (a hash of the scenes folder's file listing, when one was recorded). A capsule can leave `scene_ids` out and keep the two hashes, for a dataset whose scene names should not be shared. |
| `model` | The plugin (`plugin`, `plugin_version`), the model `key`, the sha256 of the plugin manifest, and `code`: where the model's code came from, or `null`. |
| `model.code` | `{forge, owner, name, commit}`. `forge` is a short name such as `github`, never a host name. `owner` and `name` are letters, digits, `_` and `-`; a repository whose owner or name has a dot or a slash cannot be written here and stays `null`. `commit` is 40 hex digits. No URL is stored. |
| `checkpoint` | `file_name`, `sha256`, `md5`, `size_bytes`, all four required. Never a path. |
| `config` | `base_sha256` of the model's base config, and `overrides` in the order they are applied. Each override is `{path, value}`: `path` is the list of keys from the top of the config (`["model", "args", "max_cav"]`), `value` is a scalar or a list. |
| `eval` | `preset` (`{id, sha256}` or `null`), `protocol` (`default`, `legacy` or `null`) and the `config_sha256` the scoring recorded. |
| `fault` | The perturbation spec as the run recorded it, or `null`. |
| `seeds` | `fault`: the seed of the fault spec, or `null`. `model`: one line that states the plugin's own seeding rule. It is a fact about the plugin version, not a value a user sets. |

### `run`

| Field | Meaning |
| --- | --- |
| `run_id`, `status` | The run's id and `complete`, `partial` or `failed`. |
| `started_utc`, `ended_utc` | As `created_utc`. |
| `scheduler` | `kind` is `slurm` or `local`. `job_id` is the scheduler's job number as digits, `array_task_id` the task of a job array. |
| `hardware.gpu` | The GPU model name, in general terms. The name of the machine is never stored. |
| `code` | `coperceive_commit`: the commit of the coperceive tree the job ran. `plugin_commit`: the commit the plugin reported. |
| `counts` | `scenes`, `frames_run`, `cache_hits`, `boxes_written`. A rerun that proves anything has `cache_hits` 0 and `frames_run` above 0. |
| `timings` | Seconds: `staging_s`, `conversion_s`, `inference_s`, `per_sample_s` and `wall_s`, each a number or `null`. No other key is accepted. A timing that a plugin reports under a name of its own is left out, because that name would be a JSON key the plugin chose. |
| `outputs.boxes` | One `{scene_id, sha256, rows}` per scene: the sha256 of that scene's `boxes.parquet` and its row count. `null` when the files were not hashed. |
| `eval_noise`, `trained_with_noise` | What the plugin reported (see [Model plugin](model-plugin.md)). `trained_with_noise` is a list of `{name, value}` rows. A plugin that reported nothing leaves the field `null` and listed in `unknown`. A plugin that reported that the checkpoint states nothing leaves `trained_with_noise` `null` and not listed. |

### `job` and its bindings

`job` is `null` when no job was recorded, for example a run on this machine or an older run. Such a capsule describes a run but cannot make its job script again.

| Field | Meaning |
| --- | --- |
| `kind` | `model-run`: a `coperceive model run` job. |
| `renderer` | `name` is `cli` or `app`: which side wrote the job script. The CLI is the reference (ADR 0021). `coperceive_commit` is the commit of that side. |
| `run_id`, `model`, `scene_ids`, `agents`, `source` | The selection, as given. `null` means the flag was not given. |
| `options` | The model options in the order given, each `{name, value}`. `value` is the option's text, or `{"binding": "<name>"}` when the option names a file or a folder. An option name has at most 64 characters and a binding name at most 128, so `option-<name>` always fits. |
| `flags` | `evaluate`, `eval_protocol`, `cache`, `hash_inputs`, `auto_dependencies`, `frame_timeout_s`, `run_timeout_s`. |
| `perturbation` | The canonical text of the fault spec the job was given, or `null`. |
| `slurm` | `job_name`, `partition`, `gres`, `constraint`, `cpus`, `mem_gb`, `time`, `modules`, `interpreter_module`, `scratch_template`: the resolved values of the job header. `time` is pinned as `HH:MM:SS` or `D-HH:MM:SS`; it is not estimated again. |
| `script_sha256` | The sha256 of the job script that was written. |

`slurm.scratch_template` is a list of path segments with the leading `/` implied: `["scratch", "$USER", "$SLURM_JOB_ID"]` stands for `/scratch/$USER/$SLURM_JOB_ID`. It is a list because a string that starts with `/` is an absolute path to every reader's leak scan.

A job spec is written only when every value of the job fits the schema. For the scratch template that means: it starts with `/` and has no empty segment and no `.` segment (so no doubled `/` and no `/` at the end). The job script accepts other templates, for example one without the leading `/`. Recording such a template as segments would make a rerun use, and clean up, a different folder, so planning then says which value does not fit and writes no job spec, and a capsule of that run has `job` `null`.

`bindings` lists every path the job needs. A capsule never stores the path. Each binding is `{name, kind, role, relative, file_name, sha256}`:

- `kind` is `file`, `dir` or `interpreter`.
- `role` and `relative` are filled when the path sits under a profile root (`data_roots`, `code_roots`, `results_root`), as in `paths`. Otherwise both are `null`.
- `file_name` is the last segment of a file's path. `sha256` is the file's hash, or the listing hash of a scenes folder.

Whoever reruns the job says where each name is on their cluster. A binding with a `sha256` can be checked before anything is submitted. A name is lower-case letters, digits, `_` and `-`, with no dot: a dotted name such as `option.net` looks like a host name. The reserved names are `manifest`, `scenes`, `out`, `python`, `logs`, `results`, `coperceive`, `raw`, `media-<n>`, `artifacts`, `eval_config`, `plugin_python`, and `option-<name>` for a model option.

### `results`

`results.summary` is `null` when the run was not scored. Otherwise it repeats the pooled lines of `coperceive eval report`, as numbers:

- `criterion`, `ranking_scope`, `gt_scope` and `run_status` as the scoring recorded them, and `scenes_evaluated`.
- `rows`: one row for each output (`agent_id`, `source`), and one row with both `null` for all outputs pooled. A row has the counts `gt`, `predictions`, `tp`, `fp`, `miss`, `recovered`, `lost_by_fusion`, then `precision`, `recall` and `scores`.
- `scores`: one entry per threshold, in the config's order: `threshold` (a number), `map_all`, `map_model`, and `classes`, a list of `{category, ap}`. A value that does not exist is `null`, never 0. `threshold` is the global threshold at that position. A class with its own entry in the evaluation config's `class_thresholds` is scored at its own value there, and that value is recorded only through `experiment.eval.config_sha256`.

### What a capsule must never contain

Everything under [What a card must not contain](#what-a-card-must-not-contain) holds. In version 2 the schema itself refuses the shapes that carry such data:

- A name (`run_id`, a scene, a file name, a class) has no `/`, no `\` and no `@`, and no space at its start or end.
- Free text (a GPU name, a module, an option value) has no `\` and no `@`. A `/` or a `~` may only come straight after an ASCII letter or digit. So free text cannot start with one, and cannot hold a path after a space, a quote, `=`, `:` or `|`, a `://`, or a drive letter with a path. A numeric address with a port (`192.0.2.1:8080`) is refused too.
- None of them holds a line break or another control character (the C0 and C1 ranges, DEL, and the Unicode line and paragraph separators), and no pattern accepts a line feed at the end. These values are written into a job script.
- A relative path has no `..` segment (also not with spaces around it), no `\`, no `@`, no space at its start or end, does not start with `/`, `~` or a drive letter, and has no `/` or `~` straight after a space, a quote or one of `= , : ; | ( [ { <`.
- A name chosen by a user or a plugin (an option, a config key, a noise setting) is never a JSON key. It is the `name` or `path` of a row. A version 1 reader drops any key that contains a word such as `token`, so a key like `max_tokens` would be lost.

No field needs a URL, a host name, an account name, an absolute path or a `~` path. So a capsule can always be written that passes the leak scan of a reader that only knows version 1, and that reader then accepts it as an envelope. The schema does not prove this for a given file. A value can fit its pattern and still be refused by the scan: a run id or a file name that looks like a host name (`fusion.v2.io`, `weights.io`), or any value that holds the user or host name of the machine that runs the scan. Whatever writes a capsule therefore runs the leak scan before it writes, and `coperceive repro check` runs it on every card, whatever the schema says.

The schema checks one field at a time. It does not check that an option's binding exists in `bindings`, that `job.run_id` equals `run.run_id`, that `checkpoint` equals `experiment.checkpoint`, that `metrics.by_scene` is left out only when a summary is present, or that an id matches its content. It also cannot tell a bare numeric address (four numbers with dots) from a version number with four parts, so it accepts both.

## Commands

```bash
coperceive repro export <run_id> --out card.json --root <scenes>
coperceive repro export <plan_id> --out card.json --profile <profile.json>
coperceive repro export <run_id> --out card.json --markdown card.md
coperceive repro check card.json
coperceive repro check card.json --run-dir <run directory>
```

`--root` is a local scenes directory whose predictions root holds the run (`--predictions` overrides it), the same pair `coperceive eval run` uses. `--profile` is a server profile JSON. The plan is `<results_root>/plans/<id>.json` and the run output is `<results_root>/runs/<id>/`. A profile's `results_root` may be a directory on this machine (a copy, or a test fixture); nothing in the card is specific to one cluster.

`--markdown` writes a short companion rendered from the JSON.

`coperceive repro check` validates the schema (version 1 or 2), checks that `metrics.authoritative` is true and `pipeline_report.authoritative` is false, and scans for secrets and absolute paths. With `--run-dir`, it also recomputes the sha256 of `predictions.jsonl` in that directory and fails when the file no longer matches `predictions_sha256`.

`--time-limit`, `--gpus`, and `--memory` record scheduler resources the caller already knows (for example the time limit in Run history). They are plain strings. They are not read from the environment.

## Run history

On a finished run, **Export repro card** shows a short preview in plain language, including any field that is unknown. Saving uses the system save dialog and writes the same JSON the command writes. A control offers to show the file in the file manager. The preview is built by the same Python exporter the command uses.
