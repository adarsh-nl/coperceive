# SPDX-License-Identifier: Apache-2.0
"""``coperceive export paper --capsules``: the capsule of each run of the tables in the zip,
its mark in the LaTeX, and the refusal of a capsule that belongs to other numbers.

The runs are synthetic: one of the fake plugin with a capsule written by ``coperceive repro
export --capsule``, and one of plain boxes that can only have a version 1 repro card. Its
run id holds the characters LaTeX gives a meaning to.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from coperceive.app.server import create_app
from coperceive.bundle.export import BundleExportRequest, export_bundle
from coperceive.bundle.open import open_bundle
from coperceive.cli import main
from coperceive.evaluation.predictions import write_run
from coperceive.paper_capsules import (
    CapsuleAddressError,
    PackedCapsule,
    TableCapsules,
    capsule_file,
    check_base_address,
)
from coperceive.paper_export import (
    PaperAddressError,
    PaperInputs,
    PaperOptions,
    comparison_tex,
    export_paper,
    metrics_tex,
)
from coperceive.paper_tex import tex_code, tex_line, tex_url
from coperceive.repro.export import card_text
from coperceive.repro.run_capsule import make_command, read_run_capsule, read_run_document
from fastapi.testclient import TestClient

from tests.contribution_fixture import CLEAN, RUNS, SCENE, write_set
from tests.cooperative import cooperative_scene
from tests.eval_fixture import synthetic_predictions
from tests.latex_check import problems
from tests.test_paper_export import _METRICS  # pyright: ignore[reportPrivateUsage]
from tests.test_run_capsule_route import (
    MODEL_RUN,
    fixed_runtime_markers,  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
    model_run,  # noqa: F401  # pyright: ignore[reportUnusedImport] - fixture
)

HOSTILE_RUN = "50%_b #1{x}~^$&"
STAMP = "2026-12-01T00:00:00Z"
ADDRESS = "https://example.org/a_b/50%25/~lab"
MARKED = ("tables/metrics.tex", "tables/comparison.tex", "tables/breakdowns.tex")
FIGURES = {f"figures/{name}.{kind}" for name in ("pr", "breakdown") for kind in ("pdf", "svg")}
EXTRA = {"manifest.json", "notes.txt", "README.txt"}
BIN_AP = (
    "the AP of a bin is in no capsule, so only the counts of true positives, misses and false "
    "positives behind it were compared"
)
WITH = PaperOptions(capsules=True)
LINKED = PaperOptions(capsules=True, capsule_base_url=ADDRESS)


@dataclass(frozen=True)
class Study:
    """Two scored runs of one scene and their comparison."""

    root: Path

    @property
    def scenes(self) -> Path:
        return self.root / "scenes"

    @property
    def predictions(self) -> Path:
        return self.root / "predictions"

    def capsule(self, run_id: str = MODEL_RUN) -> Path:
        return self.predictions / run_id / "capsule.json"

    def inputs(self) -> PaperInputs:
        run = self.predictions / MODEL_RUN
        return PaperInputs(
            run_id=MODEL_RUN, predictions_root=self.predictions, compare_path=run / "compare.json"
        )


@dataclass(frozen=True)
class Zip:
    files: dict[str, bytes]

    @property
    def manifest(self) -> Any:
        return json.loads(self.files["manifest.json"])

    def text(self, name: str) -> str:
        return self.files[name].decode("utf-8")


def _main_ok(argv: list[str]) -> None:
    try:
        main(argv)
    except SystemExit as exc:
        assert not exc.code, argv


def _folders(study: Study) -> list[str]:
    return ["--root", str(study.scenes), "--predictions", str(study.predictions)]


def _write_card(study: Study, run_id: str, *more: str) -> None:
    out = str(study.capsule(run_id))
    _main_ok(["repro", "export", run_id, *more, *_folders(study), "--out", out])


@pytest.fixture
def study(
    model_run: Path,  # noqa: F811 - the imported fixture
    tmp_path: Path,
) -> Study:
    """Both runs scored and compared; the first has its capsule, the second has none."""
    made = Study(tmp_path / "study")
    shutil.copytree(model_run, made.root)
    (made.scenes / "coop" / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    scene = replace(cooperative_scene(), scene_id="coop")
    meta, boxes = synthetic_predictions(scene)
    write_run(made.predictions, HOSTILE_RUN, replace(meta, run_id=HOSTILE_RUN), boxes)
    _main_ok(["eval", "run", HOSTILE_RUN, *_folders(made)])
    compare = str(made.predictions / MODEL_RUN / "compare.json")
    runs = [MODEL_RUN, HOSTILE_RUN]
    _main_ok(["eval", "compare", *runs, "--by", "distance", "--json", compare, *_folders(made)])
    _write_card(made, MODEL_RUN, "--capsule")
    return made


def _read(path: Path) -> Zip:
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        return Zip({name: archive.read(name) for name in archive.namelist()})


def _export(study: Study, options: PaperOptions) -> Zip:
    dest = study.root / "out" / "paper.zip"
    manifest = export_paper(dest, options, study.inputs(), created_utc=STAMP)
    found = _read(dest)
    assert found.manifest == manifest
    assert manifest["files"] == sorted(found.files)
    return found


# --- without the option -----------------------------------------------------------------


def test_without_the_option_the_comparison_table_is_what_it_was() -> None:
    """The text the export wrote before capsules, a run id in the header as it is."""
    document = {
        "outputs": [
            {
                "agent_id": "vehicle",
                "source": "fused",
                "breakdowns": {
                    "distance": [
                        {
                            "bin": "0-30m",
                            "runs": {
                                "det_a": {"ap": {"0.5": {"mean": 0.5}}, "n_objects": 4},
                                "det_b": {"ap": {"0.5": {"mean": 0.75}}, "n_objects": 5},
                            },
                        }
                    ]
                },
            }
        ],
    }
    preamble = (
        "% coperceive paper export. Load booktabs and siunitx.\n"
        "% Bold values need \\sisetup{detect-weight=true,detect-inline-weight=math}.\n"
    )
    score = " S[table-format=1.3,detect-weight]"
    assert comparison_tex(document, PaperOptions()) == (
        preamble
        + "% comparison breakdowns\n\n"
        + preamble
        + "\\begin{table}\n\\centering\n"
        + "\\caption{vehicle fused by distance. protocol not recorded.}\n"
        + "\\begin{tabular}{l"
        + score * 2
        + " S[table-format=4.0]" * 2
        + "}\n\\toprule\n"
        + "{Bin} & {det_a AP@0.5 (BEV)} & {det_b AP@0.5 (BEV)} & {det_a objects} & "
        + "{det_b objects} \\\\\n\\midrule\n"
        + "{0-30m} & 0.500 & \\bfseries 0.750 & 4 & 5 \\\\\n"
        + "\\bottomrule\n\\end{tabular}\n\\end{table}\n"
    )


def test_without_the_option_the_zip_says_nothing_of_a_capsule(study: Study) -> None:
    """The same members with the same bytes whether or not the run has a capsule, the
    manifest's keys and the README as they were."""
    beside = _export(study, PaperOptions())
    study.capsule().unlink()
    alone = _export(study, PaperOptions())
    assert beside.files == alone.files
    assert set(alone.files) == {*MARKED, "tables/failures.tex", *FIGURES, *EXTRA}
    assert list(alone.manifest) == [
        *("format", "format_version", "created_utc", "run_ids", "repro_card_ids"),
        *("inputs", "notes", "files"),
    ]
    assert alone.manifest["format_version"] == 1
    assert alone.text("README.txt") == (
        "coperceive paper export\n"
        "Drop tables/*.tex into an Overleaf project that loads booktabs and siunitx.\n"
        "Figures are PDF and SVG and share one colour-blind-safe palette.\n"
        "manifest.json lists the repro card ids for the numbers in this zip.\n"
        "notes.txt says which pieces were left out.\n"
    )
    for name, data in alone.files.items():
        assert b"apsule" not in data, name


