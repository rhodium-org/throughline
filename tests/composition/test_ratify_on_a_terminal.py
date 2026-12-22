# Copyright (c) 2026 Henry J Grech-Cini
# SPDX-License-Identifier: Apache-2.0
"""tl ratify on a terminal, in a project that declares sources (SR-0391).

The composed command showed an item and asked only where a signed link had moved,
so a person who ran it on any other item signed it unseen and unasked. It now makes
the same stop the command makes in a project with no sources (SR-0195). Without a
terminal it behaves as it did.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

import throughline.cli as climod
from throughline.cli import main as tl

ASKED = "<<asked>>"


@pytest.fixture
def item(consumer_dir) -> Path:
    path = consumer_dir / "system-requirements" / "SR-0002.yml"
    path.write_text("""\
uid: SR-0002
type: system_requirement
status: proposed
title: A clause resting on the source
text: The consumer shall keep the promise the source makes.
rationale: Because the source makes it.
links:
- target: toy:INT-0001
  type: derives_from
attrs:
  priority: must
  origin: human
""", encoding="utf-8")
    return path


def _terminal(monkeypatch, *answers):
    """A person at a terminal giving ``answers``; None is end of input."""
    monkeypatch.setattr(climod, "_interactive", lambda: True)
    supply = iter(answers)

    def _input(*_a, **_k):
        print(ASKED, file=sys.stderr)
        answer = next(supply)
        if answer is None:
            raise EOFError
        return answer

    monkeypatch.setattr("builtins.input", _input)


def _ratify(consumer_dir, *rest) -> int:
    return tl(["-C", str(consumer_dir), "ratify", *rest])


def test_the_item_is_shown_with_its_borrowed_ground_before_it_asks(
        consumer_dir, item, monkeypatch, capsys):
    _terminal(monkeypatch, "y")
    assert _ratify(consumer_dir, "SR-0002", "--by", "Ada") == 0
    out, err = capsys.readouterr()
    shown, _, _ = err.partition(ASKED)
    for expected in ("A clause resting on the source",
                     "keep the promise the source makes",
                     "Because the source makes it.",
                     # the borrowed item by the name the composer writes, resolved
                     "derives_from toy:INT-0001  [intent/approved] Toy source purpose",
                     "ratify SR-0002 as Ada? [y/N]"):
        assert expected in shown
    assert "unresolved" not in err and "TOYINT" not in err
    assert "SR-0002 ratified by Ada" in out
    # The view it was drawn from is never what is written.
    text = item.read_text(encoding="utf-8")
    assert "by: Ada" in text and "target: toy:INT-0001" in text


@pytest.mark.parametrize("answer", ["n", "", "sure", None])
def test_anything_but_yes_leaves_the_file_as_it_was(
        consumer_dir, item, monkeypatch, capsys, answer):
    before = item.read_bytes()
    _terminal(monkeypatch, answer)
    assert _ratify(consumer_dir, "SR-0002", "--by", "Ada") == 0
    assert item.read_bytes() == before
    out, err = capsys.readouterr()
    assert "SR-0002 not ratified" in err and "ratified by" not in out


@pytest.mark.parametrize("answer", ["y", "YES"])
def test_yes_signs(consumer_dir, item, monkeypatch, answer):
    _terminal(monkeypatch, answer)
    assert _ratify(consumer_dir, "SR-0002", "--by", "Ada") == 0
    assert "by: Ada" in item.read_text(encoding="utf-8")


def _signed_then_reworded(consumer_dir, item, capsys):
    assert _ratify(consumer_dir, "SR-0002", "--by", "Ada") == 0
    assert tl(["-C", str(consumer_dir), "amend", "SR-0002",
               "--text", "The consumer shall do something else."]) == 0
    capsys.readouterr()


def test_changed_words_are_shown_before_it_asks(
        consumer_dir, item, monkeypatch, capsys):
    """SR-0167: the reported case, a signed item whose text has changed."""
    _signed_then_reworded(consumer_dir, item, capsys)
    before = item.read_bytes()
    _terminal(monkeypatch, "n")
    assert _ratify(consumer_dir, "SR-0002", "--by", "Bo") == 0
    shown, _, _ = capsys.readouterr().err.partition(ASKED)
    assert "changed since it was ratified by Ada" in shown
    assert "- The consumer shall keep the promise" in shown
    assert "+ The consumer shall do something else." in shown
    assert item.read_bytes() == before


def test_it_says_whether_a_plan_is_agreed_or_built_work_accepted(
        consumer_dir, item, monkeypatch, capsys):
    """SR-0384, where the project names a built role."""
    cfg = consumer_dir / "throughline.toml"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace(
        'initial = "draft"', 'initial = "draft"\nbuilt = ["approved"]').replace(
        "format_version = 4", "format_version = 6"), encoding="utf-8")
    _terminal(monkeypatch, "n", "n")
    assert _ratify(consumer_dir, "SR-0002", "SR-0001", "--by", "Ada") == 0
    first, second, _ = capsys.readouterr().err.split(ASKED)
    assert "agrees work not yet built" in first
    assert "accepts work already built" in second


def test_each_item_is_asked_about_and_the_signer_once_after_the_first_is_shown(
        consumer_dir, item, monkeypatch, capsys):
    """SR-0199: declining one item goes on to the next."""
    before = item.read_bytes()
    _terminal(monkeypatch, "Ada", "n", "y")
    assert _ratify(consumer_dir, "SR-0002", "SR-0001") == 0
    who, first, second, _ = capsys.readouterr().err.split(ASKED)
    assert "A clause resting on the source" in who and "ratifier" in who
    assert "ratify SR-0002 as Ada?" in first
    assert "Consumer clause building on the source" in second
    assert "ratify SR-0001 as Ada?" in second
    assert item.read_bytes() == before
    assert "by: Ada" in (consumer_dir / "system-requirements" / "SR-0001.yml"
                         ).read_text(encoding="utf-8")


def test_a_refusal_comes_before_anything_is_shown_or_asked(
        consumer_dir, item, monkeypatch, capsys):
    item.write_text(item.read_text(encoding="utf-8").replace(
        "links:\n- target: toy:INT-0001\n  type: derives_from\n", ""), encoding="utf-8")
    _terminal(monkeypatch)
    assert _ratify(consumer_dir, "SR-0002") == 2
    err = capsys.readouterr().err
    assert ASKED not in err and "keep the promise" not in err


def test_a_proposed_deletion_is_shown_and_asked_about(
        consumer_dir, item, monkeypatch, capsys):
    assert _ratify(consumer_dir, "SR-0002", "--by", "Ada") == 0
    assert tl(["-C", str(consumer_dir), "delete", "SR-0002", "--reason", "done with"]) == 0
    capsys.readouterr()
    before = item.read_bytes()
    _terminal(monkeypatch, "n")
    assert _ratify(consumer_dir, "SR-0002", "--by", "Ada") == 0
    shown, _, _ = capsys.readouterr().err.partition(ASKED)
    assert "DELETION of SR-0002" in shown and "reason: done with" in shown
    assert item.read_bytes() == before


def test_without_a_terminal_nothing_is_shown_or_asked(
        consumer_dir, item, monkeypatch, capsys):
    """As before: the run signs, and moved words need no --accept-change; only a
    moved signed link does (SR-0246, held in test_cli)."""
    _signed_then_reworded(consumer_dir, item, capsys)
    monkeypatch.setattr(climod, "_interactive", lambda: False)
    monkeypatch.setattr("builtins.input", lambda *_a: pytest.fail("it asked"))
    assert _ratify(consumer_dir, "SR-0002", "--by", "Bo") == 0
    out, err = capsys.readouterr()
    assert err == "" and out == "SR-0002 ratified by Bo\n"


def test_without_a_terminal_a_run_naming_nobody_is_refused(
        consumer_dir, item, monkeypatch, capsys):
    before = item.read_bytes()
    monkeypatch.setattr(climod, "_interactive", lambda: False)
    assert _ratify(consumer_dir, "SR-0002") == 2
    assert "pass --by" in capsys.readouterr().err
    assert item.read_bytes() == before
