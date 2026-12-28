# SPDX-License-Identifier: Apache-2.0
"""Transmitted features, parent side (``docs/spec/transmitted-features.md``).

A model plugin may add a ``transmitted`` object to a frame's ``result``: how many bytes of
features each agent sent to the fusing agent, as the plugin counted them. This module checks
those objects, writes one ``transmitted.json`` per scene beside the scene's boxes, reads it
back, and keeps the listing in ``run.json``. Nothing here works a size out: a frame or an agent
the plugin did not report is absent, never zero.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from coperceive.adapters.paths import PathError, confine
from coperceive.errors import CoperceiveError
from coperceive.evaluation.predictions import PredictionError, check_scene_id
from coperceive.models.protocol import Result

FORMAT = "coperceive-transmitted"
FORMAT_VERSION = 1
SIZES_FILE = "transmitted.json"
BITS = (32, 16, 8, 4, 2)
MAX_LAYERS = 64
MAX_SIZES_BYTES = 64 * 1024 * 1024  # read back; a frame of a few agents takes about 150 bytes
TEXT_LIMIT = 300
_HEAD_KEYS = frozenset({"bits", "layers"})
_SENT_KEYS = frozenset({"receiver", "agents"})
_FILE_KEYS = _HEAD_KEYS | {"format", "format_version", "scene_id", "frames"}


class TransmittedError(CoperceiveError):
    """A plugin's ``transmitted`` object or a sizes file does not follow the format."""


@dataclass(frozen=True)
class FrameSizes:
    """The bytes each agent sent to ``receiver`` in one frame; empty when it was alone."""

    time_us: int
    receiver: str
    agents: Mapping[str, int]

    @property
    def total_bytes(self) -> int:
        return sum(self.agents.values())


@dataclass(frozen=True)
class SceneSizes:
    """What the agents of one scene transmitted, frame by frame."""

    scene_id: str
    bits: int  # 32: float32 values; fewer: codes of that many bits
    layers: tuple[str, ...]  # the tensors every agent sent, as the plugin names them
    frames: tuple[FrameSizes, ...]

    @property
    def total_bytes(self) -> int:
        return sum(frame.total_bytes for frame in self.frames)

    def as_json(self) -> dict[str, object]:
        return {
            "format": FORMAT,
            "format_version": FORMAT_VERSION,
            "scene_id": self.scene_id,
            "bits": self.bits,
            "layers": list(self.layers),
            "frames": [
                {
                    "time_us": frame.time_us,
                    "receiver": frame.receiver,
                    "agents": dict(frame.agents),
                }
                for frame in self.frames
            ],
        }


# -- checks ------------------------------------------------------------------------------------


def _obj(value: object, what: str, keys: frozenset[str]) -> dict[str, object]:
    raw = cast(dict[str, object], value) if isinstance(value, dict) else None
    if raw is None or frozenset(raw) != keys:
        raise TransmittedError(f"{what} must be an object with exactly the keys {sorted(keys)}")
    return raw


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= TEXT_LIMIT or not value.isprintable():
        raise TransmittedError(f"{what} must be printable text of 1 to {TEXT_LIMIT} characters")
    return value


