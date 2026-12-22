# ADR 0025 — Evaluation presets are locked data, recorded beside the config

Status: proposed (2026-12-21, for v0.2). It adds to [ADR 0010](0010-eval-predictions.md) and changes nothing in it: the evaluation config, its defaults and `protocol: default | legacy` stay as they are. The design note with the source of every preset value is `docs/design/v02-a2-evaluation-presets.md`.

## Context

A result already carries the rules that produced it: `eval run` copies the resolved config into every `metrics.json` and writes its SHA-256 into `evaluation.json` as `config_sha256`. What a result cannot say is which *named* rule set those values are, and what that rule set assumes that the evaluator cannot see: the dataset, the split, the classes, the noise setting. The repository documents several rule sets in prose only, such as the four columns of the Griffin acceptance table and OpenCOOD's three IoU thresholds, and anyone who wants one has to rebuild its YAML by hand.

Three things constrain the answer:

- Config equality decides whether scenes can be pooled, a config without the protocol keys is read as legacy, and `config_sha256` is the hash of exactly the config. A new key inside `config` would break all three for every stored result.
- The evaluation config cannot express every protocol the docs cite: no rectangular range, no N-point or nuScenes-style AP, no 3D IoU ([What the evaluator computes](../eval-spec.md), Part C).
- The word "preset" already means a dataset download preset.

## Decision

1. **A preset is data.** The built-in presets live in one YAML file inside the `coperceive.evaluation` package. Each has an `id` (lowercase, ending in a version, such as `coperceive-default-v1`), the full evaluation config with every key written out, and `requirements` (`dataset`, `split`, `classes`, `noise`, `min_prediction_score`) that are declared and not enforced by the evaluator. There are no user-defined preset files.
2. **A preset is locked.** Its hash is the SHA-256 of the canonical JSON (sorted keys, no spaces) of `{"id", "config", "requirements"}`, with `config` as `metrics.json` stores it. A test pins the hash of every shipped preset. A change to a config value or a requirement is a new preset with a new versioned id, never an edit.
3. **Every value has a source.** For each config key and each declared requirement a preset names where the value comes from, or says it is unverified and what would settle it. Titles, sources and deviations are outside the hash, so a citation can be corrected.
4. **A protocol the config cannot express is not faked.** It ships as a declared approximation, with `approximates` and a non-empty list of `deviations`, or it is documented and not shipped. The list holds the differences the repository documents and says what it does not cover.
5. **A result records its preset beside its config, never inside it.** `evaluation.json` and every `metrics.json` written by `eval run` or `model run --evaluate` gain an optional `preset` key: `{"id", "sha256"}`, or `null` when no preset was named. Both formats stay at version 1. `config`, `config_sha256`, config equality and legacy detection do not change.
6. **Nothing is inferred.** A config that equals a preset's is not attributed to it, and a result without the key is never labelled with a preset.
7. **`--preset` is an explicit choice.** It takes precedence over the protocol a run recorded in `run.json`. `--protocol` and `--config` may repeat what the preset locks; one that says something else is an error that names both values and says which flag to drop. A config file is compared as resolved, on every key: a key it does not state takes its default, so a partial file agrees with a preset only where the defaults agree too.
8. **User-facing text says "evaluation preset".**

## Consequences

- Two results scored under the same preset id and hash were scored under the same rules and the same declared assumptions. Later work builds on that: the compare warning for different presets, the experiment and capsule formats, the leaderboard's "never rank across presets".
- A recorded preset says which rules were asked for. It does not say the run met the requirements. `eval run --preset` therefore sets each declared requirement against what `run.json` records and writes the result beside the preset: `matches`, `contradicts`, or `not reported` when the run records nothing to compare with. A contradiction is a warning, and an error only when the user asks for that.
- The pairing gate of the cooperative counts, the bin edges of `eval compare --by` and the evaluator's version are not in the config, so they are not in the hash either.
- Presets with different threshold lists or protocols still cannot be compared: the existing refusals of `eval compare` stay.
- A preset that turns out to be wrong cannot be fixed in place. It stays, and a `-v2` is added beside it.
- Requirement values are labels (`griffin-25m`, `val`, `none`), not identifiers: no run or scene records a dataset or a split today, and the noise setting has no vocabulary. They are hashed, so they are locked. Work that checks a run against them maps the run's metadata onto the labels and never renames them.
- The hash covers every key of the evaluation config, so a key added to the config later would change every hash at once, and hashes recorded in results would stop matching. The change that adds a key must leave it out of a preset's hashed body when its value reproduces the evaluator's behaviour before the key existed; a preset that sets it otherwise is a new id. No pinned hash may change, and the test that pins them is the check.
