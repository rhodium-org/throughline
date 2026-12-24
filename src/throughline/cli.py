# Copyright (c) 2026 Henry J Grech-Cini
# SPDX-License-Identifier: Apache-2.0
"""``tl`` — the command-line entry point (arch doc 07 §6, SR-0060).

Exit codes are a stable contract: 0 = ok, 1 = findings at error severity,
2 = usage/internal error. Everything that mutates disk routes through the
storage layer so the on-disk format stays deterministic (SR-0072).
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .dump import build_dump
from .fingerprint import fingerprint
from .graph import Index
from .links import LinkError, add_link, remove_link, retype_link
from .grounding import (
    refuse_undeclared_link_type,
    Cascade,
    AMBIGUOUS_ATTR,
    CLARIFICATION_ATTRS,
    CLARIFIED_AMBIGUITY_ATTR,
    CLARIFIED_BY_ATTR,
    CLARIFIED_REASON_ATTR,
    GroundingError,
    ambiguity_change_refusal,
    attribute_owner,
    attribute_removal_refusal,
    clarification_refusal,
    clarify,
    flag,
    flag_refusal,
    invalidate,
    origin_change_refusal,
    own_signature_standing,
    ratification_obstacle,
    ratify,
    reaches_root,
    refuse_ratified_status,
    set_status,
    withdraw,
)
from .identity import (
    IdentityError,
    default_identifier,
    default_ratifier,
)
from .diagrams import diagram_transitions, diagram_types
from .inject import (
    InjectError,
    document_paths,
    unmatched_patterns,
    has_markers,
    inject_documents,
    inject_text,
    referenced_uids,
)
from .views import (
    graph_diff,
    check_summary,
    ground_line,
    render_for_ratification,
    render_subgraph,
    render_trace,
    subgraph_json,
)
from .brief import (
    _by_count,
    context_item_section,
    context_markdown,
)
from .parser import build_parser as _command_tree
from .signatures import W_OF, describe, latest, names, retired, standing
from .apply import (
    CHANGE_SET_FORMAT,
    ChangeSetError,
    apply_change_set,
    parse_change_set,
)
from .items import (
    Amendment,
    amend_item,
    birth_item,
    birth_links,
    check_key,
    coerce_attr,
    delete_item,
    restore_item,
    item_type_for,
    keyed_item,
    new_item,
    newly_suspect,
    parse_attrs,
    review_items,
)
from .ratification import change_since_ratification, render_change
from .signed_links import links_moved
from .model import Link, Register
from .schema import Schema, SchemaError
from . import schema_ops
from .composition import (
    UnionResolver,
    bound_section,
    composed_check_summary,
    composition_brief,
    describe_binding,
    dump_composition,
    dump_declared,
    local_view,
    owning_source,
    resolve_sources,
    union_uid,
    union_view,
)
from .collision import OURS, CollisionError
from .collision import apply as apply_resolution
from .collision import plan as plan_resolution
from .resolvers import ResolverError
from .seam import (SeamError, apply_seam, parse_seam, passed_over_note,
                   unratified_reliance)
from .sources import SourceError, parse_sources
from .union import ComposeError, build_union, translate_finding
from .storage import (
    CONFIG_NAME,
    EARLIER_FORMAT_VERSION,
    FORMAT_VERSION,
    MANIFEST_NAME,
    _BUILT_DEFAULT,
    built_role_due,
    ProjectError,
    baseline_note,
    nested_note,
    read_baseline,
    init_project,
    load_project,
    create_register,
    declare_register_type,
    load_project_at_ref,
    migrate_project,
    project_snapshot,
    write_item,
    write_items,
    write_manifest,
)
from .uid import (PREFIX_GRAMMAR, UidError, next_uid, number_refusal, parse_uid,
                  valid_prefix)
from .gql_migrate import (
    apply_move as apply_filter_move,
    filters_in_earlier_language,
    plan_move as plan_filter_move,
)
from .validate import (
    coverage_report,
    ERROR,
    OFF,
    WARNING,
    FilterError,
    eval_filter,
    is_namespace_qualified,
    query_items,
    validate,
)
from .version import distribution_version
from . import migrate_beneath

OK, FINDINGS, USAGE = 0, 1, 2


def _version() -> str:
    # One implementation of "what am I running?" serves the library and the CLI
    # alike (SR-0164 / SR-0076), including the +editable marker for a working tree.
    return distribution_version("throughline")


# The spellings throughline-compose 0.21.0 imports from this module. The operations
# live in `throughline.items` now (SR-0224), and nothing new should reach for a
# command line to find them (SR-0225); these stay until the major release that
# drops the private surface.
_parse_attrs = parse_attrs
_coerce_attr = coerce_attr
_newly_suspect = newly_suspect


# The spellings throughline-compose 0.21.0 imports from this module; the renderers
# live in `throughline.views` now (SR-0224).
_check_summary = check_summary
_subgraph_json = subgraph_json
_render_for_ratification = render_for_ratification
_ground_line = ground_line


# The spelling throughline-compose 0.21.0 imports from this module; the brief lives
# in `throughline.brief` now (SR-0224).
_context_markdown = context_markdown


def _err(msg: str) -> int:
    print(f"tl: {msg}", file=sys.stderr)
    return USAGE


def force_utf8_io() -> None:
    """Emit UTF-8 regardless of the console's default codec (SR-0139).

    A Windows console commonly defaults to cp1252, which raises
    ``UnicodeEncodeError`` the instant tl prints a glyph outside Latin-1 — the
    ``->`` arrow (U+2192) in grounding output is the usual trigger. Reconfiguring
    the standard streams to UTF-8 makes tl's output portable so callers no longer
    have to set ``PYTHONIOENCODING=utf-8`` on every invocation. Shared so the
    compose / ratify front-ends can apply the same guard from their own entry
    points.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:  # pragma: no cover - stream is not a TextIOWrapper
            continue
        try:
            reconfigure(encoding="utf-8")
        except (ValueError, OSError):  # pragma: no cover - stream not reconfigurable
            pass


# --------------------------------------------------------------------- commands

class _ScanProgress:
    """Live progress for the init descendant scan (SR-0077). Silent unless the
    scan runs long enough to matter, and only on an interactive terminal — so
    scripts and CI see nothing on stderr and stdout stays clean. Shows a real
    running directory count, never a fabricated percentage."""

    _FRAMES = "|/-\\"

    def __init__(self, stream=sys.stderr, delay: float = 0.5,
                 interval: float = 0.1) -> None:
        self._stream = stream
        self._enabled = stream.isatty()
        self._delay = delay
        self._interval = interval
        self._start = time.monotonic()
        self._last = 0.0
        self._frame = 0
        self._active = False

    def __call__(self, scanned: int) -> None:
        if not self._enabled:
            return
        now = time.monotonic()
        if now - self._start < self._delay or now - self._last < self._interval:
            return
        self._last = now
        spin = self._FRAMES[self._frame % len(self._FRAMES)]
        self._frame += 1
        self._active = True
        self._stream.write(
            f"\r{spin} scanning for existing projects… {scanned:,} dirs"
        )
        self._stream.flush()

    def clear(self) -> None:
        if self._active:
            self._stream.write("\r\033[K")  # carriage return + clear-to-eol
            self._stream.flush()
            self._active = False


def cmd_init(args) -> int:
    progress = _ScanProgress()
    try:
        made = init_project(args.path, name=args.name, force=args.force,
                     defaults=not args.no_defaults, demo=not args.no_demo,
                     bare=args.bare, on_progress=progress,
                     from_schema=args.from_schema, ref=args.ref,
                     namespace=args.namespace)
    except ProjectError as e:
        progress.clear()
        return _err(str(e))
    progress.clear()
    root = Path(args.path).resolve()
    print(f"initialised throughline project at {root}")
    if args.from_schema is not None:
        project = load_project(root)
        (source,) = parse_sources(project)
        where = f"{source.url}@{source.ref}" if source.url else source.path
        print(f"follows {where} as its schema source (namespace '{source.namespace}')")
        if project.registers:
            print("created the registers the standard declares — "
                  "add items with `tl new <PREFIX>`:")
            for reg in project.registers.values():
                print(f"  {reg.prefix}  {reg.path.relative_to(root).as_posix()}/  "
                      f"{reg.type}")
        else:
            print("the standard declares no registers, so this graph has "
                  "none — add them with `tl register new <PREFIX> <dir> --type <type>`")
        # The standard's guidance (SR-0323): every file created or added to is
        # named, since two of them may lie outside the folder init was given.
        for note in getattr(made, "guidance_report", None) or []:
            if note.kind == "warning":
                print(f"tl: {note.text}", file=sys.stderr)
            else:
                print(f"{note.kind} {note.text}")
        return OK
    # Report exactly what was seeded, mirroring the same precedence init_project
    # applies: --bare / --no-defaults win over the demo (SR-0100).
    made_defaults = not (args.bare or args.no_defaults)
    made_demo = made_defaults and not args.no_demo
    if made_demo:
        print("seeded a starter graph (INT/REQ/NFR/TEST/NG) and docs/overview.md — "
              "edit or delete freely; run `tl check` and `tl docs` to explore.")
    elif made_defaults:
        print("created the default registers (INT/REQ/NFR/NG/TEST) — add items with "
              "`tl new <PREFIX>`; leave out --no-demo next time for a worked example.")
    else:
        print("wrote only throughline.toml — add registers with `tl register new`, "
              "or init again without --bare or --no-defaults for the standard "
              "registers.")
    return OK


def cmd_migrate(args) -> int:
    if getattr(args, "to_gql", False):
        return _migrate_filters(args)
    rc = _migrate_alone(args)
    # A register left untyped is a finding, not a failure (SR-0350): what the
    # migration did is kept, so the rest of the advice still holds.
    if rc in (OK, FINDINGS) and not getattr(args, "beneath", None):
        _advise_signing(args.path)
        _advise_filters(args.path)
    return rc


def _advise_filters(path) -> None:
    """Offer the move to GQL filters (SR-0339): how many of the project's filters
    are in the earlier language, and the command that rewrites them. It is offered,
    never made unasked. Silent where there is none."""
    waiting = filters_in_earlier_language(path)
    if waiting:
        print(f"also: {waiting} filter(s) of this project are in the earlier "
              "filter language, which still reads as it did — `tl -C "
              f"{_shown_path(path)} migrate --to-gql` rewrites them as GQL "
              "conditions (SR-0339)")


def _migrate_filters(args) -> int:
    """Move a project's filters into GQL, or change nothing (SR-0339): plan with
    :func:`throughline.gql_migrate.plan_move`, report, and write only a plan that
    holds no refusal."""
    try:
        move = plan_filter_move(args.path)
    except ProjectError as e:
        return _err(str(e))
    if move.already:
        print("this project's filters are already GQL — nothing to rewrite")
        return OK
    would = "would rewrite" if args.dry_run or move.refusals else "rewrote"
    for r in move.rewrites:
        print(f"{would} {r.where}\n    {r.old}\n    {r.new}")
    if move.refusals:
        for refusal in move.refusals:
            print(f"refused: {refusal}", file=sys.stderr)
        print(f"{len(move.refusals)} filter(s) could not be moved, so nothing was "
              "written: a project's filters are all in one language. Rewrite those "
              "by hand, or change them, and run this again", file=sys.stderr)
        return FINDINGS
    if args.dry_run:
        print(f"{len(move.rewrites)} filter(s) would be rewritten; nothing was written")
        return OK
    apply_filter_move(move)
    print(f"{len(move.rewrites)} filter(s) rewritten as GQL in "
          f"{1 + len(move.documents)} file(s); filter_language is now gql — run "
          "`tl check` and `tl docs --check`, then commit")
    return OK


def _advise_signing(path) -> None:
    """What to do after the migration (SR-0317): every item still awaiting a
    person's signature counted, and the commands that list and sign them, so a
    keeper upgrading from a release that let an item count unsigned is told why
    `tl check --strict` now fails and how to clear it. Silent when nothing waits."""
    waiting = _awaiting_signature(path)
    if not waiting:
        return
    where = _shown_path(path)
    print(f"next: {len(waiting)} item(s) await a person's signature, and "
          "`tl check --strict` fails until each is signed — none was signed for you:")
    print(f"  tl -C {where} check                        lists them")
    print(f'  tl-ratify -C {where} --by "<your name>"    shows each item, then '
          "signs it (pip install throughline-ratify)")
    print(f'  tl -C {where} ratify <UID> --by "<your name>"   signs one you have read')
    print("  then commit the signatures")


def _shown_path(path) -> str:
    """A path as it is typed: as it stands, or in double quotes where it holds
    a space or a shell character. Not shlex.quote, which quotes every Windows
    path for its backslashes and a quote in POSIX single quotes no Windows shell
    reads."""
    text = str(path)
    return text if re.fullmatch(r"[\w@%+=:,./\\~-]+", text) else f'"{text}"'


def _awaiting_signature(path) -> list[str]:
    """The local items `tl check --strict` reports unsigned (UR-0046): the
    finding itself, never a second reading of what counts."""
    try:
        project = load_project(path)
    except ProjectError:
        return []
    return sorted({f.uid for f in validate(project, strict=True)
                   if f.rule == "unratified"})


