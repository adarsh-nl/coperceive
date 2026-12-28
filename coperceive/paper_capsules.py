# SPDX-License-Identifier: Apache-2.0
"""The capsules of a paper export: which runs of its tables have one, whether each belongs to
the numbers, and the mark and the legend that tie a printed result to it.

A capsule is read where the viewer reads it (:func:`coperceive.repro.run_capsule.\
read_run_document`: ``<run>/capsule.json``, or an opened bundle's ``repro/card.json``) and is
copied into the zip byte for byte. Nothing is searched for elsewhere, no capsule is made and
no address is contacted. A run without a capsule, with one its check refuses, or with one
whose facts contradict the table gets no mark and is named with the reason: a table that
points to a capsule of other numbers is worse than one without.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast
from urllib.parse import quote, unquote, urlsplit

from coperceive.errors import CoperceiveError
from coperceive.evaluation.evaluate import read_metrics
from coperceive.evaluation.report import (
    COUNT_KEYS,
    LEGACY_GT_SCOPE,
    LEGACY_RANKING_SCOPE,
    aggregate,
    ap_column,
    collect_scored,
    preset_reference,
    scored_scenes,
)
from coperceive.paper_tex import tex_code, tex_line, tex_url
from coperceive.repro.capsule import canonical_json
from coperceive.repro.run_capsule import (
    BundleCard,
    CapsuleRouteError,
    bundle_card,
    read_run_document,
)
from coperceive.repro.schema import CAPSULE_VERSION
from coperceive.repro.scrub import holds_token, is_credential_key, leaks
from coperceive.repro.summary import AP_TOLERANCE, summary_problems

#: The folder of the capsules in the zip, and in the place a base address names.
FOLDER = "capsules"
#: The longest base address taken.
ADDRESS_LIMIT = 1000
OPEN_REPORT = "open.json"
OPEN_SCHEMA = "coperceive-bundle-open"
#: What a table prints for a run that has no mark beside one that has (as for a missing value).
NO_MARK = "{---}"
README = """capsules/ holds the reproducibility capsule of each run marked in a table, unchanged.
The legend under the table gives each file's SHA-256. Publish the folder with the paper.
A capsule names the settings of the run's job, such as the partition, the GPU request and the
job number: read each file before you publish it.
"""

_PLAIN_ID = re.compile(r"[a-z0-9._-]{1,80}")
_NOT_PLAIN = re.compile(r"[^A-Za-z0-9._]+")
_HOST = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?")
_ADDRESS_CHARACTER = re.compile(r"[A-Za-z0-9._~!*'(),;=:@&+/-]")
_ENCODED = re.compile(r"%[0-9A-Fa-f]{2}")
_RESCORED = (
    ". Either the run was scored again after its capsule was written, or the capsule is from "
    "another copy of the run: export the capsule again (`coperceive repro check FILE "
    "--predictions PREDICTIONS --run-id RUN` compares the two)"
)
_NO_HOST = (
    "The capsule address has no usable host name or port after https://. Write the host in "
    "letters, digits, dots and hyphens (an international name in its xn-- form)."
)
_NO_SCHEME = (
    "The capsule address must be a whole web address that starts with https:// or http://, for "
    "example the address of the paper's supplementary material."
)
#: The scoring rules of a file written before it recorded them.
_LEGACY_PROTOCOL: Mapping[str, object] = {
    "criterion": "iou_bev",
    "ranking_scope": LEGACY_RANKING_SCOPE,
    "gt_scope": LEGACY_GT_SCOPE,
}
_OTHER_METRICS = (
    "the precision, recall or AP in the run folder's metrics.json is not what its match files "
    "give. Score the run again with `coperceive eval run`, then export the capsule again"
)
_NO_SCORES = "it holds no scores (it was written before the run was scored)"
_BIN_AP = (
    "the AP of a bin is in no capsule, so only the counts of true positives, misses and false "
    "positives behind it were compared"
)
_PART = (
    "the comparison covers fewer objects than the capsule, so its counts were only checked to "
    "be no higher, and the AP of a bin is in no capsule"
)
_STALE = (
    ". The comparison was made from other scores than the capsule records: run `coperceive "
    "eval compare` again, or export the capsule again"
)
_MISSING = {
    "job_spec": "the run folder has no capsule.json",
    "no_job_spec": (
        "the run folder has no capsule.json; the run has no job spec, so its capsule describes "
        "the run and holds no job"
    ),
    "no_provenance": (
        "the run folder has no capsule.json; the run was not made by coperceive model run, so "
        "it can have only a version 1 repro card"
    ),
    "bundle": "the opened bundle has no repro/card.json",
}


class CapsuleAddressError(CoperceiveError):
    """The base address for the capsule links cannot be used. The message never repeats the
    address, which may hold a password."""


def check_base_address(text: str) -> str:
    """The author's address for the capsule links, without a ``/`` at its end.

    It must be a whole ``http`` or ``https`` address that a file's path can be added to:
    no account, password or access token, no ``?`` or ``#``, and every other character
    written as an address writes it. It is only read: nothing is contacted.
    """
    address = text.strip()
    if not address:
        raise CapsuleAddressError(
            "The capsule address is empty. Give the web address where the capsules folder will "
            "be, or leave the address out."
        )
    if len(address) > ADDRESS_LIMIT:
        raise CapsuleAddressError(
            f"The capsule address has more than {ADDRESS_LIMIT} characters. Use a shorter one."
        )
    if not address.isprintable():
        raise CapsuleAddressError(
            "The capsule address holds a character that cannot be seen, such as a line break or "
            "a tab. Type the address, or copy it again from the browser's address bar."
        )
    try:
        parts = urlsplit(address)
        port_ok = parts.port is None or parts.port > 0
    except ValueError:
        # A bracket, a character or a port that no host has. Python's own message can quote
        # the address, so it is not passed on, and the text is not parsed a second time.
        web = address.partition(":")[0].lower() in ("http", "https")
        raise CapsuleAddressError(_NO_HOST if web else _NO_SCHEME) from None
    if parts.scheme not in ("http", "https"):
        raise CapsuleAddressError(_NO_SCHEME)
    if "@" in parts.netloc:
        raise CapsuleAddressError(
            "The capsule address holds an account name or a password before the host. Every "
            "reader of the paper would see it: give the address without it."
        )
    # Not parts.hostname, which leaves out the brackets of a host such as [v1.x].
    if not port_ok or not _HOST.fullmatch(parts.netloc.partition(":")[0]):
        raise CapsuleAddressError(_NO_HOST)
    if "?" in address or "#" in address:
        raise CapsuleAddressError(
            "The capsule address holds a ? or a #, and a file's path cannot be added after "
            "one. Give the address of a folder."
        )
    if holds_token(unquote(address)) or _names_a_secret(unquote(parts.path)):
        raise CapsuleAddressError(
            "The capsule address holds something that looks like a password or an access "
            "token. Every reader of the paper would see it: give an address without it."
        )
    rest = _ENCODED.sub("", parts.path)
    bad = next((item for item in rest if not _ADDRESS_CHARACTER.fullmatch(item)), None)
    if bad is not None:
        written = quote(bad, safe="", errors="replace")
        shown = "a space" if bad == " " else f"the character {bad}"
        raise CapsuleAddressError(
            f"The capsule address holds {shown}, which an address writes as {written}. "
            "Write it that way, or copy the address from the browser's address bar."
        )
    return address.rstrip("/")


def _names_a_secret(path: str) -> bool:
    """Whether a part of the path reads ``token=...``, ``password=...`` or the like."""
    for part in re.split(r"[/;,&]", path):
        name, equals, _value = part.partition("=")
        if equals and is_credential_key(name):
            return True
    return False


def capsule_file(run_id: str) -> str:
    """The capsule's path in the zip, from the run id alone.

    A run id of lower-case letters, digits, ``.``, ``_`` and ``-`` is in the name as it is.
    Any other gets the start of its sha256 and its plain characters, so two run ids never
    share a file, also where letter case does not count, and every system can unpack it.
    """
    if _PLAIN_ID.fullmatch(run_id):
        return f"{FOLDER}/run-{run_id}.json"
    digest = hashlib.sha256(run_id.encode("utf-8", errors="surrogatepass")).hexdigest()[:12]
    plain = _NOT_PLAIN.sub("-", run_id).strip("-.")[:60].rstrip("-.")
    return f"{FOLDER}/id-{digest}{'-' + plain if plain else ''}.json"


@dataclass(frozen=True)
class PackedCapsule:
    """One capsule in the zip."""

    run_id: str
    file: str
    card_id: str
    schema_version: int
    sha256: str
    data: bytes


@dataclass(frozen=True)
class TableCapsules:
    """What one table prints: the capsules of its runs, by run id. Empty when none has one."""

    marks: Mapping[str, PackedCapsule]
    base_url: str | None = None

    def cell(self, run_id: str) -> str:
        """The mark of a run: its capsule's id, a link to the file when there is an address."""
        capsule = self.marks.get(run_id)
        if capsule is None:
            return NO_MARK
        shown = "\\texttt{" + tex_line(capsule.card_id) + "}"
        if self.base_url is None:
            return "{" + shown + "}"
        return "{\\href{" + tex_url(f"{self.base_url}/{capsule.file}") + "}{" + shown + "}}"

    def header(self) -> str:
        """The comment at the top of the ``.tex`` file."""
        if not self.marks:
            return ""
        text = (
            "% Capsule ids name the reproducibility capsules of the runs. The files are in the\n"
            "% capsules folder of this export, and the legend under a table gives their SHA-256.\n"
        )
        if self.base_url is not None:
            text += "% The ids are links. Load hyperref too.\n"
        return text

    def legend(self, run_ids: Iterable[str]) -> str:
        """The lines under the table: each mark's run, file and SHA-256, so that the table
        can be traced on paper and the file behind a link can be checked."""
        entries: list[str] = []
        for run_id in run_ids:
            capsule = self.marks.get(run_id)
            if capsule is None:
                continue
            kind = "" if capsule.schema_version == CAPSULE_VERSION else " (repro card, version 1)"
            entries.append(
                f"\\texttt{{{tex_line(capsule.card_id)}}}: run {tex_code(run_id)}{kind}, "
                f"file {tex_code(capsule.file)}, SHA-256 {tex_code(capsule.sha256)}."
            )
        if not entries:
            return ""
        body = "\n".join(["Capsules.", *entries])
        return "\\par\\smallskip\n{\\raggedright\\footnotesize\n" + body + "\\par}"


