# v0.2 A2: evaluation presets, and the vehicle-side mAP gap

Written on 2026-12-21 for `release/v0.2.0`. Code and docs are cited as `path:line` at the base commit `fb530b8`; files this work changes (`docs/eval.md` after line 79, `docs/spec/predictions.md`, and `commands.py`, `report.py` and `scoring.py` of `coperceive/evaluation/`, and the tests) are cited by section or symbol instead. **Unverified** means not checked here; what would settle it is stated next to it. The decision is [ADR 0025](../adr/0025-evaluation-presets.md). Section 9, written on 2026-12-22, records what part A2b added and decided; where an earlier section spoke of A2b as future work it now says what was done. Section 10, written on 2026-12-24, does the same for part A2c, the app.

An *evaluation preset* is a named, locked rule set for `coperceive eval run`. The bare word "preset" already means a dataset download preset (`coperceive/catalog/datasets.yaml:35`, `coperceive download griffin --preset`), so everything a user reads says "evaluation preset".

## 1. What exists

| What | Where |
| --- | --- |
| The evaluation config: 11 keys, every one validated, an unknown key refused | `coperceive/evaluation/config.py:54-69`, `:116-193` |
| The defaults: BEV IoU at 0.5 and 0.7, display 0.5, no range, operating point 0.3, per-frame ranking, connected-union ground truth, 70 m | `coperceive/evaluation/config.py:72-80`, `:65-69` |
| One two-value switch, `protocol: default \| legacy`, which sets `ranking_scope` and `gt_scope` and is not recorded | `coperceive/evaluation/config.py:29-33`, `:129-137` |
| The resolved config copied into every `metrics.json` | `coperceive/evaluation/config.py:196-212`; `docs/eval.md:42` |
| `config_sha256` in `evaluation.json`: the SHA-256 of that config as canonical JSON | `coperceive/evaluation/scoring.py::config_sha256`; pinned by `tests/test_model_run_evaluate.py::test_evaluate_writes_the_metrics_eval_run_writes` |
| `eval compare` refuses different threshold lists and different protocol labels, and prints a `note:` for any other config difference | `coperceive/evaluation/commands.py::_compare`; `coperceive/evaluation/report.py::config_note` |
| A run whose scenes were scored under different configs is refused | `coperceive/evaluation/report.py::collect` |
| Legacy detection: a stored config without `ranking_scope` or `gt_scope` is legacy | `coperceive/evaluation/report.py::config_protocol_label`; `docs/eval-spec.md:73` |

What is missing: a rule set has no name. A result says which eleven values produced it, but not that they are, say, the acceptance rule set of the Griffin table, and nothing records what a rule set assumes that the evaluator cannot see (the dataset, the split, the classes, the noise).

## 2. The mechanism

**Data.** `coperceive/evaluation/presets.yaml` ships inside the package, as `coperceive/catalog/datasets.yaml` and `coperceive/adapters/builtin/*.yaml` do (the wheel takes every file under `coperceive/`, `pyproject.toml:64-68`; no packaging change). Each preset has:

| Field | Meaning | In the hash |
| --- | --- | --- |
| `id` | Stable, lowercase, versioned: `coperceive-default-v1` | yes |
| `config` | Every key of the evaluation config, written out; `protocol` is not allowed | yes |
| `requirements` | `dataset`, `split`, `classes`, `noise`, `min_prediction_score`: what the rule set assumes and the evaluator cannot enforce. `null` is "not declared" | yes |
| `title`, `summary` | For people | no |
| `approximates` | The outside protocol the preset stands in for, or `null` for Coperceive's own rules | no |
| `sources` | For every config key and every declared requirement: a `source`, an `unverified` note that says what would settle the value, or both | no |
| `deviations` | Where it differs from what it approximates; required when `approximates` is set | no |

**Hash.** `sha256` is the SHA-256 of `json.dumps({"id", "config", "requirements"}, sort_keys=True, separators=(",", ":"))`, where `config` is the object `metrics.json` stores (so `50` and `50.0` in the file hash alike). It is a different number from `config_sha256`, which stays the hash of the config alone.

**Locked.** `tests/test_eval_presets.py` pins the hash of every shipped preset. Changing a value of `config` or `requirements` fails that test; the fix is a new preset with the next version in its id. Citations and wording are outside the hash and can be corrected. Presets are built in only: there is no `--preset-file`, so "locked" is something a test can prove.

**Not covered by the hash**, because they are not in the config either: the pairing gate of the cooperative counts (`coperceive/evaluation/evaluate.py:91-92`), the bin edges of `eval compare --by` (its `--distance-bins` and `--visibility-bins` flags) and the evaluator's version (`coperceive_version` in `metrics.json`, `coperceive/evaluation/evaluate.py:940`).

**Command line.**

```bash
coperceive eval presets list [--json]
coperceive eval presets show <id> [--json]
coperceive eval run <run_id> --root <scenes> --preset <id>
```

`--preset` uses the preset's config as it is. The `eval_protocol` a model run recorded in `run.json` does not apply: naming a preset is an explicit choice, as `--protocol` is. `--protocol` and `--config` may repeat what the preset locks ("saying the same thing twice is fine", as `tests/test_model_run_evaluate.py::test_the_runs_protocol_is_used_unless_the_config_says_otherwise` already allows for a protocol and a config file). One that says something else is refused before anything is scored, with both values and what to drop. A config file is compared as resolved, on every key: a key it does not state takes its default, so a partial file agrees with a preset only where the defaults agree too. `docs/release/griffin-eval.yaml:4-5` states only the range and the operating point and is refused beside a Griffin preset on `ranking_scope` and `gt_scope`. Comparing only the stated keys would record, as `config_file`, a file that scores differently when used alone.

