"""Helpers for tests that drive the CLI against a tmp_path sandbox."""

from __future__ import annotations

import json
from pathlib import Path

from ssoty.cli import main

CLAUDE = Path(".claude/rules")
CODEX = Path(".codex/skills/global-agent-rules/references")


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def run(*args: object) -> None:
    assert main([str(a) for a in args]) == 0


def names(directory: Path) -> set[str]:
    return {p.name for p in directory.iterdir()}


def manifest(root: Path) -> dict:
    return json.loads((root / "ssoty.json").read_text(encoding="utf-8"))
