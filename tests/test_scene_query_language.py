# SPDX-License-Identifier: Apache-2.0
"""The scene query language: what parses, and what each mistake says."""

from __future__ import annotations

import random
import re
from pathlib import Path

import pytest
from coperceive.search.language import (
    ERRORS,
    FIELDS,
    MAX_DEPTH,
    MAX_QUERY_CHARS,
    And,
    Field,
    Node,
    Not,
    Or,
    Predicate,
    QueryError,
    parse,
    predicates,
    uses_samples,
)


def _pred(
    name: str, op: str, *values: float | str, sample: bool = False, key: str | None = None
) -> Predicate:
    return Predicate(Field(name, sample, key), op, values)


AGENTS = _pred("agents", ">", 1.0)
BOXES = _pred("boxes", ">", 2.0)
SAMPLES = _pred("samples", ">", 3.0)

VALID: list[tuple[str, Node]] = [
    ("agents >= 3", _pred("agents", ">=", 3.0)),
    ("agents == 2", _pred("agents", "=", 2.0)),
    ("agents != 2", _pred("agents", "!=", 2.0)),
    ("sample.boxes[pedestrian] >= 2", _pred("boxes", ">=", 2.0, sample=True, key="pedestrian")),
    ('boxes["traffic cone"] = 0', _pred("boxes", "=", 0.0, key="traffic cone")),
    ("agents[uav] < 1", _pred("agents", "<", 1.0, key="uav")),
    ("range.min < 10m", _pred("range.min", "<", 10.0)),
    ("range.max > 1.5km", _pred("range.max", ">", 1500.0)),
    ("duration <= 500ms", _pred("duration", "<=", 0.5)),
    ("duration = 1400ms", _pred("duration", "=", 1.4)),
    ("sample.time >= 700ms", _pred("time", ">=", 0.7, sample=True)),
    ("sample.time in 9ms..3300ms", _pred("time", "range", 0.009, 3.3, sample=True)),
    ("sample.time >= 2s", _pred("time", ">=", 2.0, sample=True)),
    ("sample.time > -1", _pred("time", ">", -1.0, sample=True)),
    ("visibility.min < 0.25", _pred("visibility.min", "<", 0.25)),
    ("range.median in 10m..40m", _pred("range.median", "range", 10.0, 40.0)),
    ("agents in 2..2", _pred("agents", "range", 2.0, 2.0)),
    ("agents in (2, 3)", _pred("agents", "in", 2.0, 3.0)),
    ('dataset in (opv2v, "v2xset")', _pred("dataset", "in", "opv2v", "v2xset")),
    ("dataset = dair-v2x-c", _pred("dataset", "=", "dair-v2x-c")),
    ('id contains "2021_08"', _pred("id", "contains", "2021_08")),
    ('town != "Town \\"03\\" \\\\ x"', _pred("town", "!=", 'Town "03" \\ x')),
    ("classes has pedestrian", _pred("classes", "has_all", "pedestrian")),
    ("classes has any (car, truck)", _pred("classes", "has_any", "car", "truck")),
    ("classes has all (car, truck)", _pred("classes", "has_all", "car", "truck")),
    ("classes has any (car)", _pred("classes", "has_all", "car")),
    ("sample.agent_types has uav", _pred("agent_types", "has_all", "uav", sample=True)),
    ("recorded(weather)", _pred("weather", "recorded")),
    ("recorded ( sample.seen_by.one )", _pred("seen_by.one", "recorded", sample=True)),
    ("agents > 1 or boxes > 2 and samples > 3", Or((AGENTS, And((BOXES, SAMPLES))))),
    ("(agents > 1 or boxes > 2) and samples > 3", And((Or((AGENTS, BOXES)), SAMPLES))),
    ("not agents > 1 and boxes > 2", And((Not(AGENTS), BOXES))),
    ("not (agents > 1 and boxes > 2)", Not(And((AGENTS, BOXES)))),
    ("NOT not agents > 1", Not(Not(AGENTS))),
    ("agents>1 AND boxes>2 Or samples>3", Or((And((AGENTS, BOXES)), SAMPLES))),
    ("  agents\n>\t1  ", AGENTS),
    ("((agents > 1))", AGENTS),
]

