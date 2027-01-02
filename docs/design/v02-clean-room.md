# Box corners without OpenCOOD's code

Release blocker R6 of v0.2.0. OpenCOOD's licence does not allow its code to be redistributed.
Three files of this repository held box geometry that their own comments called "transcribed
from upstream". It is replaced by geometry written from the description below.

## Where the old code came from

Commit `5cb9fd9c` (2026-11-06) added the corner table and the function that used it, in the
stand-in package the tests use in place of OpenCOOD, in `tests/test_opencood_convert.py` and in
the plugin. The comments of that commit name OpenCOOD's `boxes_to_corners_3d` as the source. The
stand-in itself is from commit `b078f098` of the same night. The history still holds both.

## The description the new code was written from

The function is `box_corners(center, size_lwh, yaw_deg)` in
`tests/fake_opencood/opencood/box_corners.py`.

It returns the eight corners of a box that stands upright, as a list of eight `[x, y, z]` lists of Python floats.

- `center` is `(x, y, z)`. `size_lwh` is `(length, width, height)`. `yaw_deg` turns the box about the upward z axis, in degrees, counter-clockwise seen from above.
- Before turning, the length lies along x (forward), the width along y (left) and the height along z (up). Every corner lies half a length, half a width and half a height from the centre.
- Order of the corners: first the four with the lower z, then the four with the upper z. Each four start at the front right corner of the box (half a length forward, half a width to the right, before turning) and go counter-clockwise seen from above.
- Python standard library only, and it must run on Python 3.7.
- File header: the line `# SPDX-License-Identifier: Apache-2.0`, then a docstring that says that this is Coperceive's own geometry, written from this description.

The order of the corners is a fact about the interface: the plugin has to read the boxes of an
OpenCOOD that the user installed.

## Who read what

- The assistant in charge, a language model, removed the old code. It had seen that code, and it
  wrote the description above.
- A second assistant, started without that conversation, wrote `box_corners.py` and its tests. It
  was given the description and was told to open nothing else about OpenCOOD. It reported the
  files it opened: the description, the stand-in's `__init__.py` (a header and a docstring) and
  `pyproject.toml`.
- Nobody opened OpenCOOD's source for this change. A language model may have seen public code in
  its training, and no record can rule that out. What can be checked is the result: the new
  function adds and subtracts two ground directions of the turned box, and has no corner table,
  no rotation matrix and no reordering of a 7-vector.

## Every other place in the repository

Searched: all tracked text files of the release branch, for copied, transcribed, ported, adapted,
taken, borrowed, derived, verbatim and "upstream", in any case. Most of the 937 lines use such a
word for something else ("the port of the server", "imported from the code folder"). The lines
about code, text or facts that came from somewhere else are these.

| Place | What it says | Judgement |
| --- | --- | --- |
| `tests/fake_opencood/opencood/data_utils/datasets/__init__.py` | corner table and function "transcribed from upstream" | **Replaced.** |
| `tests/test_opencood_convert.py`, `_upstream_hwl_corners` | "a transcription of upstream" | **Removed.** The tests use the new function. |
| `plugins/opencood/.../opencood_convert.py`, `opencood_corners` | the same table, in the shipped plugin | **Removed.** Only one test called it. |
| `docs/models/opencood.md`, box formats | the corner table and two expressions quoted | **Reworded** as a description. |
| `plugins/opencood/.../opencood_config.py` and the stand-in's `yaml_utils.py` | the pattern that makes `1e-3` a number, "verbatim in meaning" | **Replaced** by one short pattern beside PyYAML's own. See below. |
| `opencood_convert.py`, `carla_x_to_world` and `x1_to_x2` | "the same matrix as `x_to_world`", "no OpenCOOD code is copied" | Kept. Written out from the order of three rotations; a rotation convention is a fact. |
| `tests/fake_opencood/.../yaml_utils.py`, `load_point_pillar_params` | "written here, not copied" | Kept. It divides the range by the voxel size, and its names are keys of the config file. |
| `tests/fake_opencood/opencood/tools/train_utils.py`, `to_device` | "as upstream" | Kept. A six-line walk through lists and dicts with the name the plugin calls. |
| `docs/models/opencood.md`, other entries | names, types and call order of OpenCOOD's functions | Kept. Facts about an interface, each with its link. |
| `docs/notes/opencood-ap-behaviour.md` | OpenCOOD's ranking for AP, "in prose only, with no code copied" | Kept. It is prose, and the evaluator was written from it by someone else. |
| `tests/geomworld/opencood_format.py`, `export_griffin.py`, `export_dair_v2x_c.py` | that nothing was copied, or that a fact comes from a toolkit | Kept. File formats and conventions. |
| `coperceive/adapters/builtin/*.yaml` | conventions "taken from" documentation, for V2X-Real from the authors' loader | Kept. Conventions written as settings; no code. |
| `plugins/opencood/.../opencood_faults.py` | "nothing is copied from it" | Kept. |
| `tests/plot_reference_base.py` | `coperceive/plot.py` as it was, verbatim | Kept. Our own code. |
| `site/src/backdrop/*.ts`, `site/src/landing/*.ts`, `docs/media/README.md` | ported from the viewer or from the project's design files | Kept. Our own work. |
| `docs/media/README.md`, map geometry | derived from a CARLA town map | Kept. The page names the source and its licence. |
| `CODE_OF_CONDUCT.md` | adapted from the Contributor Covenant | Kept. Attributed, as its licence asks. |

## The number pattern

The old and the new pattern were compared on all 1,111,110 strings of one to six characters made
of `+ - . _ : 0 1 5 e E`. They differ in 437, all of which start with `._`, such as `._5`. The old
pattern called those numbers. PyYAML does not, and neither does the reader now. No other string
changes its type.