**Recording.** `eval run` and `model run --evaluate` write a sibling `preset` object beside the config, in `evaluation.json` and in every `metrics.json`:

```json
{ "config": { "...": "the eleven keys, unchanged" }, "preset": { "id": "coperceive-default-v1", "sha256": "fbba9436..." } }
```

- `preset` is `null` when the run was scored without `--preset`. A hand-written config that happens to equal a preset's is not attributed to it: nothing is inferred from equal values.
- An older file has no `preset` key. Readers treat absent and `null` alike: no evaluation preset recorded. Old results are never labelled with the default preset; their configs often have fewer keys than today's, so no hash could match anyway.
- It is never inside `config`: config equality (`coperceive/evaluation/report.py::collect`), legacy detection (`::config_protocol_label`) and `config_sha256` all read `config` and are unchanged. Both formats stay at version 1; the key is optional, as the protocol keys were when they were added (`docs/eval-spec.md:73`).
- `metrics.json` is the file every reader opens and the only one a result bundle and a repro card carry, so the preset has to be there and not only in `evaluation.json`.
- Library callers of `evaluate_run` (the demo generator, the robustness sweep) do not write the key until they opt in. The sweep opts in with `robustness sweep --preset` (A2b, section 9); without the flag it writes what it wrote before.
- `eval report` prints `evaluation preset: <id> (sha256 <hash>)` under the `protocol:` line when every scored scene records the same preset, nothing when none does, and `evaluation preset: mixed (...)` when scenes disagree (possible after `eval run --scenes`).
- `eval run --preset` prints the same line. In A2a it added, for a preset with requirements, a `note:` that they are declared and not checked; A2b replaced the note by one result line per requirement (section 9).

## 3. The presets, and the source of every value

The repository's code and docs describe eleven rule sets, numbered P1 to P11 in this document. P7, the three OpenCOOD thresholds on the default protocol, is described (`docs/notes/opencood-ap-behaviour.md:19`) but no documented Coperceive run has used it yet. Seven rule sets ship as presets; section 4 says why the others do not.

| Preset id | Rule set | Kind |
| --- | --- | --- |
| `coperceive-default-v1` | P1, the code default | own rules |
| `coperceive-legacy-v1` | P2, `protocol: legacy` | own rules |
| `griffin-25m-acceptance-iou-v1` | P3, Griffin acceptance table, "IoU unmapped" | own rules |
| `griffin-25m-acceptance-iou-mapped-v1` | P4, "IoU mapped" | own rules |
| `griffin-25m-acceptance-centre-v1` | P5, "Centre unmapped" | own rules |
| `griffin-25m-acceptance-centre-mapped-v1` | P6, "Centre mapped" | own rules |
| `opencood-style-v1` | P7 and P9, OpenCOOD's three thresholds on the default protocol | declared approximation |

The four Griffin presets carry the word "acceptance", not the paper's name: they are the rule sets of Coperceive's own documented table (`docs/models.md:258-267`), and the Griffin paper's protocol is a different one (section 8). `coperceive-legacy-v1` restores the v0.1.1 protocol, not every v0.1.1 number (`docs/eval.md:74-79`).

Config values. "D" is the default preset, "L" legacy, "G" the four Griffin presets (Gi the two IoU ones, Gc the two centre ones, Gm the two mapped ones), "O" `opencood-style-v1`.

