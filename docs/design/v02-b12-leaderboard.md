# v0.2 B12: reproducible leaderboard

Design note for item B12 of the v0.2 work, written with part b12a at commit `c571fa4` (it contains the capsule format, writer and export of item A1 and the evaluation presets of item A2) and extended with part b12b at commit `f731df1` (sections 3, 6, 7, 8 and 9). It is not user documentation: the user-facing page is `docs/guides/leaderboard.md`. Code is cited as `path` and symbol.

## 1. What B12 has to deliver

- Static pages built from capsules submitted by pull request: no server, no accounts, no tracking, nothing fetched when the page is viewed.
- A validation script that checks a capsule: schema, preset lock, completeness.
- Results scored under different evaluation presets are never ranked together.
- Seed entries only from the project's own verified runs, labelled as such; no value from a paper unless the paper and its exact table are cited and the value is marked as reported, not reproduced.

## 2. What exists

| Piece | Where | Used for |
|---|---|---|
| Capsule (repro card version 2) | `coperceive/repro/capsule_export.py` `export_capsule`; `coperceive/repro/export.py` `check_card` | What a submission is; schema, leak scan, cross-field rules and content ids. |
| Built-in evaluation presets | `coperceive/evaluation/presets.py` `get_preset`, `EvalPreset.sha256`; `coperceive/evaluation/scoring.py` `config_sha256` | The preset lock. |
| The site | `site/` (Vite and React), `site/vite.config.ts`, `.github/workflows/pages.yml` | The page is one more output of `npm run build`. Pages deploys only from `main` or by manual dispatch; a pull request builds the site and uploads nothing. |
| Site tests | `tests/test_landing_page.py` (the file CI's landing job runs with `COPERCEIVE_E2E_REQUIRED=1`), `site/src/**/*.test.ts` (`npm test`), `site/FACTS.md` | The browser test and the claim rows. |

The Pages build runs `npm ci` and `npm run build` before Python is set up and never installs coperceive (`pages.yml`), and no workflow is edited in this item. So the site build cannot run the Python validator itself.

## 3. The parts

| Part | Content |
|---|---|
| b12a | The validator and the board document (`coperceive/repro/leaderboard.py`, `coperceive repro leaderboard prepare|check|build`), the static page in the site build, the guide, this note. The board shipped empty (section 7). |
| b12b | The label of the project's own runs (section 6), the choice of runs on the Griffin dataset and the licence record it rests on (section 7), the page's text for both states of the board, and the first three entries. No value reported in a paper (section 6). |

## 4. What a submission is, and where it lives

A submission is one pull request that adds a **leaderboard capsule** to `site/leaderboard/capsules/` and the regenerated `site/leaderboard/board.json`:

1. `coperceive repro export RUN --capsule ...` writes the capsule of a finished, scored cluster run (item A1).
2. `coperceive repro leaderboard prepare CAPSULE --out site/leaderboard/capsules` writes its leaderboard form as `<id>.json` (section 5).
3. `coperceive repro leaderboard build site/leaderboard` checks every capsule there and writes `board.json`.
4. `coperceive repro leaderboard check site/leaderboard` is what the tests run: every capsule passes and `board.json` is the one `build` would write.

`board.json` is generated, like `docs/reference/cli.md`: a plain pytest (`tests/test_repro_leaderboard.py`) holds it equal to what `build` writes, so a pull request that changes a capsule without the board fails CI's test job, which runs on every pull request. The site build reads `board.json`, hashes every entry of `capsules/` and refuses to build when an entry is not a file, a file is not listed with that hash, or a listed file is missing (`capsuleFileProblems` in `site/src/leaderboard/render.ts`, with node tests); it never trusts a capsule the Python check did not see. The check runs when the build starts (the plugin's `buildStart` hook), and the bytes it hashed are the bytes it copies. In the versions the lock file pins (Vite 6.4.6, Rollup 4.64.12), a refusal thrown there is the error the build reports: Rollup hands it to every `closeBundle` hook and ignores their own failures. Thrown later, while the output is generated, it was lost: Vite then closes the bundle without the error and without catching, and the site's step that copies `dist/index.html` to `dist/404.html` failed on the missing file and replaced the refusal. That step now runs in `writeBundle`, which runs only after a build wrote `dist/`. Both sides skip `README.md` and hidden entries (a name that starts with `.`) and take every other entry as a capsule, so a file the check ignores cannot reach the page. One validator, in Python; the site build renders what it accepted.

## 5. The leaderboard form: what is dropped, what is refused

A capsule carries a site's own names: the job (partition, GPU request, node features, module names, the scratch folder template, binding paths relative to the site's roots), the scheduler request in `resources`, `environment.modules`, the `paths` list and the site's job number. These are not personal identifiers, but they are a site's layout, and a capsule in this repository is public. They are needed only to render the same job script on the same site, which the submitter's own capsule still does.

