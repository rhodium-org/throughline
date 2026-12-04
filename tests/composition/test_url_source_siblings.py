# Copyright (c) 2026 Henry J Grech-Cini
# SPDX-License-Identifier: Apache-2.0
"""A path a url source declares resolves within the tree it was fetched from.

One repository holds two graphs side by side — ``idd/what`` (what the tool does)
and ``idd/how`` (how it is built), the second composing the first by
``path = "../what"``. A consumer outside composes ``idd/how`` by url + ref +
subdir. The sibling is in the same fetched tree at the same ref, so it resolves
there; only a path that leaves the fetched tree is refused. The sparse cache of
the edition is widened to hold both graphs and never evicts one for the other.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from throughline.cli import main as tlc_main
from throughline.resolvers import OFFLINE_ENV

from test_transitive import _project, _write


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("TL_CACHE", str(tmp_path / "cache"))
    monkeypatch.delenv(OFFLINE_ENV, raising=False)


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd), check=True, capture_output=True, text=True)


def _publish(origin: Path) -> Path:
    _git("init", "-b", "main", cwd=origin)
    _git("add", ".", cwd=origin)
    _git("commit", "-m", "edition", cwd=origin)
    _git("tag", "v1", cwd=origin)
    return origin


def _pair(tmp_path: Path, *, sibling_path: str = "../what") -> Path:
    """A repository holding idd/what and idd/how, how composing what by path,
    and an unrelated directory a sparse fetch must leave behind."""
    origin = tmp_path / "origin"
    _write(origin / "idd" / "what", _project("what"))
    _write(origin / "idd" / "how", _project(
        "how", cites=["what:SR-0001"],
        sources=f'\n[[sources]]\nnamespace = "what"\npath = "{sibling_path}"\n'))
    _write(origin / "elsewhere", {"big.txt": "not a graph\n"})
    return _publish(origin)


def _url(origin: Path, ns: str, subdir: str) -> str:
    return (f'\n[[sources]]\nnamespace = "{ns}"\nurl = "{origin.as_uri()}"\n'
            f'ref = "v1"\nsubdir = "{subdir}"\n')


def _check(consumer: Path, capsys) -> tuple[int, str]:
    rc = tlc_main(["-C", str(consumer), "check", "--strict", "--base", ""])
    cap = capsys.readouterr()
    return rc, cap.out + cap.err


def test_a_url_source_composes_its_sibling_declared_by_path(tmp_path, capsys):
    origin = _pair(tmp_path)
    consumer = _write(tmp_path / "consumer", _project(
        "consumer", cites=["how:SR-0001", "what:SR-0001"], consumer=True,
        sources=_url(origin, "how", "idd/how")))
    rc, out = _check(consumer, capsys)
    assert rc == 0, out
    assert "2 source(s) composed" in out
    # The sibling is named by where it was fetched from, not by a cache path.
    assert f"{origin.as_uri()}@v1" in out and "via how" in out


def test_the_sibling_declared_directly_too_is_bound_once(tmp_path, capsys):
    origin = _pair(tmp_path)
    consumer = _write(tmp_path / "consumer", _project(
        "consumer", cites=["how:SR-0001", "what:SR-0001"], consumer=True,
        sources=_url(origin, "how", "idd/how") + _url(origin, "what", "idd/what")))
    rc, out = _check(consumer, capsys)
    assert rc == 0, out
    assert "2 source(s) composed" in out


def test_the_cache_holds_the_pair_and_serves_it_cache_only(
        tmp_path, capsys, monkeypatch):
    origin = _pair(tmp_path)
    consumer = _write(tmp_path / "consumer", _project(
        "consumer", cites=["how:SR-0001", "what:SR-0001"], consumer=True,
        sources=_url(origin, "how", "idd/how")))
    rc, out = _check(consumer, capsys)
    assert rc == 0, out
    # The edition was fetched sparsely, and holds both graphs but not the rest.
    [edition] = [p.parent for p in (tmp_path / "cache").rglob(".tl-sparse")]
    assert (edition / "idd" / "what" / "throughline.toml").is_file()
    assert (edition / "idd" / "how" / "throughline.toml").is_file()
    assert not (edition / "elsewhere" / "big.txt").exists()
    # A second run with the network forbidden is served from that cache.
    monkeypatch.setenv(OFFLINE_ENV, "1")
    rc, out = _check(consumer, capsys)
    assert rc == 0, out
    assert "2 source(s) composed" in out


def test_a_cache_fetched_for_one_graph_is_widened_not_swapped(
        tmp_path, capsys, monkeypatch):
    # First composed alone, the sibling's edition is cached sparsely for its own
    # subdir. Composing the pair afterwards must widen that cache, so that a
    # cache-only run of either consumer is still served.
    origin = _pair(tmp_path)
    alone = _write(tmp_path / "alone", _project(
        "alone", cites=["what:SR-0001"], consumer=True,
        sources=_url(origin, "what", "idd/what")))
    pair = _write(tmp_path / "pair", _project(
        "pair", cites=["how:SR-0001"], consumer=True,
        sources=_url(origin, "how", "idd/how")))
    for consumer in (alone, pair):
        rc, out = _check(consumer, capsys)
        assert rc == 0, out
    monkeypatch.setenv(OFFLINE_ENV, "1")
    for consumer in (alone, pair):
        rc, out = _check(consumer, capsys)
        assert rc == 0, out


def test_a_path_that_leaves_the_fetched_tree_is_refused(tmp_path, capsys):
    origin = _pair(tmp_path, sibling_path="../../../outside")
    consumer = _write(tmp_path / "consumer", _project(
        "consumer", cites=["how:SR-0001"], consumer=True,
        sources=_url(origin, "how", "idd/how")))
    rc, out = _check(consumer, capsys)
    assert rc != 0
    assert "what" in out and "../../../outside" in out
    assert "leaves" in out and "url" in out and "ref" in out


def test_two_unrelated_graphs_of_one_edition_share_its_cache(
        tmp_path, capsys, monkeypatch):
    # Neither graph names the other, so only widening on refetch keeps both:
    # fetching the second must not drop the first from the cached edition.
    origin = tmp_path / "origin"
    _write(origin / "idd" / "what", _project("what"))
    _write(origin / "idd" / "other", _project("other"))
    _publish(origin)
    first = _write(tmp_path / "first", _project(
        "first", cites=["what:SR-0001"], consumer=True,
        sources=_url(origin, "what", "idd/what")))
    second = _write(tmp_path / "second", _project(
        "second", cites=["other:SR-0001"], consumer=True,
        sources=_url(origin, "other", "idd/other")))
    for consumer in (first, second):
        rc, out = _check(consumer, capsys)
        assert rc == 0, out
    monkeypatch.setenv(OFFLINE_ENV, "1")
    for consumer in (first, second):
        rc, out = _check(consumer, capsys)
        assert rc == 0, out
