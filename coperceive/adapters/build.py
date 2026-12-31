# SPDX-License-Identifier: Apache-2.0
"""Build schema 1 scenes from a manifest: ``ManifestAdapter``.

The builder reads files through the generic readers, applies the manifest's
units, rotation encodings and axis remaps, and returns a :class:`Scene`. It
writes nothing. The ingest driver (``coperceive.adapters.ingest``) does the
parallel run, ``.partial/`` and ``COMPLETE.json``.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import numpy as np

from coperceive.adapters.naming import display_names
from coperceive.adapters.paths import PathError, Template, confine
from coperceive.adapters.prefetch import prefetching
from coperceive.adapters.readers import registry as readers
from coperceive.adapters.readers.calib import pinhole_from_matrix
from coperceive.adapters.readers.lidar import LidarError, read_bin_f32, read_pcd, read_ply
from coperceive.adapters.readers.records import (
    FieldError,
    get_field,
    read_csv_rows,
    read_json_record,
    read_json_table,
    read_text_rows,
    read_yaml_record,
)
from coperceive.adapters.rotation import (
    AxisRemap,
    Reflection,
    RotationError,
    euler_to_se3,
    matrix_to_se3,
    quaternion_to_se3,
    remap_transform,
    rigid_matrix_to_se3,
)
from coperceive.adapters.spec import (
    BoxesSpec,
    EulerSpec,
    LidarSpec,
    Manifest,
    MatrixSpec,
    PlatformValue,
    PosesSpec,
    RotationSpec,
)
from coperceive.diagnostics import shared_objects
from coperceive.errors import CoperceiveError
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    Annotation,
    BoxFrame,
    Clock,
    ImageRef,
    Modality,
    PointCloud,
    Scene,
    Sensor,
    StampedPose,
)
from coperceive.se3 import SE3

Sample = int | str
_LENGTH = {"m": 1.0, "cm": 0.01, "mm": 0.001}
_UNIT_US = {"s": 1_000_000.0, "ms": 1_000.0, "us": 1.0, "ns": 0.001}


def euler_spec_to_se3(
    euler: EulerSpec, angles: tuple[float, float, float], *, degrees: bool
) -> SE3:
    """The rotation of an ``euler`` block for its three field values (about x, y, z).

    Each value is multiplied by its ``signs`` entry first. With all signs 1 the values are
    passed on untouched, so a manifest without ``signs`` gives the same bytes as before.
    """
    sx, sy, sz = euler.signs
    if (sx, sy, sz) != (1, 1, 1):
        angles = (angles[0] * sx, angles[1] * sy, angles[2] * sz)
    return euler_to_se3(angles, order=euler.order, intrinsic=euler.intrinsic, degrees=degrees)


def oriented(transform: SE3, direction: str) -> SE3:
    """``parent_from_child`` of a transform read in a manifest ``direction``."""
    return transform.inverse() if direction == "parent_to_child" else transform


class BuildError(CoperceiveError):
    """A source file is missing, malformed, or does not match the manifest."""


@dataclass(frozen=True)
class SceneRef:
    """One scene the adapter can load. ``samples`` are frames or string keys."""

    scene_id: str
    samples: tuple[Sample, ...]
    platform: tuple[tuple[str, str], ...]
    params: tuple[tuple[str, str], ...]

    @property
    def frames(self) -> tuple[int, ...]:
        return tuple(s for s in self.samples if isinstance(s, int))


@dataclass(frozen=True)
class LabelFile:
    """One raw file that holds boxes of a scene, as the adapter reads it.

    ``path`` is relative to the raw root, with ``/``. ``times`` are the samples whose boxes
    the file holds; ``boxes`` are in the file's order, which is the prepared scene's order.
    """

    agent_id: str
    path: str
    times: tuple[int, ...]
    boxes: tuple[Annotation, ...]


@dataclass(frozen=True)
class CheckReport:
    scenes: int
    errors: tuple[str, ...]
    counts: Mapping[str, tuple[tuple[str, int], ...]]
    variant_counts: tuple[tuple[int, int], ...] = ()
    warnings: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class _AgentCtx:
    agent_id: str
    agent_type: object
    values: dict[str, object]  # template values: scene, agent, agent_root, params


class ManifestAdapter:
    """The :class:`Adapter` protocol, driven by a manifest."""

    def __init__(self, spec: Manifest) -> None:
        self.spec = spec
        self.name = spec.adapter
        self._body = AxisRemap.parse(spec.conventions.body_axes)
        self._camera = AxisRemap.parse_camera(spec.conventions.camera_axes)
        self._length = _LENGTH[spec.conventions.length_unit]
        self._degrees = spec.conventions.angle_unit == "deg"
        # ADR 0012: a left-handed source is reflected once, before the axis remaps.
        self._reflect: Reflection | None = None
        if spec.conventions.source_handedness == "left":
            self._reflect = Reflection.parse(spec.conventions.reflect_axis or "y")
        # scenes() lists each agent's samples; summarise() reuses that listing once.
        self._listed: dict[tuple[str, str], list[tuple[_AgentCtx, tuple[Sample, ...]]]] = {}
        # While one agent is built: each record file parsed once (poses, sensors
        # and boxes all read the same per-frame record in OPV2V/V2XSet).
        self._records: dict[Path, dict[str, object]] | None = None
        # While labels() reads an export: its files are used instead of the raw ones.
        self._overlay: Path | None = None

    # -- discovery ---------------------------------------------------------------

    def scenes(
        self,
        raw_root: Path,
        params: Mapping[str, str],
        *,
        errors: list[str] | None = None,
    ) -> tuple[SceneRef, ...]:
        """Every scene. With ``errors``, a scene that cannot be listed is skipped
        and its one-line reason appended there instead of failing the whole call."""
        checked = self._params(params)
        values: dict[str, object] = dict(checked)
        index = self.spec.scenes.index
        refs: list[SceneRef] = []
        self._listed.clear()
        if index is not None:
            file = self._path(raw_root, index.file, values)
            rows = _read_table_file(file, index.file.text)
            for other in index.must_equal:
                other_path = self._path(raw_root, Template(other, frozenset(checked)), values)
                other_rows = _read_table_file(other_path, other)
                if other_rows != rows:
                    raise BuildError(
                        f"scenes.index.must_equal: {other} differs from {index.file.text}"
                    )
            for row in rows:
                scene_id = _scene_id(_field(row, index.scene_id, index.file.text))
                raw_samples = _field(row, index.samples, index.file.text)
                samples = _samples(raw_samples, index.sample_kind, scene_id)
                platform = self._platform(index.platform, row, checked, scene_id)
                refs.append(SceneRef(scene_id, samples, platform, tuple(sorted(checked.items()))))
            return tuple(refs)
        glob = self.spec.scenes.glob
        assert glob is not None
        for found in glob.path.discover(raw_root, values, "scene"):
            scene_id = _scene_id(found["scene"])
            try:
                per_agent = self._agent_samples(raw_root, scene_id, checked)
                keys = {sample for _, own in per_agent for sample in own}
                samples = tuple(sorted(keys, key=lambda s: (isinstance(s, str), s)))
                if not samples:
                    raise BuildError(
                        f"{scene_id}: no samples found with streams.{glob.sample_source}"
                    )
                platform = self._platform(glob.platform, {}, checked, scene_id)
            except (CoperceiveError, ValueError, OSError) as exc:
                if errors is None:
                    raise
                errors.append(_one_line(scene_id, exc))
                continue
            self._listed[(str(raw_root), scene_id)] = per_agent
            refs.append(SceneRef(scene_id, samples, platform, tuple(sorted(checked.items()))))
        return tuple(refs)

    def _agent_samples(
        self, raw_root: Path, scene_id: str, params: Mapping[str, str]
    ) -> list[tuple[_AgentCtx, tuple[Sample, ...]]]:
        """Each agent and the samples its sample-source files exist for (listings only)."""
        glob = self.spec.scenes.glob
        assert glob is not None
        stream = getattr(self.spec.streams, glob.sample_source)
        template: Template = stream.path
        free = "frame" if "frame" in template.placeholders else "sample"
        out: list[tuple[_AgentCtx, tuple[Sample, ...]]] = []
        for ctx in self._agents(raw_root, scene_id, params):
            keys: set[Sample] = set()
            for hit in template.discover(raw_root, ctx.values, free):
                value = hit[free]
                keys.add(value if isinstance(value, int) else str(value))
            out.append((ctx, tuple(sorted(keys, key=lambda s: (isinstance(s, str), s)))))
        return out

    def summarise(self, raw_root: Path, ref: SceneRef) -> dict[str, int]:
        """Agent, sensor, camera-sample and lidar-sample counts for one scene, cheaply.

        Agents and their samples come from directory listings; the sensors from
        each agent's first calibration record (one file per agent); lidar samples
        from the listing of the point-cloud folders. No pose, box or point data
        is read, unlike :meth:`check`.
        """
        params = dict(ref.params)
        listed = self._listed.pop((str(raw_root), ref.scene_id), None)
        if listed is not None:
            per_agent = listed
        elif self.spec.scenes.glob is not None:
            per_agent = self._agent_samples(raw_root, ref.scene_id, params)
        else:
            per_agent = [(ctx, ref.samples) for ctx in self._agents(raw_root, ref.scene_id, params)]
        tally: dict[str, int] = {"agents": len(per_agent)}
        listings: dict[str, frozenset[str]] = {}
        for ctx, samples in per_agent:
            if not samples:
                continue
            sensors = self._sensors(raw_root, ctx, samples, tally)
            if self.spec.streams.images is not None:
                cameras = sum(1 for s in sensors if s.modality is Modality.CAMERA)
                tally["images"] = tally.get("images", 0) + cameras * len(samples)
            lidar = self.spec.streams.lidar
            if lidar is None or (lidar.agents is not None and ctx.agent_id not in lidar.agents):
                continue
            if not any(s.sensor_id == lidar.sensor for s in sensors):
                continue
            for sample in samples:
                relative = lidar.path.expand(_with_sample(ctx.values, sample))
                folder, _, name = relative.rpartition("/")
                if folder not in listings:
                    try:
                        listings[folder] = frozenset(os.listdir(confine(raw_root, folder or ".")))
                    except OSError:
                        listings[folder] = frozenset()
                if name in listings[folder]:
                    _count(tally, "lidar")
        return tally

    def load(self, raw_root: Path, ref: SceneRef) -> Scene:
        return self._build(raw_root, ref, ref.samples)

    def check(
        self,
        raw_root: Path,
        params: Mapping[str, str],
        *,
        scene_ids: Sequence[str] | None = None,
    ) -> CheckReport:
        refs = self.scenes(raw_root, params)
        if scene_ids is not None:
            wanted = set(scene_ids)
            refs = tuple(ref for ref in refs if ref.scene_id in wanted)
        errors: list[str] = []
        counts: dict[str, tuple[tuple[str, int], ...]] = {}
        variants: dict[int, int] = {}
        for ref in refs:
            subset = ref.samples if len(ref.samples) <= 2 else (ref.samples[0], ref.samples[-1])
            tally: dict[str, int] = {}
            try:
                scene = self._build(raw_root, ref, subset, tally=tally, variants=variants)
                tally["agents"] = len(scene.agents)
            except (BuildError, ValueError) as exc:
                errors.append(f"{ref.scene_id}: {exc}")
            counts[ref.scene_id] = tuple(sorted(tally.items()))
        return CheckReport(len(refs), tuple(errors), counts, tuple(sorted(variants.items())))

    def variant_counts(self, raw_root: Path, ref: SceneRef) -> tuple[tuple[int, int], ...]:
        """Label-line widths per count, for ``report.variant_counts``. Reads only labels."""
        boxes = self.spec.streams.boxes
        if self.spec.report.variant_counts is None or boxes is None:
            return ()
        counts: dict[int, int] = {}
        for ctx in self._agents(raw_root, ref.scene_id, dict(ref.params)):
            for sample in ref.samples:
                values = _with_sample(ctx.values, sample)
                path = self._path(raw_root, boxes.path, values)
                if not path.is_file():
                    if boxes.missing == "skip":
                        continue
                    raise BuildError(
                        f"{ctx.agent_id}: missing label file {boxes.path.expand(values)}"
                    )
                for parts in read_text_rows(path):
                    counts[len(parts)] = counts.get(len(parts), 0) + 1
        return tuple(sorted(counts.items()))

    def labels(
        self,
        raw_root: Path,
        scene_id: str,
        params: Mapping[str, str],
        *,
        overlay: Path | None = None,
    ) -> tuple[LabelFile, ...]:
        """Every label file of one scene, in the order :meth:`load` reads the boxes.

        No image, point or calibration file is read. A file that also exists under
        ``overlay``, by the same relative name, is read from there instead: that is how an
        export of the labels is read as if it had been copied over the raw dataset.
        """
        checked = self._params(params)
        spec = self.spec.streams.boxes
        if spec is None or spec.reader == "json_table":
            raise BuildError(f"adapter {self.name!r} has no label file per sample")
        glob = self.spec.scenes.glob
        if glob is None:
            known = {ref.scene_id: ref.samples for ref in self.scenes(raw_root, params)}
        else:
            found = glob.path.discover(raw_root, dict(checked), "scene")
            known = {str(hit["scene"]): () for hit in found}
        if scene_id not in known:
            raise BuildError(f"the raw dataset has no scene {scene_id!r}")
        out: list[LabelFile] = []
        self._overlay = overlay
        try:
            if glob is None:
                agents = self._agents(raw_root, scene_id, checked)
                per_agent = [(ctx, known[scene_id]) for ctx in agents]
            else:
                per_agent = self._agent_samples(raw_root, scene_id, checked)
            for ctx, samples in per_agent:
                self._records = {}
                times = self._poses(raw_root, ctx, samples, None)[1]
                for sample in samples:
                    values = _with_sample(ctx.values, sample)
                    file = self._path(raw_root, spec.path, values)
                    if sample not in times or (spec.missing == "skip" and not file.is_file()):
                        continue
                    boxes = self._boxes(raw_root, ctx, (sample,), (), times, None, None)
                    name = spec.path.expand(values)
                    out.append(LabelFile(ctx.agent_id, name, (times[sample],), tuple(boxes)))
        finally:
            self._records = None
            self._overlay = None
        return tuple(out)

    # -- building ----------------------------------------------------------------

    def _build(
        self,
        raw_root: Path,
        ref: SceneRef,
        samples: Sequence[Sample],
        *,
        tally: dict[str, int] | None = None,
        variants: dict[int, int] | None = None,
    ) -> Scene:
        params = dict(ref.params)
        agents_ctx = self._agents(raw_root, ref.scene_id, params)
        agents: list[Agent] = []
        sensors: list[Sensor] = []
        annotations: list[Annotation] = []
        images: list[ImageRef] = []
        clouds: list[PointCloud] = []
        for ctx in agents_ctx:
            # The agent's records and sweeps are read ahead, several at a time
            # (coperceive/adapters/prefetch.py): on a shared filesystem the wait
            # per cold file, not the parsing, is most of the time.
            self._records = {}
            try:
                with prefetching(raw_root, self._raw_plan(raw_root, ctx, samples)):
                    poses, times = self._poses(raw_root, ctx, samples, tally)
                    agents.append(
                        Agent(
                            agent_id=ctx.agent_id,
                            agent_type=ctx.agent_type,  # type: ignore[arg-type]
                            poses=tuple(poses),
                            platform=ref.platform,
                        )
                    )
                    agent_sensors = self._sensors(raw_root, ctx, samples, tally)
                    sensors.extend(agent_sensors)
                    if self.spec.streams.boxes is not None:
                        annotations.extend(
                            self._boxes(
                                raw_root, ctx, samples, agent_sensors, times, tally, variants
                            )
                        )
                    if self.spec.streams.images is not None:
                        images.extend(
                            self._images(raw_root, ctx, samples, agent_sensors, times, tally)
                        )
                    if self.spec.streams.lidar is not None:
                        clouds.extend(
                            self._lidar(raw_root, ctx, samples, agent_sensors, times, tally)
                        )
            finally:
                self._records = None
        try:
            return Scene(
                schema_version=SCHEMA_VERSION,
                scene_id=ref.scene_id,
                world_frame=self.spec.world_frame,
                clock=Clock(unit="us", scale_note=self.spec.clock.scale_note),
                agents=display_names(agents),
                sensors=tuple(sensors),
                annotations=tuple(annotations),
                objects=shared_objects(annotations),
                point_clouds=tuple(clouds),
                images=tuple(images),
            )
        except ValueError as exc:
            raise BuildError(f"{ref.scene_id}: {exc}") from None

    def _agents(self, raw_root: Path, scene_id: str, params: Mapping[str, str]) -> list[_AgentCtx]:
        base: dict[str, object] = {**params, "scene": scene_id}
        out: list[_AgentCtx] = []
        spec = self.spec.agents
        if spec.discover is None:
            for agent in spec.fixed:
                root = Template(agent.root, frozenset(params)).expand(base).rstrip("/")
                values = {**base, "agent": agent.id, "agent_root": root}
                out.append(_AgentCtx(agent.id, agent.type, values))
            return out
        for hit in spec.discover.glob.discover(raw_root, base, "agent"):
            agent_id = str(hit["agent"])
            if agent_id in spec.discover.exclude:
                continue
            root = spec.discover.glob.expand({**base, "agent": agent_id}).rstrip("/")
            values = {**base, "agent": agent_id, "agent_root": root}
            agent_type = spec.discover.types.get(agent_id, spec.discover.type)
            out.append(_AgentCtx(agent_id, agent_type, values))
        if not out:
            raise BuildError(f"{scene_id}: no agents matched {spec.discover.glob.text}")
        return out

    def _poses(
        self,
        raw_root: Path,
        ctx: _AgentCtx,
        samples: Sequence[Sample],
        tally: dict[str, int] | None,
    ) -> tuple[list[StampedPose], dict[Sample, int]]:
        """Poses in sample order, plus each sample's ``time_us`` for the other streams."""
        spec = self.spec.streams.poses
        out: list[StampedPose] = []
        times: dict[Sample, int] = {}
        table = self._table(raw_root, spec.reader, spec.path, ctx.values, spec.sample_field)
        for sample in samples:
            values = _with_sample(ctx.values, sample)
            if table is not None:
                record = table.get(_key(sample))
                if record is None:
                    if spec.missing == "skip":
                        continue
                    raise BuildError(f"{ctx.agent_id}: no pose row for sample {sample}")
                record = self._join(raw_root, record, spec, values)
                where = f"{spec.path.text} sample {sample}"
            else:
                path = self._path(raw_root, spec.path, values)
                if not path.is_file():
                    if spec.missing == "skip":
                        continue
                    raise BuildError(
                        f"{ctx.agent_id}: missing pose file {spec.path.expand(values)}"
                    )
                record = self._record(spec.reader, path)
                where = spec.path.expand(values)
            for key, expect in spec.check.items():
                got = _field(record, key, where)
                want: object = sample if expect == "frame" or expect == "sample" else expect
                if str(got) != str(want) and got != want:
                    raise BuildError(f"{where}: {key} is {got!r}, expected {want!r}")
            if spec.matrix is not None:
                pose = self._pose_matrix(spec.matrix, record, where)
            else:
                assert spec.translation is not None and spec.rotation is not None
                translation = tuple(
                    _num(_field(record, f, where), f, where) * self._length
                    for f in spec.translation
                )
                rotation = self._rotation(spec.rotation, record, where, allow_missing=False)
                pose = rotation.translation(translation[0], translation[1], translation[2])
            # The same orientation, reflection and body remap for either form.
            pose = oriented(pose, spec.direction)
            if self._reflect is not None:
                pose = self._reflect.se3(pose)
            pose = self._body.world_from_body(pose)
            time_us = self._time_us(sample, record, where)
            times[sample] = time_us
            out.append(StampedPose(time_us=time_us, world_from_body=pose))
            _count(tally, "poses")
        return out, times

    def _pose_matrix(self, spec: MatrixSpec, record: Mapping[str, object], where: str) -> SE3:
        """A rigid 4×4 pose (``streams.poses.matrix``), checked; translation in metres."""
        raw = _field(record, spec.field, where)
        try:
            pose = rigid_matrix_to_se3(raw, column_major=spec.column_major)
        except RotationError as exc:
            raise BuildError(f"{where}: {spec.field} {exc}") from None
        return pose.translation(
            pose.tx * self._length, pose.ty * self._length, pose.tz * self._length
        )

    def _sensors(
        self,
        raw_root: Path,
        ctx: _AgentCtx,
        samples: Sequence[Sample],
        tally: dict[str, int] | None,
    ) -> list[Sensor]:
        spec = self.spec.streams.sensors
        out: list[Sensor] = []
        records: list[tuple[str, dict[str, object], str]] = []
        values = dict(ctx.values)
        if spec.sample == "first":
            # The calibration lives in a per-sample record: use the agent's first sample.
            first = next(
                (
                    s
                    for s in samples
                    if self._path(raw_root, spec.path, _with_sample(ctx.values, s)).is_file()
                ),
                None,
            )
            if first is None:
                raise BuildError(f"{ctx.agent_id}: no sample file for {spec.path.text}")
            values = _with_sample(ctx.values, first)
        table = self._table(raw_root, spec.reader, spec.path, values, spec.sensor_field)
        if spec.records_prefix is not None:
            path = self._path(raw_root, spec.path, values)
            record = self._record(spec.reader, path)
            where = spec.path.expand(values)
            for key in record:
                if key.startswith(spec.records_prefix):
                    sub = record[key]
                    if not isinstance(sub, dict):
                        raise BuildError(f"{where}: {key} is not a sensor record")
                    records.append((key, cast(dict[str, object], sub), f"{where} {key}"))
            if not records and not spec.records_optional:
                raise BuildError(f"{where}: no key starts with {spec.records_prefix!r}")
        elif table is not None:
            for key, record in table.items():
                if spec.agent_field is not None:
                    owner = _field(record, spec.agent_field or "", spec.path.text)
                    if str(owner) != ctx.agent_id:
                        continue
                records.append((key, record, f"{spec.path.text} sensor {key}"))
        else:
            for hit in spec.path.discover(raw_root, ctx.values, "sensor"):
                sensor_id = str(hit["sensor"])
                values = {**ctx.values, "sensor": sensor_id}
                path = self._path(raw_root, spec.path, values)
                records.append(
                    (sensor_id, self._record(spec.reader, path), spec.path.expand(values))
                )
        for sensor_id, record, where in records:
            out.append(self._sensor(ctx.agent_id, sensor_id, record, where))
            _count(tally, "sensors")
        for fixed in spec.fixed:
            # An identity extrinsic is the same after the reflection and the remap.
            out.append(
                Sensor(
                    sensor_id=fixed.id,
                    agent_id=ctx.agent_id,
                    modality=fixed.modality,
                    body_from_sensor=SE3.identity(),
                )
            )
            _count(tally, "sensors")
        return out

    def _sensor(
        self, agent_id: str, sensor_id: str, record: dict[str, object], where: str
    ) -> Sensor:
        spec = self.spec.streams.sensors
        ext = spec.extrinsic
        if ext.matrix is not None:
            raw = _field(record, ext.matrix.field if ext.matrix else "", where)
            try:
                extrinsic = matrix_to_se3(
                    raw, shape=ext.matrix.shape, column_major=ext.matrix.column_major
                )
            except RotationError as exc:
                raise BuildError(f"{where}: {exc}") from None
            extrinsic = extrinsic.translation(
                extrinsic.tx * self._length,
                extrinsic.ty * self._length,
                extrinsic.tz * self._length,
            )
        else:
            assert ext.translation is not None and ext.rotation is not None
            t = tuple(
                _num(_field(record, f, where), f, where) * self._length for f in ext.translation
            )
            extrinsic = self._rotation(
                ext.rotation, record, where, allow_missing=False
            ).translation(t[0], t[1], t[2])
        extrinsic = oriented(extrinsic, ext.direction)
        if self._reflect is not None:
            extrinsic = self._reflect.se3(extrinsic)
        fx = fy = cx = cy = None
        has_intrinsic = False
        if spec.intrinsic is not None:
            intr = spec.intrinsic
            try:
                if intr.matrix is not None:
                    raw_m = get_field(record, intr.matrix)
                    if raw_m is not None:
                        fx, fy, cx, cy = pinhole_from_matrix(raw_m)
                        has_intrinsic = True
                else:
                    assert intr.fields is not None
                    values = [get_field(record, f) for f in intr.fields]
                    if all(v is not None for v in values):
                        fx, fy, cx, cy = (
                            _num(v, f, where) for v, f in zip(values, intr.fields, strict=True)
                        )
                        has_intrinsic = True
            except (FieldError, ValueError) as exc:
                if not intr.optional:
                    raise BuildError(f"{where}: intrinsic: {exc}") from None
        width = height = None
        if has_intrinsic and spec.image_size is not None:
            size = spec.image_size
            if size.derive == "principal_point_x2":
                assert cx is not None and cy is not None
                width, height = int(round(cx * 2)), int(round(cy * 2))
            elif size.fields is not None:
                width = _int(
                    _field(record, size.fields[0] if size.fields else "", where),
                    where,
                )
                height = _int(
                    _field(record, size.fields[1] if size.fields else "", where),
                    where,
                )
        modality = Modality.CAMERA
        for rule in spec.modality:
            if rule.default:
                modality = rule.modality
                break
            if rule.has_intrinsic is not None and rule.has_intrinsic == has_intrinsic:
                modality = rule.modality
                break
            if rule.stem_prefix is not None and sensor_id.startswith(rule.stem_prefix):
                modality = rule.modality
                break
        child = self._camera if modality is Modality.CAMERA else self._body
        body_from_sensor = remap_transform(self._body, child, extrinsic)
        try:
            return Sensor(
                sensor_id=sensor_id,
                agent_id=agent_id,
                modality=modality,
                body_from_sensor=body_from_sensor,
                image_width_px=width,
                image_height_px=height,
                fx=fx,
                fy=fy,
                cx=cx,
                cy=cy,
            )
        except ValueError as exc:
            raise BuildError(f"{where}: {exc}") from None

    def _boxes(
        self,
        raw_root: Path,
        ctx: _AgentCtx,
        samples: Sequence[Sample],
        sensors: Sequence[Sensor],
        times: Mapping[Sample, int],
        tally: dict[str, int] | None,
        variants: dict[int, int] | None,
    ) -> list[Annotation]:
        spec = self.spec.streams.boxes
        assert spec is not None
        out: list[Annotation] = []
        table = (
            self._table(raw_root, spec.reader, spec.path, ctx.values, None)
            if spec.reader == "json_table"
            else None
        )
        for sample in samples:
            values = _with_sample(ctx.values, sample)
            where = spec.path.expand(values)
            rows: list[dict[str, object]] = []
            if spec.reader == "text_rows":
                path = self._path(raw_root, spec.path, values)
                if not path.is_file():
                    if spec.missing == "skip":
                        continue
                    raise BuildError(f"{ctx.agent_id}: missing label file {where}")
                for parts in read_text_rows(path):
                    columns = spec.variants.get(len(parts))
                    if columns is None:
                        known = ", ".join(str(k) for k in sorted(spec.variants))
                        raise BuildError(
                            f"{where}: a line has {len(parts)} fields, expected {known}"
                        )
                    if variants is not None:
                        variants[len(parts)] = variants.get(len(parts), 0) + 1
                    rows.append({c: v for c, v in zip(columns, parts, strict=True) if c != "_"})
            else:
                if table is not None:
                    record: dict[str, object] | None = table.get(_key(sample))
                else:
                    path = self._path(raw_root, spec.path, values)
                    record = self._record(spec.reader, path) if path.is_file() else None
                if record is None:
                    if spec.missing == "skip":
                        continue
                    raise BuildError(
                        f"{ctx.agent_id}: missing boxes for sample {sample} at {where}"
                    )
                items: object = record
                if spec.records is not None:
                    items = _field(record, spec.records or "", where)
                keyed: list[tuple[object, object]]
                if spec.records_mapping_key is not None:
                    if not isinstance(items, dict):
                        raise BuildError(f"{where}: {spec.records} is not a mapping of boxes")
                    keyed = list(cast(dict[object, object], items).items())
                else:
                    if not isinstance(items, list):
                        raise BuildError(
                            f"{where}: {spec.records or 'record'} is not a list of boxes"
                        )
                    keyed = [(None, item) for item in cast(list[object], items)]
                for key, item in keyed:
                    row: dict[str, object] = {}
                    if spec.records_mapping_key is not None:
                        row[spec.records_mapping_key] = key
                    for column, field_path in spec.fields.items():
                        try:
                            row[column] = get_field(item, field_path)
                        except FieldError:
                            continue
                    for column, field_path in _derived_fields(spec).items():
                        row[column] = _field(item, field_path, where)
                    rows.append(row)
            time_us = _sample_time(times, sample, where)
            for row in rows:
                box = self._box(spec, row, ctx.agent_id, time_us, sensors, where)
                if box is not None:
                    out.append(box)
                    _count(tally, "boxes")
        return out

    def _box(
        self,
        spec: BoxesSpec,
        row: Mapping[str, object],
        agent_id: str,
        time_us: int,
        sensors: Sequence[Sensor],
        where: str,
    ) -> Annotation | None:
        def get(name: str) -> object:
            if name in row:
                return row[name]
            if name in spec.fill:
                return spec.fill[name]
            raise BuildError(f"{where}: box has no {name!r}")

        category = str(get("category"))
        if category in spec.class_map:
            category = spec.class_map[category]
        elif spec.class_map and spec.class_map_unknown != "keep":
            if spec.class_map_unknown == "drop":
                return None
            raise BuildError(f"{where}: class {category!r} is not in class_map")
        rotation = self._rotation(spec.rotation, row, where, allow_missing=True)
        if spec.size is not None:
            sizes = [2.0 * _num(get(n), n, where) * self._length for n in _HALF]
        else:
            sizes = [_num(get(n), n, where) * self._length for n in ("length", "width", "height")]
        named = dict(zip(("length", "width", "height"), sizes, strict=True))
        if spec.centre is not None:
            # ADR 0012: the box centre is the actor location plus the offset rotated by
            # the box rotation, all in the source frame.
            location = [_num(get(n), n, where) * self._length for n in _LOCATION]
            offset = [_num(get(n), n, where) * self._length for n in _OFFSET]
            turned = rotation.apply((offset[0], offset[1], offset[2]))
            centre = [location[i] + turned[i] for i in range(3)]
        else:
            centre = [_num(get(n), n, where) * self._length for n in ("cx", "cy", "cz")]
        if spec.centre_origin == "bottom":
            centre[2] += named["height"] / 2.0
        track: str | None = None
        if "track_id" in row and row["track_id"] is not None:
            raw_track = row["track_id"]
            if spec.track_id_cast == "int_string":
                try:
                    track = str(int(float(str(raw_track))))
                except ValueError:
                    raise BuildError(f"{where}: track id {raw_track!r} is not an integer") from None
            else:
                track = str(raw_track)
        visibility = None
        if "visibility" in row and row["visibility"] is not None:
            visibility = _num(row["visibility"], "visibility", where)
        frame = BoxFrame.BODY
        c = (centre[0], centre[1], centre[2])
        if spec.frame == "world":
            frame = BoxFrame.WORLD
        elif spec.frame.startswith("sensor:"):
            sensor_id = spec.frame[len("sensor:") :]
            sensor = next((s for s in sensors if s.sensor_id == sensor_id), None)
            if sensor is None:
                raise BuildError(f"{where}: box frame names unknown sensor {sensor_id!r}")
            # The sensor extrinsic is already in library axes; bring the box
            # into source body axes first, then through the remap below.
            child = self._camera if sensor.modality is Modality.CAMERA else self._body
            source_body_from_sensor = remap_transform(
                self._body.inverse(), child.inverse(), sensor.body_from_sensor
            )
            c = source_body_from_sensor.apply(c)
            rotation = source_body_from_sensor.translation(0.0, 0.0, 0.0).compose(rotation)
        if self._reflect is not None:
            c = self._reflect.point(c)
            rotation = self._reflect.se3(rotation)
        if frame is BoxFrame.BODY:
            c = self._body.point(c)
            rotation = self._body.rotation(rotation)
        try:
            return Annotation(
                agent_id=agent_id,
                time_us=time_us,
                track_id=track,
                category=category,
                center=c,
                size_lwh=(named["length"], named["width"], named["height"]),
                box_from_rpy=rotation,
                visibility=visibility,
                frame=frame,
            )
        except ValueError as exc:
            raise BuildError(f"{where}: {exc}") from None

    def _images(
        self,
        raw_root: Path,
        ctx: _AgentCtx,
        samples: Sequence[Sample],
        sensors: Sequence[Sensor],
        times: Mapping[Sample, int],
        tally: dict[str, int] | None,
    ) -> list[ImageRef]:
        spec = self.spec.streams.images
        assert spec is not None
        out: list[ImageRef] = []
        for sensor in sensors:
            if sensor.modality is not Modality.CAMERA:
                continue
            for sample in samples:
                if sample not in times and self.spec.streams.poses.missing == "skip":
                    continue  # the pose stream skipped this sample: not this agent's sample
                values = {**_with_sample(ctx.values, sample), "sensor": sensor.sensor_id}
                relative = spec.path.expand(values)
                if spec.require_file and not self._path(raw_root, spec.path, values).is_file():
                    raise BuildError(f"{ctx.agent_id}: missing image {relative}")
                out.append(
                    ImageRef(
                        agent_id=ctx.agent_id,
                        sensor_id=sensor.sensor_id,
                        time_us=_sample_time(times, sample, relative),
                        path=relative,
                    )
                )
                _count(tally, "images")
        return out

    def _lidar(
        self,
        raw_root: Path,
        ctx: _AgentCtx,
        samples: Sequence[Sample],
        sensors: Sequence[Sensor],
        times: Mapping[Sample, int],
        tally: dict[str, int] | None,
    ) -> list[PointCloud]:
        spec = self.spec.streams.lidar
        assert spec is not None
        if spec.agents is not None and ctx.agent_id not in spec.agents:
            return []
        if spec.directory is not None:
            directory = self._path(raw_root, spec.directory, ctx.values)
            if not directory.is_dir():
                if spec.when_directory_absent == "skip":
                    return []
                raise BuildError(
                    f"{ctx.agent_id}: missing lidar directory {spec.directory.expand(ctx.values)}"
                )
        if not any(s.sensor_id == spec.sensor for s in sensors):
            raise BuildError(
                f"{ctx.agent_id}: lidar sensor {spec.sensor!r} is not a calibrated sensor"
            )
        out: list[PointCloud] = []
        for sample in samples:
            if sample not in times and self.spec.streams.poses.missing == "skip":
                continue
            values = _with_sample(ctx.values, sample)
            relative = spec.path.expand(values)
            path = self._path(raw_root, spec.path, values)
            if not path.is_file():
                if spec.missing == "skip":
                    continue
                raise BuildError(f"{ctx.agent_id}: missing point file {relative}")
            count, blob = self._read_points(spec, path)
            blob = self._remap_points(blob)
            out.append(
                PointCloud(
                    agent_id=ctx.agent_id,
                    sensor_id=spec.sensor,
                    time_us=_sample_time(times, sample, relative),
                    count=count,
                    xyz_i_f32=blob,
                )
            )
            _count(tally, "lidar")
        return out

    def _read_points(self, spec: LidarSpec, path: Path) -> tuple[int, bytes]:
        try:
            if spec.reader == "ply":
                return read_ply(path, fields=spec.fields, intensity_fill=spec.intensity_fill)
            if spec.reader == "pcd":
                return read_pcd(
                    path,
                    fields=spec.fields,
                    intensity_fill=spec.intensity_fill,
                    intensity_channel=spec.intensity_channel,
                )
            if spec.reader == "bin_f32":
                assert spec.stride is not None
                return read_bin_f32(
                    path,
                    stride=spec.stride,
                    offsets=spec.offsets,
                    intensity_fill=spec.intensity_fill,
                )
            plugin = readers.plugin("lidar", spec.reader)
            if plugin is None:
                raise BuildError(f"reader {spec.reader!r} is not installed")
            result = plugin(path, fields=spec.fields, intensity_fill=spec.intensity_fill)
            count, blob = result  # type: ignore[misc]
            return int(count), bytes(blob)  # type: ignore[arg-type]
        except (LidarError, ValueError, OSError) as exc:
            raise BuildError(f"{path.name}: {exc}") from None

    def _remap_points(self, blob: bytes) -> bytes:
        if self._body.is_identity and self._length == 1.0 and self._reflect is None:
            return blob
        flat = np.frombuffer(blob, dtype=np.float32)  # pyright: ignore[reportUnknownMemberType]
        points = flat.reshape(-1, 4).astype(np.float64)  # pyright: ignore[reportUnknownMemberType]
        matrix = np.asarray(self._body.rows, dtype=np.float64)
        if self._reflect is not None:
            signs = np.asarray(self._reflect.signs, dtype=np.float64)
            matrix = matrix * signs[np.newaxis, :]  # M on the right: columns get the signs
        xyz = (points[:, :3] * self._length) @ matrix.T  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        points[:, :3] = xyz
        return points.astype(np.float32).tobytes()

    # -- helpers -------------------------------------------------------------------

    def _params(self, params: Mapping[str, str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for name, spec in self.spec.params.items():
            if name not in params:
                raise BuildError(f"param {name!r} is required (--param {name}=...)")
            value = params[name]
            if spec.allowed is not None and value not in spec.allowed:
                raise BuildError(f"param {name!r} must be one of {', '.join(spec.allowed)}")
            out[name] = value
        for name in params:
            if name not in self.spec.params:
                raise BuildError(f"param {name!r} is not declared by adapter {self.name!r}")
        return out

    def _platform(
        self,
        values: Mapping[str, PlatformValue],
        row: Mapping[str, object],
        params: Mapping[str, str],
        scene_id: str,
    ) -> tuple[tuple[str, str], ...]:
        out: dict[str, str] = {}
        for key, value in values.items():
            if value.param is not None:
                out[key] = params[value.param]
            elif value.const is not None:
                out[key] = value.const
            else:
                assert value.field is not None
                try:
                    raw = _field(row, value.field, scene_id)
                except BuildError:
                    if not value.optional:
                        raise
                    raw = None
                if value.optional and (raw is None or (isinstance(raw, str) and not raw.strip())):
                    continue  # nothing is stated
                if value.part is not None:
                    found = value.part.of(raw) if isinstance(raw, str) else None
                    if found is not None:
                        out[key] = found
                elif value.number:
                    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                        raise BuildError(f"{scene_id}: platform {key} is not a number")
                    out[key] = (
                        format(float(raw), value.format) if value.format else repr(float(raw))
                    )
                elif value.optional and (
                    isinstance(raw, bool) or not isinstance(raw, (str, int, float))
                ):
                    continue  # str() of a list, an object or a boolean is Python's text
                else:
                    out[key] = str(raw)
        return tuple(sorted(out.items()))

    def _path(self, raw_root: Path, template: Template, values: Mapping[str, object]) -> Path:
        try:
            relative = template.expand(values)
            if self._overlay is not None:
                own = confine(self._overlay, relative)
                if own.is_file():
                    return own
            return confine(raw_root, relative)
        except PathError as exc:
            raise BuildError(str(exc)) from None

    def _raw_plan(self, raw_root: Path, ctx: _AgentCtx, samples: Sequence[Sample]) -> list[Path]:
        """The agent's per-sample record and point files, in the order the build reads them.

        Paths are joined without touching the filesystem; a file that is not
        where the plan says (a symlink inside the dataset) is simply read when
        asked for.
        """
        base = raw_root.resolve()
        streams = self.spec.streams
        plan: list[Path] = []
        for stream in (streams.poses, streams.boxes, streams.lidar):
            if stream is None:
                continue
            if stream is not streams.lidar and stream.reader not in ("yaml_record", "json_record"):
                continue  # tables are read once anyway
            for sample in samples:
                try:
                    plan.append(base / stream.path.expand(_with_sample(ctx.values, sample)))
                except PathError:
                    continue
        return plan

    def _record(self, reader: str, path: Path) -> dict[str, object]:
        if self._records is not None and path in self._records:
            return dict(self._records[path])
        record = self._read_record(reader, path)
        if self._records is not None:
            self._records[path] = record
            return dict(record)
        return record

    def _read_record(self, reader: str, path: Path) -> dict[str, object]:
        try:
            if reader == "json_record":
                return read_json_record(path)
            if reader == "yaml_record":
                return read_yaml_record(path)
            plugin = readers.plugin("record", reader)
            if plugin is not None:
                record = plugin(path)
                if not isinstance(record, dict):
                    raise BuildError(f"{path.name}: reader {reader!r} did not return a mapping")
                return {str(k): v for k, v in record.items()}  # type: ignore[union-attr]
        except (FieldError, ValueError, OSError) as exc:
            raise BuildError(f"{path.name}: {exc}") from None
        raise BuildError(f"reader {reader!r} does not read one record")

    def _table(
        self,
        raw_root: Path,
        reader: str,
        template: Template,
        values: Mapping[str, object],
        key_field: str | None,
    ) -> dict[str, dict[str, object]] | None:
        """Rows of a table reader keyed by ``key_field``. None for record readers."""
        if reader not in readers.names("table"):
            return None
        path = self._path(raw_root, template, values)
        if not path.is_file():
            raise BuildError(f"missing table {template.expand(values)}")
        try:
            rows: list[dict[str, object]]
            if reader == "csv_rows":
                rows = [dict(r) for r in read_csv_rows(path)]
            elif reader == "json_table":
                rows = read_json_table(path)
            else:
                plugin = readers.plugin("table", reader)
                if plugin is None:
                    raise BuildError(f"reader {reader!r} is not installed")
                loaded = plugin(path)
                if not isinstance(loaded, list):
                    raise BuildError(f"{path.name}: reader {reader!r} did not return a list")
                rows = [dict(r) for r in loaded]  # type: ignore[union-attr]
        except (FieldError, ValueError, OSError) as exc:
            raise BuildError(f"{path.name}: {exc}") from None
        if key_field is None:
            return {str(i): row for i, row in enumerate(rows)}
        out: dict[str, dict[str, object]] = {}
        for row in rows:
            key = _field(row, key_field, path.name)
            out[_key(key if isinstance(key, int) else str(key))] = row
        return out

    def _join(
        self,
        raw_root: Path,
        record: dict[str, object],
        spec: PosesSpec,
        values: Mapping[str, object],
    ) -> dict[str, object]:
        merged = dict(record)
        for join in spec.joins:
            table = self._table(raw_root, "json_table", join.table, values, join.key)
            assert table is not None
            on = _field(merged, join.on, join.table.text)
            hit = table.get(_key(on if isinstance(on, int) else str(on)))
            if hit is None:
                raise BuildError(f"{join.table.text}: no row with {join.key} == {on!r}")
            merged = {**hit, **merged}
        return merged

    def _rotation(
        self,
        spec: RotationSpec,
        record: Mapping[str, object],
        where: str,
        *,
        allow_missing: bool,
    ) -> SE3:
        try:
            if spec.euler is not None:
                angles: list[float] = []
                for name in spec.euler.fields:
                    if name in record or not allow_missing:
                        angles.append(_num(_field(record, name, where), name, where))
                    elif spec.missing_angles is not None:
                        angles.append(0.0)
                    else:
                        raise BuildError(f"{where}: box has no {name!r} and no missing_angles rule")
                return euler_spec_to_se3(
                    spec.euler, (angles[0], angles[1], angles[2]), degrees=self._degrees
                )
            if spec.quaternion is not None:
                q = [_num(_field(record, n, where), n, where) for n in spec.quaternion.fields]
                return quaternion_to_se3(q, order=spec.quaternion.order)
            if spec.matrix is not None:
                m = spec.matrix
                raw = _field(record, m.field, where)
                return matrix_to_se3(raw, shape=m.shape, column_major=m.column_major).translation(
                    0.0, 0.0, 0.0
                )
            assert spec.yaw_only is not None
            angle = _num(
                _field(record, spec.yaw_only.field if spec.yaw_only else "", where),
                "yaw",
                where,
            )
            about = {"x": (angle, 0.0, 0.0), "y": (0.0, angle, 0.0), "z": (0.0, 0.0, angle)}[
                spec.yaw_only.axis
            ]
            return euler_to_se3(about, order="zyx", intrinsic=True, degrees=self._degrees)
        except RotationError as exc:
            raise BuildError(f"{where}: {exc}") from None

    def _time_us(self, sample: Sample, record: Mapping[str, object], where: str) -> int:
        clock = self.spec.clock
        if clock.source == "frame":
            if not isinstance(sample, int):
                raise BuildError(f"{where}: clock.from is frame but the sample key is {sample!r}")
            assert clock.scale_us is not None
            return sample * clock.scale_us + clock.offset_us
        assert clock.field is not None
        raw = _num(_field(record, clock.field or "", where), clock.field, where)
        if clock.unit == "frame":
            assert clock.scale_us is not None
            value = raw * clock.scale_us
        else:
            value = raw * _UNIT_US[clock.unit]
        value += clock.offset_us
        if clock.rounding == "exact":
            if value != math.floor(value):
                raise BuildError(f"{where}: {clock.field} = {raw!r} is not a whole microsecond")
            return int(value)
        return int(round(value))


_LOCATION = ("_loc_x", "_loc_y", "_loc_z")
_OFFSET = ("_off_x", "_off_y", "_off_z")
_HALF = ("_half_x", "_half_y", "_half_z")


def _derived_fields(spec: BoxesSpec) -> dict[str, str]:
    """Field paths the centre and size rules read, under internal column names."""
    out: dict[str, str] = {}
    if spec.centre is not None:
        out.update(zip(_LOCATION, spec.centre.location, strict=True))
        out.update(zip(_OFFSET, spec.centre.offset, strict=True))
    if spec.size is not None:
        out.update(zip(_HALF, spec.size.half_extents, strict=True))
    return out


def _sample_time(times: Mapping[Sample, int], sample: Sample, where: str) -> int:
    try:
        return times[sample]
    except KeyError:
        raise BuildError(f"{where}: sample {sample!r} has no pose, so it has no time") from None


def _with_sample(values: Mapping[str, object], sample: Sample) -> dict[str, object]:
    key = "frame" if isinstance(sample, int) else "sample"
    return {**values, key: sample}


def _key(sample: object) -> str:
    return str(sample)


def _one_line(scene_id: str, exc: BaseException) -> str:
    text = " ".join(str(exc).split()) or type(exc).__name__
    return text if text.startswith(f"{scene_id}:") else f"{scene_id}: {text}"


def _count(tally: dict[str, int] | None, name: str) -> None:
    if tally is not None:
        tally[name] = tally.get(name, 0) + 1


def _scene_id(value: object) -> str:
    scene_id = str(value)
    if not scene_id or scene_id in {".", ".."} or scene_id.startswith("."):
        raise BuildError(f"refusing scene id {scene_id!r}")
    if "/" in scene_id or "\\" in scene_id:
        raise BuildError(f"refusing scene id {scene_id!r}")
    return scene_id


def _samples(raw: object, kind: str, scene_id: str) -> tuple[Sample, ...]:
    if not isinstance(raw, list) or not raw:  # type: ignore[arg-type]
        raise BuildError(f"{scene_id} lists no samples")
    out: list[Sample] = []
    for item in cast(list[object], raw):
        if kind == "frame":
            try:
                out.append(int(str(item)))
            except ValueError:
                raise BuildError(f"{scene_id}: frame {item!r} is not an integer") from None
        else:
            out.append(str(item))
    return tuple(out)


def _num(value: object, name: str, where: str) -> float:
    if isinstance(value, bool):
        raise BuildError(f"{where}: {name} is a bool, not a number")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            pass
    raise BuildError(f"{where}: {name} is not a number: {value!r}")


def _int(value: object, where: str) -> int:
    number = _num(value, "image size", where)
    if number != int(number) or number <= 0:
        raise BuildError(f"{where}: image size must be a positive integer")
    return int(number)


def _field(record: object, path: str, where: str) -> object:
    try:
        return get_field(record, path)
    except FieldError as exc:
        raise BuildError(f"{where}: {exc}") from None


def _read_table_file(path: Path, where: str) -> list[dict[str, object]]:
    try:
        return read_json_table(path)
    except (FieldError, ValueError, OSError) as exc:
        raise BuildError(f"{where}: {exc}") from None
