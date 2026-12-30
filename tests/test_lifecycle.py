"""End-to-end lifecycle tests: adopt -> init -> add -> sync must compose without leaking rules.

Every test runs the real CLI entry point against a tmp_path sandbox (HOME is isolated in conftest).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sandbox import CLAUDE, CODEX, manifest, names, run, write

from ssoty.cli import main
from ssoty.resolver import resolve_all

# --- init: which directory is the common source ---


def test_private_rules_never_leak_when_they_outnumber_common(root: Path):
    for i in range(5):
        write(root / CLAUDE / f"private{i}.md", f"claude private {i}")
    write(root / CLAUDE / "shared.md", "shared")
    write(root / CODEX / "shared.md", "shared")
    run("adopt", root, "--apply")
    run("init", root, "--apply")
    run("sync", root, "--apply")
    assert manifest(root)["common"]["sources"][0]["dir"] == ".ssoty/common"
    assert names(root / CODEX) == {"shared.md"}


def test_init_uses_the_home_when_no_rule_is_shared_yet(root: Path):
    write(root / CLAUDE / "a.md", "a")
    write(root / CODEX / "b.md", "b")
    run("adopt", root, "--apply")
    run("init", root, "--apply")
    assert "_comment" not in manifest(root)
    assert manifest(root)["common"]["sources"][0]["dir"] == ".ssoty/common"
    run("sync", root, "--apply")
    assert names(root / CLAUDE) == {"a.md"}
    assert names(root / CODEX) == {"b.md"}


def test_init_private_only_dirs_outside_the_home_are_not_guessed_as_common(root: Path):
    for i in range(3):
        src = write(root / "agent-rules" / "claude" / f"c{i}.md", "c")
        (root / CLAUDE / f"c{i}.md").symlink_to(src)
    src = write(root / "agent-rules" / "codex" / "x.md", "x")
    (root / CODEX / "x.md").symlink_to(src)
    run("init", root, "--apply")
    assert "_comment" in manifest(root)


def test_init_keeps_the_users_own_canonical_over_a_nearly_empty_home(root: Path):
    for name in ("a.md", "b.md"):
        src = write(root / "agent-rules" / "common" / name, name)
        (root / CLAUDE / name).symlink_to(src)
        (root / CODEX / name).symlink_to(src)
    write(root / CODEX / "only.md", "codex")
    run("adopt", root, "--apply")
    run("init", root, "--apply")
    assert manifest(root)["common"]["sources"][0]["dir"] == "agent-rules/common"


def test_init_supports_a_home_outside_root_and_user_home(root: Path, tmp_path: Path):
    home = tmp_path / "external"
    write(root / CLAUDE / "a.md", "a")
    write(root / CODEX / "b.md", "b")
    run("--home", home, "adopt", root, "--apply")
    run("init", root, "--apply")
    assert manifest(root)["common"]["sources"][0]["dir"] == str(home / "common")


# --- harness-private rules are distributed from <home>/<harness>/ ---


def test_sync_restores_harness_private_links_from_the_home(root: Path):
    write(root / CLAUDE / "a.md", "a")
    write(root / CODEX / "b.md", "b")
    run("adopt", root, "--apply")
    run("init", root, "--apply")
    (root / CLAUDE / "a.md").unlink()
    run("sync", root, "--apply")
    assert (root / CLAUDE / "a.md").read_text(encoding="utf-8") == "a"


def test_copy_less_assignment_reaches_the_harness_through_sync(root: Path):
    from ssoty.adopt import apply_adopt_plan, build_adopt_plan
    from ssoty.tui import build_modified_plan

    write(root / CLAUDE / "anchor.md", "claude")
    write(root / CODEX / "extra.md", "codex")
    plan = build_adopt_plan(root, resolve_all(root), canonical_dir=str(root / ".ssoty"))
    results, _ = apply_adopt_plan(build_modified_plan(plan, {"extra.md": ["claude-code"]}))
    assert any("ssoty sync" in r.note for r in results if r.rule.name == "extra.md")
    run("init", root, "--apply")
    run("sync", root, "--apply")
    link = root / CLAUDE / "extra.md"
    assert os.path.realpath(link) == str(root / ".ssoty" / "claude-code" / "extra.md")


def test_copy_less_assignment_reaches_a_harness_that_only_has_an_entrypoint(root: Path):
    (root / CODEX).rmdir()
    write(root / ".codex" / "AGENTS.md", "entry")
    write(root / CLAUDE / "a.md", "a")
    write(root / ".ssoty" / "codex" / "x.md", "x")
    run("adopt", root, "--apply")
    run("init", root, "--apply")
    run("sync", root, "--apply")
    assert (root / CODEX / "x.md").is_symlink()
    assert (root / ".codex" / "AGENTS.md").read_text(encoding="utf-8") == "entry"


def test_promoting_a_private_rule_to_common_replaces_the_private_copy_with_a_link(root: Path):
    from ssoty.adopt import apply_adopt_plan, build_adopt_plan
    from ssoty.tui import build_modified_plan

    write(root / CLAUDE / "a.md", "a")
    write(root / CODEX / "x.md", "x")
    run("adopt", root, "--apply")
    plan = build_adopt_plan(root, resolve_all(root), canonical_dir=str(root / ".ssoty"))
    _, backup = apply_adopt_plan(build_modified_plan(plan, {"x.md": "common"}), stamp="promote")
    assert (root / ".ssoty" / "codex" / "x.md").is_symlink()
    assert (backup / ".ssoty" / "codex" / "x.md").read_text(encoding="utf-8") == "x"
    run("init", root, "--apply")
    run("sync", root, "--apply")
    for target in (CLAUDE, CODEX):
        assert os.path.realpath(root / target / "x.md") == str(root / ".ssoty" / "common" / "x.md")


def test_tui_targets_exclude_harnesses_that_cannot_load_the_rule(root: Path):
    from ssoty.adopt import build_adopt_plan
    from ssoty.tui import assignable_harnesses, build_modified_rules

    write(root / CLAUDE / "a.md", "a")
    write(root / CODEX / "b.md", "b")
    write(root / ".cursor" / "rules" / "c.mdc", "c")
    write(root / ".github" / "copilot-instructions.md", "copilot")
    plan = build_adopt_plan(root, resolve_all(root))
    rule = next(r for r in plan.rules if r.name == "a.md")
    assert assignable_harnesses(plan, rule) == ("claude-code", "codex")
    rules = {r.name: r for r in build_modified_rules(plan, {"a.md": ["copilot"]})}
    assert rules["a.md"].canonical_rel == "claude-code/a.md"


# --- adopt must not split rules off a canonical source the user already has ---


def test_adopt_leaves_rules_linked_to_an_external_canonical(root: Path, capsys):
    src = write(root / "dotfiles" / "x.md", "x")
    (root / CLAUDE / "x.md").symlink_to(src)
    run("adopt", root, "--apply")
    assert os.readlink(root / CLAUDE / "x.md") == str(src)
    assert not (root / ".ssoty").exists()
    assert "already linked" in capsys.readouterr().out


def test_adopt_leaves_rules_reached_through_a_symlinked_rules_dir(root: Path):
    write(root / "dotfiles" / "rules" / "x.md", "x")
    (root / CLAUDE).rmdir()
    (root / CLAUDE).symlink_to(root / "dotfiles" / "rules")
    run("adopt", root, "--apply")
    assert not (root / "dotfiles" / "rules" / "x.md").is_symlink()


# --- add writes to the canonical source, under the same --force contract ---


def test_add_harness_writes_the_canonical_source_and_sync_links_it(root: Path, tmp_path: Path):
    write(root / CLAUDE / "a.md", "a")
    write(root / CODEX / "b.md", "b")
    run("adopt", root, "--apply")
    run("init", root, "--apply")
    new = write(tmp_path / "new.md", "new")
    run("add", new, root, "--harness", "codex", "--apply")
    assert (root / ".ssoty" / "codex" / "new.md").is_file()
    run("sync", root, "--apply")
    assert (root / CODEX / "new.md").is_symlink()
    assert not (root / CLAUDE / "new.md").exists()


def test_add_without_manifest_uses_an_existing_home(root: Path, tmp_path: Path):
    (root / ".ssoty").mkdir()
    run("add", write(tmp_path / "new.md", "new"), root, "--common", "--apply")
    assert (root / ".ssoty" / "common" / "new.md").is_file()


def test_add_works_when_the_home_is_outside_root(root: Path, tmp_path: Path):
    home = tmp_path / "external"
    write(root / CLAUDE / "a.md", "a")
    run("--home", home, "adopt", root, "--apply")
    run("init", root, "--apply")
    run("add", write(tmp_path / "new.md", "new"), root, "--common", "--apply")
    assert (home / "common" / "new.md").is_file()


def test_add_refuses_a_symlinked_dir_inside_the_home(root: Path, tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / ".ssoty").mkdir()
    (root / ".ssoty" / "common").symlink_to(outside)
    new = write(tmp_path / "new.md", "new")
    assert main(["add", str(new), str(root), "--common", "--apply"]) == 2
    assert not list(outside.iterdir())


def test_add_rejects_a_rule_the_harness_cannot_load(root: Path, tmp_path: Path, capsys):
    write(root / ".cursor" / "rules" / "c.mdc", "c")
    new = write(tmp_path / "new.md", "new")
    assert main(["add", str(new), str(root), "--harness", "cursor", "--apply"]) == 2
    assert "*.mdc" in capsys.readouterr().err


def test_add_over_a_differing_symlink_requires_force(root: Path, tmp_path: Path):
    src = write(root / "mine" / "k.md", "original")
    (root / CLAUDE / "k.md").symlink_to(src)
    write(root / "ssoty.json", json.dumps({"harnesses": {"claude-code": {"target": str(CLAUDE)}}}))
    new = write(tmp_path / "k.md", "different")
    args = ["add", str(new), str(root), "--harness", "claude-code", "--apply"]
    assert main(args) == 2
    assert (root / CLAUDE / "k.md").is_symlink()
    assert main([*args, "--force"]) == 0
    assert src.read_text(encoding="utf-8") == "original"


# --- backups ---


def test_sync_backs_up_a_directory_found_at_a_link_target(root: Path):
    write(root / "canon" / "z.md", "z")
    write(root / CLAUDE / "z.md" / "inner.txt", "keep")
    write(
        root / "ssoty.json",
        json.dumps(
            {
                "common": {"sources": [{"dir": "canon"}]},
                "harnesses": {"claude-code": {"target": str(CLAUDE), "common": True}},
            }
        ),
    )
    run("sync", root, "--apply")
    assert (root / CLAUDE / "z.md").is_symlink()
    (kept,) = (root / ".ssoty-backup").rglob("inner.txt")
    assert kept.read_text(encoding="utf-8") == "keep"


def test_two_runs_in_the_same_second_keep_separate_backups(root: Path, monkeypatch: pytest.MonkeyPatch):
    import ssoty.backup as backup

    monkeypatch.setattr(backup, "make_backup_dir_name", lambda now=None: "20260101T000000Z")
    first, second = backup.ensure_backup_dir(root), backup.ensure_backup_dir(root)
    assert first != second
    assert first.is_dir() and second.is_dir()


def test_backups_of_same_named_files_outside_root_do_not_collide(root: Path, tmp_path: Path):
    from ssoty.backup import backup_node

    one = write(tmp_path / "ext" / "common" / "x.md", "one")
    two = write(tmp_path / "ext" / "codex" / "x.md", "two")
    backup = tmp_path / "backup"
    kept = [backup_node(p, root, backup).read_text(encoding="utf-8") for p in (one, two)]
    assert kept == ["one", "two"]


def test_adopt_accepts_a_relative_root_and_canonical_dir(root: Path, monkeypatch: pytest.MonkeyPatch):
    write(root / CLAUDE / "a.md", "a")
    monkeypatch.chdir(root)
    run("adopt", ".", "--canonical-dir", "my-rules", "--apply")
    assert os.readlink(root / CLAUDE / "a.md") == str(root / "my-rules" / "claude-code" / "a.md")
