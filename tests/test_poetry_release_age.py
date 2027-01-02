"""A relock takes no release younger than 14 days (`poetry.toml`). Poetry before
2.4.0 ignores that setting without a word, so the `requires-poetry` floor is
checked with it."""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_a_relock_keeps_the_release_age() -> None:
    config = tomllib.loads((ROOT / "poetry.toml").read_text(encoding="utf-8"))
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert config["solver"]["min-release-age"] == 14
    assert project["tool"]["poetry"].get("requires-poetry") == ">=2.4"
