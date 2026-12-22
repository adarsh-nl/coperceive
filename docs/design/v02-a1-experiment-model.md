# v0.2 A1: experiment model and reproducibility capsule

Design note for item A1 of the v0.2 work. It ships in A1's first PR and is kept up to date by the later parts. It is not user documentation: the user-facing contract is `docs/spec/repro-card.md` and the decision is ADR 0024. Code is cited as `path` and symbol, without line numbers. Sections 1 to 4 were first written at commit `fb530b8`; part a1b was written on `11c31a0`, which contains part a1a, and every symbol cited here was found again there. **Unverified** means read but not run or measured.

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
9. **The scrubber misses `key=/absolute/path` values** unless they contain the exporting machine's own user or host (by reading; a test in part a1b2 confirms it).

## 3. The parts

| Part | Content | User-visible change |
|---|---|---|
| **a1a** (merged) | The capsule format: repro card `schema_version` 2 in one new schema file; version dispatch and standalone block validators in `schema.py`; the spec section; ADR 0024; this note. | None for a writer: export still writes version 1. A version 2 card is now checked in full by `repro check` and bundle open. |
| **a1b** (this PR) | The job spec written at plan time beside the `.sbatch`; no job spec for a job whose values do not fit the schema; dataclasses for experiment, run and job with JSON round trips; content-derived ids; cross-field checks in `check_card`. Three format changes: `job.flags.force`, `job.slurm.estimate`, and `job.slurm.own_gres` with `job.slurm.own_constraint` (section 4). | A new file beside the job script and one more line of plan output, also for each cell of a sweep. `repro check` and bundle open refuse a version 2 card that breaks a cross-field rule or holds a number that is not finite. |
| **a1b2** | Fingerprints (per-scene `boxes.parquet` digests, scenes listing hash, checkpoint sha256 and md5, streamed, never reading point data); capsule export as an opt-in flag of `repro export` (`--capsule`), built from a finished run folder plus its job spec, with `check_card` and the leak scan before anything is written; the scrubber fix of gap 9; the bundle embeds the capsule; the summary builder, and with it the comparison of a summary's AP values in `repro check`. | A new opt-in flag. A card with a `key=/absolute/path` value is scrubbed and refused. |
| **a1c** | `coperceive repro rerun`: bind names to paths, verify fingerprints, rebuild the run options, call `plan_sbatch` with the pinned time, write the script, print it; submitting is opt-in. A pinned-time parameter of `plan_sbatch`. The user guide page and the regenerated CLI reference. | A new subcommand that never submits by default. |

Each part can merge alone. The a1b row of the first plan was one part; it was split at the seam between what plans and checks (a1b) and what reads a finished run (a1b2), because the whole row came to about 1,500 hand-written lines against a limit of about 1,500 for a PR, and the rerun command (a1c) and the experiment commands (item A3) need only the first half. The app side of the rerun (project rule: every operation that builds a cluster job exists in the app and the CLI with a parity test) belongs to item B6; a1c puts its capsule fixtures under `tests/fixtures/plan_parity/` so B6 only adds the app column.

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
- **No field needs a value a version 1 reader refuses.** Its leak scan (`leaks`) refuses host-shaped strings, `x@y`, absolute and `~` paths, and any key containing a credential word. A capsule can therefore always be written that passes it. The schema does not prove a file clean: a run id such as `fusion.v2.io` fits its pattern and is host-shaped to the scan, and the scan also looks for the user and host name of the machine it runs on. So the capsule writer (a1b2) runs `leaks` before it writes; a1a shows a clean scan for its fixture and pins one schema-valid value the scan refuses. The job spec file of a1b is not scanned when it is written: it lies beside a job script that holds every path anyway, and it is scanned as part of the capsule that later carries it. The shapes that follow from the rule:
  - a repository is `{forge, owner, name, commit}`, with patterns that allow no dot and no slash;
  - a path is a **named binding** (`{name, kind, role, relative, file_name, sha256}`), and a model option that names a path holds `{"binding": "<name>"}`;
  - the scratch template is a list of segments with the leading `/` implied;
  - config overrides, model options and the plugin's noise settings are rows (`{path, value}`, `{name, value}`), never object keys; an override `path` is a list of keys, because a dotted string such as `model.net` looks like a host name;
  - summary scores are rows with a numeric `threshold`, because a label such as `AP@0.5` matches the `x@y` rule;
  - the string types of the new blocks refuse `@` and `\`. Free text (`label`, `value`, an option value) allows `/` and `~` only straight after an ASCII letter or digit, which rules out a path at the start, after a space, a quote, `=`, `:` or `|`, a `://`, a drive letter with a path and a network share, and it refuses a numeric address with a port. `relative` refuses a leading `/`, `~` or drive letter, a `..` segment (also with spaces around it), a space at its start or end, and a `/` or `~` straight after a space, a quote or one of `= , : ; | ( [ { <` (the narrower rule, because a folder name may end in any other character). `name` refuses a space at its start or end. A test pins that the copies of one rule in the file are the same pattern;
  - a binding name has no dot (`option-checkpoint`, not `option.checkpoint`): `option.net` is host-shaped, and so are the dotted field names in `unknown` if a field were ever named after a top-level domain (a test pins both).
