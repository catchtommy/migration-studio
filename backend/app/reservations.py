"""Monolith files held by the runs that will change them, so two runs never carve out or reroute the same code at once,
and a code graph that is behind main never steers a run's first code step.

When a run reaches its first step that changes the monolith's code (after its branches are confirmed, before the
agent starts), it reserves what its steps will change:
- with a code graph: the feature's files and the files that call into them (to reroute), from the graph's impact
  analysis at the commit the run reads. Shared code (a file three or more classes outside the feature use: the graph
  lists it with the hotspots, not with the feature's files) is not reserved: other runs touch it too, so reserving it
  would make them all wait; the steps' guardrails keep such changes small;
- the paths named in the run's inputs (Agent inputs), with or without a graph.

If another run holds one of those files (or a folder containing it), the run waits: it shows what for, and tries again
every `RETRY_SECONDS`, without holding a worker meanwhile. Before reserving, it also waits while the code graph's copy
of the monolith is behind the base branch (asking it to sync first), so impact and task packs describe the code the
run changes.

A run releases its files when the merge request of its monolith branch is merged (seen on GitLab/Azure DevOps,
app/pull_requests.py), when it completes without a pull request to wait for, when it is deleted or started over, or
when an admin releases them. Runs whose code steps change only their own service repositories reserve nothing.
"""

import logging
import subprocess
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app import delivery, repos, settings_store
from app.db.models import FileReservation, Run, utcnow
from app.db.session import emit, session_scope
from app.tools import git_ops

log = logging.getLogger(__name__)

RETRY_SECONDS = 60
GRAPH_WAIT_MINUTES = 20  # a code graph still behind after this long: the step goes on (and says so)
GRAPH_REASON = "The code graph"  # how a wait for the graph starts its reason
SHOWN = 20  # files listed in a wait's reason


class Waiting(Exception):
    """The run's code step can't start yet (files held by other runs, a code graph behind main): it tries again."""

    def __init__(self, reason: str, files: list[str] | None = None, runs: list[dict] | None = None):
        super().__init__(reason)
        self.reason, self.files, self.runs = reason, files or [], runs or []


def _norm(url: str) -> str:
    return (url or "").strip().rstrip("/").removesuffix(".git").lower()


def overlaps(a: str, b: str) -> bool:
    """The same file, or one inside a folder ("dir/") the other names."""
    a, b = a.strip("/") + ("/" if a.endswith("/") else ""), b.strip("/") + ("/" if b.endswith("/") else "")
    return a == b or (a.endswith("/") and b.startswith(a)) or (b.endswith("/") and a.startswith(b))


def _graph_on(project: str) -> bool:
    return (settings_store.get_project(project).get("codebrain_provider") or "none") != "none"


def _monolith(run: Run) -> str | None:
    url = delivery.run_repository(run) or (run.legacy or {}).get("url")
    if not url or not delivery.changes_monolith(run.stage_defs, run.domain, run.project, url):
        return None
    return url


def _wanted(run: Run, monolith: str) -> dict[str, str]:
    """path -> why, for the files the run's steps will change in the monolith."""
    wanted: dict[str, str] = {}
    for path in (run.inputs or {}).get("paths") or []:
        if isinstance(path, str) and path.strip():
            wanted[path.strip().lstrip("/")] = "named in the run's inputs"
    if not _graph_on(run.project):
        return wanted
    from app.codebrain import get_codebrain
    from app.codebrain.models import FeatureRef

    brain = get_codebrain(run.project)
    status = brain.status(run.project)
    ours = {r.repo_id for r in status.repos if r.role == "monolith"} if status.available else set()
    impact = brain.impact(run.project, feature=FeatureRef(domain=run.domain, key=run.operation),
                          sha=(run.legacy or {}).get("sha") or run.base_sha)
    if not impact.available:
        emit(run.id, "log", f"Reserving files without the code graph ({impact.message}): only the run's own paths")
        return wanted
    # A deprecated module's code (all traffic on its service) is to delete, not to change: no run holds it
    dead = {f.path for f in impact.files if f.lifecycle == "deprecated"}
    for f in impact.files:
        if f.path not in dead and (not ours or not f.repo or f.repo in ours):
            wanted.setdefault(f.path, f.reason or "the feature's code")
    for caller in impact.callers:
        if caller.lifecycle == "deprecated":
            dead.update(c.path for c in caller.citations)
            continue
        for c in caller.citations:
            if c.path not in dead and (not ours or not c.repo or c.repo in ours):
                wanted.setdefault(c.path, f"calls the feature's code ({caller.name})")
    if dead:
        emit(run.id, "log", f"Not reserving {len(dead)} file(s) of deprecated modules: code to delete, not to change")
    return wanted