def _migrate_alone(args) -> int:
    if getattr(args, "beneath", None):
        return _migrate_beneath(args)
    if getattr(args, "apply", False):
        return _err("--apply migrates the graphs found by --beneath; name at least "
                    "one --beneath PATH (SR-0301)")
    try:
        result = migrate_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    if result.start != result.end:
        print(f"migrated project from format version {result.start} to {result.end}")
    elif result.repaired is None:
        print(f"already at format version {result.end}"
              + ("" if result.bound or result.declared or result.routed
                 or result.cached or result.normative or result.contents
                 or result.unprovable or result.registers or result.lifted
                 or result.withdrawn
                 or result.inherited or result.moved or result.retired_statuses
                 or result.built_role or result.build_route or result.dated
                 else " — nothing to migrate"))
    else:
        # Already at this major, but missing configuration the major requires —
        # repaired in place. Name every binding written so the change is never
        # silent and the operator can correct it (SR-0137).
        print(f"already at format version {result.end} — backfilled [status.roles]")
        for role, status in result.repaired.items():
            print(f'  {role} = "{status}"')
        if not result.repaired:
            print("  (no declared status matched a role — bind them yourself, and "
                  "leave out any role your statuses have no honest counterpart for)")
    # Flat ratification records lifted into the list (SR-0255): a count, because
    # nothing in a record changes but its shape — no stamp, ratifier or status.
    if result.lifted:
        print(f"lifted the ratification record on {result.lifted} item(s) into the "
              "`ratifications` list, as format 4 holds it — the ratifier, stamp and "
              "content are carried verbatim; no role or time is invented")
    # Vocabularies the repair declared (SR-0185). Named in full rather than
    # counted, because this is what the project's items will be validated against
    # from now on: it is the project's own current reliance, so it changes nothing
    # today, and it is exactly the thing an author may want to narrow.
    if result.declared:
        print("declared the vocabularies this project relies on but had left "
              "open — every value was legal before, and nothing checked the ones "
              "in use; narrow them deliberately with `tl schema`:")
        for key, values in result.declared.items():
            print(f"  {key} = {', '.join(values)}")
    # Routes to suspicion the repair restored (SR-0188). Named per status, and kept
    # apart from the vocabularies above, because this is the one part of the repair
    # that widens what the lifecycle permits — an operator who did not want a
    # particular status able to move must be able to see which ones changed.
    if result.routed:
        print("restored this lifecycle's route to suspicion — an item in each "
              "status below could never be marked suspect, so withdrawing what it "
              "grounds in left it unflagged; narrow it back with `tl schema "
              "transition deny`:")
        for status, suspect in result.routed.items():
            print(f"  {status} -> {suspect}")
    # Records the repair completed. Named for the same reason the config bindings
    # are, and more so: this wrote to an accountability record, so an operator who
    # disagrees with a stamp must be able to see which item carries it (SR-0152).
    if result.bound:
        print(f"bound {len(result.bound)} ratification record(s) that named a "
              "ratifier but carried no fingerprint — each marked "
              "`backfilled` because it attests to the content as it "
              "stands now, not to what the ratifier read:")
        for uid, stamp in result.bound.items():
            print(f"  {uid} = {stamp}")
    # Revisions cached against a stamp (SR-0166). Counted rather than listed: this
    # one records where an answer was already found rather than deciding anything,
    # it is re-verified against the stamp before it is ever used, and a graph of
    # any size would bury the parts above that an operator may need to correct.
    if result.cached:
        print(f"cached the ratified revision for {len(result.cached)} record(s) so "
              "that what changed since a signature can be shown without walking "
              "history each time")
    # Signed content recorded on older signatures (SR-0218). Counts, as for the
    # revision cache: the content is proved by the stamp and decides nothing on its
    # own. The unprovable are counted too, because a record that stays without its
    # content still needs history to show what changed.
    if result.contents:
        print(f"recorded the signed content on {len(result.contents)} ratification "
              "record(s), so what changed since each signature can be shown without "
              "version control")
    if result.unprovable:
        print(f"could not prove the signed content of {len(result.unprovable)} "
              "ratification record(s); what changed since those signatures still "
              "needs their history:")
        counts: dict[str, int] = {}
        for why in result.unprovable.values():
            counts[why] = counts.get(why, 0) + 1
        for why, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            print(f"  {n} — {why}")
    # Items whose normative flag disagreed with their type (SR-0203). Named in
    # full: the flag is a fingerprint input, so each rewrite is a content change
    # the graph will hold someone to. The ratification records are left alone —
    # only ratification writes them (SR-0170) — so the stale ones are counted here
    # and each is re-ratified by a person who sees that only the flag moved.
    # The withdrawn `reexport` key removed from the project's own sources
    # (SR-0274). Named per source: this one key is what stopped the project
    # composing at all, so the lever that replaced it is said beside it.
    if result.withdrawn:
        print(f"removed the withdrawn 'reexport' key from {len(result.withdrawn)} "
              "source(s) — every source a source composes is composed with it now; "
              "rename a transitive label with alias = { label = \"name\" } on the "
              "declared source that carries it:")
        for ns in result.withdrawn:
            print(f"  {ns}")
    # The copy of the schema source's declarations removed (SR-0277), each named
    # so the keeper can read the diff against this list.
    if result.inherited:
        print(f"removed {len(result.inherited)} declaration(s) the schema source "
              "already makes identically:")
        for what in result.inherited:
            print(f"  {what}")
    # The statuses retired as an agreement with no signature (SR-0313), and every
    # item moved, so the keeper sees what now awaits a signature.
    if result.retired_statuses:
        print(f"retired {', '.join(result.retired_statuses)}: a status between "
              "proposal and signature — every item is proposed until a person "
              "signs it (UR-0046)")
        if result.moved:
            print(f"  moved {len(result.moved)} item(s); none was signed for you, "
                  "so sign each that still awaits a signature:")
            for uid, move in result.moved.items():
                print(f"  {uid}: {move}")
    # The built axis (SR-0377, SR-0379, SR-0383).
    if result.built_role:
        print(f"bound the built role to {', '.join(result.built_role)}: each move "
              "into or out of them is now dated on the item (SR-0377, SR-0378)")
    for frm, into in result.build_route.items():
        print(f"allowed '{frm}' -> '{into}': work may be built before it is signed, "
              "and `tl check --strict` refuses it built and unsigned (SR-0379)")
    if result.dated:
        print(f"dated {len(result.dated)} built item(s) from git history, marked "
              "backfilled (SR-0383)")
    if result.undated:
        # Written nothing, so not counted as a change above: a note, on every run,
        # until someone dates them or history can.
        print(f"note: history could not say when {len(result.undated)} built "
              "item(s) were built, so none was dated: " + " ".join(result.undated))
    if result.registers:
        print(f"declared the item type of {len(result.registers)} register(s), "
              "which `tl new` now gives items born there (SR-0241):")
        for prefix, item_type in result.registers.items():
            print(f"  {prefix} = {item_type}")
    if result.normative:
        print(f"rewrote the normative flag on {len(result.normative)} item(s) to "
              "what the item's type declares:")
        for uid, value in result.normative.items():
            print(f"  {uid} = {'true' if value else 'false'}")
        if result.restamped:
            print(f"  refreshed {len(result.restamped)} link stamp(s) that matched "
                  "the content before the rewrite — the wording they confirmed "
                  "has not changed")
        if result.stale:
            print(f"  {len(result.stale)} ratified item(s) now await re-ratification "
                  "— `tl ratify` shows that only the flag moved before it asks: "
                  + " ".join(result.stale))
    if result.untyped:
        _print_untyped(args.path, result.untyped)
        return FINDINGS
    return OK


def _print_untyped(path, untyped) -> None:
    """Each register migration left declaring no item type (SR-0350), with the
    line that types it: an empty register, or one whose items differ, does not
    say what it is for, so only a person can."""
    where = _shown_path(path)
    print(f"{len(untyped)} register(s) declare no item type, so `tl new` there is "
          "refused without --type; migration cannot tell what an empty register, or "
          "one whose items differ, is for — declare each (SR-0350):")
    lines = [f"tl -C {where} register type {prefix} <type>" for prefix, _ in untyped]
    width = max(len(line) for line in lines)
    for line, (_, folder) in zip(lines, untyped):
        print(f"  {line.ljust(width)}   {folder}/")


def cmd_register_new(args) -> int:
    """Parse, call :func:`throughline.storage.create_register`, render (SR-0225)."""
    try:
        project = load_project(args.path)
        reg = create_register(project, args.prefix, args.dir, title=args.title,
                              digits=args.digits, parent=args.parent,
                              item_type=args.type)
    except ProjectError as e:
        return _err(str(e))
    print(f"created register {reg.prefix} at {reg.path}")
    return OK


def cmd_register_type(args) -> int:
    """Parse, call :func:`throughline.storage.declare_register_type`, render
    (SR-0349)."""
    try:
        project = load_project(args.path)
        previous, differing = declare_register_type(project, args.prefix,
                                                    args.item_type)
    except ProjectError as e:
        return _err(str(e))
    reg = project.registers[args.prefix]
    if previous == args.item_type:
        print(f"register {reg.prefix} at {reg.path} already holds {args.item_type} "
              "— nothing changed")
    else:
        was = f" (it held {previous})" if previous else ""
        print(f"register {reg.prefix} at {reg.path} now holds {args.item_type}{was}; "
              f"`tl new {reg.prefix}` gives it to items born there")
    if differing:
        types = {uid: reg.items[uid].type for uid in differing}
        print(f"{len(differing)} item(s) there are of another type, which `tl check` "
              "warns of: " + ", ".join(f"{uid} ({types[uid]})" for uid in differing))
    return OK


def cmd_schema(args) -> int:
    """Change the project's own schema through the tool (SR-0181). Every verb
    routes through here: the operation builds the config it wants, the change is
    refused if it would invalidate an existing item (SR-0182), and only then is
    the file edited in place with the reason recorded beside it (SR-0183/0184)."""
    root = Path(args.path)
    try:
        project = schema_ops.load(root)
        change = args.builder(project, args)
        before = schema_ops.awaiting(project)
        result = schema_ops.apply_change(root, change, args.because)
    except (schema_ops.SchemaOpError, ProjectError) as e:
        return _err(str(e))
    if isinstance(result, schema_ops.Refusal):
        print(result.render(schema_ops.is_composed(project)))
        return FINDINGS
    print(f"{result} — {root / CONFIG_NAME} updated")
    # A requirement tightened on a mature graph is allowed, and the items it
    # leaves short are named rather than left for the next check to find
    # (SR-0264). Their status does not move; the gate follows them until the
    # signatures are gathered.
    try:
        short = sorted(schema_ops.awaiting(schema_ops.load(root)) - before)
    except (schema_ops.SchemaOpError, ProjectError):
        short = []
    if short:
        print(f"{len(short)} item(s) now await signatures their kind requires: "
              + " ".join(short))
    return OK


def cmd_schema_show(args) -> int:
    """List the project's schema as formed, each declaration marked with the schema
    source it came from (SR-0279)."""
    try:
        project = schema_ops.load(Path(args.path))
    except schema_ops.SchemaOpError as e:
        return _err(str(e))
    rows = schema_ops.show(project)
    if args.format == "json":
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return OK
    for row in rows:
        value = "" if row["value"] is True else f" = {json.dumps(row['value'])}"
        origin = f"  (from {row['from']})" if row["from"] else ""
        print(f"{row['declaration']}{value}{origin}")
    return OK


def cmd_schema_attr_remove(args) -> int:
    """Withdraw an attribute from an item type, naming the items that still carry
    it, and with --unset remove it from them as well (SR-0207).

    Without --unset no item is touched, so withdrawing an attribute and declaring
    it again, the only way to change a declaration, keeps its values. With it, the
    same command also finishes a withdrawal that an earlier release left behind.
    Every refusal is decided before the configuration or any item is written."""
    root = Path(args.path)
    try:
        project = schema_ops.load(root)
        declared = project.schema.attr(args.itype, args.name) is not None
        carriers = schema_ops.attr_carriers(project, args.itype, args.name)
        type_declared = args.itype in (project.formed_config.get("types") or {})
        if declared:
            change = schema_ops.attr_remove(project, args.itype, args.name)
        elif args.unset and carriers and type_declared:
            change = schema_ops.attr_values_unset(project, args.itype, args.name)
        else:
            hint = ""
            if carriers and type_declared:
                hint = (f" — {len(carriers)} item(s) of that type still carry it; "
                        "pass --unset to remove it from them")
            try:
                change = schema_ops.attr_remove(project, args.itype, args.name)
            except schema_ops.SchemaOpError as e:
                return _err(f"{e}{hint}")
        if args.unset:
            after = Schema.from_config(change.config)
            for it in carriers:
                refusal = attribute_removal_refusal(after, it, args.name)
                if refusal is not None:
                    return _err(f"{refusal} — nothing was changed")
        # The configuration and the items that carried the attribute are written
        # together or not at all (SR-0356).
        if args.unset and carriers:
            schema_ops.unset_from(carriers, args.name)
        result = schema_ops.apply_change(
            root, change, args.because,
            items=carriers if args.unset else ())
    except (schema_ops.SchemaOpError, ProjectError, SchemaError) as e:
        return _err(str(e))
    if isinstance(result, schema_ops.Refusal):
        print(result.render(schema_ops.is_composed(project)))
        return FINDINGS
    print(f"{result} — {root / CONFIG_NAME} updated")
    uids = " ".join(it.uid for it in carriers)
    if args.unset and carriers:
        print(f"  removed '{args.name}' from {len(carriers)} item(s): {uids}")
    elif carriers:
        print(f"  {len(carriers)} item(s) still carry '{args.name}': {uids}")
        print(f"  remove it from them with `tl schema attr remove {args.itype} "
              f"{args.name} --unset --because \"…\"`")
    return OK


def _ground_candidates(project, schema, new_uid: str):
    """Items a new non-root could ground against: roots, plus anything already
    grounded (SR-0073). Roots first, then by type/uid, so the closest 'why' is
    at the top of the picker."""
    idx = Index.build(project)
    cands = []
    for it in project.items():
        if it.uid == new_uid or it.is_deleted:
            continue
        is_root = schema.is_root(it)
        if is_root or reaches_root(idx, schema, it.uid):
            cands.append((0 if is_root else 1, it.type, it.uid, it))
    cands.sort(key=lambda t: (t[0], t[1], t[2]))
    return [it for _, _, _, it in cands]


def _prompt_grounding(project, schema, item, default_type: str):
    """Interactive parent picker (SR-0073). Non-blocking: skip is always
    available and EOF/empty input skips, so scripted/piped use never hangs.
    Returns a list of (target_uid, link_type)."""
    cands = _ground_candidates(project, schema, item.uid)
    if not cands:
        print(f"note: no grounded 'why' exists yet — {item.uid} will be an "
              f"ungrounded root candidate; add a link later with `tl link`.",
              file=sys.stderr)
        return []
    print(f"\n{item.uid} ({item.type}) needs a grounding link to justify it.")
    print("choose a parent to reach 'why':")
    for i, it in enumerate(cands, 1):
        tag = "root" if schema.is_root(it) else "grounded"
        print(f"  {i:>2}. {it.uid}  [{it.type}/{tag}] {it.title}".rstrip())
    try:
        raw = input(f"parent number, or [s]kip [s]: ").strip()
    except EOFError:
        return []
    if not raw or raw.lower() == "s":
        return []
    try:
        pick = cands[int(raw) - 1]
    except (ValueError, IndexError):
        print("skipped (unrecognised choice)", file=sys.stderr)
        return []
    try:
        ltype = input(f"link type [{default_type}]: ").strip() or default_type
    except EOFError:
        ltype = default_type
    return [(pick.uid, ltype)]


def _interactive() -> bool:
    """Whether the CLI may prompt (SR-0120): only when both stdin and stderr are a
    TTY. Guidance and prompts are written to stderr, so stdout stays clean for piped
    output and a redirected/CI run is treated as non-interactive."""
    try:
        return sys.stdin.isatty() and sys.stderr.isatty()
    except (ValueError, AttributeError):  # pragma: no cover - detached streams
        return False


def _ask(question: str) -> str | None:
    """Put ``question`` to the person at the terminal and return the answer,
    stripped, or None at end of input. The question is written to stderr, where
    every list a prompt follows is written, so stdout carries only a command's
    result (SR-0120); `input()` given a prompt would write it to stdout."""
    print(question, end="", file=sys.stderr, flush=True)
    try:
        return input().strip()
    except EOFError:
        return None


def _pick_item(project, purpose: str, *, allow=None) -> str | None:
    """Type-then-item selector for a command invoked without a UID (SR-0121). Lists
    live items grouped by type, then the chosen type's items by UID and title, so the
    user recognises the item rather than recalling its identifier. Returns the chosen
    UID, or None when the user cancels or nothing is selectable. Non-blocking: an
    empty answer or EOF cancels cleanly (the grounding-picker convention)."""
    # Live items, unless the caller says which it means: `tl restore` chooses
    # among tombstones, which no other command offers (SR-0359).
    items = [it for it in project.items()
             if (allow(it) if allow is not None else not it.is_deleted)]
    if not items:
        print("no items to choose from.", file=sys.stderr)
        return None
    by_type: dict[str, list] = {}
    for it in items:
        by_type.setdefault(it.type, []).append(it)
    types = sorted(by_type)
    print(f"\nwhich item to {purpose}?", file=sys.stderr)
    if len(types) == 1:
        chosen_type = types[0]
    else:
        print("choose a type:", file=sys.stderr)
        for i, t in enumerate(types, 1):
            print(f"  {i:>2}. {t}  ({len(by_type[t])})", file=sys.stderr)
        chosen_type = _choose(types, "type")
        if chosen_type is None:
            return None
    cands = sorted(by_type[chosen_type], key=lambda it: it.uid)
    print(f"choose a {chosen_type}:", file=sys.stderr)
    for i, it in enumerate(cands, 1):
        print(f"  {i:>2}. {it.uid}  [{it.status}] {it.title}".rstrip(),
              file=sys.stderr)
    pick = _choose(cands, chosen_type)
    return pick.uid if pick is not None else None


