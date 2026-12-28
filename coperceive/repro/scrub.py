# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
"""Remove secrets, hostnames, usernames and absolute paths from a card.

Export builds the card from known fields and then runs this pass so a value
that arrived inside a pipeline report or a perturbation object cannot leak.
A fact that has to be dropped becomes ``null`` and its dotted path is added
to ``unknown``.
"""

from __future__ import annotations

import getpass
import re
import socket
from collections.abc import Mapping
from pathlib import Path
from typing import cast

_SECRET_KEY = re.compile(
    r"(token|password|passwd|secret|api[_-]?key|private[_-]?key|credential|"
    r"authorization|cookie|keyring)",
    re.IGNORECASE,
)
_TOKEN_VALUE = re.compile(
    r"(?i)(bearer\s+\S{8,}|ghp_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,}|"
    r"sk-[a-z0-9]{16,}|akia[0-9a-z]{16}|xox[baprs]-[a-z0-9-]{10,}|"
    r"hf_[a-z0-9]{20,}|-----begin [a-z ]*private key-----)"
)
_HOSTNAME = re.compile(
    r"(?i)(?<![a-z0-9])(?:[a-z0-9-]+\.)+(?:edu|com|org|net|io|gov|nl|uk|de|local)\b"
)
_USER_AT = re.compile(r"\b[A-Za-z0-9._-]{1,32}@[A-Za-z0-9.-]+\b")
_HOME_PATH = re.compile(r"(?:^|[\s\"'])(?:/(?:home|Users)/[A-Za-z0-9._-]+)(?:/|\b)")
# An absolute or home path that starts inside a value: `key=/abs`, `key=~/x`, `key=~me/x`,
# `key="/abs x"`, `a=/x,b=/y`, `(/abs)`, `file:///x`, `key=C:\x` or `key=\\server\share`.
# A path starts only at the start of the text or after `=`, `:`, white space, a quote, a
# comma or an opening bracket. Anything else before a `/` starts none (`km/h`, `1/2`,
# `(a+b)/2`, `50%/50%`, the scrubber's own `[redacted]/x` and `<path>/x`), and neither does
# a `/` that white space, a quote or the end of the text follows (`a / b`).
_PATH_START = r"(?:^|(?<=[=:\s\"',(\[{]))"
_EMBEDDED_PATH = re.compile(
    _PATH_START + r"(?:~[A-Za-z0-9._-]*)?/(?=[^\s\"'])"
    r"|" + _PATH_START + r"[A-Za-z]:[\\/]"
    r"|" + _PATH_START + r"\\\\[^\s\\\"']+\\"
)
# A URL with a scheme other than `file` names no file on this machine: its host is redacted
# as before, and the rest of it is not read as a filesystem path. It ends at white space, a
# quote or a comma, so a path after one of those in the same value is still found. A path
# inside the URL, in its parameters or query (`;root=/x`, `?root=/x`, `&root=/x`), is not.
_URL = re.compile(r"(?i)(?<![a-z0-9+.-])(?!file:)[a-z][a-z0-9+.-]+://[^\s\"',]*")


def _runtime_markers() -> tuple[str, ...]:
    """The exporting machine's user, host names and home, resolved at run time."""
    import os

    values = [getpass.getuser(), socket.gethostname(), socket.getfqdn(), str(Path.home())]
    # getpass can fall back to USER/LOGNAME names that differ from Path.home().
    for name in ("USER", "LOGNAME"):
        value = os.environ.get(name)
        if value:
            values.append(value)
    return tuple(
        sorted((value for value in dict.fromkeys(values) if len(value) >= 2), key=len, reverse=True)
    )


# sha256 and git commits are hex, not hostnames. Package versions like 1.26.4
# have no letter suffix, so the hostname expression does not match them.


def scrub_card(card: dict[str, object]) -> dict[str, object]:
    """Return a card with secret-shaped data removed.

    ``unknown`` lists every dotted path whose value was cleared.
    """
    unknown = _string_list(card.get("unknown"))
    markers = _runtime_markers()
    cleaned, dropped = _scrub(card, "", markers)
    if not isinstance(cleaned, dict):
        cleaned = {}
    for path in dropped:
        if path and path not in unknown and not path.startswith("unknown"):
            unknown.append(path)
    cleaned["unknown"] = sorted(set(unknown))
    return cleaned