@dataclass
class _Run:
    """A run in a table: its checked document, or why there is none.

    ``compared`` names what was held against that table: ``run_id`` always, then
    ``evaluation`` (the config's hash and the preset) and ``scores`` for the metrics table,
    ``protocol`` (with the thresholds and the preset) and ``counts`` for a comparison.
    ``caveat`` says which of the table's numbers were not compared, and why."""

    capsule: PackedCapsule | None = None
    card: Mapping[str, object] = field(default_factory=lambda: cast(dict[str, object], {}))
    state: str = "linked"
    reason: str = ""
    command: str | None = None
    compared: tuple[str, ...] = ()
    caveat: str = ""


class PaperCapsules:
    """The capsules of one export. Each table asks for its runs; the zip, the manifest and
    the notes are written from what was found."""

    def __init__(self, predictions_root: Path | None, base_url: str | None) -> None:
        self._root = predictions_root
        self._base_url = None if base_url is None else check_base_address(base_url)
        self._bundle = None if predictions_root is None else opened_bundle(predictions_root)
        self._runs: dict[str, _Run] = {}
        self._linked: dict[str, dict[str, _Run]] = {}
        self._others: dict[tuple[str, str], tuple[_Run, list[str]]] = {}

    def for_metrics(
        self, run_id: str, documents: Sequence[Mapping[str, object]], tables: Sequence[str]
    ) -> TableCapsules:
        """The mark of the metrics table, whose rows are ``documents`` (``metrics.json``)."""
        return self._table({run_id: self._run(run_id, documents)}, tables)

    def for_comparison(
        self, document: Mapping[str, object], run_ids: Sequence[str], tables: Sequence[str]
    ) -> TableCapsules:
        """The marks of the breakdown tables of ``document`` (``compare.json``)."""
        found: dict[str, _Run] = {}
        for run_id in run_ids:
            run = self._run(run_id, None)
            if run.capsule is not None:
                problem, compared, caveat = _comparison_agreement(document, run.card, run_id)
                if problem:
                    run = _Run(state="differs", reason=problem)
                else:
                    run = replace(run, compared=("run_id", *compared), caveat=caveat)
            found[run_id] = run
        return self._table(found, tables)

    def files(self) -> dict[str, bytes]:
        """The zip's capsule files: every capsule a table names."""
        packed = [self._runs[run_id].capsule for run_id in self._linked]
        return {item.file: item.data for item in packed if item is not None}

    def card_ids(self) -> list[str]:
        packed = [self._runs[run_id].capsule for run_id in self._linked]
        return list(dict.fromkeys(item.card_id for item in packed if item is not None))

    def notes(self) -> list[str]:
        """One sentence for each run without a mark, and for each mark beside numbers that
        were not compared."""
        lines: list[str] = []
        for (run_id, _reason), (run, tables) in self._others.items():
            head = "No capsule" if run.state == "missing" else "The capsule was left out"
            line = f"{head} for run {run_id} in {' and '.join(tables)}: {run.reason}."
            if run.command:
                line += f" This writes one: {run.command}"
            lines.append(line)
        for run_id, linked in self._linked.items():
            for caveat in dict.fromkeys(run.caveat for run in linked.values() if run.caveat):
                named = " and ".join(name for name, run in linked.items() if run.caveat == caveat)
                lines.append(
                    f"The capsule of run {run_id} is linked in {named}, but not every number "
                    f"there was compared with it: {caveat}."
                )
        return lines

    def manifest(self) -> dict[str, object]:
        """The manifest's ``capsules`` object."""
        linked: list[dict[str, object]] = []
        for run_id, tables in self._linked.items():
            capsule = self._runs[run_id].capsule
            if capsule is not None:
                linked.append(
                    {
                        "run_id": run_id,
                        "tables": list(tables),
                        "file": capsule.file,
                        "card_id": capsule.card_id,
                        "schema_version": capsule.schema_version,
                        "sha256": capsule.sha256,
                        "size_bytes": len(capsule.data),
                        "compared": {name: list(run.compared) for name, run in tables.items()},
                        "not_compared": {
                            name: run.caveat for name, run in tables.items() if run.caveat
                        },
                    }
                )
        others: list[dict[str, object]] = [
            {
                "run_id": run_id,
                "tables": list(tables),
                "state": run.state,
                "reason": run.reason,
                "command": run.command,
            }
            for (run_id, _reason), (run, tables) in self._others.items()
        ]
        return {"base_url": self._base_url, "linked": linked, "not_linked": others}

    def _table(self, runs: Mapping[str, _Run], tables: Sequence[str]) -> TableCapsules:
        marks: dict[str, PackedCapsule] = {}
        for run_id, run in runs.items():
            if run.capsule is not None:
                marks[run_id] = run.capsule
                self._linked.setdefault(run_id, {}).update(dict.fromkeys(tables, run))
            else:
                self._others.setdefault((run_id, run.reason), (run, []))[1].extend(tables)
        return TableCapsules(marks, self._base_url)

    def _run(self, run_id: str, documents: Sequence[Mapping[str, object]] | None) -> _Run:
        if run_id not in self._runs:
            self._runs[run_id] = self._look(run_id, documents)
        return self._runs[run_id]

    def _look(self, run_id: str, documents: Sequence[Mapping[str, object]] | None) -> _Run:
        root = self._root
        if root is None:
            return _Run(
                state="missing",
                reason=(
                    "no predictions folder was given, so there is no run folder to read it "
                    "from (--predictions names the folder)"
                ),
            )
        try:
            body, data = read_run_document(root, run_id, self._bundle)
        except CapsuleRouteError as error:
            return _Run(state="missing", reason=str(error))
        if body["state"] == "missing":
            return _Run(
                state="missing",
                reason=_MISSING[str(body["missing_reason"])],
                command=str(body["command"]),
            )
        if data is None:
            return _Run(state="refused", reason=_shareable(str(body["problem"])))
        card = cast(Mapping[str, object], body["capsule"])
        bundled = body["source"] == "bundle"
        try:
            scored = _run_documents(root, run_id) if documents is None else documents
            problem, compared, caveat = _agreement(card, scored, root, run_id, bundled)
        except (CoperceiveError, OSError, ValueError):
            problem = "the run's scores cannot be read again to compare them with the capsule's"
            compared, caveat = (), ""
        if problem:
            return _Run(state="differs", reason=problem)
        capsule = PackedCapsule(
            run_id=run_id,
            file=capsule_file(run_id),
            card_id=str(card["id"]),
            schema_version=cast(int, body["schema_version"]),
            sha256=str(body["sha256"]),
            data=data,
        )
        return _Run(capsule=capsule, card=card, compared=("run_id", *compared), caveat=caveat)