def _choose(options: list, noun: str):
    """Read a 1-based selection from ``options`` off an interactive prompt. Empty
    input, 'c', or EOF cancels and returns None; an unrecognised entry also cancels
    rather than looping, so the picker never traps the user (SR-0121)."""
    raw = _ask(f"{noun} number, or [c]ancel [c]: ")
    if raw is None:
        return None
    if not raw or raw.lower() == "c":
        return None
    try:
        return options[int(raw) - 1]
    except (ValueError, IndexError):
        print("cancelled (unrecognised choice)", file=sys.stderr)
        return None


def _resolve_uid(project, uid: str | None, purpose: str, flag: str,
                 *, allow=None) -> str | None:
    """Turn a possibly-omitted item argument into a UID (SR-0120, SR-0121). If ``uid``
    was supplied it is returned unchanged. Otherwise, on an interactive terminal the
    type-then-item picker guides the user; on a non-interactive session the command
    fails fast, naming the missing detail and the argument that supplies it, and this
    returns None (the caller returns a usage error). A picker cancellation also
    returns None."""
    if uid:
        return uid
    if not _interactive():
        _err(f"no item given to {purpose} — pass a {flag} "
             "(this is a non-interactive session, so there is nothing to prompt)")
        return None
    return _pick_item(project, purpose, allow=allow)


def _resolve_value(value, purpose: str, flag: str, *, options=None, default=None):
    """Resolve a required non-item detail (SR-0120): return it if supplied, else
    prompt on an interactive terminal — offering the known ``options`` and a
    ``default`` where one is safe — else fail fast naming the flag. Returns None on
    cancel or non-interactive omission (the caller returns a usage error)."""
    if value:
        return value
    if not _interactive():
        _err(f"no {purpose} given — pass {flag} "
             "(this is a non-interactive session, so there is nothing to prompt)")
        return None
    if options:
        print(f"\nchoose a {purpose}:", file=sys.stderr)
        for i, o in enumerate(options, 1):
            print(f"  {i:>2}. {o}", file=sys.stderr)
    hint = f" [{default}]" if default else ""
    raw = _ask(f"{purpose}{hint}: ")
    if raw is None:
        return None
    if not raw:
        return default  # None when no default -> treated as a cancel by the caller
    if options and raw.isdigit():
        try:
            return options[int(raw) - 1]
        except IndexError:
            print("cancelled (unrecognised choice)", file=sys.stderr)
            return None
    return raw


def cmd_new(args) -> int:
    """Parse, ask for a parent where a terminal allows it, call
    :func:`throughline.items.new_item`, render (SR-0225)."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    schema = project.schema
    try:
        item_type = item_type_for(project, args.prefix, args.type)
        attrs = parse_attrs(schema, item_type, args.attr, command="new")
    except (GroundingError, UidError) as e:
        return _err(str(e))
    # A declared default naming a record a single verb owns is never written
    # (SR-0170, SR-0213, SR-0219); say so rather than drop it silently.
    for name, spec in schema.attrs_for(item_type).items():
        if spec.default is not None and attribute_owner(name) is not None:
            record, owner = attribute_owner(name)
            print(f"ignored the declared default for '{name}': it is part of the "
                  f"{record} and only `tl {owner}` writes it")

    # Grounding-assisted authoring (SR-0073): attach a parent at birth so the item
    # is justified the moment it exists, rather than being created orphaned and
    # only caught later by `check`. A parent named on the command line is always
    # honoured, including for a root type (SR-0091).
    default_type = args.ground_type or "derives_from"
    named = list(args.ground or ())
    # Every other link the item needs, by `--link TARGET TYPE` (SR-0389), made in
    # the same write as the --ground links so a declaration is born complete.
    extra = [tuple(pair) for pair in (getattr(args, "link", None) or ())]
    # The same creation asked for again (SR-0280): the item made under this key
    # is named, and nothing is created or written.
    key = getattr(args, "key", None)
    if key is not None:
        try:
            check_key(key)
        except ValueError as e:
            return _err(str(e))
        held = keyed_item(project, key)
        if held is not None:
            print(f"exists {held.uid} -> {held._path} (key {key}) — nothing created")
            return OK
    try:
        item = new_item(project, args.prefix, item_type=item_type, uid=args.uid,
                        title=args.title or "", text=args.text or "",
                        status=args.status, origin=args.origin, attrs=attrs,
                        ground=named, ground_type=default_type, links=extra,
                        key=key)
    except (ProjectError, GroundingError, SchemaError, UidError) as e:
        return _err(str(e))
    grounds = [(target, default_type) for target in named]
    # No link named: offer a parent for non-roots, where a terminal can be asked.
    if not grounds and not extra and not args.no_interactive \
            and not schema.is_root(item) \
            and sys.stdin.isatty() and sys.stdout.isatty():
        grounds = _prompt_grounding(project, schema, item, default_type)
        for target, ltype in grounds:
            item.links.append(Link(target=target, type=ltype,       # SR-0343
                                   stamp=fingerprint(project.get(target), schema)))

    path = write_item(item, project.register_of(item.uid))
    print(f"created {item.uid} -> {path}")
    _say_birth_links(item.uid, grounds, extra)
    return OK


def _say_birth_links(uid: str, grounds, extra) -> None:
    """Name each link `tl new` made: a --ground link as grounded, a --link link
    as linked (SR-0389)."""
    for target, ltype in grounds:
        print(f"  grounded: {uid} --{ltype}--> {target}")
    for target, ltype in extra:
        print(f"  linked: {uid} --{ltype}--> {target}")


def cmd_link(args) -> int:
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    # Two endpoints, each selected in turn when omitted (SR-0121).
    src_uid = _resolve_uid(project, args.src, "link from (source)", "SRC")
    if src_uid is None:
        return USAGE
    dst_uid = _resolve_uid(project, args.dst, "link to (destination)", "DST")
    if dst_uid is None:
        return USAGE
    src = project.get(src_uid)
    if src is None:
        return _err(f"source {src_uid} does not exist")
    dst = project.get(dst_uid)
    if dst is None:
        return _err(f"target {dst_uid} does not exist")
    link_types = sorted(project.schema.link_types) if project.schema.link_types else None
    ltype = _resolve_value(args.type, "link type", "--type", options=link_types)
    if ltype is None:
        return USAGE
    try:
        if getattr(args, "retype", False):
            # Retype changes an existing edge in place rather than adding a parallel
            # one (SR-0143), refused where it would leave the graph ungrounded
            # (SR-0211).
            old_type = retype_link(project, src_uid, dst_uid, ltype, stamp=args.stamp)
            print(f"retyped {src_uid} {dst_uid}: --{old_type}--> is now --{ltype}-->"
                  + (" (stamped)" if args.stamp else ""))
            _say_signature_stale(args.path, src_uid)
            return OK
        outcome = add_link(project, src_uid, dst_uid, ltype, stamp=args.stamp)
    except LinkError as e:
        return _err(str(e))
    if outcome == "restamped":
        print(f"restamped {src_uid} --{ltype}--> {dst_uid}")
    else:
        print(f"linked {src_uid} --{ltype}--> {dst_uid}"
              + (" (stamped)" if args.stamp else ""))
        _say_signature_stale(args.path, src_uid)
    return OK


def _say_signature_stale(project_path, src_uid: str) -> None:
    """Tell whoever changed a link that a signature no longer covers the item
    (SR-0246), as `tl amend` does for content (SR-0144). Read back from disk, so
    it reports what the gate will."""
    project = load_project(project_path)
    item = project.get(src_uid)
    if item is not None and any(links_moved(item, project.schema, entry)
                                for entry in item.ratifications):
        who = names(item) or "a human"
        print(f"  ratification by {who} no longer covers this item's links — "
              f"`tl ratify {src_uid}` shows what moved and asks again")


def cmd_unlink(args) -> int:
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    # Removing a link is the inverse of `tl link` (SR-0143); the semantic-link
    # review needs to drop an edge (e.g. a spurious TEST -> REQ) without editing
    # YAML by hand.
    src_uid = _resolve_uid(project, args.src, "unlink from (source)", "SRC")
    if src_uid is None:
        return USAGE
    dst_uid = _resolve_uid(project, args.dst, "unlink to (destination)", "DST")
    if dst_uid is None:
        return USAGE
    # Removing a link is refused where it would leave the graph ungrounded
    # (SR-0211); the operation is shared with composing tools (SR-0212).
    try:
        removed = remove_link(project, src_uid, dst_uid, args.type)
    except LinkError as e:
        return _err(str(e))
    for ltype in removed:
        print(f"unlinked {src_uid} --{ltype}--> {dst_uid}")
    _say_signature_stale(args.path, src_uid)
    return OK


def cmd_delete(args) -> int:
    """Parse, call :func:`throughline.items.delete_item`, render (SR-0225). A
    deletion is proposed until a human ratifies it (SR-0267), unless nothing signed
    is undone, when the item is retired outright (SR-0272)."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uid = _resolve_uid(project, args.uid, "delete", "UID")
    if uid is None:
        return USAGE
    try:
        done = delete_item(project, uid, reason=args.reason)
    except (ProjectError, GroundingError, SchemaError) as e:
        return _err(str(e))
    if done is None:
        if retired(project.get(uid), project.schema):
            print(f"{uid} is already deleted — its tombstone stands and was "
                  "left unchanged (SR-0093)")
        else:
            print(f"{uid} is already proposed for deletion — `tl ratify {uid}` "
                  f"retires it, `tl restore {uid}` brings it back")
        return OK
    write_item(project.get(uid), project.register_of(uid))
    if done.outright:
        print(f"tombstoned {uid} (UID retired, never reused) — retired outright: "
              "nothing signed is undone")
        return OK
    print(f"proposed the deletion of {uid} (was {done.was}) — the tombstone stands "
          f"once a human ratifies it: `tl ratify {uid}`; `tl restore {uid}` "
          "declines it")
    if done.signed:
        print(f"  undoes the acceptance of {done.signed}")
    if done.dependents:
        print(f"  ratifying it marks {len(done.dependents)} dependent(s) suspect: "
              + ", ".join(done.dependents))
    return OK


def cmd_restore(args) -> int:
    """Decline a proposed deletion (SR-0268): the unsigned tombstone returns to
    the status it held."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    # A tombstone that stands is not offered: there is no proposal to decline
    # (SR-0268), and offering it would end in a refusal.
    uid = _resolve_uid(project, args.uid, "restore", "UID",
                       allow=lambda it: it.is_deleted
                       and not retired(it, project.schema))
    if uid is None:
        return USAGE
    try:
        item = restore_item(project, uid)
    except (ProjectError, GroundingError, SchemaError) as e:
        return _err(str(e))
    write_item(item, project.register_of(uid))
    print(f"restored {uid} to {item.status} — the proposed deletion is declined")
    return OK


def cmd_resolve(args) -> int:
    """Resolve the UID collisions a merge stopped on (SR-0248): plan with
    :func:`throughline.collision.plan`, then write and stage, or only report."""
    try:
        result = plan_resolution(args.path, keep=args.keep, trunk=args.trunk)
    except CollisionError as e:
        return _err(str(e))
    def signatures() -> None:
        """What was settled, and what was not, among items both sides signed
        (SR-0265)."""
        keep = "would keep" if args.dry_run else "kept"
        for merged in result.signatures:
            print(f"signed on both sides: {Path(merged.path).stem} — {keep} every "
                  f"signature: {', '.join(merged.kept)}")
        for path in result.beyond_signatures:
            print(f"still in conflict: {Path(path).stem} — the two sides differ in "
                  f"more than its signatures, so it is not settled here ({path})")

    if not result.moves and not result.relinks:
        signatures()
        if not result.signatures:
            print("no UID collisions in this merge — nothing to resolve")
        for path in result.other_conflicts:
            print(f"  still in conflict (not a UID collision): {path}")
        if result.signatures and not args.dry_run:
            try:
                apply_resolution(result)
            except CollisionError as e:
                return _err(str(e))
            print("staged — run `tl check`, then `git commit` to finish the merge")
        return OK
    kept = "ours" if result.keep == OURS else "theirs"
    moved = "theirs" if result.keep == OURS else "ours"
    on = f", already on {result.trunk}" if result.trunk and not args.keep else ""
    verb = "would " if args.dry_run else ""
    for move in result.moves:
        print(f"UID collision: {move.old} was added on both sides of this merge")
        print(f"  kept   {move.old}  ({kept}{on})  {move.kept_title}")
        print(f"  {verb}move {move.old} -> {move.new}  ({moved})  {move.moved_title}")
    for relink in result.relinks:
        where = f" in {relink.graph}" if relink.graph else ""
        print(f"  {verb}relink {Path(relink.path).stem}{where}: {relink.count} link(s) "
              "now name the renumbered item")
    for graph, path in result.deferred:
        print(f"  {Path(path).stem} in {graph} is itself a UID collision; its links "
              f"follow when you run `tl -C {graph} resolve`")
    if not args.dry_run:
        try:
            apply_resolution(result)
        except CollisionError as e:
            return _err(str(e))

    # What the tool cannot carry across, said rather than left to be discovered.
    for move in result.moves:
        if move.moved_ratified:
            print(f"note: {move.new} was ratified as {move.old}; its stamp names the "
                  f"old UID, so check will report it until a human ratifies "
                  f"{move.new} again")
    for relink in result.relinks:
        if relink.signed_stale:
            print(f"note: {Path(relink.path).stem}'s ratification record names a "
                  "renumbered UID; it needs ratifying again")
    for old, where, line in result.mentions:
        print(f"note: {where} still mentions {old} in prose: {line}")
    for old, line in result.commits:
        sha, _, subject = line.partition(" ")
        new = result.mapping[old]
        print(f"note: commit {sha} ({subject}) cites {old}; a commit cannot be "
              f"rewritten, so {old} there means what is now {new}")
    signatures()
    for path in result.other_conflicts:
        print(f"still in conflict (not a UID collision): {path}")
    if not args.dry_run:
        # Check against the side whose items kept their paths. Against the other
        # side, the kept item reads as the moved one having changed status.
        base = "" if result.keep == OURS else " --base MERGE_HEAD"
        print(f"staged — run `tl check{base}`, then `git commit` to finish the merge")
        others = sorted({r.graph for r in result.relinks if r.graph})
        if others:
            print(f"also changed: {', '.join(others)} — run the same check there")
    return OK


def cmd_review(args) -> int:
    """Parse, call :func:`throughline.items.review_items`, render (SR-0225)."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uids = None
    if not args.all_clean:
        uid = _resolve_uid(project, args.uid, "mark reviewed", "UID")
        if uid is None:
            return USAGE
        uids = [uid]
    try:
        moved = review_items(project, uids, all_items=args.all_clean)
    except (ProjectError, GroundingError, SchemaError) as e:
        return _err(str(e))
    try:
        write_items(project, moved)
    except OSError as e:
        return _err(f"cannot write {e.filename}: {e.strerror} — nothing was written")
    print(f"marked {len(moved)} item(s) reviewed at current content")
    return OK


