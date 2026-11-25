"""A run's pull requests: after its feature branch is pushed to a repository on GitLab or Azure DevOps (app/delivery.py
commit), a draft merge/pull request into the base branch is opened as the person who committed (or the open one is
reused); the gates that review built code (Approve domain service, orchestrator, release) show its pipelines' checks.
The platforms' CI runs the checks (build, module boundaries, acceptance and parity tests, switch coverage); the
Studio only shows them, and people decide at the gate.

What the Studio keeps, per repository in the run's delivery record: {"pull_request": {platform, id, url, state, draft,
source_branch, target_branch, title, merge_sha, checked_at}} or {"pull_request_error": why it couldn't be opened}. The
state is read again from the platform when someone looks (at most every CACHE_SECONDS), so a merge is noticed then.
Nothing here fails a commit: a pull request that can't be opened is shown with the reason, and opened again on request.
"""

import logging
import threading
import time
from datetime import UTC, datetime

from app import git_platform
from app.db.models import Run, User
from app.db.session import emit, session_scope
from app.git_platform import PlatformError

log = logging.getLogger(__name__)

CACHE_SECONDS = 30
_cache: dict[tuple[str, str], tuple[float, dict]] = {}  # (run, repository key) -> (when, what was read)
_cache_lock = threading.Lock()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _record(run_id: str, key: str) -> tuple[Run, dict] | None:
    with session_scope() as s:
        run = s.get(Run, run_id)
        if run is None:
            return None
        record = ((run.delivery or {}).get("repos") or {}).get(key)
        s.expunge(run)
        return (run, dict(record)) if record else None


def _save(run_id: str, key: str, **changes) -> None:
    with session_scope() as s:
        run = s.get(Run, run_id)
        delivery = dict(run.delivery or {})
        repos_done = dict(delivery.get("repos") or {})
        record = {**(repos_done.get(key) or {}), **changes}
        for name, value in changes.items():
            if value is None:
                record.pop(name, None)
        repos_done[key] = record
        run.delivery = {**delivery, "repos": repos_done}


def _description(run: Run, record: dict, by: str) -> str:
    steps = ", ".join(d.get("title") or d["key"] for d in run.stage_defs if d.get("code"))
    return (f"Migration of **{run.domain} / {run.operation}**, made by Migration Studio (run `{run.id}`).\n\n"
            f"Steps that changed code: {steps or 'none'}.\n\nCommitted by {by}: {record.get('message') or ''}\n\n"
            "Draft until the run's gates approve it; the pipelines' checks are shown at those gates.")


def open_for(run_id: str, key: str, user_id: int) -> dict | None:
    """After a push: open (or find) the draft pull request of the repository's feature branch into its base branch.
    None when the repository is on no platform we know (a local path, GitHub)."""
    found = _record(run_id, key)
    if found is None:
        return None
    run, record = found
    if record.get("status") != "pushed" or not record.get("branch") or not record.get("base_branch"):
        return None
    try:
        client = git_platform.client_for(run.project, record["repository"], user_id)
        if client is None:
            return None
        existing = record.get("pull_request")
        if existing and existing.get("state") == "open" and existing.get("source_branch") == record["branch"]:
            pr = client.get(existing["id"])  # pushed again: the same pull request shows the new commits
            opened = False
        else:
            with session_scope() as s:
                by = s.get(User, user_id).display_name
            pr = client.open(record["branch"], record["base_branch"],
                             f"Migrate {run.domain}/{run.operation}", _description(run, record, by))
            opened = not existing or existing.get("id") != pr.id
    except PlatformError as e:
        _save(run_id, key, pull_request_error=f"Couldn't open the pull request: {e}")
        emit(run_id, "log", f"Couldn't open a pull request for {record.get('name') or key}: {e}")
        return None
    data = {**pr.model_dump(), "checked_at": _now()}
    _save(run_id, key, pull_request=data, pull_request_error=None)
    with _cache_lock:
        _cache.pop((run_id, key), None)
    if opened:
        kind = "merge request" if pr.platform == "gitlab" else "pull request"
        emit(run_id, "status", f"Opened {'draft ' if pr.draft else ''}{kind} #{pr.id} in "
                               f"{record.get('name') or key}: {pr.url}")
    return data


def _status(run: Run, key: str, record: dict, user_id: int | None) -> dict:
    pr = record["pull_request"]
    out = {"repo": key, "name": record.get("name") or key, "pull_request": pr, "checks": [], "summary": "none",
           "error": None}
    with _cache_lock:
        hit = _cache.get((run.id, key))
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    try:
        # as the person looking, or else the one who committed (their token opened it)
        client = None
        for who in dict.fromkeys(u for u in (user_id, record.get("by_id")) if u is not None):
            try:
                client = git_platform.client_for(run.project, record["repository"], who)
                break
            except PlatformError:
                continue
        if client is None:
            raise PlatformError("nobody involved has an access token for its host")
        latest = client.get(pr["id"])
        checks = client.checks(pr["id"])
        out["checks"] = [c.model_dump() for c in checks]
        out["summary"] = git_platform.summary(checks)
        fresh = {**latest.model_dump(), "checked_at": _now()}
        if (pr.get("state"), pr.get("merge_sha")) != (fresh["state"], fresh["merge_sha"]):
            _save(run.id, key, pull_request=fresh)
            if fresh["state"] == "merged" and pr.get("state") != "merged":
                emit(run.id, "status", f"{out['name']}: #{latest.id} was merged into {latest.target_branch}"
                                       f"{' as ' + latest.merge_sha[:10] if latest.merge_sha else ''}")
                from app import reservations
                reservations.release(run.id, f"#{latest.id} was merged", repository=record["repository"])
            elif fresh["state"] == "closed" and pr.get("state") != "closed":
                emit(run.id, "status", f"{out['name']}: #{latest.id} was closed without merging")
        out["pull_request"] = fresh
    except PlatformError as e:
        out["error"] = f"Couldn't read it from {git_platform.KINDS.get(pr.get('platform'), 'the platform')}: {e}"
    with _cache_lock:
        _cache[(run.id, key)] = (time.monotonic(), out)
    return out


def statuses(run_id: str, user_id: int | None) -> list[dict]:
    """The run's pull requests with their checks, read from the platforms (cached briefly), and the repositories
    where one couldn't be opened."""
    with session_scope() as s:
        run = s.get(Run, run_id)
        records = dict(((run.delivery or {}).get("repos") or {})) if run else {}
        s.expunge(run)
    result = []
    for key, record in records.items():
        if record.get("pull_request"):
            result.append(_status(run, key, record, user_id))
        elif record.get("pull_request_error"):
            result.append({"repo": key, "name": record.get("name") or key, "pull_request": None, "checks": [],
                           "summary": "none", "error": record["pull_request_error"]})
    return result


def forget(run_id: str) -> None:
    with _cache_lock:
        for k in [k for k in _cache if k[0] == run_id]:
            _cache.pop(k, None)