def _id(value: object, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise TransmittedError(f"{what} must be a non-empty string")
    return value


def _head(raw: Mapping[str, object]) -> tuple[int, tuple[str, ...]]:
    bits, layers = raw["bits"], raw["layers"]
    if type(bits) is not int or bits not in BITS:
        raise TransmittedError(f"bits must be one of {', '.join(map(str, BITS))}")
    listed = cast(list[object], layers) if isinstance(layers, list) else []
    names = tuple(_text(name, f"layers[{index}]") for index, name in enumerate(listed))
    if not 0 < len(names) <= MAX_LAYERS or len(set(names)) != len(names):
        raise TransmittedError(f"layers must list 1 to {MAX_LAYERS} different names")
    return bits, names


def _frame(time_us: int, raw: Mapping[str, object]) -> FrameSizes:
    """One frame's sizes; an agent that sent nothing is left out, so 0 is refused."""
    receiver, value = _id(raw["receiver"], "receiver"), raw["agents"]
    if not isinstance(value, dict):
        raise TransmittedError("agents must be an object from agent id to bytes")
    out: dict[str, int] = {}
    for agent_id, size in cast(dict[str, object], value).items():
        name = _id(agent_id, "an agent id")
        if name == receiver:
            raise TransmittedError(f"agents lists the receiver {name!r}, which transmits nothing")
        if type(size) is not int or size < 1:
            raise TransmittedError(f"agents.{name} must be a whole number of bytes above 0")
        out[name] = size
    return FrameSizes(time_us, receiver, out)


def scene_sizes(
    scene_id: str, results: Sequence[tuple[int, Result]], agent_ids: Collection[str]
) -> SceneSizes | None:
    """The sizes the plugin reported for a scene, or ``None`` when it reported none.

    ``agent_ids`` are the agents of the run in this scene. One scene has one bit width and
    one list of layers.
    """
    head: tuple[int, tuple[str, ...]] | None = None
    frames: list[FrameSizes] = []
    for time_us, result in results:
        if result.transmitted is None:
            continue
        what = f"result.transmitted of the frame at {time_us} us"
        try:
            raw = _obj(dict(result.transmitted), "it", _HEAD_KEYS | _SENT_KEYS)
            current, frame = _head(raw), _frame(time_us, raw)
            unknown = [name for name in (frame.receiver, *frame.agents) if name not in agent_ids]
            if unknown:
                raise TransmittedError(f"{unknown[0]!r} is not an agent of this run")
            if head is not None and current != head:
                raise TransmittedError("bits and layers must be the same in every frame")
        except TransmittedError as exc:
            raise TransmittedError(f"{what}: {exc}") from None
        head = current
        frames.append(frame)
    if head is None:
        return None
    return SceneSizes(scene_id, *head, frames=tuple(frames))


def parse_sizes(data: bytes) -> SceneSizes:
    """Check a ``transmitted.json``; :class:`TransmittedError` names the first thing wrong."""
    try:
        loaded: object = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise TransmittedError(f"{SIZES_FILE} is not JSON: {type(exc).__name__}") from None
    raw = _obj(loaded, SIZES_FILE, _FILE_KEYS)
    version = raw["format_version"]
    if raw["format"] != FORMAT or type(version) is not int or version != FORMAT_VERSION:
        raise TransmittedError(f"{SIZES_FILE} is not {FORMAT} version {FORMAT_VERSION}")
    head = _head(raw)
    listed = cast(list[object], raw["frames"]) if isinstance(raw["frames"], list) else []
    frames: list[FrameSizes] = []
    for index, item in enumerate(listed):
        frame = _obj(item, f"frames[{index}]", _SENT_KEYS | {"time_us"})
        time_us = frame["time_us"]
        if type(time_us) is not int or (frames and time_us <= frames[-1].time_us):
            raise TransmittedError(f"frames[{index}].time_us must be a whole number, increasing")
        frames.append(_frame(time_us, frame))
    if not frames:
        raise TransmittedError(f"{SIZES_FILE} lists no frames")
    return SceneSizes(_id(raw["scene_id"], "scene_id"), *head, frames=tuple(frames))


# -- storage -----------------------------------------------------------------------------------


def _sizes_path(run_dir: Path, scene_id: str) -> Path:
    """The scene's file. A scene folder that is a link is refused, wherever it leads: outside
    the run folder, or to another scene, whose file this one would replace."""
    try:
        folder = run_dir / check_scene_id(scene_id)
        if folder.is_symlink():
            raise TransmittedError(
                f"the folder of scene {scene_id!r} in the run folder is a link, and transmitted "
                "sizes are neither written nor read through one. Replace the link with a "
                "folder, or use a new run id"
            )
        return confine(run_dir, scene_id) / SIZES_FILE
    except (PathError, PredictionError) as exc:
        raise TransmittedError(str(exc)) from None


def read_listed_sizes(run_dir: Path, scene_id: str, recorded: object) -> SceneSizes:
    """The sizes of one scene, only when its file is the one ``run.json`` lists.

    ``recorded`` is the scene's entry in ``provenance.transmitted_features.scenes``. The file
    must have the recorded hash, and the entry must say what the file says. Neither a linked
    scene folder nor a linked file is followed.
    """
    path = _sizes_path(run_dir, scene_id)
    if path.is_symlink():
        raise TransmittedError(f"{scene_id}/{SIZES_FILE} is a link, which is not followed")
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_SIZES_BYTES + 1)
    except FileNotFoundError:
        raise TransmittedError(f"{scene_id}/{SIZES_FILE} is missing") from None
    except OSError as exc:
        raise TransmittedError(f"{scene_id}/{SIZES_FILE} cannot be read: {exc.strerror}") from None
    if len(data) > MAX_SIZES_BYTES:
        raise TransmittedError(f"{scene_id}/{SIZES_FILE} is larger than {MAX_SIZES_BYTES} bytes")
    sizes = parse_sizes(data)
    if sizes.scene_id != scene_id:
        raise TransmittedError(f"{scene_id}/{SIZES_FILE} is the file of scene {sizes.scene_id!r}")
    if listed_entry(sizes, data) != recorded:
        raise TransmittedError(f"{scene_id}/{SIZES_FILE} is not the file run.json lists")
    return sizes


