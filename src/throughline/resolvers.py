# Copyright (c) 2026 Henry J Grech-Cini
# SPDX-License-Identifier: Apache-2.0
"""Reaching a declared source: the resolver interface, its registry, and the
reference implementation over git and the file system (SR-0232, SR-0233).

The Tool composes a consumer's graph with items borrowed from other sources
(SR-0230). *How* a source's items are obtained — a git repository fetched at a
tag, a directory beside the consumer, or an authority read over its API by a
connector — is hidden behind one small contract, so that composition,
union-building, validation and drift detection never depend on a source's
origin (throughline-compose SR-0011):

    given a source's coordinates and a pin (the edition to read),
    return that source's items projected as a throughline graph,
    together with a fingerprint of what was read.

Reaching a source is work only the host can do, so it is taken as a parameter
with a default (SR-0226, SR-0232): every function that resolves accepts a
``resolver``, and the default consults the registry below, where the reference
:class:`GitResolver` is registered last as the catch-all for ``path`` and ``url``
sources. A connector package registers its own :class:`Resolver` ahead of it; a
caller with no subprocess and no network — a browser — passes its own resolver,
or the sources it has already staged, and obtains the same union. Resolvers only
ever *read* their sources; writing back to an authority is not composition's
(NG-0008).

The network is reached only for a ``url`` source the project declares, and only
when the cache cannot answer (SR-0233): a ``url`` + ``ref`` source is fetched from
its origin at the pinned ref into a per-user cache keyed by origin and ref, kept
*outside* any project tree so a consumer's own item scan never ingests a
resolved source. A cached source is reused rather than cloned again, but reuse is
not blind (throughline-compose SR-0043): a ref that is a commit id names one
commit for all time and is reused with no network access; a tag or a branch is a
name the origin can move, so the ref is looked up on the origin and the source
refetched only when it now points somewhere else. The cache-only switch turns the
look-up off and composes from the cache as it stands; a cold cache in that mode is
a refusal, never a fetch.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .fingerprint import fingerprint
from .model import Project
from .sources import Source
from .storage import ProjectError, read_project

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SHA_RE = re.compile(r"\A[0-9a-fA-F]{7,40}\Z")

# The cache-only switch and the cache location, as environment variables for the
# command line (SR-0233). The names throughline-compose 0.21.0 read are honoured
# until the next major release, because the browser core and consumers' tests set
# them; the Tool's own names are read first.
OFFLINE_ENV = "TL_OFFLINE"
LEGACY_OFFLINE_ENV = "TL_COMPOSE_OFFLINE"
CACHE_ENV = "TL_CACHE"
LEGACY_CACHE_ENV = "TL_COMPOSE_CACHE"


class ResolverError(Exception):
    """A source could not be resolved — a bad path, a git fetch that failed, an
    authority with no resolver, or a host that cannot run git. Fail fast
    (throughline-compose SR-0005), in the Tool's own words (SR-0232)."""


@dataclass(frozen=True)
class ResolvedSource:
    """What a resolver returns for one source: the source's items projected as a
    throughline :class:`~throughline.model.Project`, plus a ``fingerprint`` of the
    exact edition that was read. The fingerprint is a stable digest of the resolved
    graph's normative content, so the same coordinates at the same pin resolve to
    the same fingerprint run to run and machine to machine (throughline-compose
    SR-0012), whatever authority produced the graph."""

    project: Project
    fingerprint: str


class Resolver(ABC):
    """The one interface a source is reached through (SR-0232).

    A concrete resolver claims the sources it understands with :meth:`handles` and
    turns a claimed source into a :class:`ResolvedSource` with :meth:`resolve`. The
    reference implementation covers ``path`` and ``url`` (git) sources; a connector
    package subclasses this to reach a non-git authority and calls
    :func:`register_resolver` at import time; a browser passes an instance straight
    to :func:`throughline.resolve_sources`. No other code path fetches a source."""

    @abstractmethod
    def handles(self, source: Source) -> bool:
        """True when this resolver knows how to reach ``source``."""

    @abstractmethod
    def resolve(self, source: Source, consumer_root: Path) -> ResolvedSource:
        """Fetch ``source`` at its pinned edition and return it as a
        :class:`ResolvedSource`. ``consumer_root`` locates a ``path`` source
        relative to the consumer project. Raises :class:`ResolverError` on any
        failure to reach or read the source."""


