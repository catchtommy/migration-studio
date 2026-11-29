"""Runs queued for agent workers (app/runqueue.py, app/worker.py, STUDIO_RUN_MODE=db): steps that change code execute
on a worker, the rest in the API; claims, the per-person cap, expired leases, stopping, and an API restart."""

import multiprocessing
import threading
import time
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import file_lock, runqueue
from app.config import settings
from app.db.models import AuditEvent, Run, RunJob, utcnow
from app.db.session import session_scope
from app.orchestrator.runner import get_runner
from app.worker import Worker
from tests.conftest import approve, wait_for
from tests.test_delivery import domain_repo, finish_workflow
from tests.test_projects import as_project, make_monolith, new_project


@pytest.fixture
def queued(monkeypatch):
    monkeypatch.setattr(settings, "run_mode", "db")
    monkeypatch.setattr(settings, "worker_poll_seconds", 0.05)


@pytest.fixture
def worker(queued):
    """An agent worker polling in the background (in this process, with its own runner)."""
    w = Worker(slots=2, worker_id="test-worker")
    thread = threading.Thread(target=w.run, daemon=True)
    thread.start()
    yield w
    w.stopping.set()
    thread.join(timeout=10)
    deadline = time.time() + 30  # jobs it took finish before the next test
    while w.busy() and time.time() < deadline:
        time.sleep(0.05)


def _project(client, tmp_path, code_step: str):
    upstream = tmp_path / "monolith"
    make_monolith(upstream)
    proj = as_project(client, new_project(client, monolith_repo=str(upstream)))
    proj.post("/api/domains", json={"key": "loan", "name": "Loan", "description": ""})
    proj.post("/api/domains/loan/features", json={"key": "approve", "name": "approve"})
    assert client.put("/api/account/git", json={"name": "Ada Admin", "email": "ada@example.com"}).status_code == 200
    wf = proj.get("/api/workflows/standard").json()
    domain_repo(proj, upstream, code_step)
    steps = [{**st, "code": {"repository": ""}} if st.get("key") == code_step else st for st in wf["steps"]]
    assert proj.put("/api/workflows/standard?library=project", json={"steps": steps}).status_code == 200
    return proj


def _events(run_id: str, text: str) -> list[str]:
    with session_scope() as s:
        return [e.message for e in s.scalars(select(AuditEvent).where(AuditEvent.run_id == run_id))
                if text in e.message]


def test_documents_run_in_the_api_and_code_steps_on_a_worker(client, tmp_path, queued):
    proj = _project(client, tmp_path, "modular_monolith")
    run = proj.post("/api/runs", json={"domain": "loan", "operation": "approve"}).json()
    # Analysis and design execute in the API, up to the design gate
    deadline = time.time() + 120
    while time.time() < deadline:
        run = proj.get(f"/api/runs/{run['id']}").json()
        assert run["status"] in ("running", "awaiting_approval"), run.get("error")
        if run["executor"] == "queued":
            break
        assert run["executor"] == "api"
        if run["status"] == "awaiting_approval":
            assert approve(proj, run["id"]).status_code == 200
        time.sleep(0.05)
    # approving the design queues the step that changes code: nobody takes it without a worker
    detail = proj.get(f"/api/runs/{run['id']}").json()
    assert detail["status"] == "running" and detail["queue"]["status"] == "queued" and detail["queue"]["position"] >= 1
    assert _events(run["id"], "Waiting for an agent worker")
    assert proj.post(f"/api/runs/{run['id']}/decision", json={"decision": "approve"}).status_code == 409

    w = Worker(slots=1, worker_id="w1")
    assert w.claim_once()
    run = wait_for(proj, run["id"], {"awaiting_branches"}, timeout=60)  # the worker asks for the branches
    assert run["executor"] == "worker:w1"
    with session_scope() as s:
        assert s.scalars(select(RunJob).where(RunJob.run_id == run["id"])).all()[-1].status == "done"
    # confirming them queues the run again; the worker goes on to the code review
    r = proj.post(f"/api/runs/{run['id']}/branches", json={"feature_branch": run["pending_branches"]["feature_branch"]})
    assert r.status_code == 200, r.text
    assert proj.get(f"/api/runs/{run['id']}").json()["executor"] == "queued"
    assert w.claim_once()
    run = wait_for(proj, run["id"], {"awaiting_commit"}, timeout=60)
    assert run["current_stage"] == "modular_monolith" and run["executor"] == "worker:w1"
    # going on without committing: the next steps run on the worker too, until the next gate
    assert proj.post(f"/api/runs/{run['id']}/finish").status_code == 204
    assert w.claim_once()
    run = wait_for(proj, run["id"], {"awaiting_approval"}, timeout=60)
    assert run["current_stage"] == "gate_tests" and run["executor"] == "worker:w1"