def test_the_option_changes_only_the_tables_it_marks(study: Study) -> None:
    before = _export(study, PaperOptions())
    after = _export(study, WITH)
    changed = {*MARKED, *EXTRA}
    assert {name for name in before.files if before.files[name] != after.files[name]} == changed
    assert set(after.files) - set(before.files) == {f"capsules/run-{MODEL_RUN}.json"}


# --- with the option --------------------------------------------------------------------


def test_the_capsule_is_in_the_zip_byte_for_byte_and_in_the_manifest(study: Study) -> None:
    # Bytes a JSON writer would not produce again: the copy must not be a new rendering.
    data = study.capsule().read_bytes() + b"\n \n"
    study.capsule().write_bytes(data)
    zipped = _export(study, WITH)
    name = f"capsules/run-{MODEL_RUN}.json"
    assert zipped.files[name] == data
    card = json.loads(data)
    assert zipped.manifest["capsules"] == {
        "base_url": None,
        "linked": [
            {
                "run_id": MODEL_RUN,
                "tables": list(MARKED),
                "file": name,
                "card_id": card["id"],
                "schema_version": 2,
                "sha256": hashlib.sha256(data).hexdigest(),
                "size_bytes": len(data),
                "compared": {
                    MARKED[0]: ["run_id", "evaluation", "scores"],
                    MARKED[1]: ["run_id", "protocol", "counts"],
                    MARKED[2]: ["run_id", "protocol", "counts"],
                },
                "not_compared": {MARKED[1]: BIN_AP, MARKED[2]: BIN_AP},
            }
        ],
        "not_linked": [
            {
                "run_id": HOSTILE_RUN,
                "tables": list(MARKED[1:]),
                "state": "missing",
                "reason": "the run folder has no capsule.json; the run was not made by coperceive "
                "model run, so it can have only a version 1 repro card",
                "command": make_command(HOSTILE_RUN, "no_provenance"),
            }
        ],
    }
    assert zipped.manifest["repro_card_ids"] == [card["id"]]
    assert zipped.manifest["inputs"]["repro_cards"] == "present"
    assert "No repro card was provided" not in zipped.text("notes.txt")
    assert (
        f"The capsule of run {MODEL_RUN} is linked in {MARKED[1]} and {MARKED[2]}, but not every "
        f"number there was compared with it: {BIN_AP}." in zipped.manifest["notes"]
    )
    assert "read each file before you publish it" in zipped.text("README.txt")