# Registered resolvers, consulted in order. The reference git resolver registers
# itself last (as a catch-all for path/url sources); a more specific authority
# resolver registered by a connector is consulted first and claims its own sources.
_REGISTRY: list[Resolver] = []


def register_resolver(resolver: Resolver, *, first: bool = True) -> Resolver:
    """Add ``resolver`` to the registry and return it (usable as a decorator on a
    subclass instance). Connector resolvers register ``first=True`` (the default)
    so an authority-specific resolver is consulted before the git catch-all; the
    reference resolver registers with ``first=False``."""
    if first:
        _REGISTRY.insert(0, resolver)
    else:
        _REGISTRY.append(resolver)
    return resolver


def resolver_for(source: Source) -> Resolver:
    """The registered resolver that handles ``source``, or a :class:`ResolverError`
    naming the source when none does — so an unreachable authority fails fast and
    reads in the composer's own vocabulary."""
    for resolver in _REGISTRY:
        if resolver.handles(source):
            return resolver
    raise ResolverError(
        f"no resolver handles source '{source.namespace}' — its authority has no "
        "registered resolver")


def content_fingerprint(project: Project) -> str:
    """A stable digest of a resolved source's normative content (throughline-compose
    SR-0011, SR-0012).

    Built from the core per-item :func:`~throughline.fingerprint.fingerprint` of
    every item, ordered by UID so the digest is independent of scan order. Two
    resolutions of the same edition yield the same value, and any real change to a
    borrowed item's normative content moves it — an authority-agnostic edition
    marker that a git commit hash or an issue-tracker revision id can stand behind."""
    schema = project.schema
    per_item = sorted(
        f"{item.uid}\x1f{fingerprint(item, schema)}" for item in project.items())
    digest = hashlib.sha256("\x1e".join(per_item).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


# ------------------------------------------------------------ the cache (SR-0233)

def _announce(msg: str) -> None:
    """Say what is being fetched, while it is being fetched (throughline-compose
    SR-0031).

    Standard error, so machine-readable output on stdout is unaffected. Only the
    cold-cache path calls this, which is what keeps it honest as a progress notice
    rather than noise: a run that prints nothing is a run that had nothing slow to
    do, and every run that does have a network fetch ahead of it says so first."""
    print(f"tl: {msg}", file=sys.stderr, flush=True)


def cache_root() -> Path:
    """The per-user source cache, outside any project tree (SR-0233).

    Honours ``TL_CACHE`` (and the name throughline-compose read, ``TL_COMPOSE_CACHE``)
    for tests and CI; otherwise ``XDG_CACHE_HOME`` or ``~/.cache``.
    """
    override = os.environ.get(CACHE_ENV) or os.environ.get(LEGACY_CACHE_ENV)
    if override:
        return Path(override)
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "throughline" / "sources"


def cache_only() -> bool:
    """Whether the environment asks to compose from the cache without asking any
    origin anything (SR-0233): ``TL_OFFLINE``, or the name throughline-compose read,
    ``TL_COMPOSE_OFFLINE``. The parameter form is ``resolve_source(...,
    cache_only=True)`` and :class:`GitResolver` ``(cache_only=True)``."""
    for name in (OFFLINE_ENV, LEGACY_OFFLINE_ENV):
        value = os.environ.get(name, "").strip().lower()
        if value:
            return value in {"1", "true", "yes", "on"}
    return False


def _slug(text: str) -> str:
    return _SLUG_RE.sub("-", text).strip("-") or "x"


def _cache_dir(url: str, ref: str) -> Path:
    # Key by (url, ref). A short hash guarantees uniqueness; a readable slug of the
    # url's last segment and the ref makes the directory legible on disk.
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    # The last segment on either separator, so a local repository named by a
    # Windows path does not put the whole path into the directory name.
    tail = _slug(re.split(r"[/\\]", url.rstrip("/\\"))[-1].removesuffix(".git"))
    return cache_root() / f"{tail}-{digest}@{_slug(ref)}"


def _git(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """Run git, or refuse in the Tool's words saying which case it is (SR-0232).

    Git missing from the path and a platform that runs no subprocess at all are two
    different failures with two different remedies, so the sentence names the one
    that happened rather than offering a remedy for the other. ``FileNotFoundError``
    is the first; the plain ``OSError`` a host such as Pyodide raises is the second,
    and it used to escape uncaught (throughline-compose issue #5)."""
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd) if cwd else None,
            capture_output=True, text=True,
        )
    except NotADirectoryError as e:
        raise ResolverError(f"cannot run git in {cwd}: {e.strerror or e}") from e
    except FileNotFoundError as e:
        # A failed change of directory arrives as the same exception with the
        # directory as its filename; that is the cache's fault, not git's absence.
        if cwd is not None and e.filename is not None and str(e.filename) == str(cwd):
            raise ResolverError(f"cannot run git in {cwd}: {e.strerror or e}") from e
        raise ResolverError(
            "git is not installed here; it is required to fetch url sources") from e
    except OSError as e:
        raise ResolverError(
            f"git could not be started here ({e}), which is what a platform that "
            "runs no subprocess reports; supply a resolver, or stage the source "
            f"and compose from the cache ({OFFLINE_ENV}=1)") from e