def leaks(document: object) -> list[str]:
    """Human-readable leaks still present in a JSON value. Empty means clean."""
    found: list[str] = []
    _scan(document, "$", found, _runtime_markers())
    return found


def _string_leaks(value: str, markers: tuple[str, ...]) -> list[str]:
    """What the leak scan reports for one string. The scrubber asks the same question of
    every string it keeps, so its output always passes the scan."""
    found: list[str] = []
    if any(marker in value for marker in markers):
        found.append("contains a runtime identifier")
    if _TOKEN_VALUE.search(value):
        found.append("looks like a credential")
    if _HOSTNAME.search(value) or _USER_AT.search(value):
        found.append("contains a hostname or an account name")
    if _has_path(value):
        found.append("contains a filesystem path")
    return found


def holds_token(value: str) -> bool:
    """Whether ``value`` holds something shaped like an access token or a private key."""
    return _TOKEN_VALUE.search(value) is not None


def _has_path(value: str) -> bool:
    if _looks_absolute(value) or _HOME_PATH.search(value):
        return True
    return _EMBEDDED_PATH.search(_URL.sub("url", value)) is not None


def _scan(value: object, path: str, found: list[str], markers: tuple[str, ...]) -> None:
    if isinstance(value, str):
        found.extend(f"{path} {problem}" for problem in _string_leaks(value, markers))
        return
    if isinstance(value, dict):
        for key, item in value.items():
            name = str(key)
            if _SECRET_KEY.search(name):
                found.append(f"{path}.{name} is a credential field")
            _scan(item, f"{path}.{name}", found, markers)
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _scan(item, f"{path}[{index}]", found, markers)


def _scrub(value: object, path: str, markers: tuple[str, ...]) -> tuple[object, list[str]]:
    if isinstance(value, str):
        return _scrub_string(value, path, markers)
    if isinstance(value, list):
        items: list[object] = []
        dropped: list[str] = []
        for index, item in enumerate(value):
            cleaned, extra = _scrub(item, f"{path}[{index}]", markers)
            items.append(cleaned)
            dropped.extend(extra)
        return items, dropped
    if isinstance(value, dict):
        return _scrub_object(value, path, markers)
    if type(value) in (int, float, bool) or value is None:
        return value, []
    return None, [path] if path else []


def _scrub_object(
    value: dict[object, object], path: str, markers: tuple[str, ...]
) -> tuple[dict[str, object], list[str]]:
    cleaned: dict[str, object] = {}
    dropped: list[str] = []
    for key, item in value.items():
        if not isinstance(key, str):
            continue
        child = f"{path}.{key}" if path else key
        if _SECRET_KEY.search(key):
            dropped.append(child)
            continue
        new_item, extra = _scrub(item, child, markers)
        cleaned[key] = new_item
        dropped.extend(extra)
    return cleaned, dropped


def _scrub_string(value: str, path: str, markers: tuple[str, ...]) -> tuple[object, list[str]]:
    if any(marker in value for marker in markers):
        return None, [path]
    if _TOKEN_VALUE.search(value) or _USER_AT.search(value) or _has_path(value):
        return None, [path]
    redacted = _HOSTNAME.sub("[redacted]", value)
    if redacted != value:
        if redacted.strip() == "[redacted]" or _string_leaks(redacted, markers):
            return None, [path]
        return redacted, [path]
    return value, []


def _looks_absolute(value: str) -> bool:
    text = value.strip()
    if text.startswith("~") or text.startswith("/"):
        return True
    if len(text) > 2 and text[1] == ":" and text[0].isalpha() and text[2] in "\\/":
        return True
    return False


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in cast(list[object], value) if isinstance(item, str)]


def relativise(path: str, roots: Mapping[str, tuple[str, ...]]) -> dict[str, str] | None:
    """``{role, relative}`` when ``path`` sits under one profile root.

    The longest matching root wins. ``~`` is not expanded. A path with a
    ``..`` segment, or one that matches no root, returns ``None``.
    """
    raw = path.replace("\\", "/").strip()
    if not raw or raw.startswith("~") or "\x00" in raw:
        return None
    if any(part == ".." for part in raw.split("/")):
        return None
    if not raw.startswith("/"):
        return None
    best: tuple[int, str, str] | None = None
    for role, candidates in roots.items():
        for root in candidates:
            normalised = root.replace("\\", "/").rstrip("/") or "/"
            if raw == normalised or raw.startswith(normalised + "/"):
                relative = raw[len(normalised) :].lstrip("/")
                if not relative or any(part == ".." for part in relative.split("/")):
                    continue
                if best is None or len(normalised) > best[0]:
                    best = (len(normalised), role, relative)
    if best is None:
        return None
    return {"role": best[1], "relative": best[2]}


