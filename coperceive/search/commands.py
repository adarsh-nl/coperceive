# SPDX-License-Identifier: Apache-2.0
"""``coperceive scenes index|search|app|translate``: the scene index and the query language.

``translate`` is the optional plain-English part; it alone loads ``coperceive.search.llm``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import NoReturn, Protocol

from coperceive.search.index import SceneIndexError, build_index
from coperceive.search.language import QueryError, printable
from coperceive.search.service import (
    BUILD_SECONDS,
    REQUESTS,
    answer,
    note_lines,
    run_search,
    search_document,
)

_ROOT_HELP = "Folder that holds the scene folders, directly or one folder below."
_INDEX_HELP = (
    "The index file. Default: ROOT/.coperceive-index/scenes.json. It is never written "
    "inside a scene folder."
)
_QUERY_HELP = (
    "The query, in quotes, for example: 'agents >= 3 and sample.boxes[pedestrian] >= 2'. "
    "The guide docs/guides/search-scenes.md has the full grammar."
)


class _Commands(Protocol):
    """The one method of argparse's subcommand table that this module calls."""

    def add_parser(self, name: str, *, help: str | None = ...) -> argparse.ArgumentParser: ...


def add_parser(sub: _Commands) -> None:
    scenes = sub.add_parser(
        "scenes",
        help="Index a folder of prepared scenes and search it with a query.",
    )
    commands = scenes.add_subparsers(dest="scenes_command", required=True)

    index = commands.add_parser(
        "index",
        help="Build or update the scene index that a search reads. Point data is not read.",
    )
    index.add_argument("root", help=_ROOT_HELP)
    index.add_argument("--index", default=None, metavar="PATH", help=_INDEX_HELP)
    index.add_argument(
        "--rebuild",
        action="store_true",
        help="Index every scene again, including the unchanged ones.",
    )
    index.add_argument("--json", action="store_true", help="Print the report as JSON.")
    index.set_defaults(func=_index)

    find = commands.add_parser(
        "search",
        help="List the scenes, and the samples in them, that match a query.",
    )
    find.add_argument("root", help=_ROOT_HELP)
    find.add_argument("query", help=_QUERY_HELP)
    find.add_argument("--index", default=None, metavar="PATH", help=_INDEX_HELP)
    find.add_argument(
        "--no-check",
        action="store_true",
        help="Do not compare the index with the scene folders before searching.",
    )
    find.add_argument("--json", action="store_true", help="Print the result as JSON.")
    find.set_defaults(func=_search)

    app = commands.add_parser(
        "app",
        help=(
            "Print one answer for the search box of the app's Library as JSON (for the "
            "desktop app). To search yourself, use `scenes index` and `scenes search`."
        ),
    )
    app.add_argument("root", help=_ROOT_HELP)
    app.add_argument(
        "request",
        choices=REQUESTS,
        metavar="REQUEST",
        help=(
            "state: say whether the index is missing or out of date, and change nothing. "
            f"build: index new and changed scenes for about {BUILD_SECONDS:g} seconds, write "
            "the index and say whether there is more to do. search: answer --query from "
            "the index as it is; a search never builds the index."
        ),
    )
    app.add_argument("--query", default="", metavar="QUERY", help="The query of a search request.")
    app.set_defaults(func=_app)

    translate = commands.add_parser(
        "translate",
        help=(
            "Optional: turn a sentence in plain English into a query with a language model "
            "server that runs on this computer. Nothing is sent unless you give --endpoint. "
            "The query is printed, not run."
        ),
    )
    translate.add_argument(
        "sentence",
        help="What to find, in quotes, for example: 'scenes with three or more agents'.",
    )
    translate.add_argument(
        "--endpoint",
        required=True,
        metavar="URL",
        help=(
            "The model server, exactly http://127.0.0.1:PORT (for example "
            "http://127.0.0.1:8080). It receives the description of the query language and "
            "the sentence, nothing about your scenes. Other hosts, https, a user name and a "
            "path are refused, no proxy is used and no redirect is followed."
        ),
    )
    translate.add_argument(
        "--model",
        default="",
        metavar="NAME",
        help="The model name, for a server that needs one.",
    )
    translate.add_argument(
        "--json",
        action="store_true",
        help=(
            "Print the answer as JSON: query, error (the mistake in it) and problem (why "
            "there is no query). Exits 0 whenever it printed an answer."
        ),
    )
    translate.set_defaults(func=_translate)