def cmd_amend(args) -> int:
    """Parse, call :func:`throughline.items.amend_item`, render (SR-0225)."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uid = _resolve_uid(project, args.uid, "amend", "UID")
    if uid is None:
        return USAGE
    item = project.get(uid)
    if item is None:
        return _err(f"{uid} does not exist")
    # Amending nothing is a mistake worth naming. Succeeding silently would let a
    # typo in an option name read as a change that was made.
    if args.title is None and args.text is None and args.rationale is None \
            and not args.attr and not args.unset:
        return _err("amend needs at least one of --title, --text, --rationale, "
                    "--attr or --unset")
    try:
        attrs = parse_attrs(project.schema, item.type, args.attr,
                            command="amend", declared_only=True)
    except UidError as e:
        return _err(str(e))
    unset = list(dict.fromkeys(name.strip() for name in (args.unset or [])))
    if "" in unset:
        return _err("--unset expects an attribute name")
    both = sorted(set(unset) & set(attrs))
    if both:
        return _err(f"--attr and --unset both name {', '.join(both)} — "
                    "say which you mean")
    try:
        result = amend_item(project, uid, title=args.title, text=args.text,
                            rationale=args.rationale, attrs=attrs, unset=unset)
    except (ProjectError, GroundingError, SchemaError, UidError) as e:
        return _err(str(e))
    if not result.changed:
        print(f"{uid} already says that — nothing changed")
        return OK
    write_item(project.get(uid), project.register_of(uid))

    # What the change cost, reported and not asked about (SR-0169). The gate stays
    # where it already stands — `check`, and the re-ratification that shows what
    # moved before it asks for a signature.
    print(f"amended {uid} — {', '.join(result.changed)}")
    if not result.normative_change:
        print("  normative content unchanged — nothing was made suspect")
    else:
        if result.suspects:
            print(f"  {len(result.suspects)} dependent item(s) now suspect: "
                  f"{', '.join(result.suspects)}")
        else:
            print("  no dependent item was confirmed against the old content")
        if result.review_cleared:
            print("  review record cleared — `tl review` to confirm the new wording")
        if result.ratification_stale:
            who = result.ratifier or "a human"
            print(f"  ratification by {who} no longer matches this content — "
                  f"`tl ratify {uid}` shows what moved and asks again")
    return OK




def _render_apply(result, fmt: str) -> None:
    if fmt == "json":
        print(json.dumps({"applied": not result.dry_run, "dry_run": result.dry_run,
                          "operations": [vars(o) for o in result.operations],
                          "files": result.files, "created": result.created,
                          "changed": result.changed}, indent=2))
        return
    for o in result.operations:
        print(f"#{o.index} {o.outcome} {o.uid}" + (f" — {o.detail}" if o.detail else ""))
    n = len(result.operations)
    if result.dry_run:
        print(f"dry run: {n} operation(s) would apply and change "
              f"{len(result.files)} file(s) — nothing was changed")
    else:
        print(f"applied {n} operation(s); {len(result.files)} file(s) changed")
    touched = result.created + result.changed
    if touched:
        print(f"  proposed with origin ai: {', '.join(touched)} — a human decides")


def _refuse_apply(e: ChangeSetError, fmt: str) -> int:
    if fmt == "json":
        print(json.dumps({"applied": False, "problems": e.problems}, indent=2))
    else:
        print("change set refused — nothing was changed:")
        for problem in e.problems:
            print(f"  {problem}")
    return FINDINGS


def _apply_with(args, project, *, view=None, find=None) -> int:
    if args.file is None or args.file == "-":
        text = sys.stdin.read()
    else:
        try:
            text = Path(args.file).read_text(encoding="utf-8")
        except OSError as e:
            return _err(f"cannot read {args.file}: {e}")
        except UnicodeDecodeError as e:
            return _err(f"cannot read {args.file} as a change set: it is not UTF-8 "
                        f"text — {e.reason} at byte {e.start}")
    try:
        operations = parse_change_set(text)
        result = apply_change_set(project, operations, view=view, find=find,
                                  dry_run=args.dry_run)
    except ChangeSetError as e:
        return _refuse_apply(e, args.format)
    _render_apply(result, args.format)
    return OK


def cmd_apply(args) -> int:
    """Parse, call :func:`throughline.apply.apply_change_set`, render (SR-0225,
    SR-0252). `--describe` prints the change-set form an assistant is given."""
    if args.describe:
        print(CHANGE_SET_FORMAT, end="")
        return OK
    if args.file is None and sys.stdin.isatty():
        return _err("apply needs a change-set FILE (- for stdin), or --describe")
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    return _apply_with(args, project)


def cmd_check(args) -> int:
    # With nothing borrowed, a deep strict check is a strict one (SR-0392).
    args.strict = args.strict or getattr(args, "deep_strict", False)
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    # The baseline serves transition legality (SR-0083) and tombstone permanence
    # (SR-0093), so it is read whether or not transitions are declared. A host
    # without git supplies it as a directory (SR-0210); where it cannot be read,
    # the result says which rules did not run (SR-0209).
    try:
        baseline = read_baseline(project, ref=args.base,
                                 base_dir=getattr(args, "base_dir", None))
    except ProjectError as e:
        return _err(str(e))
    note = baseline_note(project.schema, baseline)
    published = referenced_uids(project)  # None unless [docs] paths configured
    findings = validate(project, strict=args.strict, baseline=baseline.statuses,
                        published=published, restorable=baseline.restorable)
    if args.format == "json":
        print(json.dumps([f.to_dict() for f in findings], indent=2))
        if note:
            print(note, file=sys.stderr)
        return FINDINGS if any(f.severity == ERROR for f in findings) else OK

    for f in sorted(findings, key=lambda x: (x.severity != ERROR, x.uid)):
        print(f)
    sys.stdout.flush()
    errs = sum(1 for f in findings if f.severity == ERROR)
    warns = len(findings) - errs
    if not args.quiet:
        for line in check_summary(project):
            print(line, file=sys.stderr)
        # Part of the summary, not a finding (SR-0239): another project in the tree
        # is not this graph's defect, so naming it never moves the verdict.
        nested = nested_note(project)
        if nested:
            print(f"\n{nested}", file=sys.stderr)
    # Not a finding, so neither the findings nor the exit status move; printed
    # even when quiet, because it qualifies the result a quiet run still reports.
    if note:
        print(f"\n{note}", file=sys.stderr)
    tally = f"\n{errs} error(s), {warns} warning(s)"
    if not args.quiet and errs == 0:
        tally += "  — graph is sound" + (" (strict)" if args.strict else "")
    print(tally, file=sys.stderr)
    # Offered, never made unasked (SR-0386): a note after the result, which moves
    # neither the findings nor the exit status.
    built_note = _built_axis_note(project, args.path)
    if built_note:
        print(built_note, file=sys.stderr)
    return FINDINGS if any(f.severity == ERROR for f in findings) else OK


def _built_axis_note(project, path) -> str | None:
    """The line `tl check` ends with where `tl migrate` would turn on the built
    axis (SR-0386): it would bind the built role and date the items now in its
    statuses from history. None where there is nothing to turn on."""
    if not built_role_due(project.config):
        return None
    statuses = set(_BUILT_DEFAULT)
    held = sum(1 for i in project.items()
               if not i.is_deleted and i.status in statuses)
    return (f"also: `tl -C {_shown_path(path)} migrate` would record when work is "
            f"built — it binds the built role to {', '.join(_BUILT_DEFAULT)} and "
            f"dates the {held} item(s) in them from history (SR-0377, SR-0383)")


def cmd_query(args) -> int:
    """Parse, call :func:`throughline.validate.query_items`, render (SR-0225)."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    try:
        matched = query_items(project, args.expr, include_deleted=args.all)
    except FilterError as e:
        return _err(f"bad filter expression: {e}")

    if args.format == "json":
        print(json.dumps([it.to_dict() for it in matched], indent=2, default=str))
    else:
        for it in matched:
            title = f"  {it.title}" if it.title else ""
            print(f"{it.uid}  [{it.type}/{it.status}]{title}")
        sys.stdout.flush()
        print(f"\n{len(matched)} item(s)", file=sys.stderr)
    return OK


def _emit_dump(text: str, output: str | None) -> int:
    """Print the dump, or write it to ``output``, refused in one line where that
    file cannot be written (SR-0358)."""
    if not output:
        print(text)
        return OK
    try:
        Path(output).write_text(text + "\n", encoding="utf-8")
    except OSError as e:
        return _err(f"cannot write {output}: {e.strerror or e} — nothing was "
                    "written")
    print(f"wrote {output}", file=sys.stderr)
    return OK


def cmd_dump(args) -> int:
    """Export the whole project as one documented JSON structure (SR-0055).

    This is the sanctioned interchange surface for third-party tooling; the
    tool itself generates no presentation or exchange formats (NG-0005)."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    data = build_dump(project, _version())
    text = json.dumps(data, indent=2, default=str, sort_keys=False)
    return _emit_dump(text, args.output)


def _print_coverage(rules, fmt: str, scope: str = "") -> int:
    """Render a coverage report (SR-0052) as text or JSON."""
    if fmt == "json":
        print(json.dumps([r.to_dict() for r in rules], indent=2))
        return OK
    if not rules:
        print("this project declares no coverage rules ([[rules.coverage]])")
        return OK
    for r in rules:
        share = "nothing to cover" if r.percent is None else (
            f"{r.covered} of {r.matched} covered ({r.percent}%)")
        off = " — rule is off" if r.severity == OFF else ""
        print(f"#{r.number}  {r.filter or '(every item)'}  needs {r.needs}{off}")
        print(f"    {share}")
        if r.uncovered:
            print(f"    uncovered: {', '.join(r.uncovered)}")
    if scope:
        sys.stdout.flush()
        print(f"\n{scope}", file=sys.stderr)
    return OK


def cmd_coverage(args) -> int:
    """Report how far each coverage rule is met (SR-0052): parse, call
    :func:`throughline.validate.coverage_report`, render."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    try:
        rules = coverage_report(project)
    except FilterError as e:
        return _err(f"a coverage rule cannot be evaluated: {e}")
    return _print_coverage(rules, args.format)


def cmd_diff(args) -> int:
    """Report what changed between two states of the graph (SR-0037): parse, read
    each state, call :func:`throughline.views.graph_diff`, render. A state is a
    git revision (a tag, a commit, a branch) or, where none is named, the working
    tree."""
    def state(ref):
        if ref is None:
            return load_project(args.path), None
        return load_project_at_ref(
            args.path, ref, to=f"read the graph as it stood at {ref}: `tl diff` "
                               "compares git revisions")
    try:
        was, was_sha = state(args.frm)
        now, now_sha = state(args.to)
    except ProjectError as e:
        return _err(str(e))
    diff = graph_diff(was, now)
    if args.format == "json":
        print(json.dumps({"from": {"revision": args.frm, "commit": was_sha},
                          "to": {"revision": args.to, "commit": now_sha}, **diff},
                         indent=2, default=str))
        return OK

    def line(mark: str, it: dict) -> str:
        return f"{mark} {it['uid']}  [{it['type']}/{it['status']}] {it['title']}".rstrip()

    for it in diff["added"]:
        print(line("+", it))
    for it in diff["removed"]:
        print(line("-", it))
    for it in diff["modified"]:
        print(line("~", it))
        if it["fields"]:
            print(f"    changed: {', '.join(it['fields'])}")
        links = ([f"+{l['type']} {l['target']}" for l in it["links_added"]]
                 + [f"-{l['type']} {l['target']}" for l in it["links_removed"]])
        if links:
            print(f"    links: {', '.join(links)}")
    print(f"{args.frm} -> {args.to or 'the working tree'}: "
          f"{len(diff['added'])} added · {len(diff['removed'])} removed · "
          f"{len(diff['modified'])} modified")
    return OK


def cmd_shape(args) -> int:
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    shape = Index.build(project).link_shape()
    rows = sorted(shape.items(), key=lambda kv: (-kv[1], kv[0][1], kv[0][0]))

    if args.format == "json":
        print(json.dumps(
            [{"from": s, "link": lt, "to": t, "count": n}
             for (s, lt, t), n in rows], indent=2))
        return OK
    # Align every column so the arrows and counts read as a clean table.
    labels = [(s, f"-[{lt}]->", t or "<external>", n) for (s, lt, t), n in rows]
    sw = max((len(s) for s, _, _, _ in labels), default=0)
    aw = max((len(a) for _, a, _, _ in labels), default=0)
    dw = max((len(d) for _, _, d, _ in labels), default=0)
    for src, arrow, dst, n in labels:
        print(f"  {src:<{sw}}  {arrow:<{aw}}  {dst:<{dw}}  x{n}")
    sys.stdout.flush()
    print(f"\n{len(rows)} distinct link shape(s)", file=sys.stderr)
    return OK


def cmd_diagram(args) -> int:
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    idx = Index.build(project)
    blocks = []  # (heading, mermaid-source-or-None, empty-note)
    if args.kind in ("types", "both"):
        blocks.append(("Type model", diagram_types(idx),
                       "no links in the graph yet"))
    if args.kind in ("transitions", "both"):
        blocks.append(("Status transitions", diagram_transitions(project.schema),
                       "no [transitions] declared"))

    emitted = 0
    for heading, src, empty in blocks:
        if args.format == "markdown":
            print(f"### {heading}\n")
            print(f"```mermaid\n{src}\n```\n" if src else f"_{empty}_\n")
        elif src is not None:
            if emitted:
                print()
            print(src)
        else:
            print(f"%% {heading}: {empty}", file=sys.stderr)
        emitted += src is not None
    sys.stdout.flush()
    return OK


# ------------------------------------------------------ document injection

def _resolve_doc_paths(project, explicit: list[str]) -> list[Path]:
    """The Markdown files `tl docs` will inject into: the paths given on the
    command line, or — when none are given — the `[docs] paths` globs from the
    project config, resolved relative to the project root (SR-0094). Every matched
    file is returned regardless of whether it currently holds tl: markers: a
    marker-free document is a no-op when injected (its bytes are left unchanged),
    so a published document with nothing to inject is treated no differently from
    one full of markers — the same uniform set `referenced_uids` reasons over for
    publication coverage (SR-0096)."""
    root = Path(project.path)
    if explicit:
        return [Path(p) for p in explicit]
    out: list[Path] = []
    for pattern in project.schema.docs_paths:
        for p in sorted(root.glob(pattern)):
            if p.is_file():
                out.append(p)
    return out


def cmd_docs(args, resolver=None) -> int:
    """Render every configured document, then write them or report them stale
    (SR-0095, SR-0225). ``resolver`` is an optional target resolver (SR-0110): a
    composing front end supplies one so tl:matrix cells resolve over its union.
    """
    try:
        if args.at:
            project, _sha = load_project_at_ref(args.path, args.at)
        else:
            project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))

    if not args.file:
        missing = unmatched_patterns(project)
        if missing:
            # SR-0341: a configured document that is not there fails the gate and
            # stops the write, before anything is rendered.
            for pattern in missing:
                print(f"missing: no file matches '{pattern}' under [docs] paths",
                      file=sys.stderr)
            print(f"{len(missing)} configured document pattern(s) match nothing — "
                  "restore the document, or correct [docs] paths in "
                  "throughline.toml", file=sys.stderr)
            return FINDINGS
    if not document_paths(project, args.file):
        # In --check mode (the CI gate, SR-0095) an unconfigured project has no
        # documents to be stale, so the gate is inert and passes. In write mode a
        # caller who ran `tl docs` with nothing to inject wants to know.
        if args.check:
            return OK
        return _err("no documents to inject — pass a Markdown file, or configure "
                    "[docs] paths in throughline.toml")
    try:
        renders = inject_documents(project, args.file, resolver=resolver)
    except InjectError as e:
        return _err(str(e))
    except OSError as e:
        return _err(f"cannot read a document: {e}")

    pending = [r for r in renders if r.changed]
    if args.check:
        # Separate gate: write-then-diff. A drifted document fails CI; nothing is
        # rewritten. This is deliberately NOT part of `tl check` so routine checks
        # stay friction-free (SR-0095).
        for render in pending:
            print(f"stale: {render.path}", file=sys.stderr)
        if pending:
            print(f"{len(pending)} document(s) out of date — run `tl docs` to "
                  "regenerate", file=sys.stderr)
            return FINDINGS
        print("documents up to date")
        return OK
    for render in pending:
        render.path.write_text(render.rendered, encoding="utf-8")
        print(f"injected {render.path}")
    if not pending:
        print("documents already up to date")
    sys.stdout.flush()
    return OK



def cmd_doctor(args) -> int:
    """Which Python runs tl and how tl was installed (SR-0371). Reads no project."""
    from . import doctor
    print(doctor.render(doctor.report(doctor.Environment.running(), _version())))
    return 0