def opened_bundle(predictions_root: Path) -> BundleCard | None:
    """The opened bundle whose predictions folder this is, from the ``open.json`` beside it.
    The app serves an opened bundle from the same layout, so both read the same card."""
    report = predictions_root.resolve().parent / OPEN_REPORT
    try:
        loaded: object = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    info = _object(loaded)
    return bundle_card(report, info) if info.get("schema") == OPEN_SCHEMA else None


def _shareable(problem: str) -> str:
    """The reason a capsule was refused, for a file that is shared: without the final full
    stop, and in general words when it quotes something the capsule should not have held."""
    if leaks(problem):
        return (
            "the file fails its check. Run `coperceive repro check` on it to see why, and "
            "export the capsule again"
        )
    return problem.rstrip(".")


def _run_documents(root: Path, run_id: str) -> list[dict[str, object]]:
    return [read_metrics(root / run_id / scene) for scene in scored_scenes(root, run_id)]


def _agreement(
    card: Mapping[str, object],
    documents: Sequence[Mapping[str, object]],
    root: Path,
    run_id: str,
    bundled: bool,
) -> tuple[str, tuple[str, ...], str]:
    """What contradicts between a run's document and the ``metrics.json`` objects of its
    table (empty when nothing does), which facts were compared, and why the scores were not."""
    if not documents:
        return "", (), "the run folder holds no scores"
    named = {item.get("run_id") for item in documents if isinstance(item.get("run_id"), str)}
    if named - {run_id}:
        return "the run folder's scores name another run, so they are not this run's", (), ""
    by_scene = _object(card.get("metrics")).get("by_scene")
    summary = _object(card.get("results")).get("summary")
    evaluation = _object(_object(card.get("experiment")).get("eval"))
    compared: list[str] = []
    recorded = evaluation.get("config_sha256")
    if isinstance(recorded, str):
        configs = {canonical_json(item.get("config")) for item in documents}
        hashes = {hashlib.sha256(text.encode("utf-8")).hexdigest() for text in configs}
        presets = {preset_reference(item.get("preset")) for item in documents}
        if hashes != {recorded} or presets != {preset_reference(evaluation.get("preset"))}:
            return (
                "the table's results were scored under another evaluation config or preset "
                f"than the capsule records{_RESCORED}",
                (),
                "",
            )
        compared.append("evaluation")
    if isinstance(by_scene, dict):
        problem = _scene_problem(cast(dict[str, object], by_scene), documents, bundled)
        if problem:
            return problem, (), ""
        return "", ("evaluation", "scores"), ""
    if not isinstance(summary, dict):
        return "", tuple(compared), _NO_SCORES
    pooled = cast(dict[str, object], summary)
    if not bundled:
        if summary_problems(pooled, root, run_id):
            return f"its scores are not the scores in the run folder{_RESCORED}", (), ""
        if _printed_problem(root, run_id):
            return _OTHER_METRICS, (), ""
        return "", (*compared, "scores"), ""
    # A bundle holds the whole metrics.json of the scenes chosen for it, and only the chosen
    # frames of each match file, so the pooled AP cannot be built again: compare the counts.
    whole = pooled.get("scenes_evaluated") == len(documents)
    if _counts_problem(_summary_counts(pooled), _counts(documents), whole):
        return "the bundle's counts are not the counts its capsule records", (), ""
    return "", tuple(compared), "an opened bundle holds only part of the run's match files"