- **Values that reach a job script hold no control character.** Python's `$` also matches before a final line feed, so every pattern ends in `$(?!\n)`, and the string types exclude the control characters the job renderer refuses (Unicode category Cc: the C0 and C1 ranges and DEL) and the Unicode line and paragraph separators. This is a first filter; a1c validates again when it renders.
- **Ids from content**: sha256 over canonical JSON (`json.dumps(sort_keys=True, separators=(",", ":"))`, the rule `config_sha256` uses), first 12 hex digits. `experiment.id` hashes the experiment without `id`. It depends only on that block, which holds no path, but two sites get the same id only when every hash in it is equal, and that is **unverified**: `model.manifest_sha256` is the sha256 of the plugin manifest's bytes (`manifest_sha256` in `coperceive/models/spec.py`), and a manifest may name a site's interpreter; `split.listing_sha256` is produced on the site too. Computing the id of one experiment on two machines would verify it. The card `id` hashes the card without `id` and `created_utc`; it also covers the exporter's `coperceive` block and the role-relative `paths`, so it is stable for one exporting checkout and profile. a1a fixes the rule and the shape; a1b computes and checks it (`experiment_id`, `card_id` and `capsule_problems` in `coperceive/repro/capsule.py`).
- **`run` is built from an allow list**, never by copying `provenance`: that object holds the compute node's name, the checkpoint's absolute path and path-valued options. `run.timings` is closed to the five names coperceive writes (`staging_s`, `conversion_s`, `inference_s`, `per_sample_s`, `wall_s`), each required and a number or `null`. A plugin may report a timing under any name (`_configured` in `coperceive/models/protocol.py` accepts every key, and `run_batch` with `_timings` in `coperceive/models/batch.py` copies them into `provenance.timings`), and a name such as `tokenize_s` is a credential key to a version 1 reader; the writer leaves such a timing out.
- **`job` may be `null`**: a local run, or a run from before the job spec existed. Such a capsule describes a run and cannot be run again.
- **`results.summary`** follows `aggregate` and `pooled_ap` in `coperceive/evaluation/report.py`: the counts, precision and recall, and per threshold the pooled mean AP over all classes and over the model's classes, plus the pooled AP per class. With a summary present, `metrics.by_scene` may be left out, so a capsule for a full split stays small.

