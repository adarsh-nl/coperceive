# OpenCOOD model zoo

Proposed on 2026-11-28 for v0.1.3. It is built only on Phase 0 (the read-only inventory of
2026-11-24) and on strict-load job **858174**. That job ran on 2026-11-28 at this branch's
`cf0309f`, on an A40, with torch 1.12.1+cu113 and spconv-cu113 2.3.6, against OpenCOOD
`31ba160` with a clean tree. Its per-checkpoint table is on #254. The plugin is cited at
`cf0309f`. Anything neither source settles is marked **unverified**.

**Decided by Adarsh on 2026-11-30:** evaluation noise (option B) and the ship order (as
proposed). Both are marked DECIDED below. Implementation follows in separate PRs on
`release/v0.1.3`. Real AP runs of new models are not part of it; Adarsh decides those.

## What the job found

All 24 weights files on the cluster were read without running pickle code. Each contains only
tensors, and each sits beside its own `config.yaml`.

| Result at OpenCOOD `31ba160` | # | Checkpoints |
|---|---|---|
| Loads strictly | 15 | 1, 2, 3, 6–12, 17–21 |
| Builds, but 12 sparse-conv weights have their axes in another order | 4 | 13–16 (SECOND) |
| Doesn't build: pcdet CUDA ops not compiled | 1 | 5 (FPVRCNN) |
| Module not in OpenCOOD | 4 | 4 (CoSDH), 22–23 (CoBEVT camera), 24 (v2vreal) |

- **#4 and #24** load strictly in their own codebases: CoSDH (`Xu2729/CoSDH` `b270b69`) and
  v2x-vit (`DerrickXuNu/v2x-vit` `f0e6c13`).
- **#4's config** is refused by the plugin's safe reader, because of a
  `!!python/object/apply:collections.OrderedDict` tag.