SPARSE_MARKER = ".tl-sparse"


def _sparse_patterns(root: Path, subdir: str) -> list[str]:
    """The sparse-checkout patterns a source needs (SR-0238): its subdir, the
    document paths its throughline.toml declares under [docs], and the directory
    of every source it declares by path (SR-0387), each relative to the subdir and
    kept within the tree. Read with tomllib: the Tool's own reader of the file is
    `load_project`, which needs the registers this clone has not fetched yet."""
    import posixpath
    import tomllib
    patterns = [f"/{subdir.strip('/')}/"]
    config = root / subdir / "throughline.toml"
    if config.is_file():
        try:
            data = tomllib.loads(config.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError):
            data = {}                     # refused by name when the source is loaded
        paths = (data.get("docs") or {}).get("paths") or []
        sources = data.get("sources") or []
        siblings = [posixpath.join(s.get("path") or "", s.get("subdir") or "")
                    for s in sources if isinstance(s, dict)
                    and isinstance(s.get("path"), str)
                    and isinstance(s.get("subdir") or "", str)]
        for rel, directory in [(doc, False) for doc in paths] + [(p, True) for p in siblings]:
            if not isinstance(rel, str) or not rel.strip():
                continue
            joined = posixpath.normpath(posixpath.join(subdir.strip("/"), rel.strip()))
            if joined.startswith("..") or joined.startswith("/") or joined == ".":
                continue
            patterns.append(f"/{joined}/" if directory else f"/{joined}")
    return patterns


def _sparse_clone(url: str, ref: str, tmp: Path, subdir: str,
                  keep: tuple[str, ...] = ()) -> str | None:
    """A blobless clone at depth one checked out sparsely (SR-0238). Returns None
    when it worked, else git's own words for the step that refused, so the caller
    can fall back to a whole clone and say why.

    ``keep`` is what an earlier sparse fetch of the same edition held: a refetch
    widens the edition, never narrows it, so graphs composed from one edition do
    not evict each other (SR-0387). The patterns then follow each held graph's
    own path sources until nothing new is named.

    The sparse patterns are written to the repository's own sparse-checkout file
    and applied with read-tree, the form every git since 1.7 understands; the
    `sparse-checkout` command's cone and no-cone modes came later and differ
    between the releases CI runs."""
    r = _git("clone", "--filter=blob:none", "--no-checkout", "--depth", "1",
             "--branch", ref, url, str(tmp))
    if r.returncode != 0:
        return r.stderr.strip() or "git clone failed"

    def apply(patterns: list[str]) -> str | None:
        info = tmp / ".git" / "info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "sparse-checkout").write_text("\n".join(patterns) + "\n", encoding="utf-8")
        for args in (("config", "core.sparseCheckout", "true"), ("read-tree", "-mu", "HEAD")):
            r = _git(*args, cwd=tmp)
            if r.returncode != 0:
                return r.stderr.strip() or f"git {args[0]} failed"
        return None

    patterns = list(dict.fromkeys([f"/{subdir.strip('/')}/", *keep]))
    while True:
        why = apply(patterns)
        if why is not None:
            return why
        wider = list(patterns)
        for held in patterns:
            if held.endswith("/"):
                wider += _sparse_patterns(tmp, held.strip("/"))
        wider = list(dict.fromkeys(wider))
        if wider == patterns:
            break
        patterns = wider
    (tmp / SPARSE_MARKER).write_text("\n".join(patterns) + "\n", encoding="utf-8")
    return None