def _graph_behind(run: Run, monolith: str) -> str | None:
    """Why the code graph is too far behind the monolith's base branch to start, or None. It's asked to sync."""
    if not _graph_on(run.project):
        return None
    from app.codebrain import get_codebrain

    brain = get_codebrain(run.project)
    status = brain.status(run.project)
    repo = next((r for r in status.repos if r.role == "monolith"), None) if status.available else None
    if repo is None or not repo.synced_sha:
        return None  # nothing to compare: the steps go on (the graph says what it lacks itself)
    if repo.status == "failed":  # waiting would never end: go on with the graph as it is, and say so
        emit(run.id, "log", f"The code graph's last sync of {repo.repo_id} failed (Code graph → Sync status says "
                            f"why): this step goes on with the graph at {repo.synced_sha[:10]}")
        return None
    mirror = repos.mirror_dir(run.project, monolith)
    if not mirror.is_dir():
        return None  # no copy to compare with yet
    branch = run.base_branch or "HEAD"

    def git(*args) -> str | None:
        proc = subprocess.run([*git_ops.at(mirror), *args], cwd=mirror, capture_output=True, text=True)
        return proc.stdout.strip() if proc.returncode == 0 else None

    head = git("rev-parse", "--verify", f"{branch}^{{commit}}")
    if not head or head == repo.synced_sha or git("cat-file", "-e", f"{repo.synced_sha}^{{commit}}") is None:
        return None
    if subprocess.run([*git_ops.at(mirror), "merge-base", "--is-ancestor", repo.synced_sha, head], cwd=mirror).returncode:
        return None  # not behind (ahead, or another line): nothing to wait for
    behind = int(git("rev-list", "--count", "--first-parent", f"{repo.synced_sha}..{head}") or 0)
    if behind == 0:
        return None
    ticket = brain.sync(run.project, repo.repo_id, head)
    asked = "it was asked to sync" if ticket.available else f"asking it to sync failed: {ticket.message}"
    return (f"{GRAPH_REASON} is {behind} commit(s) behind {run.base_branch or 'the base branch'} "
            f"({repo.synced_sha[:10]} → {head[:10]}); {asked}")


def held(run_id: str) -> list[FileReservation]:
    with session_scope() as s:
        rows = s.scalars(select(FileReservation).where(FileReservation.run_id == run_id,
                                                       FileReservation.released_at.is_(None))).all()
        for r in rows:
            s.expunge(r)
        return list(rows)


def hold(run_id: str, stage: str) -> None:
    """Before the run's step `stage` changes code: hold the monolith files its steps will change (once per run).
    Raises Waiting when it can't start yet."""
    with session_scope() as s:
        run = s.get(Run, run_id)
        s.expunge(run)
    monolith = _monolith(run)
    if monolith is None or held(run_id) or (run.delivery or {}).get("reservation"):
        _clear_wait(run_id)  # nothing to hold, or held (or found nothing to hold) at an earlier step
        return
    behind = _graph_behind(run, monolith)
    if behind:
        waiting = run.waiting_on or {}
        since = waiting.get("since") if str(waiting.get("reason") or "").startswith(GRAPH_REASON) else None
        if since and datetime.fromisoformat(since) < datetime.now(UTC) - timedelta(minutes=GRAPH_WAIT_MINUTES):
            emit(run_id, "status", f"Going on after waiting {GRAPH_WAIT_MINUTES} minutes for the code graph: {behind}. "
                                   "Its facts may miss the latest merges", stage)
        else:
            raise Waiting(behind)
    wanted = _wanted(run, monolith)
    repo = _norm(monolith)
    with session_scope() as s:
        others = s.scalars(select(FileReservation).where(FileReservation.project == run.project,
                                                         FileReservation.released_at.is_(None),
                                                         FileReservation.run_id != run_id)).all()
        clash = [(path, o) for path in wanted for o in others if _norm(o.repository) == repo and overlaps(path, o.path)]
        if clash:
            blockers = {o.run_id for _, o in clash}
            runs = [{"id": r.id, "domain": r.domain, "operation": r.operation, "status": r.status}
                    for r in s.scalars(select(Run).where(Run.id.in_(blockers)))]
            files = sorted({p for p, _ in clash})
        else:
            for path, why in wanted.items():
                s.add(FileReservation(project=run.project, run_id=run_id, repository=monolith, path=path[:1000],
                                      reason=why[:255]))
    if clash:
        _refresh_blockers(blockers)  # a merge not noticed yet releases them now
        if any(held(b) for b in blockers):
            names = ", ".join(f"{r['domain']}/{r['operation']}" for r in runs)
            raise Waiting(f"{len(files)} file(s) it will change are held by {names} until "
                          f"{'its' if len(runs) == 1 else 'their'} change is merged", files[:SHOWN], runs)
        return hold(run_id, stage)  # released meanwhile: reserve now
    _clear_wait(run_id)
    if wanted:
        _mark(run_id, len(wanted))
        emit(run_id, "log", f"Reserved {len(wanted)} monolith file(s) this run will change, until its change is "
                            f"merged: {', '.join(sorted(wanted)[:10])}{' …' if len(wanted) > 10 else ''}", stage)
    else:
        why = ("the code graph found none of the feature's code (are its entry points registered and matched? "
               "Code graph → Sync status)" if _graph_on(run.project) else
               "there is no code graph, and the run's inputs name no paths")
        _mark(run_id, 0, why)
        emit(run_id, "status", f"Warning: no monolith files are reserved for this run, as {why}. Another run may change "
                               "the same files meanwhile", stage)


