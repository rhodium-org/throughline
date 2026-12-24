# Copyright (c) 2026 Henry J Grech-Cini
# SPDX-License-Identifier: Apache-2.0
"""``tl check --deep-strict`` (SR-0392) and the line a check prints when it passes
over unsigned borrowed items (SR-0393)."""
from __future__ import annotations

import json

import pytest

from throughline.cli import main

CONFIG = """\
[project]
name = "{name}"
format_version = 4

[grounding]
root_types = ["intent"]
delivery_roots = ["intent"]
ground_link_types = ["derives_from", "implements"]

[links]
types = ["derives_from", "implements", "satisfies", "relates"]

[status]
values = ["proposed", "ratified", "implemented", "rejected", "suspect", "deleted"]

[status.roles]
initial = "proposed"
proposed = "proposed"
ratified = "ratified"
invalidated = "rejected"
suspect = "suspect"
tombstone = "deleted"
{extra}"""


def _graph(root, name, items, *, sources=(), extra=""):
    """A project holding ``items``: ``{uid: (type, [(target, link type), ...])}``."""
    root.mkdir()
    blocks = "".join(f'\n[[sources]]\nnamespace = "{ns}"\npath = "../{where}"\n'
                     for ns, where in sources)
    (root / "throughline.toml").write_text(
        CONFIG.format(name=name, extra=extra + blocks), encoding="utf-8")
    for uid, (kind, links) in items.items():
        prefix = uid.split("-")[0]
        folder = root / prefix.lower()
        folder.mkdir(exist_ok=True)
        (folder / ".register.yml").write_text(f"prefix: {prefix}\ndigits: 4\n",
                                              encoding="utf-8")
        body = (f"uid: {uid}\ntype: {kind}\nstatus: proposed\ntitle: {name} {uid}\n"
                f"text: The {name} shall do {uid}.\n"
                f"normative: {'false' if kind == 'intent' else 'true'}\n")
        if links:
            body += "links:\n" + "".join(f"- target: {t}\n  type: {k}\n"
                                         for t, k in links)
        (folder / f"{uid}.yml").write_text(body, encoding="utf-8")
    return root


CHAIN = {"INT-0001": ("intent", []),
         "UR-0001": ("user_requirement", [("INT-0001", "derives_from")]),
         "SR-0001": ("system_requirement", [("UR-0001", "implements")]),
         "SR-0002": ("system_requirement", [("UR-0001", "implements")])}


def _own(link):
    return {"INT-0001": ("intent", []),
            "REQ-0001": ("requirement", [("INT-0001", "implements"), link])}


def _sign(root, *uids):
    for uid in uids:
        assert main(["-C", str(root), "ratify", uid, "--by", "Ada Example"]) == 0


def _check(root, capsys, *flags):
    """``(exit code, {(uid, severity, rule)}, stderr)`` of one check."""
    capsys.readouterr()
    code = main(["-C", str(root), "check", "--format", "json", *flags])
    out = capsys.readouterr()
    return code, {(f["uid"], f["severity"], f["rule"])
                  for f in json.loads(out.out)}, out.err


def _unratified(*uids):
    return {(uid, "error", "unratified") for uid in uids}


@pytest.fixture
def std(tmp_path):
    return _graph(tmp_path / "std", "standard", CHAIN)


@pytest.fixture
def app(tmp_path, std):
    root = _graph(tmp_path / "app", "app", _own(("std:SR-0001", "satisfies")),
                  sources=[("std", "std")])
    _sign(root, "INT-0001", "REQ-0001")
    return root


def test_strict_still_passes_a_signed_project_that_cites_an_unsigned_clause(app, capsys):
    for flags in ((), ("--strict",)):
        code, found, _err = _check(app, capsys, *flags)
        assert (code, found) == (0, set())


def test_the_cited_clause_and_all_it_rests_on_must_be_ratified(app, capsys):
    """SR-0002 is in the source too, and nothing here relies on it."""
    code, found, err = _check(app, capsys, "--deep-strict")
    assert code == 1
    assert found == _unratified("std:SR-0001", "std:UR-0001", "std:INT-0001")
    assert "passed over" not in err


def test_it_passes_once_the_items_relied_on_are_signed(app, std, capsys):
    _sign(std, "INT-0001", "UR-0001", "SR-0001")
    assert _check(app, capsys, "--deep-strict")[:2] == (0, set())
    assert main(["-C", str(app), "check", "--deep-strict"]) == 0
    assert "composed graph is sound (deep strict)" in capsys.readouterr().err