def _printed_problem(root: Path, run_id: str) -> bool:
    """Whether a ratio or an AP of a scene's ``metrics.json``, which the table prints, is not
    the one that scene's counts and match file give. The capsule's scores are pooled from
    those two, so without this a ``metrics.json`` with another AP would pass."""
    for row in collect_scored(root, run_id):
        thresholds = _numbers(list(cast(Iterable[object], row.values["thresholds"])))
        again = aggregate([row], thresholds)
        for name in ("precision", "recall", *(ap_column(item) for item in thresholds)):
            printed, given = _numbers([row.values.get(name)]), _numbers([again[name]])
            if len(printed) != len(given):
                return True
            if printed and abs(printed[0] - given[0]) > AP_TOLERANCE:
                return True
    return False


def _scene_problem(
    by_scene: Mapping[str, object], documents: Sequence[Mapping[str, object]], bundled: bool
) -> str:
    """The document holds each scene's ``metrics.json``: the table's must be the same."""
    seen: set[str] = set()
    for item in documents:
        scene = str(item.get("scene_id"))
        seen.add(scene)
        held = _object(by_scene.get(scene))
        for key in ("config", "preset", "outputs"):
            if canonical_json(held.get(key)) != canonical_json(item.get(key)):
                return f"its scores of scene {scene} are not the scores in the table{_RESCORED}"
    if not bundled and seen != set(by_scene):
        return f"it holds the scores of other scenes than the table{_RESCORED}"
    return ""


