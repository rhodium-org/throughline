# Adopting a published source

How to rely on a published standard, such as WCAG or OWASP ASVS, that somebody else
has written out as a throughline graph.

You need throughline 6.4.0 or later (`tl --version`).

## Why the published sources are not ratified

The sources published under [rhodium-org](https://github.com/rhodium-org) transcribe
other people's standards. Most are left unratified on purpose. Whoever transcribed
them is not an expert in every subject they cover, and cannot know whether a clause
suits your work. Each clause carries a reference to where it was published, so you can
check it.

So before you rely on one in production:

1. make your own copy;
2. have someone qualified check the clauses you use, and ratify them there;
3. point your project at a fixed version of that copy;
4. run `tl check --deep-strict`.

While you are still exploring, you can skip all of this and borrow the published source
directly. `tl check --strict` will pass, and will tell you how many unratified items it
passed over.

> **What ratifying means.** It records that a named person reviewed this wording and
> agreed to it, and when. It does not by itself create or transfer any legal or
> contractual responsibility. That depends on the arrangements between the people
> involved.

The examples below use [throughline-slsa](https://github.com/rhodium-org/throughline-slsa)
and a project beside it called `my-project`. Put your own names in their place.

## 1. Make your own copy

Decide first who may see it. **A fork of a public repository on GitHub is public, and so
are the names of the people who ratify in it.**

- **Public:** fork the repository on GitHub, then clone your fork.
- **Private:** create an empty private repository, then push a clone to it:

  ```bash
  git clone https://github.com/rhodium-org/throughline-slsa
  cd throughline-slsa
  git remote rename origin upstream
  git remote add origin <address of your private repository>
  git push -u origin main
  ```

If you forked, add the published source as `upstream`, so that you can take later
editions:

```bash
git remote add upstream https://github.com/rhodium-org/throughline-slsa
```

**Start from the `main` branch, not from a release tag.** Many release tags were cut in
an older file format, in which `tl ratify` refuses to sign. Some sources keep earlier
editions of their standard on other branches; the source's README says which.

**Keep to the publisher's licence.** The Apache licence on these repositories covers the
graph, not the publisher's words. The `NOTICE` file names the terms that apply to those.
Some, such as CC BY-SA, apply to what you share onwards, and WCAG's text may not be
changed. If you plan to publish your copy, check that you may.

## 2. Find out what you rely on

You do not have to ratify the whole source, only the items your project relies on. While
you work, point your project at the copy on your disk, in `throughline.toml`:

```toml
[[sources]]
namespace = "slsa"
path = "../throughline-slsa"
```

Link your requirement to the clause it meets, then ask what is missing:

```bash
tl link REQ-0001 slsa:SR-0001 --type satisfies
tl check --deep-strict
```

```
[ERROR] slsa:INT-0001 unratified       item awaiting human ratification
[ERROR] slsa:SR-0001 unratified       item awaiting human ratification
[ERROR] slsa:UR-0001 unratified       item awaiting human ratification
```

That is the clause you cited, the group it belongs to and the reason for that group: 3
items of the 29 in this source. If the source borrows from another, those items are
named too, and need a copy of that source.

A link of type `relates` does not count as relying on a clause.

## 3. Check them and ratify them

For each item named, whoever is qualified to judge it should:

- compare the wording with the publisher's own, using the reference recorded on the item
  (most sources call it `source_ref`);
- decide whether it is right for your project;
- ratify it in the copy.

```bash
cd ../throughline-slsa
tl ratify INT-0001 UR-0001 SR-0001
```

At a terminal this asks who is ratifying, then shows each item and asks before it signs.
It offers your Git name; type another if that is not who is ratifying.
[`tl-ratify`](https://github.com/rhodium-org/throughline-ratify) does the same full
screen. An AI agent must not do this step for you.

If a clause is wrong, do not ratify it. Report it to the source, or stop citing it.

Leave the copy's own settings alone. Most sources have `unratified = "off"`, so the
copy's own check does not complain about items you never use. Your project's
`--deep-strict` is what does the enforcing, and it ignores that setting.

## 4. Fix the version you rely on

Commit the signatures and tag them:

```bash
git commit -am "Ratify the SLSA clauses my-project relies on"
git tag adopted-1
git push origin main adopted-1
```

Then point your project at that tag in place of the path:

```toml
[[sources]]
namespace = "slsa"
url = "https://github.com/<you>/throughline-slsa"
ref = "adopted-1"
```

```bash
tl check --deep-strict
```

```
0 error(s), 0 warning(s)  — composed graph is sound (deep strict)
```

Use the same command in your CI, in place of `tl check --strict`. If your copy is
private, CI needs permission to read it. From now on, citing a clause nobody has
ratified fails the build and names it. Ratify it in the copy, make a new tag, and move
`ref` to that.

Never move a tag you have used: make a new one.

## 5. Take a new edition

Nothing changes until you choose to. When you want the publisher's latest:

```bash
cd ../throughline-slsa
git fetch upstream
git merge upstream/main
tl diff adopted-1 HEAD
tl query "stale"
```

`tl diff` lists what was added, removed and reworded. `tl query "stale"` lists the items
you had ratified whose wording has since changed. Git usually merges those without a
conflict, and their status still says `ratified`, so do not judge by either.

Ratify each one again if you accept the new wording, then commit, tag it `adopted-2` and
move your project's `ref`. If you miss one, your project's check catches it:

```
[ERROR] slsa:SR-0001 ratified-stale   normative content changed since Alex Example ratified it — re-ratify to accept the new wording, or revert it
```

To be warned about your own requirement as well when a clause it cites changes, add
`--stamp` to the `tl link` that cites it.
