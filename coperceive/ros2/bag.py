# SPDX-License-Identifier: Apache-2.0
"""Read-only reader for one rosbag2 recording file in the SQLite storage format (``.db3``).

Standard library ``sqlite3`` plus PyYAML for ``metadata.yaml``; nothing of ROS is imported.
The database is opened read-only and immutable, so nothing is written beside the recording
(no journal, no lock file). Tables and columns relied on (like the keys of ``metadata.yaml``
and the first bytes of an MCAP file: from memory, not yet checked against a reference):

- ``topics``: ``id``, ``name``, ``type``, ``serialization_format``;
- ``messages``: ``id``, ``topic_id``, ``timestamp`` (receive time, nanoseconds), ``data``.

One more table is read when it is there: ``message_definitions``, which rosbag2 writes from
the ROS 2 release Iron on (its columns were read in rosbag2's public source).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Collection, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

SQLITE_MAGIC = b"SQLite format 3\x00"
MCAP_MAGIC = b"\x89MCAP"
MAX_MESSAGE_BYTES = 256 * 1024 * 1024  # one serialised message
MAX_METADATA_BYTES = 4 * 1024 * 1024  # metadata.yaml
MAX_METADATA_DEPTH = 16  # collections nested inside each other in metadata.yaml
MAX_METADATA_NUMBER_CHARS = 4096  # an unquoted or tagged value of metadata.yaml
MAX_TOPICS = 10_000  # rows of the topics table
MAX_NAME_CHARS = 256  # a topic name, a type name, a listed file name
MAX_DEFINITION_BYTES = 1024 * 1024  # the definition text of one message type
MAX_SHOWN_CHARS = 80  # of one value of metadata.yaml inside a message
_TABLES = {
    "topics": ("id", "name", "type", "serialization_format"),
    "messages": ("id", "topic_id", "timestamp", "data"),
}
_OTHER_STORAGE = (
    "Only the sqlite3 storage is read. Convert the recording with ROS 2's own tools (for "
    "example `ros2 bag convert` with an output storage of sqlite3), or record with the "
    "sqlite3 storage, then run this command again."
)
_NOT_ROSBAG = (
    "so it is not a rosbag2 SQLite recording this converter knows. Check that the file is "
    "the .db3 that `ros2 bag record` wrote."
)
_SELECT_MESSAGES = (
    "SELECT topic_id, timestamp, "
    "CASE WHEN typeof(data) = 'blob' AND length(data) <= ? THEN data END "
    "FROM messages WHERE topic_id IN ({marks}){window} ORDER BY id"
)
# Counted in Python, not by GROUP BY: a plain scan in table order needs no temporary
# structure in SQLite, and the tally keeps one entry per row of the topics table at most.
_TOPIC_IDS = "SELECT topic_id FROM messages"
_FIRST_TIME = "SELECT min(timestamp) FROM messages"
# The .msg texts of one type. A type is normally listed once; a few rows are enough to see
# that a file lists it more than once.
_SELECT_DEFINITIONS = (
    "SELECT CASE WHEN typeof(encoded_message_definition) = 'text' "
    "AND length(CAST(encoded_message_definition AS BLOB)) <= ? THEN encoded_message_definition END "
    "FROM message_definitions WHERE topic_type = ? AND encoding = 'ros2msg' ORDER BY id LIMIT 8"
)
_HAS_DEFINITIONS = (
    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'message_definitions'"
)


_NO_INTEGER = (
    "{name}: a row of the messages table has no integer topic or time. The file may be "
    "damaged: copy the recording again from where it was made."
)


class BagError(ValueError):
    """The recording cannot be read. The message says what the user can do."""


@dataclass(frozen=True)
class Topic:
    name: str
    type: str
    serialization_format: str


@dataclass(frozen=True)
class Record:
    topic: Topic
    receive_ns: int
    data: bytes | None  # None: larger than MAX_MESSAGE_BYTES, or not a blob


@dataclass(frozen=True)
class Bag:
    file: Path
    folder: Path | None  # the recording's own folder, when there is one
    declared: tuple[tuple[str, str], ...]  # (topic, type) rows of metadata.yaml

    def topics(self) -> dict[str, Topic]:
        """Every topic of the recording by name."""
        with closing(connect(self.file)) as connection:
            found = {topic.name: topic for _, topic in _topic_rows(connection, self.file)}
        for name, declared_type in self.declared:
            if name in found and found[name].type != declared_type:
                raise BagError(
                    f"metadata.yaml gives topic {name!a} the type {_shown(declared_type)}, the "
                    f"database says {found[name].type!a}. They do not belong together: use "
                    "the recording's original copy, or copy the .db3 file into a folder "
                    "without metadata.yaml and give the copy."
                )
        return found

    def first_receive_ns(self) -> int | None:
        """The receive time of the file's first message in nanoseconds; None without one."""
        with closing(connect(self.file)) as connection:
            first = _run(connection, self.file, _FIRST_TIME)[0][0]
        if first is None or isinstance(first, int):
            return first
        raise BagError(_NO_INTEGER.format(name=self.file.name))

    def message_definitions(self, type_name: str) -> list[str]:
        """The ``.msg`` definition texts the recording carries for one message type, with those
        of the types it uses; empty when it carries none. A text that is not readable, or
        larger than :data:`MAX_DEFINITION_BYTES`, is given as an empty text."""
        with closing(connect(self.file)) as connection:
            if not _run(connection, self.file, _HAS_DEFINITIONS):
                return []
            try:
                values = (MAX_DEFINITION_BYTES, type_name)
                rows = connection.execute(_SELECT_DEFINITIONS, values).fetchall()
            except sqlite3.Error as exc:
                raise BagError(_unreadable(self.file, exc)) from None
        return [text if isinstance(text, str) else "" for (text,) in rows]

    def message_counts(
        self, since_ns: int | None = None, until_ns: int | None = None
    ) -> dict[str, int]:
        """Messages per topic name, received in ``[since_ns, until_ns)`` when given. Only each
        message's topic id is fetched, and only the ids of the topics table are counted: a
        message with any other topic id is not."""
        test, bounds = _received(since_ns, until_ns)
        query = f"{_TOPIC_IDS} WHERE {test}" if test else _TOPIC_IDS
        with closing(connect(self.file)) as connection:
            names = dict(_topic_rows(connection, self.file))
            tally = dict.fromkeys(names, 0)
            try:
                for (key,) in connection.execute(query, bounds):
                    if isinstance(key, int) and key in tally:
                        tally[key] += 1
            except sqlite3.Error as exc:
                raise BagError(_unreadable(self.file, exc)) from None
        counts: dict[str, int] = {}
        for key, number in tally.items():
            if number:
                counts[names[key].name] = counts.get(names[key].name, 0) + number
        return counts

    def messages(
        self, names: Collection[str], since_ns: int | None = None, until_ns: int | None = None
    ) -> Iterator[Record]:
        """Every message of the named topics, in the order it was recorded. With bounds, only
        those received in ``[since_ns, until_ns)``: the query leaves the others out, so their
        bytes are never fetched. A row whose time is not an integer is still refused."""
        test, bounds = _received(since_ns, until_ns)
        window = f" AND (typeof(timestamp) != 'integer' OR ({test}))" if test else ""
        with closing(connect(self.file)) as connection:
            rows = _topic_rows(connection, self.file)
            by_id = {key: topic for key, topic in rows if topic.name in names}
            query = _SELECT_MESSAGES.format(marks=",".join("?" * len(by_id)), window=window)
            try:
                values = (MAX_MESSAGE_BYTES, *by_id, *bounds)
                for topic_id, stamp, data in connection.execute(query, values):
                    topic = by_id.get(topic_id)
                    if topic is None or type(stamp) is not int:
                        raise BagError(_NO_INTEGER.format(name=self.file.name))
                    yield Record(topic, stamp, data if type(data) is bytes else None)
            except sqlite3.Error as exc:
                raise BagError(_unreadable(self.file, exc)) from None