def test_a_run_starting_with_a_code_step_waits_for_a_worker_then_finishes(client, tmp_path, worker):
    proj = _project(client, tmp_path, "as_is_doc")
    run = proj.post("/api/runs", json={"domain": "loan", "operation": "approve"}).json()
    run = finish_workflow(proj, run["id"])
    assert run["status"] == "awaiting_commit", run.get("error")
    assert _events(run["id"], "Waiting for an agent worker")


def _run(status="running", user=7) -> str:
    with session_scope() as s:
        run = Run(project="default", domain="loan", operation=f"op-{time.time_ns()}", status=status, started_by=user)
        s.add(run)
        s.flush()
        return run.id


@pytest.fixture
def no_jobs(client):
    with session_scope() as s:
        s.query(RunJob).delete()
    yield
    with session_scope() as s:
        s.query(RunJob).delete()


def test_a_person_executes_up_to_the_cap_and_a_question_frees_a_place(queued, no_jobs, monkeypatch):
    monkeypatch.setattr(settings, "run_cap_per_user", 1)
    first, second, other = _run(), _run(), _run(user=8)
    for run_id in (first, second, other):
        runqueue.enqueue(runqueue.Job(run_id))
    with pytest.raises(runqueue.RunBusyError):
        runqueue.enqueue(runqueue.Job(first))  # one open job per run
    assert runqueue.claim("a").job.run_id == first
    assert runqueue.claim("b").job.run_id == other  # the person's second waits; another person's goes ahead
    with session_scope() as s:
        s.get(RunJob, s.scalar(select(RunJob.id).where(RunJob.run_id == second))).available_at = utcnow()
    assert runqueue.claim("b") is None
    with session_scope() as s:
        s.get(Run, first).status = "awaiting_input"  # waiting for an answer: doesn't count
        s.get(RunJob, s.scalar(select(RunJob.id).where(RunJob.run_id == second))).available_at = utcnow()
    assert runqueue.claim("b").job.run_id == second


def test_a_worker_that_stops_answering_loses_its_job_to_another(queued, no_jobs, monkeypatch):
    monkeypatch.setattr(settings, "max_attempts", 2)
    run_id = _run()
    runqueue.enqueue(runqueue.Job(run_id, resume={"go_on": True}))
    claim = runqueue.claim("a")
    assert not claim.recovered and claim.job.resume == {"go_on": True}
    assert runqueue.claim("b") is None  # its lease holds
    runqueue.heartbeat("a", [claim.id])

    def expire():
        with session_scope() as s:
            s.get(RunJob, claim.id).lease_expires_at = utcnow() - timedelta(seconds=1)

    expire()
    again = runqueue.claim("b")
    assert again.id == claim.id and again.recovered
    with session_scope() as s:
        assert s.get(RunJob, claim.id).attempts == 2 and s.get(Run, run_id).executor == "worker:b"
    expire()
    assert runqueue.claim("c") is None  # out of attempts: the run fails
    with session_scope() as s:
        run = s.get(Run, run_id)
        assert run.status == "failed" and "stopped answering" in run.error
        assert s.get(RunJob, claim.id).status == "failed"


def test_a_job_given_back_on_shutdown_is_continued_from_the_checkpoint(queued, no_jobs):
    run_id = _run()
    runqueue.enqueue(runqueue.Job(run_id))
    claim = runqueue.claim("a")
    runqueue.release(claim.id)
    again = runqueue.claim("b")
    assert again.id == claim.id and again.recovered


