# SPDX-License-Identifier: Apache-2.0
"""Deterministic evaluation of a parsed scene query over the scene index.

A query is answered once per scene, or once per sample when it reads a ``sample.``
field. A test on a fact that has no value (the dataset does not record it, or there is
nothing to measure) is neither true nor false: it is unknown, ``not`` keeps it unknown,
and only a query that is true makes a hit. The result names those fields, so "not
recorded" is never read as "no".
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass

from coperceive.search.index import Facts, SceneFacts
from coperceive.search.language import (
    Field,
    Node,
    Not,
    Or,
    Predicate,
    parse,
    predicates,
    uses_samples,
)

Fact = float | str | frozenset[str]

# The fields a scene has only when its dataset states the weather, and the built-in
# adapters that store them. A test holds the names to the adapters' manifests.
WEATHER_FIELDS = ("weather", "time_of_day")
WEATHER_ADAPTERS = ("griffin",)


@dataclass(frozen=True)
class Hit:
    """One matching scene and where a viewer should open it.

    ``time_us`` is the first matching sample, or the scene's first sample when the query
    has no per-sample test. ``times_us`` lists every matching sample of a per-sample query.
    """

    scene_id: str
    path: str
    time_us: int | None
    sample_index: int | None
    samples_matched: int | None = None
    times_us: tuple[int, ...] | None = None


@dataclass(frozen=True)
class SearchResult:
    """Hits in scene id, then path order.

    ``no_value`` counts, per field, the scenes in which a test on it was unknown.
    ``unknown_classes`` are class names in the query that no indexed scene has.
    ``without_weather`` counts, for a query that asks for the weather or the time of day,
    the scenes per adapter that have no weather although their adapter stores it now. It
    is for the lines under a result and not part of the JSON document.
    """

    query: str
    scenes_searched: int
    hits: tuple[Hit, ...]
    no_value: dict[str, int]
    unknown_classes: tuple[str, ...]
    without_weather: dict[str, int]

    def to_json(self) -> dict[str, object]:
        document = asdict(self)
        del document["without_weather"]
        return {"format": "coperceive-scene-search", "format_version": 1, **document}


def search(scenes: Sequence[SceneFacts], query: str) -> SearchResult:
    """The scenes, and samples, for which ``query`` is true."""
    node = parse(query)
    per_sample = uses_samples(node)
    hits: list[Hit] = []
    no_value: dict[str, int] = {}
    for scene in scenes:
        missing: set[str] = set()
        times = [row.time_us for row in scene.samples]
        if per_sample and times:
            matched = [i for i in range(len(times)) if _eval(node, scene, i, missing) is True]
            if matched:
                found = tuple(times[i] for i in matched)
                hit = Hit(scene.scene_id, scene.path, found[0], matched[0], len(found), found)
                hits.append(hit)
        elif _eval(node, scene, None, missing) is True:
            first_time = times[0] if times else None
            hits.append(Hit(scene.scene_id, scene.path, first_time, 0 if times else None))
        for name in missing:
            no_value[name] = no_value.get(name, 0) + 1
    hits.sort(key=lambda hit: (hit.scene_id, hit.path))
    known = {name for scene in scenes for name in scene.facts.classes}
    asked: set[str] = set()
    without_weather: dict[str, int] = {}
    if any(test.field.name in WEATHER_FIELDS for test in predicates(node)):
        for name in WEATHER_ADAPTERS:
            count = sum(1 for scene in scenes if scene.dataset == name and scene.weather is None)
            if count:
                without_weather[name] = count
    for test in predicates(node):
        if test.field.name == "boxes" and test.field.key is not None:
            asked.add(test.field.key)
        elif test.field.name == "classes":
            asked.update(str(value) for value in test.values)
    return SearchResult(
        query=query.strip(),
        scenes_searched=len(scenes),
        hits=tuple(hits),
        no_value=dict(sorted(no_value.items())),
        unknown_classes=tuple(sorted(asked - known)),
        without_weather=without_weather,
    )


def _eval(node: Node, scene: SceneFacts, index: int | None, missing: set[str]) -> bool | None:
    """True, False, or None for unknown. Every test runs, so ``missing`` is complete."""
    if isinstance(node, Predicate):
        value = _value(node.field, scene, index)
        if node.op == "recorded":
            return value is not None
        if value is None:
            missing.add(node.field.text)
            return None
        return _test(node, value)
    if isinstance(node, Not):
        inner = _eval(node.item, scene, index, missing)
        return None if inner is None else not inner
    results = [_eval(item, scene, index, missing) for item in node.items]
    decides = isinstance(node, Or)  # one true item decides "or", one false item decides "and"
    if any(result is decides for result in results):
        return decides
    return None if any(result is None for result in results) else not decides


def _value(field: Field, scene: SceneFacts, index: int | None) -> Fact | None:
    name = field.name
    if field.sample:
        if index is None:
            return None
        row = scene.samples[index]
        if name == "time":
            return (row.time_us - scene.samples[0].time_us) / 1e6
        if name == "index":
            return float(index)
        return _fact(row.facts, field)
    text = {
        "id": scene.scene_id,
        "dataset": scene.dataset,
        "town": scene.town,
        "weather": scene.weather,
        "time_of_day": scene.time_of_day,
    }
    if name in text:
        return text[name]
    if name == "samples":
        return float(len(scene.samples))
    if name == "duration":
        return float(scene.duration_s)
    return _fact(scene.facts, field)


def _fact(facts: Facts, field: Field) -> Fact | None:
    name = field.name
    if name == "agents":
        return float(facts.agents if field.key is None else facts.agent_types.get(field.key, 0))
    if name == "boxes":
        return float(facts.boxes if field.key is None else facts.classes.get(field.key, 0))
    if name == "agent_types":
        return frozenset(facts.agent_types)
    if name == "classes":
        return frozenset(facts.classes)
    group, _dot, part = name.partition(".")
    stats = {
        "range": facts.range_m,
        "agent_distance": facts.agent_distance_m,
        "seen_by": facts.seen_by,
        "visibility": facts.visibility,
    }[group]
    value = None if stats is None else stats.get(part)
    return None if value is None else float(value)


def _test(test: Predicate, value: Fact) -> bool:
    op = test.op
    wanted = test.values
    if isinstance(value, frozenset):
        found = [item in value for item in wanted]
        return any(found) if op == "has_any" else all(found)
    if op == "contains":
        return str(wanted[0]) in str(value)
    if op == "in":
        return value in wanted
    if op == "=":
        return value == wanted[0]
    if op == "!=":
        return value != wanted[0]
    numbers = [item for item in wanted if isinstance(item, float)]
    if isinstance(value, str) or len(numbers) != len(wanted):
        return False  # the parser builds ordering tests on numbers only
    if op == "range":
        return numbers[0] <= value <= numbers[1]
    if op == "<":
        return value < numbers[0]
    if op == "<=":
        return value <= numbers[0]
    if op == ">":
        return value > numbers[0]
    return value >= numbers[0]
