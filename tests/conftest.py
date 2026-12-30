"""Shared fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest
from sandbox import CLAUDE, CODEX


@pytest.fixture(autouse=True)
def _isolated_user_dirs(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point ``~`` and the ssoty config at a sandbox so no test reads or writes the real ones."""
    home = tmp_path_factory.mktemp("isolated-home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    return home


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake $HOME with empty claude-code and codex rule dirs; the ssoty home is <root>/.ssoty."""
    home = tmp_path / "home"
    (home / CLAUDE).mkdir(parents=True)
    (home / CODEX).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    return home
