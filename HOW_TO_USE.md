# How to use throughline

A hands-on quick start. In about fifteen minutes you'll scaffold a project that
is green from the first command, then build a graph by hand — watching the
validator reject an ungrounded one, fixing it, and tracing a requirement back to
its reason for existing.

This guide documents what the tool does. If a capability isn't covered here,
it isn't in the tool.

---

## 1. Install

throughline is a small Python package (needs Python ≥ 3.11 for `tomllib`). Install it
into a virtual environment:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"        # the tool + pytest
```

That puts a **`tl`** command on your PATH.

> **Name note.** The command is `tl`, *not* `rmt` — `rmt` is a standard Unix
> tape-drive utility (`/usr/sbin/rmt`) and throughline deliberately does not shadow it
> (see requirement SR-0074). If `tl` isn't found after install, your venv
> isn't active, or `~/.local/bin` (or the venv's `bin`) isn't on your PATH.

No local Python? Run it containerised:

```bash
docker build -t throughline .
docker run --rm -v "$PWD/my-project:/work" throughline -C /work check --strict
```

---

## 2. The whole idea in 60 seconds

- Every requirement is **one small YAML file** with a permanent UID (e.g.
  `FR-0001`). The files are the product; they live in your Git repo.
- **Roots** — `intent`, `business_need`, `risk`, `constraint`, `assumption`,
  `non_goal` — are the "why". They may exist on their own. A **`non_goal`** records
  deliberately-excluded scope (it surfaces in `tl context`); it is a root but not a
  *delivery* root, so nothing has to derive from it.
- **Everything else must justify itself** by linking up to a root through a
  *grounding link* (`derives_from`, `implements`, `verifies`, `mitigates`). Those
  links form a DAG — circular justification is rejected.
- **`tl check`** validates the whole graph and returns a stable exit code
  (**0** ok · **1** error-severity findings · **2** usage error), so it drops
  straight into a pre-commit hook or CI gate. An ungrounded, unserved, or
  otherwise invalid graph **fails the build.**

The point: unbounded requirement generation turns into a bounded, checkable
graph instead of silent scope sprawl.

---

## 3. Quick start — a working project in one command

`tl init` seeds a small, self-consistent example, so you start from a *green*
graph instead of a blank folder:

```bash
cd ~/my-project
tl init --name "acme-app"
```

```
initialised throughline project at /home/you/my-project
seeded a starter graph (INT/REQ/NFR/TEST/NG) and docs/overview.md — edit or delete freely; run `tl check` and `tl docs` to explore.
```

You now have a grounded graph and a rendered document:

```
my-project/
├── throughline.toml            # the schema: roots, link types, statuses, rules
├── vision/INT-0001.yml         # a root intent — the "why"
├── requirements/REQ-0001.yml   # a requirement that implements the intent
├── nonfunctional/NFR-0001.yml  # a quality attribute, also grounded to the intent
├── tests/TEST-0001.yml         # a test that verifies the requirement
├── non-goals/NG-0001.yml       # deliberately-excluded scope (negative space)
└── docs/overview.md            # your prose + generated regions, already rendered
```

It passes the strictest gate out of the box:

```bash
tl check --strict        # 0 error(s), 0 warning(s)  → exit 0
```

Trace the requirement up to its reason for existing:

```bash
tl trace REQ-0001
```

```
REQ-0001  [requirement/proposed] First requirement
└─(implements) INT-0001  [intent/proposed] Deliver acme-app
```

Open `docs/overview.md`: your prose surrounds generated regions — a vision block,
requirement / non-goal tables, and a traceability matrix — that `tl docs` keeps
in step with the graph. Edit an item, run `tl docs`, and the document updates in
place; it can never silently drift (that is what `tl docs --check` gates in CI).

Everything seeded is ordinary content: rename it, move it, delete what you don't
need — the starter is a runway, not a fixture. Prefer to begin from nothing?
`tl init --bare` writes only `throughline.toml`, which is exactly what the next
section uses to teach the grounding layer.

Following a published standard instead? `tl init --from-schema <url> --ref <tag>`
starts a graph that takes the standard's schema, the namespace it suggests and the registers it declares,
with nothing of tl's own defaults to remove.

---

## 4. Build a graph from scratch — the grounding lesson

The fastest way to feel *why* the grounding layer matters is to build a graph by
hand and watch `check` reject it before you ground it. Everything below is a real
terminal session; run it and you'll see the same output.

### Scaffold a bare project

```bash
cd ~/scratch-project
tl init --name "acme-app" --bare   # writes only ./throughline.toml, no seed