| Key | Value | Presets | Source |
| --- | --- | --- | --- |
| `criterion` | `iou_bev` | D, L, O | `coperceive/evaluation/config.py:73`. IoU on the x-y plane: OPV2V paper, Sec. V-B (`docs/eval-spec.md:357`); OpenCOOD's footprint IoU (`docs/notes/opencood-ap-behaviour.md:53`) |
| `criterion` | `iou_bev`, `centre` | Gi, Gc | The column headings of `docs/models.md:262` |
| `thresholds` | `[0.5, 0.7]` | D, L | `coperceive/evaluation/config.py:74`. OPV2V paper, Sec. V-B and Table IV; V2X-ViT paper, Sec. 4.2 (`docs/eval-spec.md:357`, `:375`) |
| `thresholds` | `[0.5, 0.7]`, `[4.0, 2.0, 1.0, 0.5]` | Gi, Gc | `docs/models.md:262` ("0.5 / 0.7", "4 / 2 / 1 / 0.5 m") |
| `thresholds` | `[0.3, 0.5, 0.7]` | O | `docs/notes/opencood-ap-behaviour.md:19` |
| `display_threshold` | `0.5` | D, L, Gi, O | `coperceive/evaluation/config.py:75`. Coperceive's own choice; it enters no AP. For Gi: `docs/release/griffin-eval.yaml:4-5` sets only range and score |
| `display_threshold` | `2.0` | Gc | **Not in the repository; checked.** No repository file states it. 2 m is the distance nuScenes uses for true-positive errors (`docs/eval-spec.md:462`). The config stored with the documented centre runs says 2.0 (read on 2026-12-21; PR body, "Real verification"). It enters no AP |
| `class_thresholds` | `{}` | all | `coperceive/evaluation/config.py:76` |
| `ignore_gt_visibility_below` | `null` | all | `coperceive/evaluation/config.py:77` |
| `max_range_m` | `null` | D, L, O | `coperceive/evaluation/config.py:78`; `docs/eval-spec.md:526` |
| `max_range_m` | `50.0` | G | `docs/release/griffin-eval.yaml:4`; `docs/models.md:260` |
| `score_threshold` | `0.3` | D, L, O | `coperceive/evaluation/config.py:79`. Coperceive's own operating point ("the viewer default", `docs/release/griffin-eval.yaml:2`); no outside source is claimed. It enters no AP |
| `score_threshold` | `0.4` | G | `docs/release/griffin-eval.yaml:5`; `docs/models.md:260` |
| `gt_class_map` | `{}` | D, L, O, unmapped G | `coperceive/evaluation/config.py:65` |
| `gt_class_map` | truck and bus to car, motorcycle to bicycle | Gm | `docs/eval.md`, Class vocabulary; `docs/adr/0010-eval-predictions.md:192` |
| `ranking_scope` | `per_frame` | D, O | `coperceive/evaluation/config.py:67`; `docs/eval-spec.md:188-195`. **Unverified:** that the frame order is OpenCOOD's loader order (`docs/eval-spec.md:195`) |
| `gt_scope` | `connected_union` | D, O | `coperceive/evaluation/config.py:68`; `docs/eval-spec.md:131-132`. **Unverified:** the union reading itself (`docs/eval-spec.md:132`) |
| `comm_range_m` | `70.0` | all | `coperceive/evaluation/config.py:69`; OPV2V paper, Sec. V-B, and V2X-ViT paper, Sec. 4.2 (`docs/eval-spec.md:132`). No effect under `ego_only` (L, G) |
| `ranking_scope`, `gt_scope` | `pooled`, `ego_only` | L | `coperceive/evaluation/config.py:33`; `docs/eval.md:60-79` |
| `ranking_scope`, `gt_scope` | `pooled`, `ego_only` | G | **Inferred, then checked.** No file states them. The documented runs are kept under a folder whose name ends in `20261020` (`docs/models.md:251`); the page gives no run or scoring date. If that is their date, they predate 2026-11-16, before which these were the only rules (`docs/eval-spec.md:73`). "Pooled across the 10 val scenes" at `docs/models.md:260` is about scenes, not this key. Re-scoring the acceptance runs under the presets on 2026-12-21 reproduced every scene's stored metrics and `docs/models.md:264-267` (PR body, "Real verification") |

Requirements (all `null` for D and L).

| Key | Value | Presets | Source |
| --- | --- | --- | --- |
| `dataset`, `split` | `griffin-25m`, `val` | G | `docs/models.md:200` (10 scenes, 1,490 frames) |
| `classes` | car, bicycle, pedestrian | G | `plugins/griffin/coperceive_griffin_model/model.yaml:49` |
| `noise` | `none` | G | The documented commands pass no `--perturb` (`docs/models.md:202-246`) |
| `min_prediction_score` | `0.05` | G | `docs/models.md:260`; `plugins/griffin/coperceive_griffin_model/model.yaml:66` |
| `dataset` | `null` | O | Not declared: the rule set is used on OPV2V and on V2XSet |
| `split` | `test` | O | The papers report on the test splits (`docs/eval-spec.md:363`, `:381`) |
| `classes` | vehicle | O | `docs/models/opencood.md:289`; `coperceive/adapters/builtin/opv2v.yaml:116` |
| `noise` | `none` | O | Decision B, `docs/design/opencood-zoo.md:79-84`; `docs/models/opencood.md:299` |

**Requirement values are labels, not identifiers.** Nothing they could be compared with exists today: `run.json` records no dataset and no split (`docs/spec/predictions.md`, `run.json`), a scene records neither (`docs/spec/format.md:11-25`), and the catalog's dataset id is `griffin` with `25m` as a subset of a download preset (`coperceive/catalog/datasets.yaml:22`, `:39`), while `griffin-25m` is the name the docs give that subset. `noise` has no vocabulary either: `eval_noise` in `run.json` is any string (`coperceive/models/protocol.py:504-506`) and `none` is the only value a shipped plugin reports; A6 defines what a noisy run reports, and A2 does not invent values. The labels are hashed, so they are locked with this PR. A2b therefore maps run metadata onto them and never renames them: `run.json` categories onto `classes`, and `provenance.perturbation` with `provenance.eval_noise` onto `noise`. Nothing names a run's dataset or its split, so both are reported as "not reported"; the first plan, to read the split from the evaluated scene ids, was dropped because no file says which scene ids form a split (section 9, decision 3). `dataset` and `min_prediction_score` go beyond the three fields the item names (split, classes, noise); they are there because the Griffin table's rule set states both.

## 4. Rule sets that do not ship as presets