def test_every_row_of_the_metrics_table_has_the_mark_and_bold_values_stay(study: Study) -> None:
    plain = _export(study, PaperOptions()).text("tables/metrics.tex")
    marked = _export(study, WITH).text("tables/metrics.tex")
    card = json.loads(study.capsule().read_text(encoding="utf-8"))["id"]
    mark = f" & {{\\texttt{{{card}}}}} \\\\"
    rows = [line for line in marked.split("\n") if line.endswith(mark)]
    assert rows and [row.removesuffix(mark) + " \\\\" for row in rows] == [
        line for line in plain.split("\n") if re.match(r"\{coop\} & ", line)
    ]
    assert "{Capsule} \\\\" in marked
    digest = hashlib.sha256(study.capsule().read_bytes()).hexdigest()
    legend = marked[marked.index("\\end{tabular}") :].replace("\\allowbreak{}", "")
    assert f"\\texttt{{{card}}}: run \\texttt{{{MODEL_RUN}}}, file " in legend
    assert f"\\texttt{{capsules/run-{MODEL_RUN}.json}}" in legend and digest in legend
    assert "hyperref" not in marked and "\\href" not in marked
    assert problems(marked) == []


def test_a_bold_best_value_keeps_its_bold() -> None:
    packed = PackedCapsule("det-a", "capsules/run-det-a.json", "card-0123456789ab", 2, "0", b"")
    text = metrics_tex([_METRICS], WITH, TableCapsules({"det-a": packed}, ADDRESS))
    plain = metrics_tex([_METRICS], PaperOptions())
    assert text.count("\\bfseries") == plain.count("\\bfseries") == 3
    assert problems(text) == [] and problems(plain) == []


def test_a_base_address_makes_the_mark_a_link(study: Study) -> None:
    """The link is the address, the capsules folder and the file; hyperref is named in a
    comment at the top of each file with a link."""
    zipped = _export(study, LINKED)
    card = json.loads(study.capsule().read_text(encoding="utf-8"))["id"]
    href = (
        "{\\href{https://example.org/a\\_b/50\\%25/\\~lab/capsules/run-"
        f"{MODEL_RUN}.json}}{{\\texttt{{{card}}}}}}}"
    )
    for name in MARKED:
        text = zipped.text(name)
        assert href in text, name
        assert "% The ids are links. Load hyperref too." in text.split("\\begin{table}")[0], name
        assert problems(text) == [], name
    assert zipped.manifest["capsules"]["base_url"] == ADDRESS
    assert f"capsules/run-{MODEL_RUN}.json" in zipped.files


def test_the_comparison_marks_each_runs_column(study: Study) -> None:
    """The runs of a breakdown are its columns, so the marks are a last row under them. A
    run without a capsule has the dash a missing value has, and run ids are escaped."""
    text = _export(study, WITH).text("tables/comparison.tex")
    card = json.loads(study.capsule().read_text(encoding="utf-8"))["id"]
    foot = f"\\midrule\nCapsule & {{\\texttt{{{card}}}}} & {{---}} & {{}} & {{}} \\\\\n\\bottomrule"
    assert text.count("\\begin{table}") == text.count(foot) > 0
    assert tex_line(HOSTILE_RUN) in text and HOSTILE_RUN not in text
    assert problems(text) == []
    _write_card(study, HOSTILE_RUN)
    both = _export(study, WITH)
    card_1 = json.loads(study.capsule(HOSTILE_RUN).read_text(encoding="utf-8"))["id"]
    assert (
        f"Capsule & {{\\texttt{{{card}}}}} & {{\\texttt{{{card_1}}}}} & {{}} & {{}} \\\\"
        in both.text("tables/comparison.tex")
    )
    assert problems(both.text("tables/comparison.tex")) == []


