# Copyright (c) 2026 Henry J Grech-Cini
# SPDX-License-Identifier: Apache-2.0
"""`tl new --link TARGET TYPE` makes every typed link an item needs in one write,
so a link or type declaration is born complete (SR-0389, issue 190).

Before it, `tl new LINK --ground REG-0003 --ground-type from` wrote a declaration
with only its `from` link. Loading stays strict (SR-0390 was rejected), so until
its `to` and `via` links were added tl loaded none of the graph's declarations:
with a coverage rule every command exited 2, and without one attributes stopped
being coerced. These tests build the small standard and follower graphs of
test_declared."""
from __future__ import annotations

from pathlib import Path

import yaml

from test_declared import B, STATUS, follower, item, standard, write
from throughline.cli import main
from throughline.fingerprint import fingerprint
from throughline.storage import load_project

# A coverage rule needing a link type only an item declares: while any
# declaration is faulty, the graph does not load at all (issue 190, case A).
VERIFIES = [item("LT-0001", "link_type", name="verifies", grounds=True,
                 scope="this-graph")]
COVERAGE = ('[[rules.coverage]]\nfilter = "type == \'slide\'"\n'
            'needs = "incoming:verifies"\nseverity = "warning"\n')


# test_declared's standard types, to which a test adds a Flag.
STANDARD_TYPES = [
    item("TYPE-0001", "type", [("has_type", B["string"])]),
    item("TYPE-0002", "type", [("has_type", B["string"])],
         pattern="^[0-9]{4}-(0[1-9]|1[0-2])$"),
    item("TYPE-0003", "type", [("has_type", B["int"])], min=1),
    item("TYPE-0004", "type", [("has_type", B["date"])]),
    item("TYPE-0005", "type", [("has_type", B["float"])], min=0),
]


def covered_standard(tmp: Path) -> Path:
    return standard(tmp, lts=VERIFIES, toml_extra=COVERAGE)


def tl(root: Path, *args: str) -> int:
    return main(["-C", str(root), *args])


def read(root: Path, folder: str, uid: str) -> dict:
    return yaml.safe_load((root / folder / f"{uid}.yml").read_text(encoding="utf-8"))


def links_of(data: dict) -> list[tuple[str, str]]:
    return [(ln["target"], ln["type"]) for ln in data["links"]]


def assert_stamped(root: Path, data: dict) -> None:
    """Every link carries its target's fingerprint, as `tl link --stamp` records
    one (SR-0343, SR-0389); a namespaced target is fingerprinted where it lives,
    under the creating graph's schema."""
    project = load_project(root)
    metas = load_project(root.parent / "meta")
    for ln in data["links"]:
        ns, _, uid = ln["target"].rpartition(":")
        target = metas.get(uid) if ns == "meta" else project.get(uid)
        assert target is not None, ln
        assert ln["stamp"] == fingerprint(target, project.schema), ln


def test_a_link_declaration_born_complete_loads_and_checks_clean(tmp_path, capsys):
    """SR-0389: one `tl new --link ... --link ...` command, with a namespaced
    `via` target read whole, creates a declaration the graph loads, under a
    coverage rule, and checks clean; its Flag attribute is coerced."""
    std = covered_standard(tmp_path)
    assert tl(std, "new", "LINK", "--link", "REG-0003", "from",
              "--link", "meta:LT-0001", "via",
              "--attr", "outside=true", "--attr", "min=1", "--no-interactive") == 0
    out = capsys.readouterr().out
    assert "linked: LINK-0003 --via--> meta:LT-0001" in out

    data = read(std, "links", "LINK-0003")
    assert links_of(data) == [("REG-0003", "from"), ("meta:LT-0001", "via")]
    assert data["attrs"]["outside"] is True and data["attrs"]["min"] == 1
    assert_stamped(std, data)

    load_project(std)                      # the declaration is complete
    assert tl(std, "check") == 0
    # The commands that would finish a declaration still run (issue 190, A).
    assert tl(std, "amend", "LINK-0003", "--attr", "max=2") == 0
    assert read(std, "links", "LINK-0003")["attrs"]["max"] == 2


