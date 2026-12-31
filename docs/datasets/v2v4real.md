# V2V4Real

V2V4Real is a real-world vehicle-to-vehicle recording: the catalog calls the agents "vehicle + vehicle", and the adapter types each discovered directory as `vehicle`. Coperceive reads an extracted OpenCOOD-style tree, writes schema 1 scenes, and can score predictions. It does not download the recordings.

## Licence, citation and download

**Licence.** Data licence: not stated by the authors in the linked README. Repository software licensing is not an explicit data grant. The repository LICENSE is an Academic Software License.

**Citation.** Use the canonical source and single BibTeX block in [Citation](#citation) below.

**Download.** [UCLA Box](https://ucla.app.box.com/v/UCLA-MobilityLab-V2V4REAL), linked from the [authors' dataset page](https://mobility-lab.seas.ucla.edu/v2v4real/).

## Overview

| | |
| --- | --- |
| Paper | [arXiv:2303.07601](https://arxiv.org/abs/2303.07601) (catalog `paper_url`) |
| Official code | [ucla-mobility/V2V4Real](https://github.com/ucla-mobility/V2V4Real) (same repository) |
| Splits | `train`, `test` (`v2v4real.yaml` `params.split.allowed`) |
| Adapter | `v2v4real` |

The catalog status is `local-import`.

## What Coperceive reads

| | |
| --- | --- |
| Agents | `{split}/{scene}/{agent}/`, type `vehicle` |
| LiDAR | `{frame:06d}.pcd`, fields `x y z` and the intensity, which is the red channel of `rgb` scaled to 0 to 1, as the official loader reads it. A missing cloud is skipped; a cloud without `rgb` is refused. Which quantity the intensity is, and its scale, are **unverified** ([V4R-3](../geometry/conventions.md#v4r-3)) |
| Cameras | No `images` stream. `camera*` records are optional. The manifest comment says the extracted release is LiDAR-only |
| Boxes and classes | `vehicles` stored with `frame: world`. Category is filled as `vehicle` |
| Maps | Not in the manifest. `world_frame` is `v2v4real-world`, marked unverified in the manifest |
| Timestamps | `time_us = stem × 100000`. The scale note cites the paper's 10 Hz sampling |

## Expected folder layout

From `coperceive/adapters/builtin/v2v4real.yaml`:

```text
/data/v2v4real/
  {split}/{scene}/{agent}/
    {frame:06d}.yaml
    {frame:06d}.pcd
```

`{split}` is `train` or `test`. The manifest header says scenario names start with `testoutput_CAV_data_` and the two vehicle directories are `0` and `1`.

## Open it in Coperceive

**Open Folder**, or the cluster browser.

```bash
coperceive adapters check v2v4real --raw-root /data/v2v4real --param split=test
coperceive adapters ingest v2v4real --raw-root /data/v2v4real --param split=test --out /data/v2v4real-scenes
coperceive validate /data/v2v4real-scenes
coperceive eval run RUN_ID --root /data/v2v4real-scenes
```

`coperceive dataset prepare --help` also lists `v2v4real` as an `--adapter` choice. Its `--split` text names OPV2V and V2XSet; this adapter's allowed values are still `train` and `test`.

## Known issues and conventions

- World-frame handedness: **unverified**. The adapter mirrors on a CARLA assumption. See [V4R-1](../geometry/conventions.md#v4r-1).
- LiDAR +y: **unverified**. See [V4R-2](../geometry/conventions.md#v4r-2).
- Intensity: stored as `0.0` until v0.2.0, read from the red channel since. Its values are low on average, much lower than those of OPV2V and V2XSet, so a model trained on those datasets reads another range of intensity here. Which quantity it is, and its scale, are **unverified**. See [V4R-3](../geometry/conventions.md#v4r-3) and what to do with [scenes prepared before v0.2.0](opv2v.md#scenes-prepared-before-v020).
- `lidar_pose` is a 4×4 LiDAR-to-world matrix. Every record of the real test split stores it as a numpy-tagged 4×4 array, with `true_ego_pos` an alias of it (checked 2026-12-02; prepare job 869055 failed on it before v0.1.2). Since v0.1.2 the adapter reads that matrix, as nested lists or in numpy YAML tags, and refuses one that is not rigid (last row `0 0 0 1`, rotation orthonormal with determinant +1, within 1e-4), naming the file. A flat six-value `[x, y, z, roll, yaw, pitch]` is refused: no released file or excerpt shows one. The train split's form is **unverified**. See [V4R-4](../geometry/conventions.md#v4r-4) and [V4R-5](../geometry/conventions.md#v4r-5).
- Box pitch and roll would be stored with the wrong sign if they were non-zero. See [V4R-6](../geometry/conventions.md#v4r-6).
- Boxes are annotated in the vehicle LiDAR frame. v0.1.1 stored them as world boxes; v0.1.2 reads them in the LiDAR frame. See [V4R-7](../geometry/conventions.md#v4r-7) (checked on real data (6 frames, 4 recordings)).
- Camera data is not in the release the conventions page cites. Extrinsics are **unverified**. See [V4R-9](../geometry/conventions.md#v4r-9).
- One stem per 0.1 s is not a source statement of the stem step. See [V4R-11](../geometry/conventions.md#v4r-11).

## Citation

Source: <https://arxiv.org/bibtex/2303.07601>

```bibtex
@misc{xu2023v2v4realrealworldlargescaledataset,
      title={V2V4Real: A Real-world Large-scale Dataset for Vehicle-to-Vehicle Cooperative Perception},
      author={Runsheng Xu and Xin Xia and Jinlong Li and Hanzhao Li and Shuo Zhang and Zhengzhong Tu and Zonglin Meng and Hao Xiang and Xiaoyu Dong and Rui Song and Hongkai Yu and Bolei Zhou and Jiaqi Ma},
      year={2023},
      eprint={2303.07601},
      archivePrefix={arXiv},
      primaryClass={cs.CV},
      url={https://arxiv.org/abs/2303.07601},
}
```

## More detail

- [V2V4Real — details](v2v4real-details.md)
