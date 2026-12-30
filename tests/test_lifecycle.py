"""End-to-end lifecycle tests: adopt -> init -> add -> sync must compose without leaking rules.

Every test runs the real CLI entry point against a tmp_path sandbox (HOME is isolated in conftest).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ssoty.cli import main
from ssoty.resolver import resolve_all

CLAUDE = Path(".claude/rules")
CODEX = Path(".codex/skills/global-agent-rules/references")


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake $HOME with empty claude-code and codex rule dirs; the ssoty home is <root>/.ssoty."""
    home = tmp_path / "home"
    (home / CLAUDE).mkdir(parents=True)
    (home / CODEX).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    return home


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _run(*args: object) -> None:
    assert main([str(a) for a in args]) == 0


def _names(directory: Path) -> set[str]:
    return {p.name for p in directory.iterdir()}


def _manifest(root: Path) -> dict:
    return json.loads((root / "ssoty.json").read_text(encoding="utf-8"))


# --- init: which directory is the common source ---


def test_private_rules_never_leak_when_they_outnumber_common(root: Path):
    for i in range(5):
        _write(root / CLAUDE / f"private{i}.md", f"claude private {i}")
    _write(root / CLAUDE / "shared.md", "shared")
    _write(root / CODEX / "shared.md", "shared")
    _run("adopt", root, "--apply")
    _run("init", root, "--apply")
    _run("sync", root, "--apply")
    assert _manifest(root)["common"]["sources"][0]["dir"] == ".ssoty/common"
    assert _names(root / CODEX) == {"shared.md"}


def test_init_uses_the_home_when_no_rule_is_shared_yet(root: Path):
    _write(root / CLAUDE / "a.md", "a")
    _write(root / CODEX / "b.md", "b")
    _run("adopt", root, "--apply")
    _run("init", root, "--apply")
    manifest = _manifest(root)
    assert "_comment" not in manifest
    assert manifest["common"]["sources"][0]["dir"] == ".ssoty/common"
    _run("sync", root, "--apply")
    assert _names(root / CLAUDE) == {"a.md"}
    assert _names(root / CODEX) == {"b.md"}


def test_init_private_only_dirs_outside_the_home_are_not_guessed_as_common(root: Path):
    for i in range(3):
        src = _write(root / "agent-rules" / "claude" / f"c{i}.md", "c")
        (root / CLAUDE / f"c{i}.md").symlink_to(src)
    src = _write(root / "agent-rules" / "codex" / "x.md", "x")
    (root / CODEX / "x.md").symlink_to(src)
    _run("init", root, "--apply")
    assert "_comment" in _manifest(root)


def test_init_keeps_the_users_own_canonical_over_a_nearly_empty_home(root: Path):
    for name in ("a.md", "b.md"):
        src = _write(root / "agent-rules" / "common" / name, name)
        (root / CLAUDE / name).symlink_to(src)
        (root / CODEX / name).symlink_to(src)
    _write(root / CODEX / "only.md", "codex")
    _run("adopt", root, "--apply")
    _run("init", root, "--apply")
    assert _manifest(root)["common"]["sources"][0]["dir"] == "agent-rules/common"


def test_init_supports_a_home_outside_root_and_user_home(root: Path, tmp_path: Path):
    home = tmp_path / "external"
    _write(root / CLAUDE / "a.md", "a")
    _write(root / CODEX / "b.md", "b")
    _run("--home", home, "adopt", root, "--apply")
    _run("init", root, "--apply")
    assert _manifest(root)["common"]["sources"][0]["dir"] == str(home / "common")


# --- harness-private rules are distributed from <home>/<harness>/ ---


def test_sync_restores_harness_private_links_from_the_home(root: Path):
    _write(root / CLAUDE / "a.md", "a")
    _write(root / CODEX / "b.md", "b")
    _run("adopt", root, "--apply")
    _run("init", root, "--apply")
    (root / CLAUDE / "a.md").unlink()
    _run("sync", root, "--apply")
    assert (root / CLAUDE / "a.md").read_text(encoding="utf-8") == "a"


