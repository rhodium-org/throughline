# Copyright (c) 2026 Henry J Grech-Cini
# SPDX-License-Identifier: Apache-2.0
"""Validation pipeline (SR-0040..44). Each rule yields Findings
{rule, severity, uid, file, message}; `check` aggregates and sets the exit code.

Rule severities are configurable (SR-0041) via [rules] / [rules.<name>] in
throughline.toml; --strict promotes every warning to an error for CI.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from . import built
from .fingerprint import content_fingerprint, deletion_fingerprint, fingerprint
from .signed_links import describe_drift, link_drift, recorded_links
from .filters import FilterError, safe_eval
from .graph import Index
from .schema import kind_accepts
from .grounding import (AMBIGUOUS_ATTR, ambiguity_report, grounding_gap, is_flagged_ambiguous,
                        is_unserved, signed_status_unset)
from .signatures import (
    CONTENT, STAMP, W_BY, W_OF, W_REASON, counts, describe, files_moved, names, relevant,
    requirement_met, retired, signatures, signs_deletion, stale_entries, standing,
)
from .gql import evaluate as gql_evaluate
from .schema import (
    COVERAGE_NEEDS_RE, ERROR, GQL, OFF, PYTHON, WARNING, Schema, listed, shown,
)
from .storage import CONFIG_NAME, FORMAT_VERSION, STATUS_ROLES_MAJOR
from .uid import UID_RE, collisions


@dataclass
class Finding:
    rule: str
    severity: str
    uid: str
    file: str
    message: str

    def to_dict(self) -> dict:
        return {"rule": self.rule, "severity": self.severity, "uid": self.uid,
                "file": self.file, "message": self.message}

    def __str__(self) -> str:
        tag = "ERROR" if self.severity == ERROR else "warn "
        return f"[{tag}] {self.uid:<12} {self.rule:<16} {self.message}"


# severities a project may override under [rules] (rule_name = "error"|"warning"|"off")
_DEFAULT_SEVERITY = {
    "uid-grammar": ERROR, "uid-collision": ERROR, "prefix-collision": ERROR,
    "key-collision": ERROR,
    "uid-filename": ERROR,
    "malformed-link": ERROR,
    "schema": ERROR, "attribute-kind": ERROR, "unknown-key": ERROR, "empty-graph": ERROR,
    "empty-registers": WARNING,
    "dangling-link": ERROR, "deleted-link-target": ERROR, "refines-cycle": ERROR,
    "namespace-unresolved": ERROR,
    "grounding-cycle": ERROR, "orphan": ERROR, "unserved-root": ERROR,
    "bad-link-target": ERROR, "bad-status": ERROR, "bad-transition": ERROR,
    "bad-link-shape": ERROR, "tombstone-deleted": ERROR,
    "undeclared-vocabulary": ERROR,
    "no-status-roles": WARNING, "suspect-unreachable": WARNING,
    "suspect-link": WARNING, "unreviewed": WARNING, "unratified": WARNING,
    "ratified-stale": WARNING, "ratified-content-mismatch": ERROR,
    "signed-not-ratified": WARNING,
    "awaiting-signatures": WARNING, "awaiting-acceptance": WARNING,
    "ambiguous": WARNING, "coverage": WARNING, "vague-word": WARNING,
    "unpublished": WARNING, "normative-mismatch": WARNING,
    "register-type-mismatch": WARNING,
    "register-declared": ERROR, "attribute-declared": ERROR, "link-declared": ERROR,
    "undeclared": ERROR, "declaration": ERROR,
}
# `rule-filter` is deliberately absent above. Every rule there describes a
# judgement a project may reasonably make differently; a coverage rule that
# cannot be evaluated is not one of those. Silencing it would restore exactly the
# inert gate SR-0191 exists to expose, with nothing to tell it from a live one.

# Findings `--strict` leaves as warnings: existing work the graph was laid over
# awaits acceptance, and no one could have agreed it before it was built (SR-0380).
_KEPT_UNDER_STRICT = frozenset({"awaiting-acceptance"})


def _file(item) -> str:
    return str(item._path) if item._path else ""


def unsigned_because(item, schema) -> str:
    """What the ``unratified`` finding says of ``item``, which no person has signed.
    One wording for the gate over a project's own items (SR-0305) and for the
    borrowed items a deep strict check reports (SR-0392)."""
    origin = item.attrs.get("origin")
    roles = schema.status_roles or {}
    if item.withdrawals:
        # A withdrawn signature (SR-0197) is the one route out of the
        # ratified record that names its own cause, so the finding says
        # so rather than reading as an item that dodged the gate.
        last = item.withdrawals[-1]
        why = (f"had its ratification by "
               f"{last.get(W_OF, 'a human')} "
               f"withdrawn by {last.get(W_BY, 'someone')} "
               f"({last.get(W_REASON, 'no reason recorded')})"
               " — awaiting human ratification again")
    elif item.status == roles.get("proposed"):
        why = "awaiting human ratification"
    elif item.status == roles.get("ratified"):
        why = ("sits in the ratified status but names no ratifier — a status "
               "can be set directly; only `tl ratify` records who accepted it")
    elif built.is_built(item, schema):
        # Judged on the built role, not the status name (SR-0380).
        why = (f"is built ('{item.status}') and no person has signed it — "
               "built work lands only once agreed; `tl ratify` signs it "
               "where it stands")
    elif item.status == roles.get("initial"):
        why = (f"is still '{item.status}' and was never proposed for "
               "ratification — a machine-authored item is born proposed")
    elif origin in schema.ai_origins:
        why = (f"is '{item.status}', yet no human ever ratified it — it left "
               "the proposed status without passing the gate")
    else:
        why = (f"is '{item.status}' and no person has signed it — every item "
               "past the draft counts only once signed; `tl ratify` signs it "
               "where it stands")
    who = f"{origin}-origin item" if origin else "item"
    return f"{who} {why}"


def validate(project, strict: bool = False,
             baseline: dict[str, str] | None = None,
             published: set[str] | None = None,
             restorable: frozenset[str] | set[str] | None = None) -> list[Finding]:
    """``restorable`` names the items that were proposed deletions at the baseline
    (SR-0268): one of them standing in a live status now was restored, which the
    transition gate accepts — the item is back where the lifecycle last left it."""
    idx = Index.build(project)
    schema = project.schema
    out: list[Finding] = []
    restorable = frozenset(restorable or ())
    tombstone_status = schema.tombstone_status() or None   # optional vocabulary

    def add(rule, uid, file, msg):
        # Existing work awaiting acceptance stays a warning under --strict
        # (SR-0380): no one could have agreed it before it was built.
        sev = schema.rule_severity(rule, _DEFAULT_SEVERITY.get(rule, WARNING),
                                   strict and rule not in _KEPT_UNDER_STRICT)
        if sev != OFF:
            out.append(Finding(rule, sev, uid, file, msg))

    # No semantic status roles at all (SR-0136). From STATUS_ROLES_MAJOR every
    # operation that writes a status resolves it through a role, so a project
    # that declares no [status.roles] table has an inert `new`, `ratify`,
    # `invalidate` and `delete` — yet nothing else here would notice, and the
    # graph would be pronounced sound right up until someone reached for one of
    # them. The absent table is the signal: a project hand-authored at this major
    # from the template, or one that never met `tl migrate`. A table that IS
    # declared is left alone however little it binds — binding is per role, and a
    # vocabulary with no honest counterpart for a role is meant to omit it.
    declared_major = (project.config.get("project") or {}).get(
        "format_version", FORMAT_VERSION)
    if (isinstance(declared_major, int) and not isinstance(declared_major, bool)
            and declared_major >= STATUS_ROLES_MAJOR
            and (project.formed_config.get("status") or {}).get("roles") is None):
        add("no-status-roles", "", str(project.path / CONFIG_NAME),
            f"project is at format version {declared_major} but declares no "
            "[status.roles] — the statuses `tl new`, `ratify`, `invalidate` and "
            "`delete` write are resolved by role, so those operations (and "
            "tl-ratify) cannot run; run `tl migrate` to backfill the table")

    # A vocabulary the project never declares (SR-0185). An absent [status] values
    # or [links] types is not a neutral default: it makes SR-0081's membership rule
    # inert, so every typo and every stale status enters the graph unremarked while
    # check pronounces the graph sound — and a tool whose whole proposition is that
    # the rules are stated cannot treat 'no rule' as a passing state.
    #
    # Error by default, because a warning is the mechanism by which 'anything goes'
    # survives years of green builds. Configurable like every other rule, so a
    # project that genuinely wants an open vocabulary says so once in configuration,
    # where the choice is legible as a choice — rather than by omission, where
    # nobody can tell it from an oversight.
    #
    # The finding names what the graph already relies on, which is both the way out
    # and the shortest one: that list is what `tl migrate` writes, and declaring it
    # cannot invalidate anything now in the graph.
    for table, key, noun, cmd, relied in (
            ("status", "values", "status", "status", project.relied_on_statuses),
            ("links", "types", "link type", "linktype",
             project.relied_on_link_types)):
        if (project.formed_config.get(table) or {}).get(key) is not None:
            continue
        using = ", ".join(sorted(relied()))
        add("undeclared-vocabulary", "", str(project.path / CONFIG_NAME),
            f"[{table}] {key} is not declared, so every {noun} is legal here and "
            f"nothing validates the ones in use. This graph relies on {using} — "
            "`tl migrate` declares exactly that, or `tl schema "
            f"{cmd} declare …` declares the vocabulary you mean")

    # A lifecycle with no route to suspicion (SR-0174). Which statuses those are is
    # decided by Project.suspect_unreachable_statuses, because `tl migrate` repairs
    # exactly the ones reported here (SR-0188) and a second reading of "live" here
    # would let the gate and the repair drift apart. Reported per status because the
    # partial case is the one that deceives — a project whose ratified items cascade
    # while its proposed ones do not looks healthy from every angle except the one
    # that counts. `invalidate` can only report the gap once it is too late to matter.
    # The finding names its remedy, as the undeclared-vocabulary one above does and
    # for the same reason (SR-0188): `tl migrate` writes exactly what is reported
    # here, so a reader is never left to close the gap status by status by hand.
    for status in project.suspect_unreachable_statuses():
        suspect = schema.status_roles["suspect"]
        add("suspect-unreachable", "", str(project.path / CONFIG_NAME),
            f"no declared transition moves '{status}' to '{suspect}', so an "
            f"item in '{status}' can never be marked suspect — invalidating "
            "anything it grounds in will leave it unflagged; `tl migrate` adds "
            f"the route, or `tl schema transition allow {status} {suspect}` "
            "adds this one")

    # A run that discovered nothing validated nothing. Two causes, two rules:
    # no register manifest at all is a misconfiguration — manifests missing,
    # misnamed or unmigrated — and every rule below would pass vacuously,
    # reporting "sound" while nothing was validated, so it is an error
    # (SR-0146). Registers that exist but hold no items are the state a graph
    # is in between choosing its registers and authoring its first item, so
    # that is a warning, which --strict still raises to an error (SR-0194).
    if next(project.items(), None) is None:
        if not project.registers:
            add("empty-graph", "", str(project.path),
                "no items were discovered, so this check validated nothing: no "
                "register was found beneath this project — items are only loaded "
                "from a folder holding a .register.yml manifest; run `tl register "
                "new` to create one, or `tl migrate` if this project predates the "
                "current format")
        else:
            add("empty-registers", "", str(project.path),
                "no items were discovered, so this check validated nothing: its "
                "registers hold no items yet — run `tl new <PREFIX>` to author one")

    # Malformed structure tolerated at load time (SR-0134): a link entry that is
    # not a mapping or is missing its target would once have crashed the loader
    # with a raw KeyError. Surface each as a named finding with file and reason.
    for uid, file, msg in project.load_errors:
        add("malformed-link", uid, file, msg)

    # UID collisions across the whole project (SR-0006).
    for uid in collisions(project):
        add("uid-collision", uid, "", "UID appears in more than one item (merge collision)")

    # Keys held by more than one live item (SR-0280): the same creation asked for
    # twice could then find either, so neither answer is the item it made.
    holders: dict[str, list[str]] = {}
    for it in project.items():
        if it.key is not None and not it.is_deleted:
            holders.setdefault(it.key, []).append(it.uid)
    for key, uids in sorted(holders.items()):
        if len(uids) > 1:
            for uid in sorted(uids):
                add("key-collision", uid, _file(project.get(uid)),
                    f"key {key} is carried by {', '.join(sorted(uids))} — a key "
                    "names the one item a creation made (SR-0280)")

    # Prefix collisions (SR-0101): two register folders declaring the same prefix
    # overlap a UID namespace, and the loader silently keeps only one — so the
    # graph is missing items. Fail fast rather than corrupt identity (UR-0001).
    for prefix, dirs in project.prefix_conflicts.items():
        add("prefix-collision", prefix, dirs[-1],
            f"prefix '{prefix}' is declared by {len(dirs)} registers "
            f"({', '.join(dirs)}) — prefixes must be unique so UIDs stay unambiguous")

    # A tombstone is permanent (SR-0093): an item that was `deleted` at the
    # baseline but is now absent from the working tree means the record of a
    # retired UID has been erased — a bad merge or a stray `git rm`. The vanished
    # item never appears in project.items(), so catch it here off the baseline.
    if baseline is not None:
        for uid, prev in baseline.items():
            if prev == tombstone_status and project.get(uid) is None:
                add("tombstone-deleted", uid, "",
                    "tombstone erased: this UID was retired but its record is gone "
                    "(a UID's death record must never be removed)")

    ground_kinds = schema.ground_link_types
    cycle_types = ground_kinds | {"refines"}

    # A chain of refines links that comes back on itself is its own finding, with
    # a severity of its own (SR-0032): nothing is justified in a circle, one
    # refinement is merely said to refine itself. A circle through a grounding
    # link, alone or mixed with refines, is circular justification as before.
    refining = idx.refines_cycle({"refines"})
    if refining:
        add("refines-cycle", refining[0], _file(project.get(refining[0]) or _dummy()),
            "circular refines chain: " + " -> ".join(refining))
    cyc = idx.refines_cycle(ground_kinds if refining else cycle_types)
    if cyc:
        add("grounding-cycle", cyc[0], _file(project.get(cyc[0]) or _dummy()),
            "circular justification: " + " -> ".join(cyc))

    for item in project.items():
        # The file is named by the UID the item was authored under (SR-0249):
        # git sees a parallel-branch collision only because both branches add the
        # same path, so a file under another name collides silently. A tombstone
        # is a file like any other, so it is held to this too.
        if item._path is not None and \
                Path(item._path).name != f"{item.authored_uid}.yml":
            add("uid-filename", item.uid, _file(item),
                f"file is named {Path(item._path).name} but holds "
                f"{item.authored_uid} — rename it to {item.authored_uid}.yml, or "
                "a collision with another branch's item will go unseen at merge")
        # A tombstone that stands is dead scope and is held to nothing further;
        # one still proposed (SR-0267) is live scope and is held to everything a
        # live item is, so that an unsigned deletion changes nothing downstream.
        if retired(item, schema):
            continue
        f = _file(item)

        # UID grammar (SR-0002, doc 06 §11.1); filename agreement is above.
        if not UID_RE.match(item.uid):
            add("uid-grammar", item.uid, f, "UID does not match <PREFIX>-<NUMBER>")

        # Top-level keys are the reserved core fields (SR-0022); everything a
        # project defines belongs under `attrs` (SR-0020). Anything else is read
        # by nothing, so a misplaced key fails silently — `origin` at the top
        # level parses cleanly and exempts a machine-authored item from the
        # unratified gate (SR-0092). The value is still round-tripped, never
        # discarded; it is reported so the author learns it is inert (SR-0147).
        for key in sorted(item.extra):
            add("unknown-key", item.uid, f,
                f"unknown top-level key '{key}' is read by nothing — either a core "
                "field is misspelt, or it is a project attribute and belongs "
                "under `attrs`")

        # Status membership against the declared vocabulary (SR-0081).
        if not schema.is_status(item.status):
            add("bad-status", item.uid, f,
                f"status '{item.status}' is not in the project's status set")

        # Status transition legality vs the baseline (SR-0083). A missing
        # baseline entry means the item is new here — creation is not a move.
        if baseline is not None:
            prev = baseline.get(item.uid)
            # A proposed deletion restored (SR-0268) is not a lifecycle move: the
            # item is back where the lifecycle last left it.
            restored = (prev == tombstone_status and item.uid in restorable
                        and not item.is_deleted)
            # A status the project no longer declares was retired from the
            # vocabulary, in the configuration, not left by a move (SR-0314).
            if (prev is not None and prev != item.status and not restored
                    and schema.is_status(prev)
                    and not schema.allows_transition(prev, item.status)):
                add("bad-transition", item.uid, f,
                    f"status change '{prev}' -> '{item.status}' is not an "
                    "allowed transition")

        # Schema: required attrs + enum membership (SR-0023).
        for name, spec in schema.attrs_for(item.type).items():
            present = name in item.attrs and item.attrs[name] not in (None, "")
            if spec.required and not present:
                add("schema", item.uid, f, f"required attribute '{name}' missing")
            if present and spec.kind == "enum" and item.attrs[name] not in spec.values:
                add("schema", item.uid, f,
                    f"attribute '{name}' holds {shown(item.attrs[name])}, which is "
                    f"not one of {listed(spec.values)}")
            # The declared kind (SR-0282): a rule of its own, so a project upgrading
            # with values written under the old leniency can lower it alone.
            if present and not kind_accepts(spec.kind, item.attrs[name]):
                add("attribute-kind", item.uid, f,
                    f"attribute '{name}' is declared {spec.kind} but holds "
                    f"{shown(item.attrs[name])}")

        # Link integrity (SR-0032) + type legality (SR-0030).
        for link in item.links:
            if not schema.is_link_type(link.type):
                add("bad-link-target", item.uid, f, f"unknown link type '{link.type}'")
            external = is_external(link.target)
            namespaced = is_namespace_qualified(link.target)
            target = None if (external or namespaced) else project.get(link.target)
            # Endpoint-type shape vs [link_rules] (SR-0084). Target type is
            # unknown for external or missing targets, so only the source side
            # is checked there.
            dst_type = target.type if target is not None else None
            shape = schema.link_allowed(link.type, item.type, dst_type)
            if shape:
                add("bad-link-shape", item.uid, f, shape)
            if external:
                continue
            if namespaced:
                add("namespace-unresolved", item.uid, f,
                    f"'{link.target}' is a namespace-qualified reference the core cannot "
                    "resolve — run `tl check` in a project that declares its source")
                continue
            if target is None:
                add("dangling-link", item.uid, f, f"link target '{link.target}' does not exist")
            # Only once the tombstone stands (SR-0271): a link into a proposed
            # deletion is a link into live scope. The link is reported, never
            # removed — it is the evidence for the dependent's suspicion.
            elif retired(target, schema):
                add("deleted-link-target", item.uid, f, f"link target '{link.target}' is deleted")

        # Grounding coverage — the anti-avalanche core (upward). The predicate is
        # shared with the link operations, which refuse a change this would report
        # (SR-0211).
        # Not of a proposed deletion (SR-0267): deleting an orphan is the remedy
        # for it, and the remedy is what awaits a human. Its dependents keep their
        # grounding through it until it is retired.
        gap = None if item.is_deleted else grounding_gap(schema, idx, item)
        if gap is not None:
            add("orphan", item.uid, f, gap)

        # Downward coverage — every delivery root must be served (mirror).
        if not item.is_deleted and is_unserved(schema, idx, item):
            add("unserved-root", item.uid, f,
                f"{item.type} has nothing deriving from / mitigating it — unserved")

        # Provenance — nothing counts unsigned (UR-0046). Keyed on the ratification
        # RECORD rather than the status (SR-0149): a status says where an item sits,
        # not that a person accepted it, and setting the ratified status directly
        # names nobody — only the record `tl ratify` writes is evidence. Every item
        # past the draft is held to it whatever its origin (SR-0305); a draft is not
        # counted, except that a machine-authored one is reported for never having
        # been proposed. A terminal-status item is dead scope and needs no ratifier.
        origin = item.attrs.get("origin")
        if item.is_deleted:
            # A proposed deletion, whoever ran the command (SR-0267): the gate has
            # already passed over every tombstone that stands, so this one awaits
            # a human. Held to the same finding as a proposed item, because it is
            # one — the proposal is that the item go.
            record = item.deleted or {}
            held = relevant(item)
            if not held:
                was = f" — was '{record['from']}'" if record.get("from") else ""
                reason = f" ({record['reason']})" if record.get("reason") else ""
                add("unratified", item.uid, f,
                    f"deletion awaiting human ratification{was}{reason}")
            elif not stale_entries(item, schema):
                where = standing(item, schema)
                add("awaiting-signatures", item.uid, f,
                    f"deletion {where.describe()} — the signatures are recorded, "
                    "but the item does not yet count as retired")
        elif (not requirement_met(item, schema) and built.adopted(item, schema)
                and item.status not in schema.dead_statuses()):
            # Existing work the graph was laid over (SR-0380, SR-0381): built
            # before anyone could agree it, so it waits to be accepted, and the
            # gate a project lands work through does not refuse it.
            first = built.first_built_at(item)
            add("awaiting-acceptance", item.uid, f,
                f"was built by {first}, before the graph was laid over existing "
                f"work at {schema.adopted}, and awaits acceptance — `tl ratify "
                f"{item.uid}` accepts it, `tl invalidate` rejects it")
        elif (not signatures(item) and item.status not in schema.dead_statuses()
                and (counts(item, schema) or origin in schema.ai_origins)):
            add("unratified", item.uid, f, unsigned_because(item, schema))

        # Signatures that do not yet meet what the item's kind requires (SR-0260):
        # each is recorded, the status has not moved, and the item is reported
        # until the rest arrive. The same finding follows an item whose kind's
        # requirement was tightened after it was signed (SR-0264). Silent where
        # every signature is stale — that is the stale finding's to report — and
        # for a dead item.
        if (signatures(item) and item.status not in schema.dead_statuses()
                and not item.is_deleted):
            where = standing(item, schema)
            if not where.met and (where.held or not stale_entries(item, schema)):
                add("awaiting-signatures", item.uid, f,
                    f"{where.describe()} — the signatures are recorded, but the "
                    "item does not yet count as ratified")

        # tl: implements SR-0387
        # Signed, and the signature still holds, but the status never moved — what
        # a merge leaves when it keeps the signature list and takes the other
        # side's status. A gate keyed on the status reads it as unsigned.
        if signed_status_unset(schema, item):
            ratified = schema.status_role("ratified")
            add("signed-not-ratified", item.uid, f,
                f"signed by {names(item)} over its current content, but its status "
                f"is '{item.status}', not '{ratified}' — `tl ratify {item.uid} --by "
                "<who>` signs it again and settles the status")

        # The flag is the type's (SR-0201), so an item disagreeing with what its
        # type declares was written before the type declared it, or by hand.
        # Judged only where the type declares the key: a project that never did
        # is unchanged by upgrading, and opts in by declaring. Reported rather
        # than repaired here — `tl migrate` rewrites it (SR-0203) — and at warning
        # severity, so a project that has just opted in is not red before it can
        # run the repair.
        want = schema.declares_normative(item.type)
        if want is not None and item.normative != want:
            add("normative-mismatch", item.uid, f,
                f"normative: {str(item.normative).lower()} but type '{item.type}' "
                f"declares {str(want).lower()} — run `tl migrate` to repair")

        # An item of another type than its register declares (SR-0241) — most
        # often one `tl new` born as a requirement before a register could say
        # what it holds. A warning: a register is not required to be uniform.
        reg = project.register_of(item.uid)
        if reg is not None and reg.type and item.type != reg.type:
            add("register-type-mismatch", item.uid, f,
                f"type '{item.type}' but register '{reg.prefix}' holds "
                f"'{reg.type}' — fix the item's type:, or pass --type to `tl new`")

        # Publication coverage (SR-0096): a live normative item referenced by no
        # published document is scope that can justify itself but cannot reach
        # the reader. Inert (published is None) until [docs] paths are configured.
        # A terminal-status item (rejected — deleted is already skipped above) is
        # dead scope that need never reach a reader, so it is excluded, using the
        # same terminal set as the invalidate cascade so "live" means one thing.
        if (published is not None and item.normative
                and item.status not in schema.dead_statuses()
                and item.uid not in published):
            add("unpublished", item.uid, f,
                "normative item is referenced by no published document")

        # Quality — grounded but ambiguous is still not deliverable. The wording
        # is the one `tl clarify` records, so its record holds what the person
        # removing the flag was shown here (SR-0213).
        if is_flagged_ambiguous(item) and not item.is_deleted:
            add("ambiguous", item.uid, f, ambiguity_report(item))
        # Only true is a flag (SR-0329): anything else there is a value of the
        # wrong kind, said so, where it used to be read as a flag by truthiness.
        flag = item.attrs.get(AMBIGUOUS_ATTR)
        if (flag is not None and not isinstance(flag, bool)
                and schema.attr(item.type, AMBIGUOUS_ATTR) is None):
            add("attribute-kind", item.uid, f,
                f"attribute '{AMBIGUOUS_ATTR}' is a flag, true or false, but holds "
                f"{shown(flag)}")

        # Suspect links (SR-0034): stored stamp != target's current fingerprint.
        for link in item.links:
            if link.stamp is None or is_external(link.target):
                continue
            target = project.get(link.target)
            if target is None:
                continue
            if fingerprint(target, schema) != link.stamp:
                add("suspect-link", item.uid, f,
                    f"link to {link.target} ({link.type}) is suspect — target changed since last confirmed")

        # Review drift (SR-0038): reviewed fingerprint != current.
        if item.reviewed is not None and fingerprint(item, schema) != item.reviewed:
            add("unreviewed", item.uid, f, "content changed since last review")

        # Ratification drift (SR-0148), judged one signature at a time (SR-0261):
        # the words a human accepted have been rewritten since they accepted them,
        # so their signature now vouches for content nobody agreed to. A signature
        # taken before the stamp existed carries none and cannot be judged, so the
        # rule stays silent for it rather than accusing the whole back catalogue.
        # Every entry, not only the ones that name a signer: an entry naming
        # nobody is exactly the record something other than ratify left behind.
        for entry in item.ratifications:
            stamp = entry.get(STAMP)
            who = describe(entry)
            # A deletion signature is judged against the deletion record it was
            # taken over (SR-0269); a content signature a tombstone keeps as
            # history is judged against nothing — it is neither current nor stale.
            if signs_deletion(entry):
                content_moved = bool(stamp) and deletion_fingerprint(item) != stamp
            elif item.is_deleted:
                content_moved = False
            else:
                content_moved = bool(stamp) and fingerprint(item, schema) != stamp
            # Signed links (SR-0244): the links a human accepted with the item
            # have moved since. Silent where the project signs no link type, so
            # no graph gains this finding until it declares one (SR-0242).
            unheld, dropped = link_drift(item, schema, entry)
            if unheld or dropped:
                what = ("normative content and signed links" if content_moved
                        else "signed links")
                add("ratified-stale", item.uid, f,
                    f"{what} changed since {who} ratified it: it "
                    f"{describe_drift(unheld, dropped)} — re-ratify to accept the "
                    "item as it stands, or put it back")
            elif content_moved:
                add("ratified-stale", item.uid, f,
                    f"normative content changed since {who} ratified it — re-ratify "
                    "to accept the new wording, or revert it")
            # Named files (SR-0322): a file the item names no longer holds what
            # the signature was taken over. Silent for a signature that records
            # no files, which was taken before files were covered.
            if not item.is_deleted:
                for rel in files_moved(item, schema, entry):
                    add("ratified-stale", item.uid, f,
                        f"the file {rel} changed since {who} ratified it — "
                        "re-ratify to accept the file as it stands, or put it back")
            if stamp and recorded_links(entry) is None:
                add("ratified-content-mismatch", item.uid, f,
                    f"the links recorded on the signature by {who} are not a list "
                    "of type and target pairs, so they no longer show what was "
                    "signed — restore the record from version control, or ratify "
                    "the item again")

            # The recorded signed content (SR-0217): the Tool writes it so that it
            # reproduces the stamp beside it (SR-0215), so a record that does not
            # was edited by something else, or the Tool is at fault. Silent where
            # no content is recorded, so a graph gains this finding only once its
            # records carry it.
            content = entry.get(CONTENT)
            if content is not None and not stamp:
                add("ratified-content-mismatch", item.uid, f,
                    f"content is recorded on the signature by {who} but no ratification "
                    "stamp stands beside it, so it shows a signature that is not there — "
                    "restore the record from version control, or ratify the item "
                    "again, which rewrites both")
            elif (content is not None
                  and content_fingerprint(item.authored_uid, content) != stamp):
                add("ratified-content-mismatch", item.uid, f,
                    f"the content recorded on the signature by {who} does not "
                    "reproduce its stamp, so it no longer shows what was signed — "
                    "restore the record from version control, or ratify the item "
                    "again (`tl ratify`, or `tl withdraw` first where its content "
                    "has not moved)")

    out.extend(_coverage_rules(project, idx, strict))
    # A follower against its standard's declarations (SR-0287..SR-0293). Only its
    # own items: a borrowed item is its own graph's to answer for.
    for fault in getattr(project, "declaration_errors", None) or ():
        add("declaration", "", str(project.path / CONFIG_NAME), fault)
    from .declared import check as check_declared
    local = [it for it in project.items() if it._authored_uid is None]
    for found in check_declared(project, local):
        add(found.rule, found.uid, found.file, found.message)
    return out


def _coverage_rules(project, idx: Index, strict: bool) -> list[Finding]:
    """Declared coverage rules (SR-0042): items matching `filter` must have an
    incoming/outgoing link of a given type."""
    findings: list[Finding] = []
    schema = project.schema
    cfg_file = str(project.path / CONFIG_NAME)
    for pos, rule in enumerate(schema.coverage):
        needs = rule.get("needs", "")
        m = COVERAGE_NEEDS_RE.match(str(needs).strip())
        if not m:
            # Unreachable through a loaded project — Schema.from_config refuses a
            # rule this malformed (SR-0191). Reported rather than skipped so a
            # schema built by hand cannot reintroduce the silent inert rule.
            findings.append(Finding(
                "rule-filter", ERROR, "", cfg_file,
                f"[[rules.coverage]] #{pos + 1} has an unusable 'needs' clause "
                f"{shown(needs)}"))
            continue
        direction, ltype = m.group(1), m.group(2)
        sev = rule.get("severity", WARNING)
        if strict and sev == WARNING:
            sev = ERROR
        if sev == OFF:
            continue
        expr = rule.get("filter", "")
        for item in project.items():
            if retired(item, schema):
                continue
            try:
                matched = eval_filter(item, expr, idx, schema)
            except FilterError as e:
                # The rule cannot be enforced. Reported once, as an error, and the
                # rule abandoned: a filter that raises used to be read as 'matches
                # nothing', which left the gate asserting nothing while check
                # printed that the graph was sound (SR-0191).
                findings.append(Finding(
                    "rule-filter", ERROR, "", cfg_file,
                    f"[[rules.coverage]] #{pos + 1} ({needs}) could not be "
                    f"evaluated against {item.uid}: {e} — filter = {shown(expr)}"))
                break
            if not matched:
                continue
            links = (idx.in_links(item.uid, {ltype}) if direction == "incoming"
                     else idx.out_links(item.uid, {ltype}))
            if not links:
                findings.append(Finding("coverage", sev, item.uid, _file(item),
                                        f"needs {direction} '{ltype}' link ({needs})"))
    return findings


@dataclass(frozen=True)
class RuleCoverage:
    """How far one coverage rule is met (SR-0052): the items it applies to, and
    those among them that lack the link it asks for."""
    number: int                     # the rule's place among [[rules.coverage]], from 1
    filter: str
    needs: str
    severity: str
    matched: int
    uncovered: list[str]

    @property
    def covered(self) -> int:
        return self.matched - len(self.uncovered)

    @property
    def percent(self) -> float | None:
        """The share of matched items that are covered, to one decimal place, or
        ``None`` where the rule matches nothing: nothing to cover is not
        everything covered."""
        if not self.matched:
            return None
        return round(100 * self.covered / self.matched, 1)

    def to_dict(self) -> dict:
        return {"rule": self.number, "filter": self.filter, "needs": self.needs,
                "severity": self.severity, "matched": self.matched,
                "covered": self.covered, "percent": self.percent,
                "uncovered": list(self.uncovered)}


def coverage_report(project, index: Index | None = None, *,
                    counts=None) -> list[RuleCoverage]:
    """Each declared coverage rule with how far it is met (SR-0052): how many live
    items it applies to, how many of them carry the link it asks for, and the UIDs
    of those that do not, in UID order.

    It reads a rule as the gate does (SR-0042) — the same items, the same filter,
    the same links — so the UIDs it leaves uncovered are the ones `tl check`
    raises the ``coverage`` finding on. A rule switched off is still reported:
    the report says how the graph stands, not what the gate enforces. ``counts``
    narrows which items are counted, for a caller reporting over a wider graph
    than its own. Raises :class:`FilterError` for a rule whose filter cannot be
    evaluated, which the gate reports as ``rule-filter``."""
    idx = index if index is not None else Index.build(project)
    schema = project.schema
    out: list[RuleCoverage] = []
    for pos, rule in enumerate(schema.coverage, start=1):
        needs = str(rule.get("needs", "")).strip()
        m = COVERAGE_NEEDS_RE.match(needs)
        if not m:
            raise FilterError(f"[[rules.coverage]] #{pos} has an unusable 'needs' "
                              f"clause {shown(needs)}")
        direction, ltype = m.group(1), m.group(2)
        expr = rule.get("filter", "")
        matched = 0
        uncovered: list[str] = []
        for item in project.items():
            if retired(item, schema) or (counts is not None and not counts(item)):
                continue
            if not eval_filter(item, expr, idx, schema):
                continue
            matched += 1
            links = (idx.in_links(item.uid, {ltype}) if direction == "incoming"
                     else idx.out_links(item.uid, {ltype}))
            if not links:
                uncovered.append(item.uid)
        out.append(RuleCoverage(pos, expr, needs, rule.get("severity", WARNING),
                                matched, sorted(uncovered)))
    return out


class _LinkView:
    """The ``links`` value a filter sees (SR-0106): read-only predicates over an
    item's graph edges, called in the accessor style of ``attrs.get`` —
    ``links.outgoing('implements')``, ``links.to('SR-0045')``,
    ``links.incoming('verifies')``. A predicate with no type argument matches a
    link of any type. Outgoing edges are on the item itself; incoming edges need
    the project :class:`~throughline.graph.Index`, so an incoming predicate
    without one is a filter error rather than a silent false."""

    def __init__(self, item, idx: Index | None):
        self._item = item
        self._idx = idx

    def to(self, target: str) -> bool:
        return any(link.target == target for link in self._item.links)

    def outgoing(self, type: str | None = None) -> bool:
        return any(type is None or link.type == type for link in self._item.links)

    def incoming(self, type: str | None = None) -> bool:
        if self._idx is None:
            raise FilterError("incoming link predicates are unavailable in this context")
        types = None if type is None else {type}
        return bool(self._idx.in_links(self._item.uid, types))


def _filter_namespace(item, idx: Index | None = None, schema=None) -> dict:
    """The one set of names an SR-0045 filter can reference (grammar: SR-0104).
    Shared by coverage rules, the `query` CLI, and document injection so the
    language is identical in all three. The keys are exactly
    :data:`throughline.filters.FILTER_NAMES`, which is what the static check
    validates against; a test holds the two together."""
    return _Namespace(item, schema, {
        "type": item.type, "status": item.status, "register": item._register_prefix,
        "uid": item.uid, "derived": item.derived, "normative": item.normative,
        "title": item.title, "text": item.text, "rationale": item.rationale,
        "attrs": dict(item.attrs),  # e.g. attrs.get('priority') == 'must'
        "links": _LinkView(item, idx),  # e.g. links.outgoing('implements')
        "true": True, "false": False, "none": None,
    })


def _signers(item, schema) -> list[str]:
    """The name and the identifier of each person whose signature bears on the
    item as it stands, each once, in the order they signed."""
    out: list[str] = []
    for entry in relevant(item):
        for value in (entry.get("by"), entry.get("id")):
            if value and str(value) not in out:
                out.append(str(value))
    return out


# An item's standing as a filter reads it (SR-0335). Each is the judgement the
# gate makes, by the function the gate calls, so a filter and `tl check` cannot
# disagree about whether an item is signed.
_STANDING = {
    "signed": lambda item, schema: requirement_met(item, schema),
    "stale": lambda item, schema: bool(stale_entries(item, schema)),
    "retired": lambda item, schema: retired(item, schema),
    "reviewed": lambda item, schema: (item.reviewed is not None
                                      and fingerprint(item, schema) == item.reviewed),
    "signers": _signers,
    # Whether and when it was built, and when it was signed (SR-0382): the
    # judgements the strict gate makes on the built axis (SR-0380).
    "built": lambda item, schema: built.is_built(item, schema),
    "built_at": lambda item, schema: built.built_at(item, schema),
    "signed_at": lambda item, schema: built.signed_at(item),
    "adopted": lambda item, schema: built.adopted(item, schema),
}


class _Namespace(dict):
    """The names a filter reads, with an item's standing worked out only when a
    filter asks for it: judging a signature means fingerprinting the item, which
    most filters never need. Standing is judged against a schema, so a caller
    that gives none is refused the name, never answered false."""

    def __init__(self, item, schema, fields: dict):
        super().__init__(fields)
        self._item = item
        self._schema = schema
        for name in _STANDING:
            super().__setitem__(name, None)

    def __getitem__(self, name):
        work = _STANDING.get(name)
        if work is None:
            return super().__getitem__(name)
        if self._schema is None:
            raise FilterError(f"'{name}' is unavailable in this context: an item's "
                              "standing is judged against its project's schema")
        # A caller may hand over how to get the schema instead of the schema, so
        # a filter that asks for no standing never has one formed for it.
        schema = self._schema() if callable(self._schema) else self._schema
        return work(self._item, schema)


def eval_filter(item, expr: str, idx: Index | None = None, schema=None,
                language: str | None = None) -> bool:
    """Evaluate an SR-0045 boolean filter against one item. Raises FilterError
    on a malformed expression so user-facing callers can report it. Project
    files are untrusted input, so the expression is walked by a constrained
    parser rather than passed to eval (SR-0103, NFR-0022). ``idx`` supplies the
    link graph so incoming link predicates (SR-0106) can be answered, and
    ``schema`` the project's schema, or a function that returns it, so the item's
    standing (SR-0335) can be."""
    if not expr or not expr.strip():
        return True
    # The language is the project's, never told from the filter's own text
    # (SR-0337). Given a schema and no language, the schema's; given neither, the
    # earlier language, as before the key existed.
    if language is None:
        language = schema.filter_language if isinstance(schema, Schema) else PYTHON
    if language == GQL:
        return gql_evaluate(expr, item, idx, schema) is True
    return bool(safe_eval(expr, _filter_namespace(item, idx, schema)))


def query_items(project, expr: str | None = None, *, include_deleted: bool = False,
                index=None) -> list:
    """The project's items matching ``expr`` (SR-0045, SR-0079), in UID order.

    The grammar is the one documents and coverage rules use, so a program
    embedding the Tool selects items exactly as a document does. An absent
    expression matches everything, and a deleted item is left out unless asked
    for. Raises :class:`FilterError` for an expression the grammar cannot accept;
    it never falls back to evaluating it (SR-0103)."""
    candidates = [it for it in project.items()
                  if include_deleted or not retired(it, project.schema)]
    if expr:
        idx = index if index is not None else Index.build(project)
        candidates = [it for it in candidates
                      if eval_filter(it, expr, idx, project.schema,
                                     project.filter_language)]
    return sorted(candidates, key=lambda it: it.uid)


def is_external(target: str) -> bool:
    """True if a link target is a free external reference — a URL, a repository path,
    or an anchor (SR-0031) — that the graph deliberately leaves opaque. Public so a
    library consumer classifies targets exactly as the core does (SR-0108)."""
    return "://" in target or "/" in target or "#" in target


# A namespace-qualified reference (SR-0107): a namespace name, a colon, and an
# otherwise-valid UID (e.g. ``gds:SR-0001``). This is the composition syntax the core
# cannot resolve. URLs are excluded by is_external running first (their ``://`` and
# ``/`` are caught there); this pattern requires the tail to be a bare UID, so a scheme
# like ``https:`` — whose tail begins ``//`` — never matches.
_NAMESPACE_REF_RE = re.compile(r"^[a-z][a-z0-9_-]*:[A-Z][A-Z0-9]{1,15}-[0-9]+$")


def is_namespace_qualified(target: str) -> bool:
    """True if a link target is a ``<namespace>:<UID>`` reference (SR-0107) — the
    composition syntax the core cannot resolve. Public so a composer recognises it
    from the core's own rule rather than a copied grammar (SR-0108)."""
    return bool(_NAMESPACE_REF_RE.match(target))


class _dummy:
    _path = None
