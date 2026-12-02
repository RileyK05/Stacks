"""Write `latest.json`, the file installed desktop apps check for updates.

    python -m scripts.updater_manifest 0.4.0 dist > dist/latest.json

`dist` holds a release's files as `build_desktop --collect` named them: each
system's update file next to its `.sig`. The app asks for
https://github.com/RileyK05/Stacks/releases/latest/download/latest.json
(tauri.conf.json), so the newest published release's copy is the one that
counts. It names the version, the notes, and for each system the URL of the
update file and its signature; the app installs a file only if the
signature matches the public key built into it (docs/desktop-updates.md).

Every release must carry all three systems: a system left out would silently
stop getting updates, so a missing one fails the release instead.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from scripts.release_notes import CHANGELOG, release_notes

RELEASE_URL = "https://github.com/RileyK05/Stacks/releases/download/v{version}/{name}"

# The update file's ending → Tauri's operating-system name for it.
KINDS = {
    "-setup.exe": "windows",
    ".app.tar.gz": "darwin",
    ".AppImage": "linux",
}
REQUIRED = ("windows-x86_64", "darwin-aarch64", "linux-x86_64")


def _arch(name: str) -> str:
    if re.search(r"(aarch64|arm64)", name):
        return "aarch64"
    if re.search(r"(x64|amd64|x86_64)", name):
        return "x86_64"
    raise SystemExit(f"can't tell the processor type from {name}")


def platforms(dist: Path, version: str) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for path in sorted(dist.iterdir()):
        kind = next((k for end, k in KINDS.items() if path.name.endswith(end)), None)
        if kind is None:
            continue
        if version not in path.name:
            raise SystemExit(f"{path.name} isn't a {version} file")
        signature = path.with_name(path.name + ".sig")
        if not signature.is_file():
            raise SystemExit(f"{path.name} has no signature ({signature.name})")
        key = f"{kind}-{_arch(path.name)}"
        if key in found:
            raise SystemExit(f"two update files for {key}")
        found[key] = {
            "signature": signature.read_text(encoding="utf-8").strip(),
            "url": RELEASE_URL.format(version=version, name=quote(path.name)),
        }
    missing = [key for key in REQUIRED if key not in found]
    if missing:
        raise SystemExit(f"no update file for {', '.join(missing)}")
    return found


def manifest(
    version: str, dist: Path, notes: str, now: datetime | None = None
) -> dict[str, object]:
    moment = (now or datetime.now(UTC)).replace(microsecond=0)
    return {
        "version": version,
        "notes": notes,
        "pub_date": moment.isoformat().replace("+00:00", "Z"),
        "platforms": platforms(dist, version),
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        raise SystemExit("usage: python -m scripts.updater_manifest X.Y.Z DIST")
    version, dist = args[0], Path(args[1])
    notes = release_notes(version, CHANGELOG.read_text(encoding="utf-8"))
    print(json.dumps(manifest(version, dist, notes), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
