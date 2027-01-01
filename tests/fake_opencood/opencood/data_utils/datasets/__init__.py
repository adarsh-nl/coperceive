# pyright: basic
# This package doubles for an untyped third-party dependency in tests (the real OpenCOOD
# has no annotations either); strict-mode Unknown-type diagnostics do not apply here.
# SPDX-License-Identifier: Apache-2.0
"""``opencood.data_utils.datasets`` stand-in with the dataset protocol the engine drives.

The engine instantiates the class named by the checkpoint config's ``fusion.core_method`` and
overrides only ``retrieve_base_data``. This fake keeps the same shape *and the same input
types* as upstream: ``__getitem__`` consumes ``lidar_np`` with ``.shape`` and
``np.random.permutation`` and the 4×4 matrices as ndarrays (a list-shaped batch fails exactly
where upstream would), and ``post_process`` returns one fixed ego-frame prediction as the
eight corners of a box (``opencood/box_corners.py``, this repository's own geometry).

The box is the chain test's contract: centre ``(8.0, 2.0, -1.5)``, length 4.0, width 2.0,
height 1.5, yaw 90 degrees, whatever size order the config names. Reflected through the
worker's conversion and the cooperative scene's identity-rotation ego pose at 100_000 us
(translation (10, 0, 0)), that becomes the schema-1 world box the chain test asserts: centre
``(18.0, -2.0, -1.5)``, size ``(4.0, 2.0, 1.5)``, yaw -90 degrees.
"""

from __future__ import annotations

import numpy as np

from ...box_corners import box_corners

COM_RANGE = 70

CENTER = (8.0, 2.0, -1.5)
SIZE_LWH = (4.0, 2.0, 1.5)
HEADING_DEG = 90.0
SCORE = 0.9
BOX_ORDER = "hwl"


def _corners(order):
    """The prediction as eight corners. The box is the same for both values of ``order``, which
    names only the order of the three sizes in a 7-vector; any other value is refused."""
    if order not in ("lwh", "hwl"):
        raise ValueError(f"postprocess order must be lwh or hwl, got {order!r}")
    return box_corners(CENTER, SIZE_LWH, HEADING_DEG)


class IntermediateFusionDataset:
    """Stand-in for OpenCOOD's intermediate-fusion dataset (same methods, shapes and types)."""

    def __init__(self, params, visualize, train=True):  # noqa: ANN001
        self.params = params
        self.visualize = visualize
        self.train = train
        train_params = params.get("train_params") if isinstance(params, dict) else None
        self.max_cav = int((train_params or {}).get("max_cav", 7))
        # A test whose run applies a delay fault states, in its checkpoint config, the
        # time_delay every non-ego CAV must then arrive with. Without the key it is 0.
        expected = params.get("fake_non_ego_time_delay", 0.0) if isinstance(params, dict) else 0.0
        self.non_ego_time_delay = float(expected)

    def __getitem__(self, idx):  # noqa: ANN001, ANN201
        base_data = self.retrieve_base_data(idx)
        processed = {}
        for cav_id, cav in base_data.items():
            # The first things the real dataset does per CAV: shuffle_points(lidar_np)
            # indexes by lidar_np.shape[0], and the reform_param matrices are ndarrays used in
            # project_points_by_matrix_torch/project_box3d. A list raises here, upstream too.
            lidar_np = cav["lidar_np"]
            shuffled = lidar_np[np.random.permutation(lidar_np.shape[0])]
            matrix = cav["params"]["transformation_matrix"]
            matrix.astype(np.float64)  # np.ndarray has astype; a Python list does not
            homogeneous = np.vstack(
                [shuffled[:, :3].T, np.ones((1, shuffled.shape[0]), dtype=np.float64)]
            )
            projected = matrix @ homogeneous
            correction = cav["params"]["spatial_correction_matrix"]
            _ = correction @ np.eye(4)  # ndarray @ ndarray; a Python list has no matmul
            # The plugin evaluates noise-free whatever the config's wild_setting says
            # (docs/models/opencood.md): fail loudly if a delay the test did not state, a
            # delay of the ego or a pose correction ever arrives.
            delay = 0.0 if cav.get("ego") else self.non_ego_time_delay
            if cav.get("time_delay", 0.0) != delay:
                raise AssertionError(
                    f"CAV {cav_id} sent with time_delay {cav['time_delay']}, expected {delay}"
                )
            if not np.array_equal(correction, np.eye(4)):
                raise AssertionError(f"CAV {cav_id} sent with a non-identity spatial correction")
            processed[cav_id] = {
                "projected_lidar": projected,
                "lidar_pose": cav["params"]["lidar_pose"],
            }
        return {"ego": {"base_data": base_data, "processed": processed, "cav_num": len(base_data)}}

    def retrieve_base_data(self, idx, cur_ego_pose_flag=True):  # noqa: ANN001, ANN201
        raise NotImplementedError("the engine injects the frame")

    def collate_batch_test(self, batch):  # noqa: ANN001, ANN201
        item = batch[0]["ego"]
        return {
            "ego": {
                "base_data": item["base_data"],
                "processed": item["processed"],
                "cav_num": item["cav_num"],
                "anchor_box": None,
                "transformation_matrix": np.eye(4, dtype=np.float64),
            }
        }

    def post_process(self, data_dict, output_dict):  # noqa: ANN001, ANN201
        order = BOX_ORDER
        postprocess = self.params.get("postprocess") if isinstance(self.params, dict) else None
        if isinstance(postprocess, dict) and "order" in postprocess:
            order = str(postprocess["order"])
        return ([_corners(order)], [SCORE], None)


class EarlyFusionDataset(IntermediateFusionDataset):
    """The early-fusion dataset has the same surface for this seam."""
