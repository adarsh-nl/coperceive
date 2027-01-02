# SPDX-License-Identifier: Apache-2.0
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportPrivateUsage=false
"""``coperceive repro export`` and ``bundle export`` without ``--capsule`` write the bytes they
wrote before.

Three outputs are pinned: the version 1 card of a saved profile run (from
``tests/test_repro_card.py``), the version 1 card of a local model run made with the fake
plugin (``--root``), and a result bundle of the demo's imported predictions. Every input is
synthetic. Only names that exist in every version of the exporters are used here, so this
file also runs against the code before the capsule export was added, where it must pass too.

The coperceive version, the checkout commit and the times a run records are pinned: they
change with every release, commit or call and are not part of what is pinned. So are the
digests of each scene that ``metrics.json`` records, which hold the last digit of every point.
That record is newer than the capsule export: the local card and the bundle hold a
``metrics.json`` each, so their sums are of the version that added it.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import socket
import zipfile
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

import coperceive._version
import coperceive.scene_fingerprint
import pytest
from coperceive.bundle import BundleExportRequest, export_bundle
from coperceive.bundle import export as bundle_exporter
from coperceive.cli import main
from coperceive.demo import create
from coperceive.models import batch, commands
from coperceive.repro import export as exporter
from coperceive.repro.export import ExportRequest, export_card
from coperceive.store import write_scene

from tests.cooperative import cooperative_scene
from tests.fake_model_plugin import MANIFEST as FAKE
from tests.test_repro_card import PLAN_ID, TOKEN, _profile_tree, _remote_run

#: The sha256 of the card's text, with the coperceive version and checkout commit pinned.
V1_PROFILE_CARD_SHA256 = "0fa160d0a617423d3ed848bb2033ebd2dd4b77e72806f865a06a064354bb4637"
#: The sha256 of the local card's text (a fake-plugin model run whose options hold no path).
V1_LOCAL_CARD_SHA256 = "ddcb01b41625fc7c3310defc7d8857662ddcad601ad9c91101b4f8e4340869b7"
#: The sha256 of the bundle's ``repro/card.json``, and of its listing (see ``_listing``).
BUNDLE_CARD_SHA256 = "0a575fd1d5d66ea3c7f5d3a69897cc6a89a16a8f675159e0829c24ee6a8f4d04"
BUNDLE_LISTING_SHA256 = "7c3efae8a8605c2a3b4669455484c50914a200f7a202ea9e7fe0b1fecd5506e8"
WRITTEN = "2026-11-02T12:00:00Z"


def _no_digest(parts: Iterable[bytes]) -> str:
    return "0" * 64


@pytest.fixture(autouse=True)
def fixed_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Pin the account, host and home the scrubber reads from this machine, the coperceive
    version every writer records, and the checkout commit the card records. The plotting
    library gets its own settings folder, as the pinned home does not exist."""
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "matplotlib"))
    monkeypatch.setattr(getpass, "getuser", lambda: "zz9999")
    monkeypatch.setattr(socket, "gethostname", lambda: "node042.cluster.example")
    monkeypatch.setattr(socket, "getfqdn", lambda: "node042.cluster.example")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/home/zz9999")))
    monkeypatch.setenv("USER", "zz9999")
    monkeypatch.setenv("LOGNAME", "zz9999")
    monkeypatch.setattr(coperceive._version, "version", lambda: "0.0.0")
    monkeypatch.setattr(exporter, "coperceive_version", lambda: "0.0.0")
    monkeypatch.setattr(exporter, "_repo_commit", lambda: None)
    monkeypatch.setattr(bundle_exporter, "__version__", "0.0.0")
    monkeypatch.setattr(coperceive.scene_fingerprint, "_sha256", _no_digest)


