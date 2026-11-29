"""The core stays edition-neutral (scripts/check_core_imports.py)."""

from __future__ import annotations

import pytest
from scripts import check_core_imports


def _messages(source: str) -> list[str]:
    return [v.message for v in check_core_imports.check_source("x.py", source)]


def test_the_core_is_edition_neutral() -> None:
    violations = check_core_imports.check_core()
    assert violations == [], "\n".join(v.render() for v in violations)


def test_every_core_package_exists() -> None:
    missing = [
        package
        for package in check_core_imports.CORE_PACKAGES
        if not (check_core_imports.BACKEND / package).is_dir()
    ]
    assert missing == []


@pytest.mark.parametrize(
    "source",
    [
        "import sqlite3",
        "import keyring",
        "from keyring.errors import PasswordDeleteError",
        "from src.backend.common import secrets",
        "from src.backend.common.secrets import get_api_key",
        "from src.backend.editions.desktop import desktop_edition",
    ],
)
def test_forbidden_imports_are_caught(source: str) -> None:
    assert _messages(source)


def test_storage_file_functions_are_caught_but_helpers_are_not() -> None:
    assert _messages("storage.read_stored(c, s, None, max_decompressed_bytes=1)")
    assert _messages("from src.backend.common.storage import open_stored")
    assert _messages("p = storage.storage_root() / 'x'")
    assert _messages("name = storage.sanitize_display_name(n)") == []
    assert _messages("from src.backend.common.storage import EmptyUploadError") == []


def test_data_folder_settings_are_caught() -> None:
    assert _messages("root = get_settings().storage_root")
    assert _messages("p = DEFAULT_DATA_DIR / 'raw'")


def test_ports_are_the_allowed_way() -> None:
    source = (
        "from src.backend import ports\n"
        "data = ports.blobs().read(c, s, None, max_decompressed_bytes=1)\n"
        "busy = ports.database().is_busy_error(err)\n"
    )
    assert _messages(source) == []
