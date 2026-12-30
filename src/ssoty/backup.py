"""Timestamped, path-preserving backups taken before any mutation (fix, sync, adopt, add)."""

from __future__ import annotations

import os
import shutil
from datetime import datetime, timezone
from itertools import count
from pathlib import Path

# Backup subdirectory for nodes that live outside the audited root.
_OUTSIDE_ROOT_DIR = "_outside-root"


def make_backup_dir_name(now: datetime | None = None) -> str:
    """UTC timestamp like ``20260530T101500Z`` for the backup subdir."""
    now = now or datetime.now(timezone.utc)
    return now.strftime("%Y%m%dT%H%M%SZ")


def backup_node(src: Path, root: Path, backup_dir: Path) -> Path:
    """Copy ``src`` into ``backup_dir`` preserving its path relative to ``root``.

    Symlinks (broken or not) are copied as the link node itself so the dead
    target string remains recoverable. Returns the backup destination path.
    """
    try:
        rel = src.relative_to(root)
    except ValueError:
        # src is outside root (e.g. an external canonical home). Keep its full path:
        # two same-named files must not collide, or the second would go unsaved.
        rel = Path(_OUTSIDE_ROOT_DIR, *Path(os.path.abspath(src)).parts[1:])
    dst = backup_dir / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    # Idempotent within one backup run: backing the SAME node up twice (e.g. a
    # harness-specific rule whose source and original are the same path) must not
    # crash on the second os.symlink with FileExistsError — the existing backup
    # already preserves identical content, so skip.
    if dst.exists() or dst.is_symlink():
        return dst
    if src.is_symlink():
        # Recreate the link node with its (possibly dead) target. Done explicitly
        # via os.symlink rather than shutil.copy2(follow_symlinks=False), whose
        # copystat-on-a-dangling-symlink is not portable across Python/OS (it
        # silently skipped the backup on Linux + Python 3.10/3.11).
        os.symlink(os.readlink(src), dst)
    elif src.is_dir():
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst)
    return dst


def ensure_backup_dir(root: Path, stamp: str | None = None) -> Path:
    """Create and return ``<root>/.ssoty-backup/<stamp>/`` (mkdir parents).

    Without an explicit ``stamp`` the directory is always NEW: ``backup_node`` skips paths
    already saved, so sharing a directory between two runs would lose the second backup.
    """
    base = root / ".ssoty-backup"
    if stamp:
        backup_dir = base / stamp
        backup_dir.mkdir(parents=True, exist_ok=True)
        return backup_dir
    base.mkdir(parents=True, exist_ok=True)
    name = make_backup_dir_name()
    for n in count(1):
        backup_dir = base / (name if n == 1 else f"{name}-{n}")
        try:
            backup_dir.mkdir()
        except FileExistsError:
            continue
        return backup_dir
    raise AssertionError("unreachable")  # pragma: no cover


class BackupManager:
    """Back up nodes into one timestamped dir per run, created on the first :meth:`backup` call,
    so a run that replaces nothing leaves no empty dir behind."""

    def __init__(self, root: Path, stamp: str | None = None):
        self._root = root
        self._stamp = stamp
        self._dir: Path | None = None

    @property
    def dir(self) -> Path | None:
        return self._dir

    def backup(self, node: Path) -> None:
        if self._dir is None:
            self._dir = ensure_backup_dir(self._root, self._stamp)
        backup_node(node, self._root, self._dir)
