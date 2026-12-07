# Copyright (c) 2026 Henry J Grech-Cini
# SPDX-License-Identifier: Apache-2.0
"""An item grounded only through a borrowed item may be signed (SR-0388).

`tl check` ends a local item's grounding chain at a live borrowed item (SR-0347),
because whether the borrowed item is itself grounded is its own graph's finding.
`tl ratify` and the worklist asked :func:`reaches_root` alone over the same union,
so where the source's chain ends at a type the consumer does not count as a root —
groupsCraft's implementation graph over its groupware graph, whose requirements
rest on a ``source`` — the gate passed an item that ratify refused and every
review interface drew as ungrounded."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from throughline.cli import main as tl
from throughline.composition import compose
from throughline.graph import Index
from throughline.grounding import ratification_obstacle, reaches_ground, reaches_root
from throughline.seam import grounded_at_seam
from throughline.storage import load_project
from throughline.worklist import entry_for


@pytest.fixture
def consumer(consumer_dir: Path) -> Path:
    """The consumer without its link rules, so a requirement may implement a
    borrowed one and the only findings are the grounding ones, and with a
    proposed role, which the worklist sorts by."""
    toml = consumer_dir / "throughline.toml"
    text = re.sub(r"\[link_rules\]\n(?:\w.*\n)+", "", toml.read_text(encoding="utf-8"))
    toml.write_text(text.replace("[status.roles]\n", '[status.roles]\nproposed = "proposed"\n', 1),
                    encoding="utf-8")
    return consumer_dir


@pytest.fixture
def source(source_dir: Path) -> Path:
    """The toy source with its root re-typed to one the consumer does not hold a
    root: its requirements rest on a ``source``, the consumer's on an ``intent``."""
    toml = source_dir / "throughline.toml"
    toml.write_text(toml.read_text(encoding="utf-8")
                    .replace('root_types = ["intent"]', 'root_types = ["source"]')
                    .replace('delivery_roots = ["intent"]', 'delivery_roots = ["source"]'),
                    encoding="utf-8")
    item = source_dir / "intents" / "INT-0001.yml"
    item.write_text(item.read_text(encoding="utf-8")
                    .replace("type: intent", "type: source"), encoding="utf-8")
    return source_dir


def _sr(root: Path, uid: str, links: list[tuple[str, str]]) -> None:
    body = (f"uid: {uid}\ntype: system_requirement\nstatus: proposed\n"
            f"title: {uid} fixture clause\ntext: A clause of the consumer.\n"
            "links:\n" + "".join(f"- target: {t}\n  type: {k}\n" for t, k in links)
            + "attrs:\n  priority: must\n  origin: ai\n")
    (root / "system-requirements" / f"{uid}.yml").write_text(body, encoding="utf-8")


def _union(root: Path):
    union = compose(load_project(root)).union
    return union, union.project.schema, Index.build(union.project)


def test_the_fixture_reaches_no_consumer_root_through_the_source(consumer, source):
    """The case is real only if the borrowed chain ends at no root the consumer
    declares: otherwise reaches_root alone would ground it and prove nothing."""
    _sr(consumer, "SR-0002", [("toy:UR-0001", "implements")])
    union, schema, index = _union(consumer)

    assert not reaches_root(index, schema, "SR-0002")
    assert reaches_ground(index, schema, "SR-0002")


def test_an_item_grounded_only_through_a_borrowed_item_passes_the_gate(
        consumer, source, capsys):
    _sr(consumer, "SR-0002", [("toy:UR-0001", "implements")])
    capsys.readouterr()

    rc = tl(["-C", str(consumer), "check", "--base", ""])

    assert rc == 0
    assert not re.search(r"\sSR-0002\s+orphan\b", capsys.readouterr().out)


def test_ratify_signs_what_the_gate_grounds(consumer, source, capsys):
    """SR-0388: the composed ratify asks the gate's question, not a narrower one."""
    _sr(consumer, "SR-0002", [("toy:UR-0001", "implements")])
    union, schema, index = _union(consumer)
    assert ratification_obstacle(schema, index, union.project.get("SR-0002")) is None

    rc = tl(["-C", str(consumer), "ratify", "SR-0002", "--by", "tester"])

    assert rc == 0, capsys.readouterr().err
    assert load_project(consumer).get("SR-0002").status == "ratified"


def test_the_worklist_offers_it_for_signature(consumer, source):
    """SR-0388: a review interface draws what entry_for says over the union's
    index; it must not call ungrounded what the gate and ratify accept."""
    _sr(consumer, "SR-0002", [("toy:UR-0001", "implements")])
    _sr(consumer, "SR-0003", [("SR-0002", "derives_from")])   # one step further
    project = load_project(consumer)
    union, _schema, index = _union(consumer)

    for uid in ("SR-0002", "SR-0003"):
        e = entry_for(project, project.get(uid), index=index)
        assert e.grounded, uid
        assert e.concern != "ungrounded", uid
        assert e.obstacle is None and e.ratifiable, (uid, e.obstacle)
        assert grounded_at_seam(union, union.project.schema, index, uid)


def test_a_dead_borrowed_item_still_grounds_nothing(consumer, source, capsys):
    """SR-0347 holds: what the item rests on solely is rejected in its source, so
    gate, ratify and worklist all refuse it."""
    _sr(consumer, "SR-0002", [("toy:UR-0001", "implements")])
    assert tl(["-C", str(source), "status", "UR-0001", "rejected"]) == 0
    project = load_project(consumer)
    union, schema, index = _union(consumer)

    e = entry_for(project, project.get("SR-0002"), index=index)
    assert not e.grounded and e.concern == "ungrounded"
    assert "not grounded to a root" in (e.obstacle or "")
    assert not grounded_at_seam(union, schema, index, "SR-0002")

    capsys.readouterr()
    assert tl(["-C", str(consumer), "ratify", "SR-0002", "--by", "tester"]) == 2
    assert "SR-0002 is not grounded to a root" in capsys.readouterr().err


def test_only_a_borrowed_item_is_borrowed(consumer, source):
    """The item says it was borrowed; a project's own item never does, so a
    graph with no sources is judged exactly as before."""
    _sr(consumer, "SR-0002", [("toy:UR-0001", "implements")])
    union, _schema, _index = _union(consumer)

    borrowed = {it.uid for it in union.project.items() if it.is_borrowed}
    assert borrowed == {it.uid for it in union.project.items()
                        if union.qualified(it.uid) != it.uid}
    assert borrowed and not any(it.is_borrowed for it in load_project(consumer).items())