### Create a register (prefix-owning folder) per group of items

Each register is made with the item type it holds, which `tl new` gives items
born there; a type the bare config does not declare is declared first (SR-0351).

```bash
tl schema type add business_need --because "the goals this work serves"
tl register new INT vision   --type intent        --title "Product vision"          # ./vision/.register.yml
tl register new BN  goals    --type business_need --title "Business goals"          # ./goals/.register.yml
tl register new FR  features --type requirement   --title "Functional requirements" # ./features/.register.yml
```

A *register* is just a folder with a `.register.yml` manifest that owns a UID
prefix (`INT`, `BN`, `FR`, …) and hands out sequential numbers. (It is distinct
from a *document* — the reader-facing Markdown that `tl docs` publishes into.)
It can sit anywhere in the project's folder except in a hidden directory (a name
starting with `.`, such as `.git` or `.claude`) or inside another project (a
folder with its own `throughline.toml`). `tl` reads neither, so a copy of the
graph kept there, such as a git worktree, never stands in for the real one.

### Add some items (UIDs are allocated for you)

```bash
tl new INT --type intent        --title "Ship value to users every week"
tl new BN  --type business_need --title "Cut new-user onboarding time in half"
tl new FR  --type requirement   --title "Guided 3-step setup wizard" \
    --text "The system shall walk a new user through setup in 3 steps."
# -> vision/INT-0001.yml, goals/BN-0001.yml, features/FR-0001.yml
```

### Check *before* grounding — and watch it fail (this is the point)

```bash
tl check --strict
```

```
4 error(s), 0 warning(s)
[ERROR] BN-0001   unserved-root  business_need has nothing deriving from / mitigating it — unserved
[ERROR] FR-0001   orphan         requirement has no grounding link — nothing justifies it
[ERROR] FR-0001   coverage       needs incoming 'verifies' link (incoming:verifies)
[ERROR] INT-0001  unserved-root  intent has nothing deriving from / mitigating it — unserved
```

The graph is rejected: the feature justifies nothing, and the roots serve
nothing. That red-to-green transition you're about to make **is** the value.

### Add the grounding links

```bash
tl link BN-0001 INT-0001 --type derives_from   # goal justifies itself to the vision
tl link FR-0001 BN-0001  --type derives_from   # feature justifies itself to the goal
```

> **Ground it at birth instead.** You don't have to create an item orphaned and
> link it afterwards. `tl new` grounds as you go: pass `--ground <UID>` (and
> optionally `--ground-type`, default `derives_from`) to attach a parent the
> moment the item exists —
>
> ```bash
> tl new FR --type requirement --title "Guided 3-step setup wizard" \
>     --text "The system shall walk a new user through setup in 3 steps." \
>     --ground BN-0001                 # born justified, not caught later by check
> ```
>
> For any other link the item needs, add `--link <TARGET> <TYPE>` (repeatable):
> every `--ground` and `--link` link is made in the one write, each refused if
> its type is undeclared or its target missing, and each stamped with its
> target's fingerprint (SR-0389). An item that needs several links to be valid,
> such as a standard's link declaration, is then created complete:
>
> ```bash
> tl new LINK --link REG-0003 from --link REG-0002 to --link meta:LT-0001 via
> ```
>
> Run it on a terminal with no `--ground` or `--link` and it offers the existing
> roots and already-grounded items as a numbered parent picker (skippable, never
> blocks a script or pipe). This is Intent-Driven Development: state the *why* as you
> write the *what*, so an ungrounded graph is the exception you have to opt into,
> not the default you have to remember to fix.

### The default config wants every requirement verified — add a test

```bash
tl register new TEST tests --type test --title "Verification"
tl new TEST --type test --title "Wizard completes in 3 steps"
tl link TEST-0001 FR-0001 --type verifies
```

### Check *after* grounding — green

```bash
tl check --strict        # 0 error(s), 0 warning(s)  → exit 0
```

### Explore what you built

```bash
tl trace FR-0001         # walk the feature up to its "why"
```

```
FR-0001  [requirement/proposed] Guided 3-step setup wizard
└─(derives_from) BN-0001  [business_need/proposed] Cut new-user onboarding time in half
└─(derives_from) INT-0001  [intent/proposed] Ship value to users every week
```

```bash
tl blast BN-0001         # everything that would break if this goal were wrong
```