Two free-form fields can name a site or a scene too: `pipeline.arguments`, whose values hold the same root-relative paths that `paths` lists (and any other value the run was given), and `pipeline_report`, the plugin's own metrics file copied whole, which may list scenes.

**Decision: the leaderboard form drops them, and the check refuses a capsule that still holds one.** `prepare` sets `job` to `null`, `resources.gpus`, `.time` and `.memory` to `null`, `environment.modules`, `paths` and `pipeline.arguments` to `[]`, `run.scheduler.job_id`, `run.scheduler.array_task_id` and `pipeline_report` to `null`, and lists each in `unknown`. The board ranks by `results.summary` only, so the plugin's report is not needed there. The experiment block holds none of them, so what was run (dataset, scenes by hash, model, checkpoint hashes, config, preset, fault, seeds) is unchanged; the form describes the run and cannot be rerun, as any capsule with `job` `null`. Options were: keep the capsule whole (simplest, but every submission publishes its site's layout, and the repository's identifier guard scans `site/`), or refuse any capsule with a job (no tool writes one). Chosen: drop, because it is safe by default and reversible (a later version can accept a field again), and the submitter keeps the full capsule for a rerun.

**Scene names.** Decision: no capsule on the board names a scene, for any dataset. `prepare` sets `split.scene_ids`, `experiment.split.scene_ids` and `run.outputs.boxes` (whose entries name scenes) to `null` and leaves out `metrics.by_scene`; `scene_count` and `scene_ids_sha256` stay, which is the form the capsule format provides for this case. The repository's catalog records the data licence of OPV2V, V2XSet, DAIR-V2X-C and V2V4Real as unknown (`coperceive/catalog/datasets.yaml`). Options were: an allow list of datasets whose scene names may appear (needs a licence decision per dataset and a rule that changes when the catalog does), or one rule for all. Chosen: one rule; the hash of the sorted scene ids identifies the set of scenes as well as the names do, and anyone with the dataset can compute it (the guide says how). The experiment id changes with the names left out, so `prepare` derives it again, and the card id with it.