def test_copy_less_assignment_reaches_the_harness_through_sync(root: Path):
    from ssoty.adopt import apply_adopt_plan, build_adopt_plan
    from ssoty.tui import build_modified_plan

    _write(root / CLAUDE / "anchor.md", "claude")
    _write(root / CODEX / "extra.md", "codex")
    plan = build_adopt_plan(root, resolve_all(root), canonical_dir=str(root / ".ssoty"))
    results, _ = apply_adopt_plan(build_modified_plan(plan, {"extra.md": ["claude-code"]}))
    assert any("ssoty sync" in r.note for r in results if r.rule.name == "extra.md")
    _run("init", root, "--apply")
    _run("sync", root, "--apply")
    link = root / CLAUDE / "extra.md"
    assert os.path.realpath(link) == str(root / ".ssoty" / "claude-code" / "extra.md")


def test_copy_less_assignment_reaches_a_harness_that_only_has_an_entrypoint(root: Path):
    (root / CODEX).rmdir()
    _write(root / ".codex" / "AGENTS.md", "entry")
    _write(root / CLAUDE / "a.md", "a")
    _write(root / ".ssoty" / "codex" / "x.md", "x")
    _run("adopt", root, "--apply")
    _run("init", root, "--apply")
    _run("sync", root, "--apply")
    assert (root / CODEX / "x.md").is_symlink()
    assert (root / ".codex" / "AGENTS.md").read_text(encoding="utf-8") == "entry"


def test_promoting_a_private_rule_to_common_retires_the_private_copy(root: Path):
    from ssoty.adopt import apply_adopt_plan, build_adopt_plan
    from ssoty.tui import build_modified_plan

    _write(root / CLAUDE / "a.md", "a")
    _write(root / CODEX / "x.md", "x")
    _run("adopt", root, "--apply")
    plan = build_adopt_plan(root, resolve_all(root), canonical_dir=str(root / ".ssoty"))
    _, backup = apply_adopt_plan(build_modified_plan(plan, {"x.md": "common"}), stamp="promote")
    assert not (root / ".ssoty" / "codex" / "x.md").exists()
    assert (backup / ".ssoty" / "codex" / "x.md").read_text(encoding="utf-8") == "x"
    _run("init", root, "--apply")
    _run("sync", root, "--apply")
    for target in (CLAUDE, CODEX):
        assert os.path.realpath(root / target / "x.md") == str(root / ".ssoty" / "common" / "x.md")


def test_tui_targets_exclude_harnesses_that_cannot_load_the_rule(root: Path):
    from ssoty.adopt import build_adopt_plan
    from ssoty.tui import assignable_harnesses, build_modified_rules

    _write(root / CLAUDE / "a.md", "a")
    _write(root / CODEX / "b.md", "b")
    _write(root / ".cursor" / "rules" / "c.mdc", "c")
    _write(root / ".github" / "copilot-instructions.md", "copilot")
    plan = build_adopt_plan(root, resolve_all(root))
    rule = next(r for r in plan.rules if r.name == "a.md")
    assert assignable_harnesses(plan, rule) == ("claude-code", "codex")
    rules = {r.name: r for r in build_modified_rules(plan, {"a.md": ["copilot"]})}
    assert rules["a.md"].canonical_rel == "claude-code/a.md"


# --- adopt must not split rules off a canonical source the user already has ---


def test_adopt_leaves_rules_linked_to_an_external_canonical(root: Path, capsys):
    src = _write(root / "dotfiles" / "x.md", "x")
    (root / CLAUDE / "x.md").symlink_to(src)
    _run("adopt", root, "--apply")
    assert os.readlink(root / CLAUDE / "x.md") == str(src)
    assert not (root / ".ssoty").exists()
    assert "already linked" in capsys.readouterr().out


def test_adopt_leaves_rules_reached_through_a_symlinked_rules_dir(root: Path):
    _write(root / "dotfiles" / "rules" / "x.md", "x")
    (root / CLAUDE).rmdir()
    (root / CLAUDE).symlink_to(root / "dotfiles" / "rules")
    _run("adopt", root, "--apply")
    assert not (root / "dotfiles" / "rules" / "x.md").is_symlink()


# --- add writes to the canonical source, under the same --force contract ---


def test_add_harness_writes_the_canonical_source_and_sync_links_it(root: Path, tmp_path: Path):
    _write(root / CLAUDE / "a.md", "a")
    _write(root / CODEX / "b.md", "b")
    _run("adopt", root, "--apply")
    _run("init", root, "--apply")
    new = _write(tmp_path / "new.md", "new")
    _run("add", new, root, "--harness", "codex", "--apply")
    assert (root / ".ssoty" / "codex" / "new.md").is_file()
    _run("sync", root, "--apply")
    assert (root / CODEX / "new.md").is_symlink()
    assert not (root / CLAUDE / "new.md").exists()


