# ADR 0024 — The reproducibility capsule is repro card version 2

Status: proposed

## Context

A repro card (version 1) describes a finished run: dataset, checkpoint, environment and scores. It cannot be run again. It does not record the partition, CPUs, memory, time limit or job script. It keeps one value for each flag, so a flag given several times is cut to its last value. A run started from the command line has no arguments on its card at all. The card's id includes the export time, so the same run exported twice has two ids.

v0.2 needs one document that says what was asked for (an experiment), what happened (a run), and enough about the cluster job to write the same job script again. The app, the CLI, result bundles, the paper export and the planned leaderboard all read it.

Readers that only know version 1 already accept a later card as an envelope, but they still run their leak scan on it. They refuse any string that looks like a host name, an `x@y` address, an absolute path or a `~` path, and any JSON key that contains a credential word such as `token`.

## Decision

1. **A capsule is a repro card with `schema_version` 2.** It is one new schema file, `repro-card-v2.schema.json`, shipped in the package and in `docs/spec/`. The version 1 schema file is frozen. No second document type is added.
2. **Version 2 keeps every version 1 field with its version 1 meaning** and adds four required blocks: `experiment`, `run`, `job` and `results`. Each block has its own definition in the schema and can be checked alone, so the job spec written beside a job script and the block inside a capsule are the same shape.
3. **Version 2 is strict.** A reader that knows it refuses a key the schema does not name. A version above 2 is still an envelope only. A change to the format after release is a new version, not a wider version 2.
4. **No field needs a value the version 1 leak scan refuses.**
   - A repository is `{forge, owner, name, commit}`, never a URL.
   - A path is a named binding: a root role with a relative path, or a file name with a hash. The path itself is never stored.
   - The scratch folder template is a list of path segments, with the leading `/` implied.
   - A name chosen by a user or a plugin (a model option, a config key, a noise setting) is the `name` or `path` of a row, never a JSON key.
5. **Ids come from the content.** The capsule id and the experiment id are the first 12 hex digits of a sha256 over canonical JSON, behind the `card-` and `exp-` prefixes. The experiment id depends only on the experiment block: two machines get the same id when every value in that block is equal, including the file hashes it holds. Whether two sites reach equal hashes has not been measured. The capsule id is the same whenever the card's content is the same, for example when one run is exported twice by the same coperceive.
6. **The job block is a job spec with named bindings.** It holds the resolved inputs of the job script: the selection, the model options in order, the flags, the Slurm header values with a pinned time limit, whether the run set its own GPU request and node features (the script's header says so in a comment line), the estimate that the script's opening comment states, and one binding for each path the plan was given. It is written when the job is planned, beside the job script, and only when every value fits the schema. A job with a value that does not fit, such as a scratch template that does not start with `/`, gets no job spec, and its capsule has `job` set to `null`.
7. **The CLI renderer stays the reference** ([ADR 0021](0021-app-model-runs-follow-the-cli-slurm-job.md)). "The same job command" means what `coperceive model run --slurm` writes for the capsule's job spec.
   - With the same bindings and the same run id, the script is byte-identical.
   - By default a rerun gets a new run id. Then only the tokens that contain the run id differ.
   - The time limit comes from the capsule. It is not estimated again. The comment that says what it was estimated from is written from the capsule too, because it depends on which earlier runs exist.
   - A rerun never adds `--force` by itself.
8. **A rerun refuses by default** when a binding is missing or when a bound file does not match its recorded hash. The user can override this explicitly, and the override is written into the new run's record.

## Consequences

- `coperceive repro check` and bundle open now check a version 2 card in full. Before, any version above 1 passed as an envelope. No released version of Coperceive writes version 2, so no existing file changes its result.
- The format is decided before anything writes it. The [repro card spec](../spec/repro-card.md) says which version `coperceive repro export` writes.
- An app or CLI from v0.1.x opens a bundle that carries a capsule as a later envelope, as long as the capsule passes its leak scan. No field needs a value that scan refuses, but the schema does not prove a file clean: a run id shaped like a host name fits the schema and fails the scan. So whatever writes a capsule runs the leak scan first. A test shows a complete example passing the version 1 scan.
- A repository whose owner or name contains a dot or a slash cannot be recorded in `model.code`; that field is then `null`.
- The leak scan still runs on every card that is checked or opened, whatever the schema says.
- The schema checks one field at a time. Rules across fields, such as an option's binding being present in `bindings`, are checked in code by the part that writes capsules.
- The app's job script still differs from the CLI's on the lines ADR 0021 lists. A capsule records which side wrote its job (`job.renderer.name`).