def cmd_context(args) -> int:
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uid = getattr(args, "uid", None)
    # With no UID the output stays byte-for-byte what it has always been (SR-0190),
    # so every existing caller and script sees no change.
    if uid is None:
        sys.stdout.write(_context_markdown(project))
        sys.stdout.flush()
        return OK
    if project.get(uid) is None:
        return _err(f"{uid} does not exist")
    view = Index.build(project).subgraph(uid)
    sys.stdout.write(f"{_context_markdown(project)}\n"
                     f"{context_item_section(project, view)}")
    sys.stdout.flush()
    return OK



def cmd_trace(args) -> int:
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uid = _resolve_uid(project, args.uid, "trace", "UID")
    if uid is None:
        return USAGE
    if project.get(uid) is None:
        return _err(f"{uid} does not exist")
    render_trace(project, uid, direction=args.direction, max_depth=args.depth or 0)
    return OK


def cmd_blast(args) -> int:
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uid = _resolve_uid(project, args.uid, "show the blast radius of", "UID")
    if uid is None:
        return USAGE
    if project.get(uid) is None:
        return _err(f"{uid} does not exist")
    return _print_blast(project, uid, uid, args.format)


def _print_blast(project, start: str, shown: str, fmt: str, display=None) -> int:
    """Print the blast radius of ``start`` in ``project`` (SR-0035): each dependent
    grouped by depth and, within a depth, by the type of the link that reached it.
    ``shown`` is the start as its reader named it and ``display`` turns a UID of
    ``project`` into the name a reader knows it by, for a graph whose items are
    held under other names than they are read by."""
    display = display or (lambda u: u)
    reached = sorted(Index.build(project).impact_reached(start),
                     key=lambda r: (r[1], r[2]))
    if fmt == "json":
        print(json.dumps([{"uid": display(dep), "depth": depth, "link": kind}
                          for dep, depth, kind in reached], indent=2))
        return OK
    print(f"{shown} — blast radius: {len(reached)} dependent item(s)")
    group = None
    for dep, depth, kind in reached:
        if (depth, kind) != group:
            group = (depth, kind)
            print(f"  depth {depth} · {kind}")
        it = project.get(dep)
        print(f"    {display(dep)}  [{it.type}/{it.status}] {it.title}".rstrip())
    return OK




def cmd_subgraph(args) -> int:
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uid = _resolve_uid(project, args.uid, "show the neighbourhood of", "UID")
    if uid is None:
        return USAGE
    if project.get(uid) is None:
        return _err(f"{uid} does not exist")
    types = set(args.link_type) if args.link_type else None
    view = Index.build(project).subgraph(uid, types, args.depth or 0)
    if args.format == "json":
        print(json.dumps(_subgraph_json(project, view), indent=2))
    else:
        render_subgraph(project, view)
    return OK




def _confirm(question: str) -> bool:
    """Ask a yes/no question on an interactive terminal, defaulting to no (SR-0195).

    A confirmation is not a prompt for a value, so it has no flag behind it and
    SR-0120's rule that a fully specified command is never prompted for one does
    not reach it: the whole point is to stop a command that already says everything
    it needs to say. Silence, EOF and anything unrecognised all decline — the
    default must never be the irreversible answer.
    """
    raw = _ask(f"{question} [y/N]: ")
    return raw is not None and raw.lower() in ("y", "yes")


_UNSEEN_CHANGE = (
    "{uid} has changed since {who} ratified it and this session cannot show you "
    "what changed — pass --accept-change to record a signature over a change "
    "accepted unseen, or run this on a terminal to see it first")


@dataclass
class _Signer:
    """Who is signing in this run: asked for once, however many items it names
    (SR-0199)."""
    by: str | None = None
    by_id: str | None = None
    role: str | None = None

    def resolve(self, args, schema) -> bool:
        """Ask for whatever the command line did not say; False when the person
        gave no answer. The name offered is the identity this repository already
        signs commits with (SR-0156), and is only ever a default. Where the project
        declares roles the identifier and role are asked for the same way
        (SR-0259)."""
        if self.by is not None:
            return True
        by = _resolve_value(args.by, "ratifier", "--by",
                            default=default_ratifier(args.path))
        if by is None:
            return False
        if schema.roles:
            self.by_id = _resolve_value(self.by_id, "signer identifier", "--by-id",
                                        default=default_identifier(args.path))
            if self.by_id is None:
                return False
            self.role = _resolve_value(self.role, "role", "--as",
                                       options=list(schema.roles))
            if self.role is None:
                return False
        self.by = by
        return True


def _show_and_ask(args, view, item, change, signer: _Signer) -> bool | None:
    """Put one item in front of the person at the terminal and ask them to sign it
    (SR-0195). True when they agree, False when they decline, None when they would
    not say who is signing. The one stop both ratify commands make, so a project
    that declares sources is asked as any other is (SR-0391).

    ``view`` is the graph the item is drawn from: the project itself, or the
    composed union as the composer names it, where a link into a borrowed item
    resolves to that item's title."""
    uid = item.uid
    # Ratifying is taking accountability, so the content comes before the
    # signature (UR-0029).
    _render_for_ratification(
        view, view.get(uid), emit=lambda line: print(line, file=sys.stderr))
    # Re-ratifying is taking accountability afresh, so what moved since the
    # last signature goes in the path of this one (SR-0167). Placed after the
    # item and immediately before the stop, because that is where a reader
    # is deciding. Painted as git would paint it: colour on a terminal, none
    # when the reader has asked for none (NO_COLOR, https://no-color.org).
    if change.stale:
        for line in render_change(
                change, ratifier=names(item) or None,
                columns=shutil.get_terminal_size((80, 24)).columns,
                colour=not os.environ.get("NO_COLOR")):
            print(line, file=sys.stderr)
        print("", file=sys.stderr)
    # Not asked who they are until the first item has been shown, so the reader
    # knows what they are being asked about while they are being asked (SR-0199).
    if not signer.resolve(args, view.schema):
        return None
    # The stop that makes the rendering more than decoration, asked whether
    # or not --by was supplied (SR-0195) — a fully specified command is
    # exactly how a bulk or habitual ratification is run, and display
    # without a stop is a warning that scrolled past. SR-0120 permits it:
    # confirming an act is not prompting for a value. Declining writes
    # nothing for this item and is not an error; the user was asked and
    # answered, and the run goes on to the next item (SR-0199).
    signing = signer.by + (f" as {signer.role}" if signer.role else "")
    question = (f"replace the ratifier recorded on {uid} with {signer.by}?"
                if args.replacing else f"ratify {uid} as {signing}?")
    if not _confirm(question):
        print(f"{uid} not ratified", file=sys.stderr)
        return False
    return True


def cmd_ratify(args) -> int:
    """Ratify one or more items (SR-0199). Every item named is checked before any
    is rendered or signed, so a run that cannot complete writes nothing; the
    ratifier is asked once; each item is then shown and confirmed on its own,
    because the signature is per item (UR-0029)."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uids = list(args.uids)
    if not uids:
        # A proposed item is the usual target, but ratify tolerates any item (the
        # grounding layer decides what it means), so the picker lists all live items.
        uid = _resolve_uid(project, None, "ratify", "UID")
        if uid is None:
            return USAGE
        uids = [uid]
    # Refuse before rendering anything or asking anyone (SR-0195), and for the
    # whole run before any item in it (SR-0199). The old order asked who was taking
    # accountability and only then discovered that nothing could be signed, which
    # taught that the prompt was a formality. The index is built once and handed to
    # ratify, so the question asked here and the writes below read the same graph.
    idx = Index.build(project)
    schema = project.schema
    role = getattr(args, "role", None)
    by_id = getattr(args, "by_id", None)
    items = []
    passed_over: list[str] = []
    for uid in uids:
        item = project.get(uid)
        if item is None:
            return _err(f"{uid} does not exist")
        obstacle = ratification_obstacle(schema, idx, item, replacing=args.replacing,
                                         by=args.by, by_id=by_id)
        if obstacle is not None:
            # One of several that this person has already signed, unchanged since,
            # is said and passed over (SR-0342); it is no reason to refuse the rest.
            own = None if len(uids) == 1 or args.replacing else own_signature_standing(
                schema, idx, item, by=args.by, by_id=by_id)
            if own is not None:
                passed_over.append(f"{uid} is already signed by {describe(own)} and "
                                   "has not changed since: left as it is")
                continue
            return _err(obstacle if len(uids) == 1
                        else f"{obstacle} — nothing in this run was ratified")
        items.append(item)
    for line in passed_over:
        print(line, file=sys.stderr)
    if not items:
        print("every item named is already signed and unchanged: nothing was signed",
              file=sys.stderr)
        return OK
    # Resolved once, before anything is shown, so the difference put in front of
    # the ratifier and the gate below are the same answer (SR-0165). Judged on the
    # latest signature; a person renewing their own is shown what moved since it.
    changes = {item.uid: change_since_ratification(project, item) for item in items}
    interactive = _interactive()
    if not interactive:
        for item in items:
            if changes[item.uid].stale and not args.accept_change:
                return _err(_UNSEEN_CHANGE.format(
                    uid=item.uid, who=names(item) or "a human"))
    # On a terminal nobody is asked who they are until the first item has been
    # shown (SR-0199). Non-interactively the identifier and role are not resolved
    # here: there is nothing to offer, and ratify's own refusals say exactly which
    # is missing; a session that names no ratifier is refused, not signed for.
    signer = _Signer(by_id=by_id, role=role)
    if not interactive:
        signer.by = _resolve_value(args.by, "ratifier", "--by",
                                   default=default_ratifier(args.path))
        if signer.by is None:
            return USAGE
    rc = OK
    changed: list = []                  # every item this run signs or marks
    said: list = []                     # (stream, line), said once all is written
    for item in items:
        uid = item.uid
        # Non-interactive runs render nothing: there is no reader to serve, and
        # output nobody reads is noise in CI.
        if interactive:
            agreed = _show_and_ask(args, project, item, changes[uid], signer)
            if agreed is None:
                return USAGE
            if not agreed:
                continue
        cascade = Cascade()
        try:
            item = ratify(project, uid, by=signer.by, index=idx, by_id=signer.by_id,
                          replacing=args.replacing, role=signer.role,
                          cascade=cascade)
        except (IdentityError, ProjectError, GroundingError, SchemaError) as e:
            # Nothing has been written (SR-0356): every item is signed in memory,
            # and the files are written together once the last one is.
            return _err(str(e) if not changed
                        else f"{e} — nothing in this run was ratified")
        changed.append(item)
        signed = latest(item)
        where = standing(item, schema)
        # "ratified" only when the item now counts as such (SR-0260); a signature
        # that leaves the item short of what its kind requires says so.
        if item.is_deleted:
            rc = _report_retirement(project, uid, signed, where, cascade,
                                    changed, said) or rc
        elif where.met:
            said.append((sys.stdout, f"{uid} ratified by {describe(signed)}"))
        else:
            said.append((sys.stdout, f"{uid} signed by {describe(signed)} — "
                         f"{where.describe()}; not yet ratified"))
    return _write_and_say(project, changed, said, rc)


def _write_and_say(project, changed: list, said: list, rc: int) -> int:
    """Write every item a run changed, or none (SR-0356), and only then say what
    was done: a line about an item that was not written would be untrue."""
    try:
        write_items(project, changed)
    except (OSError, ProjectError) as e:
        why = getattr(e, "strerror", None) or str(e)
        where = getattr(e, "filename", None)
        return _err(f"cannot write {where or 'the items'}: {why} — nothing was "
                    "written")
    for stream, line in said:
        if stream is sys.stderr:
            sys.stdout.flush()
        print(line, file=stream)
    return rc


def _report_retirement(project, uid: str, signed: dict, where, cascade: Cascade,
                       changed: list, said: list) -> int:
    """What ratifying a deletion did (SR-0269, SR-0270): the dependents the
    cascade marked suspect, added to ``changed`` for the caller to write with the
    tombstone, and the ones its lifecycle refused — reported as `tl invalidate`
    reports them, so a cascade that did not fully happen never reads as one that
    did (SR-0173). The lines are added to ``said``."""
    out, err = sys.stdout, sys.stderr
    if not where.met:
        said.append((out, f"{uid} deletion signed by {describe(signed)} — "
                     f"{where.describe()}; not yet retired"))
        return OK
    changed.extend(project.get(dep) for dep in cascade.marked)
    said.append((out, f"{uid} deletion ratified by {describe(signed)} — retired; "
                 f"{len(cascade.marked)} dependent(s) marked suspect"))
    said.extend((out, f"  {dep}") for dep in cascade.marked)
    if cascade.refused:
        said.append((err, f"{len(cascade.refused)} dependent(s) could not be "
                     "marked suspect:"))
        said.extend((err, f"  {r.uid}: {r.frm} -> {r.to} is not a declared "
                     "transition") for r in cascade.refused)
        said.append((err, "their grounding rests on an item that is now retired "
                     "and nothing records it; declare the move under [transitions] "
                     "to close the gap"))
        return FINDINGS
    return OK


def cmd_invalidate(args) -> int:
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    target = _resolve_uid(project, args.uid, "invalidate", "UID")
    if target is None:
        return USAGE
    try:
        result = invalidate(project, target, reason=args.reason or "")
    except (ProjectError, GroundingError, SchemaError) as e:
        return _err(str(e))
    try:
        write_items(project, [project.get(target),
                              *(project.get(uid) for uid in result.marked)])
    except OSError as e:
        return _err(f"cannot write {e.filename}: {e.strerror} — nothing was written")
    print(f"{target} invalidated; {len(result.marked)} dependent(s) marked suspect")
    for uid in result.marked:
        print(f"  {uid}")
    # A cascade that did not fully happen must not read as one that did (SR-0173).
    # These dependents have lost the ground they stood on and carry no flag saying
    # so, which is precisely the drift the mechanism exists to surface, so the run
    # reports them and does not exit clean.
    if result.refused:
        sys.stdout.flush()
        print(f"{len(result.refused)} dependent(s) could not be marked suspect:",
              file=sys.stderr)
        for r in result.refused:
            print(f"  {r.uid}: {r.frm} -> {r.to} is not a declared transition",
                  file=sys.stderr)
        print("their grounding rests on an item that is now invalid and nothing "
              "records it; declare the move under [transitions] to close the gap",
              file=sys.stderr)
        return FINDINGS
    return OK


def cmd_withdraw(args) -> int:
    """Withdraw the ratification of one or more items (SR-0197). The signature no
    longer stands; the item goes back to awaiting a human; who withdrew it, why,
    and whose signature it was are recorded. Content and dependents are untouched —
    this is not ``invalidate``."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uids = list(args.uids)
    if not uids:
        # One item through the picker on a terminal; a batch is named explicitly.
        uid = _resolve_uid(project, None, "withdraw the ratification of", "UID")
        if uid is None:
            return USAGE
        uids = [uid]
    # The reason is required, not optional: removing a signature is the quieter
    # attack on an accountability record, and a withdrawal that says why is what
    # makes it as accountable as the signature it removes. Asked once for the run.
    reason = _resolve_value(args.reason, "reason", "--reason")
    if reason is None:
        return USAGE
    by = _resolve_value(args.by, "withdrawer", "--by",
                        default=default_ratifier(args.path))
    if by is None:
        return USAGE
    # Confirmed on a terminal for the same reason ratify is (SR-0195): the act is
    # about people, and a fully specified command is how a batch is run.
    if _interactive() and not _confirm(
            f"withdraw the ratification of {', '.join(uids)} as {by}?"):
        print("not withdrawn", file=sys.stderr)
        return OK
    try:
        items = withdraw(project, uids, by=by, reason=reason,
                         by_id=getattr(args, "by_id", None),
                         of=getattr(args, "of", None))
    except IdentityError as e:
        return _err(str(e))
    except (ProjectError, GroundingError, SchemaError) as e:
        return _err(str(e))
    try:
        write_items(project, items)
    except OSError as e:
        return _err(f"cannot write {e.filename}: {e.strerror} — nothing was written")
    for item in items:
        whose = item.withdrawals[-1].get(W_OF)
        where = standing(item, project.schema)
        after = (f"still ratified, {where.describe()}" if where.met
                 else f"now '{item.status}', awaiting ratification")
        print(f"{item.uid}: ratification by {whose} withdrawn by {by}; {after}")
    return OK