def _text(card: dict[str, object]) -> str:
    return json.dumps(card, indent=2, sort_keys=True, allow_nan=False) + "\n"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_repro_export_without_capsule_writes_the_same_bytes(tmp_path: Path) -> None:
    """The version 1 card of a saved profile run, pinned byte for byte."""
    tree = _profile_tree(tmp_path / "lab", "beta")
    _remote_run(tree, token=TOKEN, hostname="login.example.edu")
    card = export_card(
        ExportRequest(
            run_id=PLAN_ID,
            profile_path=tree / "profile.json",
            created_utc=WRITTEN,
            time_limit="01:00:00",
            memory="8G",
        )
    )
    assert card["schema_version"] == 1
    assert _sha256(_text(card).encode("utf-8")) == V1_PROFILE_CARD_SHA256
    out = tmp_path / "card.json"
    main(
        [
            *("repro", "export", PLAN_ID, "--profile", str(tree / "profile.json")),
            *("--time-limit", "01:00:00", "--memory", "8G", "--out", str(out)),
        ]
    )
    written = json.loads(out.read_text(encoding="utf-8"))
    # Only the time of writing, and the version 1 id that hashes it, differ from the pinned card.
    same_time = {**card, "id": written["id"], "created_utc": written["created_utc"]}
    assert out.read_text(encoding="utf-8") == _text(same_time)


def test_a_local_version_1_card_of_a_model_run_writes_the_same_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``repro export --root`` of a run that ``model run --evaluate`` made with the fake
    plugin, whose options hold no path, pinned byte for byte."""
    for module in (commands, batch):
        monkeypatch.setattr(module, "utc_now", lambda: "2026-11-02T10:00:00Z")
    scenes = tmp_path / "scenes"
    write_scene(replace(cooperative_scene(), scene_id="coop"), scenes / "coop")
    try:
        main(
            [
                *("model", "run", "--manifest", str(FAKE), "--scenes", str(scenes)),
                *("--out", str(scenes / "predictions"), "--run-id", "r1", "--evaluate"),
            ]
        )
    except SystemExit as exc:
        assert not exc.code
    card = export_card(ExportRequest(run_id="r1", scenes_root=scenes, created_utc=WRITTEN))
    assert card["schema_version"] == 1
    assert _sha256(_text(card).encode("utf-8")) == V1_LOCAL_CARD_SHA256
    out = tmp_path / "card.json"
    main(["repro", "export", "r1", "--root", str(scenes), "--out", str(out)])
    written = json.loads(out.read_text(encoding="utf-8"))
    same_time = {**card, "id": written["id"], "created_utc": written["created_utc"]}
    assert out.read_text(encoding="utf-8") == _text(same_time)


def _listing(manifest: dict[str, object]) -> bytes:
    """Every file the bundle lists with its sha256, size and kind, and the manifest's privacy
    block and rerun command. Frame previews are left out: they are pictures drawn by the
    plotting library, whose bytes depend on that library and not on the exporter."""
    contents = manifest["contents"]
    assert isinstance(contents, list)
    lines = [
        f"{item['path']} {item['sha256']} {item['size']} {item['kind']}"
        for item in contents
        if isinstance(item, dict) and item["kind"] != "frame-preview"
    ]
    lines.append(json.dumps(manifest["privacy"], sort_keys=True))
    lines.append(str(manifest["rerun_command"]))
    return "\n".join(lines).encode("utf-8")


def test_a_bundle_without_capsule_writes_the_same_files(tmp_path: Path) -> None:
    """``bundle export`` of the demo's imported predictions, with ``created_utc`` pinned:
    the version 1 card in it and every listed file (bar the frame previews)."""
    root = create(tmp_path / "demo", seed=0).root
    bundle = export_bundle(
        BundleExportRequest(
            run_id="demo",
            scenes_root=root / "scenes",
            predictions_root=root / "predictions",
            out=tmp_path / "demo.cpbundle",
            title="Synthetic demo results",
            created_utc=WRITTEN,
        )
    )
    with zipfile.ZipFile(bundle) as archive:
        card = archive.read("repro/card.json")
        manifest = json.loads(archive.read("bundle.json"))
    assert json.loads(card)["schema_version"] == 1
    assert _sha256(card) == BUNDLE_CARD_SHA256
    assert _sha256(_listing(manifest)) == BUNDLE_LISTING_SHA256