| Rule set | Why not | What would be needed |
| --- | --- | --- |
| P8, robustness sweep cells | Not a rule set of its own: each cell is scored under a config the user names, and the perturbation belongs to the run | Done in A2b: `robustness sweep --preset` scores every cell under one preset and records it in `sweep.json` (section 9) |
| P10, the Griffin toolkit's nuScenes-style mAP | The config cannot express it: one mAP averaged over four centre distances, AP above 10 % recall and precision (`docs/eval-spec.md:462-467`) | Evaluator features, which A2 does not add |
| P11, the bins of `eval compare --by` | Flags of `compare`, not rules of scoring; nothing is matched again inside a bin (`docs/eval.md`, CLI) | Nothing: they stay flags |
| V2X-ViT "Noisy" setting | The noise values are not in the repository, and decision B keeps OpenCOOD runs noise-free (`docs/design/opencood-zoo.md:79-84`). **Unverified:** the values; V2X-ViT paper (arXiv:2203.10638), Sec. 4.2 would settle them | A6's fault spec, then a preset with `noise` declared |
| V2V4Real | Range x in [-100, 100] m, y in [-40, 40] m; BEV or 3D not stated; no 70 m rule (`docs/eval-spec.md:393-395`) | A rectangular range; the paper's IoU type |
| DAIR-V2X VIC3D | Forward-only area, 3D AP, 11-point AP per FFNet (`docs/eval-spec.md:411-417`) | A rectangular range, 3D IoU, N-point AP |
| The Griffin paper's protocol | "AP from the nuScenes benchmark", a 102.4 m square, one car AP per subset (`docs/eval-spec.md:478-483`) | As P10, plus a square range |
| KITTI, PASCAL VOC and COCO, nuScenes itself, later OpenCOOD-style work (`docs/eval-spec.md` B.5, B.6, B.7, B.9) | Cited as conventions to compare with; no Coperceive run uses them. KITTI: 3D or BEV overlap per difficulty level, 40 recall positions (`docs/eval-spec.md:430-435`). VOC and COCO: one IoU threshold of 0.5 or ten up to 0.95, and 11-point, all-point or 101-point AP (`:446-451`). nuScenes: reached only through P10, with a range per class (`:462-467`). Later work disagrees on BEV or 3D IoU, and its matching rule and AP integration are not written, **unverified** (`:494-504`) | N-point AP, 3D IoU, difficulty levels, a range per class |

A rectangular range is an open PM decision in the spec (`docs/eval-spec.md:526`); this work does not settle it by side effect.

## 5. Declared deviations of `opencood-style-v1`

It approximates OpenCOOD's default evaluation at commit `31ba160` as `docs/notes/opencood-ap-behaviour.md` describes it. `eval presets show` prints these with the preset:

1. **Range.** The papers evaluate x in [-140, 140] m and y in [-40, 40] m (`docs/eval-spec.md:359`, `:377`); the config has a radius only, so no range is applied.
2. **Frame order.** Per-frame AP depends on the order of the frames; whether ours is OpenCOOD's is unverified (`docs/eval-spec.md:195`).
3. **Ground truth.** The connected union is our reading of the papers' rule (`docs/eval-spec.md:132`).
4. **Predictions.** The boxes scored are what the checkpoint keeps after its own score threshold (`docs/models/opencood.md:289-292`).
5. **Equal scores.** Ours follow the row order of `boxes.parquet`; OpenCOOD's order is undefined by its code (`docs/eval-spec.md:530`; `docs/notes/opencood-ap-behaviour.md:97`).
6. **IoU at a threshold.** A pair exactly at the threshold passes here (`docs/eval-spec.md:156`); in OpenCOOD a 32-bit IoU can land on either side, an effect the note calls negligible (`docs/notes/opencood-ap-behaviour.md:98`).
7. **Tilted boxes.** Our footprint ignores roll and pitch; OpenCOOD takes the x-y polygon of the corners. Whether the two differ in practice is unverified (`docs/eval-spec.md:536`).
8. **Which rows.** A `fused` output is the row this preset approximates. A `single` output is scored against its own agent's boxes, so it is not the No Fusion number of a table that scores No Fusion against the union, and the papers do not state which set they use (`docs/eval-spec.md:525`). The row over every output is no model's AP (`docs/eval-spec.md:532`).
9. **Noise.** The plugin evaluates every checkpoint noise-free; a checkpoint's `wild_setting` is recorded, never applied (`docs/models/opencood.md:299-303`), so the numbers of a checkpoint trained with noise "aren't comparable with the paper's" (`docs/design/opencood-zoo.md:75`).
10. **No published number is claimed** (`docs/models/opencood.md:394`).
11. **What the list covers.** The differences the repository documents for AP, and not a full comparison: the note did not read OpenCOOD's post-processing, range limits, ground-truth selection or late-fusion merge (`docs/notes/opencood-ap-behaviour.md:101-102`), and its edge cases (no ground truth at all, zero-area boxes, `:99-100`) are left out. Precision, recall and the cooperative counts have no OpenCOOD counterpart (`docs/eval-spec.md:533`).

The other rows of the spec's difference table (`docs/eval-spec.md:523-537`) are not deviations of this preset: rows 1, 5, 6 and 13 record agreement with OpenCOOD at that commit; rows 7, 12 and 15 do not apply under this config (nothing is ignored without a range or a visibility cut, no class has its own thresholds, and the bins belong to `eval compare`); row 9 is coverage, which the `split` requirement declares.

A consequence of its three thresholds: `eval compare` refuses to set a run scored under it beside a run scored at 0.5 and 0.7 only (`coperceive/evaluation/commands.py::_compare`). Choosing `[0.5, 0.7]` instead would have dropped OpenCOOD's 0.3 column; the default preset already covers that case.

## 6. The parts of A2

| Part | Content |
| --- | --- |
| **A2a** (this PR) | This document, ADR 0025, the registry and its data file, `eval presets list\|show`, `eval run --preset`, `preset` in `evaluation.json` and `metrics.json`, the `eval report` line, user docs |
| **A2b** (done, section 9) | A `warning:` in `eval compare` (Markdown and `compare.json`) whenever two runs differ in preset id or hash, beside the existing refusals and `note:`; `robustness sweep --preset` and `sweep.json`; the paper-export caption; `model run --eval-preset` and the Slurm job's argv, with the app/CLI parity case (ADR 0018); the requirement checks against `run.json` (matches, contradicts, not reported). The closed schemas `docs/spec/compare.schema.json` and `docs/spec/robustness-sweep.schema.json` gain their keys there, not here |
| **A2c** (done, section 10) | The app: the chooser in New evaluation, the TypeScript side of the plan field (its Rust side and the renderer are in A2b, section 9), `EvaluationRecord` in Rust and TypeScript, the viewer's scores panel and compare menu |