def _sparse_held(dest: Path) -> tuple[str, ...]:
    """The patterns a sparse edition in the cache holds; empty for a whole clone."""
    marker = dest / SPARSE_MARKER
    if not marker.is_file():
        return ()
    return tuple(marker.read_text(encoding="utf-8").split())


def _sparse_covers(dest: Path, subdir: str | None) -> bool:
    """Whether a cached edition, fetched sparsely, holds what this source needs:
    a whole clone covers everything; a sparse one covers its own subdir."""
    marker = dest / SPARSE_MARKER
    if not marker.is_file():
        return True
    held = marker.read_text(encoding="utf-8").split()
    return subdir is not None and f"/{subdir.strip('/')}/" in held


def _fetch(url: str, ref: str, dest: Path, *, subdir: str | None = None,
           keep: tuple[str, ...] = ()) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".fetch-", dir=dest.parent))
    try:
        # A source with a subdir needs that directory and the documents it
        # declares, not the repository around them (SR-0238).
        if subdir:
            why = _sparse_clone(url, ref, tmp, subdir, keep)
            if why is None:
                _publish(tmp, dest)
                return
            _announce(f"git here cannot make a partial clone ({why}) — fetching the whole repository once")
            shutil.rmtree(tmp, ignore_errors=True)
            tmp = Path(tempfile.mkdtemp(prefix=".fetch-", dir=dest.parent))
        # --branch accepts a tag or branch name; a bare commit SHA needs a second
        # step, so fall back to a full clone + checkout when the pinned clone fails.
        r = _git("clone", "--depth", "1", "--branch", ref, url, str(tmp))
        if r.returncode != 0:
            shutil.rmtree(tmp, ignore_errors=True)
            tmp = Path(tempfile.mkdtemp(prefix=".fetch-", dir=dest.parent))
            r = _git("clone", url, str(tmp))
            if r.returncode != 0:
                raise ResolverError(
                    f"could not clone {url}: {r.stderr.strip() or 'git clone failed'}")
            co = _git("checkout", ref, cwd=tmp)
            if co.returncode != 0:
                raise ResolverError(
                    f"ref '{ref}' not found in {url}: "
                    f"{co.stderr.strip() or 'git checkout failed'}")
        _publish(tmp, dest)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


def _publish(tmp: Path, dest: Path) -> None:
    """Swap a materialised checkout into place, leaving no window where it is absent.

    Deleting ``dest`` and then moving ``tmp`` onto it would be simpler and is wrong
    here: the cache is a per-user store shared by every project on the host, and a
    refetch happens on any run whose ref has moved — so a second process is quite
    likely to be reading ``dest`` exactly while it is replaced. On self-hosted
    runners that share one cache across many composition gates, that is a routine
    collision rather than a theoretical one.

    Two renames within a single directory avoid it. A reader sees either the old tree
    or the new one and never a partial or missing one, and a reader that already
    opened the old tree keeps a valid tree for as long as it holds it, because the
    unlink happens only after the directory is out of the way. If the swap itself
    fails the old checkout goes back, so a failed refetch costs nothing.
    """
    stale = dest.with_name(f".stale-{uuid4().hex[:8]}-{dest.name}")
    displaced = dest.exists()
    if displaced:
        os.replace(dest, stale)
    try:
        os.replace(tmp, dest)
    except BaseException:
        if displaced:
            os.replace(stale, dest)
        raise
    if displaced:
        shutil.rmtree(stale, ignore_errors=True)


def _head(dest: Path) -> str:
    """The commit checked out in a cached source, or "" if it cannot be read."""
    r = _git("rev-parse", "HEAD", cwd=dest)
    return r.stdout.strip() if r.returncode == 0 else ""


