# SPDX-License-Identifier: Apache-2.0
"""The OpenCOOD plugin's training entry (``train.command`` of the manifest).

It prepares a run folder and then starts the user's own OpenCOOD training: the module
``opencood.tools.train`` of the installation this interpreter imports, run as that
installation's own command line runs it. No OpenCOOD code is copied into this plugin. What
the entry relies on was read from an installation at the commit the zoo design note pins;
docs/design/v02-a4-training-runs.md lists every name.

It writes ``<run folder>/config.yaml`` from the user's config, read as plain data by the
plugin's safe reader (no Python tags, never ``eval``), with the dataset roots, the epoch
limit and the validated overrides applied; refuses a folder the installation would resume or
skip by itself, and counts it would fail on after the first epoch; removes the variables
that switch on distributed training; seeds the random generators; and runs the module. The
module's output is the training's own log.

Runs on Python 3.7 (tests/test_opencood_py37.py). Standard library, PyYAML and numpy.
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib
import os
import random
import re
import runpy
import shutil
import sys
from typing import Any, Dict, List, cast

TRAIN_MODULE = "opencood.tools.train"
CONFIG_NAME = "config.yaml"
CHECKPOINT = re.compile(r"net_epoch([0-9]{1,9})\.pth")
# What the installation searches a model directory for to find the newest checkpoint.
SEARCHED = "*epoch*.pth"
FINISHED_MARKER = "latest.pth"
DISTRIBUTED_ENV = ("SLURM_PROCID", "RANK", "WORLD_SIZE", "LOCAL_RANK")
# The config sections an override may change; the manifest's train.overrides says the same.
OVERRIDE_SECTIONS = ("train_params", "optimizer", "lr_scheduler")
PREFIX = "coperceive opencood training: "
# The same rule as the safe reader's own (opencood_config.py): a parser is named, never run.
PARSER_NAME = re.compile(r"load_[A-Za-z0-9_]+_params")
_INTEGER = re.compile(r"[-+]?[0-9]+")


class TrainRefused(Exception):
    """The run cannot start as asked; the message says what to change."""


def _as_map(value: Any) -> Dict[Any, Any] | None:
    """``value`` when it is a mapping (``_plain`` checks that its keys are text), else None."""
    return cast(Dict[Any, Any], value) if isinstance(value, dict) else None


def _plain(value: Any, where: str) -> None:
    """Only what plain YAML holds: maps with text keys, lists, text, numbers, booleans."""
    place = where or "the top level"
    mapping = _as_map(value)
    if mapping is not None:
        for key, item in mapping.items():
            if not isinstance(key, str):
                raise TrainRefused(f"the config key {key!r} at {place} is not text")
            _plain(item, f"{where}.{key}" if where else key)
    elif isinstance(value, list):
        for item in cast(List[Any], value):
            _plain(item, where)
    elif value is not None and not isinstance(value, (str, bool, int, float)):
        raise TrainRefused(
            f"the config holds a value at {place} that is not text, a number, true or false, "
            "a list or a map (for example a date, or a tuple or numpy value as in a "
            "config.yaml that a training run dumped). Quote it as text if it is yours, or give "
            "the hand-written YAML file the model is trained from"
        )


def _unshared(value: Any) -> Any:
    """A copy in which no map or list appears twice: a YAML alias of a map or a list becomes
    a copy of its own, so an override changes only the place it names."""
    mapping = _as_map(value)
    if mapping is not None:
        return {key: _unshared(item) for key, item in mapping.items()}
    if isinstance(value, list):
        return [_unshared(item) for item in cast(List[Any], value)]
    return value


def read_config(path: str) -> dict[Any, Any]:
    """The user's training config as plain data, or a refusal that names the reason."""
    import yaml

    safe = importlib.import_module("opencood_config")
    try:
        with open(path, "rb") as handle:
            config = _as_map(yaml.load(handle, Loader=safe.CheckpointConfigLoader))  # noqa: S506
    except safe.ConfigRefused as error:
        raise TrainRefused(f"the config {error}") from None
    except (OSError, yaml.YAMLError) as error:
        raise TrainRefused(f"the config {path} cannot be read: {error}") from None
    if config is None or _as_map(config.get("train_params")) is None:
        raise TrainRefused(
            f"{path} is not an OpenCOOD training config: it has no train_params section"
        )
    try:
        _plain(config, "")
        config = cast(Dict[Any, Any], _unshared(config))
    except RecursionError:
        raise TrainRefused(
            "the config holds a value that contains itself through a YAML alias; write that "
            "value out without the alias"
        ) from None
    if "yaml_parser" in config:
        # The installation evaluates this value, so it may only be what the safe reader
        # accepts as a parser: the bare name of a load_<name>_params function.
        name = str(config["yaml_parser"]).strip()
        if not isinstance(config["yaml_parser"], str) or not PARSER_NAME.fullmatch(name):
            raise TrainRefused(
                f"the config names yaml_parser {config['yaml_parser']!r}, which is not the "
                "bare name of a load_<name>_params function"
            )
        config["yaml_parser"] = name
    return config