That's the loop: **`new` → `link` → `check`**, with `trace` and `blast` to
navigate. Commit the `.yml` files to Git like any other source.

---

## 5. The file format

A project is a directory containing `throughline.toml` plus per-register folders.

**An item** (`features/FR-0022.yml`):

```yaml
uid: FR-0022                 # permanent, immutable, never reused
type: requirement
status: ratified
title: Guided setup wizard
text: The system shall walk new users through a 3-step setup.
normative: true              # content changes to a normative item mark dependents suspect
links:
  - target: BN-0003          # this requirement derives from a business need
    type: derives_from
  - target: ASM-0002         # …and depends on an assumption's validity
    type: assumes
    stamp: sha256:…          # target fingerprint when last confirmed (suspect tracking)
attrs:
  priority: must             # project-defined attributes live under attrs
  verification: test
```

**A register manifest** (`features/.register.yml`) records the prefix, the digit
width, and which UIDs have been handed out. You normally let the CLI maintain it.

**The project config** (`throughline.toml`) declares which types are roots, which
link types count as grounding, the allowed link types and statuses, and any
per-type attribute schema or coverage rules. `tl init` writes a sensible
default; edit it to fit your project.

---

## 6. Command reference

```
tl init [--name NAME] [--bare]                 # scaffold a project (--bare = config only, no seed)
tl init --from-schema <url|path> [--ref REF]   # a graph that follows a standard (SR-0283)
tl migrate                                     # upgrade an older project's on-disk format to this tl; exit 1 names a register that declares no type (SR-0350)
tl migrate --beneath PATH [--apply]            # list (or migrate) every graph beneath PATH below this format (SR-0300)
tl register new <PREFIX> <dir> --type T [--parent P]  # add a register (prefix-owning collection) holding T (SR-0351)
tl register type <PREFIX> <type>              # declare the item type an existing register holds (SR-0349)
tl new <PREFIX> [--uid U] [--type T] [--ground UID [--ground-type K]] [--link TARGET TYPE]  # allocate + create (ground at birth; every link in one write)
tl link <SRC> <DST> --type <kind> [--stamp]    # add a typed link
throughline delete <UID> --reason "…"                   # propose a deletion: a tombstone a human ratifies (never erased)
throughline restore <UID>                               # decline a proposed deletion
throughline review [<UID> | --all-clean]                # mark reviewed at current content
tl check [--strict | --deep-strict] [--format json]  # validate the graph — the CI gate
tl trace <UID> [--direction in|out] [--depth N]
tl blast <UID> [--format json]                 # everything depending on an item
tl shape [--format json]                       # observed (from)-[link]->(to) triples
tl diff [FROM] [TO] [--format json]            # what changed between two git revisions, or one and the working tree
tl coverage [--format json]                    # each coverage rule: how many it applies to, how many are covered, what is not
tl diagram [types|transitions|both]            # Mermaid of the model / lifecycle
tl docs [FILE ...] [--at REF]                  # inject graph content into marked Markdown regions
tl docs [FILE ...] --check                      # CI gate: fail if any document is out of date
tl context                                     # agent-facing brief (IDD + this project's model)
tl ratify <UID> --by <who> [--by-id <scheme:value>]   # a human takes accountability
throughline invalidate <UID> --reason "…"               # falsify; cascade suspect
tl withdraw <UID> [<UID> …] --reason "…" --by <who>    # a signature no longer stands
tl resolve [--keep ours|theirs] [--dry-run]    # inside a merge: renumber a UID both branches allocated
tl apply <FILE> [--dry-run] | --describe       # carry out a change set an assistant drafted from an export, all or nothing
```

Omit `--by` on a terminal and you are offered the identity this repository already
signs its commits with, to accept or overrule; a non-interactive run that names no
ratifier is refused, never signed for. `--by-id` is optional and never invented — a
scheme-qualified identifier (`github:octocat`, `email:ada@example.com`) recorded in
its own field, because a name is not stable and two people share one.

`invalidate` marks dependents suspect along the links that carry justification: the
grounding links, plus any the project declares under `[grounding]
suspect_link_types`. A "see also" is not a justification, so nothing spreads through
one unless you say it should. To see everything that merely *touches* an item —
a wider question — use `tl blast`.

`withdraw` is the opposite in effect, and exists because a signature can be wrong
when the item is not: it names the wrong person, the signer has changed their mind,
or a set of items was signed off in error. The signature is removed, the item moves
to the status bound to the `suspect` role so `check` reports it as awaiting a human
again, and who withdrew it, why, and whose signature it was are recorded on the
item. Nothing the item says changes and nothing grounded on it moves. A reason is
required. A withdrawal cannot ratify — whoever signs next reads the item again.