Counts = dict[tuple[object, object], dict[str, int]]


@dataclass(frozen=True)
class _Facts:
    """How a document's scores were made, as ``compare.json`` states it too."""

    protocol: dict[str, object]
    thresholds: list[float]
    preset: tuple[str, str] | None
    counts: Counts


def _facts(card: Mapping[str, object]) -> _Facts | None:
    """The facts of a card that holds scores; ``None`` for one without."""
    summary = _object(card.get("results")).get("summary")
    if isinstance(summary, dict):
        pooled = cast(dict[str, object], summary)
        rows = _objects(pooled.get("rows"))
        scores = _objects(rows[0].get("scores")) if rows else []
        evaluation = _object(_object(card.get("experiment")).get("eval"))
        return _Facts(
            protocol={key: pooled.get(key) for key in _LEGACY_PROTOCOL},
            thresholds=_numbers([item.get("threshold") for item in scores]),
            preset=preset_reference(evaluation.get("preset")),
            counts=_summary_counts(pooled),
        )
    by_scene = _object(_object(card.get("metrics")).get("by_scene"))
    documents = [_object(item) for item in by_scene.values()]
    if not documents:
        return None
    config = _object(documents[0].get("config"))
    return _Facts(
        protocol={key: config.get(key, value) for key, value in _LEGACY_PROTOCOL.items()},
        thresholds=_numbers(config.get("thresholds")),
        preset=preset_reference(documents[0].get("preset")),
        counts=_counts(documents),
    )


