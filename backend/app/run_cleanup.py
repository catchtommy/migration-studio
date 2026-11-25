"""Removing runs with everything recorded for them, for an admin: a project with all its runs, or a feature started
over with another workflow. A run that is working is stopped first: its agent ends at its next turn or tool call
(app/agents/common.py request_stop), a question it waits on is cancelled.

What a run recorded: its stages, documents, approvals, questions and logs, its graph checkpoints and workspace, the
cross-domain dependencies its approved design recorded, and the contracts it recorded that no remaining run's design
uses. A contract another run's design uses stays, as does one already provided (by the monolith or a service) or
deprecated: something was built against it. Code it pushed and documents it published to the monolith's repository
are in git, outside the studio: they are not undone.
"""

import time
from pathlib import Path

from sqlalchemy import or_, select

from app import contracts_store
from app.agents import common
from app.db.models import Approval, Artifact, AuditEvent, Contract, Dependency, Question, Run, StageExecution
from app.db.session import flush_logs, session_scope
from app.orchestrator import questions
from app.tools import git_ops

BUSY = ("running", "awaiting_input")  # a worker thread is using the run
STOP_WAIT = 90.0  # seconds to wait for an agent to reach its next turn or tool call


class StillWorking(RuntimeError):
    pass


def stop(run_ids: list[str], wait: float = STOP_WAIT) -> None:
    """Stop the runs that are working and wait for them to stop. Raises StillWorking when one hasn't stopped in time
    (an AI agent finishing a long model turn): asking again later continues."""
    from app.orchestrator.runner import get_runner

    runner = get_runner()
    working = [run_id for run_id in run_ids if runner.is_active(run_id)]
    for run_id in working:
        common.request_stop(run_id)
        questions.cancel_open(run_id)
    deadline = time.monotonic() + wait
    while working and time.monotonic() < deadline:
        working = [run_id for run_id in working if runner.is_active(run_id)]
        if working:
            time.sleep(0.2)
    if working:
        raise StillWorking(f"{len(working)} run(s) are still finishing what they were doing; they stop at their next "
                           "step. Try again in a minute")


FORGOTTEN = ("proposed", "approved")  # a contract nothing was built against yet goes with the run that recorded it


def remove_orphan_contracts() -> int:
    """Contracts left by runs deleted before deleting a run removed what it recorded (only proposed ones went then):
    the same rule as `delete`, for runs already gone. Returns how many were removed."""
    with session_scope() as s:
        existing = set(s.scalars(select(Run.id)))
        orphans = [c for c in s.scalars(select(Contract).where(Contract.status.in_(FORGOTTEN),
                                                                Contract.run_id.is_not(None)))
                   if c.run_id not in existing]
        used = {p: contracts_store.contracts_used_by_runs(s, p, set()) for p in {c.project for c in orphans}}
        removed = [c for c in orphans if c.key not in used[c.project]]
        for c in removed:
            s.delete(c)
    return len(removed)


def delete(project: str, run_ids: list[str]) -> int:
    """Delete these runs (stopped already) and everything recorded for them. Returns how many were deleted."""
    from app.orchestrator.runner import get_runner

    if not run_ids:
        return 0
    flush_logs()  # log lines still queued for these runs go in first, and are deleted with the rest
    with session_scope() as s:
        runs = s.scalars(select(Run).where(Run.project == project, Run.id.in_(run_ids))).all()
        ids = [r.id for r in runs]
        workspaces = [r.workspace for r in runs if r.workspace]
        used = contracts_store.contracts_used_by_runs(s, project, set(ids))
        for model in (StageExecution, Artifact, Approval, AuditEvent, Question):
            s.query(model).filter(model.run_id.in_(ids)).delete(synchronize_session=False)
        s.query(Dependency).filter(Dependency.project == project, Dependency.run_id.in_(ids)).delete(
            synchronize_session=False)
        for row in s.scalars(select(Contract).where(Contract.project == project, Contract.run_id.in_(ids),
                                                    Contract.status.in_(FORGOTTEN))):
            if row.key not in used:
                s.delete(row)
        s.query(Run).filter(Run.id.in_(ids)).delete(synchronize_session=False)
    from app import runqueue
    runqueue.forget(ids)
    from app import reservations
    reservations.forget(ids)
    from app import pull_requests
    for run_id in ids:
        pull_requests.forget(run_id)
    for run_id in ids:
        get_runner().forget(run_id)  # its graph checkpoints
        common.request_stop(run_id, on=False)
    for ws in workspaces:
        git_ops.remove_tree(Path(ws))
    return len(ids)


def feature_runs(project: str, domain: str, operation: str) -> list[str]:
    """The ids of a feature's migration runs: what makes it started, in progress or migrated."""
    with session_scope() as s:
        return list(s.scalars(select(Run.id).where(Run.project == project, Run.domain == domain,
                                                   Run.operation == operation,
                                                   # older runs have no scope stored: migrations too
                                                   or_(Run.scope.is_(None), Run.scope == "operation"))))


def stop_and_delete(project: str, run_ids: list[str]) -> int:
    stop(run_ids)
    return delete(project, run_ids)
