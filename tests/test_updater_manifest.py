"""latest.json for installed desktop apps (scripts/updater_manifest.py)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from scripts import updater_manifest

FILES = {
    "Stacks_1.2.3_x64-setup.exe": "sig-windows",
    "Stacks_1.2.3_aarch64.app.tar.gz": "sig-mac",
    "Stacks_1.2.3_amd64.AppImage": "sig-linux",
}


def _dist(tmp_path: Path, files: dict[str, str] = FILES) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    for name, signature in files.items():
        (dist / name).write_bytes(b"x")
        (dist / f"{name}.sig").write_text(signature + "\n")
    # Files that aren't update files are ignored.
    (dist / "Stacks_1.2.3_aarch64.dmg").write_bytes(b"x")
    (dist / "Stacks_1.2.3_amd64.deb").write_bytes(b"x")
    return dist


def test_the_manifest_lists_every_system_with_its_signature(tmp_path: Path) -> None:
    now = datetime(2026, 12, 2, 15, 30, 5, 123, tzinfo=UTC)
    data = updater_manifest.manifest("1.2.3", _dist(tmp_path), "Notes.", now)
    assert data["version"] == "1.2.3"
    assert data["notes"] == "Notes."
    assert data["pub_date"] == "2026-12-02T15:30:05Z"
    base = "https://github.com/RileyK05/Stacks/releases/download/v1.2.3/"
    assert data["platforms"] == {
        "windows-x86_64": {
            "signature": "sig-windows",
            "url": base + "Stacks_1.2.3_x64-setup.exe",
        },
        "darwin-aarch64": {
            "signature": "sig-mac",
            "url": base + "Stacks_1.2.3_aarch64.app.tar.gz",
        },
        "linux-x86_64": {
            "signature": "sig-linux",
            "url": base + "Stacks_1.2.3_amd64.AppImage",
        },
    }


def test_a_missing_system_fails_the_release(tmp_path: Path) -> None:
    files = {k: v for k, v in FILES.items() if not k.endswith(".AppImage")}
    with pytest.raises(SystemExit, match="linux-x86_64"):
        updater_manifest.platforms(_dist(tmp_path, files), "1.2.3")


def test_an_unsigned_update_file_fails_the_release(tmp_path: Path) -> None:
    dist = _dist(tmp_path)
    (dist / "Stacks_1.2.3_amd64.AppImage.sig").unlink()
    with pytest.raises(SystemExit, match="no signature"):
        updater_manifest.platforms(dist, "1.2.3")


def test_another_versions_file_fails_the_release(tmp_path: Path) -> None:
    dist = _dist(tmp_path)
    (dist / "Stacks_1.2.2_amd64.AppImage").write_bytes(b"x")
    (dist / "Stacks_1.2.2_amd64.AppImage.sig").write_text("old")
    with pytest.raises(SystemExit, match="isn't a 1.2.3 file"):
        updater_manifest.platforms(dist, "1.2.3")
