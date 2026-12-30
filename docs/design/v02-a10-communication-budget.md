# A10: communication budget

Design note for the v0.2 item "communication budget": for intermediate fusion, sweep feature compression (a ratio or a bit width, per the model's support) and plot accuracy against bytes per frame, with measured and never estimated bytes. Written with the code of the first part, against `release/v0.2.0` at `232fea6`. It is engineering text; the user documentation is [the OpenCOOD model page](../models/opencood.md#measure-and-quantise-transmitted-features) and the [format](../spec/transmitted-features.md).

## 1. What exists

| Piece | Where | Used how |
| --- | --- | --- |
| Forward hooks on the user's loaded model, model classes that were read | `opencood_features.py` (A8a) | the same class lists; new hooks at other modules, because capture never changes a value and never raises |
| Agent order of a frame | `worker.py` `_answer` (the order the sweeps are read) | row `i` of a feature tensor is the `i`-th agent sent, the ego first |
| Options of a model, checked, recorded and compared by the cache | `coperceive/models/spec.py`, `cache.py`, `batch.py` | the bit width is a plain option |
| Boxes and raw points in bytes per agent | `coperceive/payload_sizes.py` (B7a) | the other two payloads of a comparison |
| Checkpoints with and without trained compression | the zoo entries of the OPV2V CoBEVT pair | two different training runs; see section 5 |

Nothing measured what an intermediate-fusion model's agents send, and OpenCOOD has no bit-width option in the files read.

## 2. Parts

| Part | Content | State |
| --- | --- | --- |
| **a10a** | This note; the transmission points per model family; the record, its measured length and the bit width (`transmit_bits`); the `result` key, `transmitted.json` and the `run.json` entry; docs | merged |
| **a10b** | Accuracy against bytes per frame over two or more evaluated runs: a report, a table and a plot, with the evaluation-preset warning, and boxes and raw points as the late- and early-fusion payloads (section 9) | done: `coperceive eval budget`; its screen is b7b |

B7's part [b7b](v02-b7-bandwidth.md#b7b-features-and-the-report-in-the-app) shows both in the app; it reads a10a's files and a10b's document.

## 3. Where an agent transmits

Read from the user's OpenCOOD installation at the commit the zoo design note pins (`31ba160`); nothing was copied, only class and attribute names are relied on.

| Family | Transmitted tensor | Hook |
| --- | --- | --- |
| `PointPillarCoBEVT`, `PointPillarFCooper` with a compressor | the compressor's encoder output (the decoder runs at the receiver) | output of `naive_compressor.encoder` |
| the same without a compressor | what the fusion is given: the output of `shrink_conv`, or the backbone's `spatial_features_2d` when there is none | output of that module |
| `PointPillarIntermediate`, a compressed backbone scale | the output of the encoder's last stage | output of `backbone.compression_modules[i].encoder[-1]`: the encoder is a module list, which has no forward pass a hook could see |
| the same, an uncompressed scale | the block's output | **input** of `backbone.fuse_modules[i]` |
| early fusion, any other class | none | refused by name |

- **Why the fusion's input for an uncompressed scale.** The block's output also feeds the next block. A hook that replaced it would make a sender compute its deeper scales from its own quantised features, which no sender does. The first plan for this part named the block's output; reading the backbone's forward pass showed the difference.
- **A compressed scale is different, and stated.** There the model's own forward pass feeds the decoder's output to both the fusion and the next block, as it was trained. With a bit width, a sender is therefore modelled as going on from the decoded form of what it sent. None of the registered entries has this case by default (the attentive-fusion archive's second model does).
- **All scales count.** A model that fuses at three scales sends three tensors; an agent's bytes are their sum.
- **The ego** (row 0) transmits nothing, is not counted and is never quantised.

## 4. Decisions of a10a

- **One option, `transmit_bits`: 0, 32, 16, 8, 4 or 2.** Options were a command-line flag of its own for measuring plus an option for the width, or one option where 0 means "float32, measured". Chosen: 0 is off (no hook, no key, no file) and 32 measures float32 without changing a box, so nothing is measured unless asked, one word says how a scene was run (a run folder can hold scenes of different widths, see section 7), and `--option` already reaches `--slurm` jobs, the cache comparison, `provenance.options` and the leave-one-out checks. No new command-line flag and no new message from the parent.
- **The default is recorded.** `provenance.options` of an OpenCOOD run now holds `transmit_bits: 0`, as every option with a default is recorded, and the manifest's own hash changes as with any manifest change (scenes cached under the earlier manifest are run again). Hiding a default would need a new manifest key that older versions refuse. Every other key of `run.json`, the messages and the boxes are as before.
- **The size is the length of a record that is written, and the model goes on from what that record decodes to.** Options were computing the size from the shape and the width, or quantising on the GPU and counting separately. Writing and reading the actual bytes costs time per frame, but the number and the boxes cannot disagree.
- **Uniform min-max quantisation per agent and tensor, halves to even, float64 offset and step.** The simplest quantiser that can be worked by hand; per-channel ranges or an entropy coder would transmit less and are other methods. The result is a baseline, not a claim about the best use of the bits.
- **A 32-byte header in every record**, also at 32 bits, so records are self-describing and every width is counted by the same rule.
- **Hooks that raise.** A capture hook swallows its errors because the boxes must go out. Here a swallowed error would give boxes made from unquantised features under a run that says otherwise, so the frame is answered with an error: a feature that is not finite, rows that do not match the agents sent, a point that did not run.
- **Refusal at `configure`.** A model without a known transmission point answers `unsupported` with its class name and the advice to run without the option. Options were a warning and a run without sizes, which a sweep would mistake for data.
- **Sizes in the `result` key, the file written by the parent.** The child writes nothing and names no path. The parent neither removes, writes nor lists a sizes file through a scene folder that is a link, whether it leads outside the run folder or to another scene; with the option, such a scene ends the run with the reason. The key is part of the cached line, so a cached scene keeps its sizes.
- **`transmitted.json` per scene, listed in `run.json` with its hash.** Per-frame sizes in `run.json` would grow a file many readers load; a Parquet table would be a new schema for a few numbers per frame.
- **The receiver is recorded per frame**, because a plugin other than this one may fuse into another agent from frame to frame.
- **Hook order with feature capture.** The transmission hooks are registered first, so for the models that fuse after the backbone a captured agent map shows what the fusion received. For the family that fuses inside the backbone the captured map is the block's (or the decoder's) output, before an uncompressed scale is quantised.

## 5. What a sweep can and cannot be

- **Bit width**: 32, 16, 8, 4, 2 on one checkpoint. Everything but the width is the same.
- **Ratio**: the ratio is built into the trained weights, so one checkpoint has one ratio. The two OPV2V CoBEVT entries (compression 64 and 0) are **different training runs**, and any comparison has to label them so. A ratio sweep with everything else equal needs checkpoints trained for it.

## 6. App and job scripts

The option is an ordinary `--option`, so `model run --slurm` writes it into the job unchanged. The app's New evaluation form has a field `extras` for every built-in pipeline, which takes model options as `KEY=VALUE`; `transmit_bits=8` typed there reaches the job's `model run` line as the same `--option`. No renderer changed; the parity case `opencood_transmit_bits` holds both scripts to that line.

- **The app checks the key and not the value.** The cluster's model listing gives the app the names of a model's options without their types and choices, so `transmit_bits=3` is refused by `model run` on the node, after the job has waited in the queue. That is so for every option; sending the choices would extend the listing's format for all models and belongs to its own change.
- **New experiment has no field for model options** other than the checkpoint's; a bit width is run from New evaluation or the CLI.
- **The app fetches `transmitted.json`** with the fixed list of files it copies back from a run; B7's part b7b, which shows the sizes, added it.

## 7. Risks

- **Two similar numbers.** The bytes of a scale depend on the tensor's shape and the width only, so sizes are the same for every agent and frame of a model without spatial selection. That is what these models transmit, not a fault of the measurement.
- **A quantised run looks like any other run.** Its boxes differ from the plain run's, and only `provenance.options` and `transmitted_features` say so; `eval_noise` stays `none`, because the inputs are clean. a10b has to put the width beside every accuracy.
- **One run folder, several widths.** A finished run id with another `transmit_bits` is refused without `--force`, as with any option. A folder can still mix widths: `--force` with `--scene-ids` runs some scenes again and leaves the others (`scenes_with_other_settings` names them), and an earlier Coperceive accepted another value for scenes not run yet. `provenance.options` then holds only the last value; some scenes may also have no sizes at all. An accuracy over such a folder mixes widths. What a scene was run with is the `bits` of its own entry in `provenance.transmitted_features` (no entry: not measured), never `provenance.options`. a10b has to read the entries, and refuse or label a run whose scenes differ in `bits` or where only some have sizes. The docs ask for one run id per value.
- **Time.** The features go to the CPU and back once per frame and scale; the run is slower, and `timings` include it.
- **Another OpenCOOD commit, or a user's own code folder,** may name modules differently: the class is then refused, or its missing modules are. A class with the same name and modules whose forward pass differs is not detected: the hook then measures a tensor that may not be what that model's agents transmit. The hooked layers are in every sizes file, and the docs tell the user to compare them with the forward pass.

## 8. What was checked with real checkpoints, and what stays unverified

Checked on a GPU with real CoBEVT, F-Cooper and attentive-fusion checkpoints on prepared V2XSet test scenes: the bytes of every frame, that the boxes at 32 bits equal those without the option, and the time of single runs at some widths.

Unverified: the change in accuracy at each width over a whole test set, the time the option adds beyond single runs, and the compressed attentive-fusion model. A sweep over ratios on equal training, and the accuracy of the OPV2V entries on OPV2V scenes, need checkpoints and prepared scenes that do not exist yet.

## 9. a10b: accuracy against bytes per frame

`coperceive eval budget RUN RUN ...` (`coperceive/evaluation/budget.py`, `budget_report.py`, `coperceive/budget_figure.py`). The files and rules are specified in [Communication budget, version 1](../spec/communication-budget.md); the document is the contract b7b reads. This section is about the choices.

- **Under `eval`.** The `eval` commands take run ids with `--root` and `--predictions` and compare scored runs; the `export` commands draw one scene or build the paper's zip. The report is not in that zip. `--out DIR` with fixed names was chosen over one flag per format, because a table, a caption and a plot that belong together should not be made at different times. Everything is made in a folder beside its place first.
- **The payload is stated, never guessed.** `run.json` has no field for the kind of fusion. Transmitted features and a single `--agents` entry are records; for any other run the user says it with `--payload`. Some manifest entries name their fusion, but a run records only the manifest's hash and the installed one may be another; the `sources` notes are free text. A new `run.json` field was left out: it would not help the runs that exist and belongs to `model run`.
- **Sizes and evaluations are bound to the run.** A `transmitted.json` counts only with the hash that `run.json` lists. A run whose scenes differ in width, or where only some have sizes, is refused and not labelled (section 7): its one accuracy belongs to no width. An evaluation is checked against its boxes by content, row by row, not by file time or by `ended_utc`: a copied folder has new times, and `model run` writes `run.json` again when every scene was already there. The centre and rotation are compared after the evaluation's own placement, because a body-frame box is stored in the world frame.
- **The evaluation is also bound to the scene.** The scored frames are stored, but the senders of boxes and raw points are read from the scene. After a new preparation with fewer poses, a frame would count as one without a sender: a filled-in 0. So the receiver's poses must be exactly its samples, and every scored box, ground-truth box and feature sender needs its agent's pose. An evaluation records no fingerprint of its scene, so some changes stay unseen (the spec names them), such as a lost sender that no box, ground truth or size of the named runs mentions at that frame.
- **The same ground truth is checked on the match tables**, so that a `single` output beside a `fused` one under the connected-union protocol, or sweeps that changed, cannot pass. `eval compare` does not check this; it was left as it is. Nor does it refuse two matching criteria at one equal threshold (its protocol label does not name the criterion); this report does, because its axis would show two quantities.
- **One missing value makes the whole size missing.** Averaging over the frames that have one would compare runs over different frames. Senders of boxes and raw points are every other agent with a pose at the frame, limited to the recorded `--agents`; what a model left out by distance or type is not recorded, so every such run has a note.
- **Faults.** `eval compare` accepts a run with a fault spec without a word. Here it is labelled in the document, the caption, the tables and the plot, and its boxes and raw points are not measured, since the stored files are not what the faults left. A run whose plugin added noise to its own inputs (`eval_noise`) is labelled in the same places, but not by a hollow marker.
- **Joined points.** The rule is equality of a stated list of records, which the spec gives, with the checkpoint's hash in place of its path. The versions of Python, PyTorch, CUDA and Coperceive, the GPU and the folder of the installed OpenCOOD are left out: a sweep on two GPU types or from a job's own copy would otherwise fall apart. The price is that two OpenCOOD installations without a recorded version or commit cannot be told apart.
- **A run that sent nothing on a logarithmic axis** gets a place of its own left of a dashed line with the tick `0 B`. Leaving it out would hide the baseline, and a linear axis would press every other point together.
- **A single-agent baseline over scenes with different egos** cannot be one run today: `model run --agents` refuses a scene without the named agent. It has to be a run of a model whose output is `single`, scored with ego-only ground truth.
- **Not done here:** the app's screen, which is b7b; message headers and the link are measured nowhere.
