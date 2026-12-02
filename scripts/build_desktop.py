"""Build the Stacks installer.

    .venv/Scripts/python -m scripts.build_desktop [--skip-backend] [--collect DIR]

1. bundles the Python backend (src/backend/serve.py), its configs, SQL and
   the Office add-in's pane files into one folder with PyInstaller, placed
   at apps/desktop/src-tauri/backend/;
2. runs `tauri build`, which builds the SPA, compiles the shell, and packs
   both plus the backend folder into this OS's installers (BUNDLES) under
   apps/desktop/src-tauri/target/release/bundle/.

PyInstaller cannot cross-compile, so each OS builds its own installers.

With TAURI_SIGNING_PRIVATE_KEY set (the release workflow sets it from a
secret; docs/desktop-updates.md), `tauri build` also makes the signed files
installed copies update themselves from (UPDATER), and the build fails if
any is missing. Without it the installers are built unsigned, with no update
files: fine for trying a build locally. `--collect DIR` copies everything to
publish into DIR under the names the release and latest.json use.

Needs the `desktop` extra (PyInstaller), Node.js, and a Rust toolchain.
Model files and the llama.cpp runtime are NOT bundled: the user downloads
them from Settings into their data folder, checksummed.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "apps" / "desktop"
SHELL = FRONTEND / "src-tauri"
BACKEND_NAME = "stacks-backend"
BUNDLE_CONFIG = SHELL / "tauri.bundle.conf.json"

# Tauri bundle targets per OS, and the installer file each one produces.
# macOS and Linux are experimental: built by CI, not yet tested by hand.
BUNDLES: dict[str, dict[str, str]] = {
    "win32": {"nsis": ".exe"},
    "darwin": {"dmg": ".dmg"},
    "linux": {"appimage": ".AppImage", "deb": ".deb"},
}


# The file each OS's installed app updates from, found under the bundle
# folder, and signed next to it as <file>.sig. Windows and Linux update from
# the installer itself; macOS from a tarball of the app (the .dmg can't be
# applied in place). The .deb can't update itself: those users reinstall.
UPDATER: dict[str, str] = {
    "win32": "nsis/*-setup.exe",
    "darwin": "macos/*.app.tar.gz",
    "linux": "appimage/*.AppImage",
}

# Tauri merges this over tauri.conf.json when the key is present.
UPDATER_CONFIG = '{"bundle": {"createUpdaterArtifacts": true}}'


def signing_enabled() -> bool:
    return bool(os.environ.get("TAURI_SIGNING_PRIVATE_KEY", "").strip())


def _bundles() -> dict[str, str]:
    try:
        return BUNDLES[sys.platform]
    except KeyError:
        raise SystemExit(f"no installer defined for {sys.platform}") from None


# Never shipped. The torch stack is a dev-time parity reference for the
# encoders. scipy (with scikit-learn) arrives with it in the dev
# environment and was being bundled through onnxruntime's offline tools:
# about 67 MB the backend never imports. onnxruntime's transformers,
# quantization and tools packages are model-conversion scripts; the
# runtime is onnxruntime.capi. The rest are dev tools.
EXCLUDED_MODULES = (
    "torch",
    "sentence_transformers",
    "transformers",
    "scipy",
    "sklearn",
    "sympy",
    "onnxruntime.transformers",
    "onnxruntime.quantization",
    "onnxruntime.tools",
    "mypy",
    "pytest",
    "_pytest",
    "tkinter",
    "IPython",
    "matplotlib",
    "pandas",
)


def build_backend() -> Path:
    common = ROOT / "src" / "backend" / "common"
    datas = [
        (ROOT / "configs", "configs"),
        (
            ROOT / "src/backend/office_reader/capture_windows.ps1",
            "src/backend/office_reader",
        ),
        (common / "migrations", "src/backend/common/migrations"),
        (common / "queries", "src/backend/common/queries"),
        # The Office task pane the backend serves (src/backend/office_addin).
        (ROOT / "src" / "office-addin" / "public", "src/office-addin/public"),
    ]
    work = ROOT / "build" / "pyinstaller"
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        # A console program: the shell talks to it over stdin/stdout and
        # starts it without a window (CREATE_NO_WINDOW).
        "--console",
        "--name",
        BACKEND_NAME,
        "--distpath",
        str(work / "dist"),
        "--workpath",
        str(work),
        "--specpath",
        str(ROOT / "build"),
        "--paths",
        str(ROOT),
        # uvicorn picks its implementations at runtime.
        "--collect-submodules",
        "uvicorn",
        # In-process encoders run on ONNX Runtime; the torch stack is only a
        # dev-time parity reference and must never be bundled.
        "--collect-all",
        "onnxruntime",
        "--collect-submodules",
        "tokenizers",
        # Artifact export: Word and PowerPoint build from template files
        # shipped inside their packages.
        "--collect-data",
        "docx",
        "--collect-data",
        "pptx",
    ]
    for module in EXCLUDED_MODULES:
        command += ["--exclude-module", module]
    for source, target in datas:
        command += ["--add-data", f"{source}{os.pathsep}{target}"]
    command.append(str(ROOT / "src" / "backend" / "serve.py"))
    subprocess.run(command, cwd=ROOT, check=True)

    target = SHELL / "backend"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(work / "dist" / BACKEND_NAME, target)
    return target


def build_installer() -> list[Path]:
    """Run `tauri build` for this OS; returns one installer per bundle."""
    bundles = _bundles()
    npm = "npm.cmd" if sys.platform == "win32" else "npm"
    bundle = SHELL / "target" / "release" / "bundle"
    if bundle.exists():
        shutil.rmtree(bundle)
    configs = ["--config", str(BUNDLE_CONFIG)]
    if signing_enabled():
        # With no password, `tauri build` stops at a password prompt no one
        # can answer (CI, or a piped local run) and hangs; fail instead.
        if not os.environ.get("TAURI_SIGNING_PRIVATE_KEY_PASSWORD"):
            raise SystemExit(
                "TAURI_SIGNING_PRIVATE_KEY is set but "
                "TAURI_SIGNING_PRIVATE_KEY_PASSWORD isn't (docs/desktop-updates.md)"
            )
        configs += ["--config", UPDATER_CONFIG]
    subprocess.run(
        [
            npm,
            "run",
            "tauri",
            "--",
            "build",
            *configs,
            "--bundles",
            ",".join(bundles),
            "--",
            "--locked",
        ],
        cwd=FRONTEND,
        check=True,
    )
    installers = []
    for suffix in bundles.values():
        found = sorted(bundle.rglob(f"*{suffix}"))
        if len(found) != 1:
            raise SystemExit(
                f"Tauri must produce exactly one {suffix} installer; found {len(found)}"
            )
        installers += found
    return installers


def updater_files() -> list[Path]:
    """The signed update file for this OS and its signature."""
    bundle = SHELL / "target" / "release" / "bundle"
    found = sorted(bundle.glob(UPDATER[sys.platform]))
    if len(found) != 1:
        raise SystemExit(
            f"Tauri must produce exactly one update file ({UPDATER[sys.platform]}); "
            f"found {len(found)}"
        )
    signature = found[0].with_name(found[0].name + ".sig")
    if not signature.is_file():
        raise SystemExit(f"the update file isn't signed: no {signature.name}")
    return [found[0], signature]


def collect(installers: list[Path], updater: list[Path], out: Path) -> list[Path]:
    """Copy what a release publishes into `out`.

    The macOS update tarball comes out as plain `Stacks.app.tar.gz`; it's
    renamed after the .dmg (`Stacks_X.Y.Z_aarch64.app.tar.gz`) so a release
    holds each version's files under their own names.
    """
    out.mkdir(parents=True, exist_ok=True)
    names: dict[Path, str] = {path: path.name for path in installers + updater}
    dmg = next((p for p in installers if p.suffix == ".dmg"), None)
    if dmg is not None:
        for path in updater:
            if ".app.tar.gz" in path.name:
                tail = path.name[path.name.index(".app.tar.gz") :]
                names[path] = dmg.name.removesuffix(".dmg") + tail
    copied = []
    for path, name in names.items():
        target = out / name
        shutil.copy2(path, target)
        copied.append(target)
    return copied


def _size(path: Path) -> str:
    total = (
        sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
        if path.is_dir()
        else path.stat().st_size
    )
    return f"{total / 1e6:.0f} MB"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="build_desktop")
    parser.add_argument(
        "--skip-backend",
        action="store_true",
        help="reuse the backend already in src-tauri/backend/",
    )
    parser.add_argument(
        "--collect",
        type=Path,
        metavar="DIR",
        help="copy the installers and update files to publish into DIR",
    )
    args = parser.parse_args(argv)
    if args.skip_backend:
        backend = SHELL / "backend"
        if (
            not (backend / f"{BACKEND_NAME}.exe").exists()
            and not (backend / BACKEND_NAME).exists()
        ):
            raise SystemExit(
                "no backend in src-tauri/backend/; build without --skip-backend"
            )
    else:
        backend = build_backend()
    print(f"backend: {backend} ({_size(backend)})")
    installers = build_installer()
    for installer in installers:
        print(f"installer: {installer} ({_size(installer)})")
    updater: list[Path] = []
    if signing_enabled():
        updater = updater_files()
        print(f"update file: {updater[0]} (signed)")
    else:
        print("no TAURI_SIGNING_PRIVATE_KEY: unsigned build, no update files")
    if args.collect is not None:
        for path in collect(installers, updater, args.collect):
            print(f"collected: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
