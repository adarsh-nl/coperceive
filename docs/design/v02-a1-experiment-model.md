# v0.2 A1: experiment model and reproducibility capsule

Design note for item A1 of the v0.2 work. It ships in A1's first PR and is kept up to date by the later parts. It is not user documentation: the user-facing contract is `docs/spec/repro-card.md` and the decision is ADR 0024. Code is cited as `path` and symbol at the base commit `fb530b8`. **Unverified** means read but not run or measured.

## 1. What A1 has to deliver

- One versioned, documented format (JSON Schema, extending `coperceive/repro`) for an **experiment** (dataset, split, model and checkpoint, config and overrides, evaluation preset, fault spec, seeds) and a **run** (Slurm job, environment, code commit, data fingerprints, outputs, metrics).
- A **capsule** that bundles a run's spec, environment, fingerprints and results, without data or weights, so that `coperceive repro rerun <capsule>` produces the same job command.
- Scrubbing of paths, host names and user names, reusing `coperceive/repro/scrub.py`.
- Tests for schema validation, round trips, scrubbing and rerun command parity.
- A real check: capsule a real evaluation run, run it again, and compare the metrics within a stated tolerance.

## 2. What exists

| Piece | Where | What it does today |
|---|---|---|
| Repro card version 1 | `coperceive/repro/export.py` `export_card`, `check_card` | Describes a finished run after the fact. Scrubbed, schema-checked, scores embedded unchanged. |
| Schema and checker | `coperceive/repro/schema.py` `validate_card`, `_check`; `repro-card.schema.json` (also in `docs/spec/`) | A hand-written checker for a slice of JSON Schema. Version 1 in full; any higher version as an envelope. |
| Scrubber and leak scan | `coperceive/repro/scrub.py` `scrub_card`, `leaks`, `relativise` | Drops credential-like keys, nulls host names, `x@y` strings and absolute paths; turns a path under a profile root into `{role, relative}`. |
| Environment capture | `coperceive/repro/environment.py` | The job writes `environment.json`. |
| Reference job renderer | `coperceive/models/slurm.py` `plan_sbatch`, `SlurmPlan`, `write_plan` | Writes `<out>/.slurm/<run_id>.sbatch` and two file lists. ADR 0021 makes it the reference for the app. |
| Run record | `coperceive/models/batch.py` `provenance_json`; `run.json` | Plugin, model, checkpoint md5, counts, timings, the Slurm job id. |
| Scores | `coperceive/evaluation/scoring.py` `_record`, `config_sha256`; `report.py` `aggregate`, `pooled_ap` | `evaluation.json`, per-scene `metrics.json`, and the pooled lines of `eval report`. |
| Bundles | `coperceive/bundle/export.py`, `open.py` | Embed a card at `repro/card.json`; opening validates it with `validate_card` and the leak scan. |

What is missing, each checked against the code:

1. **No experiment document.** The nearest things are `RunOptions` (in memory) and the app's saved run plan (a Rust type).
2. **The card cannot be run again.** It has no partition, CPUs, memory, constraint, modules or scratch template. `write_plan` keeps no structured record of the inputs of `plan_sbatch`.
3. **The argument list is lossy.** `_parse_argv` keeps one value for each flag, so repeated `--option` flags collapse; a card built from a local run has no arguments at all.
4. **No fingerprint of a plugin run's boxes.** `predictions_sha256` is only ever the hash of `predictions.jsonl`, which `model run` does not write.
5. **The time limit is not an input.** `plan_sbatch` estimates `--time` from the newest earlier run under `--out`, so the same inputs can give a different script later.
6. **A rerun under the same run id runs nothing.** `run_batch` skips a scene whose `boxes.parquet` exists.
7. **The card id is not stable.** `_card_id` hashes the export time.
8. **Paths outside the three profile roots have nowhere to go**: the interpreter, the logs and results folders, the coperceive checkout, an evaluation config file.
9. **The scrubber misses `key=/absolute/path` values** unless they contain the exporting machine's own user or host (by reading; a test in part a1b confirms it).