def _names_commit(ref: str, head: str) -> bool:
    """Whether ``ref`` is the commit id of ``head`` — abbreviated or in full.

    Matching against the cached head, rather than testing the ref for hex on its
    own, is what makes this safe: a tag legitimately named like an abbreviated sha
    fails the comparison and is revalidated as the name it is."""
    return bool(_SHA_RE.match(ref)) and head.startswith(ref.lower())


def _remote_commit(url: str, ref: str) -> str:
    """The commit ``ref`` currently points to at ``url`` (throughline-compose
    SR-0043).

    Annotated tags are peeled. git reports both ``refs/tags/x`` and
    ``refs/tags/x^{}`` for one such tag, and only the second is the commit — the
    first is the tag object, which never equals a cached checkout's HEAD and would
    otherwise make every run look like a moved ref.
    """
    if ref.startswith("refs/"):
        patterns = [ref, f"{ref}^{{}}"]
    else:
        # Fully-qualified rather than bare, so the pattern cannot also match an
        # unrelated ref that merely ends in the same path component.
        patterns = [f"refs/heads/{ref}", f"refs/tags/{ref}", f"refs/tags/{ref}^{{}}"]
    r = _git("ls-remote", url, *patterns)
    if r.returncode != 0:
        raise ResolverError(
            f"could not reach {url} to check whether ref '{ref}' has moved: "
            f"{r.stderr.strip() or 'git ls-remote failed'}. Set {OFFLINE_ENV}=1 to "
            "compose from the cache without checking.")
    found: dict[str, str] = {}
    for line in r.stdout.splitlines():
        sha, _, name = line.partition("\t")
        name = name.strip()
        if not name:
            continue
        peeled = name.endswith("^{}")
        base = name[:-3] if peeled else name
        if peeled or base not in found:
            found[base] = sha.strip()
    if not found:
        raise ResolverError(f"ref '{ref}' no longer exists in {url}")
    if len(found) > 1:
        raise ResolverError(
            f"ref '{ref}' is ambiguous in {url} — it matches "
            f"{', '.join(sorted(found))}. Qualify it as a full refs/… path.")
    return next(iter(found.values()))


def _revalidate(source: Source, dest: Path, *, offline: bool) -> None:
    """Refetch a cached source whose ref has moved since it was fetched
    (throughline-compose SR-0043)."""
    assert source.url is not None and source.ref is not None
    head = _head(dest)
    if head and _names_commit(source.ref, head):
        return
    if offline:
        return
    current = _remote_commit(source.url, source.ref)
    if current == head:
        return
    _announce(f"source '{source.namespace}' ref {source.ref} moved "
              f"{head[:9] or 'unknown'} -> {current[:9]} — refetching")
    _fetch(source.url, source.ref, dest, subdir=source.subdir,
           keep=_sparse_held(dest))
    _announce(f"resolved source '{source.namespace}'")


def _descend(root: Path, source: Source) -> Path:
    """Apply an optional ``subdir`` (throughline-compose SR-0008), returning the
    project directory.

    ``subdir`` is validated relative and non-escaping at parse time; here we also
    confirm it stays within ``root`` after resolution (defence in depth against a
    symlink in the fetched tree) and that it is itself a throughline project.
    """
    if not source.subdir:
        return root
    target = (root / source.subdir).resolve()
    root_resolved = root.resolve()
    if root_resolved != target and root_resolved not in target.parents:
        raise ResolverError(
            f"source '{source.namespace}' subdir '{source.subdir}' escapes the "
            "source root")
    if not target.is_dir():
        raise ResolverError(
            f"source '{source.namespace}' subdir '{source.subdir}' does not exist")
    return target