def _received(since_ns: int | None, until_ns: int | None) -> tuple[str, tuple[int, ...]]:
    """The SQL test and its values for receive times in ``[since_ns, until_ns)``."""
    tests: list[str] = []
    bounds: list[int] = []
    if since_ns is not None:
        tests.append("timestamp >= ?")
        bounds.append(since_ns)
    if until_ns is not None:
        tests.append("timestamp < ?")
        bounds.append(until_ns)
    return " AND ".join(tests), tuple(bounds)


def open_bag(path: Path) -> Bag:
    """The recording at ``path``: a rosbag2 folder with one ``.db3`` file, or that file.

    A ``metadata.yaml`` beside the file is read either way: it says how the recording is
    stored and compressed and which type each topic has. Its list of files is used, and
    checked, only for a folder: when the user names the file, that file is the one read.
    """
    if path.is_dir():
        folder: Path | None = path
        given_file = False
    elif path.is_file():
        folder = path.parent if (path.parent / "metadata.yaml").is_file() else None
        given_file = True
    else:
        raise BagError(f"{path} does not exist. Give a rosbag2 folder or one .db3 file.")
    declared: tuple[tuple[str, str], ...] = ()
    listed: list[str] = []
    if folder is not None and (folder / "metadata.yaml").is_file():
        declared, entries = _metadata(folder / "metadata.yaml", given_file)
        if not given_file:
            listed = _file_names(folder / "metadata.yaml", entries)
    if given_file:
        files = [path]
    elif listed:
        files = [path / name for name in listed]
    else:  # no metadata.yaml, or one that lists no file
        files = sorted(path.glob("*.db3"))
        if not files and any(path.glob("*.mcap")):
            raise BagError(f"{path} is an MCAP recording. {_OTHER_STORAGE}")
    if len(files) != 1:
        raise BagError(
            f"{path} holds {len(files)} .db3 files. Give one .db3 file: each file of a "
            "recording is converted to its own scene."
        )
    _check_file(files[0])
    return Bag(files[0], folder, declared)