## 3. The parts

| Part | Content | User-visible change |
|---|---|---|
| **a1a** (this PR) | The capsule format: repro card `schema_version` 2 in one new schema file; version dispatch and standalone block validators in `schema.py`; the spec section; ADR 0024; this note. | None for a writer: export still writes version 1. A version 2 card is now checked in full by `repro check` and bundle open. |
| **a1b** | The job spec written at plan time beside the `.sbatch`; dataclasses for experiment, run and job with JSON round trips; fingerprints (per-scene `boxes.parquet` digests, scenes listing hash, checkpoint sha256 and md5); capsule export as an opt-in flag of `repro export`; content-derived ids; cross-field checks in `check_card`; the scrubber fix of gap 9; the leak scan before any capsule is written; no job spec for a job whose values do not fit the schema; the bundle embeds the capsule. | A new opt-in flag; a new file beside the job script. |
| **a1c** | `coperceive repro rerun`: bind names to paths, verify fingerprints, rebuild the run options, call `plan_sbatch` with the pinned time, write the script, print it; submitting is opt-in. A pinned-time parameter of `plan_sbatch`. The user guide page and the regenerated CLI reference. | A new subcommand that never submits by default. |

Each part can merge alone. The app side of the rerun (brief rule: every operation that builds a cluster job exists in the app and the CLI with a parity test) belongs to item B6; a1c puts its capsule fixtures under `tests/fixtures/plan_parity/` so B6 only adds the app column.

## 4. The format (a1a)

One file, `repro-card-v2.schema.json`, byte-identical in `coperceive/repro/` (packaged in the wheel with the rest of the package) and `docs/spec/`. The version 1 files are frozen.

```text
card (schema_version 2)
├─ version 1 fields       unchanged meaning, so version 1 readers find them
├─ experiment             intent: dataset, split, model, checkpoint, config, eval, fault, seeds
├─ run                    outcome: status, scheduler, hardware, code, counts, timings, outputs
├─ job  (or null)         the planned job: selection, options, flags, slurm header, bindings
└─ results                summary (or null): the pooled lines of eval report, as rows
```

The spec lists every field. The rules that shape the format:

- **Strict.** `additionalProperties: false` at every level the format owns. A version above 2 stays an envelope.
- **Every key is required; an unknown fact is `null`** and listed in `unknown`, as in version 1. That keeps the canonical JSON, and so the ids, well defined. Two keys are optional, both outside the `experiment` block: `metrics.by_scene` and the top-level `checkpoint.md5`. `experiment.checkpoint` requires `md5`, because the experiment id hashes that block.
- **No field needs a value a version 1 reader refuses.** Its leak scan (`leaks`) refuses host-shaped strings, `x@y`, absolute and `~` paths, and any key containing a credential word. A capsule can therefore always be written that passes it. The schema does not prove a file clean: a run id such as `fusion.v2.io` fits its pattern and is host-shaped to the scan, and the scan also looks for the user and host name of the machine it runs on. So a1b's writer runs `leaks` before it writes; a1a shows a clean scan for its fixture and pins one schema-valid value the scan refuses. The shapes that follow from the rule:
  - a repository is `{forge, owner, name, commit}`, with patterns that allow no dot and no slash;
  - a path is a **named binding** (`{name, kind, role, relative, file_name, sha256}`), and a model option that names a path holds `{"binding": "<name>"}`;
  - the scratch template is a list of segments with the leading `/` implied;
  - config overrides, model options and the plugin's noise settings are rows (`{path, value}`, `{name, value}`), never object keys; an override `path` is a list of keys, because a dotted string such as `model.net` looks like a host name;
  - summary scores are rows with a numeric `threshold`, because a label such as `AP@0.5` matches the `x@y` rule;
  - the string types of the new blocks refuse `@` and `\`. Free text (`label`, `value`, an option value) allows `/` and `~` only straight after an ASCII letter or digit, which rules out a path at the start, after a space, a quote, `=`, `:` or `|`, a `://`, a drive letter with a path and a network share, and it refuses a numeric address with a port. `relative` refuses a leading `/`, `~` or drive letter, a `..` segment (also with spaces around it), a space at its start or end, and a `/` or `~` straight after a space, a quote or one of `= , : ; | ( [ { <` (the narrower rule, because a folder name may end in any other character). `name` refuses a space at its start or end. A test pins that the copies of one rule in the file are the same pattern;
  - a binding name has no dot (`option-checkpoint`, not `option.checkpoint`): `option.net` is host-shaped, and so are the dotted field names in `unknown` if a field were ever named after a top-level domain (a test pins both).