def apply_override(config: dict[Any, Any], item: str) -> None:
    """``section.key=value``: the key must exist and hold a number or a boolean, and the new
    value must be of that kind. It changes that one key; a value the file repeats elsewhere
    through a YAML anchor keeps the file's value."""
    key, _, text = item.partition("=")
    parts = key.split(".")
    if parts[0] not in OVERRIDE_SECTIONS or len(parts) < 2:
        allowed = ", ".join(OVERRIDE_SECTIONS)
        raise TrainRefused(
            f"the override {key} is outside the sections a run may change ({allowed})"
        )
    node: Dict[Any, Any] | None = config
    for part in parts[:-1]:
        node = _as_map(node.get(part)) if node is not None else None
    if node is None or parts[-1] not in node:
        raise TrainRefused(
            f"the override {key} names a key the config does not have; an override changes a "
            "value the config already sets"
        )
    old = node[parts[-1]]
    lowered = text.lower()
    if isinstance(old, bool) and lowered in ("true", "false"):
        node[parts[-1]] = lowered == "true"
    elif isinstance(old, int) and not isinstance(old, bool) and _INTEGER.fullmatch(text):
        node[parts[-1]] = int(text)
    elif isinstance(old, float) and lowered not in ("true", "false"):
        try:
            node[parts[-1]] = float(text)
        except ValueError:
            raise TrainRefused(f"the override {key}={text} is not a number") from None
    else:
        raise TrainRefused(
            f"the override {key}={text} does not fit the config's value {old!r}: a whole "
            "number stays a whole number, a decimal a number, true or false a boolean, and "
            "nothing else can be overridden"
        )


def held_epochs(run_dir: str) -> list[int]:
    """Epoch numbers of the checkpoint files directly inside the run folder, ascending."""
    found: list[int] = []
    for name in os.listdir(run_dir):
        match = CHECKPOINT.fullmatch(name)
        if match is not None:
            found.append(int(match.group(1)))
    return sorted(found)


def prepare_resume(run_dir: str, resume_from: str | None, trust_pickle: bool, epochs: int) -> int:
    """Make the run folder one the installation continues from the wanted checkpoint, and
    return that checkpoint's epoch (0 for a new training). A checkpoint from elsewhere is
    copied in only after every check has passed."""
    if os.path.exists(os.path.join(run_dir, FINISHED_MARKER)):
        raise TrainRefused(
            f"the run folder holds {FINISHED_MARKER}, which OpenCOOD treats as a finished "
            "training: it would train nothing. Move that file out of the run folder"
        )
    for name in sorted(os.listdir(run_dir)):
        if fnmatch.fnmatchcase(name, SEARCHED) and CHECKPOINT.fullmatch(name) is None:
            raise TrainRefused(
                f"the run folder holds {name}, which is not a net_epoch<N>.pth checkpoint of "
                f"a run but matches {SEARCHED}, the pattern OpenCOOD searches for the newest "
                "checkpoint: it would continue from that file or fail on it. Move it out of "
                "the run folder"
            )
    held = held_epochs(run_dir)
    if resume_from is None:
        if held:
            raise TrainRefused(
                f"the run folder already holds checkpoints (up to epoch {held[-1]}); OpenCOOD "
                "would continue from the newest one. Pass --resume-from to say so, or choose "
                "a new run id"
            )
        return 0
    match = CHECKPOINT.fullmatch(os.path.basename(resume_from))
    if match is None or not os.path.isfile(resume_from):
        raise TrainRefused(f"--resume-from {resume_from} is not an existing net_epoch<N>.pth file")
    if not trust_pickle:
        raise TrainRefused(
            "resuming makes OpenCOOD load the checkpoint with its own loader, which unpickles "
            "the file and can run code from it. If you trust this file, add "
            "--option trust_checkpoint_pickle=true"
        )
    epoch = int(match.group(1))
    if epoch >= epochs:
        raise TrainRefused(
            f"the checkpoint is of epoch {epoch} and the limit is {epochs} epoch(s), so there "
            "is nothing left to train. Pass a larger --epochs (it counts all epochs, finished "
            "ones included)"
        )
    inside = os.path.realpath(os.path.dirname(resume_from)) == os.path.realpath(run_dir)
    if inside and held[-1] != epoch:
        raise TrainRefused(
            f"the run folder also holds a later checkpoint (epoch {held[-1]}), and OpenCOOD "
            "continues from the newest file in the folder. Resume from that one, or continue "
            f"epoch {epoch} as a new run: the same command with another run id"
        )
    if not inside:
        if held:
            raise TrainRefused(
                f"the run folder already holds checkpoints of its own (up to epoch {held[-1]}); "
                "resume from one of those, or choose a new run id for a run that starts from "
                f"{resume_from}"
            )
        shutil.copyfile(resume_from, os.path.join(run_dir, os.path.basename(resume_from)))
    return epoch


