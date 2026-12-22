# SPDX-License-Identifier: Apache-2.0
"""The scene query language: tokenizer and recursive-descent parser.

A query is a boolean combination of tests on indexed scene facts, for example
``agents >= 3 and sample.boxes[pedestrian] >= 2``. The grammar and the fields are in
``docs/guides/search-scenes.md``. This module is standard library only. It never
evaluates code and never builds a regular expression from the query: text is compared
by equality or as a plain substring. Every failure is a :class:`QueryError` that says
where the query is wrong and what is allowed there.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass

from coperceive.errors import CoperceiveError
from coperceive.model import AgentType

MAX_QUERY_CHARS = 2000
MAX_DEPTH = 24
COUNT, DISTANCE, DURATION = "count", "distance", "duration"
NUMBER, TEXT, SET = "number", "text", "set"


@dataclass(frozen=True)
class FieldSpec:
    """What a field holds and where it exists. ``keyed`` names what ``field[KEY]`` picks."""

    kind: str
    scene: bool = True
    sample: bool = True
    keyed: str | None = None


FIELDS: dict[str, FieldSpec] = {
    "id": FieldSpec(TEXT, sample=False),
    "dataset": FieldSpec(TEXT, sample=False),
    "town": FieldSpec(TEXT, sample=False),
    "weather": FieldSpec(TEXT, sample=False),
    "time_of_day": FieldSpec(TEXT, sample=False),
    "samples": FieldSpec(COUNT, sample=False),
    "duration": FieldSpec(DURATION, sample=False),
    "agents": FieldSpec(COUNT, keyed="agent type"),
    "agent_types": FieldSpec(SET),
    "boxes": FieldSpec(COUNT, keyed="class"),
    "classes": FieldSpec(SET),
    "range.min": FieldSpec(DISTANCE),
    "range.median": FieldSpec(DISTANCE),
    "range.max": FieldSpec(DISTANCE),
    "agent_distance.min": FieldSpec(DISTANCE),
    "agent_distance.max": FieldSpec(DISTANCE),
    "seen_by.one": FieldSpec(COUNT),
    "seen_by.many": FieldSpec(COUNT),
    "visibility.min": FieldSpec(NUMBER),
    "time": FieldSpec(DURATION, scene=False),
    "index": FieldSpec(COUNT, scene=False),
}
AGENT_TYPES = tuple(item.value for item in AgentType)
KEYWORDS = frozenset(
    {"and", "or", "not", "in", "has", "any", "all", "contains", "recorded", "sample"}
)
# A unit is a decimal exponent on the number as written, so 700ms is exactly the number
# that 700000 microseconds / 1e6 gives. Multiplying by 0.001 is one bit off for many values.
_UNITS = {"m": "", "km": "e3", "s": "", "ms": "e-3"}
_OPERATORS = {
    SET: '"has X", "has any (A, B)" or "has all (A, B)"',
    TEXT: '=, !=, "in (A, B)" or "contains"',
}
_NUMBER_OPERATORS = '=, !=, <, <=, >, >=, "in LOW..HIGH" or "in (A, B)"'
_DIGITS = "0123456789"

# Every way a query can be wrong: code to message. {found} is the offending text.
ERRORS = {
    "empty": "The query is empty. Try: agents >= 2",
    "too_long": "The query is longer than {max_chars} characters. Shorten it.",
    "character": "Unexpected character {found}. Put text with symbols in double quotes.",
    "string": 'This text has no closing double quote (").',
    "escape": 'Inside double quotes a backslash may only be followed by " or \\.',
    "digit_text": 'Text that starts with a digit needs double quotes, for example "2021_08_22".',
    "number": "This number is too large.",
    "unit": "Unknown unit {found}. Units are m, km, s and ms. Put a space after a plain number.",
    "unit_kind": (
        "The unit of {found} does not fit {field}, a {kind} field. A distance takes m or km, "
        "a duration takes s or ms, and any other number takes no unit."
    ),
    "syntax": "Expected {wanted}, found {found}.",
    "trailing": 'Unexpected {found} after a complete test. Join tests with "and" or "or".',
    "depth": 'More than {max_depth} nested "not" or "(" levels. Simplify the query.',
    "field": "Expected a field name, found {found}. {fields}",
    "unknown_field": "Unknown field {found}. {fields}",
    "scene_only": 'The field {found} describes a whole scene. Write it without "sample.".',
    "sample_only": 'The field {found} exists per sample only. Write "sample." in front of it.',
    "key": "The field {found} takes no key in brackets. Only agents[TYPE] and boxes[CLASS] do.",
    "agent_type": "{found} is not an agent type. Agent types: {types}.",
    "operator": "{field} is a {kind} field. After it write {allowed}. Found {found}.",
    "text": "Expected text for {field}, found {found}. Put other text in double quotes.",
    "value": "Expected a number for {field}, found {found}.",
    "range": "This range is empty. Write the smaller number first.",
}
_FIELD_HELP = (
    "Fields: "
    + ", ".join(name for name, spec in FIELDS.items() if spec.scene)
    + '. Per sample, with "sample." in front: '
    + ", ".join(name for name, spec in FIELDS.items() if spec.sample)
    + "."
)
_DETAILS = {
    "max_chars": str(MAX_QUERY_CHARS),
    "max_depth": str(MAX_DEPTH),
    "types": ", ".join(AGENT_TYPES),
    "fields": _FIELD_HELP,
}


class QueryError(CoperceiveError):
    """The query is not valid.

    ``code`` is a key of ``ERRORS`` and ``position`` the 0-based offset of the problem.
    """

    def __init__(self, code: str, message: str, query: str, position: int) -> None:
        self.code = code
        self.message = message
        self.query = query
        self.position = position
        super().__init__(f"Query error at column {position + 1}: {message}")

    def pointer(self) -> str:
        """The query (its first part when it is too long) with a caret under the problem."""
        shown = printable(self.query[: MAX_QUERY_CHARS + 1])
        return f"  {shown}\n  {' ' * self.position}^"


Value = float | str


@dataclass(frozen=True)
class Field:
    """A field as written: its table name, ``sample.`` prefix and ``[KEY]``."""

    name: str
    sample: bool = False
    key: str | None = None

    @property
    def text(self) -> str:
        key = "" if self.key is None else f"[{self.key}]"
        return f"{'sample.' if self.sample else ''}{self.name}{key}"


@dataclass(frozen=True)
class Predicate:
    """One test.

    ``op`` is a comparison, ``in``, ``range``, ``has_any``, ``has_all``, ``contains`` or
    ``recorded``. Numbers are plain counts, metres or seconds.
    """

    field: Field
    op: str
    values: tuple[Value, ...] = ()


@dataclass(frozen=True)
class Not:
    item: Node


@dataclass(frozen=True)
class And:
    items: tuple[Node, ...]


@dataclass(frozen=True)
class Or:
    items: tuple[Node, ...]


Node = Predicate | Not | And | Or


@dataclass(frozen=True)
class _Token:
    kind: str  # word, number, string, op, end, or the symbol itself: ( ) [ ] , . ..
    text: str
    pos: int
    number: float = 0.0  # in metres or seconds when the token has a unit
    unit: str = ""


def parse(query: str) -> Node:
    """The tree of ``query``. Raises :class:`QueryError` and nothing else."""
    parser = _Parser(query)
    node = parser.expr()
    if parser.peek().kind != "end":
        raise parser.fail("trailing", parser.peek())
    return node


def predicates(node: Node) -> Iterator[Predicate]:
    """Every test in the tree, left to right."""
    if isinstance(node, Predicate):
        yield node
    elif isinstance(node, Not):
        yield from predicates(node.item)
    else:
        for item in node.items:
            yield from predicates(item)


def uses_samples(node: Node) -> bool:
    """True when a test reads a ``sample.`` field, so the query is answered per sample."""
    return any(test.field.sample for test in predicates(node))


def _error(code: str, query: str, position: int, **details: str) -> QueryError:
    # A field is shown as typed, and a key in brackets may hold any character: the whole
    # message is made printable, so an error never sends a control sequence to a terminal.
    message = printable(ERRORS[code].format(**{**_DETAILS, **details}))
    return QueryError(code, message, query, position)


def printable(text: str) -> str:
    """``text`` on one line: a line break or any other unprintable character is a space."""
    return "".join(ch if ch.isprintable() else " " for ch in text)


def _shown(token: _Token) -> str:
    return "the end of the query" if token.kind == "end" else f'"{printable(token.text)}"'


def _keyword(token: _Token) -> str | None:
    lowered = token.text.lower()
    return lowered if token.kind == "word" and lowered in KEYWORDS else None


def _is_digit(query: str, at: int) -> bool:
    return at < len(query) and query[at] in _DIGITS


def _word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "_-")


def _tokenize(query: str) -> list[_Token]:
    if not query.strip():
        raise _error("empty", query, 0)
    if len(query) > MAX_QUERY_CHARS:
        raise _error("too_long", query, MAX_QUERY_CHARS)
    tokens: list[_Token] = []
    at = 0
    while at < len(query):
        ch = query[at]
        two = query[at : at + 2]
        end = at + 1
        if ch.isspace():
            pass
        elif two in ("..", "!=", "<=", ">=", "=="):
            end = at + 2
            tokens.append(_Token(".." if two == ".." else "op", two.replace("==", "="), at))
        elif ch in "()[],.":
            tokens.append(_Token(ch, ch, at))
        elif ch in "=<>":
            tokens.append(_Token("op", ch, at))
        elif ch == '"':
            end = _string(query, at, tokens)
        elif _is_digit(query, at) or (ch == "-" and _is_digit(query, at + 1)):
            end = _number(query, at, tokens)
        elif ch.isascii() and (ch.isalpha() or ch == "_"):
            while end < len(query) and _word_char(query[end]):
                end += 1
            tokens.append(_Token("word", query[at:end], at))
        else:
            raise _error("character", query, at, found=repr(ch))
        at = end
    tokens.append(_Token("end", "", len(query)))
    return tokens


def _string(query: str, start: int, tokens: list[_Token]) -> int:
    chars: list[str] = []
    at = start + 1
    while at < len(query):
        if query[at] == '"':
            tokens.append(_Token("string", "".join(chars), start))
            return at + 1
        if query[at] == "\\":
            at += 1
            if query[at : at + 1] not in ('"', "\\"):
                raise _error("escape", query, at - 1)
        chars.append(query[at])
        at += 1
    raise _error("string", query, start)


def _number(query: str, start: int, tokens: list[_Token]) -> int:
    at = start + 1 if query[start] == "-" else start
    while _is_digit(query, at):
        at += 1
    if query[at : at + 1] == "." and _is_digit(query, at + 1):
        at += 1
        while _is_digit(query, at):
            at += 1
    end = at
    while end < len(query) and query[end].isascii() and query[end].isalpha():
        end += 1
    unit = query[at:end]
    if end < len(query) and _word_char(query[end]):
        raise _error("digit_text", query, start)
    if unit and unit not in _UNITS:
        raise _error("unit", query, at, found=f'"{unit}"')
    value = float(query[start:at] + _UNITS.get(unit, ""))
    if not math.isfinite(value):
        raise _error("number", query, start)
    tokens.append(_Token("number", query[start:end], start, value, unit))
    return end


class _Parser:
    def __init__(self, query: str) -> None:
        self.query = query
        self.tokens = _tokenize(query)
        self.at = 0
        self.depth = 0

    def peek(self) -> _Token:
        return self.tokens[self.at]

    def take(self) -> _Token:
        token = self.tokens[self.at]
        if token.kind != "end":
            self.at += 1
        return token

    def fail(self, code: str, token: _Token, **details: str) -> QueryError:
        return _error(code, self.query, token.pos, **{"found": _shown(token), **details})

    def expect(self, kind: str) -> None:
        token = self.take()
        if token.kind != kind:
            raise self.fail("syntax", token, wanted=f'"{kind}"')

    def expr(self) -> Node:
        items = [self.term()]
        while _keyword(self.peek()) == "or":
            self.take()
            items.append(self.term())
        return items[0] if len(items) == 1 else Or(tuple(items))

    def term(self) -> Node:
        items = [self.factor()]
        while _keyword(self.peek()) == "and":
            self.take()
            items.append(self.factor())
        return items[0] if len(items) == 1 else And(tuple(items))

    def factor(self) -> Node:
        token = self.peek()
        negation = _keyword(token) == "not"
        if not negation and token.kind != "(":
            return self.test()
        self.take()
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise self.fail("depth", token)
        if negation:
            node: Node = Not(self.factor())
        else:
            node = self.expr()
            self.expect(")")
        self.depth -= 1
        return node

    def test(self) -> Node:
        if _keyword(self.peek()) == "recorded":
            self.take()
            self.expect("(")
            field = self.field()
            self.expect(")")
            return Predicate(field, "recorded")
        field = self.field()
        kind = FIELDS[field.name].kind
        token = self.take()
        word = _keyword(token)
        if token.kind == "op" and kind != SET and (kind != TEXT or token.text in ("=", "!=")):
            return Predicate(field, token.text, (self.value(field, kind),))
        if word == "in" and kind != SET and self.peek().kind == "(":
            return Predicate(field, "in", self.values(field, kind))
        if word == "in" and kind not in (SET, TEXT):
            first = self.peek()
            low = self.value(field, kind)
            self.expect("..")
            high = self.value(field, kind)
            if isinstance(low, float) and isinstance(high, float) and low > high:
                raise self.fail("range", first)
            return Predicate(field, "range", (low, high))
        if word == "has" and kind == SET:
            mode = _keyword(self.peek())
            if mode not in ("any", "all"):
                return Predicate(field, "has_all", (self.value(field, kind),))
            self.take()
            values = self.values(field, kind)
            several = mode == "any" and len(values) > 1
            return Predicate(field, "has_any" if several else "has_all", values)
        if word == "contains" and kind == TEXT:
            return Predicate(field, "contains", (self.value(field, kind),))
        allowed = _OPERATORS.get(kind, _NUMBER_OPERATORS)
        raise self.fail("operator", token, field=field.text, kind=kind, allowed=allowed)

    def field(self) -> Field:
        first = self.take()
        sample = _keyword(first) == "sample"
        if sample:
            self.expect(".")
        elif first.kind != "word" or _keyword(first) is not None:
            raise self.fail("field", first)
        parts = [self.word()] if sample else [first.text]
        while self.peek().kind == ".":
            self.take()
            parts.append(self.word())
        name = ".".join(parts)
        spec = FIELDS.get(name)
        if spec is None:
            raise self.fail("unknown_field", first, found=f'"{name}"')
        if sample and not spec.sample:
            raise self.fail("scene_only", first, found=f'"{name}"')
        if not sample and not spec.scene:
            raise self.fail("sample_only", first, found=f'"{name}"')
        key: str | None = None
        if self.peek().kind == "[":
            bracket = self.take()
            if spec.keyed is None:
                raise self.fail("key", bracket, found=f'"{name}"')
            key = self.text(Field(name, sample), spec.keyed == "agent type")
            self.expect("]")
        return Field(name, sample, key)

    def word(self) -> str:
        token = self.take()
        if token.kind != "word":
            raise self.fail("field", token)
        return token.text

    def text(self, field: Field, agent_type: bool) -> str:
        token = self.take()
        if token.kind != "string" and (token.kind != "word" or _keyword(token) is not None):
            raise self.fail("text", token, field=field.text)
        if agent_type and token.text not in AGENT_TYPES:
            raise self.fail("agent_type", token)
        return token.text

    def value(self, field: Field, kind: str) -> Value:
        if kind in (TEXT, SET):
            return self.text(field, field.name == "agent_types")
        token = self.take()
        if token.kind != "number":
            raise self.fail("value", token, field=field.text)
        if token.unit and (DISTANCE if token.unit in ("m", "km") else DURATION) != kind:
            raise self.fail("unit_kind", token, field=field.text, kind=kind)
        return token.number

    def values(self, field: Field, kind: str) -> tuple[Value, ...]:
        self.expect("(")
        items = [self.value(field, kind)]
        while self.peek().kind == ",":
            self.take()
            items.append(self.value(field, kind))
        self.expect(")")
        return tuple(items)