def test_a_version_1_card_is_packed_and_says_what_it_is(study: Study) -> None:
    _write_card(study, HOSTILE_RUN)
    zipped = _export(study, WITH)
    entry = zipped.manifest["capsules"]["linked"][1]
    assert (entry["run_id"], entry["schema_version"]) == (HOSTILE_RUN, 1)
    assert zipped.files[entry["file"]] == study.capsule(HOSTILE_RUN).read_bytes()
    assert set(entry["compared"]) == set(MARKED[1:])
    assert entry["compared"][MARKED[1]] == ["run_id", "protocol", "counts"]
    assert "(repro card, version 1)" in zipped.text("tables/comparison.tex")
    assert "(repro card, version 1)" not in zipped.text("tables/metrics.tex")


def test_no_capsule_at_all_leaves_the_numbers_and_names_the_command(study: Study) -> None:
    before = _export(study, PaperOptions())
    study.capsule().unlink()
    zipped = _export(study, LINKED)
    assert zipped.files["tables/metrics.tex"] == before.files["tables/metrics.tex"]
    assert zipped.manifest["capsules"]["linked"] == []
    said = read_run_capsule(study.predictions, MODEL_RUN)
    assert (
        f"No capsule for run {MODEL_RUN} in {' and '.join(MARKED)}: the run folder has no "
        f"capsule.json. This writes one: {said['command']}" in zipped.manifest["notes"]
    )
    assert not [name for name in zipped.files if name.startswith("capsules/")]


# --- a capsule of other numbers ---------------------------------------------------------


def _edit(path: Path, change: Callable[[Any], None]) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def _left_out(zipped: Zip, tables: tuple[str, ...] = MARKED, run_id: str = MODEL_RUN) -> str:
    """The reason a run's capsule is not in ``tables``; none of them names it in a legend."""
    entries = [
        item for item in zipped.manifest["capsules"]["not_linked"] if item["run_id"] == run_id
    ]
    assert [item["tables"] for item in entries] == [list(tables)]
    for name in tables:
        assert f"run {tex_code(run_id)}" not in zipped.text(name), name
        if run_id == MODEL_RUN:
            assert "card-" not in zipped.text(name), name
    reason = str(entries[0]["reason"])
    listed = " and ".join(tables)
    said = f"The capsule was left out for run {run_id} in {listed}: {reason}."
    assert said in zipped.manifest["notes"]
    return reason


def _count(document: Any) -> None:
    document["outputs"][0]["totals"]["predictions"] += 1


def _printed_ap(document: Any) -> None:
    """Only the AP that the table prints: the counts and the match file stay."""
    document["outputs"][0]["ap"]["0.5"]["mean"] = 0.123


def _threshold(document: Any) -> None:
    document["config"]["max_time_offset_us"] = 1


def _preset(document: Any) -> None:
    document["preset"] = {"id": "other-preset", "sha256": "0" * 64}


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (_count, "its scores are not the scores in the run folder. Either the run was scored"),
        (_printed_ap, "the precision, recall or AP in the run folder's metrics.json is not what"),
        (_threshold, "the table's results were scored under another evaluation config or preset"),
        (_preset, "the table's results were scored under another evaluation config or preset"),
    ],
    ids=["counts", "printed AP", "config", "preset"],
)
def test_a_capsule_of_other_numbers_is_left_out_with_the_reason(
    study: Study, change: Callable[[Any], None], said: str
) -> None:
    _edit(study.predictions / MODEL_RUN / "coop" / "metrics.json", change)
    zipped = _export(study, WITH)
    assert _left_out(zipped).startswith(said)
    assert str(study.root) not in zipped.text("manifest.json") + zipped.text("notes.txt")
    assert not [name for name in zipped.files if name.startswith("capsules/")]


def test_a_version_1_card_of_other_scores_is_left_out(study: Study) -> None:
    study.capsule().unlink()
    _write_card(study, MODEL_RUN)
    assert _export(study, WITH).manifest["capsules"]["linked"][0]["schema_version"] == 1
    _edit(study.predictions / MODEL_RUN / "coop" / "metrics.json", _count)
    reason = _left_out(_export(study, WITH))
    assert reason.startswith("its scores of scene coop are not the scores in the table.")


OTHER_COUNTS = (
    "the comparison's counts of true positives, misses and false positives are not the capsule's"
)


def _other_thresholds(document: Any) -> None:
    document["thresholds"] = [0.31]


def _other_protocol(document: Any) -> None:
    document["protocol"]["ranking_scope"] = "another"


def _no_protocol(document: Any) -> None:
    """A comparison from before the rules were recorded, when they were the legacy ones."""
    del document["protocol"]


def _more_objects(document: Any) -> None:
    for output in document["outputs"]:
        for item in output["breakdowns"]["distance"]:
            item["runs"][MODEL_RUN]["n_objects"] += 100


def _other_preset(document: Any) -> None:
    presets = [{"id": "other-preset", "sha256": "0" * 64}]
    document["run_presets"] = [{"run": MODEL_RUN, "presets": presets}]


def _counted(document: Any) -> list[Any]:
    """The objects of the comparison that the first run was scored on."""
    return [
        item
        for item in document["objects"]
        if item["kind"] == "gt"
        and any(value["outcome"] != "ignored" for value in item["runs"].get(MODEL_RUN, {}).values())
    ]


