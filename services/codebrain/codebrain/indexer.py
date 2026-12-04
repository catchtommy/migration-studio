"""Indexing a repository at a commit: list its files, parse the ones no earlier commit had (by blob), record which
files the commit has, then resolve its references into edges. The baseline index and every post-merge sync are
the same call: a sync only parses what the merge changed."""

import logging
import re
import threading
from pathlib import Path

from sqlalchemy import delete, insert, select

from codebrain import gitsrc
from codebrain.db import Blob, Edge, Manifest, Node, Ref, Repo, Snapshot, session, utcnow
from codebrain.parsing import PARSER_VERSION, language, parse
from codebrain.resolve import resolve_snapshot

log = logging.getLogger(__name__)

SUFFIXES = (".java", ".xml", ".jsp", ".jspf", ".tag")
BATCH = 400  # blobs read from git at a time
SKIP = "skip"  # a blob read and found to be nothing the graph indexes (an XML that's no mapper, ...)


class IndexingError(RuntimeError):
    pass


def add_repo(project: str, repo_id: str, path: str, role: str, url: str = "", domain: str | None = None) -> None:
    """Register (or update) a repository: the monolith, or a service and the domain it serves."""
    if role not in ("monolith", "service"):
        raise IndexingError("role must be monolith or service")
    with session() as s:
        repo = s.execute(select(Repo).where(Repo.project == project, Repo.repo_id == repo_id)).scalar()
        if repo is None:
            s.add(Repo(project=project, repo_id=repo_id, path=path, role=role, url=url, domain=domain or None))
        else:
            repo.path, repo.role, repo.url = path, role, url or repo.url
            repo.domain = domain or repo.domain


def _indexed(s, blobs: list[str]) -> set[str]:
    """The blobs the graph has nodes for (in chunks: Oracle takes at most 1000 values in an IN list)."""
    out: set[str] = set()
    for i in range(0, len(blobs), 1000):
        out |= {b for b, lang in s.execute(select(Blob.blob_sha, Blob.lang).where(
            Blob.blob_sha.in_(blobs[i:i + 1000]))) if lang != SKIP}
    return out


def _parse_new(s, repo_path: Path, files: list[tuple[str, str]]) -> int:
    """Parse the blobs no earlier commit had; returns how many."""
    wanted = {blob: path for path, blob in files if path.lower().endswith(SUFFIXES)}
    known, stale = set(), []
    blobs = list(wanted)
    for i in range(0, len(blobs), 1000):
        for blob, version in s.execute(select(Blob.blob_sha, Blob.parser).where(Blob.blob_sha.in_(blobs[i:i + 1000]))):
            (known.add if version == PARSER_VERSION else stale.append)(blob)
    for i in range(0, len(stale), 1000):  # parsed by an older parser: parsed again below
        chunk = stale[i:i + 1000]
        s.execute(delete(Ref).where(Ref.blob_sha.in_(chunk)))
        s.execute(delete(Node).where(Node.blob_sha.in_(chunk)))
        s.execute(delete(Blob).where(Blob.blob_sha.in_(chunk)))
    new = [b for b in blobs if b not in known]
    for i in range(0, len(new), BATCH):
        contents = gitsrc.read_blobs(repo_path, new[i:i + BATCH])
        for blob, content in contents.items():
            path = wanted[blob]
            lang = language(path, content[:4000])
            if lang is None:
                s.add(Blob(blob_sha=blob, lang=SKIP, parser=PARSER_VERSION))
                continue
            try:
                parsed = parse(lang, path, content)
            except Exception as e:  # noqa: BLE001 - a file that won't parse is recorded, the rest goes on
                log.warning("Couldn't parse %s (%s): %s", path, blob[:10], e)
                s.add(Blob(blob_sha=blob, lang=lang, error=str(e)[:2000], parser=PARSER_VERSION))
                continue
            s.add(Blob(blob_sha=blob, lang=lang, parser=PARSER_VERSION))
            rows = [Node(blob_sha=blob, kind=n.kind, fqn=n.fqn, name=n.name, start_line=n.start_line,
                         end_line=n.end_line, attrs=n.attrs) for n in parsed.nodes]
            s.add_all(rows)
            s.flush()
            ids = [r.id for r in rows]
            refs = []
            for r in parsed.refs:
                attrs = dict(r.attrs)
                if "local" in attrs:  # a reference within the file: to the node it names
                    attrs["dst"] = ids[attrs.pop("local")]
                refs.append({"blob_sha": blob, "src_node": ids[r.src], "kind": r.kind, "target": r.target,
                             "line": r.line, "attrs": attrs})
            if refs:
                s.execute(insert(Ref), refs)
        s.flush()
    return len(new)


FULL_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


