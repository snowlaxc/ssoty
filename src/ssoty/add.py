"""Place ONE new rule into the canonical SSOT (``ssoty add``).

``--common`` targets every harness, ``--harness NAME`` exactly one; ``ssoty sync`` then links it.
Preview by default. ``--apply`` backs up what it replaces, ``--force`` is needed to replace
differing content, and a dir another harness reads is refused for a private rule.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ssoty.backup import BackupManager
from ssoty.config import default_home
from ssoty.init import PLACEHOLDER_DIR, is_linked_dir
from ssoty.models import ENTRYPOINTS, HarnessSurface, normalize_content, read_for_compare
from ssoty.resolver import DEFAULT_SPECS, accepts_rule, rule_dir_source
from ssoty.sync import (
    ManifestError,
    expand_path,
    load_manifest,
    manifest_path,
    require_realpath_under_root,
    require_under_root,
)

# Placement choices.
PLACE_COMMON = "common"
PLACE_HARNESS = "harness"


class AddError(Exception):
    """A bad rule path or unknown harness — mapped to CLI exit code 2."""


@dataclass(frozen=True)
class AddPlan:
    """One planned single-rule placement (no mutation)."""

    root: Path
    rule_name: str
    source_path: Path  # the rule file to copy
    dest: Path  # absolute destination, validated under root
    dest_rel: str  # dest rendered relative to root (for display)
    placement: str  # PLACE_COMMON | PLACE_HARNESS
    harness: str | None  # set when placement == PLACE_HARNESS
    next_step: str  # the exact follow-up command to print


@dataclass(frozen=True)
class AddResult:
    """Outcome of applying an :class:`AddPlan`."""

    plan: AddPlan
    done: bool
    note: str


def _known_harnesses() -> set[str]:
    return {spec.harness for spec in DEFAULT_SPECS}


def _optional_manifest(root: Path, explicit: str | None) -> tuple[dict, Path]:
    """The manifest and the dir its paths are relative to; ``{}`` if missing or invalid, so
    ``add`` works before ``init``."""
    mpath = Path(os.path.abspath(manifest_path(root, explicit)))
    try:
        return load_manifest(mpath), mpath.parent
    except ManifestError:
        return {}, root


def _source_dirs(entry: object, base: Path) -> list[Path]:
    """Absolute paths of the ``{"dir": ...}`` sources of a manifest entry."""
    sources = entry.get("sources") if isinstance(entry, dict) else None
    if not isinstance(sources, list):
        return []
    return [expand_path(base, str(s["dir"])) for s in sources if isinstance(s, dict) and s.get("dir")]


def _default_canonical(root: Path, home: Path | None) -> Path:
    """Canonical root for ``common`` when no manifest names one: a home that exists or that the
    user chose, else the placeholder ``init`` proposes."""
    if home is not None and (home.is_dir() or home != default_home()):
        return home
    return root / Path(PLACEHOLDER_DIR).parent


def _common_dir(root: Path, manifest_explicit: str | None, home: Path | None) -> Path:
    manifest, base = _optional_manifest(root, manifest_explicit)
    dirs = _source_dirs(manifest.get("common"), base)
    return dirs[0] if dirs else _default_canonical(root, home) / "common"


def _dirs_read_by_others(
    root: Path, harness: str, surfaces: dict[str, HarnessSurface], manifest_explicit: str | None, home: Path | None
) -> set[str]:
    """Real paths of every dir a harness other than ``harness`` gets rules from.

    A rule private to ``harness`` must not be written to any of them.
    """
    manifest, base = _optional_manifest(root, manifest_explicit)
    harnesses = manifest.get("harnesses")
    entries = [e for h, e in harnesses.items() if h != harness] if isinstance(harnesses, dict) else []
    dirs = {_common_dir(root, manifest_explicit, home)}
    dirs.update(d for e in [manifest.get("common"), *entries] for d in _source_dirs(e, base))
    for name, surface in surfaces.items():
        if name != harness:
            source = rule_dir_source(name)
            if source is not None:
                dirs.add(root / source.rel)
            dirs.update(Path(os.path.realpath(d.path)).parent for d in surface.docs if d.name not in ENTRYPOINTS)
    return {os.path.realpath(d) for d in dirs}


def _harness_dir(
    root: Path,
    harness: str,
    surfaces: dict[str, HarnessSurface],
    manifest_explicit: str | None,
    home: Path | None,
) -> tuple[Path, str]:
    """Where a rule private to ``harness`` belongs, and the follow-up step to print.

    Preference: a manifest source no other harness reads, then the harness's target rule dir
    (a manifest with no private source, or a rule dir that is itself a symlink), then
    ``<home>/<harness>``, which ``init`` picks up. Raises :class:`AddError` if another harness
    reads the chosen dir.
    """
    manifest, base = _optional_manifest(root, manifest_explicit)
    harnesses = manifest.get("harnesses")
    entry = harnesses.get(harness) if isinstance(harnesses, dict) else None
    shared = _dirs_read_by_others(root, harness, surfaces, manifest_explicit, home)
    source = rule_dir_source(harness)
    # Checked first: wherever the rule is written, sync links it into this dir.
    if source is not None and os.path.realpath(root / source.rel) in shared:
        raise AddError(f"another harness also reads {harness}'s rule dir; use --common instead")
    own = [d for d in _source_dirs(entry, base) if os.path.realpath(d) not in shared]
    if own:
        return own[0], f"next: ssoty sync   (preview) then --apply  — links the new rule into {harness}"

    canonical = (home if home is not None else _default_canonical(root, home)) / harness
    target = entry.get("target") if isinstance(entry, dict) else None
    if source is not None:
        rule_dir = expand_path(root, source.rel)
        if os.path.realpath(rule_dir) == os.path.realpath(canonical):
            return canonical, f"the rule now lives directly in {harness}'s rule dir; no sync needed"
        if is_linked_dir(root, source.rel) or (isinstance(target, str) and expand_path(base, target) == rule_dir):
            return rule_dir, f"the rule now lives directly in {harness}'s rule dir; no sync needed"
    if os.path.realpath(canonical) in shared:
        raise AddError(f"another harness also reads {canonical}; use --common instead")
    if manifest:
        step = f"next: add this dir as a source of {harness} in the manifest, then ssoty sync --apply"
    else:
        step = f"next: ssoty init --apply, then ssoty sync --apply  — links the new rule into {harness}"
    return canonical, step


def _display(path: Path, root: Path) -> str:
    return str(path.relative_to(root)) if path.is_relative_to(root) else str(path)


def add_choices(
    root: Path, surfaces: dict[str, HarnessSurface], manifest_explicit: str | None, home: Path | None = None
) -> str:
    """Render the candidate placements when no --common/--harness was given (preview, no guess)."""
    common_dir = _display(_common_dir(root, manifest_explicit, home), root)
    lines = [
        "ssoty add — choose a placement (no --common/--harness given; not guessing):",
        "",
        f"  --common              -> {common_dir}/  (syncs to ALL harnesses)",
    ]
    for harness in sorted(surfaces):
        if rule_dir_source(harness) is None:
            continue  # reads fixed files only; there is no dir to place a rule in
        try:
            target = _display(_harness_dir(root, harness, surfaces, manifest_explicit, home)[0], root) + "/"
        except AddError as exc:
            target = f"unavailable: {exc}"
        lines.append(f"  --harness {harness:<14}-> {target}")
    lines.append("")
    lines.append("re-run with one of the above, then: ssoty sync")
    return "\n".join(lines)


def build_add_plan(
    root: Path,
    rule: str,
    placement: str,
    harness: str | None,
    surfaces: dict[str, HarnessSurface],
    manifest_explicit: str | None = None,
    home: Path | None = None,
) -> AddPlan:
    """Build a single-rule placement plan. Raises :class:`AddError` on a bad rule/harness.

    ``rule`` is primarily a PATH to an existing file (its content is read and copied). The
    destination basename keeps the rule's filename. Destinations must stay under ``root`` or
    under the trusted ssoty ``home``, which may live outside it.
    """
    rule_path = Path(os.path.expanduser(rule))
    if not rule_path.is_file():
        raise AddError(f"rule file not found: {rule} (pass a path to an existing rule file)")
    name = rule_path.name
    root_abs = Path(os.path.normpath(str(root)))

    if placement == PLACE_COMMON:
        dest_dir = _common_dir(root_abs, manifest_explicit, home)
        next_step = "next: ssoty sync   (preview) then --apply  — links the new common rule into every harness"
        resolved_harness = None
    elif placement == PLACE_HARNESS:
        if harness is None:
            raise AddError("internal: --harness placement requires a harness name")
        _require_can_load(harness, name, surfaces)
        dest_dir, next_step = _harness_dir(root_abs, harness, surfaces, manifest_explicit, home)
        resolved_harness = harness
    else:  # pragma: no cover - argparse constrains this
        raise AddError(f"invalid placement: {placement}")

    dest = Path(os.path.normpath(str(dest_dir / name)))
    # The manifest may name the home by its real path when the home is reached through a symlink.
    homes = [] if home is None else [home, Path(os.path.realpath(home))]
    allowed = next((h for h in homes if dest.is_relative_to(h)), root_abs)
    require_under_root(dest, allowed, "add")
    if allowed.exists():  # a home not created yet has no symlink inside it to escape through
        require_realpath_under_root(dest, allowed, "add")
    if dest.is_dir():
        raise AddError(f"destination is a directory: {_display(dest, root_abs)}")

    return AddPlan(
        root=root_abs,
        rule_name=name,
        source_path=rule_path,
        dest=dest,
        dest_rel=_display(dest, root_abs),
        placement=placement,
        harness=resolved_harness,
        next_step=next_step,
    )


def _require_can_load(harness: str, name: str, surfaces: dict[str, HarnessSurface]) -> None:
    """Reject a harness that is unknown, absent, or would never load a file called ``name``."""
    known = ", ".join(sorted(_known_harnesses()))
    if harness not in _known_harnesses():
        raise AddError(f"unknown harness: {harness} (known: {known})")
    if harness not in surfaces:
        present = ", ".join(sorted(surfaces)) or "none"
        raise AddError(f"harness not present: {harness} (present: {present}; known: {known})")
    source = rule_dir_source(harness)
    if source is None:
        raise AddError(f"{harness} has no rule directory; edit its instruction file directly")
    if not accepts_rule(harness, name):
        raise AddError(f"{harness} only loads {source.pattern} files from {source.rel}, so it would ignore '{name}'")


def add_needs_force(plan: AddPlan) -> bool:
    """True if the destination already exists with DIFFERING content (needs --force)."""
    return plan.dest.exists() and not _add_is_noop(plan)


def _add_is_noop(plan: AddPlan) -> bool:
    return plan.dest.exists() and normalize_content(read_for_compare(plan.dest)) == normalize_content(
        read_for_compare(plan.source_path)
    )


def apply_add_plan(plan: AddPlan, stamp: str | None = None) -> tuple[AddResult, Path | None]:
    """Write the one rule into its canonical destination, backing up first on overwrite.

    Idempotent: if the destination already holds byte-identical normalized content, skip.
    """
    backups = BackupManager(plan.root, stamp)
    dest = plan.dest
    if _add_is_noop(plan):
        return AddResult(plan, False, f"unchanged (identical content): {plan.dest_rel}"), None
    data = plan.source_path.read_bytes()  # before unlinking: the source may resolve through dest
    if dest.exists() or dest.is_symlink():
        backups.backup(dest)
        dest.unlink()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return AddResult(plan, True, f"wrote: {plan.dest_rel}"), backups.dir


def render_add_preview(plan: AddPlan) -> str:
    """Preview the single placement: dest + whether it overwrites + the next step."""
    overwrites = add_needs_force(plan)
    where = "common (all harnesses)" if plan.placement == PLACE_COMMON else f"harness '{plan.harness}'"
    lines = [
        f"ssoty add (PREVIEW) — place '{plan.rule_name}' into {where}.",
        "",
        f"  dest: {plan.dest_rel}" + ("  [OVERWRITES existing — needs --force]" if overwrites else ""),
        "",
        "pass --apply to write" + (" (and --force to overwrite)" if overwrites else ""),
        plan.next_step,
    ]
    return "\n".join(lines)


def render_add_apply(backup_dir: Path | None, result: AddResult) -> str:
    """Apply text: backup location first (if any), then the result line + next step."""
    lines: list[str] = []
    if backup_dir is not None:
        lines.append(f"backup written to: {backup_dir}")
        lines.append("")
    lines.append("ssoty add (APPLIED).")
    lines.append("")
    lines.append(f"  {result.note}")
    lines.append(result.plan.next_step)
    return "\n".join(lines)