def _mark(run_id: str, files: int, warning: str | None = None) -> None:
    """Record that the run took its files (or found none to take), so its later steps don't try again."""
    with session_scope() as s:
        run = s.get(Run, run_id)
        run.delivery = {**(run.delivery or {}), "reservation": {"at": utcnow().isoformat(), "files": files,
                                                               **({"warning": warning} if warning else {})}}


def _unmark(run_id: str) -> None:
    """The run's files were released: a later step that changes the monolith reserves again."""
    with session_scope() as s:
        run = s.get(Run, run_id)
        if run is not None and (run.delivery or {}).get("reservation"):
            run.delivery = {k: v for k, v in run.delivery.items() if k != "reservation"}


def _refresh_blockers(run_ids: set[str]) -> None:
    """The runs holding files: those done with the workflow whose pull request may have been merged meanwhile."""
    from app import pull_requests

    for run_id in run_ids:
        try:
            pull_requests.statuses(run_id, None)  # notices a merge (as the person who committed), which releases
        except Exception:  # noqa: BLE001 - they stay held; tried again at the next attempt
            log.exception("Checking run %s's pull requests failed", run_id)
        with session_scope() as s:
            run = s.get(Run, run_id)
            status = run.status if run is not None else None
        if status is None:
            release(run_id, "the run is gone")
        elif status == "completed" and not _awaits_merge(run_id):
            release(run_id, "the run completed")


def _awaits_merge(run_id: str) -> bool:
    """The run's monolith branch has an open pull request (its files stay held until it is merged)."""
    with session_scope() as s:
        run = s.get(Run, run_id)
        url = _norm(delivery.run_repository(run) or (run.legacy or {}).get("url") or "")
        records = ((run.delivery or {}).get("repos") or {}).values()
    return any(_norm(r.get("repository") or "") == url and (r.get("pull_request") or {}).get("state") == "open"
               for r in records)


def wait(run_id: str, waiting: Waiting) -> datetime:
    """Record what the run waits for (shown on its page); returns when it tries again."""
    retry_at = datetime.now(UTC) + timedelta(seconds=RETRY_SECONDS)
    with session_scope() as s:
        run = s.get(Run, run_id)
        before = run.waiting_on or {}
        run.waiting_on = {"reason": waiting.reason, "files": waiting.files, "runs": waiting.runs,
                          "since": before.get("since") or utcnow().isoformat(), "retry_at": retry_at.isoformat()}
        run.status, run.error = "running", None
    if before.get("reason") != waiting.reason:
        emit(run_id, "status", f"Waiting before its next step changes code: {waiting.reason}")
    return retry_at


def _clear_wait(run_id: str) -> None:
    with session_scope() as s:
        run = s.get(Run, run_id)
        if run is not None and run.waiting_on:
            run.waiting_on = None


def release(run_id: str, why: str, repository: str | None = None) -> int:
    """Release the run's files (in one repository, or all). Returns how many."""
    with session_scope() as s:
        rows = s.scalars(select(FileReservation).where(FileReservation.run_id == run_id,
                                                       FileReservation.released_at.is_(None))).all()
        rows = [r for r in rows if repository is None or _norm(r.repository) == _norm(repository)]
        for r in rows:
            r.released_at, r.released_why = utcnow(), why[:255]
    if rows or repository is None:
        _unmark(run_id)
    if rows:
        emit(run_id, "log", f"Released the {len(rows)} monolith file(s) this run held: {why}")
    return len(rows)


def after_run(run_id: str) -> None:
    """The run's workflow is done (completed): nothing to wait for unless its monolith pull request is open."""
    if held(run_id) and not _awaits_merge(run_id):
        release(run_id, "the run completed")


def forget(run_ids: list[str]) -> None:
    with session_scope() as s:
        s.query(FileReservation).filter(FileReservation.run_id.in_(run_ids)).delete(synchronize_session=False)


def project_reservations(project: str) -> list[dict]:
    """Every file held in the project, by run, for the admin view."""
    with session_scope() as s:
        rows = s.scalars(select(FileReservation).where(FileReservation.project == project,
                                                       FileReservation.released_at.is_(None))
                         .order_by(FileReservation.run_id, FileReservation.path)).all()
        runs = {r.id: r for r in s.scalars(select(Run).where(Run.id.in_({r.run_id for r in rows})))} if rows else {}
        out: dict[str, dict] = {}
        for r in rows:
            run = runs.get(r.run_id)
            entry = out.setdefault(r.run_id, {"run_id": r.run_id, "domain": run.domain if run else None,
                                              "operation": run.operation if run else None,
                                              "status": run.status if run else None, "repository": r.repository,
                                              "since": r.reserved_at.isoformat(), "files": []})
            entry["files"].append({"path": r.path, "reason": r.reason})
        return list(out.values())

