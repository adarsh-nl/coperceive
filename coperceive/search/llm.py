# SPDX-License-Identifier: Apache-2.0
"""Plain English to a scene query, by a language model that runs on this computer.

Optional and off by default: nothing calls this module unless the user names a model
server, with ``coperceive scenes translate --endpoint`` or in the plain-English part of the
Library's search box. Index, search and the search box's own requests never import it.

The server must be given as exactly ``http://127.0.0.1:PORT``. The address is checked in
:func:`translate`, the function that sends the request, and the request goes to an address
built from the checked port alone. No proxy is used and no redirect is followed. The
request carries the description of the query language (:func:`grammar_text`) and the
user's sentence, and nothing about the scenes. It uses the OpenAI-style chat endpoint
``/v1/chat/completions`` that local model servers commonly offer.

The model's answer is a query for the user to read, change and run. It is checked with
:func:`coperceive.search.language.parse`, so a wrong translation shows as a query error,
and it is never run here.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import IO, cast

from coperceive.errors import CoperceiveError
from coperceive.search.language import (
    AGENT_TYPES,
    FIELDS,
    KEYWORDS,
    MAX_QUERY_CHARS,
    QueryError,
    parse,
    printable,
)

ENDPOINT_FORM = "http://127.0.0.1:PORT"
ENDPOINT_EXAMPLE = "http://127.0.0.1:8080"
CHAT_PATH = "/v1/chat/completions"
# Seconds to wait for each step of the exchange (connecting, each read); no further read of
# the body starts once this has passed since the request. A server that is slow at every step
# can take longer; the desktop app stops the command after two minutes in any case.
TIMEOUT_S = 60.0
MAX_ANSWER_BYTES = 1_000_000
MAX_SENTENCE_CHARS = 2000
MAX_MODEL_CHARS = 200
# The query the model wrote is cut to this many characters: room past the parser's limit,
# so that the parser is what says the query is too long (the search box takes as many).
MAX_QUERY_SHOWN = 2 * MAX_QUERY_CHARS
MAX_TOKENS = 256

# What each field is, in the words of the user guide. A test requires one for every field.
MEANINGS = {
    "id": "the scene id",
    "dataset": "the adapter that prepared the scene, for example opv2v, v2xset or griffin",
    "town": "the last part of the map name, for example Town03",
    "weather": (
        "the weather in the dataset's own words, when the scene states it; for griffin one "
        "text such as Noon+softrain+clear+nowind, so use contains with a whole word: norain, "
        "softrain, clear or foggy (norain contains rain too)"
    ),
    "time_of_day": (
        "the time of day in the dataset's own word, when the scene states it; for griffin "
        "Noon, Sunset or Night"
    ),
    "samples": "the number of samples (distinct pose times)",
    "duration": "the time from the first to the last sample",
    "agents": "agents; per sample, the agents with a pose at that sample",
    "agent_types": "the agent types present",
    "boxes": "annotation boxes, one for each agent that annotates an object",
    "classes": "the object classes with at least one box",
    "range.min": "the smallest horizontal distance from a box to the agent that recorded it",
    "range.median": "the median horizontal distance from a box to the agent that recorded it",
    "range.max": "the largest horizontal distance from a box to the agent that recorded it",
    "agent_distance.min": "the smallest horizontal distance between two agents",
    "agent_distance.max": "the largest horizontal distance between two agents",
    "seen_by.one": "tracked objects that only one agent has in its box list",
    "seen_by.many": "tracked objects that more than one agent has in its box list",
    "visibility.min": "the smallest visibility value stored with a box",
    "time": "the time since the scene's first sample",
    "index": "the sample's number, from 0",
}
# Sentences and their queries, shown to the model. A test parses every query.
EXAMPLES = (
    ("scenes with at least three agents", "agents >= 3"),
    (
        "moments with two or more pedestrians and a box closer than 10 metres",
        "sample.boxes[pedestrian] >= 2 and sample.range.min < 10m",
    ),
    ("Griffin scenes with a drone", "dataset = griffin and agents[uav] >= 1"),
    ("scenes longer than 10 seconds without trucks", "duration > 10s and not classes has truck"),
    ("moments when two agents are more than 80 m apart", "sample.agent_distance.max > 80m"),
    (
        "Griffin scenes at night with soft rain",
        "dataset = griffin and time_of_day = Night and weather contains softrain",
    ),
)
_KINDS = {
    "count": "a number",
    "number": "a number",
    "distance": "a distance",
    "duration": "a duration",
    "text": "text",
    "set": "a set",
}

_NO_ENDPOINT = (
    "No model server is set. Start a language model server on this computer and enter its "
    f"address, {ENDPOINT_FORM}, for example {ENDPOINT_EXAMPLE}."
)
_ENDPOINT = (
    "The model server address {shown} cannot be used: {reason}. Enter it as {form}, for "
    "example {example}."
)


class TranslationRefused(CoperceiveError):
    """No query: the address, the sentence or the model server's answer cannot be used.

    The message says what happened and what to do.
    """


def _refuse_endpoint(endpoint: str, reason: str) -> TranslationRefused:
    shown = f'"{printable(endpoint[:120])}"'
    message = _ENDPOINT.format(
        shown=shown, reason=reason, form=ENDPOINT_FORM, example=ENDPOINT_EXAMPLE
    )
    return TranslationRefused(message)


def endpoint_port(endpoint: str) -> int:
    """The port of ``endpoint``, which must be exactly ``http://127.0.0.1:PORT``.

    Scheme ``http``, host ``127.0.0.1`` written that way, an explicit port from 1 to
    65535 in ASCII digits without a leading zero, no user name or password, and nothing
    after the port. Anything else raises :class:`TranslationRefused`.
    """
    if not endpoint.strip():
        raise TranslationRefused(_NO_ENDPOINT)
    scheme, separator, rest = endpoint.partition("://")
    if not separator:
        raise _refuse_endpoint(endpoint, "it does not start with http://")
    if scheme != "http":
        reason = (
            f"it starts with {printable(scheme)[:20]}://, and only http:// is used. The server "
            "runs on this computer, so the request never crosses a network"
        )
        raise _refuse_endpoint(endpoint, reason)
    authority = rest
    for mark in "/?#":
        authority = authority.split(mark, 1)[0]
    if "@" in authority:
        reason = "a user name or password in the address is not used"
        raise _refuse_endpoint(endpoint, reason)
    if authority != rest:
        reason = f"it has more after the port; write no path, the app adds {CHAT_PATH} itself"
        raise _refuse_endpoint(endpoint, reason)
    host, colon, port = authority.rpartition(":")
    if not colon:
        host, port = authority, ""
    if host != "127.0.0.1":
        reason = (
            "the host must be exactly 127.0.0.1. Other names, localhost included, and other "
            "addresses are refused, so that the request cannot leave this computer"
        )
        raise _refuse_endpoint(endpoint, reason)
    if not port:
        raise _refuse_endpoint(endpoint, "it has no port")
    digits = port.isascii() and port.isdigit()
    if not digits or port.startswith("0") or len(port) > 5 or int(port) > 65535:
        raise _refuse_endpoint(endpoint, "the port must be a number from 1 to 65535")
    return int(port)


def grammar_text() -> str:
    """The description of the query language that is sent to the model, with no scene data."""
    lines = [
        "You translate a description of driving scenes into one query of the Coperceive "
        "scene query language. Answer with the query only, on one line, with no "
        "explanation and no quotes or code marks around it.",
        "",
        "A query is one or more tests joined with and, or, not and parentheses; and binds "
        "tighter than or. The tests:",
        "- FIELD = VALUE, FIELD != VALUE (number and text fields); number fields also <, <=, >, >=",
        "- FIELD in LOW..HIGH (numbers, both ends included); FIELD in (A, B) (one of a list)",
        "- FIELD contains TEXT (text fields)",
        "- FIELD has X, FIELD has any (A, B), FIELD has all (A, B) (set fields)",
        "- recorded(FIELD): the scene has a value for the field",
        "A field alone describes the whole scene. With sample. in front it describes one "
        "sample (one moment), and the query then finds the moments where it is true.",
        "A distance takes the unit m or km, a duration s or ms; other numbers take no unit. "
        "Text is a word (letters, digits, _ and -, starting with a letter or _) or anything "
        "in double quotes. Reserved words: " + ", ".join(sorted(KEYWORDS)) + ".",
        "",
        "Fields:",
    ]
    for name, spec in FIELDS.items():
        where = "whole scene only" if not spec.sample else f"per sample only, as sample.{name}"
        if spec.scene and spec.sample:
            where = f"whole scene, or per sample as sample.{name}"
        lines.append(f"- {name}: {_KINDS[spec.kind]}, {where}; {MEANINGS[name]}")
    lines += [
        "- agents[TYPE]: agents of one type; TYPE is one of " + ", ".join(AGENT_TYPES),
        "- boxes[CLASS]: boxes of one object class, for example boxes[car]",
        "",
        "Examples:",
    ]
    for sentence, query in EXAMPLES:
        lines.append(f"Sentence: {sentence}")
        lines.append(f"Query: {query}")
    return "\n".join(lines)


def request_body(sentence: str, model: str = "") -> dict[str, object]:
    """What is sent: the grammar, the sentence and the settings of the answer. Nothing else."""
    body: dict[str, object] = {
        "messages": [
            {"role": "system", "content": grammar_text()},
            {"role": "user", "content": sentence},
        ],
        "temperature": 0,
        "max_tokens": MAX_TOKENS,
        "stream": False,
    }
    if model:
        body["model"] = model
    return body


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is never followed: the answer stays an HTTP error with its 3xx status."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


# An empty proxy table: the proxy variables of the environment and of the system are not
# read, so the request goes to 127.0.0.1 itself.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _RefuseRedirect())


def query_line(content: str) -> str:
    """The query in a model's message: its first line that is not a code fence, without
    surrounding backticks, printable and at most ``MAX_QUERY_SHOWN`` characters."""
    for line in content.splitlines():
        text = line.strip()
        if text.startswith("```"):
            inner = text[3:]
            if not inner.endswith("```"):
                continue  # an opening fence, perhaps with a language name, or a closing one
            text = inner[:-3]
        text = text.strip()
        if len(text) >= 2 and text.startswith("`") and text.endswith("`"):
            text = text[1:-1].strip()
        if text:
            return printable(text)[:MAX_QUERY_SHOWN]
    return ""


def translate(
    sentence: str, endpoint: str, model: str = "", *, timeout_s: float = TIMEOUT_S
) -> str:
    """The model's query for ``sentence``: one line of text, not checked and never run.

    Raises :class:`TranslationRefused` and nothing else.
    """
    port = endpoint_port(endpoint)  # checked here, where the request is sent
    text = sentence.strip()
    if not text:
        raise TranslationRefused(
            "Describe the scenes first, for example: scenes with three or more agents."
        )
    if len(text) > MAX_SENTENCE_CHARS:
        raise TranslationRefused(
            f"The description is longer than {MAX_SENTENCE_CHARS} characters. Shorten it."
        )
    name = model.strip()
    if len(name) > MAX_MODEL_CHARS:
        raise TranslationRefused(
            f"The model name is longer than {MAX_MODEL_CHARS} characters. Check it."
        )
    base = f"http://127.0.0.1:{port}"
    request = urllib.request.Request(
        base + CHAT_PATH,
        data=json.dumps(request_body(text, name)).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    timed_out = TranslationRefused(
        f"The model server at {base} did not answer within {timeout_s:g} seconds. A large "
        "model on this computer can be slow: try a smaller model, or try again."
    )
    deadline = time.monotonic() + timeout_s
    try:
        with _OPENER.open(request, timeout=timeout_s) as response:
            raw = _read(cast(http.client.HTTPResponse, response), deadline, base, timed_out)
    except urllib.error.HTTPError as exc:
        exc.close()
        if 300 <= exc.code < 400:
            raise TranslationRefused(
                f"The model server at {base} answered with a redirect (HTTP {exc.code}), which "
                f"is not followed. Enter the address of the server itself, {ENDPOINT_FORM}."
            ) from None
        raise TranslationRefused(
            f"The model server at {base} answered HTTP {exc.code}. Check that it offers "
            f"{CHAT_PATH} and, if it needs one, the model name; then try again."
        ) from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise timed_out from None
        reason = printable(str(exc.reason))
        raise TranslationRefused(
            f"Nothing answered at {base} ({reason}). Start the model server, or check the port."
        ) from None
    except TimeoutError:
        raise timed_out from None
    except (OSError, http.client.HTTPException) as exc:
        raise TranslationRefused(
            f"The connection to the model server at {base} failed ({printable(str(exc))}). "
            "Try again; if it keeps happening, restart the model server."
        ) from None
    return _query_from(raw, base)


def _read(
    response: http.client.HTTPResponse,
    deadline: float,
    base: str,
    timed_out: TranslationRefused,
) -> bytes:
    """The body of the answer, at most ``MAX_ANSWER_BYTES``, read before ``deadline``."""
    chunks: list[bytes] = []
    size = 0
    while True:
        if time.monotonic() > deadline:
            raise timed_out
        chunk = response.read1(65536)
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > MAX_ANSWER_BYTES:
            raise TranslationRefused(
                f"The model server at {base} sent an answer longer than {MAX_ANSWER_BYTES} "
                "bytes, so it was not read. Check that the address is the model server's."
            )
        chunks.append(chunk)


def _query_from(raw: bytes, base: str) -> str:
    """The query in the OpenAI-style chat answer ``raw``: ``choices[0].message.content``."""
    unreadable = TranslationRefused(
        f"The model server at {base} did not answer as an OpenAI-style chat server does. "
        f"Check that the address is the model server's and that it offers {CHAT_PATH}."
    )
    try:
        document: object = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        # RecursionError: JSON nested deeper than the decoder goes, for example b"[" * 100000.
        raise unreadable from None
    content = _member(_first(_member(document, "choices")), "message")
    content = _member(content, "content")
    if not isinstance(content, str):
        raise unreadable
    query = query_line(content)
    if not query:
        raise TranslationRefused(
            "The model answered with an empty message. Describe the scenes in other words, "
            "or write the query yourself."
        )
    return query


def _member(value: object, key: str) -> object:
    return cast(dict[str, object], value).get(key) if isinstance(value, dict) else None


def _first(value: object) -> object:
    items = cast(list[object], value) if isinstance(value, list) else []
    return items[0] if items else None


@dataclass(frozen=True)
class Translation:
    """One translation: ``query`` the model's query (never run), ``error`` the mistake the
    parser finds in it, and ``problem`` why there is no query."""

    query: str | None
    error: QueryError | None
    problem: str | None

    def to_json(self) -> dict[str, object]:
        """What ``coperceive scenes translate --json`` prints and the app shows."""
        error = None
        if self.error is not None:
            error = {
                "code": self.error.code,
                "message": str(self.error),
                "position": self.error.position,
                "pointer": self.error.pointer(),
            }
        return {"query": self.query, "error": error, "problem": self.problem}


def translation(
    sentence: str, endpoint: str, model: str = "", *, timeout_s: float = TIMEOUT_S
) -> Translation:
    """Translate ``sentence`` and check the query with the parser; nothing is searched."""
    try:
        query = translate(sentence, endpoint, model, timeout_s=timeout_s)
    except TranslationRefused as exc:
        return Translation(None, None, str(exc))
    try:
        parse(query)
    except QueryError as exc:
        return Translation(query, exc, None)
    return Translation(query, None, None)