- **Values that reach a job script hold no control character.** Python's `$` also matches before a final line feed, so every pattern ends in `$(?!\n)`, and the string types exclude the control characters the job renderer refuses (Unicode category Cc: the C0 and C1 ranges and DEL) and the Unicode line and paragraph separators. This is a first filter; a1c validates again when it renders.
- **Ids from content** (D-18): sha256 over canonical JSON (`json.dumps(sort_keys=True, separators=(",", ":"))`, the rule `config_sha256` uses), first 12 hex digits. `experiment.id` hashes the experiment without `id`. It depends only on that block, which holds no path, but two sites get the same id only when every hash in it is equal, and that is **unverified**: `model.manifest_sha256` is the sha256 of the plugin manifest's bytes (`manifest_sha256` in `coperceive/models/spec.py`), and a manifest may name a site's interpreter; `split.listing_sha256` is produced on the site too. Computing the id of one experiment on two machines would verify it. The card `id` hashes the card without `id` and `created_utc`; it also covers the exporter's `coperceive` block and the role-relative `paths`, so it is stable for one exporting checkout and profile. a1a fixes the rule and the shape; a1b computes and checks it.
- **`run` is built from an allow list**, never by copying `provenance`: that object holds the compute node's name, the checkpoint's absolute path and path-valued options. `run.timings` is closed to the five names coperceive writes (`staging_s`, `conversion_s`, `inference_s`, `per_sample_s`, `wall_s`), each required and a number or `null`. A plugin may report a timing under any name (`_configured` in `coperceive/models/protocol.py` accepts every key, and `run_batch` with `_timings` in `coperceive/models/batch.py` copies them into `provenance.timings`), and a name such as `tokenize_s` is a credential key to a version 1 reader; the writer leaves such a timing out.
- **`job` may be `null`**: a local run, or a run from before the job spec existed. Such a capsule describes a run and cannot be run again.
- **`results.summary`** follows `aggregate` and `pooled_ap` in `coperceive/evaluation/report.py`: the counts, precision and recall, and per threshold the pooled mean AP over all classes and over the model's classes, plus the pooled AP per class. With a summary present, `metrics.by_scene` may be left out, so a capsule for a full split stays small.

