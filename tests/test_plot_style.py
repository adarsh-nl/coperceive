# SPDX-License-Identifier: Apache-2.0
"""The settings of the paper figures hold while one is drawn and saved, and not after it."""

from __future__ import annotations

import io
import os
import threading
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import matplotlib
import pytest
from coperceive.comparison_figure import Bin, BinChart, RunBars
from coperceive.paper_export import PaperFrame, PaperInputs, PaperOptions, export_paper
from coperceive.paper_plots import (
    write_comparison_bars,
    write_degradation,
    write_grouped_bars,
    write_pr_curves,
)
from coperceive.plot import render_bev
from coperceive.plot_style import paper_style, rc_params
from matplotlib.figure import Figure
from PIL import Image

from tests.export_bytes import SCENE_ID, STAMP, TIME_US, fixture_scene, write_fixture

_CHART = BinChart("By distance", "distance (m)", (Bin("0-30m", (4, 4), (0.5, 0.25)),))
WRITERS: dict[str, Callable[[Path], object]] = {
    "curves": lambda stem: write_pr_curves([("run", [(0.0, 1.0), (1.0, 0.5)])], stem),
    "bars": lambda stem: write_grouped_bars(
        ["near"], [("run", [0.5])], stem, ylabel="AP", title="t"
    ),
    "two runs": lambda stem: write_comparison_bars(
        RunBars("s", "ego", "fused", ("a", "b"), "AP@0.5 (BEV)", (_CHART, _CHART)), stem
    ),
    "degradation": lambda stem: write_degradation(
        [("run", [(0.0, 0.7), (1.0, 0.4)])], stem, xlabel="x", ylabel="y"
    ),
}


def _settings() -> dict[str, object]:
    """Every setting as it is stored, without resolving a backend."""
    stored: Any = dict
    return dict(stored.items(matplotlib.rcParams.copy()))


@pytest.mark.parametrize("name", WRITERS)
@pytest.mark.parametrize("fails", [False, True])
def test_a_paper_figure_leaves_every_setting_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, fails: bool
) -> None:
    monkeypatch.setitem(matplotlib.rcParams, "font.size", 7.0)
    monkeypatch.setitem(matplotlib.rcParams, "savefig.facecolor", "auto")
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    seen: list[object] = []
    dates: list[str | None] = []
    save: Callable[..., Any] = vars(Figure)["savefig"]

    def watched(figure: Figure, *args: Any, **options: Any) -> Any:
        seen.append({key: matplotlib.rcParams[key] for key in ("font.size", "pdf.fonttype")})
        dates.append(os.environ.get("SOURCE_DATE_EPOCH"))
        if fails:
            raise OSError(28, "No space left on device")
        return save(figure, *args, **options)

    monkeypatch.setattr(Figure, "savefig", watched)
    before, variables = _settings(), dict(os.environ)
    if fails:
        with pytest.raises(OSError, match="No space left"):
            WRITERS[name](tmp_path / "figure")
    else:
        WRITERS[name](tmp_path / "figure")
    assert _settings() == before
    assert dict(os.environ) == variables
    style = rc_params()
    wanted = {"font.size": style["font.size"], "pdf.fonttype": style["pdf.fonttype"]}
    assert seen == [wanted] * (1 if fails else 2), "the figure itself is saved in the style"
    assert dates == ["0"] * len(seen), "and with the fixed date"


def test_a_date_that_is_already_set_is_used_and_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "86400")
    WRITERS["curves"](tmp_path / "curves")
    assert "1970-01-02T00:00:00" in (tmp_path / "curves.svg").read_text(encoding="utf-8")
    assert os.environ["SOURCE_DATE_EPOCH"] == "86400"


def test_a_dark_figure_is_the_same_file_after_a_paper_figure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    scene = fixture_scene()
    files = [tmp_path / "before.png", tmp_path / "after.png"]
    render_bev(scene, files[0], time_us=TIME_US, theme="dark")
    WRITERS["curves"](tmp_path / "curves")
    render_bev(scene, files[1], time_us=TIME_US, theme="dark")
    assert files[0].read_bytes() == files[1].read_bytes()
    # An SVG holds the time it was written, and not the paper figures' fixed date.
    assert "1970-01-01T" in (tmp_path / "curves.svg").read_text(encoding="utf-8")
    render_bev(scene, tmp_path / "after.svg", time_us=TIME_US, theme="dark")
    assert "1970-01-01T" not in (tmp_path / "after.svg").read_text(encoding="utf-8")


def test_the_frames_of_a_paper_export_have_the_paper_style_without_a_figure_before_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They used to have it only when a curve had been drawn in the same process."""
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    frame = PaperFrame(write_fixture(tmp_path / "scenes"), SCENE_ID, TIME_US, dataset_id="fixture")
    before = _settings()
    options = PaperOptions(qualitative=True)
    for name in ("paper.zip", "again.zip"):
        export_paper(tmp_path / name, options, PaperInputs(frames=(frame,)), created_utc=STAMP)
    assert _settings() == before
    with zipfile.ZipFile(tmp_path / "paper.zip") as archive:
        picture = archive.read(f"qualitative/{SCENE_ID}_{TIME_US}_bev.png")
        document = archive.read(f"qualitative/{SCENE_ID}_{TIME_US}_bev.pdf")
    with Image.open(io.BytesIO(picture)) as image:
        assert image.convert("RGB").getpixel((0, 0)) == (255, 255, 255)
    assert b"/FontFile2" in document and b"/Type3" not in document
    # The second export can fall into the same second, so the date itself is read too.
    assert b"/CreationDate (D:19700101000000" in document
    assert (tmp_path / "paper.zip").read_bytes() == (tmp_path / "again.zip").read_bytes()


def test_two_figures_drawn_at_once_leave_no_setting_behind() -> None:
    """The second one waits. If it did not, it would keep the first one's settings as those to
    put back."""
    before = _settings()
    second_is_in = threading.Event()

    def second() -> None:
        with paper_style():
            second_is_in.set()

    other = threading.Thread(target=second)
    with paper_style():
        other.start()
        assert not second_is_in.wait(0.2)
    other.join(30.0)
    assert second_is_in.is_set()
    assert _settings() == before