def _another_outcome(document: Any) -> None:
    """One object that the run found is missed, or the other way round."""
    outcome = next(iter(_counted(document)[0]["runs"][MODEL_RUN].values()))
    outcome["outcome"] = {"tp": "fn", "fn": "tp"}[outcome["outcome"]]


def _another_false_positive(document: Any) -> None:
    first = document["outputs"][0]
    names = {"agent_id": first["agent_id"], "source": first["source"]}
    document["objects"].append({"kind": "fp", "run_id": MODEL_RUN, "runs": None, **names})


def _no_objects(document: Any) -> None:
    del document["objects"]


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (_other_thresholds, "the thresholds of the comparison are not the capsule's"),
        (_other_protocol, "the ranking scope of the comparison is not the capsule's"),
        (_no_protocol, "the ranking scope of the comparison is not the capsule's"),
        (_more_objects, "the comparison counts more objects than the capsule"),
        (_other_preset, "the evaluation preset of the comparison is not the capsule's"),
        (_another_outcome, OTHER_COUNTS),
        (_another_false_positive, OTHER_COUNTS),
        (_no_objects, "the comparison lists no objects to count and compare"),
    ],
    ids=[
        "thresholds",
        "protocol",
        "no protocol",
        "objects",
        "preset",
        "outcome",
        "false positive",
        "none",
    ],
)
def test_an_old_comparison_gets_no_mark_while_the_metrics_table_keeps_its_own(
    study: Study, change: Callable[[Any], None], said: str
) -> None:
    _edit(study.predictions / MODEL_RUN / "compare.json", change)
    zipped = _export(study, WITH)
    assert _left_out(zipped, MARKED[1:]).startswith(said)
    linked = zipped.manifest["capsules"]["linked"]
    assert [item["tables"] for item in linked] == [["tables/metrics.tex"]]
    assert linked[0]["card_id"] in zipped.text("tables/metrics.tex")


def test_a_comparison_from_before_the_run_was_predicted_again_gets_no_mark(study: Study) -> None:
    """The run has other boxes, is scored again under the same config and has a new card, and
    the comparison is the old one: only what it counts tells them apart. The box that is gone
    was a true positive, so one becomes a miss."""
    _write_card(study, HOSTILE_RUN)
    before = _export(study, WITH).manifest["capsules"]
    assert [item["run_id"] for item in before["linked"]] == [MODEL_RUN, HOSTILE_RUN]
    meta, boxes = synthetic_predictions(replace(cooperative_scene(), scene_id="coop"))
    write_run(
        study.predictions, HOSTILE_RUN, replace(meta, run_id=HOSTILE_RUN), boxes[1:], force=True
    )
    _main_ok(["eval", "run", HOSTILE_RUN, *_folders(study)])
    _write_card(study, HOSTILE_RUN)
    zipped = _export(study, WITH)
    assert _left_out(zipped, MARKED[1:], HOSTILE_RUN).startswith(OTHER_COUNTS)
    assert [item["run_id"] for item in zipped.manifest["capsules"]["linked"]] == [MODEL_RUN]


def test_a_comparison_from_before_the_run_had_a_preset_gets_no_mark(study: Study) -> None:
    """``compare.json`` leaves ``run_presets`` out when no run had a preset, so a capsule
    that names one is of other scores, also when every count is the same."""
    preset = ["--preset", "coperceive-default-v1"]
    _main_ok(["eval", "run", MODEL_RUN, *_folders(study), *preset])
    _write_card(study, MODEL_RUN, "--capsule")
    compare = json.loads((study.predictions / MODEL_RUN / "compare.json").read_text("utf-8"))
    assert "run_presets" not in compare
    zipped = _export(study, WITH)
    said = "the evaluation preset of the comparison is not the capsule's"
    assert _left_out(zipped, MARKED[1:]).startswith(said)
    assert zipped.manifest["capsules"]["linked"][0]["tables"] == [MARKED[0]]


def test_a_comparison_of_fewer_objects_is_linked_and_says_what_was_not_compared(
    study: Study,
) -> None:
    """``eval compare`` over some of the scenes: its counts can only be checked as limits."""

    def fewer(document: Any) -> None:
        document["objects"].remove(_counted(document)[0])

    _edit(study.predictions / MODEL_RUN / "compare.json", fewer)
    zipped = _export(study, WITH)
    entry = zipped.manifest["capsules"]["linked"][0]
    assert entry["tables"] == list(MARKED)
    assert entry["compared"][MARKED[1]] == ["run_id", "protocol"]
    assert entry["not_compared"][MARKED[1]].startswith("the comparison covers fewer objects")
    assert any("the comparison covers fewer objects" in note for note in zipped.manifest["notes"])


