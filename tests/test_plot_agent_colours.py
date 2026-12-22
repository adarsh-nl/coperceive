# SPDX-License-Identifier: Apache-2.0
"""Exports can colour agents by type or by agent.

R1: with "type", the default, every figure is the same bytes as before the option
existed. R2: with "agent", an agent has the colour the viewer gives it. R3: agents after
the eighth are grey and the legend says so. Plus the command-line flag, the paper
export, the HTTP routes and the dark edge on the light theme.

How R1 is compared. A figure's bytes have two parts that change from run to run even
when nothing else does: the creation date in SVG and PDF metadata, and the random salt
matplotlib mixes into SVG element ids. Both are inputs, so the test pins them for the
child processes (``SOURCE_DATE_EPOCH=0``, and a one-line ``matplotlibrc`` with
``svg.hashsalt``) instead of editing the output. The files are then compared whole:
SVG as text, PNG, PDF and the paper zip as bytes.

What the reference is. ``tests/plot_reference_base.py`` is a frozen copy of the figure
module, so the comparison covers the bird's-eye and camera figures, and inside the paper
zip the four qualitative frames. The other members of the zip (tables, plots, manifest,
README, notes) are written by ``coperceive/paper_export.py``, which both variants run
as it is now: for them this test only shows that the two runs agree. That the default
path of the paper export itself is unchanged is shown by rendering every export kind at
the commit before the option and at the head and comparing the digests, outside the
test suite.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
from coperceive.app.server import create_app
from coperceive.cli import build_parser, main
from coperceive.model import (
    SCHEMA_VERSION,
    Agent,
    AgentType,
    Annotation,
    Clock,
    Scene,
    StampedPose,
)
from coperceive.paper_export import (
    PaperExportError,
    PaperFrame,
    PaperInputs,
    PaperOptions,
    export_paper,
    paper_inputs_from_cli,
)
from coperceive.plot import PlotError, PredictionDraw, render_bev, render_overlay
from coperceive.project import box_world_points
from coperceive.se3 import SE3
from coperceive.store import write_scene
from fastapi.testclient import TestClient
from matplotlib.axes import Axes
from matplotlib.collections import PathCollection
from matplotlib.colors import to_hex

from tests.export_bytes import CAMERA, KINDS, SCENE_ID, TIME_US, fixture_scene, write_fixture

_ROOT = Path(__file__).resolve().parents[1]
_PALETTE = cast(
    dict[str, Any],
    json.loads((_ROOT / "coperceive" / "agent_palette.json").read_text(encoding="utf-8")),
)
SLOTS = [str(colour).lower() for colour in _PALETTE["slots"]]
GREY = str(_PALETTE["fallback"]).lower()
# The type colours of the figures (vehicle, uav, infrastructure, other).
TYPE_COLOURS = {"#e67828", "#2878dc", "#3d9a86", "#b06a9a"}
_HEX = re.compile(r"#[0-9A-Fa-f]{6}\b")
_STYLE = re.compile(r'style="([^"]*)"')
_HEADERS = {"Authorization": "Bearer secret", "X-Coperceive-Request": "1"}
# What every surface answers for a mode that is neither type nor agent.
REFUSAL = (
    "agent colours must be type or agent "
    "(--colour-by on the command line, agent_colors in a request)"
)

EXPECTED_FILES = {
    "bev": {
        "bev.png",
        "bev.svg",
        "bev.pdf",
        "bev-light-class-solid.svg",
        "bev-status.svg",
        "bev-light-solid-status.svg",
        "bev-subset.png",
    },
    "overlay": {"overlay.png", "overlay.svg", "overlay.pdf", "overlay-light-class-solid.svg"},
    "paper": {"paper.zip"},
}


def _agent(agent_id: str, kind: AgentType, x: float, name: str | None = None) -> Agent:
    poses = (
        StampedPose(0, SE3.identity().translation(x, 0.0, 0.0)),
        StampedPose(100_000, SE3.identity().translation(x, 6.0, 0.0)),
    )
    return Agent(agent_id, kind, poses, display_name=name)


def _scene(*agents: Agent) -> Scene:
    """Every agent has a two-pose trail and one car box four metres ahead of it."""
    boxes = tuple(
        Annotation(
            agent.agent_id, 0, None, "car", (4.0, 0.0, 0.5), (4.0, 2.0, 1.5), SE3.identity(), None
        )
        for agent in agents
    )
    return Scene(
        schema_version=SCHEMA_VERSION,
        scene_id="palette",
        world_frame="ENU",
        clock=Clock("us", "synthetic palette fixture"),
        agents=agents,
        sensors=(),
        annotations=boxes,
        objects=(),
    )


def _mixed() -> Scene:
    """The "mixed scene of the export tests" of the shared vectors, out of slot order."""
    return _scene(
        _agent("rsu-a", AgentType.INFRASTRUCTURE, 30.0),
        _agent("641", AgentType.VEHICLE, 10.0, "Vehicle 2"),
        _agent("7", AgentType.VEHICLE, 0.0, "Vehicle 1"),
        _agent("drone", AgentType.UAV, 20.0, "Drone 1"),
    )


# agent id -> palette slot, as in tests/fixtures/agent_palette/vectors.json.
MIXED_SLOTS = {"7": 0, "641": 1, "drone": 2, "rsu-a": 3}


def _ten() -> Scene:
    return _scene(
        *(
            _agent(str(index), AgentType.VEHICLE, 10.0 * index, f"Car {chr(65 + index)}")
            for index in range(10)
        )
    )


def _colours(path: Path) -> set[str]:
    return {found.lower() for found in _HEX.findall(path.read_text(encoding="utf-8"))}


def _palette_colours(path: Path) -> set[str]:
    return _colours(path) & {*SLOTS, GREY}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _svg(
    scene: Scene,
    path: Path,
    *,
    theme: str = "dark",
    agent_colors: str = "type",
    color_by: str = "agent",
    agents: tuple[str, ...] | None = None,
) -> str:
    """The text of one bird's-eye SVG."""
    result = render_bev(
        scene, path, theme=theme, agent_colors=agent_colors, color_by=color_by, agents=agents
    )
    return result.dest.read_text(encoding="utf-8")