def _metadata(path: Path, given_file: bool) -> tuple[tuple[tuple[str, str], ...], list[object]]:
    """Declared (topic, type) rows and the unchecked file list of one ``metadata.yaml``.

    ``given_file``: the user named the ``.db3`` file beside it, not the folder, which
    changes what a refusal advises."""
    import yaml

    loaded: object = None
    refused: str | None = f"is larger than {MAX_METADATA_BYTES} bytes"
    try:
        if path.stat().st_size <= MAX_METADATA_BYTES:
            text = path.read_text(encoding="utf-8")
            refused = _not_plain(text)
            if refused is None:
                loaded = yaml.safe_load(text)
    except OSError:
        raise
    except Exception as exc:  # on a tagged value the loader also raises IndexError, KeyError, ...
        refused = f"is not readable YAML ({type(exc).__name__})"
    if refused is not None:
        if given_file:
            advice = (
                "It is read because it lies beside the .db3 file. Copy the .db3 file into a "
                "folder without metadata.yaml and give the copy, or restore metadata.yaml as "
                "the recorder wrote it."
            )
        else:
            advice = (
                "Give the .db3 file itself from a folder without metadata.yaml, or restore "
                "the file as the recorder wrote it."
            )
        raise BagError(f"{path} {refused}. {advice}")
    info = _mapping(_mapping(loaded).get("rosbag2_bagfile_information"))
    storage = info.get("storage_identifier")
    if storage != "sqlite3":
        raise BagError(f"{path} names the storage {_shown(storage)}. {_OTHER_STORAGE}")
    if info.get("compression_mode") or info.get("compression_format"):
        raise BagError(
            f"{path} says the recording is compressed. Decompress it with ROS 2's own tools "
            "(for example `ros2 bag convert`), then run this command again."
        )
    declared: list[tuple[str, str]] = []
    for row in _sequence(info.get("topics_with_message_count")):
        topic = _mapping(_mapping(row).get("topic_metadata"))
        name, kind = topic.get("name"), topic.get("type")
        if isinstance(name, str) and isinstance(kind, str):
            declared.append((name, kind))
    return tuple(declared), _sequence(info.get("relative_file_paths"))


def _file_names(path: Path, entries: list[object]) -> list[str]:
    """The file names ``metadata.yaml`` lists, each a plain name inside its folder. Read only
    when the folder is given, so giving the ``.db3`` file itself passes over this list."""
    names: list[str] = []
    for item in entries:
        plain = item if isinstance(item, str) and item.isprintable() else ""
        if Path(plain).name != plain or plain in ("", "..") or len(plain) > MAX_NAME_CHARS:
            raise BagError(
                f"{path} lists the file {_shown(item)}, which is not a plain file name inside "
                "the recording's folder. Give the .db3 file itself instead of the folder."
            )
        names.append(plain)
    return names