def cmd_clarify(args) -> int:
    """Remove an item's ambiguity flag once someone judges the ambiguity resolved,
    recording who, why, and what check reported for the flag (SR-0213). Refused
    before anyone is asked for a reason or a name, as ratify refuses before it
    renders (SR-0195). It accepts nothing: a proposed item still awaits a human."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uid = _resolve_uid(project, args.uid, "clarify", "UID")
    if uid is None:
        return USAGE
    refusal = clarification_refusal(project, uid)
    if refusal is not None:
        return _err(refusal)
    reason = _resolve_value(args.reason, "reason", "--reason")
    if reason is None:
        return USAGE
    by = _resolve_value(args.by, "clarifier", "--by",
                        default=default_ratifier(args.path))
    if by is None:
        return USAGE
    try:
        item = clarify(project, uid, by=by, reason=reason)
    except (ProjectError, GroundingError, SchemaError) as e:
        return _err(str(e))
    write_item(item, project.register_of(uid))
    print(f"{uid}: ambiguity flag removed by {by}")
    return OK


def cmd_flag(args) -> int:
    """Flag an item as ambiguous, recording who flagged it and why (SR-0221).
    Refused before anyone is asked for a reason or a name, as ratify refuses before
    it renders (SR-0195). It takes nothing from the item: the wording stands until
    someone rewrites it, and the flag stands until someone clarifies it."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uid = _resolve_uid(project, args.uid, "flag", "UID")
    if uid is None:
        return USAGE
    refusal = flag_refusal(project, uid)
    if refusal is not None:
        return _err(refusal)
    reason = _resolve_value(args.reason, "reason", "--reason")
    if reason is None:
        return USAGE
    by = _resolve_value(args.by, "reviewer", "--by",
                        default=default_ratifier(args.path))
    if by is None:
        return USAGE
    try:
        item = flag(project, uid, by=by, reason=reason)
    except (ProjectError, GroundingError, SchemaError) as e:
        return _err(str(e))
    write_item(item, project.register_of(uid))
    print(f"{uid} flagged ambiguous by {by}")
    return OK


def cmd_adopt(args) -> int:
    """Record when the graph was laid over existing work, and mark that work built
    (SR-0381)."""
    from .built import AdoptError, adopt
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    try:
        when, marked, changed = adopt(project, args.uids, all_items=args.all,
                                      at=args.at, by=args.by)
    except (AdoptError, ValueError) as e:
        return _err(str(e))
    if changed:
        print(f"adopted: the graph was laid over existing work at {when}")
    for uid in marked:
        print(f"{uid}: built at {when} (existing work, awaiting acceptance)")
    if not changed and not marked:
        print(f"nothing to do: already adopted at {when}")
    return OK


def cmd_status(args) -> int:
    """The generic, transition-validated status verb (SR-0132). Every status
    move a project's [transitions] table permits is reachable through this
    operation, so no state change ever needs a hand-edited YAML file. The move
    is checked against the config and refused at the source when illegal, never
    written blindly."""
    try:
        project = load_project(args.path)
    except ProjectError as e:
        return _err(str(e))
    uid = _resolve_uid(project, args.uid, "change status", "UID")
    if uid is None:
        return USAGE
    item = project.get(uid)
    if item is None:
        return _err(f"{uid} does not exist")
    statuses = sorted(project.schema.statuses) if project.schema.statuses else None
    to = _resolve_value(args.status, "status", "status", options=statuses)
    if to is None:
        return USAGE
    if not project.schema.is_status(to):
        return _err(f"'{to}' is not a declared status")
    frm = item.status
    try:
        refuse_ratified_status(project.schema, to)
        set_status(project.schema, item, to, by=getattr(args, "by", None))
    except GroundingError as e:
        return _err(str(e))
    write_item(item, project.register_of(item.uid))
    print(f"{uid}: {frm} -> {to}")
    return OK


# ------------------------------------------------------------------------ parse


# ------------------------------------------------------------------------------
# Working a project that declares sources (SR-0230). Each union-aware command
# below composes the consumer with its sources and runs the same operation over
# the union; with no sources declared every one of them is the local command
# above, so a project that declares none is unchanged in every answer.
# ------------------------------------------------------------------------------


def _declared_sources(args):
    """Load the consumer and read its ``[[sources]]``: ``(consumer, sources)``, or
    ``(None, rc)`` when loading or parsing failed and the error is already reported."""
    try:
        consumer = load_project(args.path)
    except ProjectError as e:
        return None, _err(str(e))
    try:
        return consumer, parse_sources(consumer)
    except SourceError as e:
        return None, _err(str(e))


def _resolve_union(consumer, sources, root):
    """Resolve ``sources`` and fold them into ``consumer``: ``(resolution, union,
    None)``, or ``(None, None, rc)`` with the failure reported in the composer's own
    vocabulary (SR-0230, SR-0232)."""
    try:
        res = resolve_sources(sources, Path(root))
    except ResolverError as e:
        return None, None, _err(str(e))
    try:
        union = build_union(consumer, res.projects(), res.labels)
    except ComposeError as e:
        return None, None, _err(str(e))
    return res, union, None


