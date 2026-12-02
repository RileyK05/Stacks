from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from scripts import build_desktop


def test_installer_build_cleans_stale_output_and_locks_cargo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = tmp_path / "src-tauri"
    bundle = shell / "target" / "release" / "bundle"
    stale = bundle / "nsis" / "Stacks_old_x64-setup.exe"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"old")
    expected = bundle / "nsis" / "Stacks_1.2.3_x64-setup.exe"
    calls: list[tuple[list[str], Path]] = []

    def fake_run(
        command: list[str], *, cwd: Path, check: bool
    ) -> subprocess.CompletedProcess[str]:
        assert check is True
        assert not stale.exists()
        calls.append((command, cwd))
        expected.parent.mkdir(parents=True)
        expected.write_bytes(b"installer")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(build_desktop, "SHELL", shell)
    monkeypatch.setattr(build_desktop.sys, "platform", "win32")
    monkeypatch.setattr(build_desktop.subprocess, "run", fake_run)

    assert build_desktop.build_installer() == [expected]
    command, cwd = calls[0]
    assert cwd == build_desktop.FRONTEND
    assert command[-4:] == ["--bundles", "nsis", "--", "--locked"]


def test_linux_build_needs_both_the_appimage_and_the_deb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = tmp_path / "src-tauri"
    bundle = shell / "target" / "release" / "bundle"
    appimage = bundle / "appimage" / "Stacks_1.2.3_amd64.AppImage"
    deb = bundle / "deb" / "Stacks_1.2.3_amd64.deb"
    produced = [appimage]
    commands: list[list[str]] = []

    def fake_run(
        command: list[str], *, cwd: Path, check: bool
    ) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        for path in produced:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"installer")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(build_desktop, "SHELL", shell)
    monkeypatch.setattr(build_desktop.sys, "platform", "linux")
    monkeypatch.setattr(build_desktop.subprocess, "run", fake_run)

    with pytest.raises(SystemExit, match="exactly one .deb"):
        build_desktop.build_installer()
    assert commands[0][commands[0].index("--bundles") + 1] == "appimage,deb"

    produced.append(deb)
    assert build_desktop.build_installer() == [appimage, deb]


def _fake_bundle(shell: Path, files: list[str]):
    bundle = shell / "target" / "release" / "bundle"

    def fake_run(
        command: list[str], *, cwd: Path, check: bool
    ) -> subprocess.CompletedProcess[str]:
        for name in files:
            path = bundle / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x")
        return subprocess.CompletedProcess(command, 0)

    return bundle, fake_run


def test_without_the_key_the_build_is_unsigned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = tmp_path / "src-tauri"
    _, fake_run = _fake_bundle(shell, ["nsis/Stacks_1.2.3_x64-setup.exe"])
    commands: list[list[str]] = []

    def recording_run(command: list[str], **kwargs: object):
        commands.append(command)
        return fake_run(command, **kwargs)  # type: ignore[arg-type]

    monkeypatch.delenv("TAURI_SIGNING_PRIVATE_KEY", raising=False)
    monkeypatch.setattr(build_desktop, "SHELL", shell)
    monkeypatch.setattr(build_desktop.sys, "platform", "win32")
    monkeypatch.setattr(build_desktop.subprocess, "run", recording_run)

    build_desktop.build_installer()
    assert build_desktop.UPDATER_CONFIG not in commands[0]


def test_with_the_key_tauri_makes_signed_update_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = tmp_path / "src-tauri"
    bundle, fake_run = _fake_bundle(
        shell,
        ["appimage/Stacks_1.2.3_amd64.AppImage", "deb/Stacks_1.2.3_amd64.deb"],
    )
    commands: list[list[str]] = []

    def recording_run(command: list[str], **kwargs: object):
        commands.append(command)
        return fake_run(command, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setenv("TAURI_SIGNING_PRIVATE_KEY", "test-key")
    monkeypatch.delenv("TAURI_SIGNING_PRIVATE_KEY_PASSWORD", raising=False)
    monkeypatch.setattr(build_desktop, "SHELL", shell)
    monkeypatch.setattr(build_desktop.sys, "platform", "linux")
    monkeypatch.setattr(build_desktop.subprocess, "run", recording_run)

    # Without the password Tauri would hang at a prompt: refuse up front.
    with pytest.raises(SystemExit, match="PASSWORD"):
        build_desktop.build_installer()
    assert commands == []

    monkeypatch.setenv("TAURI_SIGNING_PRIVATE_KEY_PASSWORD", "test-password")
    build_desktop.build_installer()
    assert build_desktop.UPDATER_CONFIG in commands[0]

    # The update file exists but nothing signed it: the build must fail.
    with pytest.raises(SystemExit, match="isn't signed"):
        build_desktop.updater_files()
    sig = bundle / "appimage" / "Stacks_1.2.3_amd64.AppImage.sig"
    sig.write_text("signature")
    assert build_desktop.updater_files() == [sig.with_suffix(""), sig]


def test_collect_names_the_mac_update_after_the_dmg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "bundle"
    dmg = bundle / "dmg" / "Stacks_1.2.3_aarch64.dmg"
    tarball = bundle / "macos" / "Stacks.app.tar.gz"
    sig = bundle / "macos" / "Stacks.app.tar.gz.sig"
    for path in (dmg, tarball, sig):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")

    out = tmp_path / "dist"
    copied = build_desktop.collect([dmg], [tarball, sig], out)
    assert sorted(p.name for p in copied) == [
        "Stacks_1.2.3_aarch64.app.tar.gz",
        "Stacks_1.2.3_aarch64.app.tar.gz.sig",
        "Stacks_1.2.3_aarch64.dmg",
    ]


def test_collect_keeps_the_windows_installer_once(tmp_path: Path) -> None:
    exe = tmp_path / "nsis" / "Stacks_1.2.3_x64-setup.exe"
    sig = tmp_path / "nsis" / "Stacks_1.2.3_x64-setup.exe.sig"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    sig.write_text("s")
    copied = build_desktop.collect([exe], [exe, sig], tmp_path / "dist")
    assert sorted(p.name for p in copied) == [exe.name, sig.name]