Binding names (the format reserves them; a1b's writer follows this list unchanged): `manifest`, `scenes`, `out`, `python`, `logs`, `results`, `coperceive`, `raw`, `media-<n>`, `artifacts`, `eval_config`, `plugin_python`, `option-<name>`. `media-1` is the first `--media-root`. A binding name may be 128 characters long and an option name 64, so `option-<name>` always fits.

**A job spec is written only when every value fits the schema** (a1b). The reference renderer accepts more than the format can hold. `validate_scratch_template` in `coperceive/models/slurm.py` accepts a template without a leading `/`, with a doubled or final `/`, or with a `.` segment; the segment list means "leading `/` implied" and refuses empty and `.` segments. Recording `scratch/$SLURM_JOB_ID` as segments would make a rerun render `/scratch/$SLURM_JOB_ID`, a different folder that the job's exit trap then removes. The same holds for a module name with `@` (the manifest allows it; free text refuses it), an option name over 64 characters, and an option value the free-text rule refuses. In each case planning says which value does not fit, why, and what to change, still writes the job script, and writes no job spec; a capsule of that run has `job` `null` and cannot be rerun. a1b pins it with `test_no_job_spec_when_the_scratch_template_does_not_fit_the_segment_list` in `tests/test_repro_job_spec.py`.

**How a1b writes the job spec** (`plan_job_spec` in `coperceive/models/jobspec.py`, called at the end of `plan_sbatch`; `write_plan_files`, and `write_plan` through it, writes the text the plan carries):

- **The plan is finished first.** The job spec is made from the finished `SlurmPlan` and its inputs and is attached with `dataclasses.replace`, so the script cannot depend on it. A value that does not fit gives `job_spec` `None` and a one-line `job_spec_note` (`no <run_id>.job.json written: ...`); planning never fails because of the job spec. The note says what does not fit, why (for a text the schema refuses, the schema's own description of the rule, through `rule_text`) and what to change. Its fixed words never hold the word "job" followed by a space, because the command prints `job <id>` after a submit and an existing test looks for exactly that text. `write_plan_files` removes a job spec left by an earlier plan of the same run id when the new plan has none.
- **Writing the file cannot stop a plan either.** The script and its lists are written first, as at the base. An `OSError` while the job spec is written or an old one is removed (a folder of that name, a file that is read-only, no right to delete in a shared output folder) is caught there and becomes the note, so the command still prints the script and still submits when asked. `write_plan` keeps its result, the script's path; `write_plan_files` returns the script, the job spec's path or `None`, and the note, and the two commands print from that.
- **A sweep says the same for each cell.** `emit_slurm_files` returns what `write_plan_files` returned for each cell, and `robustness sweep --slurm` prints a cell's note straight after its `wrote` line and one line that counts the job specs. It prints no `wrote` line for a job spec: an existing test counts those lines.
- **Header values are read from the plan's resolved fields** (`plan.gres`, `plan.constraint`, `plan.partition`, `plan.cpus`, `plan.mem_gb`, `plan.time`, `plan.modules`, `plan.interpreter_module`, `plan.scratch_template`), never from the command line or the manifest. Another part of v0.2 lets a run set its own GPU request and node features; because `plan_sbatch` stores what it resolved in those same fields, the values reach the job spec without a change to the writer. A test builds a job spec from a plan whose `gres`, `constraint` and `time` were replaced and finds the replaced values in it. The resolved values are not all of it, though: that part also writes a comment line into the script's header for a value the run set itself, and a resolved value does not say where it came from (a run may ask for exactly what the manifest would have given). The job spec therefore records two facts beside the values (format change 3, in both schema copies, both required), `slurm.own_gres` and `slurm.own_constraint`, taken from the plan (`plan.own_gres`, `plan.own_constraint`); a test writes the header's comment lines again from the job spec for all four combinations.
- **`model` is the resolved key**, since the inner command always passes `--model`. `scene_ids`, `agents` and `source` are as given.
- **Format change 1: `job.flags.force`.** `--force` is a token of the job script (`_run_command`), and the version 2 schema of a1a had no place for it, so a job planned with `--force` could not be rendered again byte for byte. The flag is now a required boolean of `flags`, in both schema copies. A rerun still never adds `--force` by itself (section 6): it renders the flag only when the capsule records it.
- **Format change 2: `job.slurm.estimate`.** Lines 2 to 4 of every script are a comment that says where `--time` came from: the source sentence, the seconds for staging, conversion and one sample, the sample count and, for a dependency closure, each model's part. The seconds are the manifest's, or the timings of the newest earlier run under `--out` (`estimate_from_runs`), so the same bindings give another comment on another day (a test of this part plans the same inputs before and after such a run and gets two comments). With only `time` pinned, a rerun could not write the same bytes and `script_sha256` could never be confirmed. `plan_sbatch` now keeps what it resolved in `SlurmPlan.estimate_samples` and `SlurmPlan.estimate_parts` (one `EstimatePart` for each model of the closure, in order, with `source` `manifest` or `earlier-run`), and the job spec records them as `estimate: {samples, models: [{model, source, staging_s, conversion_s, per_sample_s}]}`, required, in both schema copies. Only the parts are stored: the comment's totals are their sums in closure order, which is how the renderer adds them, so no second number can disagree with them. The seconds are stored as the numbers they are; the comment prints them with `%g`, so equal numbers give equal text. `time` stays the limit itself, and nothing ties it to the estimate in the format: a rerun writes each from what the capsule records. Found by reading the renderer line by line against the job spec, as `--force` was. A test writes the comment again from a job spec alone, for the manifest source, for an earlier run and for a closure of two models, and compares it with the script.
- **What the job spec does not repeat.** Values that the renderer reads from a file behind a binding stay in that file: the plugin name, the secrets list, the closure and its transient artefacts come from the manifest (bound and hashed), and the two file lists come from the scenes folder. A checkpoint option whose value is the manifest's default is of this kind too: the job stages that path, and no binding names it, because it is not an input of the plan (`_input_bindings`). So the rule is "the job spec plus the files behind its bindings give the same script", and the spec page says it that way.
- **The renderer's commit is asked once for each tree in a process** (`_checkout_commit`), because each ask is a `git` call with a 2 second limit and a sweep plans once per cell. It is the commit that is checked out; changes that are not committed are not looked for, since `git status` on a large tree on a shared file system can take longer than planning itself. The spec says so. The schema is parsed once for each process as well (`_schema` in `schema.py`).
- **Paths are bindings; hashes are taken only where they are cheap.** The manifest and the evaluation config are hashed at plan time (two small files). The checkpoint and the scenes folder are not: a checkpoint can be gigabytes and planning runs on a login node, also once per cell of a sweep. Their `sha256` is `null` in the job spec, and a1b2 fills it in the capsule from the finished run, where the run's own md5 of the checkpoint proves that the hashed bytes are the ones the run loaded.
- **An option is a binding** when it is a staged checkpoint option that was given, or when its value is an absolute or `~` path that exists on the planning machine (`file` or `dir`). Anything else is text, a relative path included, because the job passes it on unchanged. An absolute path that does not exist gives no job spec, because it is not known to be a file or a folder; the note says so.
- **`file_name` is only a hint.** It is left `null` when the last path segment does not fit the format's rule for a name, asked through `fits(value, "name")` so the rule is not written twice.

What the schema cannot say, and a1b's `check_card` therefore checks in code (`capsule_problems`), only on a card the schema accepts: every `{"binding": name}` exists in `bindings`; `job.run_id` equals `run.run_id`; the top-level `checkpoint`, `perturbation` and `split.scene_ids` agree with the `experiment` block, compared as canonical JSON, because to Python `1`, `1.0` and `True` are equal and to an id they are three contents; `metrics.by_scene` is absent only when a summary is present; each id matches its content. a1b added two rules of the same kind while writing the checks: a binding name is listed once, and with `experiment.split.scene_ids` present, `scene_count` and `scene_ids_sha256` are those of the list. `_check_metrics` in `export.py` reported "metrics.by_scene is missing" for a card without `by_scene` when it was given a predictions root. It now compares a summary-only capsule with the run folder: `scenes_evaluated` against the number of scored scenes, and each row's five counts against the sums of the scenes' `metrics.json` files. A summary must also have a row for every output the scenes score and one for all outputs pooled. Computing the AP values again needs the summary builder and a scenes folder, so that comparison comes with the exporter in a1b2.

**A version 2 document is JSON all the way down.** The schema keywords cannot say that a number is finite, and Python's `json` reads and writes `NaN` and `Infinity`. `validate_card` for version 2 and the four block validators therefore also walk the document (`_json_problems` in `schema.py`) and report a number that is not finite, a key that is not a string and any other Python object, with its path. `canonical_json` writes with `allow_nan=False` and raises `ReproError`, so no id is ever computed over text that is not JSON. `Experiment` asks the schema with a placeholder id before it computes the real one, so a value that is not JSON is a problem of `problems()` and a `ReproError` of `to_json()`, never a `TypeError`. Version 1 is frozen and checked as before. A scene id that is half of a surrogate pair fits the rule for a name and has no UTF-8 form; `scene_ids_sha256` hashes it as the three bytes the encoding rule gives (`surrogatepass`), so the check answers instead of raising.

## 5. Interfaces

a1a, in `coperceive/repro/schema.py`:

- `SCHEMA_VERSION = 1` (what export writes, unchanged) and `CAPSULE_VERSION = 2`.
- `schema_text(version=1)`, `load_schema(version=1)`, `repo_schema_path(version=1)`: the default keeps every existing caller's behaviour; an unknown version raises `ReproError` naming the versions that exist.
- `validate_card(instance, schema=None)`: version 1 and version 2 each against their schema; above 2 the envelope; below 1 refused.
- `validate_experiment`, `validate_run`, `validate_job`, `validate_results`: one block against its definition in the version 2 schema. Problems start with `$`, the block's own root. `validate_job` refuses `None`: only the `job` of a card may be `null`.
- `SCHEMA_KEYWORDS`: every keyword the checker applies. It now includes `maxLength`, `minItems`, `maxItems`, `maximum` and `minimum` on any number. The checker skips a keyword it does not know, so a test walks the version 2 schema against this set.

a1b:

- `coperceive/repro/capsule.py`: `canonical_json` (raises `ReproError` for a value that is not JSON), `content_id`, `experiment_id`, `card_id`, `scene_ids_sha256`, `capsule_problems`.
- `coperceive/repro/experiment.py`: `Experiment`, `RunRecord`, `JobSpec` and the dataclasses of their parts (among them `Estimate` and `EstimateModel` for `job.slurm.estimate`), each field a JSON key of the same name. `from_json` asks the schema first and `to_json` asks it before returning, so the classes hold no rule of their own; `problems()` returns the schema's list without raising. `Experiment.id` is derived, and `Experiment.from_json` refuses a block whose id is not its content. `scratch_segments` and `scratch_text` convert a scratch template.
- `coperceive/repro/schema.py`: `fits(instance, definition)`; `rule_text(pattern)`, the schema's description of a named string rule; the JSON walk inside `validate_card` (version 2) and the block validators.
- `coperceive/models/jobspec.py`: `plan_job_spec(plan, ...) -> (text or None, note)`; `write_job_spec(path, run_id, text, note) -> (path or None, note)`, which never raises `OSError`.
- `coperceive/models/slurm.py`: `SlurmPlan.job_spec` (the text of the file, or `None`) and `SlurmPlan.job_spec_note`; `SlurmPlan.estimate_samples` and `SlurmPlan.estimate_parts` (`EstimatePart`); `job_spec_path(out_root, run_id)`; `write_plan_files(plan, out_root, run_id) -> PlanFiles(script, job_spec, job_spec_note)`; `write_plan` returns the script's path as before and also writes `<out>/.slurm/<run_id>.job.json`.
- `coperceive/robustness/sweep.py`: `emit_slurm_files(options)`, one `PlanFiles` for each cell; `emit_slurm` returns the script paths as before.
- `coperceive/repro/export.py`: `check_card` calls `capsule_problems`; `repo_commit(root)`.

Planned for the later parts (names may still change): a parameter of `plan_sbatch` that pins the time limit and the estimate of a job spec, so that it writes the header and the opening comment from them; `repro export --capsule`; `repro rerun <capsule> [--profile FILE] [--bind NAME=PATH] [--run-id ID] [--submit]`.

## 6. Rerun rules (decided; built in a1c)

- The reference is the CLI renderer (ADR 0021). Same bindings and same run id: a byte-identical script. Default: a new run id, and only tokens containing the run id differ.
- The time limit is pinned from the capsule, never estimated again. The opening comment, which states the estimate, is written from `job.slurm.estimate` and not from the runs that lie under `--out` at the time of the rerun. Byte identity therefore covers the whole script, comment included, and `script_sha256` is the hash of all its bytes.
- Never an implicit `--force`: the flag is written only when the capsule records it.
- A missing binding or a fingerprint mismatch refuses by default and names the field; an explicit override is recorded in the new run.
- `repro rerun` is not `export rerun`: the second writes a file for the Rerun viewer. The help text and the guide say which is which.

## 7. Risks

- **Two scrub rules for one file.** The bundle exporter scrubs every JSON file a second time with the stricter text rules (`scrub_json`). A relative path whose segment ends in a character other than a letter or digit before a `/` (for example `data_/x`) is rewritten there and would then differ from the capsule exported alone. a1a pins that the fixture survives both scrubbers unchanged; a1b2, which embeds the capsule, decides whether the bundle skips the second pass for a checked capsule or the pattern is tightened.
- **Site names in a shared capsule.** `job.slurm.partition`, `gres` and `constraint` are a site's own names. They are needed for the same job script and are not personal identifiers, but a capsule published on the leaderboard (B12) may want them removed. Left to B12.
- **Scene ids of datasets with an unknown licence.** The format lets a capsule carry `scene_count` and two hashes with `scene_ids` set to `null`. Which datasets need that is a B12 decision.
- **Repositories with a dot or a slash in owner or name** cannot be recorded in `model.code`. Accepted: the alternative is a leak-scan exemption that v0.1.x readers do not have. A7 names one external codebase and it fits.
- **`const` and numbers.** The hand-written checker accepts `1` where a schema says `const: true` and treats `2.0` as not an integer; `jsonschema` does the opposite in both cases. `check_card` separately requires `authoritative is True`. The tests avoid these inputs rather than hide the difference.
- **Three languages.** The app's plan and submit path is Rust; the capsule exporter is Python. The job spec is defined once, by the schema. The fixtures both sides are tested against do not exist yet: a1c adds the capsule fixtures under `tests/fixtures/plan_parity/` and B6 adds the app column. a1b tests the Python writer only, and the app writes no job spec until then (the spec page says that a job planned in the app has `job` `null`).
- **Strict version 2 before any writer exists.** If a1b finds a missing field, the schema changes before v0.2.0 is released; after the release a change is version 3. a1b found two, `job.flags.force` and `job.slurm.estimate`, and changed both schema copies; ADR 0024, still proposed, now names the estimate.
- **GPU nondeterminism.** Byte-identical boxes are documented only for one plugin on one pinned GPU type. For OpenCOOD models the tolerance is unknown until measured; it is stated from the first measured pair (section 8).
- **PR size.** The schema is shipped twice; a1a counts both copies.
- **Ids depend on Python's JSON text.** `64` and `64.0` give different ids, floats are written as Python's `repr` writes them, and non-ASCII characters are escaped. A reader in another language (the app's TypeScript or Rust, the leaderboard's build) cannot check an id unless it produces the same text, and a capsule saved again by such a tool may no longer match its id. a1b checks ids in Python only; B6 and B12 either call that check or treat the id as opaque.
- **Experiment ids across sites.** See section 4: equality is unverified. B12 must not group results by `experiment.id` alone before it is measured on two machines.
- **Length and character limits on text that may hold JSON (unverified).** `job.perturbation` and option values are free text of at most 2,048 characters without `\`. The plans for the fault spec (item A6) and for config overrides (item A3) put canonical JSON into those fields. No size was measured, and `json.dumps` writes a `\` for every non-ASCII character and every quote inside a string, so such a text would be refused. A6 and A3 measure real specs; if they do not fit, the limit or the field's type changes before v0.2.0 is released, or that job gets no job spec.
- **The renderer's commit and uncommitted changes.** `job.renderer.coperceive_commit` is the commit checked out when the job was planned. A tree with changes that are not committed plans with code the commit does not describe, and planning does not detect that (see section 4 for why). `script_sha256` is the check that does not depend on it: a rerun that gets other bytes says so.
- **Cost at plan time (unverified, not measured).** Each plan now reads the manifest and the evaluation config once more for their hashes and asks the schema a handful of times; the schema is parsed once for each process and `git rev-parse` runs once for each coperceive tree, so a sweep pays both once and the hashes once per cell.
- **A checkpoint that is the manifest's default.** The script stages it, but the inner command is not given the staged path for an option that was not passed (`_run_command` in `coperceive/models/slurm.py` rewrites only the options in `options.options`), so that run reads the checkpoint from the shared path. This is the base's behaviour and outside a1b; the job spec has no binding for such a path (section 4).
- **Numeric addresses.** Free text refuses `number.number.number.number:port`. A bare dotted quad is accepted, because a version with four parts has the same shape. The version 1 leak scan does not look for either. a1b2's scrubber work decides whether the writer looks at option values more closely.

## 8. Real verification plan

Nothing in a1a touches real data, a model or the cluster: it is a format and its validation. The real check of A1 runs after a1c, in jobs, with outputs in the mission's work area:

1. Run a small evaluation of one strict-loading model on a few prepared scenes on one GPU, submitted with the CLI so the job spec exists from the start.
2. In a short CPU job, export the capsule, run `repro check` on it, and search it for the cluster's user name, host names and home folder. None may be present.
3. In a short CPU job, run `repro rerun` without submitting and compare the script with the original. Expected: only tokens containing the run id differ.
4. Submit the rerun on the same GPU type, within the mission's GPU limits.
5. Compare per-scene `boxes.parquet` sha256 and the pooled AP at each threshold. If the digests are equal on the same GPU type, the tolerance is exact. Otherwise the largest AP difference is reported as measured and justified.
6. Confirm in the rerun's `run.json` that `cache_hits` is 0 and `frames_run` is above 0.
7. Once, as a negative check: capsule an older run that has no job spec and confirm the capsule says so (`job` is `null`) and the rerun refuses.

The PR that reports this states the command, date, job ids, hardware in general terms and the measured result.

## 9. Decisions

| Part | Decision |
|---|---|
| plan | Capsule = repro card `schema_version` 2 in one new schema file with definitions for experiment, run, job and results; version 1 file frozen; no URL-shaped or path-shaped string. |
| plan | Rerun rules of section 6. |
| plan | Tolerance stated from the first measured pair. |
| plan | Capsule and experiment ids are derived from content. |
| plan | `coperceive repro rerun` keeps the name the v0.2 plan gave it, although `export rerun` already exists. |
| a1a | Scratch template as a list of segments (not a string with the slash implied): each segment is checked alone and no string in the file starts like a path. |
| a1a | Override `path` as a list of keys; noise settings as rows; nullable fields as type lists so a problem names the field. |
| a1a | `job` may be `null`; every other block is an object with nullable leaves. |
| a1a | Version 1 fields keep their loose text types, except `checkpoint.file_name` and `paths[].relative`, which take the stricter types. Part of what those refuse the leak scan refuses too (a leading `/` or `~`, `@`); a backslash, a `/` inside a file name, a `..` segment, control characters and the length limits are new refusals in version 2. |
| a1a | `timings` is a closed object of five required seconds values (number or `null`). Its keys in `run.json` are not all written by coperceive: a plugin may add its own. |
| a1a | Free text allows `/` and `~` only after an ASCII letter or digit (not a list of separators to refuse: a list always misses one). `relative` keeps a list, because folder names are wider. |
| a1a | `validate_job(None)` is refused: `null` is a card's way to say "no job", not a job spec. |
| a1b | The a1b row is split into a1b and a1b2 at the seam between planning and checking, and reading a finished run. |
| a1b | `job.flags.force` is added to the format, so a job planned with `--force` has a job spec that renders the same script. The other choice, no job spec for such a plan, would have made a forced run impossible to run again. |
| a1b | The job spec is built from the finished plan and attached to it; the script never depends on it, and a value that does not fit is a one-line note, never an error. |
| a1b | Plan time hashes only the manifest and the evaluation config. The checkpoint and the scenes are hashed when a capsule is exported. |
| a1b | An option value is a binding when it is the staged checkpoint or an absolute path that exists; otherwise it is text. No list of "path-like" option names is kept. |
| a1b | The dataclasses check nothing themselves and ask the schema on the way in and on the way out; values are never converted, so `64` stays `64`. |
| a1b | `check_card` runs the cross-field rules only when the schema accepts the card, and also checks that binding names are unique and that the scene count and scene id hash are those of the listed ids. |
| a1b | A summary-only capsule checked against a predictions root has its counts compared with the scenes' files; before, the check said `by_scene` was missing. |
| a1b | `job.slurm.estimate` is added to the format: the parts the script's opening comment is written from. The other choice, a fixed comment for a rerun and a `script_sha256` that leaves those lines out, would have made "byte-identical" mean something else than the bytes of the file. |
| a1b | Only the estimate's parts are stored, not their totals, so nothing in the block can disagree with itself; nothing ties `time` to the estimate. |
| a1b | Writing or removing the job spec file never stops a plan: `write_plan_files` turns an `OSError` there into the one line the command prints. `write_plan` and `emit_slurm` keep their results; `write_plan_files` and `emit_slurm_files` return the rest. |
| a1b | A sweep prints a cell's note after its `wrote` line and one count line, and no `wrote` line for a job spec. |
| a1b | The note says what does not fit, why, in the schema's words where it has them, and what to change. |
| a1b | A version 2 document must be JSON all the way down (finite numbers, text keys); version 1 is checked as before. Agreement between repeated fields is by canonical JSON. |
| a1b | A scene id that is half of a surrogate pair is hashed with `surrogatepass` instead of refused: the schema's rule for a name accepts it, and the check has to answer for every card the schema accepts. |
| a1b | A path written in the manifest (a checkpoint option's default) gets no binding; the manifest's own binding and hash cover it. |
| a1b | The renderer's commit is the checked-out commit, asked once for each tree in a process; uncommitted changes are not looked for. |