# query, error code, 0-based position of the problem
INVALID: list[tuple[str, str, int]] = [
    ("", "empty", 0),
    (" \n\t", "empty", 0),
    ("agents > 1 or " + "x" * MAX_QUERY_CHARS, "too_long", MAX_QUERY_CHARS),
    ("agents >= 3 ; boxes > 1", "character", 12),
    ("agents ! 3", "character", 7),
    ("agents > \u00e9", "character", 9),
    ('id = "abc', "string", 5),
    ('id = "a\\n"', "escape", 7),
    ('id = "a\\', "escape", 7),
    ("id = 2021_08_22", "digit_text", 5),
    ("agents > 3x_", "digit_text", 9),
    ("agents > " + "9" * 400, "number", 9),
    ("range.min < 10miles", "unit", 14),
    ("agents > 3m", "unit_kind", 9),
    ("range.min < 3s", "unit_kind", 12),
    ("duration > 1km", "unit_kind", 11),
    ("visibility.min < 1m", "unit_kind", 17),
    ("(agents > 1", "syntax", 11),
    ("agents in (1, 2", "syntax", 15),
    ("agents in 1 2", "syntax", 12),
    ("classes has any car", "syntax", 16),
    ("recorded weather", "syntax", 9),
    ("sample boxes > 1", "syntax", 7),
    ("boxes[car > 1", "syntax", 10),
    ("agents > 1 boxes > 2", "trailing", 11),
    ("agents > 1)", "trailing", 10),
    ("(" * (MAX_DEPTH + 1) + "agents > 1" + ")" * (MAX_DEPTH + 1), "depth", MAX_DEPTH),
    ("not " * (MAX_DEPTH + 1) + "agents > 1", "depth", 4 * MAX_DEPTH),
    (">= 3", "field", 0),
    ("and agents > 1", "field", 0),
    ("agents > 1 and", "field", 14),
    ("range. > 1", "field", 7),
    ("agent >= 3", "unknown_field", 0),
    ("Agents >= 3", "unknown_field", 0),
    ("range.mean > 3", "unknown_field", 0),
    ("sample.duration > 1", "scene_only", 0),
    ("time > 1", "sample_only", 0),
    ("samples[car] > 1", "key", 7),
    ("agents[drone] > 0", "agent_type", 7),
    ("agent_types has drone", "agent_type", 16),
    ("agents has 3", "operator", 7),
    ("agents contains 3", "operator", 7),
    ("agents", "operator", 6),
    ("town < x", "operator", 5),
    ("town in a..b", "operator", 5),
    ("classes = car", "operator", 8),
    ("classes in (car)", "operator", 8),
    ("town = 3", "text", 7),
    ("classes has and", "text", 12),
    ("boxes[3] > 1", "text", 6),
    ("agents > many", "value", 9),
    ('agents in (1, "2")', "value", 14),
    ("agents in 5..2", "range", 10),
]

GUIDE = Path(__file__).parents[1] / "docs/guides/search-scenes.md"
SCENE_FIELDS = [name for name, spec in FIELDS.items() if spec.scene]
SAMPLE_FIELDS = [name for name, spec in FIELDS.items() if spec.sample]
SIMPLE = [query for query, tree in VALID if isinstance(tree, Predicate)]
FRAGMENTS = [
    *FIELDS,
    *("sample", ".", "..", "(", ")", "[", "]", ",", "=", "==", "!=", "<", "<=", ">", ">="),
    *("and", "or", "not", "in", "has", "any", "all", "contains", "recorded", "AND", "Not"),
    *("0", "1", "2.5", "-3", "10m", "2km", "5s", "40ms", "7x", "1e9", "00.10", "9" * 320),
    *("car", "pedestrian", "uav", "vehicle", '"a b"', '"', "\\", '"\\"', "\u00e9", "\x00", ";"),
    *(" ", "  ", "\n", "\t", "-", "_", "@", "{", "}", "%s", "{found}", "$(x)", "`x`", "'"),
]