In `eval compare` the warning can only ever fire for presets that share a threshold list and a protocol label, for example `griffin-25m-acceptance-iou-v1` beside `-iou-mapped-v1`: every other pair is already refused. The viewer's Compare menu (A2c, section 10) checks only the protocol label, so there it can also come up for a pair with different threshold lists, which `eval compare` refuses. `failures.json` and `outcomes.json` carry no config today and are read together with their run's `metrics.json`; whether an exported `failures.json` gains the object is decided with B2.

## 7. Risks

- A preset named after a protocol can be read as that protocol. Mitigation: `approximates` and `deviations` are mandatory together and printed by `show`; only one such preset ships.
- The Griffin presets may not reproduce the documented table under today's evaluator, since defects were fixed after v0.1.1 (`docs/eval.md:74-79`). The presets are then still the documented rule sets; `docs/models.md` would need a note, and the evaluator is not changed.
- A recorded preset says which rules were asked for, not that the run met the requirements. Since A2b, `eval run --preset` reports each requirement as matches, contradicts or not reported. Three of the five requirements can never be anything but "not reported" today (dataset, split, lowest prediction score): the fix is for a run to record them (the experiment record of A1 and A3), not a guess in the check.
- Requirement values are locked labels with no vocabulary behind them (section 3). If A2b needed other strings, the four Griffin presets and `opencood-style-v1` would need `-v2` ids. Rule: A2b maps run metadata onto the labels and does not rename them. It did not need other strings: `tests/test_eval_requirements.py` holds every result's `declared` value equal to the preset's own label.
- The hash covers every key of the evaluation config (`coperceive/evaluation/presets.py::preset_sha256`). A key added to `EvalConfig` later would change all seven hashes at once: the golden test would fail for presets whose rules did not change, and hashes already recorded in results would no longer match the registry (B12's preset-lock check). "New ids for every preset" does not solve it, because the old ids stay in the registry and would have to state the new key too. Rule for the PR that adds a key: the key is left out of a preset's hashed body when its value is the one that reproduces the evaluator's behaviour before the key existed, so no pinned hash changes; a preset that sets it to anything else is a new id. The golden test is the proof. `metrics.json` follows the same pattern: a stored config without the protocol keys reads as the rules before they existed (`docs/eval-spec.md:73`).

## 8. The vehicle-side mAP gap

The board carried "Vehicle-side mAP gap: ours 0.1985 vs paper 0.1682". No evaluation was run and no evaluation code was changed for this section. The numbers below were **read on 2026-12-21 from two evaluation logs** of the Griffin toolkit; they are not new measurements and neither log is in the repository.

**Neither number is a paper value, and neither is a Coperceive metric.**

- **0.1682** is the mAP in the authors' evaluation log shipped beside the released checkpoints (`vehicle-side-eval.log`): three classes, NDS 0.1991, dated 2025-02-21 by its output directory. The repository's history says so itself: "Not a comparison with the paper: no paper table was quoted. The only reference figure on this machine is the toolkit's own evaluation log beside the checkpoint" (`docs/log/2026-10-17.md:155` at `954eb37^`, removed from the tree on 2026-11-17). The word "paper" entered five days later in a board line (`TASKS.md:164` at `6ef2723`, 2026-10-22).
- **0.1985** is the same toolkit's nuScenes-style mAP on our own inference output: Slurm job 627093, 2026-10-17, one NVIDIA A40, the released vehicle-side checkpoint (`checkpoint_md5` pinned at `plugins/griffin/coperceive_griffin_model/model.yaml:19`), the 10 validation scenes, 1,490 samples, NDS 0.2566. The job is the one `docs/adr/0011-live-model-plugin.md:10` describes.
- **The paper's own value is unverified.** The repository quotes no number from the Griffin paper. It records that Table 3 gives one car AP per method and subset (`docs/eval-spec.md:483`), which is not a three-class mAP. What would settle it: Table 3 (p.6) and Appendix B.3 (p.11) of arXiv:2503.06983v2, set against the **car AP** of the two logs (0.477 ours, 0.467 theirs), not against either mAP.

**Same evaluation, different predictions.** Both logs print the toolkit's nuScenes detection evaluation.

| | Ours (job 627093) | Authors' log |
| --- | --- | --- |
| Split and samples | validation, 1,490 | validation, 1,490 |
| Ground truth before / after the range filter | 13,459 / 8,827 | 13,459 / 8,827 |
| Classes | car, bicycle, pedestrian | car, bicycle, pedestrian |
| Predictions before / after the range filter | 402,110 / 402,106 | 402,949 / 402,945 |
| AP: car / bicycle / pedestrian | 0.477 / 0.117 / 0.001 | 0.467 / 0.038 / 0.000 |
| mAP / NDS | 0.1985 / 0.2566 | 0.1682 / 0.1991 |
| Translation / orientation error of matches (mATE / mAOE) | 0.6361 / 0.5481 | 0.8157 / 0.7190 |
| nuScenes tables loaded | 10 scenes, 1,490 ego poses | 47 scenes, 7,000 ego poses |

- The evaluator, the split, the sample count and the ground-truth counts are the same. The predictions are not: the box counts differ, and so do the errors of matched boxes.
- **About 87 % of the gap is the bicycle class**: (0.117 − 0.038) / 3 = 0.026 of the 0.030 difference. Car contributes 0.003 and pedestrian 0.0003. This is arithmetic on the logs' three-decimal values. How many bicycle boxes carry it is unverified: the logs do not print the detection ground-truth count per class.
- No protocol difference between the two logs could be established. The toolkit's matching rule and AP integration are known here only as nuScenes' published definitions (`docs/eval-spec.md:462-467`); its evaluation code was not opened (**unverified**).

**Four earlier hypotheses, all still unverified** (recorded in October 2026 in the archived log, `docs/log/2026-10-17.md:315` at `954eb37^`). None was tested: A2 asks for provenance and a protocol comparison, and both come from files. Each test below is one toolkit evaluation pass (job 627093 took 23 min 36 s on one NVIDIA A40, `docs/adr/0011-live-model-plugin.md:10`) and touches no Coperceive code.

| Hypothesis | The step that would test it |
| --- | --- |
| (a) Different weights behind the authors' log | Evaluate the other vehicle-side checkpoint file the release ships at its top level with the same job, and compare mAP and bicycle AP with 0.1682 and 0.038. The archived log records that this file's bytes differ from the pinned one. The authors' checksum of the file behind their log would settle it without a run |
| (b) Environment (framework versions, GPU model) | Repeat job 627093 unchanged on another GPU model, then in an environment built from the toolkit's own requirements, and compare the prediction counts (402,110) and the per-class AP. In the same environment the drone-side and instance-fusion checkpoints came within 0.001 of the authors' mAP (0.1119 against 0.1127, 0.1447 against 0.1442, same archived log, line 343), which speaks against a general environment effect but does not rule one out for this checkpoint |
| (c) Tables built from the validation scenes only (10) instead of all scenes (47) | Build the nuScenes tables over all scenes, run the same checkpoint, and compare. The model is a streaming tracker, so the order of samples at scene boundaries may matter |
| (d) Released camera images against the authors' local copies | Not testable here. A checksum list of the authors' images, or their statement, would settle it |

**Coperceive's own score of the same boxes is a different quantity.** For the same boxes (job 629288 reproduced job 627093's boxes byte for byte, `docs/models.md:316`), Coperceive's BEV-IoU mAP is 0.088 at IoU 0.5 over all ground-truth classes and 0.175 over the model's three (`docs/models.md:264`). It differs from the toolkit's number in every dimension that matters:

| Dimension | Griffin toolkit | Coperceive acceptance presets |
| --- | --- | --- |
| Criterion | Centre distance at 0.5, 1, 2 and 4 m, averaged into one mAP (both logs print the four per-distance APs and their mean) | BEV IoU at 0.5 and 0.7, or one AP per centre distance |
| AP integration | nuScenes' normalised area above 10 % recall and precision (unverified for the toolkit) | All-point (`coperceive/evaluation/metrics.py:38-80`) |
| Predictions scored | Up to 300 per frame, no score cut: 402,110 | Only boxes scoring at least 0.05: 7,930 (`docs/models.md:253`) |
| Classes | Truck and bus mapped to car, motorcycle to bicycle, mean over three | Unmapped: mean over every labelled class; mapped: `gt_class_map` |

So **no Coperceive preset can reproduce or close this gap, and none was tuned to**. It sits upstream of any metric, in what the model predicted in two different runs.

**What follows for v0.2.** A three-class mAP is never labelled "paper" in the app, the docs or the leaderboard (B12) unless someone finds it in the PDF. The leaderboard seeds only from our own verified runs.

## 9. A2b: compare, sweep, model runs and the requirement checks

Written on 2026-12-22 on the base that holds A2a. Code is cited by symbol.

**What was built.**

| Piece | Where |
| --- | --- |
| The compare warning | `coperceive/evaluation/report.py::preset_warning`, `::recorded_presets`, `::run_presets_json`; printed by `coperceive/evaluation/commands.py::_compare`; written by `coperceive/evaluation/breakdown.py::build_compare` |
| The requirement checks | `coperceive/evaluation/requirements.py`; called by `coperceive/evaluation/scoring.py::score_run`; printed by `coperceive/evaluation/commands.py::print_preset` |
| `robustness sweep --preset` | `coperceive/robustness/sweep.py::preset_eval`, `::_evaluate_cell`, `::_document`, `::requirement_warning`; `coperceive/robustness/commands.py` |
| The paper-export captions | `coperceive/paper_export.py::_preset_note` |
| `model run --evaluate --eval-preset` | `coperceive/models/commands.py::_check_evaluate`, `::_evaluate`; `coperceive/models/slurm.py::evaluate_lines` |
| The app's plan field and renderer | `src-tauri/src/run_plan.rs::requested_eval_preset`, `RunPlanRequest.eval_preset`, `RunPlan.eval_preset`; `src-tauri/src/job_submit.rs::evaluate_lines`; the parity cases `evaluate_with_preset` and `evaluate_with_preset_own_request` (the same scoring step in a job that also sets its own GPU request and node features) |

**Formats.** Every new key is optional, every format stays at version 1, and a file without the keys stays valid (the two closed schemas were extended, not replaced).