Binding names (the format reserves them; a1b's writer follows this list or changes it in the same PR): `manifest`, `scenes`, `out`, `python`, `logs`, `results`, `coperceive`, `raw`, `media-<n>`, `artifacts`, `eval_config`, `plugin_python`, `option-<name>`. A binding name may be 128 characters long and an option name 64, so `option-<name>` always fits.

**A job spec is written only when every value fits the schema** (a1b). The reference renderer accepts more than the format can hold. `validate_scratch_template` in `coperceive/models/slurm.py` accepts a template without a leading `/`, with a doubled or final `/`, or with a `.` segment; the segment list means "leading `/` implied" and refuses empty and `.` segments. Recording `scratch/$SLURM_JOB_ID` as segments would make a rerun render `/scratch/$SLURM_JOB_ID`, a different folder that the job's exit trap then removes. The same holds for a module name with `@` (the manifest allows it; free text refuses it), an option name over 64 characters, and an option value the free-text rule refuses. In each case planning says which value does not fit, still writes the job script, and writes no job spec; a capsule of that run has `job` `null` and cannot be rerun. a1b pins it with a test, planned as `test_no_job_spec_when_the_scratch_template_does_not_fit_the_segment_list`.

What the schema cannot say, and a1b's `check_card` therefore checks in code: every `{"binding": name}` exists in `bindings`; `job.run_id` equals `run.run_id`; the top-level `checkpoint`, `perturbation` and `split.scene_ids` agree with the `experiment` block; `metrics.by_scene` is absent only when a summary is present; each id matches its content. `_check_metrics` in `export.py` reports "metrics.by_scene is missing" for a card without `by_scene` when it is given a predictions root; a1b teaches it the summary.

## 5. Interfaces

a1a, in `coperceive/repro/schema.py`:

- `SCHEMA_VERSION = 1` (what export writes, unchanged) and `CAPSULE_VERSION = 2`.
- `schema_text(version=1)`, `load_schema(version=1)`, `repo_schema_path(version=1)`: the default keeps every existing caller's behaviour; an unknown version raises `ReproError` naming the versions that exist.
- `validate_card(instance, schema=None)`: version 1 and version 2 each against their schema; above 2 the envelope; below 1 refused.
- `validate_experiment`, `validate_run`, `validate_job`, `validate_results`: one block against its definition in the version 2 schema. Problems start with `$`, the block's own root. `validate_job` refuses `None`: only the `job` of a card may be `null`.
- `SCHEMA_KEYWORDS`: every keyword the checker applies. It now includes `maxLength`, `minItems`, `maxItems`, `maximum` and `minimum` on any number. The checker skips a keyword it does not know, so a test walks the version 2 schema against this set.

Planned for the later parts (names may still change): `write_plan` also writes `<out>/.slurm/<run_id>.job.json`; `plan_sbatch(..., pinned_time=None)`; `repro export --capsule`; `repro rerun <capsule> [--profile FILE] [--bind NAME=PATH] [--run-id ID] [--submit]`.

## 6. Rerun rules (decided; built in a1c)

- The reference is the CLI renderer (ADR 0021). Same bindings and same run id: a byte-identical script. Default: a new run id, and only tokens containing the run id differ (D-15).
- The time limit is pinned from the capsule, never estimated again (D-15).
- Never an implicit `--force` (D-15).
- A missing binding or a fingerprint mismatch refuses by default and names the field; an explicit override is recorded in the new run (D-16).
- `repro rerun` is not `export rerun`: the second writes a file for the Rerun viewer. The help text and the guide say which is which (D-19).

## 7. Risks

- **Two scrub rules for one file.** The bundle exporter scrubs every JSON file a second time with the stricter text rules (`scrub_json`). A relative path whose segment ends in a character other than a letter or digit before a `/` (for example `data_/x`) is rewritten there and would then differ from the capsule exported alone. a1a pins that the fixture survives both scrubbers unchanged; a1b decides whether the bundle skips the second pass for a checked capsule or the pattern is tightened.
- **Site names in a shared capsule.** `job.slurm.partition`, `gres` and `constraint` are a site's own names. They are needed for the same job script and are not personal identifiers, but a capsule published on the leaderboard (B12) may want them removed. Left to B12.
- **Scene ids of datasets with an unknown licence.** The format lets a capsule carry `scene_count` and two hashes with `scene_ids` set to `null`. Which datasets need that is a B12 decision.
- **Repositories with a dot or a slash in owner or name** cannot be recorded in `model.code`. Accepted: the alternative is a leak-scan exemption that v0.1.x readers do not have. A7 names one external codebase and it fits.
- **`const` and numbers.** The hand-written checker accepts `1` where a schema says `const: true` and treats `2.0` as not an integer; `jsonschema` does the opposite in both cases. `check_card` separately requires `authoritative is True`. The tests avoid these inputs rather than hide the difference.
- **Three languages.** The app's plan and submit path is Rust; the capsule exporter is Python. The job spec is defined once, by the schema, and both sides are tested against the same fixtures (a1b, B6).
- **Strict version 2 before any writer exists.** If a1b finds a missing field, the schema changes before v0.2.0 is released; after the release a change is version 3.
- **GPU nondeterminism.** Byte-identical boxes are documented only for one plugin on one pinned GPU type. For OpenCOOD models the tolerance is unknown until measured (D-17).
- **PR size.** The schema is shipped twice; a1a counts both copies.
- **Ids depend on Python's JSON text.** `64` and `64.0` give different ids, floats are written as Python's `repr` writes them, and non-ASCII characters are escaped. A reader in another language (the app's TypeScript or Rust, the leaderboard's build) cannot check an id unless it produces the same text, and a capsule saved again by such a tool may no longer match its id. a1b checks ids in Python only; B6 and B12 either call that check or treat the id as opaque.
- **Experiment ids across sites.** See section 4: equality is unverified. B12 must not group results by `experiment.id` alone before it is measured on two machines.
- **Length and character limits on text that may hold JSON (unverified).** `job.perturbation` and option values are free text of at most 2,048 characters without `\`. D-22 and D-23 plan canonical JSON for fault specs and config overrides in those fields. No size was measured, and `json.dumps` writes a `\` for every non-ASCII character and every quote inside a string, so such a text would be refused. A6 and A3 measure real specs; if they do not fit, the limit or the field's type changes before v0.2.0 is released, or that job gets no job spec.
- **Numeric addresses.** Free text refuses `number.number.number.number:port`. A bare dotted quad is accepted, because a version with four parts has the same shape. The version 1 leak scan does not look for either. a1b's scrubber work decides whether the writer looks at option values more closely.

## 8. Real verification plan

Nothing in a1a touches real data, a model or the cluster: it is a format and its validation. The real check of A1 runs after a1c, in jobs, with outputs in the mission's work area:

1. Run a small evaluation of one strict-loading model on a few prepared scenes on one GPU, submitted with the CLI so the job spec exists from the start.
2. In a short CPU job, export the capsule, run `repro check` on it, and search it for the cluster's user name, host names and home folder. None may be present.
3. In a short CPU job, run `repro rerun` without submitting and compare the script with the original. Expected: only tokens containing the run id differ.
4. Submit the rerun on the same GPU type, within the mission's GPU limits.
5. Compare per-scene `boxes.parquet` sha256 and the pooled AP at each threshold. If the digests are equal on the same GPU type, the tolerance is exact. Otherwise the largest AP difference is reported as measured and justified (D-17).
6. Confirm in the rerun's `run.json` that `cache_hits` is 0 and `frames_run` is above 0.
7. Once, as a negative check: capsule an older run that has no job spec and confirm the capsule says so (`job` is `null`) and the rerun refuses.

The PR that reports this states the command, date, job ids, hardware in general terms and the measured result.

## 9. Decisions

| Id | Decision |
|---|---|
| D-14 | Capsule = repro card `schema_version` 2 in one new schema file with definitions for experiment, run, job and results; version 1 file frozen; no URL-shaped or path-shaped string. |
| D-15, D-16 | Rerun rules of section 6. |
| D-17 | Tolerance stated from the first measured pair. |
| D-18 | Capsule and experiment ids are derived from content. |
| D-19 | `coperceive repro rerun` keeps the brief's name. |
| a1a | Scratch template as a list of segments (not a string with the slash implied): each segment is checked alone and no string in the file starts like a path. |
| a1a | Override `path` as a list of keys; noise settings as rows; nullable fields as type lists so a problem names the field. |
| a1a | `job` may be `null`; every other block is an object with nullable leaves. |
| a1a | Version 1 fields keep their loose text types, except `checkpoint.file_name` and `paths[].relative`, which take the stricter types. Part of what those refuse the leak scan refuses too (a leading `/` or `~`, `@`); a backslash, a `/` inside a file name, a `..` segment, control characters and the length limits are new refusals in version 2. |
| a1a | `timings` is a closed object of five required seconds values (number or `null`). Its keys in `run.json` are not all written by coperceive: a plugin may add its own. |
| a1a | Free text allows `/` and `~` only after an ASCII letter or digit (not a list of separators to refuse: a list always misses one). `relative` keeps a list, because folder names are wider. |
| a1a | `validate_job(None)` is refused: `null` is a card's way to say "no job", not a job spec. |
