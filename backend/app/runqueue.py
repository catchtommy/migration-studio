"""The run queue: work for agent workers (app/worker.py), kept in the studio database (table run_jobs).

With STUDIO_RUN_MODE=db, a run's steps that change code execute on workers, everything else (documents, gates,
reviews) in the API, as before. When a run gets to a step that changes code, the API queues a job: "continue this
run's graph from its checkpoint" (and how: a gate's decision to resume with, things to prepare first). A worker claims
it, drives the graph with the same code and checkpoints the API uses, and stops at the next gate, question, commit
review or the end, recording the run's status as the API does. Nothing is sent back: the API reads the run, its
events and its checkpoint from the database.

Claiming is one transaction (rows locked with FOR UPDATE SKIP LOCKED where the database has it), which also keeps
each person's runs to `run_cap_per_user` executing at once: the others wait in the queue. A claim is a lease the
worker renews every `heartbeat_seconds`; a worker that stops renewing it (it died) loses the job to another worker,
which continues the run from its last checkpoint, up to `max_attempts` times.

A Kafka adapter can replace the workers' polling later; this table stays the record of what is queued and claimed."""

import logging
from dataclasses import asdict, dataclass, field
from datetime import timedelta

from sqlalchemy import and_, func, or_, select, update

from app.config import settings
from app.db.models import Run, RunJob, RunWorker, utcnow
from app.db.session import emit, session_scope

log = logging.getLogger(__name__)

OPEN = ("queued", "claimed")


class RunBusyError(RuntimeError):
    pass


@dataclass
class Job:
    """How a worker continues the run: resume a pending interrupt with `resume` (a gate's decision, confirmed
    branches), or continue from the checkpoint (None); `initial`: the run's first execution, which prepares its
    workspace; `prepare`: what to do before driving the graph (see Runner._prepare)."""
    run_id: str
    resume: dict | None = None
    initial: bool = False
    prepare: list[dict] = field(default_factory=list)

    def payload(self) -> dict:
        data = asdict(self)
        del data["run_id"]
        return data

    @classmethod
    def of(cls, row: RunJob) -> "Job":
        payload = row.payload or {}
        return cls(run_id=row.run_id, resume=payload.get("resume"), initial=bool(payload.get("initial")),
                   prepare=list(payload.get("prepare") or []))


@dataclass
class Claim:
    id: int
    job: Job
    recovered: bool  # an earlier worker claimed it and stopped answering: the run continues from its checkpoint


def enqueue(job: Job, replacing: int | None = None, delay: float = 0) -> int:
    """Queue the run's next execution (taken no sooner than `delay` seconds from now). `replacing`: the job this
    worker is executing now, which ends with it (a worker queuing a run's next execution, e.g. a change asked for
    while it worked)."""
    with session_scope() as s:
        run = s.get(Run, job.run_id, with_for_update=True)  # one enqueue of a run at a time
        if run is None:
            raise KeyError(job.run_id)
        if replacing is not None:
            s.execute(update(RunJob).where(RunJob.id == replacing, RunJob.status == "claimed")
                      .values(status="done", finished_at=utcnow()))
        if s.scalar(select(RunJob.id).where(RunJob.run_id == job.run_id, RunJob.status.in_(OPEN)).limit(1)):
            raise RunBusyError(f"Run {job.run_id} is already executing")
        row = RunJob(run_id=job.run_id, project=run.project, user_id=run.started_by, payload=job.payload(),
                     status="queued", available_at=utcnow() + timedelta(seconds=delay), attempts=0)
        s.add(row)
        run.executor = "queued"
        s.flush()
        return row.id


def has_open(run_id: str) -> bool:
    with session_scope() as s:
        return s.scalar(select(RunJob.id).where(RunJob.run_id == run_id, RunJob.status.in_(OPEN)).limit(1)) is not None


def runs_with_open_jobs() -> set[str]:
    with session_scope() as s:
        return set(s.scalars(select(RunJob.run_id).where(RunJob.status.in_(OPEN))))


def _over_cap(s, row: RunJob) -> bool:
    """The person's runs already execute `run_cap_per_user` code steps (a run waiting for an answer doesn't count)."""
    if not row.user_id or settings.run_cap_per_user <= 0:
        return False
    executing = s.scalar(select(func.count(RunJob.id)).join(Run, Run.id == RunJob.run_id).where(
        RunJob.user_id == row.user_id, RunJob.status == "claimed", RunJob.id != row.id, Run.status == "running"))
    return executing >= settings.run_cap_per_user


def _take(s, row: RunJob, **values) -> bool:
    """Change the job only if it is still as it was read: where rows can't be locked (SQLite), two workers may read
    the same job, and only one of them changes it."""
    done = s.execute(update(RunJob).where(RunJob.id == row.id, RunJob.status == row.status,
                                          RunJob.attempts == row.attempts).values(**values)
                     .execution_options(synchronize_session=False))
    return done.rowcount == 1