def test_a_refused_capsule_is_named_with_the_viewers_reason(study: Study) -> None:
    _edit(study.capsule(), lambda card: card["run"]["counts"].update(frames_run=41))
    problem = read_run_capsule(study.predictions, MODEL_RUN)["problem"]
    zipped = _export(study, WITH)
    assert _left_out(zipped) == str(problem).rstrip(".")
    states = {item["run_id"]: item["state"] for item in zipped.manifest["capsules"]["not_linked"]}
    assert states[MODEL_RUN] == "refused"


def test_a_path_inside_a_refused_capsule_stays_out_of_the_zip(study: Study) -> None:
    _edit(study.capsule(), lambda card: card.update(schema_version="/home/someone/secret"))
    _edit(study.capsule(), lambda card: card.update({"/home/someone/secret": 1}))
    zipped = _export(study, WITH)
    _left_out(zipped)
    assert b"someone" not in b"".join(zipped.files.values())


# --- an opened bundle -------------------------------------------------------------------


def test_an_opened_bundles_capsule_is_read_from_the_bundle(study: Study, tmp_path: Path) -> None:
    bundle = export_bundle(
        BundleExportRequest(
            run_id=MODEL_RUN,
            scenes_root=study.scenes,
            predictions_root=study.predictions,
            out=tmp_path / "run.cpbundle",
            capsule=True,
            created_utc=STAMP,
        )
    )
    opened = Study(open_bundle(bundle, data_root=tmp_path / "data").root)
    zipped = _export(opened, WITH)
    card = (opened.root / "repro" / "card.json").read_bytes()
    assert zipped.files[f"capsules/run-{MODEL_RUN}.json"] == card
    entry = zipped.manifest["capsules"]["linked"][0]
    assert entry["compared"] == {MARKED[0]: ["run_id", "evaluation"]}
    partly = "an opened bundle holds only part of the run's match files"
    assert entry["not_compared"] == {MARKED[0]: partly}
    assert (
        f"The capsule of run {MODEL_RUN} is linked in {MARKED[0]}, but not every number there "
        f"was compared with it: {partly}." in zipped.manifest["notes"]
    )
    _edit(opened.predictions / MODEL_RUN / "coop" / "metrics.json", _count)
    assert _left_out(_export(opened, WITH), MARKED[:1]).startswith("the bundle's counts are not")


# --- the command and the route ----------------------------------------------------------


def _cli(study: Study, out: Path, *more: str) -> None:
    main(
        [
            *("export", "paper", "--out", str(out), "--run", MODEL_RUN),
            *("--predictions", str(study.predictions), "--scenes", str(study.scenes), *more),
        ]
    )


