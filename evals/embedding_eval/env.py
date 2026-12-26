"""API keys for the eval: environment first, then `.env.fixtures` at the repo root.

Key values are never printed, logged, or written anywhere.
"""

import os
from pathlib import Path

_FIXTURES = Path(__file__).resolve().parents[2] / ".env.fixtures"


def _parse_fixtures() -> dict[str, str]:
    if not _FIXTURES.is_file():
        return {}
    values: dict[str, str] = {}
    for line in _FIXTURES.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        values[name.strip()] = value.strip().strip("'\"")
    return values


def load_key(name: str) -> str:
    """Return the value of `name` from the environment or `.env.fixtures`."""
    value = os.environ.get(name) or _parse_fixtures().get(name)
    if not value:
        raise RuntimeError(f"{name} is not set in the environment or in {_FIXTURES.name}")
    return value