def _resolve(s, repo: Repo, repo_path: Path, ref: str) -> str:
    """The commit `ref` names. A branch or tag is fetched first (its latest); a commit the copy doesn't have yet (a
    merge CI reports) is fetched for. A copy that can't be fetched (offline) is read as it is."""
    if FULL_SHA.match(ref):
        try:
            return gitsrc.resolve(repo_path, ref)
        except gitsrc.GitError:
            pass  # not fetched yet: fetch, below
    fetch_error = None
    try:
        gitsrc.fetch(repo_path)
    except gitsrc.GitError as e:
        fetch_error = str(e)
    try:
        return gitsrc.resolve(repo_path, ref)
    except gitsrc.GitError as e:
        message = f"{ref} isn't in {repo.repo_id}'s copy at {repo_path}" + (
            f", and fetching it failed: {fetch_error}" if fetch_error else " even after fetching it")
        repo.sync_status, repo.sync_error = "failed", message[:4000]
        s.commit()
        raise IndexingError(message) from e


def _advance(repo: Repo, repo_path: Path, sha: str, current: bool = False) -> None:
    """The repository's synced commit moves forward only: indexing an older commit (a run's pinned commit, a release
    branch) adds its snapshot without making the graph's default answers older. With `current`, the commit becomes
    the synced one whatever came before (the project works on another branch now)."""
    synced = repo.synced_sha
    if current or synced is None or synced == sha or gitsrc.is_ancestor(repo_path, synced, sha):
        repo.synced_sha = sha
    repo.sync_status, repo.sync_error = "synced", None


_repo_locks: dict[tuple[str, str], threading.Lock] = {}
_repo_locks_guard = threading.Lock()


def index(project: str, repo_id: str, ref: str, current: bool = False) -> dict:
    """Index the repository at a commit (or a branch/tag, resolved to its commit). Returns the snapshot's stats.
    One commit of a repository at a time: two merges synced together share the files they both add, which the
    second then finds parsed (instead of both inserting them). `current`: the commit becomes the synced one even when
    it doesn't follow the synced one (_advance)."""
    with _repo_locks_guard:
        lock = _repo_locks.setdefault((project, repo_id), threading.Lock())
    with lock:
        return _index(project, repo_id, ref, current)


def _parsed_by_older(s, snapshot_id: int) -> bool:
    """Whether some file of the commit was parsed by an older parser: syncing it again parses it again (a Code Brain
    upgraded to read more, such as scheduled jobs, reads the commits it has already indexed)."""
    return s.execute(select(Manifest.blob_sha).join(Blob, Blob.blob_sha == Manifest.blob_sha).where(
        Manifest.snapshot_id == snapshot_id, Blob.parser != PARSER_VERSION).limit(1)).first() is not None


def _index(project: str, repo_id: str, ref: str, current: bool = False) -> dict:
    with session() as s:
        repo = s.execute(select(Repo).where(Repo.project == project, Repo.repo_id == repo_id)).scalar()
        if repo is None:
            raise IndexingError(f"Unknown repository {repo_id!r} in project {project!r}")
        repo_path = Path(repo.path)
        sha = _resolve(s, repo, repo_path, ref)
        snap = s.execute(select(Snapshot).where(Snapshot.repo_pk == repo.id, Snapshot.sha == sha)).scalar()
        if snap is not None and snap.status == "ready" and not _parsed_by_older(s, snap.id):
            _advance(repo, repo_path, sha, current)
            return {"sha": sha, **(snap.stats or {}), "reused": True}
        if snap is None:
            snap = Snapshot(repo_pk=repo.id, sha=sha)
            s.add(snap)
        snap.status, snap.error, snap.started_at, snap.finished_at = "indexing", None, utcnow(), None
        repo.sync_status = "syncing"
        s.flush()
        snap_id, repo_pk = snap.id, repo.id
    try:
        with session() as s:
            files = gitsrc.files(repo_path, sha)
            parsed = _parse_new(s, repo_path, files)
            s.execute(delete(Manifest).where(Manifest.snapshot_id == snap_id))
            indexed = _indexed(s, list({blob for _, blob in files}))
            manifest = [{"snapshot_id": snap_id, "path": path, "blob_sha": blob} for path, blob in files
                        if blob in indexed]
            for i in range(0, len(manifest), 5000):
                s.execute(insert(Manifest), manifest[i:i + 5000])
            stats = {"files": len(manifest), "parsed": parsed, **resolve_snapshot(s, snap_id)}
            snap = s.get(Snapshot, snap_id)
            snap.status, snap.stats, snap.finished_at = "ready", stats, utcnow()
            _advance(s.get(Repo, repo_pk), repo_path, sha, current)
        return {"sha": sha, **stats, "reused": False}
    except Exception as e:
        with session() as s:
            snap = s.get(Snapshot, snap_id)
            snap.status, snap.error, snap.finished_at = "failed", str(e)[:4000], utcnow()
            s.execute(delete(Edge).where(Edge.snapshot_id == snap_id))
            repo = s.get(Repo, repo_pk)
            repo.sync_status, repo.sync_error = "failed", str(e)[:4000]
        raise
