# Copyright (c) 2026 Henry J Grech-Cini
# SPDX-License-Identifier: Apache-2.0
"""A signed item whose status never moved is reported, and ratify settles it (SR-0387).

A merge that conflicts on an item's status beside another change can keep the
signature list, which merged cleanly, and take the proposing side's `proposed`.
The item then holds a signature that still matches it in a status a gate reads
as unsigned; check must say so, and ratify must not refuse it as already signed.
"""
from __future__ import annotations

from pathlib import Path

from throughline.grounding import ratification_obstacle, ratify
from throughline.graph import Index
from throughline.model import Item, Link, Project, Register
from throughline.validate import validate


# throughline's own lifecycle, in short.
_LIFECYCLE = {
    "status": {
        "values": ["proposed", "ratified", "implemented", "rejected", "suspect",
                   "deleted"],
        "roles": {"initial": "proposed", "proposed": "proposed",
                  "ratified": "ratified", "suspect": "suspect",
                  "invalidated": "rejected", "tombstone": "deleted"},
    },
    "transitions": {
        "proposed": ["ratified", "implemented", "rejected", "suspect", "deleted"],
        "ratified": ["implemented", "rejected", "suspect", "deleted"],
        "implemented": ["rejected", "suspect", "deleted"],
        "suspect": ["proposed", "ratified", "rejected", "deleted"],
        "rejected": ["deleted"],
    },
}


def _project(*items: Item, config: dict | None = None) -> Project:
    p = Project(path=Path("/tmp/none"), config={**_LIFECYCLE, **(config or {})})
    reg = Register(prefix="X", digits=4, reserved=[])
    for it in items:
        it._register_prefix = "X"
        reg.items[it.uid] = it
    p.registers["X"] = reg
    return p


def _signed_then_merged(config=None, status="proposed"):
    """X-0002 signed, then put back to ``status`` as a merge resolution would."""
    root = Item(uid="X-0001", type="intent", status="proposed")
    child = Item(uid="X-0002", type="system_requirement", status="proposed",
                 text="The Tool shall do the thing.",
                 links=[Link(target="X-0001", type="implements")])
    p = _project(root, child, config=config)
    ratify(p, "X-0002", "A Person")
    assert child.status == ("ratified" if p.schema.ratify_moves_status else "proposed")
    child.status = status
    return p, child


def _rules(p, uid="X-0002"):
    return [f.rule for f in validate(p) if f.uid == uid]


# tl: verifies SR-0387
def test_a_signed_item_left_proposed_is_reported():
    p, _ = _signed_then_merged()
    found = [f for f in validate(p) if f.rule == "signed-not-ratified"]
    assert [f.uid for f in found] == ["X-0002"]
    assert "tl ratify X-0002" in found[0].message
    assert "A Person" in found[0].message


# tl: verifies SR-0387
def test_ratify_settles_it_instead_of_refusing():
    p, child = _signed_then_merged()
    assert ratification_obstacle(p.schema, Index.build(p), child, by="A Person") is None
    ratify(p, "X-0002", "A Person")
    assert child.status == "ratified"
    assert len(child.ratifications) == 1
    assert "signed-not-ratified" not in _rules(p)


# tl: verifies SR-0387
def test_a_ratified_item_is_still_refused_as_already_signed():
    p, child = _signed_then_merged(status="ratified")
    assert "already" in ratification_obstacle(p.schema, Index.build(p), child, by="A Person")
    assert "signed-not-ratified" not in _rules(p)


# tl: verifies SR-0387
def test_suspect_is_excepted():
    p, _ = _signed_then_merged(status="suspect")
    assert "signed-not-ratified" not in _rules(p)


# tl: verifies SR-0387
def test_a_status_ratified_cannot_be_reached_from_is_not_reported():
    p, _ = _signed_then_merged(status="implemented")
    assert "signed-not-ratified" not in _rules(p)


# tl: verifies SR-0387
def test_a_stale_signature_is_the_stale_findings_to_report():
    p, child = _signed_then_merged()
    child.text = "The Tool shall do another thing."
    rules = _rules(p)
    assert "signed-not-ratified" not in rules
    assert "ratified-stale" in rules


# tl: verifies SR-0387
def test_silent_where_ratification_does_not_move_the_status():
    p, _ = _signed_then_merged(config={"ratify": {"moves_status": False}})
    assert "signed-not-ratified" not in _rules(p)


# tl: verifies SR-0387
def test_the_finding_can_be_switched_off():
    p, _ = _signed_then_merged(config={"rules": {"signed-not-ratified": "off"}})
    assert "signed-not-ratified" not in _rules(p)