def claim(worker_id: str) -> Claim | None:
    """The next job this worker may execute, claimed for it; None when there is none (or none it may take now)."""
    now = utcnow()
    failed: list[tuple[str, str]] = []
    try:
        with session_scope() as s:
            # Candidates first, without locking (Oracle can't lock rows of a query cut to N rows), then locked;
            # rows another worker has locked are skipped.
            ready = or_(and_(RunJob.status == "queued", RunJob.available_at <= now),
                        and_(RunJob.status == "claimed", RunJob.lease_expires_at < now))
            ids = list(s.scalars(select(RunJob.id).where(ready).order_by(RunJob.id).limit(20)))
            if not ids:
                return None
            rows = s.scalars(select(RunJob).where(RunJob.id.in_(ids), ready).order_by(RunJob.id)
                             .with_for_update(skip_locked=True)).all()
            for row in rows:
                run = s.get(Run, row.run_id)
                if run is None:  # deleted meanwhile
                    _take(s, row, status="failed", finished_at=now, error="The run was deleted")
                    continue
                expired = row.status == "claimed"
                recovered = expired or bool((row.payload or {}).get("recover"))
                if expired and row.attempts >= settings.max_attempts:
                    message = (f"The agent worker executing it stopped answering ({row.attempts} times). Retry to "
                               f"continue from the last finished step.")
                    if _take(s, row, status="failed", finished_at=now, error=message):
                        run.status, run.error, run.executor = "failed", message, None
                        failed.append((run.id, message))
                    continue
                if _over_cap(s, row):
                    s.execute(update(RunJob).where(RunJob.id == row.id, RunJob.status == "queued")
                              .values(available_at=now + timedelta(seconds=settings.worker_poll_seconds)))
                    continue
                job = Job.of(row)
                if not _take(s, row, status="claimed", worker_id=worker_id, attempts=row.attempts + 1,
                             lease_expires_at=now + timedelta(seconds=settings.lease_seconds)):
                    continue  # another worker took it first
                run.executor = f"worker:{worker_id}"
                return Claim(row.id, job, recovered)
            return None
    finally:
        for run_id, message in failed:
            emit(run_id, "error", f"Run failed: {message}")


def heartbeat(worker_id: str, job_ids: list[int]) -> None:
    """Renew this worker's claims."""
    if not job_ids:
        return
    with session_scope() as s:
        s.execute(update(RunJob).where(RunJob.id.in_(job_ids), RunJob.worker_id == worker_id,
                                       RunJob.status == "claimed")
                  .values(lease_expires_at=utcnow() + timedelta(seconds=settings.lease_seconds)))


def worker_alive(worker_id: str, slots: int, busy: int) -> None:
    """A worker says it is running (every heartbeat, busy or idle)."""
    with session_scope() as s:
        row = s.get(RunWorker, worker_id) or RunWorker(worker_id=worker_id, started_at=utcnow())
        row.slots, row.busy, row.last_seen = slots, busy, utcnow()
        s.add(row)


def worker_gone(worker_id: str) -> None:
    with session_scope() as s:
        s.query(RunWorker).filter(RunWorker.worker_id == worker_id).delete()


def live_workers(s=None) -> int:
    """How many workers said they were running within the last three heartbeats."""
    since = utcnow() - timedelta(seconds=3 * settings.heartbeat_seconds)
    if s is None:
        with session_scope() as s2:
            return live_workers(s2)
    return s.scalar(select(func.count(RunWorker.worker_id)).where(RunWorker.last_seen >= since)) or 0


def finish(job_id: int, error: str | None = None) -> None:
    """The worker is done with the job (the run's own status says how the run went)."""
    with session_scope() as s:
        s.execute(update(RunJob).where(RunJob.id == job_id, RunJob.status == "claimed")
                  .values(status="failed" if error else "done", error=error, finished_at=utcnow()))


def release(job_id: int) -> None:
    """Give a claimed job back (the worker is shutting down): another worker continues the run from its checkpoint."""
    with session_scope() as s:
        row = s.get(RunJob, job_id)
        if row is None or row.status != "claimed":
            return
        row.status, row.worker_id, row.lease_expires_at, row.available_at = "queued", None, None, utcnow()
        row.payload = {**(row.payload or {}), "recover": True}
        run = s.get(Run, row.run_id)
        if run is not None:
            run.executor = "queued"


def cancel(run_id: str) -> int:
    """Drop the run's jobs no worker has claimed yet (the run is being stopped or deleted). Returns how many."""
    with session_scope() as s:
        rows = s.scalars(select(RunJob).where(RunJob.run_id == run_id, RunJob.status == "queued")).all()
        for row in rows:
            row.status, row.finished_at, row.error = "failed", utcnow(), "Cancelled"
        if rows:
            run = s.get(Run, run_id)
            if run is not None:
                run.executor = None
        return len(rows)


def cancel_all(reason: str) -> set[str]:
    """Drop every open job (the studio no longer queues runs): the runs they were for."""
    with session_scope() as s:
        rows = s.scalars(select(RunJob).where(RunJob.status.in_(OPEN))).all()
        for row in rows:
            row.status, row.finished_at, row.error = "failed", utcnow(), reason
        return {row.run_id for row in rows}


def forget(run_ids: list[str]) -> None:
    """Remove deleted runs' jobs."""
    with session_scope() as s:
        s.query(RunJob).filter(RunJob.run_id.in_(run_ids)).delete(synchronize_session=False)


def state(run_id: str) -> dict | None:
    """The run's open job as the run page shows it: {"status", "position" (1 = next), "worker"}."""
    with session_scope() as s:
        row = s.scalars(select(RunJob).where(RunJob.run_id == run_id, RunJob.status.in_(OPEN))
                        .order_by(RunJob.id.desc()).limit(1)).first()
        if row is None:
            return None
        position = None
        if row.status == "queued":
            position = s.scalar(select(func.count(RunJob.id)).where(RunJob.status == "queued",
                                                                     RunJob.id <= row.id))
        return {"status": row.status, "position": position, "worker": row.worker_id, "attempts": row.attempts,
                "workers": live_workers(s), "since": row.created_at.isoformat()}