@pytest.mark.parametrize(("query", "expected"), VALID)
def test_a_valid_query_parses_to_its_tree(query: str, expected: Node) -> None:
    assert parse(query) == expected


@pytest.mark.parametrize(("query", "code", "position"), INVALID)
def test_a_wrong_query_says_what_and_where(query: str, code: str, position: int) -> None:
    with pytest.raises(QueryError) as caught:
        parse(query)
    error = caught.value
    assert (error.code, error.position) == (code, position)
    assert str(error) == f"Query error at column {position + 1}: {error.message}"
    assert "{" not in error.message  # every placeholder of the message was filled in


def test_every_error_class_has_a_case() -> None:
    assert {code for _query, code, _position in INVALID} == set(ERRORS)


DRONE = '"drone" is not an agent type. Agent types: vehicle, uav, infrastructure, other.'
SET_OPERATORS = (
    'classes is a set field. After it write "has X", "has any (A, B)" or "has all (A, B)". '
    + 'Found "=".'
)
UNIT = (
    'The unit of "3m" does not fit agents, a count field. A distance takes m or km, '
    + "a duration takes s or ms, and any other number takes no unit."
)
MESSAGES = [
    ("(agents > 1", 'Expected ")", found the end of the query.'),
    ("town = 3", 'Expected text for town, found "3". Put other text in double quotes.'),
    ("agents in 5..2", "This range is empty. Write the smaller number first."),
    ("agents[drone] > 0", DRONE),
    ("classes = car", SET_OPERATORS),
    ("agents > 3m", UNIT),
]


def _message(query: str) -> str:
    with pytest.raises(QueryError) as caught:
        parse(query)
    return caught.value.message


@pytest.mark.parametrize(("query", "message"), MESSAGES)
def test_a_message_says_what_is_allowed(query: str, message: str) -> None:
    assert _message(query) == message


def test_an_unknown_field_lists_the_fields() -> None:
    unknown = _message("agents >= 3 and agent = 2")
    assert unknown.startswith('Unknown field "agent". Fields: id, dataset, town, weather, ')
    per_sample = ", ".join(SAMPLE_FIELDS)
    assert unknown.endswith(f'Per sample, with "sample." in front: {per_sample}.')


def test_the_pointer_marks_the_column_on_one_line() -> None:
    with pytest.raises(QueryError) as caught:
        parse("agents > 1\nand boxes > x")
    assert caught.value.position == 23
    assert caught.value.pointer() == "  agents > 1 and boxes > x\n" + " " * 25 + "^"


def test_an_error_never_echoes_control_characters() -> None:
    with pytest.raises(QueryError) as caught:
        parse('agents > "\x1b[31m\x07"\r\n')
    error = caught.value
    assert error.message == 'Expected a number for agents, found " [31m ".'
    assert error.pointer() == '  agents > " [31m "  \n' + " " * 11 + "^"


def test_an_error_about_a_field_never_echoes_control_characters_from_its_key() -> None:
    # A key in brackets may hold any character, and three messages name the field as typed.
    queries = (
        'boxes["\x1b[31m"] > x',
        'boxes["\x1b]0;x\x07"] > 3m',
        'boxes["\x1b[2J"] has 3',
    )
    for query in queries:
        with pytest.raises(QueryError) as caught:
            parse(query)
        assert "boxes[" in caught.value.message
        assert caught.value.message.isprintable() and str(caught.value).isprintable()


def _value(query: str) -> float | str:
    tree = parse(query)
    assert isinstance(tree, Predicate)
    return tree.values[0]


