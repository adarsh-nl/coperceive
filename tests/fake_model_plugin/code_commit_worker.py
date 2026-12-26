# SPDX-License-Identifier: Apache-2.0
"""The fake worker (``worker.py``) whose ``hello`` also reports ``code_commit``, for the tests
of what a run records from it.

With ``FAKE_CODE_COMMIT`` set (a test declares it as a secret of the manifest, so the child
gets it), ``hello`` reports it as ``code_commit`` (an empty value as null); unset, ``hello``
has no such key. Everything else is ``worker.py`` itself, which stays as it is: its own bytes
are the fake checkpoint that the pinned version 1 repro card of a fake-plugin run records.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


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


worker = _load("fake_worker", HERE / "worker.py")
plain_emit = worker._emit


def _emit(payload: dict[str, Any]) -> None:
    commit = os.environ.get("FAKE_CODE_COMMIT")
    if payload.get("type") == "hello" and commit is not None:
        payload["code_commit"] = commit or None
    plain_emit(payload)


worker._emit = _emit


if __name__ == "__main__":
    sys.exit(worker.main())