def test_a_ratified_source_that_rests_on_an_unsigned_one_is_followed(tmp_path, std, capsys):
    house = _graph(tmp_path / "house", "house", _own(("std:SR-0001", "satisfies")),
                   sources=[("std", "std")])
    _sign(house, "INT-0001", "REQ-0001")
    app = _graph(tmp_path / "app", "app", _own(("house:REQ-0001", "satisfies")),
                 sources=[("house", "house")])
    _sign(app, "INT-0001", "REQ-0001")
    code, found, _err = _check(app, capsys, "--deep-strict")
    assert code == 1
    assert {uid.rsplit(":", 1)[1] for uid, _s, _r in found} == {
        "SR-0001", "UR-0001", "INT-0001"}
    assert not any(uid.startswith("house:REQ") for uid, _s, _r in found)


def test_a_relates_link_is_not_reliance(tmp_path, std, capsys):
    app = _graph(tmp_path / "app", "app", _own(("std:SR-0001", "relates")),
                 sources=[("std", "std")])
    _sign(app, "INT-0001", "REQ-0001")
    code, found, err = _check(app, capsys, "--deep-strict")
    assert (code, found) == (0, set())
    assert "passed over" not in _check(app, capsys, "--strict")[2]


def test_an_item_out_of_scope_relies_on_nothing(app, capsys):
    item = app / "req" / "REQ-0001.yml"
    item.write_text(item.read_text(encoding="utf-8").replace(
        "status: ratified", "status: rejected"), encoding="utf-8")
    _code, found, _err = _check(app, capsys, "--deep-strict")
    assert not {f for f in found if f[0].startswith("std:")}


@pytest.mark.parametrize("where", ["source", "project"])
def test_no_severity_setting_answers_for_a_borrowed_item(tmp_path, where, capsys):
    off = '\n[rules]\nunratified = "off"\n'
    _graph(tmp_path / "std", "standard", CHAIN, extra=off if where == "source" else "")
    app = _graph(tmp_path / "app", "app", _own(("std:SR-0001", "satisfies")),
                 sources=[("std", "std")], extra=off if where == "project" else "")
    _sign(app, "INT-0001", "REQ-0001")
    code, found, _err = _check(app, capsys, "--deep-strict")
    assert code == 1
    assert found == _unratified("std:SR-0001", "std:UR-0001", "std:INT-0001")


def test_a_widened_seam_does_not_report_an_item_twice(tmp_path, std, capsys):
    app = _graph(tmp_path / "app", "app", _own(("std:SR-0001", "satisfies")),
                 sources=[("std", "std")],
                 extra='\n[seam]\nreport_on_borrowed = ["unratified"]\n')
    _sign(app, "INT-0001", "REQ-0001")
    capsys.readouterr()
    assert main(["-C", str(app), "check", "--deep-strict", "--format", "json"]) == 1
    uids = [f["uid"] for f in json.loads(capsys.readouterr().out)]
    assert sorted(uids) == ["std:INT-0001", "std:SR-0001", "std:SR-0002", "std:UR-0001"]
    # Reported already, so nothing was passed over.
    assert "passed over" not in _check(app, capsys)[2]


def test_a_project_that_borrows_nothing_is_checked_as_strict(std, capsys):
    for sign in (False, True):
        if sign:
            _sign(std, *CHAIN)
        assert _check(std, capsys, "--deep-strict") == _check(std, capsys, "--strict")
        runs = []
        for flag in ("--deep-strict", "--strict"):
            main(["-C", str(std), "check", flag])
            runs.append(capsys.readouterr())
        assert runs[0] == runs[1]


def test_deep_strict_raises_warnings_as_strict_does(tmp_path, std, capsys):
    app = _graph(tmp_path / "app", "app", _own(("std:SR-0001", "satisfies")),
                 sources=[("std", "std")])
    strict = _check(app, capsys, "--strict")[1]
    assert strict == _unratified("INT-0001", "REQ-0001")
    assert strict < _check(app, capsys, "--deep-strict")[1]


def test_a_check_says_what_it_passed_over(app, std, capsys):
    """SR-0393: a line, never a finding, and silent where there is nothing to say."""
    line = ("passed over: 3 borrowed items this project relies on are not ratified "
            "(std:INT-0001, std:SR-0001, std:UR-0001) — `tl check --deep-strict` "
            "requires it")
    for flags in ((), ("--strict",), ("--quiet",)):
        code, found, err = _check(app, capsys, *flags)
        assert (code, found) == (0, set())
        assert err.count(line) == 1
    assert main(["-C", str(app), "check"]) == 0
    out = capsys.readouterr()
    assert line in out.err and "passed over" not in out.out
    _sign(std, "INT-0001", "UR-0001")
    assert ("passed over: 1 borrowed item this project relies on is not ratified "
            "(std:SR-0001)") in _check(app, capsys)[2]
    _sign(std, "SR-0001")
    assert "passed over" not in _check(app, capsys)[2]
