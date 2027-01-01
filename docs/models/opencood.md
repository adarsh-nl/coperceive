# OpenCOOD model plugin

`plugins/opencood/` (`coperceive-opencood-model`) makes `coperceive model run opencood …`
run an **OpenCOOD checkpoint** over Coperceive schema-1 scenes — the first model was
`cobevt-lidar-v2xset`, CoBEVT LiDAR intermediate fusion on the V2XSet/OPV2V release layout,
and twelve more LiDAR models are registered beside it, trained on OPV2V or V2XSet
([Registered models](#registered-models)) —
locally and through `model run --slurm`, writing an ordinary predictions format 1 run that
`eval run`, `report`, `compare`, the viewer and `export bev` read unchanged.

> **Unverified from this repository.** The checkpoint archive on the cluster is not reachable
> from the development checkout. Its contents (config file name, epoch, fusion method, voxel
> size, weight file name), the OpenCOOD commit in the user's conda environment and every AP
> number are **unknown** here. They are cluster checks: see
> [What the maintainer must check on the cluster](#what-the-maintainer-must-check-on-the-cluster). Expected
> AP is **to be measured**, not quoted.

## Registered models

Each registered model is one entry of the plugin's manifest (`model.yaml`), named with
`--model <key>` on `model run`. The plugin has more than one model, so **`--model` is
required**; without it `model run` stops with the list of keys. `coperceive model list`
prints the same list with each model's dataset and fusion, and `model list --json` gives it
to programs ([spec](../spec/model-plugin.md#cli)).

Pass `--model` to `coperceive model check` as well whenever you give it a checkpoint.
Without `--model`, `model check` goes through every entry with the one archive you passed:
it starts one worker per entry that each load that archive, and it exits 1, because no
archive suits every entry (a single-model archive does not hold the default member paths of
the entries of a two-model archive, and a two-model archive is ambiguous for the others).

| Key (`--model`) | Model | Trained on | Fusion | OpenCOOD model | Training noise in the config | Weights load strictly | Ran end to end through this plugin |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `cobevt-lidar-v2xset` | CoBEVT LiDAR | V2XSet | intermediate | `point_pillar_cobevt` | block present, both switches off | yes | yes |
| `cobevt-lidar-opv2v-compressed` | CoBEVT LiDAR with feature compression | OPV2V | intermediate | `point_pillar_cobevt` | block present, both switches off | yes | yes, on V2XSet scenes |
| `cobevt-lidar-opv2v` | CoBEVT LiDAR without feature compression | OPV2V | intermediate | `point_pillar_cobevt` | block present, both switches off | yes | yes, on V2XSet scenes |
| `fcooper-lidar-opv2v` | F-Cooper on PointPillar | OPV2V | intermediate | `point_pillar_fcooper` | no block | yes | yes, on V2XSet scenes |
| `pointpillar-attentive-lidar-opv2v` | PointPillar with attentive fusion | OPV2V | intermediate | `point_pillar_intermediate` | no block | yes | yes, on V2XSet scenes |
| `pointpillar-early-lidar-opv2v` | PointPillar with early fusion | OPV2V | early | `point_pillar` | no block | yes | yes, on V2XSet scenes |
| `pointpillar-attentive-lidar-opv2v-compressed` | PointPillar with attentive fusion and feature compression | OPV2V | intermediate | `point_pillar_intermediate` | no block | yes | yes, with its published checkpoint, on a V2XSet scene |
| `v2vnet-lidar-opv2v` | V2VNet on PointPillar | OPV2V | intermediate | `point_pillar_v2vnet` | no block | yes | yes, with its published checkpoint, on a V2XSet scene |
| `voxelnet-attentive-lidar-opv2v` | VoxelNet with attentive fusion | OPV2V | intermediate | `voxel_net_intermediate` | no block | yes | yes, with its published checkpoint, on a V2XSet scene |
| `voxelnet-attentive-lidar-opv2v-compressed` | VoxelNet with attentive fusion and feature compression | OPV2V | intermediate | `voxel_net_intermediate` | no block | yes | yes, with its published checkpoint, on a V2XSet scene |
| `voxelnet-early-lidar-opv2v` | VoxelNet with early fusion | OPV2V | early | `voxel_net` | no block | yes | yes, with its published checkpoint, on a V2XSet scene |
| `where2comm-lidar-v2xset` | Where2comm on PointPillar | V2XSet | intermediate | `point_pillar_where2comm` | delay 100 ms and location noise | yes | yes, with its published checkpoint |
| `v2xvit-lidar-v2xset` | V2X-ViT on PointPillar | V2XSet | intermediate | `point_pillar_transformer` | delay 100 ms and location noise | yes | yes, with its published checkpoint |

- **Where the table comes from.** The zoo design note (`docs/design/opencood-zoo.md` in the
  repository) gives the order, the train set, the strict-load result and the training-noise
  column; that the two OPV2V CoBEVT entries are the same model class as the first entry
  (which this plugin already described as `point_pillar_cobevt`, intermediate fusion);
  F-Cooper's model name and "intermediate"; and "early fusion" for
  `pointpillar-early-lidar-opv2v`. For the last seven rows see "The second batch" below. The
  note records a strict-load review of 2026-11-28 that read each checkpoint's weights and
  config with OpenCOOD at commit `31ba160`, torch 1.12.1+cu113 and spconv-cu113 2.3.6.
  "Weights load strictly" means `load_state_dict(strict=True)` succeeded there. It does not
  mean the model ran.
- **What is not in the note's text,** for the first six rows. These were read from the
  archives themselves on 2026-12-22, when each of the five OPV2V entries was loaded strictly
  through this plugin (OpenCOOD at the commit above) and its archive listed: the "OpenCOOD
  model" names of the two PointPillar baselines (`point_pillar_intermediate`,
  `point_pillar`), which are also what each run's `loaded:` line printed; that attentive fusion is an intermediate fusion
  (its config uses `IntermediateFusionDataset`); the compression values of the two OPV2V
  CoBEVT entries (`model.args.compression` 64 and 0); that the attentive-fusion archive
  also holds a compressed variant (`compression` 2), and both models' member paths; and the
  `max_cav` facts under "Number of agents" below. The archives are not files of this
  repository, so a reader cannot check these here.
- **Compression.** "With" and "without feature compression" only tell the two OPV2V CoBEVT
  archives apart. They say nothing about the V2XSet model: its title names no compression
  setting because the design note records none. Its config has `model.args.compression: 32`
  (read from the archive in the same check), so it is a compressed model too.
- **The second batch** is the last seven rows. Their OpenCOOD model names, compression values,
  agent limits and member paths were read from the archives. "Weights load strictly" is the
  design note's review of 2026-11-28 for them; the last column is this plugin. The
  [archives](#archives-of-the-second-batch) are listed below, with the checkpoint that was
  left out, PIXOR.
- **What was run: the first six rows.** The first entry ran end to end through this plugin
  (`model run`, then `eval run`) on 2026-12-21, on two prepared V2XSet test scenes, 144
  samples. On 2026-12-22 the five OPV2V entries among them ran the same two scenes, on one
  NVIDIA A40: every run completed, wrote boxes for every sample and was scored. V2XSet scenes
  are not the OPV2V models' test split, so those five runs show that the pieces work together (member
  choice, strict load, a forward pass on real sweeps, box conversion, scoring) and give no
  benchmark number: **AP on OPV2V is unverified for every OPV2V row.** The plugin sends
  every frame with `time_delay` 0 and an identity correction; a run that completes does not
  show that a model's output is independent of fields the plugin does not send. The scenes of
  these runs were prepared before v0.2.0, so every point had intensity 0. Four of the six
  entries, all but the two OPV2V CoBEVT ones, also ran on a scene that holds the recorded
  intensity (2026-12-31, the scene the second batch ran on).
- **`model check` and these models.** The conformance check sends a small synthetic scene.
  Its points give an empty voxel set, and the forward pass of each of the first six entries
  then fails (rule 3), while the other rules pass. The check was not run for the second
  batch. Use a real scene to see a forward pass.
- **A key is a label.** The architecture, fusion class, voxel sizes and thresholds always
  come from the checkpoint's own `config.yaml`. The plugin does not check that the archive
  you pass is the one the key describes, so pass the matching archive. To see what a run
  loaded, read the `loaded:` line of its `plugin.log`: `model=` is the loaded config's
  `model.core_method` and `fusion=` its dataset class, to compare with the "OpenCOOD model"
  and "Fusion" columns above (`IntermediateFusionDataset` is intermediate,
  `EarlyFusionDataset` is early). `run.json` records the key the run was given, its
  options, the archive's MD5, `provenance.trained_with_noise` and the loaded model's name
  as `provenance.loaded_model`: compare that with the "OpenCOOD model" column. The two
  entries of a two-model archive have the same model name. There the member paths tell them
  apart: `plugin.log` names the config and weights files that were read.
- **Noise.** Every model is evaluated noise-free (`eval_noise: none`,
  [How the input is built](#how-the-input-is-built)), unless you ask for a fault spec with
  `--perturb` ([With a fault spec](#with-a-fault-spec)). The manifest's `trained_with_noise`
  repeats the two switches the design note records (`async`, `loc_err`), or `null` where the
  config has no `wild_setting` block; for the two models trained with noise it holds every
  recorded value (delay, noise strengths, seed). A run's `run.json` records every
  allow-listed key of the checkpoint it loaded, and that record is the one to trust.
- **Two models in one archive.** The archive reviewed for `pointpillar-attentive-lidar-opv2v`
  also holds a compressed variant, so the worker could not tell which config and weights to
  use. That entry therefore sets default values for `checkpoint_config` and
  `checkpoint_weights` ([The checkpoint](#the-checkpoint)). The weights path is the member
  the review read and the config path is the `config.yaml` beside it. Both members exist in
  the archive as written, and the entry loaded strictly and ran with them (2026-12-22). The
  compressed variant is now an entry of its own, and the two VoxelNet attentive-fusion
  entries share one archive in the same way: pass the same file, and the key chooses the
  model.
- **Number of agents.** The configs reviewed for `fcooper-lidar-opv2v` and
  `pointpillar-attentive-lidar-opv2v` have no `train_params.max_cav`, so the plugin sends up
  to its default of 7 agents; the F-Cooper config builds its model with
  `model.args.max_cav: 5`. Whether a frame with more agents in range than that runs is
  **unverified**. In the second batch the attentive-fusion entries and VoxelNet with early
  fusion have no such key either (7 agents); V2VNet's config lets the plugin send 7
  while its model section says 5 (**unverified** above 5); Where2comm and V2X-ViT get at most 5.
- **Adding a model** is a manifest entry only: the worker serves every key of the
  `model.yaml` beside it. Two limits:
    - The worker reads the file named `model.yaml` in its own folder and no other. A
      manifest under another file name in that folder (`--manifest other.yaml`) is checked
      by `coperceive` but not read by the worker, so a key that only that file lists is
      refused by the worker before it starts (exit 2, with the keys it does serve). Add the
      entry to `model.yaml`, or copy the plugin folder and edit the copy's `model.yaml`.
    - The worker needs PyYAML (an OpenCOOD environment has it) to read the list. Without
      it a run still works: the worker serves the one key it was started for and says so
      in its log. Any `model check` of the plugin then fails its rule 1 and names the keys
      `hello` did not list, with or without `--model`; install PyYAML in that environment.

### Archives of the second batch

Pass each file as its authors released it, except V2X-ViT's. Sizes are of the files that were
read; compare yours before you trust a member path. MD5 is what `run.json` records as
`environment.checkpoint_md5`, except in V2X-ViT's row, which names the weights file.

| Key | Archive | Size in bytes | MD5 |
| --- | --- | --- | --- |
| `pointpillar-attentive-lidar-opv2v-compressed` | `pointpillar_attentive_fusion.zip` (two models) | 45,188,266 | `0aaffd85b7430967670f1465664e89bd` |
| `v2vnet-lidar-opv2v` | `pointpillar_v2vnet.zip` | 38,809,216 | `b3defe0b836b9b46cf64ca4f231cbad6` |
| `voxelnet-attentive-lidar-opv2v` | `voxelnet_attentive_fusion.zip` (two models) | 48,300,329 | `061ea04a373380a8b99a91b0186a8081` |
| `voxelnet-attentive-lidar-opv2v-compressed` | the same file | 48,300,329 | the same |
| `voxelnet-early-lidar-opv2v` | `voxelnet_early_fusion.zip` | 23,727,242 | `9dafa589e83cd5034abf690192d47d19` |
| `where2comm-lidar-v2xset` | `point_pillar_where2comm_v2xset.zip` | 31,003,642 | `480186c44fc07efe7c1f57270d31a747` |
| `v2xvit-lidar-v2xset` | a folder, not an archive: `net_epoch60.pth` | 56,839,201 | `f7635324275557c177935175b74dfd8e` (the weights file) |

- **What was run.** On 2026-12-31 each of the seven ran one V2XSet test scene through this
  plugin with its published checkpoint, on one NVIDIA A40. The scene had been prepared with the
  intensity of the raw files. The weights loaded strictly, every frame was answered, and the
  boxes were scored. The five OPV2V models were not trained on V2XSet, so that run shows that
  the pieces work together and gives no benchmark number. AP on each model's own test split is
  **unverified**, for Where2comm and V2X-ViT too: one scene is not a split.
- **Use scenes prepared by v0.2.0 or later.** On the same scene with intensity 0 all seven
  scored lower, and Where2comm found almost no object
  ([Point intensity](#how-the-input-is-built)).
- **V2X-ViT comes as a folder**, and the plugin takes one `.zip`. Make it once:

    ```bash
    zip -j v2x-vit.zip v2x-vit/config.yaml v2x-vit/net_epoch60.pth
    ```

    A zip also stores file times, so two zips of the same files can have different MD5s.
    Runs made with different zips do not share cached results.
- **Where2comm and V2X-ViT were trained with a simulated delay of 100 ms and location noise**
  (standard deviation 0.2 m and, for the heading, 0.2 degrees), and OpenCOOD's own evaluation
  applies the same noise. The plugin does not. Their runs are noise-free, `run.json` says so,
  and the viewer labels them "noise-free (trained with delay + location noise)". **Do not
  compare their scores with published numbers measured with that noise.**
- **Where2comm here does not select what to share.** Its config sets `fully: true`: every
  agent shares its whole feature map, and the selection by confidence that the method is
  known for is off. That it was trained on V2XSet is taken from the archive's name; its config
  names no dataset.
- **VoxelNet needs a GPU:** OpenCOOD's VoxelNet moves tensors to the GPU itself, so
  `--option device=cpu` cannot work. With attentive fusion it also builds one dense grid per
  agent, so its memory grows with the number of agents. With early fusion it builds one grid
  for the merged sweep, whatever the number of agents.
- **PIXOR is not registered.** It predicts bird's-eye rectangles: four `(x, y)` corners, no
  vertical position and no height. A Coperceive box is three-dimensional, and the missing
  values are not made up. The plugin refuses its config with that reason before the model is
  built.
- **Licence.** The licence of these archives is **unknown**, as for the first batch. Ask their
  authors before you publish, pass on or sell anything made with them.

## Licence

- The plugin's own code is **Apache-2.0**.
- OpenCOOD is a **runtime dependency**: the worker imports `opencood` from the user's own
  conda environment. It is **not vendored, installed by this package, or redistributed**.
- OpenCOOD is **not Apache-2.0**. Upstream
  [`LICENSE`](https://github.com/DerrickXuNu/OpenCOOD/blob/main/LICENSE) (checked 2026-11-06)
  is the "Academic Software License: © 2021 UCLA Mobility Lab": academic or nonprofit
  researchers may use it free of charge for educational or academic research; transferring
  the software (including derivatives) to any other person or entity is prohibited; commercial
  entities must contact <jiaqima@ucla.edu>. Individual source files also carry a
  `License: TDG-Attribution-NonCommercial-NoDistrib` header.
  **Licence status: known (link above), but the user must check their own checkout and the
  checkpoint archive; any commercial or redistributed use needs a licence review.**
- The checkpoint archive is user-supplied and is not distributed with Coperceive. Its
  licence is unknown here.
- The OPV2V and V2XSet datasets publish no licence: see [datasets/opencood.md](../datasets/opencood.md).
  Research use on the HPC only; no frames, crops, screenshots or derived scene files enter a
  public repository.

## What is verified from upstream OpenCOOD (public source, checked 2026-11-06)

The seam in `opencood_engine.py` was written against, and checked against, the public
[`DerrickXuNu/OpenCOOD`](https://github.com/DerrickXuNu/OpenCOOD) `main` branch on 2026-11-06
(no commit SHA is pinned here: the user's checkout may differ, and the cluster check below
records which one runs). These are the facts the plugin relies on, with the file each comes
from:

- **Pose convention.** `opencood/utils/transformation_utils.py::x_to_world` reads
  `[x, y, z, roll, yaw, pitch]` with angles in **degrees** and builds the rotation as
  `Rz(yaw) · Ry(-pitch) · Rx(-roll)`; `x1_to_x2(x1, x2)` is
  `inv(x_to_world(x2)) · x_to_world(x1)`.
  <https://github.com/DerrickXuNu/OpenCOOD/blob/main/opencood/utils/transformation_utils.py>
- **Box formats.** `opencood/utils/box_utils.py::boxes_to_corners_3d` writes the eight corners
  in the template order `(+,-,-), (+,+,-), (-,+,-), (-,-,-), (+,-,+), (+,+,+), (-,+,+), (-,-,+)`
  (`/2` on the box dimensions, then `Rz(heading)`, then the centre). For a `postprocess.order`
  of `hwl` it **first reorders the 7-vector** with `boxes3d[:, [0, 1, 2, 5, 4, 3, 6]]` (so
  `[x, y, z, h, w, l, yaw]` becomes `[x, y, z, l, w, h, yaw]`) and then always uses the
  **l, w, h** corner template; the corner output is therefore the same geometry for both
  orders. `corner_to_center` recovers the centre as the mean of corners `0,3,5,6`, the two
  horizontal sizes from the `0-3` and `1-0` edges, the height from `4-0` (z), and the heading
  from the `0-3` edge — likewise order-independent. `project_box3d` projects corners with a
  4×4 matrix. The **7-vector's yaw is in radians**:
  `VoxelPostprocessor.generate_anchor_box` builds anchor headings with `math.radians(r)` from
  the config's degree list (`r: [0, 90]`), `delta_to_boxes3d` decodes
  `yaw = delta + anchor_heading`, and `boxes_to_corners_3d` rotates with that radian value.
  The plugin converts a 7-vector yaw to degrees; the corner path is geometry and needs no
  conversion.
  <https://github.com/DerrickXuNu/OpenCOOD/blob/main/opencood/utils/box_utils.py>
- **Inference call pattern.** `opencood/tools/inference_utils.py::inference_intermediate_fusion`
  is `inference_early_fusion`: `output_dict['ego'] = model(batch_data['ego'])`, then
  `dataset.post_process(batch_data, output_dict)`.
  <https://github.com/DerrickXuNu/OpenCOOD/blob/main/opencood/tools/inference_utils.py>
- **Model loading.** `opencood/tools/train_utils.py::create_model(hypes)` imports
  `opencood.models.<hypes['model']['core_method']>` and instantiates the class whose name
  matches ignoring case; `to_device` moves nested dicts/lists. (Its `load_saved_model` only
  finds `latest.pth`/`net_epoch<N>.pth`, which a user-supplied archive has no reason to be
  named, so the plugin loads the weights itself.)
  <https://github.com/DerrickXuNu/OpenCOOD/blob/main/opencood/tools/train_utils.py>
- **Config loading.** `opencood/hypes_yaml/yaml_utils.py::load_yaml(file, opt=None)` loads a
  YAML file and applies its `yaml_parser` (for CoBEVT-style configs,
  `load_point_pillar_params`, which fills the anchor `W/H/D` and `vh/vw/vd` and sets
  `model.args.point_pillar_scatter.grid_size` to an int64 **ndarray**). It parses with PyYAML's
  full `yaml.Loader` and then runs `eval(param["yaml_parser"])(param)`, so a config can run
  code; the plugin therefore does **not** call it by default (see
  [Weights loading and archive limits](#weights-loading-and-archive-limits)). Training
  (`opencood/tools/train_utils.py::setup_train`) writes the checkpoint's `config.yaml` with
  `yaml.dump(hypes)` *after* `load_yaml`, so a genuine checkpoint config carries numpy tags
  (`!!python/object/apply:numpy.core.multiarray._reconstruct` for `grid_size`) and
  `!!python/tuple`. (Re-read for the 2026-11-16 security review.)
  <https://github.com/DerrickXuNu/OpenCOOD/blob/main/opencood/hypes_yaml/yaml_utils.py>
- **Dataset classes and communication range.** `opencood/data_utils/datasets/__init__.py`
  defines `COM_RANGE = 70` and the four dataset classes
  (`IntermediateFusionDataset` and `EarlyFusionDataset` are the ones this plugin supports;
  late fusion and the `V2` classes are refused with a clear error).
  <https://github.com/DerrickXuNu/OpenCOOD/blob/main/opencood/data_utils/datasets/__init__.py>
- **Dataset input/output shape and types.**
  `opencood/data_utils/datasets/intermediate_fusion_dataset.py` consumes
  `retrieve_base_data`'s `{cav: {ego, time_delay, lidar_np, params}}` dict; `lidar_np` is a
  **float32 `(n, 4)` ndarray** (that is what `opencood/utils/pcd_utils.py::pcd_to_np` returns)
  and the three 4×4 matrices in `params` are **ndarrays** (float64 from `x_to_world`/`np.eye`);
  `shuffle_points` does `np.random.permutation(lidar_np.shape[0])` and
  `project_points_by_matrix_torch`/`project_box3d` take ndarrays. The dataset's
  `collate_batch_test` sets the identity `transformation_matrix`, and `dataset.post_process`
  returns **three values** `(pred_box_tensor, pred_score, gt_box_tensor)`; the first two come
  from `opencood/data_utils/post_processor/voxel_postprocessor.py`, with `pred_box_tensor` as
  `(N, 8, 3)` **ego-frame corners** after NMS and range filtering.
  <https://github.com/DerrickXuNu/OpenCOOD/blob/main/opencood/data_utils/datasets/intermediate_fusion_dataset.py>
  <https://github.com/DerrickXuNu/OpenCOOD/blob/main/opencood/data_utils/post_processor/voxel_postprocessor.py>
  <https://github.com/DerrickXuNu/OpenCOOD/blob/main/opencood/utils/pcd_utils.py>
- **A public CoBEVT/V2XSet config exists**, `opencood/hypes_yaml/point_pillar_cobevt.yaml`
  (`model.core_method: point_pillar_cobevt`, `fusion.core_method: IntermediateFusionDataset`,
  `preprocess: SpVoxelPreprocessor` with `voxel_size [0.4, 0.4, 4]`,
  `postprocess: {core_method: VoxelPostprocessor, order: hwl, target_args.score_threshold: 0.2}`,
  `train_params.max_cav: 5`). It is an example of the *shape* of the config the plugin reads;
  it is **not** claimed to be the archive's config.
  <https://github.com/DerrickXuNu/OpenCOOD/blob/main/opencood/hypes_yaml/point_pillar_cobevt.yaml>

## What is unverified until the cluster run

This list was written before any cluster run of the plugin. Since then the entries have been
loaded and run as [Registered models](#registered-models) says; for the archives used there, items 1 and 3
below are answered by those runs (the archives were listed, and the runs completed and were
scored), and item 5 by two runs of the first entry on the same GPU model that wrote the
same boxes. The list is kept for a checkpoint of your own.

1. **The archive's contents**: directory layout, config file name, weights file name/epoch, and
   therefore whether that config really is a CoBEVT/point-pillar config for V2XSet.
2. **The OpenCOOD commit in the user's environment** and whether that checkout exposes the
   entry points listed above unchanged.
3. **The numeric boxes**: no real scene has been inferred here; the mapping and box conversion
   are unit-tested against hand-computed matrices, not against ground truth.
4. **Whether the dataset `__init__` tolerates the empty `train/`/`validate/` roots** the
   engine gives it (it enumerates `validate_dir` even in test mode; empty on this side).
5. **Determinism on GPU**: before every frame the engine seeds numpy and torch from
   `blake2s(scene_id|time_us)` (`engine.frame_seed`), so OpenCOOD's point shuffle repeats for
   a second pass over the same frame — which is what `model check` rule 8 compares. CUDA
   kernels and non-deterministic torch ops are a separate question and not proven
   reproducible; if two runs differ box for box on the cluster, set
   `outputs.deterministic: false` in the manifest (rule 8 then reports `skipped`).
6. **AP**: to be measured — see [Evaluate](#evaluate).
7. **The archive's `wild_setting`**: which keys and values the real checkpoint's config
   carries (and therefore what `trained_with_noise` will report) is unknown here, and so is
   what upstream OpenCOOD assumes when a key is absent. The plugin records only what is
   present and never applies it; check it with the grep in
   [cluster check 3](#what-the-maintainer-must-check-on-the-cluster).

## Setup on the cluster (login node; compute nodes have no internet)

1. Build the OpenCOOD environment **once on the login node**, because compute nodes have no
   internet. Clone `https://github.com/DerrickXuNu/OpenCOOD` and follow *that checkout's*
   `README.md` installation section — Coperceive does not pin or copy its requirements, and
   the Python/torch/CUDA versions of the environment are the user's choice (the plugin's own
   code needs Python 3.7 or newer, `requires-python >=3.7`). Note the commit
   (`git -C <checkout> rev-parse --short HEAD`) and the versions
   (`python -c "import opencood, torch; print(torch.__version__)"`); they decide whether this
   plugin's seam runs and belong in the report. With a torch older than **2.6.0** the plugin
   refuses to load any checkpoint weights unless `--option trust_checkpoint_pickle=true` is
   passed, because `torch.load(weights_only=True)` is not safe there (CVE-2025-32434, see
   [Weights loading and archive limits](#weights-loading-and-archive-limits)); prefer an
   environment with torch 2.6.0 or newer if its CUDA build allows it.
2. The manifest resolves the environment by conda name: `environment: {conda: opencood}`.
   If your environment has another name, pass its interpreter with `--plugin-python` on
   `model run`, `model check` and `model inspect` instead of editing `model.yaml`, for
   example `--plugin-python /path/to/envs/opencood-official/bin/python`
   ([Plugin interpreter](../models.md#plugin-interpreter-plugin-python)). Nothing is
   activated; the parent starts that interpreter directly, so the same command works
   inside a Slurm job, which receives the path as given.
3. Install the plugin wheel into the Coperceive `.venv` from a local wheelhouse, as the
   [model plugin spec](../spec/model-plugin.md#installation) describes:

   ```bash
   .venv/bin/pip wheel plugins/opencood --no-deps --no-build-isolation -w ~/wheelhouse
   .venv/bin/pip install --no-index --find-links ~/wheelhouse coperceive-opencood-model
   ```

   `coperceive model inspect opencood` then prints the manifest and the resolved interpreter.
   Without the install, `--manifest plugins/opencood/coperceive_opencood_model/model.yaml`
   works too.
4. If this cluster's OpenCOOD environment needs CUDA modules on compute nodes, add them under
   `environment.modules` in the manifest; the Slurm emitter writes one `module load` per
   entry. None are pinned here because the environment's CUDA stack has not been checked.

## The checkpoint

Pass the archive on the command line; there is deliberately **no default and no hard-coded
cluster path** in the plugin:

```bash
--option checkpoint=/data/v2xset-checkpoints/cobevt_lidar.zip
```

The model option is required and the plugin fails with exit 1 when it is missing. The
archive's own `config.yaml` fixes the model architecture, fusion method, voxel size, anchor
range, box order and score threshold: the plugin reads those from the checkpoint and never
assumes them. Inside a `--slurm` job the archive is staged into the job's scratch
(`$SCRATCH/checkpoints/checkpoint/<archive name>`) and the inner `--option` points at the
staged copy. The job's `rsync` on the compute node reads the shared path once to stage
it; the inner `model run`/inference process never reads it.

**The expected archive shape is unverified.** The working assumption is one `.zip` holding a
`config.yaml` (name unknown) and one weights file (`.pth`/`.pt`/`.ckpt`, name unknown, possibly
inside a directory); the worker discovers them by suffix and prefers a config-named YAML and a
weight name containing `bestval`/`best`/`latest`/`epoch`. If the archive holds more than one
YAML or more than one weights file, the worker's error lists the candidates and you choose with
`--option checkpoint_config=<path inside the archive>` and
`--option checkpoint_weights=<path inside the archive>`. A registered model can carry those
two paths as defaults: the attentive-fusion entries do, because each of their two archives
holds two models ([Registered models](#registered-models)). `coperceive model inspect opencood`
shows the defaults. If your copy of that archive is laid out differently, pass your own
paths, or pass both options empty (`--option checkpoint_config= --option checkpoint_weights=`)
for an archive with one model, which the worker then searches itself. A default that is not
in the archive is an error that names the path. The worker extracts the archive
into a **temporary directory under the run's work directory**, discovers the two files, loads
the config and the weights into memory, deletes the extraction immediately, and logs which
files it used (name and archive-relative path) to `<work_dir>/plugin.log`. Whatever OpenCOOD
or your own model code prints goes to that file too: the worker keeps its standard output for
the messages to `coperceive`. The archive itself is never modified, and a multi-GB extraction
does not stay under `<out>/.work` on a local run (in a Slurm job the temporary directory is on the job's scratch and disappears with it).

Other options: `score_threshold` (float, negative means the checkpoint config's own value),
`device` (torch device; empty uses the parent's choice, `cuda:0` when it exposes a GPU),
`ego_agent` (agent id to attribute the fused rows to; empty uses the first vehicle, see
[How the input is built](#how-the-input-is-built)), `transmit_bits` (measure the features
agents transmit, or quantise them; off by default, see
[Measure and quantise transmitted features](#measure-and-quantise-transmitted-features)), and
the weights/archive options below.

### Config overrides

`--option config_overrides=<JSON>` changes values of the checkpoint's own `config.yaml` for one
run: a JSON list of `{"path": [key, ...], "value": value}` in one canonical form (sorted keys,
no spaces, sorted by path). Write the overrides in an experiment file's `config.overrides`
([Run an experiment on a cluster](../guides/experiments.md#config-overrides)) and coperceive
writes the option for you. The plugin checks them against the config as the archive holds it:

- each key of the path must exist and the last must hold a value, not a section;
- the value must be of the config value's kind (a whole number stays whole, a decimal takes
  any number, a boolean a boolean, text text, a flat list a list of the same length); a
  `null`, a numpy array (a value the parser computes) or a list of lists cannot be overridden;
- every `core_method` (the model, dataset, pre- and post-processor, loss and optimiser
  classes) and `yaml_parser` name code and are refused; `root_dir` and `validate_dir` are
  set by the plugin itself and `wild_setting` is only recorded, never applied, so they are
  refused too;
- `postprocess.target_args.score_threshold` and the option `score_threshold` set the same
  value: give one of the two;
- an override changes only the place its path names, so a value the file shares with other
  places through a YAML anchor (PyYAML's `dump` writes one wherever the config it writes
  held the same list or section twice, for example one range list used by two sections) is
  refused unless every one of those places is overridden too; the message names them.

The values are set on the config before its `yaml_parser` runs, so the grid size and the
anchor counts the parser computes from the range and the voxel size follow an override of
those. A value the parser itself computes would be set back by it: that is refused when the
model is loaded, naming the value (the check before a job reads the config only and runs no
parser, so it cannot see this; its diff says so in its last line). Overrides need the safe
config reader: a checkpoint whose config only OpenCOOD's own `load_yaml` reads, or whose
`yaml_parser` is not the bare name of a `load_<name>_params` function, is refused when config
overrides are given, even with `trust_checkpoint_pickle=true`; run it without config
overrides. Each applied override is one `config override <path>: <base> -> <value>` line of
`plugin.log`, and the `loaded:` line counts them (`config_overrides=<n>`).

The option is for evaluation runs only. `coperceive model train opencood` refuses it, because
the training entry does not read it: change a training value with `--override
SECTION.KEY=VALUE` (see [Train](#train)) or in your config file.

`coperceive model overrides opencood --model <key> --option checkpoint=<archive>
--option config_overrides=<JSON>` runs the same check before a job (`experiment plan` and
`experiment submit` run it too): the worker reads the config member from the zip, without
extracting the archive, reading the weights or importing OpenCOOD, and prints each base value
beside its override with the sha256 of the config file. Run it where the plugin's environment
is (`--plugin-python` names another interpreter).

### Weights loading and archive limits

- **Weights are strict by default.** The state dict must match the model's tensors exactly;
  a missing or unexpected key is an error that names `--option allow_partial_weights=true`.
  With that option the worker retries non-strictly and writes what it skipped (counts) to
  `<work_dir>/plugin.log`; `plugin.log` also says `weights=partial allowed` versus `strict`.
  Use it only when the checkpoint/config pairing is known to be a partial match.
- **The checkpoint archive is treated as code until trusted.** Two things in it can run code
  in the OpenCOOD environment: its `config.yaml` (through upstream's `load_yaml`) and its
  weights (through pickle). Both are gated by the one option
  `--option trust_checkpoint_pickle=true`; without it nothing from the archive runs, and the
  first refusal stops `configure` with an error naming the option.
- **The config is read as data.** The worker parses `config.yaml` itself
  (`opencood_config.py`): a YAML safe loader with OpenCOOD's own float resolver (`1e-3` is a
  float, as `load_yaml` makes it) that also reads exactly the tags a training run's
  `yaml.dump` writes: `!!python/tuple`, numpy scalars, dtypes and arrays
  (`numpy.core.multiarray` from numpy 1.x, `numpy._core.multiarray` from 2.x), rebuilt from
  their numeric bytes without importing or calling anything the tag names, and
  `!!python/object/apply:collections.OrderedDict` (a config built from `OrderedDict`s),
  rebuilt as an `OrderedDict` of its key and value pairs in the file's order, from either
  form that tag takes (a list of pairs, or a mapping with `dictitems`). The config's
  `yaml_parser` is applied only when it is a bare `load_<name>_params` name, looked up in the
  installed `opencood.hypes_yaml.yaml_utils`, never `eval`'d. Any other `!!python/...` tag, or
  a `yaml_parser` that is an expression, is refused with an error naming
  `trust_checkpoint_pickle`; with that option the worker hands the file to upstream's own
  `load_yaml` instead and writes that it did so to `plugin.log` (`config_loader=opencood
  load_yaml (trusted)` on the `loaded:` line; `config_loader=safe` otherwise). A
  `yaml_parser` name this OpenCOOD checkout does not define is a plain error, as it is
  upstream. Note that the config still chooses *which installed* OpenCOOD code runs before
  the weights are read: `create_model` imports `opencood.models.<model.core_method>` and the
  dataset class comes from `fusion.core_method`; that is confined to the installed package.
- **The pickle fallback is opt-in.** The worker first loads with
  `torch.load(..., weights_only=True)`, which refuses globals other than tensors. Many older
  checkpoints carry numpy scalars or helper objects and need the **legacy pickle loader**;
  that loader **executes code embedded in a user-supplied file**, so it only runs with
  `--option trust_checkpoint_pickle=true` and the use is recorded in `plugin.log`. Without
  the option the worker stops with an error naming the option instead of loading.
- **torch older than 2.6.0 needs the same opt-in for every load.** `weights_only=True` is a
  safety boundary only from torch 2.6.0: on torch 2.5.1 and older a crafted file can still
  run code through it ([CVE-2025-32434](https://nvd.nist.gov/vuln/detail/CVE-2025-32434),
  advisory [GHSA-53q9-r3pm-6pq6](https://github.com/pytorch/pytorch/security/advisories/GHSA-53q9-r3pm-6pq6)),
  and before 1.13 the argument does not exist. The worker reads `torch.__version__` and, on a
  release older than 2.6.0, a 2.6.0 pre-release or dev build (`2.6.0rc1`, `2.6.0a0+git…`,
  `2.6.0.dev…`) or a version that is not PEP 440, refuses before `torch.load` runs unless
  `trust_checkpoint_pickle=true`; the error names the torch version and the CVE. Versions
  are compared in PEP 440 order, so a post-release such as `2.6.0.post1` counts as 2.6.0 or
  newer, and a local suffix such as `+cu124` is ignored.
- **Archive size cap.** Before extracting anything, the worker sums the ZIP headers'
  declared uncompressed sizes; over the cap (default 20 GiB,
  `--option max_checkpoint_bytes=<bytes>`) the archive is refused with the declared total
  and its largest members, so a zip bomb or a wrong file is never unpacked. Raise the cap
  only for a trusted checkpoint.

## How the input is built

Schema 1 stores right-handed `FLU` poses after the [ADR 0012](../adr/0012-left-handed-sources.md)
reflection of the left-handed CARLA source. Per the upstream convention verified in
[What is verified from upstream OpenCOOD](#what-is-verified-from-upstream-opencood-public-source-checked-2026-11-06),
OpenCOOD reads `[x, y, z, roll, yaw, pitch]` in degrees and builds `x_to_world` as
`Rz(yaw)·Ry(-pitch)·Rx(-roll)`. The worker therefore inverts the reflection through that
convention: per CAV it sends the sweep with schema `y` negated, the lidar pose as CARLA
`(x, -y, z, roll, -yaw, -pitch)`, and the CAV-to-ego matrices OpenCOOD's dataset computes
(`x1_to_x2`, CARLA convention). **The mapping is exact because it inverts the adapter's own decode**, for any
roll/pitch; how large pitch and roll are in the released files is not measured in this
repository (the CARLA roads are flat, so they are expected to be near zero, but that is
unverified). The cluster checklist below includes a read-only command that prints the
roll/pitch range of real frame YAMLs; the cluster run confirms the mapping on a real scene.

**Point intensity.** The fourth value of every point is the intensity the scene stores, sent
unchanged; the models read it. For OPV2V, V2XSet and V2V4Real that is the red channel of the
point file scaled to 0 to 1, the value OpenCOOD's own loader returns
([OPV-3](../geometry/conventions.md#opv-3), [V4R-3](../geometry/conventions.md#v4r-3)). The
values of V2V4Real are much lower on average than those of OPV2V and V2XSet, on which the
registered models were trained. **Scenes prepared before v0.2.0 hold 0 there**, so
every run of a LiDAR model on them got intensity 0. Such runs keep their results, but they are
not comparable with OpenCOOD's own evaluation or with runs on scenes prepared now: prepare the
scenes again and make the runs again under a new run id
([what to do](../datasets/opv2v.md#scenes-prepared-before-v020)). `model run` warns when it
is given such scenes.

What intensity 0 does to the detections was tried on 2026-12-31 on one V2XSet test scene,
prepared both ways, with eleven of the thirteen models above (not the two CoBEVT models trained
on OPV2V). Each of the eleven scored lower with intensity 0, and Where2comm found almost no
object. So a low score on such a scene says little about the model. How much a model loses on
other scenes is **unverified**.

Per frame:

- **Agents asked of the parent:** `vehicle` and `infrastructure`, so the V2XSet roadside
  unit's sweep is part of the fusion (`inputs.agents`).
- **Ego:** `--option ego_agent=<agent id>` when set (it must be one of the scene's
  requested agents; a clear `unsupported` error otherwise). Empty (default) means the first
  `vehicle` in the scene's agent order (`configure.agents`), which mirrors OpenCOOD's own
  dataset rule: its CAV list is sorted and the first non-negative CAV id is the ego, with the
  V2XSet roadside unit (`-1`) last and never the ego. The ego is put first in the per-CAV
  batch (CAV id `0`) and gets the fused rows; a frame where the ego has no pose or sweep
  yields no boxes rather than boxes attributed to another agent. `--agents` restricts which
  CAVs are sent and can therefore change the default ego; do not pass a subset when
  reproducing a fused result. The manifest states this rule (`inputs.ego`), and a run with
  a fault spec leaves exactly this agent untouched.
- **CAV selection:** the ego plus every CAV within the checkpoint environment's
  `COM_RANGE` (70 m in OpenCOOD `main`), nearest first, infrastructure last, at most the
  checkpoint config's `max_cav` CAVs (`5` in the CoBEVT config).
- **Fused rows:** attributed to the ego vehicle, `source: fused`, category `vehicle` (the
  releases annotate vehicles only), `frame: world`, converted from OpenCOOD's ego-frame
  corners through the ego pose and the reflection. Score is the checkpoint's classification
  probability after its own score threshold.

Not stored in schema 1 and therefore fixed — the engine sends the CoBEVT/V2XSet-era
priors: `ego_speed = 0.0`, `time_delay = 0.0` and an identity
`spatial_correction_matrix` (schema 1 stores no speeds or asynchronous delays). Camera
images are not used at all (the first model is LiDAR-only).

**Evaluation is noise-free unless you ask for a fault spec.** A checkpoint config's top-level `wild_setting` block (OpenCOOD's
asynchronous-delay and localisation-noise settings) is read **only to record what the
checkpoint was trained with**; it is **never applied**. Every frame is sent with
`time_delay = 0` and the identity `spatial_correction_matrix`, whatever `wild_setting` says,
so a checkpoint trained with delay or location noise is evaluated on clean, synchronous poses.
The engine copies the allow-listed keys that are present — `async` (bool), `async_mode` (str),
`async_overhead` (number), `loc_err` (bool), `xyz_std` and `ryp_std` (float; a whole number
such as `0` is recorded as `0.0`), `seed` (int) — from the config as loaded, before anything
else touches it, into
`trained_with_noise`; numpy scalars become plain numbers and values of any other type are
dropped. A config without a `wild_setting` mapping gives `null`. **An absent key means
unknown**, not "off": the plugin does not fill in upstream defaults. The worker reports
`eval_noise: "none"` and `trained_with_noise` on every `configured` message, and both end up
in `run.json` `provenance` (see [Evaluate](#evaluate)); the viewer labels a run whose
checkpoint reports `async: true` and/or `loc_err: true`, for example "noise-free (trained
with delay + location noise)", or "fault spec applied (trained with delay + location
noise)" for a run [with a fault spec](#with-a-fault-spec), and shows no label otherwise. Of the
registered models only V2X-ViT uses the delay and the correction in its forward pass. It gets
the values above, which for these two are what OpenCOOD itself computes when nothing is
delayed. The speed reaches it too, but its layers do not use it (read in its code).

### With a fault spec

`coperceive model run opencood ... --perturb SPEC` applies coperceive's own fault spec
([Perturbations](../spec/perturbations.md)) to what the worker is sent. It is not OpenCOOD's
`wild_setting`, it is never switched on by a checkpoint, and its numbers are not comparable
with a paper's noisy-setting numbers.

- **What is faulted.** The manifest declares that the worker reads the poses and the LiDAR
  sweeps of every frame (`inputs.frame_inputs: [poses, points]`). The parent changes exactly
  those before a frame is sent: a pose is moved or turned, an agent's pose and sweep come
  from an earlier sample, an agent or its sweep is left out, the points of a sweep are
  displaced. The worker builds its per-CAV batch from the frame as always, so nothing in
  OpenCOOD is modified and no OpenCOOD code is copied.
- **One ego.** The fault spec never touches the ego, and the ego is the one of the
  [rule above](#how-the-input-is-built): `--option ego_agent`, else the first vehicle. On a
  V2XSet scene whose first agent is the roadside unit, the ego is still the first vehicle,
  and the roadside unit is faulted like every other cooperating agent. The parent tells the
  worker which agent it left untouched; if the worker would use another one, it refuses
  the scene with a message that names both agents. A scene without a vehicle among the
  run's agents is refused before the run starts.
- **Signs.** A faulted pose goes through the same conversion as a clean one, so a scene
  `+y` offset arrives as `-y` and a `+yaw` offset as `-yaw` in OpenCOOD's left-handed
  `[x, y, z, roll, yaw, pitch]`. Worked example: a CAV at scene `(10, 5, 0)` with yaw 0 gets
  `pose_offset_y: 2` (two metres to the left) and `pose_offset_yaw: 10` (counter-clockwise
  seen from above). The frame carries the scene pose `(10, 7, 0)` with yaw 10°, and
  OpenCOOD receives `[10, -7, 0, 0, -10, 0]`. With the ego at the origin, a point one metre
  ahead of that CAV lands at OpenCOOD-ego `(10.9848, -7.1736, 0)`, the mirror image of the
  scene point `(10.9848, 7.1736, 0)`. A yaw offset turns the pose about the scene's
  vertical axis, also when the stored pose is tilted: a CAV stored with yaw 30° and pitch
  20° that gets `pose_offset_yaw: 10` is sent with yaw 40°, pitch 20° and no roll, which
  OpenCOOD receives as `[10, -5, 0, 0, -40, -20]`, and a point one metre ahead of it lands
  at OpenCOOD-ego `(10.7198, -5.6040, -0.3420)`. Tests pin both examples through the
  worker's own conversion functions.
- **Delay.** For a delayed agent (`latency_frames`, `latency_ms`, a per-agent
  `time_offset_ms`) the frame carries the earlier pose and sweep, and it says how old they
  are. The worker passes that on as the CAV's `time_delay`, the per-agent delay input of
  OpenCOOD's data pipeline, which counts whole data frames of 100 ms: 100 ms is 1, 250 ms
  is 2, and a remainder below one step is dropped. The ego's is always 0. The unit was read
  in an OpenCOOD installation at the commit the zoo design note names
  (`docs/design/opencood-zoo.md` in the repository); whether your checkout uses the same
  unit is yours to check.
- **What is not emulated.** The `spatial_correction_matrix` stays the identity and the
  geometry is always "delayed agent to current ego". A model whose forward pass reads the
  delay or the correction (V2X-ViT style), or whose config asks for delayed-ego geometry,
  therefore sees coperceive's latency fault, not the asynchronous setting it was trained
  with; no such model has been run with a fault spec (**not tested**). The faulted pose is
  also what the worker sends as the CAV's own pose, so OpenCOOD's range filter sees the
  faulted position.
- **What the run records.** `run.json` `provenance.eval_noise` is `"coperceive-fault-spec"`
  in place of `"none"`, next to `trained_with_noise` (unchanged) and `perturbation` (the
  spec). The value is the name of the fault spec format for both versions of the spec; a
  version 1 spec is recorded as its eight flat fields, without a `format` key of its own.
  A spec that switches nothing on (the neutral cell of a robustness sweep, or a spec with
  only a seed) is still a fault spec: its run records the same value, not `"none"`.
  The predictions panel shows the spec in one line. A faulted run is never labelled
  "noise-free": for a checkpoint trained with noise the line under the run menu reads
  "fault spec applied (trained with delay + location noise)", and for a checkpoint trained
  without noise there is no such line. `plugin.log` says
  `eval_noise=coperceive-fault-spec` on its `loaded:` line. A later run into the same run
  folder that is answered from the cache keeps `eval_noise` only when it has the same
  fault spec as the run that recorded it.

Prediction boxes come back as upstream ego-frame corners. The config's `postprocess.order`
reorders only the 7-vector form (`hwl` = `[h, w, l]`); the corner form is order-independent
(upstream reorders the 7-vector before writing corners and always uses the l, w, h template),
so an `hwl` checkpoint cannot swap a car's length and height on the corner path. The worker
parses corners with the l, w, h template and only the 7-vector path applies the order mapping
(and converts its radian yaw to degrees, as above). For the output side, with
`S = diag(1, -1, 1)` and `T` the schema ego pose, an OpenCOOD ego-frame box maps to the scene
as `p_scene = T · S · p_ego` and `yaw_world = yaw_ego_schema - yaw_ego_carla` (the
OpenCOOD/carla heading changes sign under the reflection). Both are asserted against a hand
calculation in the tests; the existing reflection tests stay.

## Run

Staged scenes come from `coperceive adapters ingest v2xset …` (see
[datasets/opencood.md](../datasets/opencood.md)); lidar points must be present, and
`model run --slurm` stages `points.bin` for this lidar model.

The examples run the V2XSet model; for another registered model change `--model` and the
archive ([Registered models](#registered-models)).

Local (inside an allocation or on a workstation with the OpenCOOD env):

```bash
coperceive model run opencood \
  --scenes /path/to/staged-scenes \
  --out /path/to/predictions \
  --run-id opencood-cobevt \
  --model cobevt-lidar-v2xset \
  --option checkpoint=/path/to/cobevt_lidar.zip
```

Slurm (partition and scratch template come from your cluster profile/environment):

```bash
coperceive model run opencood \
  --scenes /path/to/staged-scenes \
  --out /path/to/predictions \
  --run-id opencood-cobevt \
  --model cobevt-lidar-v2xset \
  --option checkpoint=/path/to/cobevt_lidar.zip \
  --slurm --submit
```

With an OpenCOOD environment that is not named `opencood`, add its interpreter to either
command, for example:

```bash
coperceive model run opencood \
  --scenes /path/to/staged-scenes \
  --out /path/to/predictions \
  --run-id opencood-cobevt \
  --model cobevt-lidar-v2xset \
  --option checkpoint=/path/to/cobevt_lidar.zip \
  --plugin-python /path/to/envs/opencood-official/bin/python \
  --slurm --submit
```

If that environment runs only on one class of GPU (an older torch build has no kernels for
newer cards), ask for it for this run with `--slurm-gres` and `--slurm-constraint`. The
manifest pins no GPU class, because that depends on your environment and your cluster, not
on the model:

```bash
coperceive model run opencood \
  --scenes /path/to/staged-scenes \
  --out /path/to/predictions \
  --run-id opencood-cobevt \
  --option checkpoint=/path/to/cobevt_lidar.zip \
  --plugin-python /path/to/envs/opencood-official/bin/python \
  --slurm-gres gpu:typea:1 \
  --slurm-constraint 'feata|featb' \
  --slurm --submit
```

`typea`, `feata` and `featb` are placeholders for the GPU type and node feature names your
cluster lists; [Slurm mode](../models.md#slurm-mode-and-provenance-timings) gives the allowed
forms and the order in which the flag, the environment variable and the manifest apply.

To run a model from a codebase that `coperceive model clone` cloned (another commit of
OpenCOOD, or a codebase with OpenCOOD's layout under another package name), add
`--option code_dir=<the clone folder it printed>` and `--option code_package=<package>`. The
plugin checks the clone again just before the import and imports the package from that
folder only; [Bring your own model](../guides/own-model.md#run-a-model-from-the-clone) says
what is checked and what the run needs. Without `--plugin-python`, such a run takes the
interpreter that `coperceive model clone --python` recorded beside the clone. The worker's
`hello` reports the commit of the clone it checked, and `run.json` records it as
`provenance.code_commit` (`null` when the package is the environment's own). A codebase
whose commit holds a compiled extension only as source (v2x-vit's post-processor imports
one) needs `coperceive model build` and `--option code_build=true`:
[Build compiled extensions beside the clone](../guides/own-model.md#build-compiled-extensions-beside-the-clone).

`--slurm` without `--submit` prints the sbatch and writes it under `<out>/.slurm/`, along
with the `.scenes.txt` files-from list; the checkpoint is staged into scratch before the run
and never copied home as a result. `resources.seconds_per_sample`, `staging_seconds` and
`conversion_seconds` in the manifest are **estimates** (inference, checkpoint staging and
model loading have not been timed on the cluster from this repository): `--time` uses them
only until a run under `--out` reports `provenance.timings`.

## Evaluate

```bash
# --predictions names the run root when it is not <scenes>/predictions
coperceive eval run opencood-cobevt --root /path/to/staged-scenes \
  --predictions /path/to/predictions
coperceive eval report opencood-cobevt --root /path/to/staged-scenes \
  --predictions /path/to/predictions
```

The run is a normal predictions run: categories/sources/score note are in `run.json`,
`provenance` records the plugin, model, manifest hash, checkpoint archive digest and hashed
file record, environment and timings, plus `eval_noise` (`"none"`: every frame was sent
noise-free; `"coperceive-fault-spec"`: the run applied a fault spec, recorded beside it as
`perturbation`) and `trained_with_noise` (the checkpoint's allow-listed `wild_setting` values,
or `null` when its config has none), as described under
[How the input is built](#how-the-input-is-built). Predicted category `vehicle` matches the ground-truth
category the OPV2V/V2XSet adapters write.

**Expected AP: to be measured.** The CoBEVT paper
([arXiv:2207.02202](https://arxiv.org/abs/2207.02202)) reports numbers for its own training
and evaluation protocol, and the OpenCOOD model zoo report other numbers for other
checkpoints; neither is a claim about *this archive's* epoch/config. Quote a number only
after a cluster run of this exact checkpoint on this exact staged split, and record the run id
and job id next to it.

## Capture feature maps

`--capture-features` also saves, for every frame the model runs, one map per agent of the
bird's-eye-view features that agent brings to the fusion and one map of the fused features.
For models whose fusion has one, it also saves each agent's share in the fusion.
The run's boxes are the same with and without it. The files, the reduction (`mean_abs`), the
grid and the byte budget are specified in [Feature capture](../spec/feature-capture.md).

```bash
coperceive model run opencood \
  --scenes /path/to/staged-scenes \
  --out /path/to/predictions \
  --run-id opencood-cobevt-features \
  --model cobevt-lidar-v2xset \
  --option checkpoint=/path/to/cobevt_lidar.zip \
  --capture-features --capture-max-bytes 268435456
```

- **Where the files go.** `<out>/<run-id>/<scene>/features/`: two files per frame and an
  `index.json` per scene. `run.json` `provenance.feature_capture` lists the scenes with sizes
  and hashes and says, for the run folder and for each scene, whether capture is `complete`,
  `partial` or `unavailable`, with the reason; the command prints the same in one line.
- **How.** The worker registers two forward hooks on the model your OpenCOOD environment
  built, and a third for the fusion weights, and removes them when the run ends. Nothing of
  OpenCOOD is changed or copied, and `plugin.log` names the hooked modules
  (`feature capture on: …`, `fusion weights on: …`). Each hook keeps only its reduced map:
  no raw feature tensor or attention matrix is held after the hook, or written.
- **Which models,** by the model class the checkpoint's config builds:

    | Registered models | Per-agent map, before fusion | Fused map |
    | --- | --- | --- |
    | the three CoBEVT entries, F-Cooper | the output of the last of `backbone`, `shrink_conv` and `naive_compressor` the model has, which is what its fusion module receives | the output of `fusion_net` |
    | PointPillar attentive fusion | the output of the backbone's first block (after its compression module, when the model has one) | the output of the backbone's first fusion module |
    | PointPillar and VoxelNet early fusion | not available: the sweeps are merged before the network, so there are no per-agent features | |

    Any other model class (V2VNet, VoxelNet attentive fusion, Where2comm, V2X-ViT) is
    reported as not available, by name: the plugin does not guess
    from attribute names. So is a checkpoint whose config sets `fusion.args.proj_first` to
    false. [Config overrides](../guides/experiments.md#config-overrides) count: that setting
    and the grid are read from the config with the overrides set. The same class names are
    looked for in [registered code](../guides/own-model.md#save-feature-maps).
- **Fusion weights.** Each agent's share in the fusion at every cell, from 0 to 1, adding up
  to 1 over the agents. What it is a share of depends on the fusion
  ([definitions](../spec/feature-capture.md#fusion-weights)):

    | Registered models | Share | Read from |
    | --- | --- | --- |
    | PointPillar attentive fusion | of the fused value (`fused_share`): the attention weight of each agent for the ego | worked out from the inputs of the first fusion module's attention, and used only when it gives that module's own output |
    | the three CoBEVT entries | of the attention (`attention_share`), not of the fused value | the softmax of the last block's window attention |
    | F-Cooper | of the channels whose largest value is the agent's (`channel_share`): this fusion has no weights | the input and the output of `fusion_net` |

    For any other fusion, for example a CoBEVT config with its agent mask off, the command
    and the viewer say "fusion weights not available" with the reason, and the other maps
    are saved as before. When only some frames have none, the command says for how many
    ("fusion weights missing for 1 of 144 frames") with the reason at the first of them. A
    share describes one step inside the model, and for CoBEVT not where the fused value comes
    from. It does not say that the agent helped: for that,
    [leave it out](../guides/agent-contribution.md).
- **Agents and frame.** A frame's planes are in the order the agents were sent (the ego, then
  the others by distance) and carry the scene's agent ids. The grid is the checkpoint
  config's `preprocess.cav_lidar_range` in the ego's body frame, already converted from
  OpenCOOD's left-handed frame, with the ego pose the frame's boxes were placed with. A
  frame whose feature rows cannot be matched to agents (the model kept fewer agents than
  were sent, or two agents share one sweep file) is not written: capture stops there for
  the rest of the run, with that reason, and the run goes on.
- **Budget, cache and jobs.** A run folder stores at most 256 MiB of feature files unless
  `--capture-max-bytes` says otherwise, counting what earlier commands with the same run id
  stored; when that is reached, capture stops at a frame boundary and the run goes on. With the option the per-scene result cache is not read,
  because features come only from a model that runs. With `--slurm` the job's run line
  gets `--capture-features` (and `--capture-max-bytes` when given), and the run folder comes
  home with its `features` folders. That job sees no scene an earlier command stored: its
  budget and the listing in `run.json` are for its own scenes only, so use a new run id for
  other scenes. The desktop app's job takes the same options: **New evaluation →
  Save feature maps**, with an optional budget in MiB. An experiment, an experiment grid and
  a robustness sweep have no capture option, so their jobs and job arrays save no maps.
- **Seeing them.** The viewer's [Feature maps](../viewer.md#feature-maps) block draws a
  frame's map under the scene and marks on the timeline where maps exist and why they stop.
  For a cluster run opened in the desktop app it first
  [fetches the maps of the scene](../viewer.md#fetch-the-maps-of-a-cluster-run).
- **A real run with fusion weights.** Attentive fusion and CoBEVT ran on two V2XSet test
  scenes with the maps and weights saved. The shares of every cell added up to 1, and the
  boxes were the same as without them. Attentive fusion's shares vary over the scene;
  CoBEVT's attention was nearly even there, so its map looks almost flat. The prepared scenes
  held intensity 0 for every point, which these models were not trained on, so the shares can
  look different on scenes that keep the recorded intensity.
- **Unverified until a real run:** the size of the maps of models other than the CoBEVT V2XSet
  entry, F-Cooper and attentive fusion (those three were measured in a real run), and the time the
  hooks add per frame.
- **Row and column directions: verified.** The real CoBEVT, F-Cooper and attentive-fusion
  models, with real checkpoints, ran on synthetic frames with blocks of points at known
  positions in the ego's and in a second agent's sweep. Each agent's map and the fused map
  changed at the cells the grid gives for those positions at least three and a half times
  more than at the flipped cells, and every cell was square: rows run along y and columns
  along x, as the format says.

## Measure and quantise transmitted features

In an intermediate-fusion model every agent but the ego sends features to the ego.
`--option transmit_bits=N` counts the bytes of what each of them sends, per frame, and can
send fewer bits:

| `transmit_bits` | Counted | Boxes |
| --- | --- | --- |
| `0` (default) | nothing | as always |
| `32` | the float32 values | the same as with `0` |
| `16`, `8`, `4`, `2` | the values quantised to that many bits | those of a model whose ego received exactly the quantised features |

```bash
coperceive model run opencood \
  --scenes /path/to/staged-scenes \
  --out /path/to/predictions \
  --run-id opencood-cobevt-8bit \
  --model cobevt-lidar-v2xset \
  --option checkpoint=/path/to/cobevt_lidar.zip \
  --option transmit_bits=8
```

Use one run id per value, then score the runs as usual to see what each width costs in
accuracy. `coperceive eval budget` puts the scored runs into one table and plot of accuracy
against bytes per frame ([Communication budget](../guides/communication-budget.md)).

- **Where the sizes go.** `<out>/<run-id>/<scene>/transmitted.json`: bytes per frame and
  agent. `run.json` `provenance.transmitted_features` lists the scenes with their totals, and
  the command prints one line. The record that is counted, with its 32-byte header, the
  quantisation and the file are specified in
  [Transmitted features](../spec/transmitted-features.md).
- **Measured, not computed.** The plugin writes each agent's features as bytes during the
  forward pass and counts them. With fewer than 32 bits it also reads them back, and the
  model goes on with what was read.
- **What is counted, by the model class the checkpoint's config builds:**

    | Registered models | What each agent but the ego sends |
    | --- | --- |
    | CoBEVT and F-Cooper entries whose config sets a compression | the output of the trained compressor's encoder |
    | the same models without compression | the features the fusion module is given |
    | PointPillar attentive fusion | one tensor per backbone scale, all added up: the block's output, or its compressor's encoder output |
    | PointPillar and VoxelNet early fusion | refused: the agents send raw points. The viewer's [What agents send](../guides/what-agents-send.md) measures those |

    Any other model class (V2VNet, VoxelNet attentive fusion, Where2comm, V2X-ViT) is refused
    by name before a frame runs. Run it without the option.
    A class is recognised by its name and its modules, as OpenCOOD has them at the commit
    this page names. With your own code (`code_dir`), a class of the same name may send
    something else: compare the `layers` in `transmitted.json` with its forward pass.
- **The ego** receives and sends nothing: its own features are never counted or quantised. A
  frame where it is alone has no senders. An agent that is not sent to the model is not
  listed: one beyond the model's communication range, one over the checkpoint's limit on the
  number of agents (`max_cav`; the nearest are kept), one with no sweep at that time, or one
  that `--agents` leaves out.
- **Attentive fusion with a compressed scale.** There OpenCOOD's own forward pass computes the
  next scale from the compressor's decoded output. Below 32 bits every agent but the ego
  therefore computes its next scale from the quantised form of what it sent, so the boxes
  carry that effect too, and not only a receiver's loss. Scales without compression do not
  have it: an agent goes on from its own unquantised features. Of the registered models, only
  `pointpillar-attentive-lidar-opv2v-compressed` is such a model.
- **Together with `--capture-features`,** below 32 bits: for CoBEVT and F-Cooper the captured
  agent maps show the quantised features, as the fusion received them. For attentive fusion
  they show the first scale before it is quantised, so the map does not show what the option
  did to it; when that scale is compressed, they show what its compressor decoded from the
  quantised features.
- **When a frame cannot be measured** (features that are not finite cannot be quantised; the
  model kept fewer agents than were sent), the frame is answered with an error, and the scene
  fails with that reason. No size is ever written as zero.
- **Bit width is not the compression ratio.** The ratio (`model.args.compression`) is part of
  the trained weights, so one checkpoint has one ratio. The two OPV2V CoBEVT entries with
  and without compression are different training runs: say so when you compare them.
- **Cluster jobs.** `--slurm` writes the option into the job like any other. In the desktop
  app, open **New evaluation**, choose `opencood` under **Pipeline**, enter the model's name
  in **Model key**, and type `transmit_bits=8` in the **extras** field; the job passes the
  same `--option`. The app checks only that the model has an option of that name, not the
  value: `transmit_bits=3` is refused by `coperceive model run` when the job starts, after the
  wait in the queue, and no frame is run. **New experiment** has no field for this option. **Open
  predictions** copies `transmitted.json` with the run, and the viewer shows the sizes under
  [What agents send](../viewer.md#what-agents-send).
- **Checked with real checkpoints** of CoBEVT, F-Cooper and attentive fusion on a GPU, on the
  same prepared V2XSet test scenes: every frame was measured, and the boxes at 32 equal those
  without the option. **Unverified:** the accuracy at each width over a whole test set, and
  the time the option adds beyond single runs.

## Train

`coperceive model train opencood` starts **your own OpenCOOD training**: the module
`opencood.tools.train` of the installation in the plugin's interpreter, run as that
installation's command line runs it. The plugin copies nothing from OpenCOOD; its licence
([Licence](#licence)) covers your training as it covers your evaluation. The steps and
options are on [Train a model](../guides/train-a-model.md). What the plugin relies on was
read from an OpenCOOD installation at commit `31ba160`, the one the
[registered models](#registered-models) were checked against; the list is in the design note
(`docs/design/v02-a4-training-runs.md` in the repository).

**What one short cluster run confirmed.** One Slurm job trained one epoch of the F-Cooper
LiDAR model on a small OPV2V split, a second job resumed it for one more epoch, and the
result was evaluated with `model run`. It confirmed that the training module reads
`config.yaml` from the run folder it is given as its model directory (the run stopped after
the epochs that copy asked for, not those of the file it came from) and writes its checkpoints
there as `net_epoch<N>.pth` after epoch N; that a resume continues from the checkpoint in
the folder (there was one, so the choice among several was not exercised); that with the
distributed-mode variables removed the module trains without distributed mode inside a Slurm
job; and that its progress text reaches `train.log`. It did not record the commit of the
installation it used, gave no override, kept `save_freq` and `eval_freq` at 1, had no
`latest.pth` or other `*epoch*.pth` file in the folder, and its log does not show the number
of data-loader workers, so the rules for those still rest on reading the code only. Two
short epochs say nothing about how well a model trains; no accuracy is claimed for them.

**What a longer run showed.** The same model was trained again on the same small split, for a
few hundred steps, with `coperceive experiment train`. The first job reached its time limit
while it validated its second epoch. Both finished epochs had their checkpoint, and the second
had no validation value. The job ended without its closing lines; its script was written by a
version that did not yet pass the scheduler's stop on to the training
([what a stopped job prints now](../guides/train-a-model.md#at-the-time-limit-or-after-a-cancel)).
A second job, a run of its own, continued from the newest checkpoint and trained to the end.
Its best checkpoint was packaged with `model package` and evaluated with `experiment submit`
on one OPV2V test scene that was in neither data folder.

**The result is not a usable detector.** It found few of the objects in that scene. The
training was short and used a small share of OPV2V; whether that explains the score is **not
established**. The [point intensity](#how-the-input-is-built) is not the cause: the scene was
evaluated with intensity 0 and prepared again with the intensity of the raw files, and the
score stayed about the same. So the run shows that the steps work together. It does not show
how good a model trained this way can become.

```bash
coperceive model train opencood --model fcooper-lidar-opv2v \
  --config /path/to/OpenCOOD/opencood/hypes_yaml/point_pillar_fcooper.yaml \
  --train-root /path/to/opv2v/train --validate-root /path/to/opv2v/validate \
  --out /path/to/training --run-id fcooper-a --epochs 2 \
  --plugin-python /path/to/envs/opencood/bin/python \
  --slurm --slurm-partition <partition> --slurm-time 02:00:00 \
  --slurm-scratch-template '/scratch/$USER/$SLURM_JOB_ID'
```

- **The config** is a hand-written OpenCOOD training YAML, such as the ones in your
  checkout's `opencood/hypes_yaml/`. The plugin reads it as plain data with its safe reader
  and writes `<run folder>/config.yaml` with `root_dir` and `validate_dir` set to the two
  data folders, `train_params.epoches` set to `--epochs`, and the overrides applied. Your
  file is not changed. A `config.yaml` that a training run dumped carries Python tags (tuples,
  numpy values) and is refused, as is any other value that is not text, a number, true or
  false, a list or a map (an unquoted date, for example) and a `yaml_parser` that is not a
  bare function name.
- **The data folders** are OpenCOOD's own raw layout (scenario folders), not Coperceive
  scenes. The training module starts eight data-loader workers, so the job asks for eight
  CPUs; its memory request (32 GB) is an estimate.
- **`--model`** labels the run with a registered model key. The model that is trained is
  the one your config names; the plugin does not compare the two. Of the model's options,
  training reads only `trust_checkpoint_pickle`, and refuses `code_dir` and `code_package`
  with a value, and `code_build=true`, when the training starts: they choose the code of
  `model run` only, and
  training always starts the environment's own `opencood`. The others (`checkpoint`,
  `device` and so on) are accepted and ignored.
- **Overrides** may change numbers and booleans under `train_params`, `optimizer` and
  `lr_scheduler`, for example `--override train_params.batch_size=4` or
  `--override train_params.save_freq=1`. A `batch_size`, `save_freq` or `eval_freq` below 1
  is refused at the start: OpenCOOD would fail on it only after the first epoch.
- **Epochs only.** OpenCOOD has no step limit; without `--epochs` the config's own
  `train_params.epoches` limits the run. One epoch is the number of training frames
  divided by the batch size; choose the data and `--epochs` to bound a run. A validation
  folder with fewer frames than one batch makes OpenCOOD's validation fail.
- **Curves.** `curves.jsonl` has the loss terms of each step, as the progress text names
  them (`loss`, `conf_loss`, `loc_loss` for the PointPillar losses), and one validation
  `loss` per validated epoch. OpenCOOD computes no accuracy during training, so the best
  checkpoint is the one with the lowest validation loss. Its binary event files are written
  as usual and are not read.
- **Checkpoints** are `net_epoch<N>.pth` in the run folder. A folder that already holds
  checkpoints, or a `latest.pth`, is refused, because OpenCOOD would continue or skip by
  itself. So is a folder with any other file named like `*epoch*.pth`: OpenCOOD searches
  for its newest checkpoint with that pattern. A start that was refused leaves only
  `train.log` behind, and the corrected command can use the same run id.
- **Resume** with `--resume-from <run folder>/net_epoch<N>.pth`, a larger `--epochs`, and
  `--option trust_checkpoint_pickle=true`: OpenCOOD loads that file with its own loader,
  which unpickles it and can run code from a crafted file. Resume only from a checkpoint
  you trust. In the same run folder only the newest checkpoint can be resumed; any
  checkpoint can start a new run (another `--run-id`), into which it is copied.
- **What a resume carries over** (read from the code of the installation named above).
  OpenCOOD saves and loads the model's weights only. The optimiser starts without its earlier
  state, `--seed` seeds the generators again, and the learning rate goes on from the epoch
  number. Weights whose names do not match those of the model in your config are skipped
  without a message, so resume with the config that trained the checkpoint.
- **Distributed training is off.** The entry removes `SLURM_PROCID`, `RANK`, `WORLD_SIZE`
  and `LOCAL_RANK` from the training's environment, so a job trains on one GPU.
- **Evaluate the result** with `coperceive model package`, which writes the run folder's
  `config.yaml` and one checkpoint (the best one, or the one you name) into an archive with a
  provenance file beside it, and run it as any other archive. The train block's
  `writes.package` says so; the checkpoints the cluster runs above wrote were zip archives
  (torch's own format), so a checkpoint that does not read as one is refused as not whole:

    ```bash
    coperceive model package opencood --out /path/to/training --run-id fcooper-a \
      --to /path/to/packaged
    coperceive model run opencood --model fcooper-lidar-opv2v \
      --option checkpoint=/path/to/packaged/fcooper-a-net_epoch2.zip ...
    ```

    Use scenes prepared by v0.2.0 or later for this: training reads the raw files with their
    intensity, and scenes prepared earlier hold 0 ([Point intensity](#how-the-input-is-built)).

## What the maintainer must check on the cluster

All commands below are read-only. Record the output in the task/PR (no dataset bytes, no
checkpoint bytes in the repository).

1. **Archive contents and digests** (they are unknown to this repository):

   ```bash
   unzip -l /data/v2xset-checkpoints/cobevt_lidar.zip
   md5sum /data/v2xset-checkpoints/cobevt_lidar.zip
   # read-only: stream the weights file (.pth path from the listing) through md5sum
   unzip -p /data/v2xset-checkpoints/cobevt_lidar.zip \
     '<weights .pth path from the listing>' | md5sum
   ```

   Record the listing (`unzip -l`), the archive digest and the **weights** digest. Note the
   directory layout, the config file name and the weights file name/epoch. If there is
   exactly one YAML and one weights file, no extra options are needed. The archive digest is
   what `hello` and `run.json` `provenance.checkpoint.md5` report (the parent recomputes it
   from the file and refuses a mismatch); the weights digest is evidence for comparing this
   copy with the model-zoo table or another copy — the plugin does not hash the weights
   itself. The plugin only accepts an archive whose config is named `config.yaml`/`config.yml`
   from discovery; any other name needs `--option checkpoint_config=...`.

2. **Roll/pitch in the real frame YAMLs** (read-only) — is the assumption that flattened
   CARLA roads make pitch/roll ~0 true? The plugin's inversion is exact regardless, but this
   is the evidence the docs lack:

   ```bash
   .venv/bin/python - <<'PY'
   import glob
   import yaml
   paths = sorted(glob.glob("/data/v2xset/validate/*/*/*.yaml"))[:200]
   poses = [yaml.safe_load(open(p, encoding="utf-8"))["lidar_pose"] for p in paths]
   print(len(poses), "poses")
   print("roll  deg: min %.6f max %.6f" % (min(p[3] for p in poses), max(p[3] for p in poses)))
   print("pitch deg: min %.6f max %.6f" % (min(p[5] for p in poses), max(p[5] for p in poses)))
   PY
   ```

   Record the range in the PR. If it is not ~0, the plugin still inverts the adapter's decode
   exactly, but a large range is the first thing to look at if boxes look rotated.

   The frame convention itself, against the dataset's own protocol file: `lidar_pose` must be
   `[x, y, z, roll, yaw, pitch]` in **degrees** (six numbers, CARLA's Z-up left-handed world),
   and the scene's `data_protocol.yaml` should agree with the staged clock (0.05 s step, sync
   mode):

   ```bash
   SCENE=/data/v2xset/validate/<scene>
   head -20 "$SCENE"/data_protocol.yaml
   .venv/bin/python - "$SCENE" <<'PY'
   import glob
   import sys
   import yaml
   frame = sorted(glob.glob(sys.argv[1] + "/*/*.yaml"))[0]
   lidar_pose = yaml.safe_load(open(frame, encoding="utf-8"))["lidar_pose"]
   print(frame)
   print("lidar_pose", lidar_pose)
   print("length", len(lidar_pose), "(must be 6: x, y, z, roll, yaw, pitch in degrees)")
   PY
   ```

3. **Checkpoint config** — confirm it is a CoBEVT/point-pillar config and note the values the
   plugin will read (do not change them). The plugin reads the config out of the archive's
   discovered YAML; the command below only prints it:

   ```bash
   unzip -p /data/v2xset-checkpoints/cobevt_lidar.zip '*config*.yaml' \
     | head -80
   unzip -p /data/v2xset-checkpoints/cobevt_lidar.zip '*config*.yaml' \
     | grep -nE 'core_method|voxel_size|cav_lidar_range|root_dir|validate_dir|postprocess|target_args|score_threshold|order|max_cav'
   unzip -p /data/v2xset-checkpoints/cobevt_lidar.zip '*config*.yaml' \
     | grep -nE 'wild_setting|async|loc_err|xyz_std|ryp_std|seed'
   ```

   Confirm in particular `fusion.core_method`, `preprocess.args.voxel_size`,
   `preprocess.args.cav_lidar_range` and `model.core_method`, and note
   `postprocess.order`, `postprocess.target_args.score_threshold`, `train_params.max_cav`.
   `fusion.core_method` must be `IntermediateFusionDataset` or `EarlyFusionDataset` (the
   plugin refuses late fusion and the V2 classes with a clear error), and
   `postprocess.core_method` must not be `BevPostprocessor` (its boxes have no height).
   The second grep shows the `wild_setting` block, if any: record its keys and values in the
   PR and check that the run's `provenance.trained_with_noise` reports the same values (keys
   outside the allow-list are not recorded). They are never applied. If the first grep does
   not match the expected keys, the archive's config is not the one this seam was written
   for: stop and report rather than editing the code around it.

4. **OpenCOOD environment** — the plugin's seam follows OpenCOOD `main`; record the checkout
   commit and that these imports exist in the environment the worker will use:

   ```bash
   git -C /path/to/OpenCOOD rev-parse --short HEAD
   conda run -n opencood python -c 'import opencood; print(opencood.__file__)'
   conda run -n opencood python -c 'import opencood, spconv; print(opencood.__file__, spconv.__version__)'
   conda run -n opencood python -c \
     "import opencood, torch; from opencood.hypes_yaml import yaml_utils; \
      from opencood.tools import train_utils; import opencood.data_utils.datasets as d; \
      print(torch.__version__, d.COM_RANGE, hasattr(d, 'IntermediateFusionDataset'))"
   ```

   The second line is the interpreter and package path the Slurm job will use (both are
   recorded in `run.json` `provenance`); the third confirms `spconv` (the sparse
   convolution dependency the point-pillar/CoBEVT configs need) imports in the same
   environment; the fourth checks the seam's imports in one go.

5. **Manifest and interpreter** — from a checkout with the plugin installed (or with
   `--manifest`):

   ```bash
   coperceive model inspect opencood --manifest plugins/opencood/coperceive_opencood_model/model.yaml
   ```

   It must resolve the conda interpreter and print the manifest including `checkpoint: {option: checkpoint}`.

6. **First run on one scene** (inside the GPU allocation or as a one-scene Slurm job) and
   check that boxes exist, the world coordinates are plausible (e.g. in `export bev --run`
   or the viewer), and that `plugin.log` shows the config/weights files it discovered:

   ```bash
   coperceive model run opencood --scenes SCENES --out PREDICTIONS --run-id opencood-1 \
     --model cobevt-lidar-v2xset \
     --option checkpoint=/data/v2xset-checkpoints/cobevt_lidar.zip \
     --scene-ids SCENE_ID --slurm --submit
   ```

   If the archives' boxes are mirrored relative to the ground truth, the convention in
   `opencood_convert.py` is the thing to revisit, not the adapter. The first configure loads
   the weights strictly with the safe unpickler; if it stops naming
   `allow_partial_weights`/`trust_checkpoint_pickle`, record the exact error and decide with
   the checkpoint's owner whether to opt in (both are logged) rather than passing them by
   default. The `loaded:` line in `plugin.log` should say `config_loader=safe`; if the config
   is refused instead, record the tag or `yaml_parser` the error quotes (a genuine training
   config should not need the trusted loader). After the run, the work directory
   must hold no extracted checkpoint tree (`<out>/.work/<run-id>/` outside a Slurm job): the
   extraction is a temporary directory removed once the model is loaded, and `plugin.log`
   names the config and weights files it used.

7. **Evaluate and record AP**, then replace "to be measured" here with the run id and the
   metrics per evaluation config.

8. **Check the observed timings** (`provenance.timings` in `run.json`): after one timed run
   the manifest's *estimate* values are replaced by `provenance.timings` in the next
   `--slurm` estimate; if they differ a lot, update the manifest's comments and values.

## What was checked here

Verified from the upstream public source on 2026-11-06 (list and file links above):
`x_to_world`/`x1_to_x2`, the `boxes_to_corners_3d` template and `corner_to_center`,
the `model(batch['ego'])` → `dataset.post_process(...)` three-value call pattern,
`create_model`'s import rule, `load_yaml`'s `yaml_parser` application, `COM_RANGE = 70`, the dataset's CAV dict
shape, its ndarray input types (`lidar_np` float32 `(n, 4)`, float64 4x4 matrices) and the
three-value `post_process` returning ego-frame corners.

Checked by this repository's tests:

- `tests/test_opencood_convert.py`: the inverse reflection against hand-computed `M R M`
  matrices, the reviewer's hand case (ego yaw 30° at `(10, 20, 1.9)` + OpenCOOD-ego box at
  +y yaw 45° → world `(11.0, 18.267949..., 2.4)`, yaw −15°) and an explicit
  scene→ego→scene round trip with the inverse written out in the test, OpenCOOD's
  `x_to_world` elementary rotations, the per-CAV batch mapping round trip (hand-computed
  `x1_to_x2`, CAV selection), both box formats, a transcription of upstream's hwl reorder +
  l/w/h template (a `[h=1.5, w=2, l=4]` hwl box must come back as `size_lwh (4, 2, 1.5)`, not
  `(1.5, 2, 4)`), order-independent corner parsing, the positive corner-order volume, and
  the 7-vector path's radian-to-degree yaw conversion.
- `tests/test_opencood_checkpoint.py`: archive MD5, safe extraction (zip-slip refused),
  config/weights discovery, ambiguity and hint errors, a config that is not named
  `config.yaml` refused with the YAML list + `--option checkpoint_config` hint (and accepted
  when hinted), symlinked/empty/non-regular config and weights refused, the engine's
  defensive weights guards, and the declared-uncompressed-size cap (a patched-header archive
  is refused before anything is written).
- `tests/test_opencood_plugin.py`: the manifest and its licence wording, that the plugin
  imports neither coperceive nor OpenCOOD statically and holds no cluster path, the
  `model check` skip without a checkpoint, the engine's ndarray conversion of the injected
  frame (float32 `lidar_np`, float64 4×4 matrices — the fake `__getitem__` consumes them the
  way upstream does, so a list-shaped batch fails), the zero `score_threshold` case, the ego
  rule (RSU listed first still yields the first vehicle; `--option ego_agent` pins an agent
  listed later and its rows are attributed to it; an unknown pinned agent is an
  `unsupported` error), strict weights (mismatch is an error unless
  `allow_partial_weights=true`, which logs the skipped tensors), the opt-in pickle fallback
  (default refusal names `trust_checkpoint_pickle`; opted-in path loads; the torch < 1.13
  no-`weights_only` path needs the same opt-in), a missing work directory refused with a
  clear `configure_failed`, the full `model run` → `eval run` chain against
  `tests/fake_opencood` (a stand-in package whose corner writer transcribes upstream, no
  GPU), the emitted sbatch fragments, and a **whole-script golden** (normalised machine paths,
  committed under `tests/fixtures/opencood/`) covering the same script end to end.
- `tests/test_opencood_config.py`: an archive config with a `!!python/object/apply:` tag or an
  expression in `yaml_parser` runs nothing with default options (the fake OpenCOOD's
  `load_yaml` does what upstream's does, full loader + `eval`, so handing it the file would
  run the payload) and the error names `trust_checkpoint_pickle`; a genuine training
  config (`yaml.dump` after `load_point_pillar_params`, numpy 1.x and 2.x tag spellings) and a
  hand-written hypes file load by default with the values upstream's loader gives; numpy
  scalars/dtypes/arrays (big-endian, Fortran-order, empty, 0-d), tuples and aliases come back
  with upstream's types; an invented config with `OrderedDict`s (both tag forms) comes back
  as `OrderedDict`s in the file's order; every other `!!python/` tag and malformed numpy or
  `OrderedDict` payload is refused;
  `yaml_parser` is looked up, never evaluated; the trusted path uses upstream's loader and
  logs it; and the torch gate (2.5.1, 1.13, 2.6.0 pre-releases and unknown versions refused
  before `torch.load` unless trusted; 2.6.0, `+cu` builds and newer keep `weights_only=True`).
- `tests/test_opencood_zoo.py` and `tests/test_model_zoo.py`: every registered model's
  manifest entry (order, dataset, fusion, method, noise record, the same options and safety
  defaults as the first model, member hints only where an archive holds two models, the title
  and the noise record of the models trained with noise), the refusal of a post-processor
  whose boxes have no height, text that a model prints reaching `plugin.log` and never the
  protocol, the refusal of `model run` without `--model`, the worker serving exactly the manifest's keys
  (and a key added to a copy of the manifest, with no code change), the member hints picking
  one model's config and weights out of a synthetic two-model archive (and the errors
  without them), the same entry through `model run` against `tests/fake_opencood`, the
  `model=` value of the `loaded:` line for the hinted member (and that a config cannot forge
  that line), and both forms of `model list`. All archives in these tests are synthetic.
- `tests/test_opencood_features.py` and `tests/test_feature_capture.py`: feature capture;
  `tests/test_fusion_weights.py`: the fusion weights.
  The reduction on a tensor worked by hand, the grid's corner and edges worked by hand, the
  modules each known model class gives and the refusal of an unknown class (even one with
  the same attribute names), hooks registered on two modules and removed, a hook that cannot
  use an output leaving the forward pass alone, whole frames that the parent's reader
  accepts, the stop at the byte budget on a frame boundary, the worker's messages with and
  without the request (agents in sending order, a roadside unit nearer than a vehicle first),
  and the parent's side: storage, `run.json`, the budget, and every file name or link it
  refuses. They use a stand-in model with the hook interface and need no torch; three tests
  use torch itself and, like the plugin's other torch tests, run where it is installed (the
  CI `test` jobs).
- `tests/test_transmitted_features.py`: transmitted features. The record worked by hand at
  each bit width, its length and error bound, the transmission points of each known model
  class and the refusal of any other, that 32 bits change nothing, that the ego is never
  quantised, that a sender's next scale starts from its own features, the worker's messages
  with and without the option, and the parent's file, `run.json` entry, cache and refusals.
  Two tests use torch itself.
- `tests/test_opencood_faults.py`, `tests/test_fault_plugin_boundary.py` and
  `tests/test_fault_boundary_runs.py`: a fault spec across the plugin boundary. The
  manifest's `frame_inputs` and `ego` declarations; the ego the parent leaves untouched on
  a scene that lists the roadside unit first, that the manifest's rule and the worker's own
  choice name the same agent for every way of choosing the run's agents, and the worker's
  refusal of a different one; the delay of each CAV in whole 100 ms steps, by agent whatever
  the order of the batch, with none for the ego and none in a run without faults;
  `eval_noise` of a faulted run; the sign of a `+y` and a `+yaw` offset and the order of
  rotations through `carla_pose_from_schema` and `x1_to_x2`, with the worked examples
  above; and one faulted `model run` against `tests/fake_opencood`.
- **Not checked here** (the [unverified list](#what-is-unverified-until-the-cluster-run)):
  the real OpenCOOD run, the real archive, the real numeric boxes and AP.
