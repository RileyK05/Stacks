"""Keep the core edition-neutral.

    .venv/Scripts/python -m scripts.check_core_imports

The core subsystems run unchanged in the desktop and web editions, so they
reach the keychain, the database engine and stored files only through
`src.backend.ports` (docs/plan-dual-edition.md, "Core and ports"). This
check fails when a core module imports `keyring` or `sqlite3`, imports an
edition or the keychain module, calls one of storage's file functions, or
reads a data-folder setting. tests/test_core_imports.py runs it.
"""

from __future__ import annotations

import ast
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "src" / "backend"

CORE_PACKAGES = (
    "ingest",
    "rag",
    "retrieval",
    "graph",
    "artifacts",
    "student_model",
    "tutor",
    "assistant",
    "memory",
    "evals",
    "sync",
)

FORBIDDEN_MODULES = {
    "keyring": "use ports.secrets()",
    "sqlite3": "use ports.database() (is_busy_error, is_unique_violation, ...)",
    "src.backend.common.secrets": "use ports.secrets()",
    "src.backend.editions": "core code must not know which edition runs it",
}

# storage.py's functions that touch stored files; its pure helpers (display
# names, temp-file staging, limit errors) stay available.
STORAGE_FILE_FUNCTIONS = {
    "read_stored": "ports.blobs().read",
    "open_stored": "ports.blobs().open",
    "iter_stored": "ports.blobs().iter",
    "write_stored": "ports.blobs().write_from_temp",
    "write_stored_from_temp": "ports.blobs().write_from_temp",
    "remove_stored": "ports.blobs().remove",
    "remove_course_directory": "ports.blobs().remove_course",
    "storage_root": "ports.blobs()",
    "source_disk_path": "ports.blobs()",
}

DATA_FOLDER_SETTINGS = {"storage_root", "data_dir", "database_path", "export_dir"}
DATA_FOLDER_NAMES = {"DEFAULT_DATA_DIR"}


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    message: str

    def render(self) -> str:
        return f"{self.path}:{self.line}: {self.message}"


def _forbidden_module(name: str) -> str | None:
    for module, advice in FORBIDDEN_MODULES.items():
        if name == module or name.startswith(module + "."):
            return f"imports {name} ({advice})"
    return None


def check_source(path: str, source: str) -> list[Violation]:
    tree = ast.parse(source, filename=path)
    found: list[Violation] = []

    def flag(node: ast.AST, message: str) -> None:
        found.append(Violation(path, getattr(node, "lineno", 0), message))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if message := _forbidden_module(alias.name):
                    flag(node, message)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if message := _forbidden_module(node.module):
                flag(node, message)
            for alias in node.names:
                if message := _forbidden_module(f"{node.module}.{alias.name}"):
                    flag(node, message)
                if node.module == "src.backend.common.storage" and (
                    alias.name in STORAGE_FILE_FUNCTIONS
                ):
                    flag(
                        node,
                        f"imports storage.{alias.name} "
                        f"(use {STORAGE_FILE_FUNCTIONS[alias.name]})",
                    )
        elif isinstance(node, ast.Attribute):
            if (
                isinstance(node.value, ast.Name)
                and node.value.id == "storage"
                and node.attr in STORAGE_FILE_FUNCTIONS
            ):
                flag(
                    node,
                    f"calls storage.{node.attr} "
                    f"(use {STORAGE_FILE_FUNCTIONS[node.attr]})",
                )
            elif node.attr in DATA_FOLDER_SETTINGS:
                flag(node, f"reads the data-folder setting .{node.attr}")
        elif isinstance(node, ast.Name) and node.id in DATA_FOLDER_NAMES:
            flag(node, f"uses {node.id} (data-folder paths belong to the edition)")
    return found


def core_files() -> list[Path]:
    return sorted(
        path
        for package in CORE_PACKAGES
        if (BACKEND / package).is_dir()
        for path in (BACKEND / package).rglob("*.py")
    )


def check_core() -> list[Violation]:
    violations: list[Violation] = []
    for path in core_files():
        relative = path.relative_to(ROOT).as_posix()
        violations.extend(check_source(relative, path.read_text(encoding="utf-8")))
    return violations


def main() -> int:
    violations = check_core()
    for violation in violations:
        print(violation.render())
    if violations:
        print(f"{len(violations)} core import violation(s)")
        return 1
    print(f"core is edition-neutral ({len(core_files())} files checked)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