| File | New key | Written when |
| --- | --- | --- |
| `evaluation.json` | `preset_requirements`: one `{requirement, declared, result, recorded, detail}` per declared requirement | the run was scored under a preset, or refused by `--strict-requirements` for contradicting one |
| `compare.json` | `run_presets`: per run, the distinct presets its scenes record | at least one compared run records a preset |
| `compare.json` | `warnings`: `{kind, runs, difference, message}` | two runs differ in preset |
| `sweep.json` | `preset`: `{id, sha256}` | the sweep ran with `--preset` |
| The app's saved run plan | `eval_preset` | the plan names one (an empty value is not written) |

Without presets none of these is written, so `compare.json`, the compare Markdown, `sweep.json`, `evaluation.json` and the emitted job scripts are what they were.

**Decisions.**

1. *What counts as a difference in `eval compare`.* Two runs agree when each records one preset over all its scenes and both are the same id and hash, or when neither records any. Everything else warns, with a kind: `id`, `sha256` (one id, two hashes), `missing` (one run only) or `mixed` (a run whose scenes disagree). Each later run is set against the first, as the existing `note:` is. The warning is printed after the note and replaces nothing; the two refusals come first, so only presets that share thresholds and protocol can reach it.
2. *`run_presets` is written also when the presets are equal.* The breakdown tables of the paper export are built from `compare.json` alone and have to name the preset when every run shares one. The alternative, a key only when presets differ, would leave those captions unable to say so. Equal presets still print nothing new in the Markdown.
3. *What each requirement is compared with.* `classes`: `run.json` `categories`, as a set; an empty list (an import of a file without rows) names no class and is "not reported", not a contradiction. `noise`: the label `none` is contradicted by a recorded perturbation that turns anything on; otherwise the plugin's `eval_noise` text is compared with the label. `dataset`, `split`, `min_prediction_score`: always "not reported". The split is not read from the evaluated scene ids (the first plan, section 3): no file says which scene ids form a split, and the name of a scenes folder is a guess. The lowest score is not read from a plugin option: option names are each plugin's own (`min_score` in one shipped plugin, `score_threshold` in another), so one mapping would be a guess for every other plugin.
4. *A perturbation whose fields are all off* (a sweep's baseline cell records `pose_noise_xy: 0.0`) neither contradicts `none` nor matches it: nothing was perturbed, and the run still does not say its inputs were noise-free. `seed` and the spec's own format keys do not count as fields, and a nested block (faults per agent) counts only when a value inside it is on.
5. *The strict flag is `--strict-requirements`,* on `eval run` only. It says what is strict (the preset's requirements) and leaves a bare `--strict` free. It needs `--preset`. The check runs before scoring, since it reads only `run.json`: a refused run writes no metrics, and `evaluation.json` records `status: failed` with the reason. Strictness stops the scoring, not the report: the refused run still prints every requirement line, and its record keeps `preset_requirements` (with `preset: null`, as in every failed record, because nothing was scored under the preset). `model run` and the sweep have no strict mode: a finished model run should still be scored, with the warning. That warning is printed by `model run --evaluate` too, so it names the whole command, `coperceive eval run --preset <id> --strict-requirements`, and not a bare flag that `model run` does not have.
6. *The results live in `evaluation.json`, not in `metrics.json`.* They describe the run, not a scene, and `metrics.json` already carries the preset reference that bundles and repro cards need. The key is absent without a preset, so a record of a run scored without one is unchanged.
7. *The sweep.* `--preset` excludes `--config` (a preset locks every key). Each cell is scored through `score_run`, so it gets the same `metrics.json` key and the same `evaluation.json` as `eval run --preset` (its `command` is `robustness sweep`). `sweep.json` records the preset once and names its one `eval` entry by the preset id. One `warning:` line counts the cells that contradict the preset. `--slurm` emits the same jobs with or without the flag, because the sweep scores when it is run again without `--slurm`. A cell's run id does not depend on how the cell is scored, so a sweep without `--preset` in a folder that a preset sweep used scores the same run directories again; it writes no `evaluation.json` of its own and removes the one it finds (`coperceive/evaluation/scoring.py::discard_record`), so that no record names a preset the cell's metrics were not scored under.
8. *`model run --eval-preset`.* It is passed to the scoring step and recorded nowhere else: `run.json` is unchanged, and a later `eval run` without `--preset` does not inherit it. The refusals reuse `resolve_scoring` and name the flags of `model run` (`--eval-preset`, `--eval-config`). In the job the scoring line ends with `--preset <id>`, after `--protocol` and `--config`.
9. *The app.* The plan request and the saved plan gain `eval_preset`; no screen sets it yet (A2c). The renderer writes the same `--preset <id>` at the end of the scoring line, and a plan without the field renders the script it rendered before (every committed render of the parity harness is unchanged). The app checks the shape of the id, so nothing else can reach the job script, and that the run is scored. It holds no copy of the registry: an id that is not a built-in preset, or one the AP protocol contradicts, is refused by `eval run` in the job (exit 5, the model's output kept). A2c's chooser reads the ids from the cluster and closes that gap before any screen can send the field.
10. *Paper-export wording.* `evaluation preset: <id>` when all agree, `mixed presets: <id>, <id>, none` otherwise, appended to the caption after the protocol; an id under two hashes shows the start of each hash.

**Risks.**

- A sweep under a preset that declares `noise: none` warns about every perturbed cell. That is the intended reading: such a cell is a robustness result, not a result under the preset's assumptions.
- From the app, a mistyped but well-formed preset id cost a finished run its scoring step until A2c landed. Since A2c the app sends only an id the cluster listed, and only for an AP protocol that allows it (section 10).

## 10. A2c: the app

Written on 2026-12-24 on the base that holds A2b. Code is cited by symbol.

**What was built.**

| Piece | Where |
| --- | --- |
| Reading the cluster's presets | `src-tauri/src/run_plan.rs::read_eval_presets` (script `eval_presets_script`, tag `coperceive-check:eval-presets`); the desktop command `list_eval_presets`; `web/src/desktop/local.ts::listEvalPresets` |
| The chooser | `web/src/desktop/NewEvaluation.tsx` (the "Evaluation preset" field under "Score the run after it finishes"); the rule `web/src/desktop/runPlan.ts::chosenEvalPreset`, `::evalPresetFitsProtocol` |
| The plan field | `RunPlanRequest.eval_preset` and `RunPlan.eval_preset` in `runPlan.ts` (the Rust side and the job's scoring line are A2b's, unchanged) |
| The record | `src-tauri/src/job_report.rs::EvaluationRecord.preset`, `::evaluation_preset`; `runPlan.ts::EvaluationRecord.preset`; `scoringSummary` and `JobWatch.tsx` |
| The viewer | `coperceive/evalview.py::runs_for_scene` (`preset` per run); `web/src/viewer/predictionTypes.ts` (`RunInfo.preset`, `EvalSummary.preset`); `web/src/viewer/presetWarning.ts`; `predictions.tsx` and `SidePanel.tsx` |
| One wording for the warning | `tests/fixtures/preset_warning/vectors.json`, read by `tests/test_preset_warning_vectors.py` (against `report.py::preset_warning`) and `web/src/viewer/presetWarning.test.ts` |

**Formats.** No file format changes. The run list of the viewer's HTTP route gains `preset` per run (`{id, sha256}` or `null`); the route's response model is a plain object, so the generated API schema does not change. The app reads `preset` from `evaluation.json`, as A2a writes it.

**Decisions.**

1. *Where the list comes from.* The app asks the cluster's coperceive (`eval presets list --json`, document `coperceive-eval-preset-list` version 1) over the same read-only SSH path as the model list, with the profile's coperceive command as `sh`'s positional parameters. It holds no copy of the registry: the ids it offers are the ones the coperceive that scores the job knows. The list is read once each time a server is chosen, the first time one of its built-in models is chosen (a custom pipeline is never scored by the job). Going back to a built-in model from a custom pipeline keeps the list and the choice; choosing another server (or the first one again) reads that server's list, once its model list is in, and clears the choice.
2. *Only listed ids, never an empty one.* The request carries `eval_preset` only when the run is scored, the id is in the list, and the AP protocol allows it (`chosenEvalPreset`); otherwise the key is absent, so a plan without a preset is the request and the job script it was before A2c. The Rust check of the id's shape (A2b) stays as the second line.
3. *The protocol.* The job passes `--protocol legacy` for a legacy run and nothing for the default one, and `eval run` refuses a preset whose ranking and ground-truth scopes contradict `--protocol`. So with "Legacy (v0.1.1)" only pooled, ego-only presets are offered, and a choice that stops fitting when the protocol changes is not sent. With the default protocol every preset is offered: the preset then decides the rules, as on the command line.
4. *An older coperceive.* Argparse answers `invalid choice: 'presets'` when the cluster's coperceive has no `eval presets`. That is not an error: the chooser is not shown and a sentence says why and what to update, as for a coperceive without `model list --json`. Any other failure, a document of another format or version, an id that is not a preset id or a hash that is not a SHA-256 is an error that refuses the whole list, so nothing unexpected can reach the job's scoring line.
5. *The record.* `evaluation.json`'s `preset` is read as A2a writes it: absent or `null` is none, an object with a string `id` and `sha256` is the preset, and anything else refuses the record, as a record of another format is. The job watch shows the plan's preset while the job runs and, once scored, `Evaluation preset: <id> (sha256 <first 12>)` from the record; nothing when the record names none, as `eval report` prints nothing.
6. *The viewer compares one scene.* The route lists one scene, so each run carries that scene's preset. The warning is worded as `eval compare` words it, built by a TypeScript port of `preset_warning` (Python's quoting of the run ids included) that the shared vector file holds to the Python output, `mixed` cases included. It is the line `eval compare` prints only for a pair `eval compare` accepts whose runs were each scored under one preset in every scene. Two cases differ. In the viewer `mixed` cannot occur: a run whose other scenes were scored under another preset gets no warning when the scene on screen agrees, while `eval compare` warns about the whole run. And the Compare menu checks only the protocol label, as before A2c, so it also offers a run with another threshold list (for example `coperceive-default-v1` beside `opencood-style-v1`): `eval compare` refuses that pair, and the viewer shows both runs with the warning. Refusing it in the viewer would be a new refusal, which this part does not add. The browser test therefore takes its expected lines from `eval compare` itself, for pairs it accepts. The warning never removes a run from the Compare menu: only a different protocol does, as before.

**Risks.**

- Argparse's wording is what tells an older coperceive apart. It is the same in the Python versions read for this part (3.8 and 3.12 print `invalid choice: %(value)r`); a later Python that words it differently would make an older coperceive's failure an error with its own text instead of the sentence, never a wrong preset. **Unverified** for Python 3.14.
- Python's `repr` decides what is printable from its own Unicode tables, the browser from its own. They agree on every character of the vector file; a character assigned in a newer Unicode version than one side knows could be quoted differently. Run ids with such characters are not expected.