# ---- R1: "type" is byte-identical to the frozen reference --------------------------------


def _render(kind: str, variant: str, directory: Path, rc: Path) -> dict[str, bytes]:
    """The files one fresh process wrote for ``kind``, by name."""
    env = {
        **os.environ,
        "SOURCE_DATE_EPOCH": "0",
        "MATPLOTLIBRC": str(rc),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    done = subprocess.run(
        [sys.executable, "-m", "tests.export_bytes", kind, variant, str(directory)],
        cwd=_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    return {path.name: path.read_bytes() for path in sorted((directory / "files").iterdir())}


@pytest.mark.parametrize("kind", KINDS)
def test_type_colours_are_the_same_bytes_as_before_the_option_existed(
    kind: str, tmp_path: Path
) -> None:
    rc = tmp_path / "matplotlibrc"
    rc.write_text("svg.hashsalt: coperceive-test\n", encoding="utf-8")
    current = _render(kind, "current", tmp_path / "current", rc)
    reference = _render(kind, "reference", tmp_path / "reference", rc)
    assert set(current) == EXPECTED_FILES[kind]
    assert set(reference) == EXPECTED_FILES[kind]
    for name, data in current.items():
        assert len(data) > 0, name
        if name.endswith(".zip"):
            with (
                zipfile.ZipFile(tmp_path / "current" / "files" / name) as ours,
                zipfile.ZipFile(tmp_path / "reference" / "files" / name) as theirs,
            ):
                assert ours.namelist() == theirs.namelist()
                frames = [item for item in ours.namelist() if item.startswith("qualitative/")]
                assert sorted(frames) == [
                    f"qualitative/{SCENE_ID}_{TIME_US}_bev.pdf",
                    f"qualitative/{SCENE_ID}_{TIME_US}_bev.png",
                    f"qualitative/{SCENE_ID}_{TIME_US}_{CAMERA[0]}_{CAMERA[1]}.pdf",
                    f"qualitative/{SCENE_ID}_{TIME_US}_{CAMERA[0]}_{CAMERA[1]}.png",
                ]
                assert "figures/pr.pdf" in ours.namelist(), "the plots come before the frames"
                for item in ours.namelist():
                    assert _digest(ours.read(item)) == _digest(theirs.read(item)), item
        assert _digest(data) == _digest(reference[name]), f"{name} differs from the reference"
    if kind != "paper":
        # The comparison is of drawn agents, not of two empty figures.
        drawn = {found.lower() for found in _HEX.findall(current[f"{kind}.svg"].decode("utf-8"))}
        assert {"#e67828", "#2878dc"} <= drawn
        assert not drawn & {*SLOTS, GREY}


# ---- R2: "agent" gives each agent the viewer's colour ---------------------------------


def test_each_agent_is_drawn_in_its_viewer_colour(tmp_path: Path) -> None:
    scene = _mixed()
    for agent_id, slot in MIXED_SLOTS.items():
        # Slots come from the whole scene, so an agent drawn alone keeps its colour.
        alone = render_bev(
            scene, tmp_path / f"{agent_id}.svg", agent_colors="agent", agents=(agent_id,)
        )
        assert alone.boxes == 1
        assert _palette_colours(alone.dest) == {SLOTS[slot]}, agent_id
        assert not _colours(alone.dest) & TYPE_COLOURS
    everyone = render_bev(scene, tmp_path / "all.svg", agent_colors="agent")
    assert _palette_colours(everyone.dest) == {SLOTS[slot] for slot in MIXED_SLOTS.values()}
    assert not _colours(everyone.dest) & TYPE_COLOURS


def test_type_mode_draws_type_colours_and_no_palette_colour(tmp_path: Path) -> None:
    scene = _mixed()
    implicit = render_bev(scene, tmp_path / "implicit.svg")
    explicit = render_bev(scene, tmp_path / "explicit.svg", agent_colors="type")
    for result in (implicit, explicit):
        assert _colours(result.dest) & TYPE_COLOURS == {"#e67828", "#2878dc", "#3d9a86"}
        assert _palette_colours(result.dest) == set()


def test_class_colours_still_apply_to_boxes_in_agent_mode(tmp_path: Path) -> None:
    scene = _mixed()
    by_class = render_bev(
        scene, tmp_path / "class.svg", agent_colors="agent", color_by="class", agents=("641",)
    )
    # The car class colour is on the box; the trail and marker keep the agent's colour.
    assert "#e67828" in _colours(by_class.dest)
    assert _palette_colours(by_class.dest) == {SLOTS[MIXED_SLOTS["641"]]}


def test_the_camera_figure_follows_the_option_and_has_no_legend(tmp_path: Path) -> None:
    scene_dir = write_fixture(tmp_path / "scenes")
    scene = fixture_scene()
    drawn: dict[str, set[str]] = {}
    for mode in ("type", "agent"):
        result = render_overlay(
            scene,
            scene_dir,
            tmp_path / f"{mode}.svg",
            agent_id=CAMERA[0],
            sensor_id=CAMERA[1],
            time_us=TIME_US,
            agent_colors=mode,
        )
        assert result.boxes >= 2
        assert result.points == 3
        drawn[mode] = _colours(result.dest)
        assert "more (grey)" not in result.dest.read_text(encoding="utf-8")
    # The vehicle (slot 0) and the drone (slot 1) both annotate the car in view.
    assert drawn["agent"] & {*SLOTS, GREY} == {SLOTS[0], SLOTS[1]}
    assert not drawn["agent"] & TYPE_COLOURS
    assert drawn["type"] & TYPE_COLOURS == {"#e67828", "#2878dc"}
    assert not drawn["type"] & {*SLOTS, GREY}


# ---- Legend, and R3: more than eight agents ---------------------------------------------


def test_the_legend_names_the_shown_agents_in_slot_order(tmp_path: Path) -> None:
    scene = _mixed()
    text = _svg(scene, tmp_path / "agent.svg", agent_colors="agent")
    # Display names where the scene has them, the id where it does not; slot order, which
    # is not the order the scene lists its agents in.
    places = [text.index(label) for label in ("Vehicle 1", "Vehicle 2", "Drone 1", "rsu-a")]
    assert places == sorted(places)
    assert "more (grey)" not in text
    hidden = _svg(scene, tmp_path / "two.svg", agent_colors="agent", agents=("drone", "7"))
    assert hidden.index("Vehicle 1") < hidden.index("Drone 1")
    assert "Vehicle 2" not in hidden
    assert "rsu-a" not in hidden
    by_type = _svg(scene, tmp_path / "type.svg")
    assert "Vehicle 1" not in by_type, "type mode keeps the legend it had: raw ids"
    assert "drone" in by_type


def test_agents_after_the_eighth_are_grey_and_the_legend_says_so(tmp_path: Path) -> None:
    scene = _ten()
    result = render_bev(scene, tmp_path / "ten.svg", agent_colors="agent")
    assert _palette_colours(result.dest) == {*SLOTS, GREY}
    text = result.dest.read_text(encoding="utf-8")
    places = [text.index(f"Car {letter}") for letter in "ABCDEFGH"]
    assert places == sorted(places)
    assert places[-1] < text.index("+2 more (grey)")
    assert "Car I" not in text
    assert "Car J" not in text
    ninth = render_bev(scene, tmp_path / "ninth.svg", agent_colors="agent", agents=("8",))
    assert _palette_colours(ninth.dest) == {GREY}
    ninth_text = ninth.dest.read_text(encoding="utf-8")
    assert "+1 more (grey)" in ninth_text
    assert "Car I" not in ninth_text
    eight = render_bev(
        scene,
        tmp_path / "eight.svg",
        agent_colors="agent",
        agents=tuple(str(index) for index in range(8)),
    )
    assert _palette_colours(eight.dest) == set(SLOTS)
    assert "more (grey)" not in eight.dest.read_text(encoding="utf-8")


# ---- The dark edge on the light theme ---------------------------------------------------


def test_agent_coloured_lines_get_a_dark_edge_on_the_light_theme_only(tmp_path: Path) -> None:
    scene = _mixed()
    # The trail is 1.4 pt and the box wire 1.1 pt; the edge under each is 1.2 pt wider.
    trail_edge = re.compile(r"stroke-width:\s*2\.6\b")
    box_edge = re.compile(r"stroke-width:\s*2\.3\b")
    light = _svg(scene, tmp_path / "light-agent.svg", theme="light", agent_colors="agent")
    # The background and edge colours that tests/test_agent_palette.py measures.
    assert "#fffcf7" in light
    assert "#1c1f1a" in light
    assert trail_edge.search(light)
    assert box_edge.search(light)
    by_class = _svg(
        scene, tmp_path / "light-class.svg", theme="light", agent_colors="agent", color_by="class"
    )
    assert trail_edge.search(by_class)
    assert not box_edge.search(by_class), "class-coloured boxes are not agent-coloured lines"
    for theme, mode in (("dark", "agent"), ("light", "type"), ("dark", "type")):
        plain = _svg(scene, tmp_path / f"{theme}-{mode}.svg", theme=theme, agent_colors=mode)
        assert not trail_edge.search(plain), (theme, mode)
        assert not box_edge.search(plain), (theme, mode)


def test_agent_coloured_points_get_a_thin_dark_edge_on_the_light_theme_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the edge the first vehicle's points are yellow on near-white, 1.29 to one.

    Lidar points are rasterised inside an SVG, so the edge is read from the drawn artist.
    """
    made: list[PathCollection] = []
    scatter: Callable[..., PathCollection] = vars(Axes)["scatter"]

    def keep(axes: Axes, *args: Any, **options: Any) -> PathCollection:
        collection = scatter(axes, *args, **options)
        made.append(collection)
        return collection

    monkeypatch.setattr(Axes, "scatter", keep)
    scene = fixture_scene()
    for theme, mode in (("light", "agent"), ("dark", "agent"), ("light", "type"), ("dark", "type")):
        made.clear()
        result = render_bev(
            scene, tmp_path / f"{theme}-{mode}.png", time_us=TIME_US, theme=theme, agent_colors=mode
        )
        assert result.points == 3
        # The sweep is the one scatter under the trails; the position markers are above them.
        sweeps = [collection for collection in made if collection.get_zorder() == 2]
        assert len(sweeps) == 1, (theme, mode)
        widths = np.asarray(sweeps[0].get_linewidth(), dtype=float).ravel().tolist()
        if (theme, mode) != ("light", "agent"):
            assert widths == [0.0], (theme, mode)
            continue
        assert widths == pytest.approx([0.3])
        edge = np.asarray(sweeps[0].get_edgecolor(), dtype=float).reshape(-1, 4)[0]
        face = np.asarray(sweeps[0].get_facecolor(), dtype=float).reshape(-1, 4)[0]
        assert to_hex((float(edge[0]), float(edge[1]), float(edge[2]))) == "#1c1f1a"
        assert to_hex((float(face[0]), float(face[1]), float(face[2]))) == SLOTS[0]


def test_a_filled_box_keeps_its_opacity_under_the_dark_edge(tmp_path: Path) -> None:
    """A matched ground-truth box stays dimmed to 40 % when boxes are filled.

    The edge of a filled box is a separate outline. Were it an effect on the filled patch,
    the face would be painted twice and end at about 64 %.
    """
    scene = _mixed()
    box = next(item for item in scene.annotations if item.agent_id == "7")
    centre = box_world_points(scene, box, max_gap_us=0)[0]
    matched = PredictionDraw(centre, box.size_lwh, SE3.identity(), "tp", "gt")

    def dimmed(theme: str, style: str) -> list[str]:
        """The style of every drawn path at 40 % opacity."""
        result = render_bev(
            scene,
            tmp_path / f"{theme}-{style}.svg",
            theme=theme,
            agent_colors="agent",
            box_style=style,
            agents=("7",),
            predictions=(matched,),
        )
        assert (result.boxes, result.predictions) == (1, 0)
        text = result.dest.read_text(encoding="utf-8").lower()
        return [found for found in _STYLE.findall(text) if "opacity: 0.4" in found]

    def faces(styles: list[str]) -> list[str]:
        return [found for found in styles if f"fill: {SLOTS[0]}" in found]

    def edges(styles: list[str]) -> list[str]:
        edge = re.compile(r"stroke-width:\s*2\.3\b")
        return [found for found in styles if "stroke: #1c1f1a" in found and edge.search(found)]

    solid = dimmed("light", "solid")
    assert len(faces(solid)) == 1, "the face is painted once"
    assert "stroke: #1c1f1a" not in faces(solid)[0]
    # The outline of the box and the edge of its heading line, neither with a face.
    assert len(edges(solid)) == 2
    assert all("fill: none" in found for found in edges(solid))
    wire = dimmed("light", "wire")
    assert faces(wire) == []
    assert len(edges(wire)) == 2
    for style in ("solid", "wire"):
        assert edges(dimmed("dark", style)) == [], style
    assert len(faces(dimmed("dark", "solid"))) == 1


# ---- Refusals ---------------------------------------------------------------------------


def test_an_unknown_mode_is_refused_with_the_two_choices(tmp_path: Path) -> None:
    scene = _mixed()
    with pytest.raises(PlotError) as bev:
        render_bev(scene, tmp_path / "bad.svg", agent_colors="class")
    with pytest.raises(PlotError) as overlay:
        render_overlay(
            scene, tmp_path, tmp_path / "bad.png", agent_id="7", sensor_id="x", agent_colors=""
        )
    with pytest.raises(PaperExportError) as paper:
        PaperOptions(agent_colors="seen")
    # The text names the option, so it cannot be read as a refusal of the box-colour option.
    assert [str(refused.value) for refused in (bev, overlay, paper)] == [REFUSAL] * 3
    assert "--colour-by" in REFUSAL
    assert "agent_colors" in REFUSAL
    with pytest.raises(PlotError, match="color must be agent or class"):
        render_bev(scene, tmp_path / "bad.svg", color_by="type")
    assert not (tmp_path / "bad.svg").exists()


# ---- Command line -----------------------------------------------------------------------

_COMMANDS = {
    "bev": ["export", "bev", "scene", "--out", "x.svg"],
    "overlay": ["export", "overlay", "scene", "--out", "x.png", "--agent", "a", "--sensor", "s"],
    "paper": ["export", "paper", "--out", "x.zip"],
}


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_cli_colour_by_parses_type_and_agent_and_defaults_to_type(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = _COMMANDS[command]
    parser = build_parser("export")
    assert parser.parse_args(argv).agent_colors == "type"
    assert parser.parse_args([*argv, "--colour-by", "agent"]).agent_colors == "agent"
    assert parser.parse_args([*argv, "--colour-by=type"]).agent_colors == "type"
    assert parser.parse_args([*argv, "--color-by", "agent"]).agent_colors == "agent"
    for bad in ("class", "seen", "Agent", ""):
        with pytest.raises(SystemExit) as refused:
            parser.parse_args([*argv, "--colour-by", bad])
        assert refused.value.code == 2
    assert "--colour-by" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["bev", "overlay"])
def test_cli_color_keeps_its_meaning_and_its_default(command: str) -> None:
    argv = _COMMANDS[command]
    parser = build_parser("export")
    assert parser.parse_args(argv).color == "agent"
    both = parser.parse_args([*argv, "--color", "class", "--colour-by", "agent"])
    assert (both.color, both.agent_colors) == ("class", "agent")
    with pytest.raises(SystemExit):
        parser.parse_args([*argv, "--color", "type"])


def test_cli_short_forms_that_now_fit_two_flags_are_refused() -> None:
    """argparse accepts a unique prefix of a flag; the new flag makes some prefixes ambiguous."""
    parser = build_parser("export")
    paper = _COMMANDS["paper"]
    assert parser.parse_args([*paper, "--com", "c.json"]).compare == "c.json"
    assert parser.parse_args([*paper, "--compare", "c.json"]).compare == "c.json"
    bev = _COMMANDS["bev"]
    assert parser.parse_args([*bev, "--color", "class"]).color == "class"
    for argv in ([*paper, "--co", "c.json"], [*paper, "--c", "c.json"], [*bev, "--colo", "class"]):
        with pytest.raises(SystemExit) as refused:
            parser.parse_args(argv)
        assert refused.value.code == 2


@pytest.mark.parametrize("command", sorted(_COMMANDS))
def test_cli_help_tells_the_two_colour_flags_apart(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as shown:
        main(["export", command, "--help"])
    assert shown.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "the same as in the viewer" in text
    if command == "paper":
        assert "Only the qualitative frames follow it" in text
    else:
        assert "which only chooses whether boxes take" in text
        assert "What a box takes its colour from" in text


def test_cli_bev_writes_agent_colours_only_when_asked(tmp_path: Path) -> None:
    scene_dir = tmp_path / "palette"
    write_scene(_mixed(), scene_dir)
    plain = tmp_path / "plain.svg"
    main(["export", "bev", str(scene_dir), "--out", str(plain)])
    assert _palette_colours(plain) == set()
    assert _colours(plain) & TYPE_COLOURS
    asked = tmp_path / "asked.svg"
    main(["export", "bev", str(scene_dir), "--out", str(asked), "--colour-by", "agent"])
    assert _palette_colours(asked) == {SLOTS[slot] for slot in MIXED_SLOTS.values()}
    assert not _colours(asked) & TYPE_COLOURS


def test_cli_overlay_takes_the_flag(tmp_path: Path) -> None:
    scene_dir = write_fixture(tmp_path / "scenes")
    out = tmp_path / "overlay.svg"
    argv = ["export", "overlay", str(scene_dir), "--out", str(out)]
    argv += ["--agent", CAMERA[0], "--sensor", CAMERA[1], "--time-us", str(TIME_US)]
    main([*argv, "--color-by", "agent"])
    assert _palette_colours(out) == {SLOTS[0], SLOTS[1]}


# ---- Paper export -----------------------------------------------------------------------


def _paper_frame(scenes: Path) -> PaperFrame:
    scene_dir = write_fixture(scenes)
    return PaperFrame(scene_dir, SCENE_ID, TIME_US, CAMERA[0], CAMERA[1], "fixture")


def test_paper_frames_pass_the_option_to_both_figures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = _paper_frame(tmp_path / "scenes")
    seen: list[tuple[str, object]] = []

    def bev(*_args: object, **options: object) -> None:
        seen.append(("bev", options.get("agent_colors")))

    def overlay(*_args: object, **options: object) -> None:
        seen.append(("overlay", options.get("agent_colors")))

    monkeypatch.setattr("coperceive.plot.render_bev", bev)
    monkeypatch.setattr("coperceive.plot.render_overlay", overlay)
    assert PaperOptions().agent_colors == "type"
    for mode, options in (
        ("type", PaperOptions(qualitative=True)),
        ("agent", PaperOptions(qualitative=True, agent_colors="agent")),
    ):
        seen.clear()
        export_paper(tmp_path / f"{mode}.zip", options, PaperInputs(frames=(frame,)))
        assert seen == [("bev", mode), ("bev", mode), ("overlay", mode), ("overlay", mode)]


def test_paper_frames_change_with_the_option_and_nothing_else_does(tmp_path: Path) -> None:
    frame = _paper_frame(tmp_path / "scenes")
    members: dict[str, dict[str, str]] = {}
    for mode in ("type", "agent"):
        dest = tmp_path / f"{mode}.zip"
        export_paper(
            dest,
            PaperOptions(qualitative=True, agent_colors=mode),
            PaperInputs(frames=(frame,)),
            created_utc="2026-11-02T00:00:00Z",
        )
        with zipfile.ZipFile(dest) as archive:
            members[mode] = {name: _digest(archive.read(name)) for name in archive.namelist()}
    assert sorted(members["type"]) == sorted(members["agent"])
    by_type, by_agent = members["type"], members["agent"]
    changed = {name for name in by_type if by_agent[name] != by_type[name]}
    assert changed == {name for name in by_type if name.startswith("qualitative/")}
    assert len(changed) == 4


def test_cli_paper_takes_the_flag(tmp_path: Path) -> None:
    options, _inputs = paper_inputs_from_cli(
        run_id=None,
        predictions=None,
        scenes=None,
        compare=None,
        degradation=None,
        failures=None,
        repro_cards=(),
        bookmarks=None,
        frames_json=None,
        decimals=3,
        bold_best=True,
        include_counts=True,
        metrics=("precision", "recall", "ap"),
        qualitative=False,
        allow_datasets=(),
    )
    assert options.agent_colors == "type"
    dest = tmp_path / "paper.zip"
    main(["export", "paper", "--out", str(dest), "--colour-by", "agent"])
    assert dest.is_file()


# ---- HTTP routes ------------------------------------------------------------------------


def _client(root: Path) -> Any:
    # Any on purpose: without httpx's types in the environment the client's methods are
    # unknown to the type checker, and the tests below only read status, text and JSON.
    scene = _mixed()
    write_scene(scene, root / scene.scene_id)
    (root / scene.scene_id / "COMPLETE.json").write_text("{}\n", encoding="utf-8")
    return TestClient(create_app(root=root, token="secret"))


def test_bev_route_defaults_to_type_and_takes_agent(tmp_path: Path) -> None:
    client = _client(tmp_path)
    url = "/api/scenes/palette/export/bev"
    plain = client.post(url, headers=_HEADERS, json={"format": "svg", "time_us": 0})
    assert plain.status_code == 200, plain.text
    plain_file = tmp_path / str(plain.json()["path"])
    assert _palette_colours(plain_file) == set()
    assert _colours(plain_file) & TYPE_COLOURS
    asked = client.post(
        url, headers=_HEADERS, json={"format": "svg", "time_us": 0, "agent_colors": "agent"}
    )
    assert asked.status_code == 200, asked.text
    asked_file = tmp_path / str(asked.json()["path"])
    assert _palette_colours(asked_file) == {SLOTS[slot] for slot in MIXED_SLOTS.values()}
    # The viewer's "class" box mode with per-agent colours, as the export dialog sends it.
    mixed = client.post(
        url,
        headers=_HEADERS,
        json={"format": "svg", "time_us": 0, "agent_colors": "agent", "color_by": "class"},
    )
    assert mixed.status_code == 200, mixed.text


@pytest.mark.parametrize("route", ["bev", "overlay", "paper"])
def test_routes_answer_400_for_an_unknown_mode(route: str, tmp_path: Path) -> None:
    client = _client(tmp_path)
    body: dict[str, object] = {"agent_colors": "seen"}
    if route == "overlay":
        body.update({"agent_id": "7", "sensor_id": "front"})
    refused = client.post(f"/api/scenes/palette/export/{route}", headers=_HEADERS, json=body)
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == REFUSAL


def test_paper_route_takes_the_option(tmp_path: Path) -> None:
    client = _client(tmp_path)
    created = client.post(
        "/api/scenes/palette/export/paper", headers=_HEADERS, json={"agent_colors": "agent"}
    )
    assert created.status_code == 200, created.text
    assert str(created.json()["path"]).endswith("-paper.zip")