def test_a_follower_declaration_born_complete_keeps_its_attributes_coerced(tmp_path):
    """SR-0389: a follower declaring its own register, Flag attribute and link
    creates the link declaration complete in one command, so its declarations
    keep loading: the Flag declared by item is coerced on the next item, where
    it was stored as the string 'true' (issue 190, B), and the declaration's own
    Flag is coerced too."""
    flag = item("TYPE-0006", "type", [("has_type", B["bool"])])
    standard(tmp_path, types=STANDARD_TYPES + [flag])
    extra = {
        "registers": ("REG", "register", [
            item("REG-0001", "register", prefix="QST", dir="questions",
                 holds="question", scope="this-graph")]),
        "attributes": ("ATTR", "attribute", [
            item("ATTR-0001", "attribute", [("belongs_to", "REG-0001"),
                                            ("has_type", "presentation:TYPE-0006")],
                 name="urgent", scope="this-graph")]),
        "links": ("LINK", "link", []),
        "questions": ("QST", "question", []),
    }
    fol = follower(tmp_path, extra=extra)
    assert tl(fol, "new", "LINK", "--link", "REG-0001", "from",
              "--link", "presentation:REG-0003", "to",
              "--link", "meta:LT-0001", "via",
              "--attr", "scope=this-graph", "--attr", "outside=false",
              "--no-interactive") == 0
    data = read(fol, "links", "LINK-0001")
    assert links_of(data) == [("REG-0001", "from"), ("presentation:REG-0003", "to"),
                              ("meta:LT-0001", "via")]
    assert data["attrs"]["outside"] is False
    assert all(ln["stamp"].startswith("sha256:") for ln in data["links"])

    assert tl(fol, "new", "QST", "--link", "SLD-0001", "derives_from",
              "--attr", "urgent=true", "--no-interactive") == 0
    assert read(fol, "questions", "QST-0001")["attrs"]["urgent"] is True
    assert tl(fol, "check") == 0


def test_link_and_ground_are_made_together_in_one_write(tmp_path, capsys):
    """SR-0389: --ground and --link links are made in the one write, the --ground
    links first, each checked and stamped (SR-0343)."""
    std = covered_standard(tmp_path)
    assert tl(std, "new", "LINK", "--ground", "REG-0003", "--ground-type", "from",
              "--link", "REG-0001", "to", "--link", "meta:LT-0001", "via",
              "--no-interactive") == 0
    out = capsys.readouterr().out
    assert "grounded: LINK-0003 --from--> REG-0003" in out
    assert "linked: LINK-0003 --to--> REG-0001" in out
    data = read(std, "links", "LINK-0003")
    assert links_of(data) == [("REG-0003", "from"), ("REG-0001", "to"),
                              ("meta:LT-0001", "via")]
    assert_stamped(std, data)
    assert tl(std, "check") == 0


def test_every_link_of_a_local_creation_is_stamped(tmp_path):
    """SR-0389, SR-0343: with no namespaced target (the standalone path), every
    --ground and --link link is stamped with its target's fingerprint."""
    std = covered_standard(tmp_path)
    assert tl(std, "new", "LINK", "--ground", "REG-0004", "--ground-type", "from",
              "--link", "REG-0001", "to", "--link", "LT-0001", "via",
              "--no-interactive") == 0
    data = read(std, "links", "LINK-0003")
    assert links_of(data) == [("REG-0004", "from"), ("REG-0001", "to"),
                              ("LT-0001", "via")]
    assert_stamped(std, data)


def _nothing_written(root: Path) -> None:
    assert not (root / "links" / "LINK-0003.yml").exists()
    load_project(root)                     # the graph is as it was


