"""The pre-commit secret scan (scripts/scan_secrets.py).

Fake secrets are assembled at runtime so this file never contains a
secret-shaped literal itself, and the repo scan stays clean.
"""

from __future__ import annotations

import pytest
from scripts import scan_secrets


def _kinds(text: str) -> list[str]:
    return [finding.kind for finding in scan_secrets.scan_text("f.py", text)]


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("anthropic key", "sk-" + "ant-" + "a1B2" * 8),
        ("github token", "gh" + "p_" + "Z9" * 18),
        ("aws access key", "AK" + "IA" + "ABCDEFGHIJKLMNOP"),
        ("private key", "-----BEGIN RSA " + "PRIVATE KEY-----"),
        ("database url with password", "postgresql://app:" + "hunter22" + "@db.host/x"),
        ("stripe live key", "sk" + "_live_" + "x7" * 14),
    ],
)
def test_each_planted_secret_is_found(kind: str, value: str) -> None:
    assert kind in _kinds(f'VALUE = "{value}"\n')


def test_hard_coded_credentials_are_found_but_short_fixtures_are_not() -> None:
    long_value = "Q" * 30
    assert "hard-coded credential" in _kinds(f'API_KEY = "{long_value}"')
    assert _kinds('PASSWORD = "correct-horse"') == []


def test_findings_are_masked() -> None:
    value = "sk-" + "ant-" + "secretpart" * 4
    (finding,) = scan_secrets.scan_text("cfg.toml", f"key = '{value}'")
    assert value not in finding.render()
    assert finding.render().startswith("cfg.toml:1: anthropic key: sk-ant…")


def test_the_allow_marker_skips_a_deliberate_fixture() -> None:
    value = "sk-" + "ant-" + "z" * 30
    assert _kinds(f'FAKE = "{value}"  # scan-secrets: allow') == []


def test_placeholders_in_env_examples_pass() -> None:
    text = "PGPASSWORD=replace-me\nJWT_SECRET=replace-with-32-random-bytes\n"
    assert _kinds(text) == []


def test_history_lines_group_added_lines_by_commit_and_path(monkeypatch) -> None:
    log = "\n".join(
        [
            "@@commit abc123",
            "diff --git a/x.py b/x.py",
            "+++ b/x.py",
            "+added one",
            "-removed",
            "+added two",
            "@@commit def456",
            "+++ b/package-lock.json",
            "+skipped",
        ]
    )
    monkeypatch.setattr(scan_secrets, "_git", lambda *args: log)
    assert list(scan_secrets.history_lines("a..b")) == [
        ("abc123:x.py", "added one\nadded two")
    ]


def test_the_repository_is_clean() -> None:
    findings = scan_secrets.scan(scan_secrets.worktree_files())
    assert findings == [], "\n".join(finding.render() for finding in findings)
