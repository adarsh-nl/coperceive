# ADR 0027 — Plan parity: the run's own GPU request and node features, the module guard, and a job that loads no modules

Status: proposed

## Context

[ADR 0021](0021-app-model-runs-follow-the-cli-slurm-job.md) makes `coperceive model run --slurm` the reference for the app's job script and lists what may differ. Under "everything else is identical" it names `--gres=gpu:1` with the manifest's `--constraint`, and `module purge` followed by the module loads. Three things have changed or come to light since:

1. A run can now ask for its own GPU request (`gpu:<n>` or `gpu:<type>:<n>`) and its own node features, on the CLI and in the app.
2. Both sides now write a guard before their module lines: a job that loads modules and has no `module` command stops with a message instead of failing with "command not found".
3. A parity case with no modules on either side did not exist. The new one shows a difference that is older than this change: the CLI has always written `module purge`, also in a job that loads nothing, and the app writes no module line in such a job.

## Decision

- **The header stays identical.** `--gres` and `--constraint` are the same on both sides for the same inputs. The value is the run's own when given, otherwise the manifest's, otherwise the default. Both sides refuse the same texts, held by one shared vector file that both test suites read.
- **The guard is identical.** A job that loads modules has the same guard lines on both sides, before `module purge`.
- **One more remaining difference**, added to ADR 0021's table by this ADR:

| Line(s) | CLI | App | Why |
|---|---|---|---|
| Module line in a job that loads no modules | `if command -v module >/dev/null 2>&1; then module purge; fi` | none | The CLI clears the modules its submitting shell had loaded, as it always did, and now only when the batch shell has `module`. The app has never cleared them in such a job. Making the two equal changes what existing jobs inherit on one side or the other, so it is left as it is and listed. |

  `tests/fixtures/plan_parity/allowed_differences.json` lists it as the row `module_purge` for the case `no_modules`, and `tests/test_plan_parity.py` allows no other case to lack `module purge`.

## Consequences

- A CLI job that loads no modules starts with no inherited modules where the batch shell has `module`; the same job from the app keeps whatever its submitting shell had loaded. A user who moves such a run between the two can see different library versions.
- The row can be removed later in one of two ways. The app writes the same guarded line: app jobs that load no modules then stop inheriting modules, which breaks a set-up whose start-up files load something the environment needs. Or the CLI writes nothing: CLI jobs then start inheriting them. Either is a visible change and needs its own decision.
- ADR 0021 stays as written; its list of identical lines is read together with this ADR.