def check_counts(config: dict[Any, Any]) -> int:
    """The epoch limit of the config, after refusing counts below 1: OpenCOOD batches with
    one and divides by the two others, which fails only after the first epoch has trained."""
    params = config["train_params"]
    epochs = params.get("epoches")
    if isinstance(epochs, bool) or not isinstance(epochs, int) or epochs < 1:
        raise TrainRefused(
            f"the config's train_params.epoches is {epochs!r}; pass --epochs N or set a whole "
            "number of at least 1 in the config"
        )
    for name in ("batch_size", "save_freq", "eval_freq"):
        value = params.get(name)
        if isinstance(value, (int, float)) and value < 1:
            raise TrainRefused(
                f"the config's train_params.{name} is {value!r} and OpenCOOD needs at least 1 "
                f"there; pass --override train_params.{name}=N or change the config"
            )
    return epochs


def prepare(args: argparse.Namespace) -> str:
    """Check everything, then write ``<run folder>/config.yaml``; returns its path."""
    import yaml

    if not os.path.isdir(args.run_dir):
        raise TrainRefused(f"the run folder {args.run_dir} does not exist")
    config = read_config(args.config)
    config["root_dir"] = args.train_root
    config["validate_dir"] = args.validate_root
    if args.epochs is not None:
        config["train_params"]["epoches"] = args.epochs
    for item in args.override:
        apply_override(config, item)
    epochs = check_counts(config)
    prepare_resume(args.run_dir, args.resume_from, args.trust_pickle == "true", epochs)
    target = os.path.join(args.run_dir, CONFIG_NAME)
    with open(target + ".tmp", "w", encoding="utf-8") as handle:
        yaml.safe_dump(config, handle)
    os.replace(target + ".tmp", target)
    return target


def seed_everything(seed: int) -> None:
    """Seed Python's, NumPy's and torch's generators. It makes runs comparable, not
    identical: data-loader workers and GPU kernels keep their own order."""
    random.seed(seed)
    importlib.import_module("numpy").random.seed(seed)
    try:
        torch = importlib.import_module("torch")
    except ImportError:
        print(PREFIX + "torch is not importable here; only Python and NumPy were seeded")
        return
    torch.manual_seed(seed)


def start_training(config_path: str, run_dir: str) -> None:
    """Run the installation's training module as its command line would."""
    for name in DISTRIBUTED_ENV:
        os.environ.pop(name, None)
    sys.argv = [TRAIN_MODULE, "--hypes_yaml", config_path, "--model_dir", run_dir]
    runpy.run_module(TRAIN_MODULE, run_name="__main__", alter_sys=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start an OpenCOOD training in a run folder.")
    parser.add_argument("--model", required=True)
    parser.add_argument("--trust-pickle", default="false")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--train-root", required=True)
    parser.add_argument("--validate-root", required=True)
    parser.add_argument("--epochs", type=int, default=None)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--override", action="append", default=[])
    parser.add_argument("--resume-from", default=None)
    # The model's code_dir, code_package and code_build options: training cannot honour
    # them, so a value is refused instead of training other code than the one asked for.
    parser.add_argument("--code-dir", default="")
    parser.add_argument("--code-package", default="")
    parser.add_argument("--code-build", default="false")
    args = parser.parse_args(argv)
    given = [name for name in ("code_dir", "code_package") if getattr(args, name)]
    if args.code_build != "false":
        given.append("code_build")
    if given:
        named = " and ".join(f"--option {name}" for name in given)
        print(
            f"{PREFIX}not started: the options code_dir and code_package choose the model "
            "code of model run only, and code_build its compiled modules. Training always "
            f"starts {TRAIN_MODULE} of the opencood package installed in the environment of "
            "--plugin-python, so it would not train the code you named. Leave "
            f"{named} out of model train.",
            file=sys.stderr,
        )
        return 2
    try:
        config_path = prepare(args)
    except TrainRefused as error:
        print(f"{PREFIX}not started: {error}.", file=sys.stderr)
        return 2
    if args.seed is not None:
        seed_everything(args.seed)
    print(f"{PREFIX}model key {args.model}; starting {TRAIN_MODULE} in {args.run_dir}")
    sys.stdout.flush()
    start_training(config_path, args.run_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