- **#22–23** are camera models (`CamIntermediateFusionDataset`). The plugin is LiDAR only.
- **SECOND (#13–16):** the checkpoints store `[3, 3, 3, in, out]`, and spconv 2.3.6 builds
  `[out, 3, 3, 3, in]`. spconv has a `SPCONV_SAVED_WEIGHT_LAYOUT` option for this. As I read
  `spconv/pytorch/conv.py` L659–673, it permutes twice when `ALL_WEIGHT_IS_KRSC` is true. A
  working fix is **unverified**, and testing one needs a second job.

## DECIDED (Adarsh, 2026-11-30): evaluation noise, option B

Three of the 15 strict loaders were trained with simulated noise in `wild_setting`:

| # | Checkpoint | Delay (`async`, mode `sim`) | Location noise (`loc_err`) | Seed |
|---|---|---|---|---|
| 2 | Where2comm, V2XSet | on: 100 ms, which is 1 frame | on: `xyz_std` 0.2, `ryp_std` 0.2 | 20 |
| 3 | V2X-ViT, V2XSet | on: 100 ms, which is 1 frame | on: `xyz_std` 0.2, `ryp_std` 0.2 | 25 |
| 11 | PointPillar late fusion, OPV2V | off | on: `xyz_std` 0.1, `ryp_std` 0.2 | 20 |

#1, #20, #21 and #24 have a `wild_setting` with both switches off. The others have none.

- **Upstream applies the noise when it evaluates, too.** All line numbers are in
  `opencood/data_utils/datasets/basedataset.py`.
  - `BaseDataset.__init__` reads `wild_setting` whether training or not (L70–102).
  - `retrieve_base_data` delays each non-ego agent by `async_overhead // 100` frames
    (L244–250; `time_delay_calculation` L345–376).
  - `reform_param` adds Gaussian noise to each non-ego pose's x, y, z and yaw. Roll and pitch
    are left alone (L445–450; `add_loc_noise` L378–399).
  - `add_loc_noise` reseeds NumPy with the config's seed on every call (L393), so every call
    draws the same noise.
  - Nothing in `opencood/tools` overrides `wild_setting`.
  - v2x-vit `f0e6c13` has the same code (`v2xvit/data_utils/datasets/basedataset.py` L54–86,
    with `add_loc_noise` at L354 reseeding at L369, and L421–427).
- **The plugin skips it.** It overrides `retrieve_base_data` and always sends
  `time_delay = 0.0` and an identity `spatial_correction_matrix`
  (`opencood_engine.py` module docstring; `opencood_batch.py` L198–205). So a Coperceive
  run of #2, #3 or #11 is noise-free, whereas the paper's number was measured with noise.

**Options:**

- **A. Apply it:** run upstream's own delay and location-noise code with the config's values
  and seed.
  - Pro: matches upstream's protocol.
  - Con: delay means reading an earlier frame for each non-ego agent. Schema-1 scenes would
    need that frame present. Whether the plugin's per-frame batch can supply it is
    **unverified**.
- **B. Record `noise: none` in `run.json` and label it in the app,** for example a
  "noise-free (trained with delay + location noise)" tag on the run.
  - Pro: no new inference path, and the run says what it is.
  - Con: its numbers aren't comparable with the paper's.

Either way, checkpoints without noise need neither, so the decision gates only #2, #3 and #11.

**Decision: B.** Runs of #2, #3 and #11 stay noise-free and say so.
- `run.json` records it, for example
  `"eval_noise": "none", "trained_with_noise": {"async": ..., "loc_err": ...}`, with the values
  read from the checkpoint's own config.
- The app labels the run "noise-free (trained with delay + location noise)".
- Option A stays a possible later item. It is not being built.

## DECIDED (Adarsh, 2026-11-30): which checkpoints to ship first

**Decision: as proposed.**
1. First: #20, #21, #10, #7, #9.
2. Next: #6, #8, #12, #17–19.
3. #2 and #3 once the noise labelling has landed.
4. Late fusion (#11), SECOND (#13–16) and the rest come later or are not planned.

**The proposal.** Ship a checkpoint first only if all of these hold:

1. It loads strictly at OpenCOOD `31ba160`, the plugin's environment.
2. The plugin's safe reader reads its config.
3. It is LiDAR.
4. Its fusion is one the plugin supports: `IntermediateFusionDataset` or `EarlyFusionDataset`
   (`opencood_engine.py` `SUPPORTED_FUSION`).
5. It was trained without noise, so it doesn't wait on the decision above.

| Order | # | Model | Train set | Why |
|---|---|---|---|---|
| shipped | 1 | CoBEVT LiDAR (`cobevt-lidar-v2xset`) | V2XSet | already in `model.yaml` |
| first | 20, 21 | CoBEVT LiDAR, with and without compression | OPV2V | same model class as #1 |
| first | 10 | F-Cooper (`point_pillar_fcooper`) | OPV2V | intermediate, simple fusion |
| first | 7 | PointPillar attentive fusion | OPV2V | OPV2V's own baseline |
| first | 9 | PointPillar early fusion | OPV2V | early-fusion path |
| next | 6, 8, 12, 17–19 | PIXOR early, attentive + compression, V2VNet, VoxelNet ×3 | OPV2V | same criteria; #12 also has an `eval.yaml` |
| after the noise label | 2, 3 | Where2comm, V2X-ViT | V2XSet | noise (above) |
| later | 11 | PointPillar late fusion | OPV2V | late fusion unsupported; noise too |
| later | 13–16 | SECOND ×4 | OPV2V | weight layout (above) |
| not planned | 4, 5, 22–24 | CoSDH, FPVRCNN, CoBEVT camera ×2, v2vreal | — | other codebase, unbuilt ops, or camera |

**What became of the "next" and "after the noise label" rows** is under
[The second batch](#the-second-batch-2026-12-29).

- **#2's train set:** "V2XSet" comes from the folder and file names. Its config's `root_dir`
  doesn't name a dataset.
- **Unverified for every row:** whether each model's `forward` reads only what the plugin
  sends (no `time_delay`, identity correction), and the AP of any checkpoint here. Each new
  model's first plugin run on the cluster checks both.

## The second batch (2026-12-29)

The plugin treats all of them alike: strict weights, the safe config reader, noise-free
frames. Status is this plugin's own run of 2026-12-31 on one V2XSet test scene, prepared with
the intensity of the raw files, and not the review above. PIXOR's is a run of 2026-12-30.

| # | Entry | Read from its archive | Status |
|---|---|---|---|
| 8 | `pointpillar-attentive-lidar-opv2v-compressed` | second model of #7's archive, `compression` 2 | runs with its published checkpoint |
| 12 | `v2vnet-lidar-opv2v` | `config.yaml` and `eval.yaml`; the worker takes the first | runs with its published checkpoint |
| 17 | `voxelnet-attentive-lidar-opv2v` | shares its archive with #18 | runs with its published checkpoint |
| 18 | `voxelnet-attentive-lidar-opv2v-compressed` | `compression` 3 | runs with its published checkpoint |
| 19 | `voxelnet-early-lidar-opv2v` | early fusion | runs with its published checkpoint |
| 2 | `where2comm-lidar-v2xset` | `fully: true`: whole maps are shared, nothing is selected | runs with its published checkpoint |
| 3 | `v2xvit-lidar-v2xset` | a folder, to be zipped by the user | runs with its published checkpoint |
| 6 | none | PIXOR, early fusion, `BevPostprocessor` | not registered; refused before its model is built, because its boxes have no height and no vertical position |

- **#6 has no entry.** PIXOR's post-processor returns four `(x, y)` corners per object. A
  prediction in Coperceive is a 3D box, so its vertical position and height would have to be
  invented, and every 3D score would rest on them. The plugin now refuses that post-processor
  before it builds the model; before, such a run stopped at its first frame with a box. A
  bird's-eye prediction kind would be a change of the prediction format, not of this plugin.
  The note in PIXOR's archive also says that its weights are not the ones of the paper.
- **What the forward passes read** (in the code at `31ba160`). #19 reads points only; #8, #17
  and #18 also the number of agents; #2 and #12 the pairwise transforms as well. #3 also reads
  the delay, the agent type and the spatial correction: it is sent 0, vehicle or
  infrastructure, and the identity.
- **#2 prints a line while it is built.** The worker's standard output is its channel to
  `coperceive`, and a line there that is no message ends the run. The strict-load review did
  not show this, because it loaded the models outside the worker. The worker now keeps that
  channel for its messages, and whatever a model prints goes to `plugin.log`, for every model.
- **#3 as a folder.** Teaching the plugin to take folders would touch the archive hash, the
  cache key and the staging of a job. One `zip` command does the same.
- **#2 and #3 say it in their titles:** "trained with simulated noise". A chooser shows titles
  and no noise record, and the choice is made before there is a run to label.
- **Resources** are those of the first entry. VoxelNet with attentive fusion (#17, #18) builds
  one dense grid per agent; with early fusion (#19) it builds one for the merged sweep. The
  shared values are estimates, and no GPU memory is given per model.
- **LiDAR intensity.** Until v0.2.0 the adapters stored intensity 0 for every point of OPV2V and
  V2XSet. On the same scene prepared that way every one of the seven scored lower, and #2 found
  almost no object. That was the input and neither the checkpoint nor the missing training noise:
  the same archive, also without noise, finds most objects once the scene is prepared again. A
  completed run on such a scene therefore does not show that a model works. The runs of the first
  batch on 2026-12-21 and 2026-12-22 had that input too; four of its six entries ran again on
  2026-12-31 with the intensity of the raw files. What to do with such scenes is in
  `docs/datasets/opv2v.md`, "Scenes prepared before v0.2.0".
- **Still unverified:** AP on each model's own test split, frames with more than five agents
  for #12, and any run of #2 or #3 under a fault spec.

## What this doesn't change

- **Licences:** no checkpoint bytes, configs or dataset frames enter the repo. The checkpoint
  archive's licence is still unknown, as is OPV2V and V2XSet's.
- **The plugin's safety rules:** strict weights and no pickle code without
  `trust_checkpoint_pickle`.
- **Scope:** each step comes in its own PR on `release/v0.1.3`:
  1. the noise record and label;
  2. the first batch of model entries;
  3. the next batch.