def _stop(exc: Exception) -> NoReturn:
    """Exit 2 with the error on stderr. Names from disk are data: printed, never obeyed."""
    print(printable(str(exc)), file=sys.stderr)
    raise SystemExit(2)


def _index(args: argparse.Namespace) -> None:
    index_path = None if args.index is None else Path(str(args.index))
    try:
        report = build_index(Path(str(args.root)), index_path, rebuild=bool(args.rebuild))
    except (SceneIndexError, OSError) as exc:
        _stop(exc)
    if args.json:
        print(json.dumps(report.to_json(), indent=2))
    else:
        print(
            f"indexed {len(report.indexed)} reused {len(report.reused)} "
            f"removed {len(report.removed)} failed {len(report.failed)}"
        )
        state = "wrote" if report.written else "unchanged"
        print(f"{state} {printable(str(report.index_path))} ({report.size_bytes} bytes)")
    for path, reason in report.failed:
        print(
            printable(f"Could not index {path}: {reason}.")
            + " Check that the scene folder is complete, then run this command again.",
            file=sys.stderr,
        )
    if report.failed:
        raise SystemExit(1)


def _search(args: argparse.Namespace) -> None:
    index_path = None if args.index is None else Path(str(args.index))
    try:
        result, stale = run_search(
            Path(str(args.root)), str(args.query), index_path, check=not args.no_check
        )
    except QueryError as exc:
        print(f"{exc}\n{exc.pointer()}", file=sys.stderr)
        raise SystemExit(2) from None
    except (SceneIndexError, OSError) as exc:
        _stop(exc)
    if stale is not None and any(stale.values()):
        print(
            f"The scene index is out of date (changed: {len(stale['changed'])}, new or "
            f"unreadable: {len(stale['new'])}, removed: {len(stale['removed'])}). Run "
            "`coperceive scenes index` on this folder to update it; a scene that command "
            "cannot read stays counted here until its folder is repaired or removed. These "
            "results come from the index as it is.",
            file=sys.stderr,
        )
    if args.json:
        print(json.dumps(search_document(result, stale), indent=2))
        return
    # Text for a terminal: the query, ids, paths and class names are printed as printable
    # text only, so none of them can send a control sequence. --json escapes them itself.
    total = result.scenes_searched
    print(f"query: {printable(result.query)}")
    print(f"scenes searched: {total}, matching: {len(result.hits)}")
    for hit in result.hits:
        time_us = "-" if hit.time_us is None else str(hit.time_us)
        sample = "-" if hit.sample_index is None else str(hit.sample_index)
        matched = "scene" if hit.samples_matched is None else str(hit.samples_matched)
        where = f"time_us={time_us}\tsample={sample}\tmatched={matched}"
        print(f"{printable(hit.scene_id)}\t{printable(hit.path)}\t{where}")
    for line in note_lines(result):
        print(line)


def _app(args: argparse.Namespace) -> None:
    # ASCII only, so the answer reads the same whatever encoding the app's pipe has.
    print(json.dumps(answer(Path(str(args.root)), str(args.request), str(args.query))))


def _translate(args: argparse.Namespace) -> None:
    # Imported here: no other scenes command loads the model client.
    from coperceive.search.llm import translation

    found = translation(str(args.sentence), str(args.endpoint), str(args.model))
    if args.json:
        # ASCII only, as for `scenes app`: the desktop app reads this answer.
        print(json.dumps(found.to_json()))
        return
    if found.problem is not None:
        print(found.problem, file=sys.stderr)
        raise SystemExit(2)
    print(found.query)
    if found.error is not None:
        print(f"{found.error}\n{found.error.pointer()}", file=sys.stderr)
        print("Correct the query, then run it with `coperceive scenes search`.", file=sys.stderr)
        raise SystemExit(1)
