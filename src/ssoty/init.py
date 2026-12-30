"""Scaffold a starter ``ssoty.json`` from the harnesses actually present (``ssoty init``).

``ssoty init`` is the *zero-to-manifest* on-ramp to the manager command ``ssoty sync``.
It reuses the auditor's :func:`ssoty.resolver.resolve_all` for detection — **no new
filesystem walking** — so the harnesses it scaffolds are exactly the ones that resolved
real rule docs at this root (identical real/fixture semantics).

For each present harness it maps the harness's :class:`~ssoty.resolver.Source` tuples into
manifest ``harnesses[<name>]`` entries:

  * a DIRECTORY source (``.claude/rules``, ``.cursor/rules``, …) -> a directory target,
    fed by the inferred ``common`` source (``"common": true``) when its docs symlink into
    the canonical dir, otherwise an explicit ``sources`` entry carrying the source pattern;
  * a single-FILE source (``CLAUDE.md``, ``AGENTS.md``, …) -> a single-file target with
    exactly one ``{"file": ...}`` source (``build_plan`` rejects >1 source for a file target).

The canonical common source is INFERRED read-only from the symlink targets ``resolve_all``
already recorded on each :class:`~ssoty.models.RuleDoc` (``is_symlink`` / ``os.readlink`` in
the resolver) — no extra stat/readlink. When nothing is inferable a safe PLACEHOLDER manifest
is emitted with a ``_comment`` guiding the user to fill it in (unknown keys are ignored by
``load_manifest``/``build_plan``, so the manifest stays valid).

Pure functions, stdlib-only (``json``/``os``/``pathlib``/``collections``), deterministic,
no network/LLM. The CLI stays thin: this module exposes a plan builder + a renderer, and
``init`` *never* writes a rule file — only ``root/ssoty.json``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ssoty.models import ENTRYPOINTS, HarnessSurface
from ssoty.resolver import DEFAULT_SPECS, HarnessSpec, Source, accepts_rule, rule_dir_source

# Placeholder canonical source used when no symlink lets us infer the real one. Kept in
# sync with examples/ssoty.json so the scaffold reads familiarly. build_plan ignores the
# adjacent "_comment" key (it reads only version/method/common/harnesses).
PLACEHOLDER_DIR = "agent-rules/common"
PLACEHOLDER_PATTERN = "*.md"
PLACEHOLDER_COMMENT = (
    "PLACEHOLDER common source - create this dir, put your shared rules in it, " "then run: ssoty sync --apply."
)


def _spec_by_harness() -> dict[str, HarnessSpec]:
    return {spec.harness: spec for spec in DEFAULT_SPECS}


def _is_dir_source(root: Path, source: Source) -> bool:
    """True if ``source`` resolves as a directory glob (vs a bare single file) at ``root``.

    Mirrors :func:`ssoty.resolver._collect`: ``is_dir()`` follows symlinks-to-dirs, so a
    symlinked rules directory still counts as a directory source.
    """
    return (root / source.rel).is_dir()


def _classify_docs(root: Path, spec: HarnessSpec, surface: HarnessSurface) -> tuple[Source | None, list[Source]]:
    """Split a harness's resolved docs into the (single dir source, file sources) actually present.

    ``resolve_all`` already deduped docs by full path, so a harness's docs map back onto at
    most one directory Source (the dir form) plus zero or more single-file Sources. We
    inspect which Sources actually produced the resolved doc paths — NOT the static spec —
    so legacy/no-op spec variants (e.g. the ``.clinerules`` single-file source when the dir
    form resolved) are skipped.

    Returns ``(dir_source_or_None, [file_sources])`` taking the FIRST dir source whose
    directory holds resolved docs and every file source whose exact path resolved.
    """
    resolved_paths = {str(doc.path) for doc in surface.docs}
    dir_source: Source | None = None
    file_sources: list[Source] = []
    seen_rel: set[str] = set()
    for source in spec.sources:
        if source.rel in seen_rel:
            continue
        target = root / source.rel
        if _is_dir_source(root, source):
            # Did this directory actually contribute any resolved doc? (it always does for a
            # present harness, but guard against a dir with no matching pattern files).
            if dir_source is None and any(p.startswith(str(target) + os.sep) for p in resolved_paths):
                dir_source = source
                seen_rel.add(source.rel)
        elif str(target) in resolved_paths:
            file_sources.append(source)
            seen_rel.add(source.rel)
    return dir_source, file_sources


def _under(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip(os.sep) + os.sep)


def _loads_rules(surface: HarnessSurface) -> bool:
    return any(doc.name not in ENTRYPOINTS for doc in surface.docs)


def _has_files(directory: Path) -> bool:
    return directory.is_dir() and any(p.is_file() for p in directory.iterdir())


def _shared_dir(links: dict[str, dict[str, set[str]]], surfaces: dict[str, HarnessSurface]) -> str | None:
    """The one linked dir that is clearly shared, or None.

    ``links`` maps a linked dir to ``{harness: names linked from it}``. A dir only one harness
    links into may hold that harness's private rules, so it counts only when no other harness
    loads rules at all. A shared dir is also rejected when it holds a rule that some harness has
    and one of its users lacks: distributing it would leak that rule. A rule nobody has yet is new.
    """
    alone = sum(_loads_rules(s) for s in surfaces.values()) == 1
    scores = {d: (len(by), sum(map(len, by.values()))) for d, by in links.items() if alone or len(by) >= 2}
    if not scores:
        return None
    top = max(scores.values())
    best = [d for d, score in scores.items() if score == top]
    if len(best) != 1:
        return None
    held = {p.name for p in Path(best[0]).iterdir()} - ENTRYPOINTS
    in_use = held & set().union(*(s.names for s in surfaces.values()))
    leaks = any(accepts_rule(h, n) and n not in surfaces[h].names for h in links[best[0]] for n in in_use)
    return None if leaks else best[0]


def infer_common_source(
    root: Path, surfaces: dict[str, HarnessSurface], home: Path | None = None
) -> tuple[str | None, set[str]]:
    """Infer the canonical common-source dir from already-resolved symlink targets (read-only).

    Returns ``(manifest_dir_string_or_None, harnesses_fed_by_it)``; None means "not clear, emit
    the PLACEHOLDER manifest". Only live symlinked rule docs count: broken links cannot anchor a
    source, and entrypoints (``CLAUDE.md`` ...) are per-harness by design.

    The ssoty ``home`` keeps shared rules in ``common/`` only, so any evidence pointing into it
    (or, failing a clear answer, most of the evidence) means ``home/common``. Any other dir must
    pass :func:`_shared_dir`, lie below the root or ``$HOME``, and not be a harness's rule dir.
    """
    links: dict[str, dict[str, set[str]]] = {}
    for harness, surface in surfaces.items():
        for doc in surface.docs:
            if doc.is_symlink and not doc.broken and doc.name not in ENTRYPOINTS:
                parent = os.path.dirname(os.path.realpath(doc.path))
                links.setdefault(parent, {}).setdefault(harness, set()).add(doc.name)

    chosen = _shared_dir(links, surfaces)
    if home is not None:
        home_real = os.path.realpath(home)
        votes = [_under(d, home_real) for d, by in links.items() for names in by.values() for _ in names]
        home_common = os.path.join(home_real, "common")
        if chosen:
            in_home = _under(chosen, home_real)
        else:
            in_home = sum(votes) * 2 > len(votes) if votes else _has_files(Path(home_common))
        if in_home:
            return _to_manifest_path(root, home_common), set(surfaces)
    if chosen is None:
        return None, set()

    floors = (os.path.realpath(os.path.expanduser("~")), os.path.realpath(root))
    if chosen in floors or not any(_under(chosen, floor) for floor in floors):
        return None, set()
    if any(chosen == os.path.realpath(root / s.rel) for h in surfaces if (s := rule_dir_source(h))):
        return None, set()
    return _to_manifest_path(root, chosen), set(links[chosen])


def _to_manifest_path(root: Path, abs_dir: str) -> str:
    """Render an absolute dir as a manifest string that ``sync._expand(base=root)`` reproduces.

    Under root -> a path relative to root (so sources stay portable with the manifest). Under
    ``~`` -> a ``~/...`` string (``expanduser`` round-trips). Otherwise the absolute path.
    Sources are allowed to live outside root (only TARGETS are constrained).
    """
    root_real = os.path.realpath(root)
    if abs_dir == root_real:
        return "."
    if abs_dir.startswith(root_real + os.sep):
        return os.path.relpath(abs_dir, root_real)
    home = os.path.realpath(os.path.expanduser("~"))
    if abs_dir == home:
        return "~"
    if abs_dir.startswith(home + os.sep):
        return "~/" + os.path.relpath(abs_dir, home)
    return abs_dir


def build_init_manifest(root: Path, surfaces: dict[str, HarnessSurface], home: Path | None = None) -> dict:
    """Build a starter manifest dict (valid for ``sync.build_plan``) for the present harnesses.

    Pure: takes the already-resolved ``surfaces`` (from ``resolve_all``) and returns a dict —
    no filesystem mutation, no extra disk walk beyond reading the symlink metadata the resolver
    already attached to each doc.

    ``home`` is the ssoty canonical home. When it is in use, each harness is also fed from its
    private ``home/<harness>/`` dir, so ``sync`` distributes harness-only rules too.
    """
    specs = _spec_by_harness()
    common_dir, uses_common = infer_common_source(root, surfaces, home)
    inferred = common_dir is not None
    source_dir = common_dir if inferred else PLACEHOLDER_DIR
    if not inferred and not _links_into(surfaces, root / PLACEHOLDER_DIR):
        uses_common = set(surfaces)  # else: the dir is in use, and init could not tell by whom

    home_is_common = home is not None and source_dir == _to_manifest_path(root, os.path.realpath(home / "common"))

    harnesses: dict[str, dict] = {}
    for name in sorted(surfaces):
        spec = specs.get(name)
        surface = surfaces[name]
        if spec is None:  # defensive: unknown harness key (cannot happen with DEFAULT_SPECS)
            continue
        dir_source, file_sources = _classify_docs(root, spec, surface)

        own_dir = Path(os.path.realpath(home / name)) if home is not None else None
        if dir_source is None and own_dir is not None:
            dir_source = _unused_rule_dir(root, name, own_dir)

        if dir_source is not None:
            entry = _dir_entry(name, dir_source, source_dir, inferred, uses_common)
            # A private link must not land in a dir that belongs to, or is read by, someone else.
            private = not (_is_linked_dir(root, dir_source.rel) or _rule_dir_is_shared(root, name, surfaces))
            if private and own_dir is not None and (home_is_common or own_dir.is_dir()):
                own = {"dir": _to_manifest_path(root, str(own_dir)), "pattern": dir_source.pattern}
                entry["sources"] = [own, *entry.get("sources", [])]  # first source wins in sync
        elif file_sources:
            entry = _file_entry(file_sources[0], source_dir)
            canonical = os.path.join(root, os.path.expanduser(entry["sources"][0]["file"]))
            if os.path.realpath(root / file_sources[0].rel) != os.path.realpath(canonical):
                entry["sources"] = []  # the harness's own file, not a link to the source
        else:  # no classifiable source (shouldn't happen for a present harness); skip
            continue
        harnesses[name] = entry

    if not harnesses:
        # Every present harness was unclassifiable — keep the manifest valid (build_plan
        # requires a non-empty harnesses object) by seeding the placeholder skeleton.
        harnesses[next(iter(sorted(surfaces)))] = {
            "target": specs[next(iter(sorted(surfaces)))].sources[0].rel,
            "common": True,
        }

    manifest: dict = {
        "version": "1",
        "method": "symlink",
        # common.sources defaults to *.md (every dir harness but cursor uses it); cursor
        # carries its own *.mdc on its harness entry, so the common pattern stays *.md.
        "common": {"sources": [{"dir": source_dir, "pattern": PLACEHOLDER_PATTERN}]},
        "harnesses": harnesses,
    }
    if not inferred:
        manifest["_comment"] = PLACEHOLDER_COMMENT
    return manifest


def _links_into(surfaces: dict[str, HarnessSurface], directory: Path) -> bool:
    real = os.path.realpath(directory)
    return any(_under(os.path.realpath(d.path), real) for s in surfaces.values() for d in s.docs)


def _rule_dir_is_shared(root: Path, harness: str, surfaces: dict[str, HarnessSurface]) -> bool:
    """True if another present harness's rule dir is the same directory on disk."""
    dirs = {h: os.path.realpath(root / s.rel) for h in surfaces if (s := rule_dir_source(h))}
    return any(h != harness and d == dirs.get(harness) for h, d in dirs.items())


