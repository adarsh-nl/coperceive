# SPDX-License-Identifier: Apache-2.0
"""The fake training entry of the tests: it prints step and validation lines of an invented
form, writes one checkpoint file per epoch named as ``train.writes.checkpoints`` of
``tests/fake_trainer/model.yaml`` says (``ckpt-<epoch>.bin``), and trains nothing.

Invented for these tests; it imitates no real project. Standard library only. The config
file is ``key=value`` lines: ``iterations`` per epoch, and ``scores``, one validation score
per epoch, comma separated. ``--mode`` injects a fault:

- ``refuse``: exit 2 with a message before anything is trained or written as a checkpoint;
- ``fail``: exit 7 after the first epoch of this invocation;
- ``kill-self``: end this process with SIGKILL after the first step;
- ``cut``: end the log with half a line (no line end) after the last epoch;
- ``carriage``: end every step line with a carriage return instead of a line end;
- ``signal-parent``: send SIGTERM to the parent after the first step, then wait;
- ``wait``: wait 60 s after each step, so that a test can stop it during the first wait;
- ``slow-stop``: as ``wait``, but on SIGTERM print a line and end only once the test has put
  the file ``let-go`` into the run folder.

It also writes ``argv.json``, ``env.json`` (the names of its environment variables) and
``data.json`` (the entries of the training folder and whether each is a link) into the run
folder, so a test can see what the parent passed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import time
from pathlib import Path
from types import FrameType


def _settings(path: Path) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if line)
    return {key.strip(): value.strip() for key, value in pairs}


def _end_slowly(run_dir: Path) -> None:
    """On SIGTERM: say so in the log, wait for the file ``let-go``, then end by that signal."""

    def stop(signum: int, _frame: FrameType | None) -> None:
        os.write(1, b"fake trainer: stopping\n")
        deadline = time.monotonic() + 60
        while not (run_dir / "let-go").exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    signal.signal(signal.SIGTERM, stop)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--mode", default="")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--train-root", required=True)
    parser.add_argument("--validate-root", required=True)
    parser.add_argument("--epochs", type=int, default=2)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--override", action="append", default=[])
    parser.add_argument("--resume-from", default=None)
    args = parser.parse_args()
    run_dir = Path(args.run_dir)
    (run_dir / "argv.json").write_text(json.dumps(sys.argv), encoding="utf-8")
    (run_dir / "env.json").write_text(json.dumps(sorted(os.environ)), encoding="utf-8")
    data = {item.name: item.is_symlink() for item in Path(args.train_root).iterdir()}
    (run_dir / "data.json").write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    if args.mode == "refuse":
        print("fake trainer: refusing as asked", flush=True)
        return 2
    if args.mode == "slow-stop":
        _end_slowly(run_dir)
    settings = _settings(Path(args.config))
    iterations = int(settings.get("iterations", "3"))
    scores = [text for text in settings.get("scores", "").split(",") if text]
    done = 0
    if args.resume_from:
        found = re.fullmatch(r"ckpt-([0-9]+)\.bin", Path(args.resume_from).name)
        if found is None:
            print("fake trainer: not a checkpoint of mine", flush=True)
            return 2
        done = int(found.group(1))
        print(f"resumed after epoch {done}", flush=True)
    end = "\r" if args.mode == "carriage" else "\n"
    for epoch in range(done + 1, args.epochs + 1):
        for step in range(1, iterations + 1):
            loss = round(1.0 / (epoch * 10 + step), 6)
            sys.stdout.write(
                f"step epoch={epoch} it={step}/{iterations} loss={loss} aux_term={loss / 2}{end}"
            )
            sys.stdout.flush()
            if args.mode == "kill-self":
                os.kill(os.getpid(), signal.SIGKILL)
            if args.mode == "signal-parent":
                os.kill(os.getppid(), signal.SIGTERM)
                time.sleep(60)
            if args.mode in ("wait", "slow-stop"):
                time.sleep(60)
        (run_dir / f"ckpt-{epoch}.bin").write_bytes(b"x" * (10 * epoch))
        score = scores[epoch - 1] if epoch <= len(scores) else None
        if score is not None:
            print(f"validated epoch={epoch} score={score}", flush=True)
        if args.mode == "fail":
            print("fake trainer: failing as asked", flush=True)
            return 7
    if args.mode == "cut":
        sys.stdout.write("step epoch=99 it=1/3 loss=0.1")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
