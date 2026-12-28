# SPDX-License-Identifier: Apache-2.0
"""What the finished scenes of a run folder were made with, against what is asked now.

``run.json`` holds one set of options and one fault spec for the whole folder, so a run that
keeps finished scenes may only go on with the settings those were made with (spec §Provenance).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import cast

from coperceive.models.cache import checkpoint_info
from coperceive.models.spec import ModelSpec
from coperceive.robustness.spec import PerturbationSpec, load_perturbation

# Finished scenes kept from an earlier command with other settings than the record beside it.
OTHER_SETTINGS = "scenes_with_other_settings"

Change = tuple[str, str]  # (how it was written, how it is asked now), in words


def changed_settings(
    stored: Mapping[str, object] | None,
    spec: ModelSpec,
    effective: Mapping[str, object],
    perturbation: PerturbationSpec | None,
    *,
    fault_file: bool,
) -> Change | None:
    """How a run was written and how it is asked now, in words that name only what differs;
    ``None`` when both are the same.

    ``fault_file`` says whether the folder has a ``perturbation.json``. Beside a record that
    names no fault it is a difference too: an earlier coperceive left the two like that when a
    clean command skipped the scenes of a faulted run, and so does a forced faulted run that is
    stopped before its first scene is written. Beside boxes that no ``model run`` wrote it is one
    as well: a clean record would contradict it.

    Typed values are compared, so ``1`` and ``1.0`` of a float option are equal. A record
    without options (boxes that no ``model run`` wrote) says nothing: then only a request that
    names an option or a fault differs from it.
    """
    recorded = stored.get("options") if stored is not None else None
    if stored is None or not isinstance(recorded, Mapping):
        asked = [
            f"with --option {name}={_text(value)}"
            for name, value in effective.items()
            if value != spec.options[name].default
        ]
        if perturbation is not None:
            asked.append(_fault_words(perturbation.to_json()))
        if not asked:
            if not fault_file:
                return None
            return (
                "has a perturbation.json and does not record how its finished scenes were made, "
                "so they may have been made with the faults in that file",
                "without --perturb",
            )
        return "does not record how its finished scenes were made", " and ".join(asked)
    model = stored.get("model")
    if isinstance(model, str) and model != spec.key:
        # Its options are its own: what else differs would only be noise.
        changes = [(f"with --model {model}", f"with --model {spec.key}")]
    else:
        changes = _changed_options(stored, cast(Mapping[str, object], recorded), spec, effective)
    fault = _changed_fault(stored.get("perturbation"), perturbation)
    if fault is not None:
        changes.append(fault)
    if not changes:
        if fault_file and not isinstance(stored.get("perturbation"), Mapping):
            return (
                "has a perturbation.json, but its run.json names no fault, so its finished "
                "scenes may have been made with the faults in that file",
                "without --perturb",
            )
        return None
    before, now = zip(*changes, strict=True)
    return "was written " + " and ".join(before), " and ".join(now)


def _changed_options(
    stored: Mapping[str, object],
    before: Mapping[str, object],
    spec: ModelSpec,
    now: Mapping[str, object],
) -> list[Change]:
    changes: list[Change] = []
    checkpoint = None if spec.checkpoint is None else spec.checkpoint.option
    for name in dict.fromkeys((*now, *before)):
        flag = f"--option {name}"
        if name not in now:
            changes.append((f"with {flag}={_text(before[name])}", f"without {flag}"))
        elif name not in before:
            # The manifest gained the option since. At its default the model is asked for what
            # it was asked for then; a manifest whose default changes the boxes is a new model.
            if now[name] != spec.options[name].default:
                changes.append((f"without {flag}", f"with {flag}={_text(now[name])}"))
        elif name == checkpoint:
            change = _changed_checkpoint(stored.get("checkpoint"), before[name], now[name])
            if change is not None:
                changes.append((f"with {flag}={change[0]}", f"with {flag}={change[1]}"))
        elif now[name] != before[name]:
            changes.append(
                (f"with {flag}={_text(before[name])}", f"with {flag}={_text(now[name])}")
            )
    return changes


def _changed_checkpoint(record: object, before: object, now: object) -> Change | None:
    """The content decides, not the path: a job records the copy in its scratch folder. Without
    a recorded digest only the paths can be compared."""
    known = as_record(record)
    md5 = known.get("md5")
    if not isinstance(md5, str) or not isinstance(now, str) or not Path(now).is_file():
        return None if before == now else (_text(before), _text(now))
    stat = Path(now).stat()
    same = (known.get("path"), known.get("size"), known.get("mtime_ns"))
    if same == (now, stat.st_size, stat.st_mtime_ns):
        return None
    digest = _file_md5(now, stat.st_size, stat.st_mtime_ns)
    if digest == md5:
        return None
    return f"{_text(before)} (MD5 {md5})", f"{now} (MD5 {digest})"


@lru_cache(maxsize=16)
def _file_md5(path: str, size: int, mtime_ns: int) -> str:
    """The digest of a file with this size and time: a sweep asks once per cell."""
    return checkpoint_info(Path(path), None).md5


def _changed_fault(before: object, now: PerturbationSpec | None) -> Change | None:
    old = cast(Mapping[str, object], before) if isinstance(before, Mapping) else None
    new = None if now is None else now.to_json()
    if _fields(old) == _fields(new):
        return None
    if now is not None and old is not None and _fields(old) == _fields(_in_a_job(now).to_json()):
        return None
    return _fault_words(old), _fault_words(new)


def _in_a_job(spec: PerturbationSpec) -> PerturbationSpec:
    """A job gets the spec as its canonical text, which can round a number."""
    return load_perturbation(spec.canonical())


def recorded_fault(
    stored: Mapping[str, object] | None, asked: PerturbationSpec | None
) -> PerturbationSpec | None:
    """The fault spec with which a run that keeps finished scenes goes on, after
    ``changed_settings`` found no difference: the values a job recorded, when they are ``asked``
    rounded, so that the one record stays true for the scenes the job made."""
    if stored is None or asked is None:
        return asked
    before = _fields(as_record(stored.get("perturbation")))
    if before == _fields(asked.to_json()):
        return asked
    rounded = _in_a_job(asked)
    return rounded if before == _fields(rounded.to_json()) else asked


def _fields(
    fault: Mapping[str, object] | None, prefix: tuple[str, ...] = ()
) -> dict[tuple[str, ...], object]:
    """The set fields of a recorded fault spec by their path, without its format keys."""
    out: dict[tuple[str, ...], object] = {}
    for key, value in as_record(fault).items():
        if value is None or (not prefix and key in ("format", "format_version")):
            continue
        if isinstance(value, Mapping):
            out.update(_fields(cast(Mapping[str, object], value), (*prefix, key)))
        else:
            out[(*prefix, key)] = value
    return out


def _fault_words(fault: Mapping[str, object] | None) -> str:
    if fault is None:
        return "without --perturb"
    fields = _fields(fault).items()
    return "with the faults " + ", ".join(f"{'.'.join(k)}={_text(v)}" for k, v in fields)


def as_record(value: object) -> Mapping[str, object]:
    """An object of ``run.json``; empty when it is absent, null or something else."""
    if isinstance(value, Mapping):
        return cast(Mapping[str, object], value)
    return {}


def _text(value: object) -> str:
    return value if isinstance(value, str) else json.dumps(value)


__all__ = ["OTHER_SETTINGS", "as_record", "changed_settings", "recorded_fault"]
