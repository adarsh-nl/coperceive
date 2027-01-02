# SPDX-License-Identifier: Apache-2.0
"""Cooperative multi-agent perception data library."""

# typing itself is not imported: see __getattr__ below.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from types import ModuleType
    from typing import Any

    from coperceive.assoc import (
        Association,
        AssociationKind,
        CoAnnotation,
        agent_annotations,
        associate,
        co_annotations,
        exclusive_annotations,
        shared_track_annotations,
    )
    from coperceive.errors import (
        CoperceiveError,
        ExtrapolationError,
        GapError,
        SchemaVersionError,
        TimeQueryError,
        ToleranceError,
    )
    from coperceive.model import (
        SCHEMA_VERSION,
        Agent,
        AgentType,
        Annotation,
        BoxFrame,
        Clock,
        ImageRef,
        Modality,
        PointCloud,
        Scene,
        Sensor,
        SharedObject,
    )
    from coperceive.project import ProjectedBox, ProjectedPoint, ProjectionStatus, project_box
    from coperceive.query import AgentTimeHit, TimeHit, TimeMode, query_agents, query_time
    from coperceive.sample import AgentSample, CooperativeSample
    from coperceive.se3 import SE3
    from coperceive.store import read_scene, write_scene
    from coperceive.transform import (
        Frame,
        T_dst_from_src,
        body_frame,
        lookup_pose,
        sensor_frame,
        transform,
        world_frame,
    )

    __version__: str
else:
    ModuleType = type(__import__("sys"))

# What each module gives this package, loaded on first use.
_EXPORTS = {
    "diagnostics": (),  # no name of its own; ``import coperceive`` alone makes it reachable
    "assoc": (
        "Association",
        "AssociationKind",
        "CoAnnotation",
        "agent_annotations",
        "associate",
        "co_annotations",
        "exclusive_annotations",
        "shared_track_annotations",
    ),
    "errors": (
        "CoperceiveError",
        "ExtrapolationError",
        "GapError",
        "SchemaVersionError",
        "TimeQueryError",
        "ToleranceError",
    ),
    "model": (
        "SCHEMA_VERSION",
        "Agent",
        "AgentType",
        "Annotation",
        "BoxFrame",
        "Clock",
        "ImageRef",
        "Modality",
        "PointCloud",
        "Scene",
        "Sensor",
        "SharedObject",
    ),
    "project": ("ProjectedBox", "ProjectedPoint", "ProjectionStatus", "project_box"),
    "query": ("AgentTimeHit", "TimeHit", "TimeMode", "query_agents", "query_time"),
    "sample": ("AgentSample", "CooperativeSample"),
    "se3": ("SE3",),
    "transform": (
        "Frame",
        "T_dst_from_src",
        "body_frame",
        "lookup_pose",
        "sensor_frame",
        "transform",
        "world_frame",
    ),
    "store": ("read_scene", "write_scene"),
}


class _Package(ModuleType):
    """``coperceive.transform`` is the function. Importing the module of that name would put
    the module in its place, so the function is stored instead."""

    def __setattr__(self, name: str, value: object) -> None:
        if name == "transform" and isinstance(value, ModuleType):
            value = value.transform
        super().__setattr__(name, value)


__import__("sys").modules[__name__].__class__ = _Package


def __getattr__(name: str) -> "Any":
    """The public names and ``__version__``, loaded on first use (PEP 562).

    Every command starts by importing this package. On a busy login node with the
    environment on a network file system, each module file took 0.1 to 0.2 s to open
    (measured 2027-01-01: 20 to 50 s for ``coperceive --version``, nearly all of it waiting
    for files), so this file imports nothing by itself. ``tests/test_lazy_imports.py`` keeps
    the large families of modules out of the commands the desktop app runs over SSH.
    """
    from importlib import import_module

    module = next((module for module, names in _EXPORTS.items() if name in names), None)
    if name == "__version__":
        # The installed distribution's version (pyproject.toml's, through package
        # metadata); see coperceive/_version.py for an uninstalled checkout.
        value = import_module("coperceive._version").version()
    elif module is not None:  # before the modules: ``transform`` names both, and is the function
        value = getattr(import_module(f"coperceive.{module}"), name)
    elif name in _EXPORTS:  # ``import coperceive`` alone has always been enough for these
        value = import_module(f"coperceive.{name}")
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})


__all__ = [
    "SCHEMA_VERSION",
    "Agent",
    "AgentSample",
    "AgentTimeHit",
    "AgentType",
    "Annotation",
    "Association",
    "AssociationKind",
    "BoxFrame",
    "Clock",
    "CoAnnotation",
    "CooperativeSample",
    "ExtrapolationError",
    "Frame",
    "GapError",
    "ImageRef",
    "CoperceiveError",
    "Modality",
    "PointCloud",
    "ProjectedBox",
    "ProjectedPoint",
    "ProjectionStatus",
    "SE3",
    "Scene",
    "SchemaVersionError",
    "Sensor",
    "SharedObject",
    "T_dst_from_src",
    "TimeHit",
    "TimeMode",
    "ToleranceError",
    "TimeQueryError",
    "__version__",
    "agent_annotations",
    "associate",
    "body_frame",
    "co_annotations",
    "exclusive_annotations",
    "lookup_pose",
    "project_box",
    "query_agents",
    "query_time",
    "read_scene",
    "sensor_frame",
    "shared_track_annotations",
    "transform",
    "world_frame",
    "write_scene",
]