def test_add_without_manifest_uses_an_existing_home(root: Path, tmp_path: Path):
    (root / ".ssoty").mkdir()
    _run("add", _write(tmp_path / "new.md", "new"), root, "--common", "--apply")
    assert (root / ".ssoty" / "common" / "new.md").is_file()


def test_add_works_when_the_home_is_outside_root(root: Path, tmp_path: Path):
    home = tmp_path / "external"
    _write(root / CLAUDE / "a.md", "a")
    _run("--home", home, "adopt", root, "--apply")
    _run("init", root, "--apply")
    _run("add", _write(tmp_path / "new.md", "new"), root, "--common", "--apply")
    assert (home / "common" / "new.md").is_file()


def test_add_refuses_a_symlinked_dir_inside_the_home(root: Path, tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / ".ssoty").mkdir()
    (root / ".ssoty" / "common").symlink_to(outside)
    new = _write(tmp_path / "new.md", "new")
    assert main(["add", str(new), str(root), "--common", "--apply"]) == 2
    assert not list(outside.iterdir())


def test_add_rejects_a_rule_the_harness_cannot_load(root: Path, tmp_path: Path, capsys):
    _write(root / ".cursor" / "rules" / "c.mdc", "c")
    new = _write(tmp_path / "new.md", "new")
    assert main(["add", str(new), str(root), "--harness", "cursor", "--apply"]) == 2
    assert "*.mdc" in capsys.readouterr().err


def test_add_over_a_differing_symlink_requires_force(root: Path, tmp_path: Path):
    src = _write(root / "mine" / "k.md", "original")
    (root / CLAUDE / "k.md").symlink_to(src)
    _write(root / "ssoty.json", json.dumps({"harnesses": {"claude-code": {"target": str(CLAUDE)}}}))
    new = _write(tmp_path / "k.md", "different")
    args = ["add", str(new), str(root), "--harness", "claude-code", "--apply"]
    assert main(args) == 2
    assert (root / CLAUDE / "k.md").is_symlink()
    assert main([*args, "--force"]) == 0
    assert src.read_text(encoding="utf-8") == "original"


# --- backups ---


def test_sync_backs_up_a_directory_found_at_a_link_target(root: Path):
    _write(root / "canon" / "z.md", "z")
    _write(root / CLAUDE / "z.md" / "inner.txt", "keep")
    _write(
        root / "ssoty.json",
        json.dumps(
            {
                "common": {"sources": [{"dir": "canon"}]},
                "harnesses": {"claude-code": {"target": str(CLAUDE), "common": True}},
            }
        ),
    )
    _run("sync", root, "--apply")
    assert (root / CLAUDE / "z.md").is_symlink()
    (kept,) = (root / ".ssoty-backup").rglob("inner.txt")
    assert kept.read_text(encoding="utf-8") == "keep"


def test_two_runs_in_the_same_second_keep_separate_backups(root: Path, monkeypatch: pytest.MonkeyPatch):
    import ssoty.fix as fix

    monkeypatch.setattr(fix, "make_backup_dir_name", lambda now=None: "20260101T000000Z")
    first, second = fix.ensure_backup_dir(root), fix.ensure_backup_dir(root)
    assert first != second
    assert first.is_dir() and second.is_dir()


def test_backups_of_same_named_files_outside_root_do_not_collide(root: Path, tmp_path: Path):
    from ssoty.fix import _backup_node

    one = _write(tmp_path / "ext" / "common" / "x.md", "one")
    two = _write(tmp_path / "ext" / "codex" / "x.md", "two")
    backup = tmp_path / "backup"
    kept = [_backup_node(p, root, backup).read_text(encoding="utf-8") for p in (one, two)]
    assert kept == ["one", "two"]


def test_adopt_accepts_a_relative_root_and_canonical_dir(root: Path, monkeypatch: pytest.MonkeyPatch):
    _write(root / CLAUDE / "a.md", "a")
    monkeypatch.chdir(root)
    _run("adopt", ".", "--canonical-dir", "my-rules", "--apply")
    assert os.readlink(root / CLAUDE / "a.md") == str(root / "my-rules" / "claude-code" / "a.md")
