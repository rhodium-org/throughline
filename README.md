# throughline

[![ci](https://github.com/rhodium-org/throughline/actions/workflows/ci.yml/badge.svg)](https://github.com/rhodium-org/throughline/actions/workflows/ci.yml)

A **Git-native requirements management tool** with a built-in **scope-avalanche
grounding layer**. Requirements live as one small YAML file per item under
version control; a `check` command validates the whole graph and gates CI.

**Dogfooded:** throughline's own spec is itself a throughline project —
<!-- tl:count type == 'system_requirement' -->
339
<!-- tl:end --> system requirements,
<!-- tl:count type == 'user_requirement' -->
49
<!-- tl:end --> user requirements, and
<!-- tl:count type == 'nfr' -->
21
<!-- tl:end --> NFRs, every one grounded to a root and green under `tl check --strict`.
These counts are rendered from the live graph by the `tl:count` directive (SR-0109)
and gated fresh by `tl docs --check`, so they can never drift from the spec they describe.

Two ideas, one system:

1. **throughline core** — permanent, position-independent UIDs (never renumbered,
   never reused; deletion is a tombstone), one file per item, typed directed
   links, SHA-256 *normative* fingerprints that turn a real content change into a
   **suspect** link, and a `check` CLI with stable exit codes.
2. **grounding layer** — every non-root item must justify itself by reaching a
   *root* ("why"); AI-generated items enter `proposed` and must be
   **ratified** by a human; assumptions are first-class and invalidating one
   cascades **suspect** across its blast radius. Unbounded generation yields a
   bounded, ranked review queue instead of silent sprawl.

The build contract is the throughline spec in
[`docs/referenced-resource/`](https://github.com/rhodium-org/throughline/tree/main/docs/referenced-resource) (docs 04 system
requirements, 06 data format, 07 architecture).

> **New here?** [`HOW_TO_USE.md`](https://github.com/rhodium-org/throughline/blob/main/HOW_TO_USE.md) is a fifteen-minute hands-on
> quick start: scaffold a project, add three linked requirements, watch the
> validator reject an ungrounded graph, fix it, and trace a requirement back to
> its reason for existing. Curious how the workflow relates to test-first
> practice? [`HOW_IDD_DIFFERS_FROM_BDD.md`](https://github.com/rhodium-org/throughline/blob/main/HOW_IDD_DIFFERS_FROM_BDD.md) explains
> Intent-Driven Development and why it is the *why* axis to BDD's *what*.

---

## How it differs

Doorstop, StrictDoc, and OpenFastTrace already do Git-native, plain-text
requirements with permanent IDs and link-based traceability — and so does
throughline's core. The difference is the **grounding layer**. Those tools trace
links *once the items exist*; none of them gate on whether an item has any
*reason* to exist, or on whether an item has been signed off by a person.
throughline makes both a build failure: an item that reaches no root is an
`orphan`, a delivery root nobody serves is `unserved-root`, and every item —
whoever or whatever wrote it — is born `proposed` and stays `unratified` until a
person signs it. That is the axis
this tool adds — not "are the links well-formed?" but **"should this scope exist
at all, and who took responsibility for it?"** It is why throughline is built for
an age where a machine can generate a hundred plausible requirements an hour:
generation is bounded by a ranked review queue instead of silent sprawl.

---

## Install

throughline is pure Python (one dependency, `pyyaml`) and needs **Python >= 3.11**
(for the stdlib `tomllib`). The same steps work on **Linux, macOS, and Windows** —
only how you obtain Python and put scripts on `PATH` differs.

**Recommended — [`uv`](https://docs.astral.sh/uv/)** (installs the CLI in its own
isolated environment, on a Python that uv manages rather than the one your operating
system ships):

```
uv tool install --python 3.13 --managed-python throughline
```

`--managed-python` makes uv download and use its own build of Python instead of the
system's, so when your OS upgrades or removes its Python, `tl` keeps running. Get uv
with `curl -LsSf https://astral.sh/uv/install.sh | sh` (Linux, macOS),
`powershell -c "irm https://astral.sh/uv/install.ps1 | iex"` (Windows), `brew install uv`
or `pipx install uv`. Upgrade later with `uv tool upgrade throughline`.

**Or [`pipx`](https://pipx.pypa.io)**, if you already use it:

```
pipx install throughline
```

> Prefer the bleeding edge? Install straight from Git instead:
> `uv tool install --managed-python "git+https://github.com/rhodium-org/throughline.git"`
> (or the same URL with `pipx install`).

Per-OS notes:

- **Linux** — system Python is often "externally managed" (PEP 668); don't
  `pip install` into it. Use uv, `pipx` (`sudo apt install pipx` / `pacman -S python-pipx`)
  or a virtual environment.
- **macOS** — `brew install uv` (or `brew install python pipx && pipx ensurepath`), then
  install as above.
- **Windows** — with uv, nothing else is needed: uv fetches Python itself. For pipx,
  install Python from python.org or `winget install Python.Python.3.13` (tick *Add to
  PATH*), then `python -m pip install --user pipx && pipx ensurepath`.
  Both `tl.exe` and `throughline.exe` are generated.

Either way you get `tl` (and the long form `throughline`) on your `PATH`. For a
local checkout you can develop against, see [`CONTRIBUTING.md`](https://github.com/rhodium-org/throughline/blob/main/CONTRIBUTING.md).

Or run it containerised, no local Python at all:

```
docker build -t throughline .
docker run --rm -v "$PWD/my-project:/work" throughline -C /work check --strict
```

### If `tl` says `bad interpreter` after a Python upgrade

A tool installed with pipx (or into any virtual environment) runs on the Python it
was installed with. When your operating system upgrades its Python — Ubuntu moving
`python3` from 3.12 to 3.14, say, or Homebrew moving to a new minor release — the
old interpreter is removed and every command in that environment fails before any of
its code runs, with `bad interpreter: No such file or directory` or
`No module named ...`. Nothing is wrong with your graphs; the environment just has to
be rebuilt on the new Python:

| Installed with | Rebuild with |
|---|---|
| pipx | `pipx reinstall-all --python python3` (or the full path of the new Python, e.g. `/usr/bin/python3.14`) |
| pipx, when `pipx` itself is broken too | `uvx pipx reinstall-all --python python3` |
| uv | `uv tool install --reinstall --python 3.13 --managed-python throughline` |

A uv install made with `--managed-python` does not hit this, because the OS does not
touch the Python uv manages. `tl doctor` says which Python is running `tl`, how `tl`
was installed and the rebuild command for that install: run it before an upgrade to
see whether you depend on the OS Python.

---

## The format

A project is a directory: `throughline.toml` (config) + per-register folders, each
with a `.register.yml` manifest and one `<UID>.yml` per item.

```yaml
uid: FR-0022                 # permanent, immutable, never reused
type: requirement
status: ratified
title: Guided setup wizard
text: The system shall walk new users through a 3-step setup.
normative: true
links:
  - target: BN-0003          # this requirement derives from a business need
    type: derives_from
  - target: ASM-0002         # …and depends on an assumption's validity
    type: assumes
    stamp: sha256:…          # target fingerprint when last confirmed (suspect tracking)
```

**Roots** (`intent`, `business_need`, `risk`, `constraint`, `assumption`,
`non_goal`) may exist ungrounded — they are the roots of "why". Everything else
must reach a root through a grounding link (`derives_from`, `mitigates`,
`implements`, `verifies`), which together form a DAG — circular justification is
rejected. A **`non_goal`** records deliberately-excluded scope: it is a root but
not a *delivery* root, so nothing has to derive from it and it is never flagged
unserved. Non-goals surface in `tl context` so excluded scope is visible to
reviewers and agents rather than living only in prose. throughline never tries to
detect items that "violate" a non-goal — that judgement stays with a human.

---

## CLI

```
tl init [--name NAME]                         # scaffold a project
tl init --from-schema <url|path> [--ref REF] [--namespace NS]  # a graph that follows a standard
tl register new <PREFIX> <dir> --type T [--parent P]  # add a register holding T, which `tl new` gives items born there
tl register type <PREFIX> <type>             # declare the item type a register holds (SR-0349)
tl new <PREFIX> [--uid U] [--type T] [--ground UID] [--link TARGET TYPE] [--key UUID4]  # allocate + create (grounded at birth; every --link made in the same write); a held key creates nothing
tl link <SRC> <DST> --type <kind> [--stamp]   # add a typed link
tl delete <UID> --reason "…"                  # propose a deletion: a tombstone a human ratifies (never erased)
tl restore <UID>                              # decline a proposed deletion
tl apply <FILE> [--dry-run] | --describe       # carry out a change set drafted where tl cannot run, all or nothing
tl review [<UID> | --all-clean]               # mark reviewed at current content
tl check [--strict | --deep-strict] [--format json]  # validate the graph — the CI gate
tl trace <UID> [--direction in|out] [--depth N]
tl blast <UID> [--format json]                # everything depending on an item
tl shape [--format json]                      # observed (from)-[link]->(to) triples
tl diff [FROM] [TO] [--format json]           # what changed between two git revisions, or one and the working tree
tl coverage [--format json]                   # each coverage rule: how many it applies to, how many are covered, what is not
tl diagram [types|transitions|both]           # Mermaid of the model / lifecycle
tl docs [FILE ...] [--at REF]                 # inject graph content into marked Markdown regions
tl docs [FILE ...] --check                     # CI gate: fail if any document is out of date
tl context                                    # agent-facing brief (IDD + this project's model)
tl doctor                                     # which Python runs tl, how tl was installed, how to rebuild it
tl adopt (<UID> … | --all) [--at TIME]        # the graph was laid over existing work: mark it built, awaiting acceptance
tl ratify <UID> --by <who>                    # a human takes accountability
tl invalidate <UID> --reason "…"              # falsify; cascade suspect
tl withdraw <UID> [<UID> …] --reason "…"      # a signature no longer stands; awaits a human again
tl flag <UID> --reason "…"                    # the wording is ambiguous; records who flagged it and why
tl clarify <UID> --reason "…"                 # an ambiguity is resolved; removes the flag, records who and why
```

> `tl` and `throughline` are the same command — `tl` is the short alias, and
> every subcommand above works under either name.

Exit codes are a stable contract: **0** ok · **1** findings at error severity ·
**2** usage/internal error. So `tl check` drops straight into a pre-commit hook
or CI gate — an ungrounded, unserved, or otherwise invalid graph fails the build.

### What `check` enforces

Upward and downward coverage are independent and both matter:

| Rule | Meaning |
|------|---------|
| `orphan` | a non-root item with no grounding chain to a root |
| `unserved-root` | a delivery root nobody derives from / mitigates |
| `grounding-cycle` | circular justification |
| `dangling-link` / `deleted-link-target` | link to a missing item, or into a tombstone whose deletion is ratified |
| `uid-grammar` / `uid-collision` | malformed UID, or one UID in two places (merge) |
| `uid-filename` | an item's file is not named `<UID>.yml` (git could not see it collide) |
| `tombstone-deleted` | a retired UID's tombstone was erased (bad merge / stray `git rm`) |
| `schema` | missing required attr or out-of-enum value |
| `attribute-kind` | an attribute's value is not of its declared kind (`int`, `float`, `bool`, `date` as YYYY-MM-DD, `string`, `text`) |
| `suspect-link` | target changed since the link was last confirmed |
| `unreviewed` | item content changed since last review |
| `unratified` | an item no person has signed, whatever its origin and whatever status it has been carried to |
| `ambiguous` | flagged ambiguous by `tl flag` — blocked from ratification until `tl clarify` removes the flag |
| `coverage` | a declared `[[rules.coverage]]` link requirement is unmet |
| `unpublished` | a normative item is referenced by no published document (inert until `[docs] paths` are set) |
| `normative-mismatch` | an item's `normative` flag disagrees with what its type declares (`tl migrate` repairs it) |
| `ratified-content-mismatch` | the content recorded on a ratification record does not reproduce its stamp |
| `signed-not-ratified` | an item's signatures meet its kind and still match it, but its status never moved to ratified (as a merge can leave it); `tl ratify` settles it |

Every rule's severity is configurable per project under `[rules]`; `--strict`
promotes every warning to an error for CI.

`--deep-strict` goes further in a project that borrows from other graphs. It does all
that `--strict` does, and follows your links into those sources: every borrowed item
you rely on, and everything it rests on, must be ratified. Many published sources are
left unsigned on purpose, for a person qualified to judge them to sign in a copy of
their own: [`ADOPTING_SOURCES.md`](https://github.com/rhodium-org/throughline/blob/main/ADOPTING_SOURCES.md)
says how. Without it, a check says in one line how many such items it passed over.

---

## Composing other graphs

A project may adopt requirements that live in *other* throughline graphs — a
published standard, a house style, a sibling requirement set — by reference rather
than by copy. Declare each one in `throughline.toml` under a namespace you choose:

```toml
[[sources]]
namespace = "asvs"
url = "https://github.com/rhodium-org/throughline-asvs"
ref = "v4.0.3"          # a git tag pins the edition; a `path` works for a source developed beside you
```

Cite a borrowed clause as `asvs:SR-0001`. `tl check` then composes the consumer and
its sources — and the sources those sources declare, to any depth — into one union
under your schema, validates it with the same rules as a standalone graph, and
reports every finding in `namespace:UID` vocabulary. `query`, `dump`, `docs`,
`trace`, `subgraph`, `new`, `link`, `unlink`, `ratify`, `migrate` and `context`
answer over the union too; everything else reads your graph alone, and a project
that declares no sources is untouched by any of this.

A graph whose own items follow a shared model — every deck in a series, every plan
written to one standard — can take its schema from a source instead of copying it.
Mark that one source `schema = true`; the project is then checked by the source's
item types, attributes, link types, statuses, transitions, roles, grounding and coverage rules,
plus whatever it adds itself. It may add an attribute, a type, a status or a link
type, but never redefine one the source declares: a widened enum or a changed
attribute is refused when the configuration is read, naming both values.
`tl migrate` removes a copy the source makes redundant, `tl context`,
`tl schema show` and `tl dump` mark what was inherited, and `tl schema` refuses
to change it. Every operation then reads that one source; the rest wait for the
union.

Starting a graph that follows a standard is one command:

```bash
tl init --from-schema https://github.com/rhodium-org/throughline-plan-standard --ref v1.0.0
```

It resolves the standard first, so a mistyped url leaves nothing behind, then writes
the one `schema = true` source and none of tl's own default registers. The
namespace is the one the standard suggests, or else the last part of the url as
written; name your own with `--namespace`. A name too long for the standard's items
to be borrowed under is refused, never shortened. A path to a graph beside you works
in place of a url. A standard suggests its namespace with `[project]
suggested_namespace`, and init creates every register the standard declares.

A standard may also hold guidance for the AI agents that write the graphs following
it: guidance items, each naming a file of the standard and where a follower's copy
goes. Init copies each one a person has signed, and whose file still holds what was
signed, then makes `AGENTS.md` refer to the copies and `CLAUDE.md` import
`AGENTS.md`, so an agent reads the guidance without being pointed at it. Those two
are the ones at the root of the git working tree holding the new graph (the graph's
own folder outside one). Init creates a file that is missing, adds to the end of one
that exists only the lines it lacks, never replaces anything, and names every file
it wrote. A signature covers the content of any file an item names: `tl check`
reports it stale, naming the file, once that file changes.

### A standard declared as items

A standard can declare the shape of the graphs that follow it as items you ratify,
instead of tables in its configuration. Six kinds of item, whose meaning is fixed by
the meta-standard this Tool implements, say everything a follower must hold:

| item | declares | names, by a link |
|---|---|---|
| `register` | a register: `prefix`, `dir`, `holds`, `required`, `exactly_one` | |
| `type` | a named type: one base type plus `min`, `max`, `pattern` | `has_type` → one base type |
| `enum` | a value set: `values` | `has_type` → the base type enum |
| `attribute` | an attribute: `name`, `required`, `required_when`, `absent_when`, `list` | `belongs_to` → one register, `has_type` → one type or value set |
| `link` | the links between registers: `min`, `max`, `per_target_min`, `when`, `from_when`, `outside` | `from` → a register, `to` → registers (none when `outside`), `via` → a link type |
| `link_type` | a link type: `name`, `grounds` | |

Create a declaration complete, with every link it needs, in one command:
`tl new LINK --link REG-0003 from --link REG-0002 to --link meta:LT-0001 via`.
Each `--link` takes the target and the link type as two values, so a namespaced
target is read whole, and every link is checked and stamped as a `--ground` link is
(SR-0389). A declaration missing a link is a faulty declaration, and while a
graph holds one, tl loads none of its declarations.

A link declaration with `outside: true` names no register it runs to: its links run
to items of any register in a graph the follower composes and does not take its schema
from, and its `min` and `max` count them (SR-0320). A glossary's term is defined from
items of the graph it explains, whose registers the glossary's standard cannot know.

The base types are string, text, int, float, bool, date, enum and file; a pattern
uses only the subset that reads the same in Python and JavaScript, and `tl` names
the equivalent of anything else (`\d` is `[0-9]`). A condition compares an enum
with `==`, `!=`, `in (…)` or `not in (…)`, and an int, float or date with
`== != < <= > >=`, against a fixed value, naming its own register or one declared
`exactly_one`.

A follower's `tl check` then reports, under `register-declared`,
`attribute-declared`, `link-declared` and `undeclared`, every register, attribute
and link that departs from the declarations, and names the likely intended one for
a near miss (`monht`: did you mean `month`?). A follower may declare its own
additions with `scope = "this-graph"`, which never collide with the standard's; an
attribute is declared once per register, and a follower avoids a clash by renaming
or by an `aliases` link to the standard's declaration. `tl dump` marks, under
`declared`, what the standard declares, so an app can ignore the rest. A graph
whose standard declares only in its configuration is unchanged.

Sources are read-only, fetched once into a per-user cache and reached again only
when a tag or branch has moved; `TL_OFFLINE=1` composes from the cache alone. A
program embedding the Tool reaches a source through the `Resolver` it supplies, so
a browser can compose without git or a network of its own. `tl` is the one
command: the `tl-compose` name was removed in 6.0.0 (SR-0353), and the separate
`throughline-compose` package is deprecated; nothing needs it.

## Try it

The [`examples/grounding-demo/`](https://github.com/rhodium-org/throughline/tree/main/examples/grounding-demo) project is a small, fully
grounded graph (intents, a business need, a risk, a constraint, an assumption,
requirements, an NFR, and verifying tests):

```
tl -C examples/grounding-demo check --strict     # green, exit 0
tl -C examples/grounding-demo trace FR-0055      # walk its justification tree
tl -C examples/grounding-demo blast ASM-0002     # what a bad assumption would take down
```

---

## Self-hosting — throughline's own requirements

throughline manages its own spec. The [`idd/`](https://github.com/rhodium-org/throughline/tree/main/idd) project is
throughline's vision, goals, user requirements, system requirements, and NFRs seeded
as throughline items, with the full grounding chain wired up
(`SR/NFR --implements--> UR --derives_from--> goal --derives_from--> vision`):

```
tl -C idd check --strict     # green, exit 0 — the tool gates its own scope
tl -C idd trace SR-0001      # walk a system requirement up to the vision
```

This is the discipline the tool exists to provide, applied to the tool itself: a
new system requirement that doesn't justify itself against a user requirement —
or a user requirement that doesn't derive from a goal — fails the build. Both the
demo and the self-host graph are gated in CI and by the pre-commit hook.

---

## Grounding operations

- **ratify** — a human takes accountability. Refused for ambiguous or ungrounded
  items: the two states that must never be signed off. A signature is the only
  agreement: there is no `approved`. Where the ratified status cannot be reached
  from where an item stands (`implemented`, `verified`), the signature is
  recorded there and the status is left alone. On a tombstone it signs the
  deletion record: the item is retired, and every item grounded on it is marked
  `suspect` by the same walk `invalidate` makes.
- **delete** — propose a deletion. The file stays as a tombstone and `check`
  reports it `unratified` until a human ratifies it; meanwhile the item is still
  live scope, so nothing downstream changes. An item nobody signed, with no signed
  dependent, is retired outright. `restore` declines a proposed deletion. A
  signed deletion is permanent while its signature stands: one signed in error
  is undone by `withdraw`, which removes that signature, and then `restore`. No
  status change brings a deleted item back.
- **invalidate** — falsify an assumption (or any node): it is rejected and every
  transitive dependent is marked `suspect` (its blast radius).
- **withdraw** — set aside a signature that should no longer stand (wrong name,
  signed off in error), one item or a batch. Content and dependents are untouched;
  the item returns to awaiting a human, and who withdrew it, why, and whose
  signature it was stay on record.
- **flag** — record that an item's wording is ambiguous, naming who flagged it and
  why. Nothing else on the item changes, including its status and any signature it
  carries. `check` reports the item and `ratify` refuses it while the flag stands.
- **clarify** — remove an item's ambiguity flag once someone judges the ambiguity
  resolved, because the item was reworded or the flag was wrong. Nothing else on
  the item changes. Who removed the flag, why, and what `check` reported for it
  stay on record, and `tl ratify` shows that record to whoever signs the item.

---

## Testing & gates

```
pytest -q                                    # model, UID, fingerprint, validate, grounding
tl -C examples/grounding-demo check --strict   # the demo graph gate (exit 1 = broken)
tl -C idd check --strict              # throughline's own requirements (self-host gate)
```

- [`.pre-commit-config.yaml`](https://github.com/rhodium-org/throughline/blob/main/.pre-commit-config.yaml) runs the gate on commits
  touching either project (demo and self-host). Enable with `pre-commit install`.
- [`.github/workflows/ci.yml`](https://github.com/rhodium-org/throughline/blob/main/.github/workflows/ci.yml) runs the tests, both
  grounding gates, and a Docker build + image smoke-test on push/PR.

---

## What this is

**M0 — Core**: UID model, one-file-per-item storage, typed links,
fingerprints/suspect, the validation pipeline, the grounding layer, and the
`tl` CLI. **Not included**: baselines/diff, HTML/PDF publish, and CSV/ReqIF
import-export. Assumption items carry provenance attributes (`attrs.owner` /
`attrs.last_validated` / `attrs.confidence`) alongside their content.

throughline is **early software (alpha)** and unfinished by design — see
[`ROADMAP.md`](https://github.com/rhodium-org/throughline/blob/main/ROADMAP.md) for what's built, what's next, and where help is most
useful.

---

## Contributing

Contributions are welcome. [`CONTRIBUTING.md`](https://github.com/rhodium-org/throughline/blob/main/CONTRIBUTING.md) gets you to a
checked development environment; [`ROADMAP.md`](https://github.com/rhodium-org/throughline/blob/main/ROADMAP.md) lists good first work;
all participation is under the [`Code of Conduct`](https://github.com/rhodium-org/throughline/blob/main/CODE_OF_CONDUCT.md). To report a
vulnerability, see [`SECURITY.md`](https://github.com/rhodium-org/throughline/blob/main/SECURITY.md).

## License

Created by Dr Henry J Grech-Cini ([ORCID 0009-0007-1565-7530](https://orcid.org/0009-0007-1565-7530)).
Copyright © 2026 Henry J Grech-Cini. Released under the
**Apache License 2.0** — see [`LICENSE`](https://github.com/rhodium-org/throughline/blob/main/LICENSE) and [`NOTICE`](https://github.com/rhodium-org/throughline/blob/main/NOTICE). Provenance
and prior-art are recorded in [`PROVENANCE.md`](https://github.com/rhodium-org/throughline/blob/main/PROVENANCE.md).