def test_stopping_a_queued_run_takes_it_off_the_queue(client, queued, no_jobs):
    from app.agents import common
    run_id = _run()
    runqueue.enqueue(runqueue.Job(run_id))
    assert get_runner().is_active(run_id)
    common.request_stop(run_id)
    assert not get_runner().is_active(run_id) and runqueue.claim("a") is None
    with session_scope() as s:
        run = s.get(Run, run_id)
        assert run.status == "failed" and "before an agent worker took it" in run.error
    common.request_stop(run_id, on=False)


def test_a_stop_asked_in_the_api_reaches_the_worker(client, queued):
    from app.agents import common
    run_id = _run()
    with session_scope() as s:
        s.get(Run, run_id).stop_reason = "Stopped by an admin"  # as the API records it
    assert common.stop_requested(run_id)
    with session_scope() as s:
        s.get(Run, run_id).stop_reason = None
    common._checked.clear()
    assert not common.stop_requested(run_id)


def test_an_api_restart_leaves_runs_on_workers_alone(client, queued, no_jobs):
    on_worker, in_api = _run(), _run()
    runqueue.enqueue(runqueue.Job(on_worker))
    runqueue.claim("a")
    get_runner().recover_interrupted()
    with session_scope() as s:
        assert s.get(Run, on_worker).status == "running"
        assert s.get(Run, in_api).status == "failed"


def _hold(path, ready, release):
    with file_lock.locked(path):
        ready.set()
        release.wait(10)


def test_the_file_lock_holds_across_processes(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    child = ctx.Process(target=_hold, args=(tmp_path / "mirror.git", ready, release))
    child.start()
    try:
        assert ready.wait(30)
        got = threading.Event()

        def take():
            with file_lock.locked(tmp_path / "mirror.git"):
                got.set()

        threading.Thread(target=take, daemon=True).start()
        assert not got.wait(0.5)  # the other process holds it
        release.set()
        assert got.wait(10)
    finally:
        release.set()
        child.join(10)


def test_workers_claiming_at_once_never_get_the_same_job(queued, no_jobs):
    runs = [_run(user=100 + i) for i in range(12)]
    for run_id in runs:
        runqueue.enqueue(runqueue.Job(run_id))
    claimed: list[str] = []
    lock = threading.Lock()

    def work(name):
        while (claim := runqueue.claim(name)) is not None:
            with lock:
                claimed.append(claim.job.run_id)

    threads = [threading.Thread(target=work, args=(f"w{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(claimed) == sorted(runs)


def test_the_run_page_can_tell_no_worker_from_a_busy_one(client, queued, no_jobs):
    from app.db.models import RunWorker
    with session_scope() as s:
        s.query(RunWorker).delete()
    run_id = _run()
    runqueue.enqueue(runqueue.Job(run_id))
    assert runqueue.state(run_id)["workers"] == 0
    runqueue.worker_alive("w1", 4, 4)  # running, every slot busy
    assert runqueue.state(run_id)["workers"] == 1
    with session_scope() as s:  # it stopped saying so (killed)
        s.get(RunWorker, "w1").last_seen = utcnow() - timedelta(seconds=10 * settings.heartbeat_seconds)
    assert runqueue.state(run_id)["workers"] == 0
    runqueue.worker_gone("w1")


def test_a_worker_says_it_is_running_until_it_stops(client, queued, no_jobs):
    from app.db.models import RunWorker
    w = Worker(slots=1, worker_id="alive-test")
    thread = threading.Thread(target=w.run, daemon=True)
    thread.start()
    deadline = time.time() + 5
    while runqueue.live_workers() == 0 and time.time() < deadline:
        time.sleep(0.05)
    with session_scope() as s:
        assert s.get(RunWorker, "alive-test").slots == 1
    w.stop()
    from app.orchestrator import questions
    questions.shutting_down.clear()  # stop() tells this process's question waits to give up
    thread.join(5)
    with session_scope() as s:
        assert s.get(RunWorker, "alive-test") is None