def test_a_unit_scales_a_number_exactly() -> None:
    """A duration with a unit is the very number that the same time in microseconds
    divided by 1e6 gives, which is how sample times and durations are computed. Scaling
    by 0.001 instead is one bit off for 700 ms, 1400 ms and many more."""
    assert _value("sample.time = 700ms") == 700_000 / 1e6 != 700 * 0.001
    for ms in range(0, 20_000, 7):
        assert _value(f"sample.time = {ms}ms") == ms * 1000 / 1e6, ms
    for us in range(0, 30_000_000, 98_765):
        seconds = f"{us // 1_000_000}.{us % 1_000_000:06d}"
        assert _value(f"duration = {seconds}s") == us / 1e6, seconds
        assert _value(f"duration = {us // 1000}.{us % 1000:03d}ms") == us / 1e6, us
    for metres in range(0, 5_000, 125):
        assert _value(f"range.max = {metres // 1000}.{metres % 1000:03d}km") == metres, metres
    assert _value("range.max = 2km") == 2000.0
    assert _value("sample.time > -250ms") == -0.25


def test_sample_fields_make_a_query_per_sample() -> None:
    assert uses_samples(parse("agents > 1 and sample.boxes > 2"))
    assert not uses_samples(parse("agents > 1 and not boxes > 2"))


def test_every_field_is_accepted_at_its_level() -> None:
    texts = [*SCENE_FIELDS, *(f"sample.{name}" for name in SAMPLE_FIELDS)]
    tree = parse(" and ".join(f"recorded({text})" for text in texts))
    assert [test.field.text for test in predicates(tree)] == texts
    keyed = parse("sample.boxes[car] > 1")
    assert isinstance(keyed, Predicate) and keyed.field.text == "sample.boxes[car]"


def _grown(rng: random.Random, depth: int) -> str:
    roll = rng.random()
    if depth < 4 and roll < 0.3:
        joiner = rng.choice(["and", "or"])
        return f"({_grown(rng, depth + 1)} {joiner} {_grown(rng, depth + 1)})"
    if depth < 4 and roll < 0.4:
        return f"not {_grown(rng, depth + 1)}"
    return rng.choice(SIMPLE)


def test_random_text_never_raises_anything_but_a_query_error() -> None:
    rng = random.Random(20261221)
    for round_number in range(8000):
        kind = round_number % 4
        if kind == 0:
            length = rng.randrange(0, 40)
            text = "".join(chr(rng.randrange(0, 0x2FF)) for _ in range(length))
        elif kind == 1:
            count = rng.randrange(1, 14)
            text = rng.choice(["", " "]).join(rng.choice(FRAGMENTS) for _ in range(count))
        else:
            text = _grown(rng, 0)
        if kind == 3:  # a valid query with one random edit
            cut = rng.randrange(0, len(text) + 1)
            text = text[:cut] + rng.choice(FRAGMENTS) + text[cut + rng.randrange(0, 3) :]
        try:
            parse(text)
        except QueryError as error:
            assert kind != 2, text  # a query grown from valid tests always parses
            assert error.code in ERRORS
            assert 0 <= error.position <= len(text)


def test_the_guide_lists_every_field_and_its_examples_parse() -> None:
    guide = GUIDE.read_text(encoding="utf-8")
    for name in FIELDS:
        assert f"`{name}`" in guide or f"`sample.{name}`" in guide, name
    examples = guide.split("### More examples", 1)[1].split("```text\n", 1)[1].split("```", 1)[0]
    queries = [line for line in examples.splitlines() if line.strip()]
    table = guide.split("| Test | Meaning |", 1)[1].split("\n\n", 1)[0]
    for row in table.splitlines()[2:]:
        queries.extend(re.findall(r"`([^`]+)`", row.split("|")[1]))
    queries.extend(re.findall(r"coperceive scenes search \S+ '([^']+)'", guide))
    assert len(queries) == 17
    for query in queries:
        parse(query)
