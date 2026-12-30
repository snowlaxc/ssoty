"""Regressions found by adversarial review: leaks, self-looping links and shared-home breakage."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sandbox import CLAUDE, CODEX, manifest, names, run, write

from ssoty.cli import main


def _chain(base: Path, *adopt_args: object) -> None:
    run("adopt", base, "--apply", *adopt_args)
    run("init", base, "--apply")
    run("sync", base, "--apply")


def _link(link: Path, target: Path) -> None:
    link.symlink_to(target)


# --- leaks ---


def test_a_dir_only_one_harness_links_into_is_not_common(root: Path):
    for name in ("a.md", "priv.md"):
        _link(root / CLAUDE / name, write(root / "dot" / "claude" / name, name))
    write(root / CODEX / "a.md", "a.md")
    _chain(root)
    assert names(root / CODEX) == {"a.md"}


def test_a_flat_dir_mixing_shared_and_private_rules_is_not_common(root: Path):
    for name in ("a.md", "b.md", "c.md"):
        _link(root / CLAUDE / name, write(root / "dot" / name, name))
    _link(root / CODEX / "a.md", root / "dot" / "a.md")
    _chain(root)
    assert names(root / CODEX) == {"a.md"}


def test_an_inferred_common_dir_is_not_fed_to_a_harness_that_does_not_use_it(root: Path):
    src = write(root / "dot" / "a.md", "a")
    _link(root / CLAUDE / "a.md", src)
    _link(root / CODEX / "a.md", src)
    write(root / ".continue" / "rules" / "own.md", "own")
    run("init", root, "--apply")
    run("sync", root, "--apply")
    assert manifest(root)["common"]["sources"][0]["dir"] == "dot"
    assert names(root / ".continue" / "rules") == {"own.md"}


def test_one_off_canonical_dir_does_not_leak_private_rules(root: Path):
    write(root / CLAUDE / "priv.md", "p")
    write(root / CLAUDE / "x.md", "one")
    write(root / CODEX / "x.md", "two")
    _chain(root, "--canonical-dir", "agent-rules")
    assert names(root / CODEX) == {"x.md"}


def test_add_harness_avoids_a_source_shared_with_another_harness(root: Path, tmp_path: Path):
    (root / "shared").mkdir()
    shared = [{"dir": "shared"}]
    harnesses = {
        "claude-code": {"target": str(CLAUDE), "sources": shared},
        "codex": {"target": str(CODEX), "sources": shared},
    }
    write(root / CLAUDE / "a.md", "a")
    write(root / "ssoty.json", json.dumps({"harnesses": harnesses}))
    run("add", write(tmp_path / "priv.md", "p"), root, "--harness", "claude-code", "--apply")
    run("sync", root, "--apply")
    assert (root / CLAUDE / "priv.md").is_file()
    assert not (root / CODEX / "priv.md").exists()


def test_no_private_source_when_two_harnesses_share_one_rule_dir(root: Path, tmp_path: Path, capsys):
    write(root / "dot" / "a.md", "a")
    for target in (CLAUDE, CODEX):
        (root / target).rmdir()
        _link(root / target, root / "dot")
    new = write(tmp_path / "p.md", "p")
    assert main(["add", str(new), str(root), "--harness", "claude-code", "--apply"]) == 2
    assert "another harness" in capsys.readouterr().err
    write(root / ".ssoty" / "claude-code" / "p.md", "p")
    run("init", root, "--apply")
    run("sync", root, "--apply")
    assert names(root / "dot") == {"a.md"}


# --- a rule must never be replaced by a link to itself ---


def test_codex_link_into_claude_rules_survives_the_chain(root: Path):
    write(root / CLAUDE / "a.md", "a")
    _link(root / CODEX / "a.md", root / CLAUDE / "a.md")
    _chain(root)
    assert (root / CLAUDE / "a.md").read_text(encoding="utf-8") == "a"


def test_sync_never_links_a_file_to_itself(root: Path):
    write(root / CLAUDE / "a.md", "a")
    spec = {"claude-code": {"target": str(CLAUDE), "sources": [{"dir": str(CLAUDE)}]}}
    write(root / "ssoty.json", json.dumps({"harnesses": spec}))
    run("sync", root, "--apply")
    assert (root / CLAUDE / "a.md").read_text(encoding="utf-8") == "a"


@pytest.mark.parametrize("source", ["src/common", ".ssoty/claude-code", ".ssoty/common"])
def test_symlinked_rules_dir_survives_the_chain(root: Path, source: str):
    src = write(root / source / "a.md", "a")
    (root / CLAUDE).rmdir()
    _link(root / CLAUDE, src.parent)
    if source == "src/common":
        _link(root / CODEX / "a.md", src)
    _chain(root)
    assert not src.is_symlink()
    assert src.read_text(encoding="utf-8") == "a"


# --- the home can serve several roots and several runs ---


def test_promoting_in_one_root_keeps_another_roots_link_alive(root: Path, tmp_path: Path):
    other = tmp_path / "other"
    write(root / CLAUDE / "x.md", "x")
    run("adopt", root, "--apply")
    (other / CLAUDE).mkdir(parents=True)
    _link(other / CLAUDE / "x.md", root / ".ssoty" / "claude-code" / "x.md")
    write(other / CODEX / "x.md", "x")
    run("adopt", other, "--apply")
    assert (root / CLAUDE / "x.md").read_text(encoding="utf-8") == "x"


def test_readopting_does_not_demote_a_common_rule(root: Path, tmp_path: Path):
    write(root / CLAUDE / "a.md", "a")
    run("adopt", root, "--apply")
    run("add", write(tmp_path / "new.md", "n"), root, "--common", "--apply")
    run("init", root, "--apply")
    run("sync", root, "--apply")
    run("adopt", root, "--apply")
    assert not (root / ".ssoty" / "claude-code" / "new.md").exists()


def test_adopt_survives_a_private_copy_that_links_to_common(root: Path):
    write(root / ".ssoty" / "common" / "x.md", "x")
    (root / ".ssoty" / "claude-code").mkdir()
    _link(root / ".ssoty" / "claude-code" / "x.md", Path("../common/x.md"))
    _link(root / CLAUDE / "x.md", root / ".ssoty" / "claude-code" / "x.md")
    run("adopt", root, "--apply")
    assert (root / CLAUDE / "x.md").read_text(encoding="utf-8") == "x"


def test_init_apply_twice_is_a_noop(root: Path):
    write(root / CLAUDE / "a.md", "a")
    run("init", root, "--apply")
    run("init", root, "--apply")


# --- paths and bytes ---


def test_relative_root_accepts_absolute_manifest_paths(root: Path, tmp_path: Path, monkeypatch):
    write(root / CLAUDE / "a.md", "a")
    write(root / "canon" / "c.md", "c")
    spec = {
        "common": {"sources": [{"dir": str(root / "canon")}]},
        "harnesses": {"claude-code": {"target": "~/.claude/rules", "common": True}},
    }
    write(root / "ssoty.json", json.dumps(spec))
    monkeypatch.chdir(root)
    run("add", write(tmp_path / "q.md", "q"), ".", "--common", "--apply")
    run("sync", ".", "--manifest", "ssoty.json", "--apply")
    assert names(root / CLAUDE) == {"a.md", "c.md", "q.md"}


def test_add_accepts_a_home_reached_through_a_symlink(root: Path, tmp_path: Path):
    real = tmp_path / "real-home"
    real.mkdir()
    _link(tmp_path / "home-link", real)
    write(root / CLAUDE / "a.md", "a")
    write(root / "ssoty.json", json.dumps({"common": {"sources": [{"dir": str(real / "common")}]}}))
    new = write(tmp_path / "n.md", "n")
    run("--home", tmp_path / "home-link", "add", new, root, "--common", "--apply")
    assert (real / "common" / "n.md").is_file()


def test_non_utf8_rules_are_copied_and_compared_as_bytes(root: Path, tmp_path: Path):
    (root / CLAUDE / "x.md").write_bytes(b"caf\xe9")
    (root / CODEX / "x.md").write_bytes(b"caf\xe8")
    run("adopt", root, "--apply")
    assert not (root / ".ssoty" / "common" / "x.md").exists()
    new = tmp_path / "n.md"
    new.write_bytes(b"caf\xe9")
    run("add", new, root, "--common", "--apply")
    (written,) = root.rglob("common/n.md")
    assert written.read_bytes() == b"caf\xe9"


def test_add_onto_a_directory_is_refused(root: Path, tmp_path: Path):
    write(root / CLAUDE / "a.md", "a")
    (root / ".ssoty" / "common" / "n.md").mkdir(parents=True)
    new = write(tmp_path / "n.md", "n")
    assert main(["add", str(new), str(root), "--common", "--apply", "--force"]) == 2


def test_add_harness_without_a_manifest_follows_through_to_the_harness(root: Path, tmp_path: Path):
    write(root / CLAUDE / "a.md", "a")
    run("add", write(tmp_path / "n.md", "n"), root, "--harness", "claude-code", "--apply")
    run("init", root, "--apply")
    run("sync", root, "--apply")
    assert os.path.realpath(root / CLAUDE / "n.md") == str(root / ".ssoty" / "claude-code" / "n.md")


# --- writes must not follow planted symlinks ---


def test_adopt_staging_file_does_not_follow_a_planted_symlink(root: Path, tmp_path: Path):
    victim = write(tmp_path / "victim", "keep")
    write(root / CLAUDE / "a.md", "a")
    (root / ".ssoty" / "claude-code").mkdir(parents=True)
    (root / ".ssoty" / "claude-code" / ".a.md.ssoty-tmp").symlink_to(victim)
    run("adopt", root, "--apply")
    assert victim.read_text(encoding="utf-8") == "keep"


def test_adopt_refuses_a_home_subdir_that_links_outside(root: Path, tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    write(root / CLAUDE / "a.md", "a")
    (root / ".ssoty").mkdir()
    (root / ".ssoty" / "claude-code").symlink_to(outside)
    assert main(["adopt", str(root), "--apply"]) == 2
    assert not list(outside.iterdir())
    assert not (root / CLAUDE / "a.md").is_symlink()


# --- second review: narrower leaks ---


def test_the_placeholder_does_not_feed_a_dir_that_init_declined_to_infer(root: Path):
    _link(root / CLAUDE / "priv.md", write(root / "agent-rules" / "common" / "priv.md", "p"))
    write(root / CODEX / "y.md", "y")
    _chain(root)
    assert names(root / CODEX) == {"y.md"}


def test_a_shared_dir_holding_a_rule_only_one_harness_has_is_not_common(root: Path):
    src = write(root / "dot" / "a.md", "a")
    write(root / "dot" / "b.md", "dot b")
    for target in (CLAUDE, CODEX):
        _link(root / target / "a.md", src)
    write(root / CLAUDE / "b.md", "claude b")
    _chain(root)
    assert names(root / CODEX) == {"a.md"}


def test_a_shared_dir_with_a_new_unused_rule_is_still_common(root: Path):
    src = write(root / "dot" / "a.md", "a")
    write(root / "dot" / "new.md", "new")
    for target in (CLAUDE, CODEX):
        _link(root / target / "a.md", src)
    _chain(root)
    assert names(root / CODEX) == {"a.md", "new.md"}


def test_a_shared_dir_with_rules_for_different_file_types_is_common(root: Path):
    for name, targets in {"a.md": (CLAUDE, CODEX), "m.mdc": (Path(".cursor/rules"),)}.items():
        src = write(root / "dot" / name, name)
        for target in targets:
            (root / target).mkdir(parents=True, exist_ok=True)
            _link(root / target / name, src)
    run("init", root, "--apply")
    assert manifest(root)["common"]["sources"][0]["dir"] == "dot"


@pytest.mark.parametrize("source", [".ssoty/common", "src/common"])
@pytest.mark.parametrize("init_first", [True, False])
def test_add_harness_refuses_when_its_rule_dir_is_read_by_another(
    root: Path, tmp_path: Path, source: str, init_first: bool
):
    src = write(root / source / "a.md", "a")
    (root / CLAUDE).rmdir()
    _link(root / CLAUDE, src.parent)
    _link(root / CODEX / "a.md", src)
    if init_first:
        run("init", root, "--apply")
    new = write(tmp_path / "p.md", "p")
    assert main(["add", str(new), str(root), "--harness", "claude-code", "--apply"]) == 2
    assert names(src.parent) == {"a.md"}


def test_add_harness_refuses_a_rule_dir_that_is_another_harness_source(root: Path, tmp_path: Path):
    write(root / CLAUDE / "a.md", "a")
    harnesses = {
        "claude-code": {"target": str(CLAUDE)},
        "codex": {"target": str(CODEX), "sources": [{"dir": str(CLAUDE)}]},
    }
    write(root / "ssoty.json", json.dumps({"harnesses": harnesses}))
    new = write(tmp_path / "p.md", "p")
    assert main(["add", str(new), str(root), "--harness", "claude-code", "--apply"]) == 2


def test_add_harness_writes_into_a_private_symlinked_rule_dir(root: Path, tmp_path: Path):
    write(root / "dotfiles" / "claude" / "a.md", "a")
    (root / CLAUDE).rmdir()
    _link(root / CLAUDE, root / "dotfiles" / "claude")
    write(root / CODEX / "y.md", "y")
    run("add", write(tmp_path / "p.md", "p"), root, "--harness", "claude-code", "--apply")
    assert (root / "dotfiles" / "claude" / "p.md").is_file()


def test_init_never_replaces_a_real_entrypoint(root: Path):
    _link(root / CLAUDE / "a.md", write(root / "dot" / "a.md", "a"))
    write(root / "dot" / "AGENTS.md", "other")
    agents = write(root / ".codex" / "AGENTS.md", "mine")
    _chain(root)
    assert not agents.is_symlink()


def test_common_rule_added_to_an_unused_home_is_distributed(root: Path, tmp_path: Path):
    write(root / CLAUDE / "z.md", "z")
    write(root / CODEX / "y.md", "y")
    (root / ".ssoty").mkdir()
    run("add", write(tmp_path / "p.md", "p"), root, "--common", "--apply")
    run("init", root, "--apply")
    run("sync", root, "--apply")
    assert names(root / CLAUDE) == {"z.md", "p.md"}
    assert names(root / CODEX) == {"y.md", "p.md"}


def test_a_real_rule_dir_that_another_harness_links_to_gets_no_private_rules(root: Path, tmp_path: Path):
    write(root / CLAUDE / "a.md", "a")
    (root / CODEX).rmdir()
    _link(root / CODEX, root / CLAUDE)
    write(root / ".ssoty" / "claude-code" / "p.md", "p")
    run("init", root, "--apply")
    run("sync", root, "--apply")
    assert names(root / CODEX) == {"a.md"}
    sources = {"claude-code": {"target": str(CLAUDE), "sources": [{"dir": ".ssoty/claude-code"}]}}
    write(root / "ssoty.json", json.dumps({"harnesses": sources}))
    new = write(tmp_path / "q.md", "q")
    assert main(["add", str(new), str(root), "--harness", "claude-code", "--apply"]) == 2


def test_sync_never_distributes_entrypoints_as_rules(root: Path):
    src = write(root / "dot" / "a.md", "a")
    write(root / "dot" / "CLAUDE.md", "claude entry")
    _link(root / ".claude" / "CLAUDE.md", root / "dot" / "CLAUDE.md")
    for target in (CLAUDE, CODEX):
        _link(root / target / "a.md", src)
    _chain(root)
    assert names(root / CLAUDE) == names(root / CODEX) == {"a.md"}
    assert (root / ".claude" / "CLAUDE.md").read_text(encoding="utf-8") == "claude entry"


def test_add_harness_refuses_a_home_dir_another_harness_reads(root: Path, tmp_path: Path):
    write(root / CLAUDE / "a.md", "a")
    codex = {"target": str(CODEX), "sources": [{"dir": ".ssoty/claude-code"}]}
    write(root / "ssoty.json", json.dumps({"harnesses": {"codex": codex}}))
    new = write(tmp_path / "p.md", "p")
    assert main(["add", str(new), str(root), "--harness", "claude-code", "--apply"]) == 2


def test_add_harness_accepts_a_rule_dir_linked_to_an_external_home(root: Path, tmp_path: Path):
    home = tmp_path / "external"
    write(home / "claude-code" / "a.md", "a")
    (root / CLAUDE).rmdir()
    _link(root / CLAUDE, home / "claude-code")
    run("--home", home, "add", write(tmp_path / "p.md", "p"), root, "--harness", "claude-code", "--apply")
    assert (root / CLAUDE / "p.md").is_file()