def _comparison_agreement(
    document: Mapping[str, object], card: Mapping[str, object], run_id: str
) -> tuple[str, tuple[str, ...], str]:
    """:func:`_agreement` for the breakdown tables of ``compare.json``: its protocol,
    thresholds and evaluation preset, and what it counts per output from its ``objects``.

    The AP of a bin is in no capsule, so it is never compared and the third value says so."""
    facts = _facts(card)
    if facts is None:
        return "", (), _NO_SCORES
    protocol = {**_LEGACY_PROTOCOL, **_object(document.get("protocol"))}
    for key, value in facts.protocol.items():
        if protocol[key] != value:
            named = key.replace("_", " ")
            return f"the {named} of the comparison is not the capsule's{_STALE}", (), ""
    if _numbers(document.get("thresholds")) != facts.thresholds:
        return f"the thresholds of the comparison are not the capsule's{_STALE}", (), ""
    if _comparison_presets(document, run_id) != {facts.preset}:
        return f"the evaluation preset of the comparison is not the capsule's{_STALE}", (), ""
    if not isinstance(document.get("objects"), list):
        return f"the comparison lists no objects to count and compare{_STALE}", (), ""
    counted = _object_counts(document, run_id)
    whole = True
    for output in _objects(document.get("outputs")):
        key = (output.get("agent_id"), output.get("source"))
        held = facts.counts.get(key, {})
        shown = counted.get(key, {})
        objects = shown.get("tp", 0) + shown.get("miss", 0)
        limit = held.get("gt", 0)
        if max(objects, _bin_objects(output, run_id)) > limit:
            return f"the comparison counts more objects than the capsule{_STALE}", (), ""
        for name in ("tp", "miss", "fp"):
            count, recorded = shown.get(name, 0), held.get(name, 0)
            if count > recorded or (objects == limit and count != recorded):
                return (
                    "the comparison's counts of true positives, misses and false positives are "
                    f"not the capsule's{_STALE}",
                    (),
                    "",
                )
        whole = whole and objects == limit
    return ("", ("protocol", "counts"), _BIN_AP) if whole else ("", ("protocol",), _PART)


