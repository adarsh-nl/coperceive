# SPDX-License-Identifier: Apache-2.0
"""Coperceive's version, from one place: ``[project] version`` in ``pyproject.toml``.

Installing the package (``pip``/``uv``, editable installs included) writes that value into
the distribution's metadata, and :func:`version` reads it from there. A source checkout that
was never installed (its root on ``PYTHONPATH``, no ``coperceive`` distribution) has no
metadata: the value is then read from the ``pyproject.toml`` beside the package. With
neither, the version is ``0+unknown``, a valid PEP 440 local version that sorts below every
release, so nothing can mistake it for one.

An editable install records the version at install time: after a bump in
``pyproject.toml``, reinstall (``uv sync`` or ``pip install -e .``) to refresh it.
"""

import os
import sys

DISTRIBUTION = "coperceive"
UNKNOWN = "0+unknown"


def dist_info() -> str | None:
    """The ``coperceive-<version>.dist-info`` folder that ``importlib.metadata`` would read,
    or None when finding it takes more than one look at each folder of ``sys.path`` (no such
    folder, two in one place, another format, a zip file on the path).

    ``importlib.metadata`` loads about forty modules (the whole of ``email``, ``csv``,
    ``zipfile``), each a wait on a network file system, to find it.
    """
    for entry in sys.path:
        try:
            names = os.listdir(entry or ".")
        except FileNotFoundError:
            continue
        except OSError:
            return None
        found = [
            name
            for name in names
            if name.lower().startswith((f"{DISTRIBUTION}-", f"{DISTRIBUTION}.egg"))
            and name.lower().endswith((".dist-info", ".egg-info", ".egg"))
        ]
        if found:
            one = len(found) == 1 and found[0].endswith(".dist-info")
            return os.path.join(entry or ".", found[0]) if one else None
    return None


def _from_dist_info() -> str | None:
    folder = dist_info()
    if folder is None:
        return None
    try:
        with open(os.path.join(folder, "METADATA"), encoding="utf-8") as lines:
            for line in lines:
                if line.startswith("Version:"):
                    return line.removeprefix("Version:").strip() or None
                if not line.strip():
                    break  # the end of the header
    except (OSError, UnicodeDecodeError):
        pass
    return None


def _from_pyproject(root: str | os.PathLike[str]) -> str | None:
    """``[project] version`` of ``root/pyproject.toml`` when that project is coperceive."""
    import tomllib

    try:
        with open(os.path.join(root, "pyproject.toml"), "rb") as file:
            data = tomllib.load(file)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    project = data.get("project")
    if not isinstance(project, dict):
        return None
    name, value = project.get("name"), project.get("version")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if name != DISTRIBUTION or not isinstance(value, str) or not value:
        return None
    return value


def version() -> str:
    """The installed distribution's version, else the checkout's ``pyproject.toml``, else
    ``0+unknown``."""
    found = _from_dist_info()
    if found is not None:
        return found
    from importlib import metadata  # loaded here: it costs seconds on a network file system

    try:
        return metadata.version(DISTRIBUTION)
    except metadata.PackageNotFoundError:
        pass
    return _from_pyproject(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))) or UNKNOWN