A ratifier recorded under the wrong name, caught before the record was committed,
needs no withdrawal: `tl ratify <UID> --by <who> --replacing` corrects it in place
and records the name it replaced. A record that has been committed cannot be
replaced by anyone — withdraw it and sign again.

### What `check` enforces

| Rule | Meaning |
|------|---------|
| `orphan` | a non-root item with no grounding chain to a root |
| `unserved-root` | a delivery root nobody derives from / mitigates |
| `grounding-cycle` | circular justification |
| `dangling-link` / `deleted-link-target` | link to a missing item, or into a tombstone whose deletion is ratified |
| `uid-grammar` / `uid-collision` | malformed UID, or one UID in two places (a merge clash) |
| `uid-filename` | an item's file is not named `<UID>.yml`, so git cannot see it collide |
| `tombstone-deleted` | a retired UID's tombstone was erased (bad merge / stray `git rm`) |
| `schema` | missing required attribute or out-of-enum value |
| `suspect-link` | a link's target changed since it was last confirmed |
| `unreviewed` | item content changed since last review |
| `unratified` | an item no person has signed, whatever its origin and whatever status it has been carried to |
| `ratified-stale` | a ratified item's normative content, or one of its signed links, changed since it was signed |
| `ambiguous` | flagged ambiguous — blocked from ratification |
| `coverage` | a declared `[[rules.coverage]]` link requirement is unmet |
| `unpublished` | a normative item is referenced by no published document (inert until `[docs] paths` are set) |

Every rule's severity is configurable per project under `[rules]`; `--strict`
promotes every warning to an error — use it in CI. `--deep-strict` also requires
every borrowed item you rely on, through any number of sources, to be ratified; see
[`ADOPTING_SOURCES.md`](ADOPTING_SOURCES.md).

#### Signed links

A signature covers an item's normative content. It covers links only where the
project says which link types carry meaning:

```toml
[ratify]
signed_links = ["produces", "uses", "cites"]
```

`tl ratify` then records the item's outgoing links of those types (type and
target) beside the signature. Adding, removing or retargeting one afterwards
reports `ratified-stale`, naming the link, until a person ratifies the item again;
`tl ratify` shows what moved before it asks. Restamping a link and reordering
links change nothing.

An item signed before the declaration holds no link record. It reads as stale
only if it carries a link of a signed type, and a person signs it again —
`tl migrate` never writes the record for them. A project that declares nothing is
checked exactly as before. A project that declares `signed_links` needs
throughline 3.15.0 or later: an older `tl` refuses the key.

### Filters are GQL conditions

A filter says which items: in a coverage rule, in `tl query`, and in the `tl:`
markers of a document. In a project that `tl init` creates it is a GQL search
condition (ISO/IEC 39075), with the item under test written `item`:

```
item.type = 'requirement' AND item.status <> 'deleted'
item.priority IN ['must', 'should']        item.text CONTAINS 'shall'
item.priority IS NULL                      LOWER(item.title) STARTS WITH 'the'
item.signed AND NOT item.stale             'github:ada' IN item.signers
EXISTS { (item)<-[:verifies]-() }          EXISTS { (item)-[:implements]->() }
EXISTS { (item)-[]->(t WHERE t.type = 'intent') }
```

A property the item does not hold is null, and a test against null is unknown,
which selects nothing: `item.priority <> 'must'` leaves out an item with no
priority, and `item.priority IS NULL OR item.priority <> 'must'` keeps it. An
attribute named like a field is `item.attrs.<name>`. Inside a document marker
write a link as `-[]->`, since `-->` would end the marker. A filter is read by
tl's own parser and is never run as code.

