# SPDX-License-Identifier: Apache-2.0
"""Weather and time of day in scene search, from the raw Griffin file to the answer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from coperceive.adapters.ingest import IngestReport, ingest
from coperceive.adapters.registry import resolve_adapter
from coperceive.adapters.spec import builtin_manifest_names, builtin_manifest_path, load_manifest
from coperceive.cli import main
from coperceive.search import service
from coperceive.search.evaluate import WEATHER_ADAPTERS, WEATHER_FIELDS
from coperceive.search.index import build_index, load_index

from tests.griffin_release import write_release

NOON = "Noon+norain+clear+softwind"
NIGHT = "Night+softrain+clear+nowind"
NO_VALUE = "(not recorded, or nothing to measure)"
AGAIN = (
    "(probably prepared by an earlier version; prepare them again from the same raw files, "
    "then update the index)"
)


def _prepare(raw: Path, out: Path, adapter: str = "griffin") -> IngestReport:
    return ingest(resolve_adapter(adapter), raw, out, params={"subset": "25m"}, workers=1)


def _earlier_manifest(folder: Path) -> str:
    """The Griffin manifest as it was before it read the weather."""
    payload = yaml.safe_load(builtin_manifest_path("griffin").read_text(encoding="utf-8"))
    for name in WEATHER_FIELDS:
        del payload["scenes"]["index"]["platform"][name]
    path = folder / "earlier.yaml"
    path.write_text(yaml.safe_dump(payload), encoding="utf-8")
    return str(path)


def _search(root: Path, query: str) -> Any:
    """The app's answer, as it arrives: through JSON."""
    return json.loads(json.dumps(service.answer(root, "search", query)))


def _paths(answer: Any) -> list[str]:
    return [hit["path"] for hit in answer["result"]["hits"]]


def test_a_prepared_griffin_scene_is_found_by_its_weather_and_time_of_day(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    raw, out = tmp_path / "raw", tmp_path / "scenes"
    weather = {"noon": NOON, "night": NIGHT, "other": "overcast"}
    write_release(raw, {"noon": [1, 2], "night": [5], "other": [9]}, lidar=False, weather=weather)
    _prepare(raw, out)
    index = load_index(build_index(out).index_path)
    assert {scene.path: (scene.weather, scene.time_of_day) for scene in index} == {
        "noon": (NOON, "Noon"),
        "night": (NIGHT, "Night"),
        "other": ("overcast", None),
    }
    wanted = {
        "weather contains softrain": ["night"],
        "not weather contains softrain": ["noon", "other"],
        # A plain substring: "norain" contains "rain" too, as the guide warns.
        "weather contains rain": ["night", "noon"],
        f'weather = "{NOON}"': ["noon"],
        "time_of_day = Night": ["night"],
        "time_of_day in (Noon, Sunset)": ["noon"],
        "time_of_day = night": [],
        "recorded(time_of_day)": ["night", "noon"],
        "time_of_day = Noon and sample.index = 1": ["noon"],
    }
    for query, paths in wanted.items():
        answer = _search(out, query)
        assert _paths(answer) == paths, query
        capsys.readouterr()
        main(["scenes", "search", str(out), query, "--json"])
        assert json.loads(capsys.readouterr().out) == answer["result"], query
    # The scene whose weather has another form has no time of day, and needs no preparing.
    assert _search(out, "time_of_day = Night")["notes"] == [
        f"no value: time_of_day in 1 of 3 scenes {NO_VALUE}"
    ]


def test_scenes_prepared_earlier_say_what_to_do_and_are_found_after_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    raw, out = tmp_path / "raw", tmp_path / "scenes"
    write_release(raw, {"a": [1], "b": [2]}, lidar=False, weather={"a": NOON, "b": NIGHT})
    _prepare(raw, out, _earlier_manifest(tmp_path))
    index_path = build_index(out).index_path
    for row in json.loads(index_path.read_text(encoding="utf-8"))["scenes"]:
        assert row["dataset"] == "griffin" and not {"weather", "time_of_day"} & set(row)
    advice = f"no weather stored: griffin in 2 of 2 scenes {AGAIN}"
    night = _search(out, "time_of_day = Night")
    assert _paths(night) == []
    assert night["notes"] == [f"no value: time_of_day in 2 of 2 scenes {NO_VALUE}", advice]
    # The sentence is for people: the JSON document keeps its keys.
    assert "without_weather" not in night["result"]
    assert _search(out, "recorded(weather)")["notes"] == [advice]
    assert _search(out, "agents >= 1")["notes"] == []
    main(["scenes", "search", str(out), "weather contains softrain"])
    assert capsys.readouterr().out.splitlines()[-1] == advice

    # The same command into the same folder prepares them again, without a flag.
    again = _prepare(raw, out)
    assert (again.written, again.skipped) == (("a", "b"), ())
    stale = _search(out, "time_of_day = Night")
    assert (stale["index"]["state"], stale["index"]["changed"]) == ("out_of_date", 2)
    assert _paths(stale) == []
    build_index(out)
    fresh = _search(out, "time_of_day = Night")
    assert (_paths(fresh), fresh["notes"]) == (["b"], [])
    assert _prepare(raw, out).skipped == ("a", "b")


def test_the_adapters_named_in_the_advice_are_the_ones_that_store_the_weather() -> None:
    stored: dict[str, set[str]] = {name: set() for name in WEATHER_FIELDS}
    for adapter in builtin_manifest_names():
        scenes = load_manifest(builtin_manifest_path(adapter)).scenes
        source = scenes.index or scenes.glob
        assert source is not None
        for name in WEATHER_FIELDS:
            if name in source.platform:
                stored[name].add(adapter)
    assert stored == {name: set(WEATHER_ADAPTERS) for name in WEATHER_FIELDS}