def listed_entry(sizes: SceneSizes, data: bytes) -> dict[str, object]:
    """What ``run.json`` records about a scene's file, whose bytes are ``data``."""
    return {
        "file": f"{sizes.scene_id}/{SIZES_FILE}",
        "sha256": hashlib.sha256(data).hexdigest(),
        "bits": sizes.bits,
        "frames": len(sizes.frames),
        "transmitted_bytes": sizes.total_bytes,
    }


class TransmittedStore:
    """The sizes files of one run folder, and what ``run.json`` says about them.

    It starts from the scenes an earlier invocation listed (``stored``, the run's provenance)
    whose files are still the recorded ones, so the listing covers the whole run folder.
    """

    def __init__(self, run_dir: Path, stored: Mapping[str, object] | None) -> None:
        self.run_dir = run_dir
        self._scenes: dict[str, dict[str, object]] = {}
        self._written: list[SceneSizes] = []  # by this invocation
        block = (stored or {}).get("transmitted_features")
        listed = cast(dict[str, object], block).get("scenes") if isinstance(block, dict) else None
        scenes = cast(dict[str, object], listed) if isinstance(listed, dict) else {}
        for scene_id, recorded in scenes.items():
            try:
                data = _sizes_path(run_dir, scene_id).read_bytes()
                entry = listed_entry(parse_sizes(data), data)
            except (OSError, TransmittedError):
                continue
            if entry == recorded:
                self._scenes[scene_id] = entry

    def forget(self, scene_id: str) -> None:
        """The scene is about to be written again: the sizes of its earlier boxes go. A scene
        folder that is a link is left as it is."""
        self._scenes.pop(scene_id, None)
        if not (self.run_dir / scene_id).is_symlink():
            (self.run_dir / scene_id / SIZES_FILE).unlink(missing_ok=True)

    def put(self, sizes: SceneSizes | None) -> bool:
        """Write a scene's file, whole or not at all, and list it; ``False`` for ``None``."""
        if sizes is None:
            return False
        path = _sizes_path(self.run_dir, sizes.scene_id)
        data = (json.dumps(sizes.as_json(), indent=1, allow_nan=False) + "\n").encode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f"{SIZES_FILE}.part")
        temporary.unlink(missing_ok=True)  # a link there would send the bytes elsewhere
        temporary.write_bytes(data)
        os.replace(temporary, path)
        self._scenes[sizes.scene_id] = listed_entry(sizes, data)
        self._written.append(sizes)
        return True

    def provenance(self) -> dict[str, object] | None:
        """``provenance.transmitted_features``; ``None`` when no scene has sizes."""
        if not self._scenes:
            return None
        return {
            "format": FORMAT,
            "format_version": FORMAT_VERSION,
            "scenes": {scene_id: dict(entry) for scene_id, entry in self._scenes.items()},
        }

    def describe(self) -> str | None:
        """One line for the command's output about the scenes this invocation wrote."""
        if not self._written:
            return None
        frames = sum(len(sizes.frames) for sizes in self._written)
        total = sum(sizes.total_bytes for sizes in self._written)
        return (
            f"transmitted features: {total} bytes in {frames} frames "
            f"({total / frames:.0f} a frame) at {self._written[0].bits} bits a value"
        )
