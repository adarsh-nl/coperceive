# ADR 0029 — Plan parity for experiments: the app's scoring step names the selected scenes

Status: proposed

## Context

[ADR 0021](0021-app-model-runs-follow-the-cli-slurm-job.md) makes `coperceive model run --slurm` the reference for the app's job script, and [ADR 0027](0027-plan-parity-own-resources-and-module-lines.md) adds the run's own GPU request and node features. The experiment builder maps an experiment (the `experiment` block of a reproducibility capsule) onto the app's existing plan request, so the app plans the job that `coperceive experiment plan` writes for the same experiment and bindings. An experiment brings three things the app's plans did not have before:

1. **A scene selection** (`split.scene_ids`): the run line's `--scene-ids`.
2. **A fault spec** (`fault`): the run line's `--perturb`.
3. **A named protocol** (`eval.protocol`): the CLI writes `--protocol <name>` on the run line and in the scoring step whenever the experiment names one, the default included.

The run line of both jobs carries all three alike. The scoring step is where the two jobs differ. The CLI stages only the selected scenes into the job's scratch folder and scores that copy. The app runs against the scenes folder in place (ADR 0021, "Staging"), so a scoring step without a selection would score every scene of the folder and fail on the scenes the run did not cover.

## Decision

- **The run line is identical.** The app writes `--scene-ids <ids>`, `--perturb <text>` and, for an experiment that names the default protocol, `--protocol default`, and the parity test compares the parsed line field by field, as for every other case. The fault spec is the text coperceive wrote for it (a capsule's `job.perturbation`), passed unchanged: the app checks that the text says what the experiment's `fault` object says and never writes or rewrites a fault spec ([ADR 0026](0026-fault-spec-v2.md)). The app takes only coperceive's canonical layout of that text. An experiment with a fault spec and no recorded text is refused.
- **The options come in one order on both sides.** `coperceive experiment plan` writes the model options that name a path (its `option-<name>` bindings) first, in one fixed order whatever the binding order (the checkpoint, then `ckpt_root`, then the others by name), and then the other options in the order given. That is the order of the app's run line: its checkpoint and `ckpt_root` fields, then its extras, which the mapping fills with the other path options by name and then the other options.
- **One more remaining difference**, added to ADR 0021's table by this ADR:

| Line(s) | CLI | App | Why |
|---|---|---|---|
| The scoring step of a run that selects scenes | `eval run "$RUN_ID" --root "$SCRATCH/scenes" ...` | `eval run <plan id> --root <scenes> ... --scenes <ids>` | The CLI scores the copy that holds only the selected scenes; the app scores the folder in place, so it names them. The same scenes are scored. |

  `tests/fixtures/plan_parity/allowed_differences.json` lists it for the experiment cases (`scoring-eval-run-experiment-*`), and the scoring step's `--protocol` and `--preset` words stay the same on both sides.

## Consequences

- An app job of an experiment with a scene selection scores exactly the selected scenes, as the CLI's job does.
- An experiment whose fault spec has no recorded text (an experiment file written by hand, not a capsule of a run) is planned with `coperceive experiment plan` on the cluster; the app refuses it with that advice.
- The row can be removed only if the app stages its scenes the way the CLI does, which ADR 0021 decided against.
