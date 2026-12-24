# SPDX-License-Identifier: Apache-2.0
"""The optional plain-English part of scene search: ``coperceive.search.llm``, the command
``coperceive scenes translate`` and the server's translate route.

No real language model is used. Each test starts a made-up model server on 127.0.0.1 with
a free port, which records what it receives and answers as a test sets it up to.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from coperceive.app.server import create_app
from coperceive.cli import main
from coperceive.search import evaluate, llm, service
from coperceive.search.index import INDEX_DIR, build_index
from coperceive.search.language import AGENT_TYPES, FIELDS, parse
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_scene_index import write_library

TRANSLATE = "/api/scene-search/translate"
_HEADERS = {"X-Coperceive-Request": "1"}
# A sentence with what a shell or a command line could misread: quotes, $, backticks, a
# leading "-" and text outside ASCII.
TRICKY = '-3 cars, "two" pedestrians, $HOME `id` $(id); straße 日本'

Reply = tuple[int, dict[str, str], bytes]


@dataclass(frozen=True)
class Seen:
    """One request the made-up server received; header names in lower case."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes


class _QuietServer(ThreadingHTTPServer):
    """A reply to a client that has gone (the timeout test) is not printed as an error."""

    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        return None


class FakeModel:
    """A made-up model server on 127.0.0.1. ``answer`` makes each reply; every request is
    recorded in ``seen``."""

    def __init__(self, answer: Callable[[Seen], Reply]) -> None:
        self.seen: list[Seen] = []
        self.answer = answer
        model = self

        class Handler(BaseHTTPRequestHandler):
            def _any(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                headers = {key.lower(): str(value) for key, value in self.headers.items()}
                seen = Seen(self.command, self.path, headers, self.rfile.read(length))
                model.seen.append(seen)
                status, headers, body = model.answer(seen)
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                self._any()

            def do_GET(self) -> None:
                self._any()

            def log_message(self, format: str, *args: Any) -> None:
                return None

        self.server = _QuietServer(("127.0.0.1", 0), Handler)
        self.endpoint = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def sent(self) -> dict[str, Any]:
        """The JSON body of the one request received."""
        assert len(self.seen) == 1, self.seen
        return json.loads(self.seen[0].body.decode("utf-8"))

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def chat(content: str) -> Reply:
    """An OpenAI-style chat answer with ``content`` as the model's message."""
    body = {"choices": [{"index": 0, "message": {"role": "assistant", "content": content}}]}
    return 200, {"Content-Type": "application/json"}, json.dumps(body).encode("utf-8")


@pytest.fixture
def serve() -> Iterator[Callable[[Callable[[Seen], Reply]], FakeModel]]:
    started: list[FakeModel] = []

    def start(answer: Callable[[Seen], Reply]) -> FakeModel:
        model = FakeModel(answer)
        started.append(model)
        return model

    yield start
    for model in started:
        model.close()


def _client(root: Path, token: str | None = None) -> Any:
    # Any on purpose: the tests read only status codes and JSON bodies.
    app: FastAPI = create_app(root=root, token=token)
    return TestClient(app)


def _free_port() -> int:
    """A port where nothing listens (it was free a moment ago)."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _nothing_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("a request was sent")

    monkeypatch.setattr("coperceive.search.llm._OPENER.open", refuse)


@pytest.mark.parametrize("port", [1, 8080, 65535])
def test_the_model_server_is_exactly_http_127_0_0_1_and_a_port(port: int) -> None:
    assert llm.endpoint_port(f"http://127.0.0.1:{port}") == port


@pytest.mark.parametrize(
    ("endpoint", "reason"),
    [
        ("http://localhost:8080", "the host must be exactly 127.0.0.1"),
        ("http://127.0.0.2:8080", "the host must be exactly 127.0.0.1"),
        ("http://127.1:8080", "the host must be exactly 127.0.0.1"),
        ("http://2130706433:8080", "the host must be exactly 127.0.0.1"),
        ("http://[::1]:8080", "the host must be exactly 127.0.0.1"),
        ("http://0.0.0.0:8080", "the host must be exactly 127.0.0.1"),
        ("http://model.example.edu:8080", "the host must be exactly 127.0.0.1"),
        ("http://127.0.0.1.example.edu:8080", "the host must be exactly 127.0.0.1"),
        ("https://127.0.0.1:8443", "only http:// is used"),
        ("HTTP://127.0.0.1:8080", "only http:// is used"),
        ("file:///etc/passwd", "only http:// is used"),
        (" http://127.0.0.1:8080", "only http:// is used"),
        ("127.0.0.1:8080", "it does not start with http://"),
        ("http://user@127.0.0.1:8080", "a user name or password"),
        ("http://user:secret@127.0.0.1:8080", "a user name or password"),
        ("http://127.0.0.1:8080@model.example.edu", "a user name or password"),
        ("http://127.0.0.1", "it has no port"),
        ("http://127.0.0.1:", "it has no port"),
        ("http://127.0.0.1:0", "the port must be a number from 1 to 65535"),
        ("http://127.0.0.1:08080", "the port must be a number from 1 to 65535"),
        ("http://127.0.0.1:65536", "the port must be a number from 1 to 65535"),
        ("http://127.0.0.1:123456", "the port must be a number from 1 to 65535"),
        ("http://127.0.0.1:-80", "the port must be a number from 1 to 65535"),
        ("http://127.0.0.1:８０８０", "the port must be a number from 1 to 65535"),
        ("http://127.0.0.1:8080\n", "the port must be a number from 1 to 65535"),
        ("http://127.0.0.1:8080/", "it has more after the port"),
        ("http://127.0.0.1:8080/v1/chat/completions", "it has more after the port"),
        ("http://127.0.0.1:8080?next=x", "it has more after the port"),
        ("http://127.0.0.1:8080#x", "it has more after the port"),
    ],
)
def test_any_other_address_is_refused_with_the_reason_and_the_form(
    endpoint: str, reason: str
) -> None:
    with pytest.raises(llm.TranslationRefused) as refused:
        llm.endpoint_port(endpoint)
    message = str(refused.value)
    assert message.startswith("The model server address "), message
    assert reason in message, message
    assert message.endswith("Enter it as http://127.0.0.1:PORT, for example http://127.0.0.1:8080.")
    assert "\n" not in message


def test_a_refused_address_is_never_contacted(
    serve: Callable[[Callable[[Seen], Reply]], FakeModel],
) -> None:
    model = serve(lambda _seen: chat("agents >= 3"))
    port = model.server.server_port
    for endpoint in (
        f"http://localhost:{port}",
        f"https://127.0.0.1:{port}",
        f"http://user@127.0.0.1:{port}",
        f"http://127.0.0.1:{port}/v1",
        f"http://[::1]:{port}",
        f"http://127.1:{port}",
    ):
        found = llm.translation("scenes with three agents", endpoint)
        assert found.query is None and found.error is None, endpoint
        assert (found.problem or "").startswith("The model server address "), endpoint
    assert model.seen == []
    # The address it accepts is the one that is asked.
    assert llm.translation("scenes with three agents", model.endpoint).query == "agents >= 3"
    assert [seen.method for seen in model.seen] == ["POST"]


def test_it_is_off_by_default_and_sends_nothing_without_an_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _nothing_sent(monkeypatch)
    found = llm.translation("scenes with three agents", "")
    assert found.problem is not None
    assert found.problem.startswith("No model server is set. ")
    # The command has no default address: without --endpoint it does not run.
    with pytest.raises(SystemExit) as stopped:
        main(["scenes", "translate", "scenes with three agents"])
    assert stopped.value.code == 2
    assert "--endpoint" in capsys.readouterr().err
    # The route asks nothing either when the page sends no address.
    reply = _client(tmp_path).post(
        TRANSLATE, headers=_HEADERS, json={"sentence": "three agents", "endpoint": ""}
    )
    assert reply.status_code == 200
    assert reply.json()["problem"].startswith("No model server is set. ")


def test_nothing_of_index_search_or_the_search_box_loads_the_model_client() -> None:
    # A process of its own, so that no other test has loaded the module already.
    probe = (
        "import sys, coperceive.search.commands, coperceive.search.service, "
        "coperceive.search.index, coperceive.search.evaluate, coperceive.app.server; "
        "print('coperceive.search.llm' in sys.modules)"
    )
    shown = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=120
    )
    assert shown.stdout.strip() == "False", shown.stderr
    search = Path(service.__file__).parent
    for name in ("index.py", "evaluate.py", "language.py", "service.py", "__init__.py"):
        assert "llm" not in (search / name).read_text(encoding="utf-8"), name


def test_the_request_carries_the_grammar_and_the_sentence_only(
    serve: Callable[[Callable[[Seen], Reply]], FakeModel], tmp_path: Path
) -> None:
    model = serve(lambda _seen: chat("agents >= 3"))
    found = llm.translation(TRICKY, model.endpoint, "a-model:7b")
    assert found.query == "agents >= 3"
    [seen] = model.seen
    assert (seen.method, seen.path) == ("POST", "/v1/chat/completions")
    assert seen.headers["host"] == f"127.0.0.1:{model.server.server_port}"
    assert seen.headers["content-type"] == "application/json"
    assert not set(seen.headers) & {"authorization", "cookie", "proxy-authorization"}
    body = model.sent()
    assert body == llm.request_body(TRICKY, "a-model:7b")
    assert body == {
        "messages": [
            {"role": "system", "content": llm.grammar_text()},
            {"role": "user", "content": TRICKY},
        ],
        "temperature": 0,
        "max_tokens": llm.MAX_TOKENS,
        "stream": False,
        "model": "a-model:7b",
    }
    # Without a model name there is no model key.
    assert "model" not in llm.request_body("three agents")

    # Through the route, from an empty folder and from a folder with scenes and an index,
    # the server receives the same bytes: nothing about the scenes goes with them.
    sent: list[bytes] = []
    for root in (tmp_path / "empty", write_library(tmp_path / "scenes")):
        root.mkdir(exist_ok=True)
        if root.name == "scenes":
            build_index(root)
        model.seen.clear()
        request = {"sentence": TRICKY, "endpoint": model.endpoint, "model": "a-model:7b"}
        reply = _client(root).post(TRANSLATE, headers=_HEADERS, json=request)
        assert reply.json() == {"query": "agents >= 3", "error": None, "problem": None}
        sent.append(model.seen[0].body)
    assert sent[0] == sent[1]
    assert json.loads(sent[0]) == llm.request_body(TRICKY, "a-model:7b")


def test_the_grammar_names_every_field_and_agent_type_and_its_examples_parse() -> None:
    text = llm.grammar_text()
    assert set(llm.MEANINGS) == set(FIELDS)
    for name in FIELDS:
        assert f"\n- {name}: " in text, name
    for agent_type in AGENT_TYPES:
        assert agent_type in text, agent_type
    for sentence, query in llm.EXAMPLES:
        parse(query)
        assert f"Sentence: {sentence}\nQuery: {query}" in text
    assert text == llm.grammar_text(), "the same text every time"


def test_the_translation_is_shown_and_never_run(
    serve: Callable[[Callable[[Seen], Reply]], FakeModel],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = write_library(tmp_path / "scenes")

    def never(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("a translation was run as a search")

    for module, name in ((evaluate, "search"), (service, "search"), (service, "answer")):
        monkeypatch.setattr(module, name, never)
    model = serve(lambda _seen: chat("agents >= 3 and sample.boxes[car] >= 1"))
    request = {"sentence": "three agents and a car", "endpoint": model.endpoint}
    reply = _client(root).post(TRANSLATE, headers=_HEADERS, json=request)
    assert reply.status_code == 200
    assert reply.json() == {
        "query": "agents >= 3 and sample.boxes[car] >= 1",
        "error": None,
        "problem": None,
    }
    assert not (root / INDEX_DIR).exists(), "a translation builds no index"


def test_a_query_the_parser_refuses_comes_back_with_its_error(
    serve: Callable[[Callable[[Seen], Reply]], FakeModel], tmp_path: Path
) -> None:
    model = serve(lambda _seen: chat("agents >= three"))
    found = llm.translation("three agents", model.endpoint)
    assert (found.query, found.problem) == ("agents >= three", None)
    assert found.error is not None and found.error.code == "value"
    shown = found.to_json()
    # The same error, word for word, as a search with that query gets in the search box.
    search = service.answer(tmp_path, "search", "agents >= three")
    assert shown["error"] == search["error"]
    assert shown["query"] == "agents >= three"


@pytest.mark.parametrize(
    ("content", "query"),
    [
        ("agents >= 3", "agents >= 3"),
        ("  agents >= 3  \n", "agents >= 3"),
        ("```\nagents >= 3\n```", "agents >= 3"),
        ("```text\nagents >= 3\n```\nThis finds scenes with three agents.", "agents >= 3"),
        ("```agents >= 3```", "agents >= 3"),
        ("`agents >= 3`", "agents >= 3"),
        ("\n\nagents >= 3\nThat is the query.", "agents >= 3"),
        ('town = "Town 03"', 'town = "Town 03"'),
        ("agents\t>= 3\x1b[31m", "agents >= 3 [31m"),
        ("```\n```", ""),
        ("", ""),
    ],
)
def test_the_query_is_the_first_line_of_the_message(content: str, query: str) -> None:
    assert llm.query_line(content) == query


def test_a_very_long_message_is_cut_to_what_the_box_holds() -> None:
    assert len(llm.query_line("x" * 10_000)) == llm.MAX_QUERY_SHOWN == 4000


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_not_followed(
    serve: Callable[[Callable[[Seen], Reply]], FakeModel], status: int
) -> None:
    elsewhere = serve(lambda _seen: chat("agents >= 3"))
    target = f"{elsewhere.endpoint}/v1/chat/completions"
    model = serve(lambda _seen: (status, {"Location": target}, b""))
    found = llm.translation("three agents", model.endpoint)
    assert found.query is None
    assert f"answered with a redirect (HTTP {status}), which is not followed" in (
        found.problem or ""
    )
    assert len(model.seen) == 1
    assert elsewhere.seen == []


def test_proxy_settings_are_not_used(
    serve: Callable[[Callable[[Seen], Reply]], FakeModel], monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy = serve(lambda _seen: chat("boxes >= 1"))
    model = serve(lambda _seen: chat("agents >= 3"))
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, proxy.endpoint)
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    assert llm.translation("three agents", model.endpoint).query == "agents >= 3"
    assert len(model.seen) == 1
    assert proxy.seen == []


def _problem(endpoint: str, timeout_s: float = llm.TIMEOUT_S) -> str:
    found = llm.translation("three agents", endpoint, timeout_s=timeout_s)
    assert found.query is None and found.error is None
    assert found.problem is not None
    return found.problem


def test_an_answer_that_cannot_be_used_is_said_in_words(
    serve: Callable[[Callable[[Seen], Reply]], FakeModel], monkeypatch: pytest.MonkeyPatch
) -> None:
    def json_reply(value: object) -> Reply:
        return 200, {"Content-Type": "application/json"}, json.dumps(value).encode("utf-8")

    def fixed(reply: Reply) -> Callable[[Seen], Reply]:
        return lambda _seen: reply

    cases: list[tuple[Reply, str]] = [
        ((500, {}, b"model not loaded"), "answered HTTP 500. Check that it offers"),
        ((404, {}, b""), "answered HTTP 404."),
        ((200, {}, b"<html>not a model</html>"), "did not answer as an OpenAI-style chat server"),
        ((200, {}, b"\xff\xfe"), "did not answer as an OpenAI-style chat server"),
        (json_reply({"choices": []}), "did not answer as an OpenAI-style chat server"),
        (json_reply([1, 2]), "did not answer as an OpenAI-style chat server"),
        ((200, {}, b"[" * 100_000), "did not answer as an OpenAI-style chat server"),
        (json_reply({"choices": [{"message": {"content": 3}}]}), "OpenAI-style"),
        (chat("   \n```\n```"), "The model answered with an empty message."),
    ]
    for reply, words in cases:
        model = serve(fixed(reply))
        problem = _problem(model.endpoint)
        assert words in problem, (reply, problem)
    monkeypatch.setattr(llm, "MAX_ANSWER_BYTES", 50)
    model = serve(lambda _seen: chat("agents >= 3 " * 20))
    assert "sent an answer longer than 50 bytes, so it was not read" in _problem(model.endpoint)


def test_a_server_that_is_not_there_or_too_slow_is_said_in_words(
    serve: Callable[[Callable[[Seen], Reply]], FakeModel],
) -> None:
    port = _free_port()
    problem = _problem(f"http://127.0.0.1:{port}")
    assert problem.startswith(f"Nothing answered at http://127.0.0.1:{port} ("), problem
    assert problem.endswith("Start the model server, or check the port.")

    def slow(_seen: Seen) -> Reply:
        time.sleep(1.5)
        return chat("agents >= 3")

    model = serve(slow)
    started = time.monotonic()
    problem = _problem(model.endpoint, timeout_s=0.3)
    assert time.monotonic() - started < 1.4
    assert f"at {model.endpoint} did not answer within 0.3 seconds" in problem


def test_an_empty_or_long_sentence_or_model_name_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _nothing_sent(monkeypatch)
    endpoint = "http://127.0.0.1:8080"
    cases = [
        (("  \n", endpoint, ""), "Describe the scenes first"),
        (("x" * (llm.MAX_SENTENCE_CHARS + 1), endpoint, ""), "longer than 2000 characters"),
        (("three agents", endpoint, "m" * 201), "The model name is longer than 200"),
    ]
    for (sentence, address, name), words in cases:
        found = llm.translation(sentence, address, name)
        assert words in (found.problem or ""), (sentence[:10], found)


def test_the_command_prints_the_query_and_says_what_is_wrong(
    serve: Callable[[Callable[[Seen], Reply]], FakeModel], capsys: pytest.CaptureFixture[str]
) -> None:
    good = serve(lambda _seen: chat("```\nagents >= 3\n```"))
    capsys.readouterr()
    main(["scenes", "translate", "three agents", "--endpoint", good.endpoint])
    printed = capsys.readouterr()
    assert (printed.out, printed.err) == ("agents >= 3\n", "")

    wrong = serve(lambda _seen: chat("agents >= three"))
    with pytest.raises(SystemExit) as stopped:
        main(["scenes", "translate", "three agents", "--endpoint", wrong.endpoint])
    assert stopped.value.code == 1
    printed = capsys.readouterr()
    assert printed.out == "agents >= three\n"
    assert printed.err.startswith("Query error at column 11: Expected a number for agents")
    assert "  agents >= three\n" + " " * 12 + "^\n" in printed.err
    assert printed.err.endswith("then run it with `coperceive scenes search`.\n")

    with pytest.raises(SystemExit) as stopped:
        main(["scenes", "translate", "three agents", "--endpoint", "http://localhost:8080"])
    assert stopped.value.code == 2
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.startswith('The model server address "http://localhost:8080" cannot')


def test_the_app_and_the_command_give_one_answer_for_any_sentence(
    serve: Callable[[Callable[[Seen], Reply]], FakeModel],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The command and the route get the same reply for each sentence.
    replies = iter(["agents >= 3", "agents >= 3", "agents >= three", "agents >= three"])
    model = serve(lambda _seen: chat(next(replies)))
    client = _client(tmp_path)
    for sentence in (TRICKY, "three agents"):
        # The arguments the desktop app passes (library.rs, query_translate_args): every
        # value joined to its option, and the sentence after "--", so a leading "-" stays text.
        argv = [
            "scenes",
            "translate",
            f"--endpoint={model.endpoint}",
            "--model=a-model:7b",
            "--json",
            "--",
            sentence,
        ]
        capsys.readouterr()
        main(argv)
        printed = capsys.readouterr().out
        assert printed.isascii(), "the app reads ASCII JSON"
        request = {"sentence": sentence, "endpoint": model.endpoint, "model": "a-model:7b"}
        routed = client.post(TRANSLATE, headers=_HEADERS, json=request).json()
        assert json.loads(printed) == routed
        sent = [json.loads(seen.body)["messages"][1]["content"] for seen in model.seen[-2:]]
        assert sent == [sentence, sentence]
    # A refusal is an answer as well, and the command still exits 0 with --json.
    capsys.readouterr()
    main(["scenes", "translate", "--endpoint=https://127.0.0.1:1", "--json", "--", "x"])
    refused = json.loads(capsys.readouterr().out)
    assert refused["query"] is None and refused["error"] is None
    assert "only http:// is used" in refused["problem"]


def test_a_server_with_a_token_does_not_translate(
    serve: Callable[[Callable[[Seen], Reply]], FakeModel], tmp_path: Path
) -> None:
    model = serve(lambda _seen: chat("agents >= 3"))
    headers = {"Authorization": "Bearer secret", **_HEADERS}
    request = {"sentence": "three agents", "endpoint": model.endpoint}
    reply = _client(tmp_path, token="secret").post(TRANSLATE, headers=headers, json=request)
    assert reply.status_code == 400
    assert reply.json()["detail"].startswith("Plain English is translated only by a server ")
    assert model.seen == []