def _comparison_presets(document: Mapping[str, object], run_id: str) -> set[tuple[str, str] | None]:
    """The evaluation presets ``compare.json`` states for a run. It leaves ``run_presets``
    out when no compared run records one, so without an entry the run had none."""
    for entry in _objects(document.get("run_presets")):
        if entry.get("run") == run_id:
            presets = entry.get("presets")
            listed = cast(list[object], presets) if isinstance(presets, list) else []
            return {preset_reference(item) for item in listed}
    return {None}


def _object_counts(document: Mapping[str, object], run_id: str) -> Counts:
    """The true positives, misses and false positives of ``run_id`` per output, counted from
    the ``objects`` of ``compare.json``: a ground-truth object holds each run's outcome per
    source, a false positive is an object of its own."""
    found: Counts = {}
    for item in _objects(document.get("objects")):
        outcomes: dict[object, object] = {}
        if item.get("kind") != "fp":
            by_source = _object(_object(item.get("runs")).get(run_id))
            outcomes = {key: _object(value).get("outcome") for key, value in by_source.items()}
        elif item.get("run_id") == run_id:
            outcomes = {item.get("source"): "fp"}
        for source, outcome in outcomes.items():
            name = {"tp": "tp", "fn": "miss", "fp": "fp"}.get(str(outcome))
            if name is not None:  # an ignored object is not counted
                into = found.setdefault((item.get("agent_id"), source), {})
                into[name] = into.get(name, 0) + 1
    return found


def _bin_objects(output: Mapping[str, object], run_id: str) -> int:
    """The objects of ``run_id`` over the bins of the output's first breakdown. The bins of
    one breakdown hold every scored object once."""
    for bins in _object(output.get("breakdowns")).values():
        total = 0
        for item in _objects(bins):
            count = _object(_object(item.get("runs")).get(run_id)).get("n_objects")
            total += count if type(count) is int else 0
        return total
    return 0


def _counts(documents: Sequence[Mapping[str, object]]) -> Counts:
    """The counts of each output (agent, source), summed over the scenes."""
    found: Counts = {}
    for document in documents:
        for output in _objects(document.get("outputs")):
            totals = _object(output.get("totals"))
            into = found.setdefault((output.get("agent_id"), output.get("source")), {})
            for key in COUNT_KEYS:
                value = totals.get(key)
                into[key] = into.get(key, 0) + (value if type(value) is int else 0)
    return found


def _summary_counts(summary: Mapping[str, object]) -> Counts:
    found: Counts = {}
    for row in _objects(summary.get("rows")):
        counts = {key: row.get(key) for key in COUNT_KEYS}
        found[(row.get("agent_id"), row.get("source"))] = {
            key: value for key, value in counts.items() if type(value) is int
        }
    return found


def _counts_problem(held: Counts, table: Counts, whole: bool) -> bool:
    """Whether the table's counts cannot come from the run whose counts are ``held``: equal
    when the table shows the ``whole`` run, else at most those."""
    for output, counts in table.items():
        limits = held.get(output)
        if limits is None:
            return True
        for key, value in counts.items():
            limit = limits.get(key, 0)
            if value > limit or (whole and value != limit):
                return True
    return False


def _object(value: object) -> Mapping[str, object]:
    return cast(dict[str, object], value) if isinstance(value, dict) else {}


def _objects(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, list):
        return []
    return [_object(item) for item in cast(list[object], value) if _object(item)]


def _numbers(value: object) -> list[float]:
    if not isinstance(value, list):
        return []
    return [
        float(item)
        for item in cast(list[object], value)
        if isinstance(item, (int, float)) and not isinstance(item, bool)
    ]
