"""Find secret-shaped strings before they reach the public repo.

    .venv/Scripts/python -m scripts.scan_secrets          # tracked + new files
    .venv/Scripts/python -m scripts.scan_secrets --staged # the next commit
    .venv/Scripts/python -m scripts.scan_secrets --history main..HEAD

The repo is public, so this runs before every commit (plan-dual-edition.md,
security rule 2). It is a pattern scan, not a verifier: CI's gitleaks job is
the second layer. Findings are printed masked, so the scan itself never
copies a secret into a terminal log. A line that is a deliberate fixture can
carry `scan-secrets: allow`.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOW_MARKER = "scan-secrets: allow"

PATTERNS: dict[str, re.Pattern[str]] = {
    "anthropic key": re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}"),
    "openai-style key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}"),
    "github token": re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}"),
    "github fine-grained token": re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}"),
    "aws access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "digitalocean token": re.compile(r"\bdop_v1_[a-f0-9]{40,}"),
    "slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "stripe live key": re.compile(r"\b[rs]k_live_[A-Za-z0-9]{20,}"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "database url with password": re.compile(
        r"\bpostgres(?:ql)?://[^:/\s\"']+:[^@/\s\"']{3,}@[^\s\"']+"
    ),
    "hard-coded credential": re.compile(
        r"(?i)\b[a-z_]*(?:api_key|secret|password|token)[a-z_]*\b[\"']?\s*[:=]\s*"
        r"[\"'][A-Za-z0-9_\-./+=]{24,}[\"']"
    ),
}

# Generated or vendored files: huge, never hand-written, and full of hashes.
SKIP_NAMES = {"package-lock.json", "Cargo.lock", "schema.d.ts", "constraints.txt"}
SKIP_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".icns",
    ".webp",
    ".pdf",
    ".zip",
    ".gguf",
    ".onnx",
    ".woff",
    ".woff2",
    ".ttf",
    ".db",
    ".exe",
    ".dll",
    ".pyd",
}


@dataclass(frozen=True)
class Finding:
    where: str
    line: int
    kind: str
    preview: str

    def render(self) -> str:
        return f"{self.where}:{self.line}: {self.kind}: {self.preview}"


def mask(value: str) -> str:
    return f"{value[:6]}…[{len(value)} chars]"


def scan_text(where: str, text: str) -> Iterator[Finding]:
    for number, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for kind, pattern in PATTERNS.items():
            for match in pattern.finditer(line):
                yield Finding(where, number, kind, mask(match.group(0)))


def _skipped(path: str) -> bool:
    name = Path(path).name
    return name in SKIP_NAMES or Path(path).suffix.lower() in SKIP_SUFFIXES


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stdout


def _decode(data: bytes) -> str | None:
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def worktree_files() -> Iterator[tuple[str, str]]:
    """Tracked files plus new files git would add (ignored ones excluded)."""
    for path in _git("ls-files", "-co", "--exclude-standard").splitlines():
        if _skipped(path):
            continue
        file = ROOT / path
        if not file.is_file():
            continue
        text = _decode(file.read_bytes())
        if text is not None:
            yield path, text


def staged_files() -> Iterator[tuple[str, str]]:
    names = _git("diff", "--cached", "--name-only", "--diff-filter=ACMR")
    for path in names.splitlines():
        if _skipped(path):
            continue
        blob = subprocess.run(
            ["git", "show", f":{path}"], cwd=ROOT, check=True, capture_output=True
        ).stdout
        text = _decode(blob)
        if text is not None:
            yield path, text


def history_lines(rev_range: str) -> Iterator[tuple[str, str]]:
    """Added lines in each commit of `rev_range`, grouped as commit:path."""
    log = _git("log", "-p", "--no-color", "--format=@@commit %h", rev_range)
    commit, path = "", ""
    added: list[str] = []
    for line in log.splitlines():
        if line.startswith("@@commit "):
            if added:
                yield f"{commit}:{path}", "\n".join(added)
            commit, path, added = line.split()[1], "", []
        elif line.startswith("+++ "):
            if added:
                yield f"{commit}:{path}", "\n".join(added)
            path, added = line[6:] if line.startswith("+++ b/") else line[4:], []
        elif line.startswith("+") and path and not _skipped(path):
            added.append(line[1:])
    if added:
        yield f"{commit}:{path}", "\n".join(added)


def scan(sources: Iterable[tuple[str, str]]) -> list[Finding]:
    return [finding for where, text in sources for finding in scan_text(where, text)]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--staged", action="store_true", help="scan the index only")
    mode.add_argument("--history", metavar="RANGE", help="scan added lines in RANGE")
    args = parser.parse_args(argv)

    if args.staged:
        findings = scan(staged_files())
    elif args.history:
        findings = scan(history_lines(args.history))
    else:
        findings = scan(worktree_files())

    for finding in findings:
        print(finding.render())
    if findings:
        print(
            f"{len(findings)} possible secret(s). Remove them, or mark a "
            f"deliberate fixture line with '{ALLOW_MARKER}'."
        )
        return 1
    print("no secret-shaped strings found")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