def test_the_command_and_the_route_write_the_same_zip(
    study: Study, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("coperceive.paper_export._now", lambda: STAMP)
    out = study.root / "cli.zip"
    capsys.readouterr()
    _cli(study, out, "--capsules", "--capsule-base-url", ADDRESS + "/")
    said = capsys.readouterr().out
    assert f"No capsule for run {HOSTILE_RUN} in " in said
    assert make_command(HOSTILE_RUN, "no_provenance") in said
    client: Any = TestClient(
        create_app(root=study.scenes, token=None, predictions=study.predictions)
    )
    headers = {"X-Coperceive-Request": "1"}
    route = "/api/scenes/coop/export/paper"
    asked = {"run_id": MODEL_RUN, "capsules": True, "capsule_base_url": ADDRESS + "/"}
    answer = client.post(route, headers=headers, json=asked)
    assert answer.status_code == 200, answer.text
    by_route = _read(study.scenes / answer.json()["path"])
    assert by_route.files == _read(out).files
    assert answer.json()["capsules"] == by_route.manifest["capsules"]
    assert str(study.root) not in answer.text

    # Not asked for: the answer is what it was.
    plain = client.post(route, headers=headers, json={"run_id": MODEL_RUN})
    assert set(plain.json()) == {"path", "notes", "repro_card_ids"}
    _cli(study, out)
    assert _read(study.scenes / plain.json()["path"]).files == _read(out).files

    # A refused address names its field, and the command says the same words.
    bad = "https://someone:hunter2@example.org/x"
    refused = client.post(route, headers=headers, json={**asked, "capsule_base_url": bad})
    assert refused.status_code == 400
    assert refused.json()["field"] == "capsule_base_url"
    assert "hunter2" not in refused.text
    capsys.readouterr()
    with pytest.raises(SystemExit) as stop:
        _cli(study, out, "--capsules", "--capsule-base-url", bad)
    assert stop.value.code == 2
    assert capsys.readouterr().err.strip() == refused.json()["detail"]


def test_capsules_and_a_second_run_do_not_change_each_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two-run figures and the capsules in one export: the zip is what each option alone
    adds, and an export with one of them holds nothing of the other. A radius changes the
    two-run panels and nothing else, from the app and from the command."""
    monkeypatch.setattr("coperceive.paper_export._now", lambda: STAMP)
    root = tmp_path / "scenes"
    write_set(root, tmp_path / "contribution.csv")
    folders = ["--root", str(root), "--predictions", str(root / "predictions")]
    card = root / "predictions" / CLEAN / "capsule.json"
    _main_ok(["repro", "export", CLEAN, *folders, "--out", str(card)])
    client: Any = TestClient(create_app(root=root, token=None))
    frames = [{"scene_id": SCENE, "time_us": 0}]

    def export(**more: Any) -> Zip:
        asked = {"run_id": CLEAN, "qualitative": True, "frames": frames, **more}
        answer = client.post(
            f"/api/scenes/{SCENE}/export/paper",
            headers={"X-Coperceive-Request": "1"},
            json=asked,
        )
        assert answer.status_code == 200, answer.text
        assert ("capsules" in answer.json()) == ("capsules" in more)
        return _read(root / answer.json()["path"])

    plain = export()
    capsules = export(capsules=True)
    pair = export(against=RUNS["car-b"])
    both = export(capsules=True, against=RUNS["car-b"])

    packed = set(capsules.files) - set(plain.files)
    figures = set(pair.files) - set(plain.files)
    # Run B is in the figures and in no table, so its capsule is not asked for.
    assert packed == {f"capsules/run-{CLEAN}.json"}
    assert f"qualitative/{SCENE}_0_comparison.png" in figures
    assert f"figures/comparison_{SCENE}.pdf" in figures
    assert set(both.files) == set(plain.files) | packed | figures
    for name in set(both.files) - EXTRA:
        alone = pair if name in figures else capsules
        assert both.files[name] == alone.files[name], name
    assert both.text("tables/metrics.tex") != pair.text("tables/metrics.tex")
    assert both.files["README.txt"] == capsules.files["README.txt"]
    assert both.manifest["capsules"] == capsules.manifest["capsules"]
    assert both.manifest["capsules"]["not_linked"] == []
    assert both.manifest["run_ids"] == pair.manifest["run_ids"] == [CLEAN, RUNS["car-b"]]
    assert both.manifest["inputs"]["box_comparison"] == "present"
    assert "capsules" not in pair.manifest
    assert "box_comparison" not in capsules.manifest["inputs"]

    def changed(one: Zip, other: Zip) -> set[str]:
        assert set(one.files) == set(other.files)
        return {name for name in one.files if one.files[name] != other.files[name]}

    # With a radius the panels are other pictures under the same names. The bars, the tables,
    # the capsule, the manifest and the notes are the ones of the export without it.
    near_pair = export(against=RUNS["car-b"], radius_m=25)
    near_both = export(capsules=True, against=RUNS["car-b"], radius_m=25)
    panels = {f"qualitative/{SCENE}_0_comparison.{kind}" for kind in ("png", "pdf")}
    assert panels < figures
    assert changed(near_pair, pair) == panels
    assert changed(near_both, both) == panels
    for name in set(near_both.files) - EXTRA:
        alone = near_pair if name in figures else capsules
        assert near_both.files[name] == alone.files[name], name

    out = tmp_path / "cli.zip"
    command = ["export", "paper", "--out", str(out), "--run", CLEAN, "--capsules"]
    command += ["--predictions", str(root / "predictions"), "--scenes", str(root)]
    command += ["--qualitative", "--frames", json.dumps(frames)]
    _main_ok([*command, "--against", RUNS["car-b"], "--radius-m", "25"])
    assert changed(_read(out), near_both) == set()


def test_an_address_without_capsules_is_refused() -> None:
    with pytest.raises(PaperAddressError, match="--capsules on the command line"):
        PaperOptions(capsule_base_url="https://example.org")


def test_the_reader_gives_the_bytes_it_checked(study: Study) -> None:
    body, data = read_run_document(study.predictions, MODEL_RUN)
    assert data == study.capsule().read_bytes()
    assert body == read_run_capsule(study.predictions, MODEL_RUN)
    study.capsule().write_text(card_text({"schema": "other"}), encoding="utf-8")
    body, data = read_run_document(study.predictions, MODEL_RUN)
    assert (body["state"], data) == ("refused", None)


# --- file names, addresses, LaTeX -------------------------------------------------------


def test_file_names_are_plain_and_never_shared() -> None:
    ids = ["run-a", "Run-A", "RUN-A", "a b", "a-b", "a?b", "\u00e8", "con", "x" * 200, "it's", "a."]
    names = [capsule_file(run_id) for run_id in ids]
    assert names[0] == "capsules/run-run-a.json"
    assert len({name.lower() for name in names}) == len(ids)
    for name in [*names, capsule_file(HOSTILE_RUN)]:
        assert re.fullmatch(r"capsules/(run|id)-[A-Za-z0-9._-]{1,80}\.json", name), name


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("https://example.org", "https://example.org"),
        (" https://example.org/a/ ", "https://example.org/a"),
        ("http://localhost:8080/x_y", "http://localhost:8080/x_y"),
        ("https://xn--bcher-kva.example/%7Ea%20b", "https://xn--bcher-kva.example/%7Ea%20b"),
    ],
)
def test_a_plain_address_is_taken(given: str, kept: str) -> None:
    assert check_base_address(given) == kept


@pytest.mark.parametrize(
    ("given", "said"),
    [
        ("", "is empty"),
        ("example.org/hunter2", "starts with https://"),
        ("ftp://example.org/hunter2", "starts with https://"),
        ("javascript:hunter2", "starts with https://"),
        ("//[hunter2", "starts with https://"),
        ("//me:hunter2@a\u2100b", "starts with https://"),
        ("//hunter2\u2100:x@a", "starts with https://"),
        ("https://me:hunter2@a\u2100b/", "host name or port"),
        ("https:hunter2", "no usable host name"),
        ("https:///hunter2", "no usable host name"),
        ("https://exa mple.org/hunter2", "no usable host name"),
        ("https://b\u00fccher.example/hunter2", "xn-- form"),
        ("https://example.org:99999/hunter2", "host name or port"),
        ("https://[::1/hunter2", "host name or port"),
        ("https://[v1.hunter2]/", "host name or port"),
        ("https://me:hunter2@example.org/", "account name or a password"),
        ("https://hunter2@example.org/", "account name or a password"),
        ("https://example.org/a?key=hunter2", "holds a ? or a #"),
        ("https://example.org/a#hunter2", "holds a ? or a #"),
        ("https://example.org/token=hunter2/a", "password or an access token"),
        ("https://example.org/token%3Dhunter2/a", "password or an access token"),
        ("https://example.org/ghp_" + "hunter2" * 6, "password or an access token"),
        ("https://example.org/ghp%5F" + "hunter2" * 6, "password or an access token"),
        ("https://example.org/hunter2/a b", "a space, which an address writes as %20"),
        ("https://example.org/hunter2/{x}", "the character {, which an address writes as %7B"),
        ("https://example.org/hunter2\\x", "which an address writes as %5C"),
        ("https://example.org/hunter2/50%", "which an address writes as %25"),
        ("https://example.org/hunter2/\u00e8", "which an address writes as %C3%A8"),
        ("https://example.org/hunter2\nx", "cannot be seen"),
        ("https://example.org/" + "hunter2" * 200, "more than 1000 characters"),
    ],
)
def test_another_address_is_refused_without_repeating_it(given: str, said: str) -> None:
    with pytest.raises(CapsuleAddressError) as refused:
        check_base_address(given)
    assert said in str(refused.value)
    assert "hunter2" not in str(refused.value)


def test_nothing_in_an_address_can_leave_its_argument() -> None:
    hostile = "https://h/a%20b#c_d~e&f}{\\input x$^\u00e8\n"
    written = tex_url(hostile)
    assert written == (
        "https://h/a\\%20b\\#c\\_d\\~e\\&f\\%7D\\%7B\\%5Cinput\\%20x\\%24\\%5E\\%C3\\%A8\\%0A"
    )
    assert problems(f"\\href{{{written}}}{{x}}") == []


def test_text_and_code_are_escaped_on_one_line() -> None:
    hostile = HOSTILE_RUN + "\\input}{"
    assert problems(tex_line(hostile)) == [] and problems(tex_code(hostile)) == []
    assert tex_line("a\n\nb\tc") == "a  b c"
    assert tex_code("a/b.c") == "\\texttt{a/\\allowbreak{}b.\\allowbreak{}c}"
    # Two characters that LaTeX would join into another one are kept apart.
    assert tex_code("a--b<<") == "\\texttt{a-\\allowbreak{}-\\allowbreak{}b<\\allowbreak{}<}"
    packed = PackedCapsule("a--b", "capsules/run-a--b.json", "card-0123456789ab", 2, "0", b"")
    legend = TableCapsules({"a--b": packed}).legend(["a--b"])
    assert f"run {tex_code('a--b')}, file" in legend and "a--b" not in legend
    assert tex_code("0123456789") == "\\texttt{01234567\\allowbreak{}89}"


def test_the_checker_finds_what_it_is_for() -> None:
    table = "\\begin{tabular}{l S[table-format=1.3]}\n%s\n\\end{tabular}\n"
    assert problems(table.replace("%s", "{a} & 1 \\\\")) == []
    assert problems(table.replace("%s", "{a_b} & 1 \\\\")) == ["line 2: _ without a backslash"]
    assert problems(table.replace("%s", "{a} \\\\")) == ["line 2: 1 cells in a table of 2 columns"]
    assert problems("{a % }") == ["a brace is open at the end"]
    assert problems("a}") == ["line 1: a brace closes that was not open"]
