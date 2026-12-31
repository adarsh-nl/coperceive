# SPDX-License-Identifier: Apache-2.0
"""Write the job spec of an app job, and the listing of the scene files it reads.

The desktop app (src-tauri/src/job_spec.rs) runs this text on the login node with the run's
own python, in the step that makes the log folder before the job is submitted. The request
comes on stdin as JSON. The two files lie where ``coperceive model run --slurm`` puts its own,
in ``.slurm`` under the run's output folder, and the listing is made by the same functions.

The format is checked by this coperceive before anything is written, each file is moved into
place whole, and the job spec comes last, so one that is there has its listing beside it. It is
written only while ``<id>.job.json.step`` still names this submission: the app removes that file
when it gives the submission up, and this step may still be running then. The answer is one
line: ``JOB_SPEC=ok``, or ``JOB_SPEC_NOTE=`` and the reason. Nothing here can stop the submission.
"""

import json
import sys
from pathlib import Path
from typing import Any


def write(asked: dict[str, Any]) -> None:
    from coperceive.models.batch import RunOptions, select_agents
    from coperceive.models.slurm import (
        model_closure,
        plan_scenes,
        staged_files,
        write_text_atomic,
    )
    from coperceive.models.spec import load_manifest
    from coperceive.repro.experiment import JobSpec

    job = JobSpec.from_json(json.loads(asked["text"]))
    if job.model is None:
        raise ValueError("the job spec names no model")
    manifest = load_manifest(Path(asked["manifest"]))
    raw_root = Path(asked["raw"]) if asked["raw"] else None
    scenes = plan_scenes(Path(asked["scenes"]), job.scene_ids)
    scene_files: set[str] = set()
    raw_files: set[str] = set()
    for member in model_closure(manifest, manifest.models[job.model], RunOptions()):
        agents = {name: select_agents(scene, member, None) for name, scene in scenes.items()}
        found, raw = staged_files(
            Path(asked["scenes"]), scenes, member, raw_root=raw_root, agent_ids=agents
        )
        scene_files.update(found)
        raw_files.update(raw)
    out = Path(asked["out"])
    out.parent.mkdir(parents=True, exist_ok=True)
    for folder in (out, out / ".slurm"):
        folder.mkdir(mode=0o700, exist_ok=True)
    texts = [("scenes.txt", scene_files)] + ([("raw.txt", raw_files)] if raw_files else [])
    for suffix, names in texts:
        lines = "".join(f"{name}\n" for name in sorted(names))
        write_text_atomic(out / ".slurm" / f"{job.run_id}.{suffix}", lines)
    step = out / ".slurm" / f"{job.run_id}.job.json.step"
    if not step.is_file() or step.read_text(encoding="utf-8") != asked["step"]:
        raise RuntimeError("this submission was given up before the job spec was written")
    write_text_atomic(out / ".slurm" / f"{job.run_id}.job.json", asked["text"])


def main() -> None:
    try:
        write(json.loads(sys.stdin.buffer.read().decode("utf-8")))
    except Exception as error:
        reason = " ".join(f"{type(error).__name__}: {error}".split())
        print("JOB_SPEC_NOTE=" + reason.encode("ascii", "backslashreplace").decode("ascii"))
    else:
        print("JOB_SPEC=ok")


if __name__ == "__main__":
    main()