def resolve_source(source: Source, consumer_root: Path, *,
                   cache_only: bool | None = None) -> Path:
    """Return the local directory a source composes from (SR-0233).

    ``path`` sources resolve relative to ``consumer_root`` and touch neither git nor
    the network; ``url`` sources are fetched (once) into the per-user cache. An
    optional ``subdir`` then selects the throughline project within that tree.
    ``cache_only`` is the switch as a parameter; ``None`` reads it from the
    environment (:func:`cache_only`).
    """
    if not source.is_remote:
        assert source.path is not None
        local = (consumer_root / source.path).resolve()
        if not local.is_dir():
            raise ResolverError(
                f"source '{source.namespace}' path does not exist: {local}")
        project = _descend(local, source)
        if not (project / "throughline.toml").is_file():
            raise ResolverError(
                f"source '{source.namespace}' at {project} is not a throughline "
                "project (no throughline.toml)")
        return project

    offline = globals()["cache_only"]() if cache_only is None else cache_only
    assert source.url is not None and source.ref is not None
    dest = _cache_dir(source.url, source.ref)
    if dest.is_dir() and (dest / ".git").exists() and not _sparse_covers(dest, source.subdir):
        # Fetched sparsely for another subdir: this source needs more of the tree (SR-0238).
        if offline:
            raise ResolverError(
                f"source '{source.namespace}' subdir '{source.subdir}' is not in the sparse "
                f"cache of {source.url}@{source.ref} and {OFFLINE_ENV} forbids fetching it.")
        _announce(f"source '{source.namespace}' needs more of {source.url}@{source.ref} "
                  "than the cache holds — refetching")
        _fetch(source.url, source.ref, dest, subdir=source.subdir,
               keep=_sparse_held(dest))
        _announce(f"resolved source '{source.namespace}'")
    elif dest.is_dir() and (dest / ".git").exists():
        _revalidate(source, dest, offline=offline)
    else:
        if offline:
            # Cache-only has to mean it. Fetching here because the cache happens to
            # be cold would make the switch a preference rather than a guarantee,
            # and the caller who set it is precisely the one who cannot fetch.
            raise ResolverError(
                f"source '{source.namespace}' is not in the cache and "
                f"{OFFLINE_ENV} forbids fetching it: {source.url}@{source.ref}. "
                f"Unset {OFFLINE_ENV} to fetch it once, then set it again.")
        if dest.exists():  # partial/corrupt leftover
            shutil.rmtree(dest, ignore_errors=True)
        # The clone is the only slow thing composition does, and it happens before
        # any checking has begun — so a first run against an unfetched source used
        # to sit silent for the whole of it. Announced before, not after.
        _announce(f"resolving source '{source.namespace}' from "
                  f"{source.url}@{source.ref} (not cached — fetching)")
        _fetch(source.url, source.ref, dest, subdir=source.subdir)
        _announce(f"resolved source '{source.namespace}'")
    project = _descend(dest, source)
    if not (project / "throughline.toml").is_file():
        loc = f"{source.url}@{source.ref}"
        if source.subdir:
            loc += f" (subdir '{source.subdir}')"
        raise ResolverError(
            f"source '{source.namespace}' at {loc} is not a throughline project "
            "(no throughline.toml)")
    return project


# --------------------------------------------- the reference resolver (SR-0232)

class GitResolver(Resolver):
    """Resolve ``path`` and ``url`` (git) sources — the reference resolver, and the
    default of the resolver parameter (SR-0226, SR-0232).

    A thin adapter: the fetch and cache mechanics are :func:`resolve_source`, the
    graph loading is the Tool's tolerant read-only reader, and the result is wrapped
    in a :class:`ResolvedSource` with a content fingerprint of the edition read.
    ``cache_only`` fixes the switch for this instance; ``None`` reads it from the
    environment on each resolution."""

    def __init__(self, *, cache_only: bool | None = None) -> None:
        self._cache_only = cache_only

    def handles(self, source: Source) -> bool:
        # Every declared source is a path or a url today; an authority resolver
        # registered by a connector claims its own sources ahead of this catch-all.
        return source.path is not None or source.url is not None

    def resolve(self, source: Source, consumer_root: Path) -> ResolvedSource:
        src_dir = resolve_source(source, consumer_root, cache_only=self._cache_only)
        try:
            # A source is read-only: load it through the tolerant multi-major reader
            # (throughline-compose SR-0017), so a source pinned at an older on-disk
            # major composes without being forced to migrate first. The strict
            # single-major gate applies only to the consumer project being operated
            # on, never here.
            project = read_project(src_dir)
        except ProjectError as e:
            where = f"{source.url}@{source.ref}" if source.is_remote else source.path
            raise ResolverError(
                f"source '{source.namespace}' at {where}: {e}") from e
        return ResolvedSource(
            project=project, fingerprint=content_fingerprint(project))


# The reference resolver is the catch-all: registered last so a connector's
# authority-specific resolver is consulted first (register_resolver default).
register_resolver(GitResolver(), first=False)