def _is_linked_dir(root: Path, rel: str) -> bool:
    """True if ``root/rel`` is reached through a symlink below ``root``."""
    return os.path.realpath(root / rel) != os.path.join(os.path.realpath(root), rel)


def _unused_rule_dir(root: Path, harness: str, own_dir: Path) -> Source | None:
    """The rule dir of a harness that has none yet but has private rules waiting in the home."""
    source = rule_dir_source(harness)
    if source is None or not any(own_dir.glob(source.pattern)):
        return None
    target = root / source.rel
    blocked = target.is_symlink() or (target.exists() and not target.is_dir())  # e.g. a legacy .clinerules file
    return None if blocked else source


def _dir_entry(name: str, dir_source: Source, source_dir: str, inferred: bool, uses_common: set[str]) -> dict:
    """Manifest entry for a directory-target harness. ``name`` is the harness key (for ``uses_common``).

    ``common: true`` when this harness's docs symlink into the inferred canonical dir AND the
    harness uses the common pattern (``*.md``). Otherwise an explicit ``sources`` entry carrying
    the harness's own pattern (so cursor's ``*.mdc`` is preserved and not silently dropped).
    """
    pattern = dir_source.pattern
    target = dir_source.rel
    if name not in uses_common:
        return {"target": target, "sources": []}  # it does not use this source; opt in by hand
    if inferred and pattern == PLACEHOLDER_PATTERN:
        return {"target": target, "common": True}
    # A placeholder source, or a non-default pattern (cursor .mdc): spell the source out.
    return {"target": target, "sources": [{"dir": source_dir, "pattern": pattern}]}


def _file_entry(file_source: Source, source_dir: str) -> dict:
    """Manifest entry for a single-file-target harness.

    Exactly one ``{"file": ...}`` source (``build_plan`` rejects >1 for a file target),
    pointing at ``<source_dir>/<basename>`` so it round-trips back through sync against the
    same canonical dir. If that basename is absent in the canonical dir, sync simply links
    nothing for this harness (harmless no-op).
    """
    basename = Path(file_source.rel).name
    file_path = f"{source_dir}/{basename}" if source_dir not in (".", "") else basename
    return {"target": file_source.rel, "sources": [{"file": file_path}]}


def render_manifest(manifest: dict) -> str:
    """Render the manifest dict to a deterministic, readable JSON string (trailing newline)."""
    return json.dumps(manifest, indent=2) + "\n"