def file_name(path: str) -> str | None:
    """The last segment of a path, or ``None`` when it is not a file name."""
    name = path.replace("\\", "/").rstrip("/").split("/")[-1]
    if not name or name in {".", ".."} or "/" in name or "\\" in name:
        return None
    if _SECRET_KEY.search(name) or _TOKEN_VALUE.search(name):
        return None
    return name


_ABS_POSIX = re.compile(r"(?<![A-Za-z0-9:/])/(?:[^\s\"'<>|]+/)*[^\s\"'<>|/]+")
_ABS_WINDOWS = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:\\[^\s\"'<>|]+")
_UNC = re.compile(r"\\\\[^\s\"'<>|]+\\[^\s\"'<>|]+")
_FILE_URL = re.compile(r"file://[^\s\"'<>|]+")


def _redact_path(value: str, roots: tuple[tuple[str, str], ...]) -> str:
    normal = value.replace("\\", "/")
    if normal.startswith("file://"):
        normal = normal[len("file://") :]
    for role, root in roots:
        base = root.replace("\\", "/").rstrip("/")
        if normal == base or normal.startswith(base + "/"):
            rel = normal[len(base) :].lstrip("/")
            return f"<{role}>/{rel}" if rel else f"<{role}>"
    last = [part for part in normal.split("/") if part]
    if last and "." in last[-1] and not last[-1].startswith("."):
        return "<path>/" + last[-1]
    return "<path>"


def scrub_text(
    text: str,
    markers: tuple[str, ...] = (),
    roots: tuple[tuple[str, str], ...] = (),
) -> str:
    """Remove runtime/personal identifiers and secret-shaped values from plain text."""
    out = text
    for marker in (*markers, *_runtime_markers()):
        out = out.replace(marker, "[redacted]")
    out = _TOKEN_VALUE.sub("[redacted]", out)
    out = _USER_AT.sub("[redacted]", out)
    out = _HOSTNAME.sub("[redacted]", out)
    out = _HOME_PATH.sub(" [redacted] ", out)
    out = _FILE_URL.sub(lambda m: _redact_path(m.group(0), roots), out)
    out = _ABS_POSIX.sub(lambda m: _redact_path(m.group(0), roots), out)
    out = _ABS_WINDOWS.sub(lambda m: _redact_path(m.group(0), roots), out)
    out = _UNC.sub(lambda m: _redact_path(m.group(0), roots), out)
    return out


#: Keys whose values are credentials, after ``-`` and ``.`` are read as ``_``.
CREDENTIAL_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "api_key",
        "apikey",
        "access_key",
        "private_key",
        "authorization",
    }
)
REDACTED_VALUE = "<redacted>"


def is_credential_key(key: str) -> bool:
    """A whole credential key, or one as a suffix after ``_``, ``-`` or ``.``.

    Case-insensitive. A suffix needs the separator, so ``hf_token`` and
    ``X-Api-Key`` match while ``tokenizer``, ``max_tokens`` and ``secretariat`` do not.
    """
    name = key.lower().replace("-", "_").replace(".", "_")
    return any(name == word or name.endswith("_" + word) for word in CREDENTIAL_KEYS)


def scrub_json(
    value: object,
    markers: tuple[str, ...] = (),
    roots: tuple[tuple[str, str], ...] = (),
) -> object:
    """Scrub a decoded JSON value, including keys/strings in arbitrary schemas.

    The value under a credential key (see :func:`is_credential_key`), whatever its
    type and at any depth, becomes ``"<redacted>"``. Strings elsewhere keep the
    path, host and marker scrubbing of :func:`scrub_text`.
    """
    if isinstance(value, str):
        return scrub_text(value, markers, roots)
    if isinstance(value, list):
        return [scrub_json(item, markers, roots) for item in value]
    if isinstance(value, dict):
        return {
            scrub_text(str(key), markers, roots): (
                REDACTED_VALUE if is_credential_key(str(key)) else scrub_json(item, markers, roots)
            )
            for key, item in value.items()
        }
    return value