Every refusal names the field, says what is wrong and what to run; a problem of `check_card` that names no remedy gets one added (for a leak: remove the value from the run's files or settings, export again and prepare). The check of one file, in order: an entry that is a file, of 1 MiB at most, readable as JSON; a JSON object of `schema_version` 2; `check_card` (schema, leak scan, cross-field rules, ids; when it finds a problem, the check stops there); the leaderboard form; the preset lock; completeness, known facts and one kind of result; a score to rank by. Only a file that passes all of these is then held to the folder's rules: its name is `<id>.json`, and its experiment is not already listed.

- **Preset lock.** `experiment.eval.preset` is set, names a built-in preset, its `sha256` is that preset's hash, and `experiment.eval.config_sha256` is the hash of that preset's config. The last rule proves the scenes were scored with the preset's rules and are not only labelled with its name.
- **Completeness.** `run.status` is `complete`; `experiment.split.scene_count` and `scene_ids_sha256` are known; `run.counts.scenes` and `results.summary.scenes_evaluated` both equal `scene_count`, so every scene of the capsule's split was run and scored. A capsule does not say how many scenes the dataset's split has, so a capsule of 2 scenes of a split is complete for those 2 scenes; it ranks only against capsules of the same scenes (section 6).
- **Known facts.** `experiment.dataset.id` (a capsule reads it from the `dataset.json` beside the scenes; the guide says how to write one) and `experiment.checkpoint.sha256`.
- **One kind of result.** `experiment.fault` is `null` and `run.eval_noise` is `null` or `none`: a robustness result is not ranked beside a clean one under the same preset.
- **A score to rank by.** The pooled row of `results.summary` (both `agent_id` and `source` `null`) has a mean AP over all classes at the preset's display threshold.
- **Once.** Two capsules with the same `experiment.id` hold the same experiment; the second is refused.

The preset's declared requirements (dataset, split, classes, noise labels) are not checked: elsewhere in the product they are declared, not enforced, and a capsule records no dataset label in the preset's vocabulary.

## 6. Grouping and what the page shows

One table per (dataset id, dataset version, split name, scene count and `scene_ids_sha256`, preset id and hash). The split name is part of the key because the table shows it. Results under different presets, on different scene sets or datasets are never in one table. Rows are ranked by the pooled mean AP over all classes at the preset's display threshold, highest first; equal values share a rank, then the card id orders them. Not by `experiment.id`: whether two sites get equal ids for one experiment is unverified (the A1 note, section 7), so the id is used only to refuse an exact duplicate, where equality proves equal content. Ids are opaque to the site build; only Python computes them.

Every table names its preset: the title in its heading, the id in its caption, and title, id, the first 12 hex digits of its hash and the criterion in the paragraph above it, with the scene set (split name or "not recorded", count, fingerprint). A row shows rank, plugin and model key, mean AP at each of the preset's thresholds (headed "mAP at IoU 0.5" for an IoU criterion, "mAP within 2 m (centre)" for a centre distance), the label "Measured", the scenes scored, the GPU the run recorded, and a link to its capsule file (copied into the built site). Nothing else of a capsule is shown.

**Measured or reported.** Every value on the board is measured: it is what a capsule records. Values reported in papers are not accepted in b12a. Options were a second file kind with a citation (paper, table) shown in an unranked list beside the tables, or none. Chosen: none, the smaller surface; no paper value is cited with its exact table in the repository today (the one compared in item A2 comes from the authors' released evaluation log, not a paper table). The page says that no value comes from a paper. b12b keeps this decision: it adds measured results only.

**The maintainers' label.** A row of one of the project's own runs reads "Maintainers' run" under its model name. The label comes from `site/leaderboard/maintainers.json`, `{"maintainers_runs": [card ids]}`; `maintainers_runs` in `coperceive/repro/leaderboard.py` reads it, `build_board` writes `maintainers_run` (true or false) into every row, and the site build shows it. Options were: a field in the capsule (any submitter could claim it, and the capsule format is closed and hashed), a second folder for the project's capsules (two places to check, to hash and to link), or a small list beside the board. Chosen: the list. A folder without it labels nothing. `check` and `build` refuse a list of another shape, an id listed twice, and an id whose capsule is not in the folder. The label changes no rank. The format version of `board.json` stays 1: the board committed before this part has no row, so no document of the older shape with rows exists, and one checkout writes and reads it.

**The page.** `site/vite-leaderboard.ts` renders `board.json` with `site/src/leaderboard/render.ts` into `dist/leaderboard/index.html` at build time: one HTML file, its own inline style, no script, a policy that loads nothing (`default-src 'none'`), light and dark from the system setting, tables with captions and column headers. It imports nothing of the landing page, so the landing page's runtime release lookup cannot reach it. No new dependency.

## 7. Seed policy, and which runs are listed

Seed only with capsules of the project's own verified runs, labelled as the maintainers'. Decision for b12a: **no seed capsule**. The runs verified in v0.2 that have a capsule are on V2XSet, whose data licence the catalog records as unknown (`coperceive/catalog/datasets.yaml`). Whether the project puts its own scores on such a dataset on its public site is a maintainers' decision that no document in the repository records; this part does not take it for them, and leaving the board empty is the reversible choice. The Griffin runs that were re-scored (MIT licence, terms to accept) were planned before job specs existed, so they have no capsule (`export_capsule` needs the job spec). The page and the guide say why the board is empty. So the board shipped empty with b12a.

**Decision for b12b: runs on Griffin, none on V2XSet.** The V2XSet runs stay off the board while the catalog records that data licence as unknown, and the page says so whether or not the board has entries. New runs of the released Griffin checkpoints are planned with this version, so each has a job spec and a capsule.

*What the sources say.* This is a reading of licence texts, not legal advice.

| Source | What it says | Read |
|---|---|---|
| [Toolkit licence](https://raw.githubusercontent.com/wang-jh18-SVM/Griffin/main/LICENSE.txt) of the Griffin repository | MIT, copyright 2025 Jiahao Wang. It covers "this software and associated documentation files", and allows use, copying and publication; the notice must stay with copies of the software. | 2026-10-24, recorded in `coperceive/catalog/datasets.yaml`; the copy in a checkout at the pinned toolkit commit is the MIT text too |
| README and `docs/*.md` of the toolkit, at the pinned commit `9c02ba4a` | An MIT badge that links to the licence. A search for licence, terms, commercial use and permission finds nothing else, so no condition on publishing results or on the checkpoints. | 2026-12-27, in a checkout at that commit; the live README was read on the same day: the same badge, no term on results, and a request to cite the paper |
| [Dataset card](https://huggingface.co/datasets/wjh-svm/Griffin) | `license: mit`. Nothing on access, on commercial or research use, on publishing results or on the checkpoints. | 2026-10-24, recorded in the same place; read again on 2026-12-27 |
| The acknowledgement before a download (`requires_terms` in `coperceive/catalog/datasets.yaml`) | Coperceive's own step, not a term of the dataset. | `coperceive/griffin/licence.py` |

*What follows.* A leaderboard capsule holds scores, counts, hashes and the names of a model and its checkpoint; it holds no image, label, box, scene name or weight, so nothing of the dataset or the toolkit is distributed. The MIT text puts no condition on publishing results obtained with the software. The toolkit's own documents add none. The dataset card, read on 2026-12-27, states the MIT licence and no other term. So no source found forbids publishing scores that we measured ourselves. Two things the sources do not say: that the MIT licence covers the released checkpoints as well (we do not redistribute them), and what holds for the CARLA and AirSim assets behind the images (`docs/datasets/griffin.md`; the board shows none). The authors ask to be cited; the guide links to the citation. The pull request that adds a capsule states when the sources were read, and its merge is the maintainers' decision.

*Which runs.* The released 25 m checkpoints `vehicle-side`, `early-fusion` and `instance-fusion` of the Griffin plugin (`plugins/griffin`), each over the ten validation scenes the preset `griffin-25m-acceptance-iou-mapped-v1` was made for. One preset gives one table, which shows one vehicle alone, early fusion and instance fusion side by side. The mapped preset scores the classes the checkpoints predict; under the unmapped one, the mean over all classes also counts classes no checkpoint has. `drone-side` is left out: it runs as the input of `instance-fusion`, and its boxes come from another agent's camera, so ranking it beside the vehicle's results would mislead. The scenes are the prepared scenes of the earlier verified runs, with a `dataset.json` of `{"id": "griffin", "version": "25m"}` beside them. `model run` used to start a model's dependency without any option, so `instance-fusion` stopped on the `ckpt_root` that `drone-side` requires; with b12b the dependency gets the options it requires (`_run_dependency` in `coperceive/models/batch.py`).

*When a run may be listed.* Every scene ran and was scored, the box count of each scene equals the earlier verified run's, and the pooled mean AP is within 0.0005 of the one that the earlier run's boxes get today under the same preset and the same scenes. The earlier scores (`docs/models.md`) are a check that the run is right and are not copied to the board: the board shows what the new capsule records.

**Submissions on a dataset whose licence is unknown.** Options were: (a) the check refuses a capsule whose `experiment.dataset.id` names a catalog dataset with licence `unknown`; (b) the check does not judge licences, and the guide asks a submitter to submit only results that the dataset's terms let them publish, with the review of the pull request as the gate. Chosen (b): `experiment.dataset.id` is free text from the `dataset.json` beside the scenes, so a check by name refuses only the submitter who names the dataset as the catalog does, and would read as a licence check the code cannot make; most of the cooperative-perception datasets the product supports would also be refused outright. The page therefore states only why the project's own runs are not listed, not a rule about other submitters' datasets.

## 8. Risks

- **The board can drift from the capsules.** Held by the pytest (section 4) and by the hash check in the site build.
- **The leak scan reads the machine it runs on** (account, host and home as substrings). The tests pin those values; a submitter's own check uses theirs, which is the point.
- **The live page is unverified until the release reaches `main`**: Pages deploys only from `main` or by dispatch. The page is verified in the built `site/dist`.
- **A wrong label.** Anyone who opens a pull request can add an id to `maintainers.json`. Nothing in the check can tell who ran a model, so the review of that pull request is the gate, and the guide says that only maintainers change the file.
- **What a capsule does not name.** `run.code.coperceive_commit` is `null` for a run made before runs recorded it, as the three committed capsules are, and for an installed package whose commit is not known; `coperceive.git_commit` is the commit of the exporter. Every row of `board.json` holds the run's `coperceive_commit` and `coperceive_changed`, `null` when the capsule does not say; the page does not show them, as it does not show `plugin_commit`. The `environment` block describes the Python that ran coperceive in the job, not the one the plugin ran the model in. An `instance-fusion` run also loads the `drone-side` checkpoint, which the capsule names only through the hash of the plugin manifest. So the page says that versions and the commit of the model's code are there only when the run recorded them, and claims no complete environment. The Griffin worker used to report the first 12 characters of the toolkit commit, and a capsule takes full commits only; with b12b it reports the whole commit, so `run.code.plugin_commit` is filled.
- **A submitter's claim.** A capsule proves which inputs and code a run recorded and what it scored, not that the run happened as recorded. Review of the pull request is the check; the capsule's fingerprints are what a reviewer reruns against.

## 9. Real verification

Validate the capsule A1b2 exported from the real two-scene V2XSet run, in a CPU job, inside job scratch only: export, `prepare`, `check`, `build` and `npm run build` on a copy of the site, read the table, and show that nothing of it is kept. Its result is in the PR, not in the repository.

For b12b: the three Griffin runs of section 7 as Slurm jobs that `coperceive model run --slurm` planned, after one run over a single scene; then, in a CPU job, export, `check --predictions`, `prepare`, `build`, the site build and the page in light, dark and a narrow window, with a scan of every public file for the site's own names. Its result is in the PR.
