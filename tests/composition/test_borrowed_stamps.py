# Copyright (c) 2026 Henry J Grech-Cini
# SPDX-License-Identifier: Apache-2.0
"""A stamp on a link into a source is judged against the borrowed item (SR-0034).

A consumer links one of its own items to a clause it composes by url + ref, and
`tl link` records the clause's fingerprint on that link. When the consumer moves
its pin to an edition in which the clause says something else, `tl check` must
report the link as suspect, exactly as it does for a link inside one graph — or
the pin can move under a contract and nobody is told to read it again.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from throughline.cli import main as tlc_main

from test_transitive import _project, _write


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("TL_CACHE", str(tmp_path / "cache"))


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd), check=True, capture_output=True, text=True)


def _origin(tmp_path: Path) -> Path:
    """A tool graph published by git, tagged v1 and then v2 with the clause reworded."""
    origin = _write(tmp_path / "origin", _project("tool", clause="The first wording."))
    _git("init", "-b", "main", cwd=origin)
    _git("add", ".", cwd=origin)
    _git("commit", "-m", "v1", cwd=origin)
    _git("tag", "v1", cwd=origin)
    clause = origin / "system-requirements" / "SR-0001.yml"
    clause.write_text(clause.read_text().replace("The first wording.",
                                                 "A second wording."))
    _git("commit", "-am", "v2", cwd=origin)
    _git("tag", "v2", cwd=origin)
    return origin


def _consumer(tmp_path: Path, origin: Path, ref: str) -> Path:
    sources = (f'\n[[sources]]\nnamespace = "tool"\n'
               f'url = "{origin.as_uri()}"\nref = "{ref}"\n')
    return _write(tmp_path / "consumer", _project("consumer", consumer=True,
                                                  sources=sources))


def _repin(consumer: Path, ref: str) -> None:
    config = consumer / "throughline.toml"
    text = config.read_text()
    config.write_text(text.replace('ref = "v1"', f'ref = "{ref}"'))


def _links(consumer: Path) -> list[dict]:
    item = yaml.safe_load((consumer / "system-requirements" / "SR-0001.yml").read_text())
    return item.get("links") or []


def _check(consumer: Path, capsys) -> tuple[int, list[dict]]:
    rc = tlc_main(["-C", str(consumer), "check", "--format", "json", "--base", ""])
    out = capsys.readouterr().out
    return rc, json.loads(out)


def test_a_repinned_source_makes_a_stamped_link_into_it_suspect(tmp_path, capsys):
    origin = _origin(tmp_path)
    consumer = _consumer(tmp_path, origin, "v1")
    assert tlc_main(["-C", str(consumer), "link", "SR-0001", "tool:SR-0001",
                     "--type", "relates", "--stamp"]) == 0
    capsys.readouterr()
    _, findings = _check(consumer, capsys)
    assert not [f for f in findings if f["rule"] == "suspect-link"], findings

    _repin(consumer, "v2")
    _, findings = _check(consumer, capsys)
    suspect = [f for f in findings if f["rule"] == "suspect-link"]
    assert len(suspect) == 1, findings
    assert suspect[0]["uid"] == "SR-0001"
    assert "tool:SR-0001" in suspect[0]["message"]


def test_restamping_after_reading_clears_the_suspect_link(tmp_path, capsys):
    origin = _origin(tmp_path)
    consumer = _consumer(tmp_path, origin, "v1")
    tlc_main(["-C", str(consumer), "link", "SR-0001", "tool:SR-0001",
              "--type", "relates", "--stamp"])
    _repin(consumer, "v2")
    assert tlc_main(["-C", str(consumer), "link", "SR-0001", "tool:SR-0001",
                     "--type", "relates", "--stamp"]) == 0
    capsys.readouterr()
    _, findings = _check(consumer, capsys)
    assert not [f for f in findings if f["rule"] == "suspect-link"], findings


def test_tl_link_stamps_a_borrowed_link_exactly_as_it_stamps_a_local_one(
        tmp_path, capsys):
    # One default for both (SR-0034, SR-0212): `tl link` stamps when --stamp is
    # given and not otherwise, whether the target is local or borrowed. Only a
    # link made as an item is born is stamped unasked (SR-0343).
    origin = _origin(tmp_path)
    consumer = _consumer(tmp_path, origin, "v1")
    for target in ("INT-0001", "tool:SR-0001"):
        assert tlc_main(["-C", str(consumer), "link", "SR-0001", target,
                         "--type", "relates"]) == 0
    capsys.readouterr()
    bare = {ln["target"]: ln.get("stamp") for ln in _links(consumer)
            if ln["type"] == "relates"}
    assert bare == {"INT-0001": None, "tool:SR-0001": None}, bare

    for target in ("INT-0001", "tool:SR-0001"):
        assert tlc_main(["-C", str(consumer), "link", "SR-0001", target,
                         "--type", "relates", "--stamp"]) == 0
    capsys.readouterr()
    stamped = {ln["target"]: ln.get("stamp") for ln in _links(consumer)
               if ln["type"] == "relates"}
    assert all(v and v.startswith("sha256:") for v in stamped.values()), stamped