Text and lists are as the standard gives them. In a character string a backslash
escapes `\\`, `\'`, `\"`, `` \` ``, `\t`, `\b`, `\n`, `\r` and `\f`, and names a
character as `\u0041` (four hexadecimal digits) or `\U01F600` (six); any other
backslash sequence is refused. `TRIM` removes spaces from both ends and leaves a
tab or a line break. `SIZE` is the number of members of a list, as in
`SIZE(item.signers) > 1`, and is refused on a text.

The language is the project's, set by `filter_language = "gql"` under
`[project]`. A project that says nothing is read in the earlier language
(`type == 'requirement' and status != 'deleted'`), exactly as before, and moves
when you choose:

```
tl migrate --to-gql --dry-run    # show each filter and what it becomes
tl migrate --to-gql              # rewrite the configuration and the documents
```

It rewrites every coverage rule and every document marker, or nothing: before it
writes, it checks on the project's own items that each rewritten filter selects
what the original did.

A project whose filters are GQL declares `format_version = 5`; `tl init` writes
it and `tl migrate --to-gql` sets it with the language. A tl from before GQL
filters would read each one as a filter that selects nothing, and say nothing;
at version 5 it refuses the project and names the upgrade instead. So upgrade
tl wherever a graph is read (a pinned build, a hosted service, a colleague's
machine) before you move it. A project in the earlier language stays at
version 4, is read as it always was, and `tl migrate` leaves it there. GQL at
any other version is refused; `tl migrate` sets it.

### Two branches allocated the same UID

`tl new` numbers from whatever is on the branch you are on, so two branches that
each add an item from the same starting point both get the same number. Git
notices for you: the item file is named by its UID, so the merge stops with
`CONFLICT (add/add)` on that file. **Don't settle it by picking a side** — that
silently drops one of the two items and leaves its links pointing at the other.
Run, inside the stopped merge:

```
tl resolve            # or --dry-run first to see the plan
```

The side already on your trunk branch (the remote's default branch, else `main`
or `master`) keeps the UID, so nothing merged ever moves; the other side's item
takes the next number unused on either side, and the links that side made to it
follow. Where both sides linked to the colliding UID from the same item, or
neither side is on the trunk, it refuses and changes nothing; pass `--keep
ours|theirs` to choose. It does not rewrite prose or commit messages that cite
the old UID — it lists them. Then run the `tl check` it suggests and `git commit`.

In a repository of several graphs, run it in each graph the merge stopped in, in
any order. A graph that sources another by `path` names its items
`namespace:UID`; when one of them is renumbered, the links the moved side wrote
there follow too, whichever graph you resolve first.

---

## 7. Wire it into your pipeline

**Pre-commit** (`.pre-commit-config.yaml`): a local hook running
`tl -C <project> check --strict` so a broken graph can't be committed.

**CI**: run `tl check --strict` on push/PR. Exit ≠ 0 fails the build. The
`Dockerfile` in this repo builds an image whose entrypoint is `tl`, so you
can gate a project with no local Python at all.

See this repository's own [`.pre-commit-config.yaml`](.pre-commit-config.yaml)
and [`.github/workflows/ci.yml`](.github/workflows/ci.yml) — throughline gates both
the [demo project](examples/grounding-demo) and [its own
requirements](requirements) exactly this way.

**Upgrading to 5.0: proposed until a person signs it.** From 5.0.0 every item is
born `proposed`, whatever its `origin`, and a signature is the only agreement:
the shipped lifecycle has no `approved` and no `draft`. Run `tl migrate` once. It
moves every item in `approved` or `draft` (or in any status of yours that sat
between proposal and signature) to `proposed`, or to `ratified` where its
signature already stands, removes those statuses from your configuration, and
signs nothing, then says how many items await a signature and the commands that
list and sign them. `tl migrate --beneath PATH` lists a graph at format 4 that still
holds `approved` or `draft` as one to migrate, and `--apply` migrates it (5.0.1).
A graph that takes its statuses from a schema source has its items moved the same
way, whether its source was migrated first or not, and its configuration is left
to the source (5.1.1). Then run `tl check`: every item nobody has signed, `implemented`
and `verified` ones included, is reported `unratified` (an error under
`--strict`). Sign that backlog once, with `tl-ratify` (which shows each item
before it is signed) or `tl ratify <UID> --by <name>`. An item past `ratified` is
signed where it stands; its status does not move.

---

## 8. Not included

throughline is **M0 — Core**. `tl docs` **injects** graph content into the marked
regions (`<!-- tl:item … -->` … `<!-- tl:end -->`) of your own Markdown files —
it never authors or stores documents itself (that is a recorded non-goal). You
own the prose; throughline keeps the referenced item content, tables, and
traceability matrices from drifting. Converting an injected `.md` to **HTML/PDF**
is a wrapper's job (pandoc, mdBook), kept out of the text-only core. Still not
included: named baselines and a version-to-version **diff**, and CSV/ReqIF
import-export. Beyond `docs`, "publish" means: your requirements are plain YAML in
Git — diff, review, and browse them with the same tools you already use for code.
