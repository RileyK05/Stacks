"""The shared frontend packages stay shareable (phase 5a).

`packages/*` are used by the desktop app and the web app alike, so they may
never import the desktop shell (Tauri), SvelteKit's app modules, an app's
own `$lib`, or anything under `apps/`. Every `@stacks/...` import anywhere
must name an export its package declares.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ROOT / "packages"
IMPORT = re.compile(r"""(?:from|import)\s*\(?\s*['"]([^'"]+)['"]""")
FORBIDDEN = ("@tauri-apps", "$lib", "$app", "apps/")


def _sources(root: Path) -> list[Path]:
    return [
        path
        for path in root.rglob("*")
        if path.suffix in (".ts", ".svelte", ".js", ".mjs")
        and "node_modules" not in path.parts
        and ".svelte-kit" not in path.parts
        and "build" not in path.parts
    ]


def test_packages_never_import_an_app_or_the_desktop_shell() -> None:
    problems = []
    for path in _sources(PACKAGES):
        for spec in IMPORT.findall(path.read_text(encoding="utf-8")):
            if spec.startswith(FORBIDDEN) or "/apps/" in spec:
                problems.append(f"{path.relative_to(ROOT)} imports {spec}")
    assert problems == []


def test_every_stacks_import_names_a_declared_export() -> None:
    exports = {}
    for manifest in PACKAGES.glob("*/package.json"):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        exports[data["name"]] = set(data["exports"])
    problems = []
    for path in _sources(PACKAGES) + _sources(ROOT / "apps"):
        for spec in IMPORT.findall(path.read_text(encoding="utf-8")):
            if not spec.startswith("@stacks/"):
                continue
            scope, name, *rest = spec.split("/")
            package = f"{scope}/{name}"
            subpath = "./" + "/".join(rest) if rest else "."
            if package not in exports or subpath not in exports[package]:
                problems.append(f"{path.relative_to(ROOT)} imports {spec}")
    assert problems == []


def test_each_package_lists_the_dependencies_its_sources_import() -> None:
    for manifest in PACKAGES.glob("*/package.json"):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        declared = set(data.get("dependencies", {})) | set(
            data.get("peerDependencies", {})
        )
        for path in _sources(manifest.parent / "src"):
            if path.name.endswith(".test.ts"):
                continue
            for spec in IMPORT.findall(path.read_text(encoding="utf-8")):
                if spec.startswith((".", "node:")):
                    continue
                parts = spec.split("/")
                name = "/".join(parts[:2]) if spec.startswith("@") else parts[0]
                assert name in declared, (
                    f"{data['name']} uses {name} without declaring it"
                )