def _not_plain(text: str) -> str | None:
    """Why ``text`` is not given to the YAML loader, from one flat pass over its events:
    merge keys that repeat an alias double a mapping at every level, it recurses, and it
    builds a long base-60 number (``1:2:3:...``) in time that grows with the square."""
    import yaml

    events: Any = yaml.SafeLoader(text)  # its parser methods are untyped
    depth = 0
    while events.check_event():
        event: object = events.get_event()
        if isinstance(event, yaml.NodeEvent) and event.anchor is not None:
            return "uses YAML anchors or aliases, which are not read from a recording"
        if isinstance(event, yaml.CollectionStartEvent):
            depth += 1
        elif isinstance(event, yaml.CollectionEndEvent):
            depth -= 1
        if depth > MAX_METADATA_DEPTH:
            return f"is nested deeper than {MAX_METADATA_DEPTH} levels"
        if isinstance(event, yaml.ScalarEvent) and len(event.value) > MAX_METADATA_NUMBER_CHARS:
            if event.tag is not None or event.implicit[0]:  # the loader may read a number
                limit = MAX_METADATA_NUMBER_CHARS
                return f"has an unquoted or tagged value longer than {limit} characters"
    return None


def _shown(value: object) -> str:
    """A value of ``metadata.yaml`` as a message prints it: escaped, and cut."""
    return ascii(value)[:MAX_SHOWN_CHARS]


def _mapping(value: object) -> dict[object, object]:
    return cast(dict[object, object], value) if isinstance(value, dict) else {}


def _sequence(value: object) -> list[object]:
    return cast(list[object], value) if isinstance(value, list) else []


def _check_file(file: Path) -> None:
    try:
        with file.open("rb") as handle:
            magic = handle.read(16)
    except OSError as exc:
        raise BagError(f"{file} cannot be opened ({exc.strerror}). Check the path.") from None
    if magic.startswith(MCAP_MAGIC):
        raise BagError(f"{file.name} is an MCAP file. {_OTHER_STORAGE}")
    if magic != SQLITE_MAGIC:
        raise BagError(f"{file.name} is not an SQLite file. {_OTHER_STORAGE}")
    for suffix in ("-wal", "-journal"):
        log = file.with_name(file.name + suffix)
        if log.is_file() and log.stat().st_size > 0:
            raise BagError(
                f"{log.name} is beside the recording: it was not closed, and part of it may "
                "be only in that file. Let the recorder finish, or copy the recording and "
                "open the copy once with the sqlite3 tool, then convert the copy."
            )


def connect(file: Path) -> sqlite3.Connection:
    """A read-only, immutable connection to one checked file, with both tables verified."""
    uri = f"{file.resolve().as_uri()}?mode=ro&immutable=1"
    try:
        connection = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise BagError(_unreadable(file, exc)) from None
    try:
        _run(connection, file, "PRAGMA trusted_schema = OFF")
        _run(connection, file, "PRAGMA temp_store = MEMORY")  # temporary data: no file
        listing = _run(connection, file, "SELECT name FROM sqlite_master WHERE type = 'table'")
        tables = {row[0] for row in listing}
        for table, columns in _TABLES.items():
            if table not in tables:
                raise BagError(f"{file.name} has no table named {table}, {_NOT_ROSBAG}")
            have = {row[1] for row in _run(connection, file, f"PRAGMA table_info({table})")}
            for column in columns:
                if column not in have:
                    raise BagError(
                        f"{file.name}: table {table} has no column {column}, {_NOT_ROSBAG}"
                    )
    except BaseException:
        connection.close()
        raise
    return connection


def _run(connection: sqlite3.Connection, file: Path, query: str) -> list[tuple[object, ...]]:
    try:
        return cast(list[tuple[object, ...]], connection.execute(query).fetchall())
    except sqlite3.Error as exc:
        raise BagError(_unreadable(file, exc)) from None


def _unreadable(file: Path, exc: sqlite3.Error) -> str:
    return (
        f"{file.name} could not be read as an SQLite database ({ascii(str(exc))[:200]}). The "
        "file may be damaged or cut short: copy the recording again from where it was made."
    )


def _topic_rows(connection: sqlite3.Connection, file: Path) -> list[tuple[int, Topic]]:
    wanted = "id, name, type, serialization_format"
    rows = _run(connection, file, f"SELECT {wanted} FROM topics ORDER BY id LIMIT {MAX_TOPICS + 1}")
    topics: list[tuple[int, Topic]] = []
    for key, *cells in rows:
        texts = [text for text in cells if isinstance(text, str) and len(text) <= MAX_NAME_CHARS]
        if not isinstance(key, int) or len(texts) != 3 or len(rows) > MAX_TOPICS:
            raise BagError(f"{file.name}: the topics table is not readable, {_NOT_ROSBAG}")
        topics.append((key, Topic(texts[0], texts[1], texts[2])))
    return topics