def _composed_check(args) -> int:
    """Check the union (SR-0230): the unchanged validator over consumer plus sources,
    the seam deciding which findings the consumer sees, every finding in
    ``namespace:UID`` vocabulary, and the summary computed over the union."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_check(args)
    deep = getattr(args, "deep_strict", False)
    args.strict = args.strict or deep

    res, union, rc = _resolve_union(consumer, sources, args.path)
    if rc is not None:
        return rc

    # The consumer's own widening of the seam, read before anything is judged so a
    # misspelled rule name is refused rather than left silently never firing.
    try:
        extra_seam_rules = parse_seam(consumer)
    except SeamError as e:
        return _err(str(e))

    # Publication coverage is read over the union so a document may cite a
    # borrowed item, and by the same `[docs] paths` the consumer configured.
    published = referenced_uids(union.project)  # None unless [docs] paths configured
    # The baseline rules run over the consumer's own items exactly as a standalone
    # check runs them (SR-0209). Borrowed items are not in the baseline, so they are
    # never judged by it.
    try:
        baseline = read_baseline(consumer, ref=getattr(args, "base", "HEAD"),
                                 base_dir=getattr(args, "base_dir", None))
    except ProjectError as e:
        return _err(str(e))
    baseline_line = baseline_note(consumer.schema, baseline)
    findings = validate(union.project, strict=args.strict, baseline=baseline.statuses,
                        published=published, restorable=baseline.restorable)
    # Report against a borrowed item only what this consumer can act on, and let a
    # local item grounded through a source count as grounded, widened by any rule
    # the consumer declared under [seam]. The same index then serves the summary,
    # so the headline and the findings are walked over one graph.
    index = Index.build(union.project)
    findings, suppressed, rescued = apply_seam(
        findings, union, union.project.schema, index, extra_seam_rules
    )
    # The borrowed items the project relies on that no person has signed: findings
    # under --deep-strict (SR-0392), and otherwise a line saying they were passed
    # over (SR-0393). One the consumer's [seam] already reports is not said twice.
    already = {f.uid for f in findings if f.rule == "unratified"}
    unratified = unratified_reliance(union, union.project.schema)
    if deep:
        judged = {f.uid for f in unratified}
        findings = [f for f in findings
                    if f.rule != "unratified" or f.uid not in judged] + unratified
        passed_over = None
    else:
        passed_over = passed_over_note(
            union, [f for f in unratified if f.uid not in already])
    pattern = union.pattern()
    findings = [translate_finding(f, union, pattern) for f in findings]

    if getattr(args, "format", "text") == "json":
        print(json.dumps([f.to_dict() for f in findings], indent=2))
        for line in (baseline_line, passed_over):
            if line:
                print(line, file=sys.stderr)
        return FINDINGS if any(f.severity == ERROR for f in findings) else OK

    for f in sorted(findings, key=lambda x: (x.severity != ERROR, x.uid)):
        print(f)
    sys.stdout.flush()
    errs = sum(1 for f in findings if f.severity == ERROR)
    warns = len(findings) - errs
    if not getattr(args, "quiet", False):
        for line in composed_check_summary(union, index):
            print(line, file=sys.stderr)
        # Every bound namespace in bind order, a transitive one with the path that
        # carried it in, then what the walk folded or ignored.
        names = ", ".join(describe_binding(res, ns) for ns in res.resolved)
        print(f"\ntl check · {len(res.resolved)} source(s) composed: {names}",
              file=sys.stderr)
        for note in res.notices:
            print(f"  note: {note}", file=sys.stderr)
        # A project nested in this one that is composed as a path source was read
        # after all, so only the rest are named (SR-0239).
        nested = nested_note(consumer, read=[p.path for p in res.projects().values()])
        if nested:
            print(f"\n{nested}", file=sys.stderr)
    for line in (baseline_line, passed_over):
        if line:
            print(f"\n{line}", file=sys.stderr)
    tally = f"\n{errs} error(s), {warns} warning(s)"
    if not getattr(args, "quiet", False) and errs == 0:
        tally += "  — composed graph is sound" + (
            " (deep strict)" if deep else " (strict)" if args.strict else "")
    print(tally, file=sys.stderr)
    return FINDINGS if any(f.severity == ERROR for f in findings) else OK


def _query_dict(item) -> dict:
    """One matched item of the display view as data. The item already names itself
    as the composer does; what the dict adds is the owning source as its own field,
    so a consumer of the JSON reads provenance rather than parsing it back out of a
    UID."""
    d = item.to_dict()
    d["source"] = owning_source(item.uid)
    return d


def _composed_query(args) -> int:
    """List the items matching a filter over the composed union (throughline-compose
    SR-0037): a borrowed clause is findable and shown as ``namespace:UID``;
    ``--local`` narrows *which items are listed*, not which graph they are judged in
    (the filter's link predicates are evaluated over the union either way); and the
    count says which scope it answered over, in JSON mode too, on stderr."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_query(args)

    res, union, rc = _resolve_union(consumer, sources, args.path)
    if rc is not None:
        return rc

    view = union.displayed()
    live = [it for it in view.items() if args.all or not it.is_deleted]
    local = [it for it in live if not is_namespace_qualified(it.uid)]
    pool = local if args.local else live

    index = Index.build(view)
    try:
        matched = [it for it in pool
                   if eval_filter(it, args.expr, index, view.schema,
                                  view.filter_language)]
    except FilterError as e:
        return _err(f"bad filter expression: {e}")
    # Local UIDs are uppercase and namespaces lowercase, so sorting by the name the
    # composer reads lists their own items first, then groups each source together.
    matched.sort(key=lambda it: it.uid)

    if args.format == "json":
        print(json.dumps([_query_dict(it) for it in matched], indent=2, default=str))
    else:
        for it in matched:
            title = f"  {it.title}" if it.title else ""
            print(f"{it.uid}  [{it.type}/{it.status}]{title}")
        sys.stdout.flush()

    n_sources = len(res.resolved)
    if args.local:
        scope = (f"local only · {len(live) - len(local)} borrowed item(s) across "
                 f"{n_sources} source(s) not searched — drop --local to search them")
    else:
        borrowed = sum(1 for it in matched if is_namespace_qualified(it.uid))
        scope = (f"composed graph · {len(matched) - borrowed} local · "
                 f"{borrowed} borrowed from {n_sources} source(s)")
    print(f"\n{len(matched)} item(s) ({scope})", file=sys.stderr)
    return OK


def _composed_coverage(args) -> int:
    """The coverage report over the composed union (SR-0052, SR-0230): a rule's
    links are judged over the union, so a link from or to a borrowed item counts,
    and the items counted are the project's own, as the gate reports them."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_coverage(args)
    res, union, rc = _resolve_union(consumer, sources, args.path)
    if rc is not None:
        return rc
    view = union.displayed()
    try:
        rules = coverage_report(
            view, counts=lambda it: not is_namespace_qualified(it.uid))
    except FilterError as e:
        return _err(f"a coverage rule cannot be evaluated: {e}")
    return _print_coverage(
        rules, args.format,
        f"your own items, with links judged over {len(res.resolved)} composed "
        "source(s)")


def _composed_dump(args) -> int:
    """Export the composed graph as one JSON document (throughline-compose SR-0040):
    every link in the document resolves inside it, items read in ``namespace:UID``
    vocabulary and carry their owning source as a field, and a ``composition`` block
    states the scope that was answered over. ``--local`` narrows the document to the
    consumer's own items and records the narrowing in the document."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_dump(args)

    if args.local:
        # The project's own items need nothing from a source, so none is
        # resolved (SR-0345): an unreachable source does not stop this export.
        data = build_dump(consumer, _version())
        for item in data["items"]:
            item["source"] = None
        data["composition"] = dump_declared(sources, consumer)
    else:
        res, union, rc = _resolve_union(consumer, sources, args.path)
        if rc is not None:
            return rc
        view = union.displayed()
        data = build_dump(view, _version())
        for item in data["items"]:
            item["source"] = owning_source(item["uid"])
        data["composition"] = dump_composition(res, view, local=False)

    text = json.dumps(data, indent=2, default=str, sort_keys=False)
    return _emit_dump(text, args.output)


def _composed_docs(args) -> int:
    """Inject the consumer's documents, resolving tl:matrix target cells and the
    tl:sourced mirror over the union (SR-0110, SR-0235). Injection is over the
    *local* consumer project — counts, tables and rows are byte-identical to a
    standalone ``tl docs`` — but a namespace-qualified target renders the borrowed
    clause's own reference number, and a mirrored clause its full block."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_docs(args)

    try:
        res = resolve_sources(sources, Path(args.path))
    except ResolverError as e:
        return _err(str(e))
    return cmd_docs(args, resolver=UnionResolver(consumer, res.projects(), res.labels))


def _composed_trace(args) -> int:
    """Walk an item to its 'why' over the composed union (throughline-compose
    SR-0010, SR-0020): a link whose target is a borrowed clause resolves *into* that
    source, displayed in ``namespace:UID`` vocabulary with the clause's own type,
    status and title, and the walk stops at the source boundary."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_trace(args)

    uid = _resolve_uid(consumer, args.uid, "trace", "UID")
    if uid is None:
        return USAGE

    res, union, rc = _resolve_union(consumer, sources, args.path)
    if rc is not None:
        return rc

    project = union.project
    start = union_uid(union, uid)
    if project.get(start) is None:
        return _err(f"{uid} does not exist")

    # Show a borrowed clause but stop at the source boundary: a consumer item
    # expands into its links; a composed source clause is rendered in the source's
    # own vocabulary and its source-internal links are not walked.
    local_uids = {it.uid for it in consumer.items()}
    render_trace(project, start, direction=args.direction, max_depth=args.depth or 0,
                 uid_display=union.qualified, expand=lambda u: u in local_uids)
    return OK


def _composed_blast(args) -> int:
    """The blast radius over the composed union (SR-0230, SR-0035): what rests on
    an item, whichever graph it is in, so a consumer can ask what of its own
    depends on a clause it borrows. The whole union is walked: a consumer item may
    rest on a borrowed clause through another borrowed clause."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_blast(args)

    uid = _resolve_uid(consumer, args.uid, "show the blast radius of", "UID")
    if uid is None:
        return USAGE

    res, union, rc = _resolve_union(consumer, sources, args.path)
    if rc is not None:
        return rc

    start = union_uid(union, uid)
    if union.project.get(start) is None:
        return _err(f"{uid} does not exist")
    return _print_blast(union.project, start, uid, args.format,
                        display=union.qualified)


def _composed_subgraph(args) -> int:
    """The neighbourhood of one item over the composed union (throughline-compose
    SR-0041): both directed closures plus the links joining their members, in
    ``namespace:UID`` vocabulary. The item the composer *named* is always walked, so
    naming a borrowed clause answers which local items adopt it; everything reached
    from it that is borrowed is not walked in turn."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_subgraph(args)

    uid = _resolve_uid(consumer, args.uid, "show the neighbourhood of", "UID")
    if uid is None:
        return USAGE

    res, union, rc = _resolve_union(consumer, sources, args.path)
    if rc is not None:
        return rc

    project = union.project
    start = union_uid(union, uid)
    if project.get(start) is None:
        return _err(f"{uid} does not exist")

    local_uids = {it.uid for it in consumer.items()}
    types = set(args.link_type) if args.link_type else None
    view = Index.build(project).subgraph(start, types, args.depth or 0,
                                         expand=lambda u: u in local_uids)
    if args.format == "json":
        print(json.dumps(subgraph_json(project, view, union.qualified), indent=2))
    else:
        render_subgraph(project, view, uid_display=union.qualified)
    return OK


def _composed_ratify(args) -> int:
    """Ratify an item, handing the accountability gate the union as its grounding
    view (SR-0151): an item whose grounding chain reaches a root only *through* a
    composed source is no longer refused as orphaned. It is the identical act — same
    refusals, same fingerprint, same record — merely able to see further, and it
    signs the consumer's own item, never a borrowed one."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_ratify(args)

    # Several items in one run (SR-0199); the picker still offers one when none is
    # named.
    uids = list(args.uids)
    if not uids:
        uid = _resolve_uid(consumer, None, "ratify", "UID")
        if uid is None:
            return USAGE
        uids = [uid]
    for uid in uids:
        if consumer.get(uid) is None:  # fail before resolving sources over the network
            return _err(f"{uid} does not exist"
                        + (" — nothing in this run was ratified" if len(uids) > 1 else ""))
    # On a terminal nobody is asked who they are until the first item has been
    # shown (SR-0199). Without one, a run that names no ratifier is refused here,
    # before any source is resolved.
    interactive = _interactive()
    signer = _Signer(by_id=args.by_id, role=args.role)
    if not interactive:
        signer.by = _resolve_value(args.by, "ratifier", "--by",
                                   default=default_ratifier(args.path))
        if signer.by is None:
            return USAGE

    res, union, rc = _resolve_union(consumer, sources, args.path)
    if rc is not None:
        return rc

    # The union is built once for the run; every item is judged against the same
    # graph. The gate is asked for all of them before any is written, so a run that
    # cannot complete writes nothing.
    index = Index.build(union.project)
    replacing = args.replacing
    named, uids = uids, []
    passed_over: list[str] = []
    for uid in named:
        item = consumer.get(uid)
        obstacle = ratification_obstacle(consumer.schema, index, item,
                                         replacing=replacing, by=args.by,
                                         by_id=args.by_id)
        if obstacle is not None:
            # One of several that this person has already signed, unchanged since,
            # is said and passed over, as it is in a project with no sources
            # (SR-0342, SR-0363); it is no reason to refuse the rest.
            own = None if len(named) == 1 or replacing else own_signature_standing(
                consumer.schema, index, item, by=args.by, by_id=args.by_id)
            if own is not None:
                passed_over.append(f"{uid} is already signed by {describe(own)} and "
                                   "has not changed since: left as it is")
                continue
            return _err(obstacle + (" — nothing in this run was ratified"
                                    if len(named) > 1 else ""))
        uids.append(uid)
    for line in passed_over:
        print(line, file=sys.stderr)
    if not uids:
        print("every item named is already signed and unchanged: nothing was signed",
              file=sys.stderr)
        return OK
    # On a terminal every item is shown with whatever moved since its latest
    # signature (SR-0391, SR-0261), drawn from the union so that a link into a
    # borrowed item names it. Without one, only signed links that moved stop the
    # run (SR-0246): this command has always re-signed moved content there, and
    # tools built on it rely on that (SR-0242).
    if interactive:
        view = union.displayed()
    elif not args.accept_change:
        for uid in uids:
            item = consumer.get(uid)
            if links_moved(item, consumer.schema, latest(item)):
                return _err(_UNSEEN_CHANGE.format(
                    uid=uid, who=names(item) or "a human"))
    rc = OK
    changed: list = []
    said: list = []
    for uid in uids:
        if interactive:
            item = consumer.get(uid)
            agreed = _show_and_ask(args, view, item,
                                   change_since_ratification(consumer, item), signer)
            if agreed is None:
                return USAGE
            if not agreed:
                continue
        # The dependents a retirement marks are the consumer's own: a borrowed
        # item is never written (NG-0008), and the walk is made over the graph
        # the items are written to (SR-0270, SR-0363).
        cascade = Cascade()
        try:
            item = ratify(consumer, uid, signer.by, index=index, by_id=signer.by_id,
                          replacing=replacing, role=signer.role, cascade=cascade)
        except (IdentityError, GroundingError) as e:
            return _err(str(e) if not changed
                        else f"{e} — nothing in this run was ratified")
        changed.append(item)
        signed = latest(item)
        where = standing(item, consumer.schema)
        if item.is_deleted:
            rc = _report_retirement(consumer, uid, signed, where, cascade,
                                    changed, said) or rc
        elif where.met:
            said.append((sys.stdout, f"{uid} ratified by {describe(signed)}"))
        else:
            said.append((sys.stdout, f"{uid} signed by {describe(signed)} — "
                         f"{where.describe()}; not yet ratified"))
    return _write_and_say(consumer, changed, said, rc)


def _migrate_beneath(args) -> int:
    """Every graph beneath the given paths: listed (SR-0301), or migrated where it
    is safe to rewrite (SR-0302..SR-0304). Nothing is ever committed."""
    # A path that is not there holds no graphs, and its parent's are not the
    # ones asked for (SR-0368): refused before anything is searched.
    for given in args.beneath:
        if not Path(given).exists():
            return _err(f"--beneath {given}: no such file or directory")
    found = migrate_beneath.survey(args.beneath)
    behind = [f for f in found if f.behind]
    unmarked = [f for f in found if f.unmarked]
    holding = [f for f in found if f.due and not f.behind and not f.unmarked]
    if not args.apply:
        _print_behind(behind)
        _print_unmarked(unmarked)
        _print_holding(holding)
    _print_unmigratable(found)
    # Every format this Tool reads (SR-0346, SR-0385); the later ones only where
    # one is found, so a tree of graphs in the earlier language reads as it did.
    for version in range(EARLIER_FORMAT_VERSION, FORMAT_VERSION + 1):
        current = sum(1 for f in found if f.declared == version and not f.due)
        if current or version == EARLIER_FORMAT_VERSION:
            print(f"{current} graph(s) already at format version {version}"
                  + (" with nothing to migrate" if holding else ""))
    behind = behind + unmarked + holding
    if not args.apply:
        if behind:
            print("nothing was written — run again with --apply to migrate those "
                  "with no uncommitted changes and not in a linked worktree")
        untyped = {f.root: f.untyped for f in found if f.untyped}
        _print_untyped_beneath(untyped)
        return FINDINGS if untyped else OK

    outcomes = migrate_beneath.apply(behind)
    skipped = [o for o in outcomes if o.skipped]
    failed = [o for o in outcomes if o.failed]
    undone = [o for o in outcomes if o.undone]
    if skipped:
        print(f"skipped {len(skipped)} graph(s):")
        for o in skipped:
            print(f"  {o.found.root} — {o.skipped}")
    if failed:
        print(f"failed to migrate {len(failed)} graph(s):")
        for o in failed:
            print(f"  {o.found.root} — {o.failed}")
        # All of them or none (SR-0304): what this run had already migrated is
        # back as it stood, and the graphs after the failure were not reached.
        if undone:
            print(f"put back {len(undone)} graph(s) this run had migrated before "
                  "it, as they stood:")
            for o in undone:
                print(f"  {o.found.root}")
        print("nothing was migrated — mend the graph that failed, or migrate the "
              "others one at a time with `tl -C <graph> migrate`")
        return FINDINGS
    by_repo: dict[Path, int] = {}
    for o in outcomes:
        if o.migrated:
            by_repo[o.found.repository] = by_repo.get(o.found.repository, 0) + 1
    for repo, n in by_repo.items():
        print(f"migrated {n} graph(s) in {repo} to format version "
              f"{EARLIER_FORMAT_VERSION} — review with `git diff` and commit "
              "them there")
    if not by_repo:
        print("migrated nothing")
    # What each migrated graph now awaits (SR-0317): migrating signs nothing, so
    # the keeper is told where the signing is and how to do it.
    waiting = [(o.found.root, _awaiting_signature(o.found.root))
               for o in outcomes if o.migrated]
    waiting = [(root, uids) for root, uids in waiting if uids]
    if waiting:
        print(f"next: {sum(len(u) for _, u in waiting)} item(s) in "
              f"{len(waiting)} graph(s) await a person's signature, and "
              "`tl check --strict` fails there until each is signed — none was "
              "signed for you. In each graph, run")
        print('  tl-ratify -C <graph> --by "<your name>"   (pip install '
              "throughline-ratify), or `tl -C <graph> check` to list them:")
        for root, uids in waiting:
            print(f"  {root}  {len(uids)} item(s)")
    # What a migrated graph still holds untyped replaces what the survey read
    # (SR-0350); a graph not migrated is reported as the survey found it.
    untyped = {f.root: f.untyped for f in found if f.untyped}
    for o in outcomes:
        if o.migrated:
            untyped.pop(o.found.root, None)
            if o.untyped:
                untyped[o.found.root] = o.untyped
    _print_untyped_beneath(untyped)
    return FINDINGS if failed or untyped else OK


def _print_untyped_beneath(untyped: dict) -> None:
    """Each graph holding a register that declares no item type and that
    migration cannot type (SR-0350), with its prefixes."""
    if not untyped:
        return
    print(f"{len(untyped)} graph(s) hold a register that declares no item type, so "
          "`tl new` there is refused without --type — declare each with "
          "`tl -C <graph> register type <PREFIX> <type>` (SR-0350):")
    for root, prefixes in untyped.items():
        print(f"  {root}  {', '.join(prefixes)}")


def _print_unmarked(unmarked) -> None:
    """Graphs below the format version what they use needs: GQL filters (SR-0346),
    as tl 5.9 left a graph it moved, or a built role (SR-0385)."""
    if not unmarked:
        return
    print(f"{len(unmarked)} graph(s) below the format version their filters or "
          "their built role need, which `tl migrate` sets so that an older tl "
          "refuses them instead of misreading them:")
    for f in unmarked:
        print(f"  {f.root}  format {f.declared}")


def _print_holding(holding) -> None:
    """Graphs at the current format that still declare a status between proposal
    and signature (SR-0316): 5.0 retired them without a new format."""
    if not holding:
        return
    print(f"{len(holding)} graph(s) at format version {EARLIER_FORMAT_VERSION} that still "
          "hold a status between proposal and signature, which `tl migrate` retires "
          "(UR-0046):")
    for f in holding:
        print(f"  {f.root}  {', '.join(f.retires)}")


def _print_behind(behind) -> None:
    if not behind:
        print(f"no graph is below format version {EARLIER_FORMAT_VERSION}")
        return
    print(f"{len(behind)} graph(s) below format version {EARLIER_FORMAT_VERSION}:")
    groups: dict[Path | None, list] = {}
    for f in behind:
        groups.setdefault(f.repository, []).append(f)
    # By repository, so each owner's graphs read together; those outside any last.
    for repo, graphs in sorted(groups.items(),
                               key=lambda g: (g[0] is None, str(g[0]))):
        print(f"  {repo if repo is not None else '(not in a git repository)'}")
        for f in graphs:
            # Forward slashes, so a listing reads the same on every platform.
            where = f.root if repo is None else f.root.relative_to(repo).as_posix()
            print(f"    {where}  format {f.declared}")


def _print_unmigratable(found) -> None:
    unread = [f for f in found if f.error is not None]
    ahead = [f for f in found if f.ahead]
    if unread:
        print(f"{len(unread)} graph(s) whose configuration cannot be read:")
        for f in unread:
            print(f"  {f.root} — {f.error}")
    if ahead:
        print(f"{len(ahead)} graph(s) newer than this tl's format version "
              f"{FORMAT_VERSION} — upgrade tl to open them:")
        for f in ahead:
            print(f"  {f.root}  format {f.declared}")


def _composed_migrate(args) -> int:
    """Migrate the consumer, judging its ratification records over the union
    (SR-0153).

    The order is forced, not chosen: a project below the current major cannot be
    loaded at all, so its ``[[sources]]`` cannot be read and no union can be built
    until the upgrade has run. The standalone repair goes first and does the whole
    job it can do alone; only then is the union available to justify what it
    declined. The second pass is safe because the repair is idempotent (SR-0137): a
    bound record carries a fingerprint and never matches again, so the union pass
    can only add."""
    if getattr(args, "to_gql", False):
        return _migrate_filters(args)
    if getattr(args, "beneath", None) or getattr(args, "apply", False):
        # Over many graphs each is migrated alone (SR-0304): the -C project's
        # sources have nothing to say about them.
        return _migrate_alone(args)

    # Both passes or neither (SR-0355): what the first wrote is put back, and
    # what it would have reported is not said, where the second cannot be made.
    if not (Path(args.path) / CONFIG_NAME).is_file():
        return _migrate_alone(args)            # refused there: no project to walk
    try:
        snapshot = project_snapshot(Path(args.path))
    except OSError as e:
        return _err(f"cannot read the project at {args.path}: {e.strerror or e}")
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        rc = _migrate_alone(args)
    if rc not in (OK, FINDINGS):
        return rc

    def undo(code: int) -> int:
        snapshot.restore()
        print("tl: the migration was not finished, so the project was put back as "
              "it stood — nothing was migrated", file=sys.stderr)
        return code

    # The project is loadable from here — the repair has upgraded it if it needed
    # it. A register left untyped is a finding, not a failure (SR-0350): the
    # union's pass and the advice follow it all the same (SR-0366).
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return undo(sources)
    if sources:
        res, union, failed = _resolve_union(consumer, sources, args.path)
        if failed is not None:
            return undo(failed)
        try:
            bound = migrate_project(args.path,
                                    index=Index.build(union.project)).bound
        except ProjectError as e:
            _err(str(e))
            return undo(USAGE)
    sys.stdout.write(said.getvalue())
    if sources:
        # Reported separately: what distinguishes these records is *why* they
        # could be completed — the composition justified an item the consumer's
        # own graph could not.
        if bound:
            print(f"bound {len(bound)} further ratification record(s) whose item is "
                  "grounded through a composed source, and so could not be "
                  "justified by this graph alone:")
            for uid, stamp in bound.items():
                print(f"  {uid} = {stamp}")
    _advise_signing(args.path)
    if not sources:
        _advise_filters(args.path)
    return rc


def _composed_link(args) -> int:
    """Add a link, resolving a cross-source destination over the union (SR-0212): a
    link up into a borrowed clause is validated against the union (the clause is
    real, just not local), then stored, namespace-qualified exactly as typed, on the
    consumer's own item; the source is never written."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_link(args)

    src_uid = _resolve_uid(consumer, args.src, "link from (source)", "SRC")
    if src_uid is None:
        return USAGE
    dst_uid = _resolve_uid(consumer, args.dst, "link to (destination)", "DST")
    if dst_uid is None:
        return USAGE
    src = consumer.get(src_uid)
    if src is None:  # you may only link *from* one of your own items
        return _err(f"source {src_uid} does not exist")

    res, union, rc = _resolve_union(consumer, sources, args.path)
    if rc is not None:
        return rc

    dst = union.project.get(union_uid(union, dst_uid))
    if dst is None:
        return _err(f"target {dst_uid} does not exist")

    link_types = sorted(consumer.schema.link_types) if consumer.schema.link_types else None
    ltype = _resolve_value(args.type, "link type", "--type", options=link_types)
    if ltype is None:
        return USAGE
    view = union_view(union)
    try:
        if getattr(args, "retype", False):
            old_type = retype_link(consumer, src_uid, dst_uid, ltype,
                                   stamp=args.stamp, view=view)
            print(f"retyped {src_uid} {dst_uid}: --{old_type}--> is now --{ltype}-->"
                  + (" (stamped)" if args.stamp else ""))
            _say_signature_stale(args.path, src_uid)
            return OK
        outcome = add_link(consumer, src_uid, dst_uid, ltype, stamp=args.stamp,
                           view=view)
    except LinkError as e:
        return _err(str(e))
    if outcome == "restamped":
        print(f"restamped {src_uid} --{ltype}--> {dst_uid}")
    else:
        print(f"linked {src_uid} --{ltype}--> {dst_uid}"
              + (" (stamped)" if args.stamp else ""))
        _say_signature_stale(args.path, src_uid)
    return OK


def _composed_unlink(args) -> int:
    """Remove a link, judged over the union (SR-0211): an item grounded both locally
    and through a source is not refused a removal that leaves it grounded. The link
    is removed from the consumer's item; the source is never written."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_unlink(args)

    src_uid = _resolve_uid(consumer, args.src, "unlink from (source)", "SRC")
    if src_uid is None:
        return USAGE
    dst_uid = _resolve_uid(consumer, args.dst, "unlink to (destination)", "DST")
    if dst_uid is None:
        return USAGE
    res, union, rc = _resolve_union(consumer, sources, args.path)
    if rc is not None:
        return rc
    try:
        removed = remove_link(consumer, src_uid, dst_uid, args.type,
                              view=union_view(union))
    except LinkError as e:
        return _err(str(e))
    for ltype in removed:
        print(f"unlinked {src_uid} --{ltype}--> {dst_uid}")
    _say_signature_stale(args.path, src_uid)
    return OK


def _composed_new(args) -> int:
    """Create an item, resolving an explicit cross-source ``--ground`` target over
    the union (SR-0205): a grounding target naming a borrowed clause is validated
    against the union rather than the bare local graph, so an item can be grounded
    *into* a source at birth. The item is written to the consumer only. With no
    namespace-qualified ``--ground`` target this is the standalone command, so local
    grounding and the interactive picker keep its exact behaviour."""
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources

    # A --link target may name a borrowed item too (SR-0389), e.g. the
    # `meta:LT-0001` a link declaration goes via.
    qualified = [t for t in list(args.ground or [])
                 + [pair[0] for pair in (getattr(args, "link", None) or [])]
                 if is_namespace_qualified(t)]
    if not sources or not qualified:
        return cmd_new(args)  # nothing cross-source to resolve

    # The same creation asked for again (SR-0280) is honoured here as in cmd_new:
    # a namespaced --link target (SR-0389) must not drop the key silently.
    key = getattr(args, "key", None)
    if key is not None:
        try:
            check_key(key)
        except ValueError as e:
            return _err(str(e))
        held = keyed_item(consumer, key)
        if held is not None:
            print(f"exists {held.uid} -> {held._path} (key {key}) — nothing created")
            return OK

    res, union, rc = _resolve_union(consumer, sources, args.path)
    if rc is not None:
        return rc

    reg = consumer.registers.get(args.prefix)
    if reg is None:
        return _err(f"no register with prefix '{args.prefix}' (run `tl register new`)")
    if args.uid:
        try:
            pfx, _ = parse_uid(args.uid)
        except UidError as e:
            return _err(str(e))
        if pfx != args.prefix:
            return _err(f"--uid {args.uid} does not match prefix {args.prefix}")
        if consumer.get(args.uid) is not None:
            return _err(f"{args.uid} already exists")
        taken = number_refusal(reg, args.uid)
        if taken is not None:
            return _err(taken)
        uid = args.uid
    else:
        uid = next_uid(reg)

    # The birth is the one function `tl new` itself uses (SR-0205): the proposed
    # status for a machine origin, the author's attributes, the schema's defaults
    # and the type's normative flag. Only the cross-source grounding below differs.
    try:
        item_type = item_type_for(consumer, args.prefix, args.type)
        attrs = parse_attrs(consumer.schema, item_type, args.attr, command="new")
    except (GroundingError, UidError) as e:
        return _err(str(e))
    try:
        item = birth_item(consumer.schema, reg, uid, item_type=item_type,
                          title=args.title or "", text=args.text or "",
                          status=args.status, origin=args.origin, attrs=attrs)
    except GroundingError as e:
        return _err(str(e))

    # Explicit grounding is always honoured and never silently dropped (SR-0091): a
    # local target must exist locally, a namespace-qualified one in the union.
    # Every --link pair is made in the same write (SR-0389), checked (SR-0331)
    # and stamped (SR-0343) as a --ground link is.
    default_type = args.ground_type or "derives_from"
    named = list(args.ground or [])
    extra = [tuple(pair) for pair in (getattr(args, "link", None) or [])]
    try:
        wanted = birth_links(named, default_type, extra)
    except GroundingError as e:
        return _err(str(e))
    parents = []
    for i, (target, ltype) in enumerate(wanted):
        try:
            refuse_undeclared_link_type(consumer.schema, ltype)
        except GroundingError as e:
            return _err(str(e))
        parent = (union.project.get(union_uid(union, target))
                  if is_namespace_qualified(target) else consumer.get(target))
        if parent is None:
            noun = "grounding target" if i < len(named) else "link target"
            return _err(f"{noun} {target} does not exist")
        parents.append(parent)
    for (target, ltype), parent in zip(wanted, parents):
        item.links.append(Link(target=target, type=ltype,           # SR-0343
                               stamp=fingerprint(parent, consumer.schema)))
    item.key = key

    reg.items[uid] = item
    path = write_item(item, reg)
    print(f"created {uid} -> {path}")
    _say_birth_links(uid, [(t, default_type) for t in named], extra)
    return OK


def _composed_apply(args) -> int:
    """Carry out a change set over the union (SR-0212, SR-0252): an operation may
    link into a borrowed clause, judged against the union exactly as `tl link`
    judges it, and the set is written to the consumer's own items only."""
    if getattr(args, "describe", False):
        return cmd_apply(args)
    consumer, sources = _declared_sources(args)
    if consumer is None:
        return sources
    if not sources:
        return cmd_apply(args)
    res, union, rc = _resolve_union(consumer, sources, args.path)
    if rc is not None:
        return rc

    def find(target: str):
        if is_namespace_qualified(target):
            return union.project.get(union_uid(union, target))
        return consumer.get(target)

    return _apply_with(args, consumer, view=union_view(union), find=find)


def _composed_context(args) -> int:
    """Emit the brief, then the composition section and the live listing of every
    namespace this project's union binds (SR-0230). With no sources declared the
    brief stays the standalone brief plus a short note that composition is
    available but unused. Given a UID, the item section is computed over the
    *union*, so a borrowed clause is not printed as unresolved a few lines above
    the sentence that says composition resolves it."""
    import contextlib
    import io

    try:
        consumer = load_project(args.path)
        sources = parse_sources(consumer)
    except (ProjectError, SourceError):
        consumer, sources = None, []
    # A project that declares no sources gets the ordinary brief, byte for byte
    # (SR-0230): composition is described only where there is a composition.
    if not sources:
        return cmd_context(args)

    uid = getattr(args, "uid", None)
    try:
        res = resolve_sources(sources, Path(args.path))
    except ResolverError as e:
        return _err(str(e))
    # The standalone command renders the brief; when there is a union to answer
    # over, the item section is rendered here instead, so the standalone command is
    # never handed a UID it would answer locally.
    composed_section = None
    if uid is not None:
        try:
            union = build_union(consumer, res.projects(), res.labels)
        except ComposeError as e:
            return _err(str(e))
        start = union_uid(union, uid)
        if union.project.get(start) is None:
            return _err(f"{uid} does not exist")
        local_uids = {it.uid for it in consumer.items()}
        view = Index.build(union.project).subgraph(
            start, expand=lambda u: u in local_uids)
        composed_section = context_item_section(
            union.project, view, uid_display=union.qualified)
        args.uid = None

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cmd_context(args)
    sys.stdout.write(buf.getvalue())
    if rc != OK:
        return rc
    if composed_section is not None:
        sys.stdout.write("\n" + composed_section)
    sys.stdout.write("\n" + composition_brief(_ctx_union_commands()) + "\n"
                     + bound_section(res) + "\n")
    sys.stdout.flush()
    return OK


# Every command whose behaviour differs over the composed union, bound in one place
# to *both* the handler that makes it differ and the sentence the brief tells an
# agent about it (throughline-compose SR-0025). `main` dispatches through this table
# and the brief is rendered from it, so a command cannot be given union behaviour
# without also being described — the two cannot drift, because there is only one of
# them.
UNION_COMMANDS: dict[str, tuple] = {
    "apply": (
        _composed_apply,
        "carries out a change set over the union, so an operation may link into a "
        "borrowed clause; the set is written to your own items only."),
    "check": (
        _composed_check,
        "composes consumer + sources, validates the union with the unchanged "
        "validator, and reports every finding in `<namespace>:<UID>` vocabulary. "
        "`--deep-strict` also requires every borrowed item your own items rely on, "
        "and everything those rest on, to be ratified."),
    "coverage": (
        _composed_coverage,
        "reports each coverage rule over your own items, with the links a rule "
        "asks for judged over the union, so one from or to a borrowed clause "
        "counts."),
    "query": (
        _composed_query,
        "lists over the composed graph, so a borrowed clause is findable and is "
        "shown as `<namespace>:<UID>`; `--local` narrows to your own items, and "
        "either way the count says which scope it answered over. `ls` is an alias "
        "for it, and `--format json` carries each item's owning source as a field."),
    "dump": (
        _composed_dump,
        "exports the composed graph, so every link in the document resolves inside "
        "it; borrowed items read as `<namespace>:<UID>` and carry their owning "
        "source as a field, and a `composition` block states the scope — which "
        "sources at which pin, and how many items are your own. `--local` narrows "
        "the export to your own items and records that it did."),
    "docs": (
        _composed_docs,
        "a `tl:matrix` target cell pointing at a borrowed clause renders that "
        "clause's own reference number, and `tl:sourced` mirrors the borrowed "
        "clauses the selected items cite, in full."),
    "blast": (
        _composed_blast,
        "walks what rests on an item over the union, so the blast radius of a "
        "borrowed clause names your own items that depend on it, and every item "
        "reads as `<namespace>:<UID>`."),
    "trace": (
        _composed_trace,
        "a link into a borrowed clause is followed *into* the source (with its own "
        "type, status and title) instead of dead-ending at `(unresolved)`."),
    "subgraph": (
        _composed_subgraph,
        "an item's neighbourhood — both directions plus the links between its "
        "members — is built over the union, so cross-source edges are part of the "
        "answer. Naming a borrowed clause tells you which of *your* items adopt "
        "it; the walk then stops at the source boundary, as `trace` does."),
    "new": (
        _composed_new,
        "a `--ground` target naming a borrowed clause is validated against the "
        "union, so an item can be grounded *into* a source at birth. The item is "
        "written to your project only."),
    "link": (
        _composed_link,
        "a destination inside a source resolves over the union instead of being "
        "refused as unknown. The link is stored on *your* item, namespace-"
        "qualified exactly as typed; the source is never written."),
    "unlink": (
        _composed_unlink,
        "the refusal to leave an item ungrounded is judged over the union, so a "
        "link to a borrowed clause counts toward an item's grounding. The link is "
        "removed from *your* item only."),
    "ratify": (
        _composed_ratify,
        "the accountability gate judges your item against the union, so one "
        "grounded only *through* a source is no longer refused as orphaned. It is "
        "the identical act — same refusals, same fingerprint — merely able to see "
        "further, and it signs **your** item, never a borrowed one."),
    "migrate": (
        _composed_migrate,
        "the repair runs first and alone (a project below the current major "
        "cannot be loaded, so no union exists yet), then a second pass offers it "
        "the union so a record it declined as ungrounded can be completed."),
    "context": (
        _composed_context,
        "emits the brief unchanged, then this composition section and the "
        "live listing of every namespace your union binds, with the path that "
        "carried each in. `agentinfo` is an alias for it."),
}

# The spellings argparse records for an aliased union-aware command, mapped to the
# name the table holds it under. argparse records the spelling that was typed, so an
# alias would otherwise fall through to the local-only command, silently, for the
# one command whose whole complaint was silence.
CMD_ALIASES = {"ls": "query", "agentinfo": "context"}


def _ctx_union_commands() -> str:
    """The union-aware command section of the brief, rendered from the dispatch
    table rather than kept by hand."""
    return "\n".join([
        "## Union-aware commands",
        "",
        "These operate over the composed union rather than the bare local graph. "
        "With **no** `[[sources]]` declared every one of them is the ordinary "
        "command over the local graph:",
        "",
        *(f"- **`{name}`** — {note}"
          for name, (_, note) in sorted(UNION_COMMANDS.items())),
    ])


def composition_uncovered() -> list[str]:
    """Union-aware commands the brief would not describe. Empty by construction
    while the dispatch table is the only route to union behaviour; returned rather
    than raised so the test that gates it decides how to fail, and kept as a check
    because 'by construction' is a claim, not a guarantee."""
    rendered = _ctx_union_commands()
    return [name for name in UNION_COMMANDS if f"`{name}`" not in rendered]


def build_parser() -> argparse.ArgumentParser:
    """The command tree with this module's handlers attached. The tree itself lives
    in :mod:`throughline.parser`, which knows nothing about how a command runs
    (SR-0225); `args.func` is set here, as every front end that dispatches on it
    expects."""
    return _command_tree({name: obj for name, obj in globals().items()
                          if name.startswith("cmd_") and callable(obj)})


def _extend_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """The command-line additions composition makes (SR-0230, SR-0231): `agentinfo`
    as a second spelling of `context`, and `--local` on `query` and `dump`.

    Made here, by `main`, rather than in `build_parser`, because throughline-compose
    0.21.0 builds this parser and adds these same names itself; two owners of one
    subcommand or one option string refuse each other, and 3.11.0 shipped exactly
    that collision. Each addition is skipped where the name is already present, so
    the old package keeps working on this core until the next major release."""
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    if "agentinfo" not in sub.choices:
        ai = sub.add_parser(
            "agentinfo",
            help="alias for `context` — emit the agent brief (IDD + composition)")
        ai.set_defaults(func=cmd_context, cmd="context")
    for name, text in (
        ("query", "list only this project's own items, not the ones it borrows "
                  "through a source"),
        ("dump", "export only this project's own items, not the ones it borrows "
                 "through a source"),
    ):
        p = sub.choices[name]
        if not any("--local" in a.option_strings for a in p._actions):
            p.add_argument("--local", action="store_true", help=text)
    return parser


def main(argv: list[str] | None = None) -> int:
    force_utf8_io()
    parser = _extend_parser(build_parser())
    args = parser.parse_args(argv)
    # A union-aware command runs over the composed union when the project declares
    # sources and is the ordinary command when it declares none (SR-0230). argparse
    # records the spelling that was typed, so an alias is mapped to the name the
    # table holds it under.
    cmd = CMD_ALIASES.get(getattr(args, "cmd", None), getattr(args, "cmd", None))
    entry = UNION_COMMANDS.get(cmd)
    try:
        return entry[0](args) if entry else args.func(args)
    except KeyboardInterrupt:  # pragma: no cover
        return USAGE


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
