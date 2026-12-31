# SPDX-License-Identifier: Apache-2.0
"""A protocol-1 child that captures features, for the parent-side tests (no torch).

It drives the OpenCOOD plugin's own capture session (``opencood_features.CaptureSession``)
over the torch-free stand-in model of ``feature_fakes``: the files it writes and the states
it reports are the real plugin's, the "model" is arithmetic. One car is reported five metres
ahead of the first agent, so the run has boxes. ``misbehave`` (a ``configure`` option) makes
it act against the parent, for the tests of what the parent refuses:

- ``escape``: reports feature file names that point outside its folder;
- ``link``: replaces a frame's planes file by a link to a file outside the work directory;
- ``pipe``: replaces a frame's index by a named pipe nobody writes to;
- ``number``: writes an index whose first scale is an integer too large for a float;
- ``loop``: replaces its folder for the scene by a link to itself;
- ``overspend``: ignores the byte budget it was given;
- ``fail``: answers every frame from 100,000 us on with an error (the scene then fails).

One value is no fault: ``weights`` runs the stand-in whose fusion weighs its agents, so the
frames also have fusion weights.

Under ``transmit-model.yaml`` it also takes the plugin's ``transmit_bits`` option and drives
its ``opencood_transmit.TransmitSession``; there ``misbehave`` can be

- ``zero``: reports 0 bytes for an agent;
- ``stranger``: reports bytes for an agent the scene does not have;
- ``switch``: reports another bit width from 100,000 us on.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parents[1] / "plugins" / "opencood" / "coperceive_opencood_model"
PROTOCOL = 1
MODEL = "capturing"


def _load(name: str, path: Path) -> Any:
    """A module loaded by file, leaving no bytecode in the source tree it comes from."""
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


fakes = _load("feature_fakes", HERE / "feature_fakes.py")
_load("opencood_weights", PLUGIN / "opencood_weights.py")  # opencood_features imports it
features = _load("opencood_features", PLUGIN / "opencood_features.py")
transmit = _load("opencood_transmit", PLUGIN / "opencood_transmit.py")


def _emit(payload: dict[str, Any]) -> None:
    payload.setdefault("protocol", PROTOCOL)
    sys.stdout.write(json.dumps(payload, allow_nan=False) + "\n")
    sys.stdout.flush()


def _log(text: str) -> None:
    sys.stderr.write(text + "\n")
    sys.stderr.flush()


class Worker:
    def __init__(self) -> None:
        self.engine = fakes.FakeEngine(fakes.PointPillarCoBEVT())
        self.capture = features.CaptureSession(_log)
        self.transmit = transmit.TransmitSession(_log)
        self.config: dict[str, Any] = {}

    def run(self) -> int:
        digest = hashlib.md5(Path(__file__).read_bytes()).hexdigest()  # noqa: S324
        _emit(
            {
                "type": "hello",
                "plugin": "fake",
                "version": "0.0.1",
                "models": [MODEL],
                "capabilities": {"live": False, "cancel": False, "max_inflight": 1},
                "environment": {
                    "checkpoint_md5": digest,
                    "checkpoint_path": str(Path(__file__).resolve()),
                },
                "git_commit": None,
            }
        )
        for line in sys.stdin:
            message = json.loads(line)
            kind = message.get("type")
            if kind == "configure":
                self.config = message
                if message["options"].get("misbehave") == "weights":
                    self.engine = fakes.FakeEngine(fakes.PointPillarIntermediate(attention=True))
                configured: dict[str, Any] = {"type": "configured", "scene_id": message["scene_id"]}
                self.transmit.configure(message["options"].get("transmit_bits", 0), self.engine)
                capture = self.capture.configure(message, self.engine, MODEL)
                if capture is not None:
                    configured["capture"] = capture
                _emit(configured)
            elif kind == "frame":
                self._frame(message)
            elif kind == "bye":
                break
        self.capture.close()
        self.transmit.close()
        return 0

    def _frame(self, message: dict[str, Any]) -> None:
        fault = str(self.config.get("options", {}).get("misbehave", ""))
        poses: dict[str, Any] = message["poses"]
        members = [a["agent_id"] for a in self.config["agents"] if a["agent_id"] in poses]
        time_us = int(message["time_us"])
        if fault == "fail" and time_us >= 100_000:
            failed = {"type": "error", "id": message["id"], "code": "frame_failed"}
            _emit(dict(failed, message="asked to fail"))
            return
        first = poses[members[0]]
        box = {
            "agent_id": members[0],
            "source": "single",
            "category": "car",
            "score": 0.9,
            "track_id": None,
            "center": [first["tx"] + 5.0, first["ty"], first["tz"]],
            "size_lwh": [4.5, 1.9, 1.6],
            "quaternion": [1.0, 0.0, 0.0, 0.0],
            "frame": "world",
        }
        self.capture.begin()
        self.transmit.begin()
        self.engine.model(fakes.features_for(len(members), time_us))
        self.transmit.finish_frame(members)
        if fault == "overspend":
            self.capture.remaining = 1 << 40
        self.capture.finish_frame(time_us, members, members[0], first)
        result: dict[str, Any] = {"type": "result", "id": message["id"], "boxes": [box]}
        result.update(self.capture.result_fields())
        result.update(self.transmit.result_fields())
        sent: dict[str, Any] = result.get("transmitted", {})
        if fault == "zero":
            sent["agents"] = dict.fromkeys(sent["agents"], 0)
        if fault == "stranger":
            sent["agents"]["nobody"] = 7
        if fault == "switch" and time_us >= 100_000:
            sent["bits"] = 4
        names: list[str] = result.get("artifacts", [])
        if fault == "escape" and names:
            outside = Path(self.config["work_dir"]).parent / "escaped.features.json"
            outside.write_text("{}", encoding="utf-8")
            result["artifacts"] = ["../../../../escaped.features.json", str(outside)]
        folder = Path(self.config["work_dir"]) / "artifacts" / MODEL / "features"
        folder = folder / self.config["scene_id"]
        if fault == "link" and names:
            planes = folder / names[0]
            secret = Path(self.config["work_dir"]).parent / "secret.bin"
            secret.write_bytes(planes.read_bytes())
            planes.unlink()
            os.symlink(secret, planes)
        if fault == "pipe" and names:
            (folder / names[1]).unlink()
            os.mkfifo(folder / names[1])
        if fault == "number" and names:
            document = json.loads((folder / names[1]).read_text(encoding="utf-8"))
            document["planes"][0]["scale"] = 10**400
            (folder / names[1]).write_text(json.dumps(document), encoding="utf-8")
        if fault == "loop" and names:
            shutil.rmtree(folder)
            os.symlink(folder, folder)
        _emit(result)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.parse_args()
    try:
        return Worker().run()
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
