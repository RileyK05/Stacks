import re
from functools import cache
from pathlib import Path

QUERIES_DIR = Path(__file__).resolve().parent

_BLOCK_RE = re.compile(r"--\s*name:\s*(\w+)\s*\n(.*?)(?=\n--\s*name:|\Z)", re.DOTALL)


@cache
def load(file_name: str) -> dict[str, str]:
    """Load and cache named SQL blocks from `queries/<file_name>.sql`.

    Files use `-- name: block` markers to delimit multiple named queries. A file
    with no markers returns one block keyed "" (the whole file, stripped).
    """
    text = (QUERIES_DIR / f"{file_name}.sql").read_text(encoding="utf-8")
    blocks: dict[str, str] = {}
    for match in _BLOCK_RE.finditer(text):
        name = match.group(1)
        if name in blocks:
            raise ValueError(f"duplicate query block '{name}' in {file_name}.sql")
        blocks[name] = match.group(2).strip()
    if not blocks:
        return {"": text.strip()}
    return blocks


@cache
def load_postgres(file_name: str) -> dict[str, str]:
    """Postgres overrides for `queries/<file_name>.sql`, from
    `queries/postgres/<file_name>.sql` (DE-03: only the blocks whose SQLite
    text Postgres can't run; most queries are shared)."""
    path = QUERIES_DIR / "postgres" / f"{file_name}.sql"
    if not path.is_file():
        return {}
    shared = load(file_name)
    blocks: dict[str, str] = {}
    for match in _BLOCK_RE.finditer(path.read_text(encoding="utf-8")):
        name = match.group(1)
        if name in blocks:
            raise ValueError(
                f"duplicate query block '{name}' in postgres/{file_name}.sql"
            )
        if name not in shared:
            raise KeyError(
                f"postgres/{file_name}.sql overrides '{name}', which {file_name}.sql "
                "doesn't define"
            )
        blocks[name] = match.group(2).strip()
    return blocks


def _dialect() -> str:
    from src.backend import ports

    return ports.database().dialect


def get(file_name: str, block_name: str) -> str:
    """Return the SQL for a named block. Raises if the block is missing. On
    Postgres a block from `queries/postgres/` replaces the shared one."""
    if _dialect() == "postgres":
        override = load_postgres(file_name).get(block_name)
        if override is not None:
            return override
    blocks = load(file_name)
    if block_name in blocks:
        return blocks[block_name]
    available = ", ".join(sorted(name for name in blocks if name))
    hint = available or "(no named blocks)"
    raise KeyError(
        f"query block '{block_name}' not found in {file_name}.sql (has: {hint})"
    )