def test_an_undeclared_link_type_is_refused_and_nothing_is_written(tmp_path, capsys):
    """SR-0389, SR-0331: a --link of a type the project does not declare is
    refused, naming the declared types, before anything is written — even when
    the links named before it are good."""
    std = covered_standard(tmp_path)
    assert tl(std, "new", "LINK", "--link", "REG-0003", "from",
              "--link", "meta:LT-0001", "bogus", "--no-interactive") == 2
    err = capsys.readouterr().err
    assert "'bogus' is not a declared link type" in err and "via" in err
    _nothing_written(std)
    # The same on the standalone path, with only local targets.
    assert tl(std, "new", "LINK", "--link", "REG-0003", "bogus",
              "--no-interactive") == 2
    assert "'bogus' is not a declared link type" in capsys.readouterr().err
    _nothing_written(std)


def test_a_missing_link_target_is_refused_and_nothing_is_written(tmp_path, capsys):
    """SR-0389: a --link to an item that does not exist, local or borrowed, is a
    refusal, not a link to nothing."""
    std = covered_standard(tmp_path)
    assert tl(std, "new", "LINK", "--link", "REG-0003", "from",
              "--link", "meta:LT-0999", "via", "--no-interactive") == 2
    assert "link target meta:LT-0999 does not exist" in capsys.readouterr().err
    _nothing_written(std)
    assert tl(std, "new", "LINK", "--link", "REG-0999", "from",
              "--no-interactive") == 2
    assert "link target REG-0999 does not exist" in capsys.readouterr().err
    _nothing_written(std)


def test_the_same_link_named_twice_is_refused(tmp_path, capsys):
    """SR-0389: a link named by both --ground and --link would be a parallel
    duplicate, which `tl link` refuses too (SR-0034)."""
    std = covered_standard(tmp_path)
    assert tl(std, "new", "LINK", "--ground", "REG-0003", "--ground-type", "from",
              "--link", "REG-0003", "from", "--no-interactive") == 2
    assert "named twice" in capsys.readouterr().err
    _nothing_written(std)


def test_link_works_in_a_graph_with_no_sources(tmp_path):
    """SR-0389: --link is not only for declarations; any graph's `tl new` takes it."""
    root = write(tmp_path / "plain", STATUS + '''[project]
name = "plain"
format_version = 4
[grounding]
root_types = ["intent"]
delivery_roots = []
ground_link_types = ["derives_from"]
[links]
types = ["derives_from", "relates"]
[types.intent]
[types.requirement]
''', {"intents": ("INT", "intent", [item("INT-0001", "intent")]),
      "reqs": ("REQ", "requirement", [])})
    assert tl(root, "new", "REQ", "--link", "INT-0001", "derives_from",
              "--link", "INT-0001", "relates", "--no-interactive") == 0
    data = read(root, "reqs", "REQ-0001")
    assert links_of(data) == [("INT-0001", "derives_from"), ("INT-0001", "relates")]
    project = load_project(root)
    stamp = fingerprint(project.get("INT-0001"), project.schema)
    assert [ln["stamp"] for ln in data["links"]] == [stamp, stamp]


def test_a_key_is_kept_when_a_link_target_is_namespaced(tmp_path, capsys):
    """SR-0389, SR-0280: a namespaced --link target takes the composed path, which
    records the key and, asked again under it, creates nothing."""
    std = covered_standard(tmp_path)
    key = "7f6c1b0e-4d1a-4c2b-9a51-2f3e8d6a1b0c"
    args = ("new", "LINK", "--link", "REG-0003", "from", "--link", "meta:LT-0001",
            "via", "--attr", "outside=true", "--key", key, "--no-interactive")
    assert tl(std, *args) == 0
    assert read(std, "links", "LINK-0003")["key"] == key
    capsys.readouterr()
    assert tl(std, *args) == 0
    assert "exists LINK-0003" in capsys.readouterr().out
    assert not (std / "links" / "LINK-0004.yml").exists()
