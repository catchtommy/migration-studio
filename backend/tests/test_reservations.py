"""Monolith files held by the runs that will change them (app/reservations.py): a second run waits for the first's
files, a code graph behind main is synced before a code step starts, and a merge or an admin releases the files."""

import subprocess
import time

import pytest
from sqlalchemy import select

from app import projects, reservations, settings_store
from app.db.models import FileReservation
from app.db.session import session_scope
from test_codebrain_http import Stub, stub  # noqa: F401 - the stub server fixture
from tests.conftest import wait_for
from tests.test_delivery import finish_workflow, setup_project

OK = {"provider": "local", "available": True}


@pytest.mark.parametrize("a, b, expected", [
    ("src/Loan.java", "src/Loan.java", True),
    ("src/", "src/Loan.java", True),
    ("src/Loan.java", "/src/", True),
    ("src/Loan.java", "src/LoanService.java", False),
    ("src/loan/", "src/loans/X.java", False),
])
def test_overlaps(a, b, expected):
    assert reservations.overlaps(a, b) is expected


@pytest.fixture
def fast_retry(monkeypatch):
    monkeypatch.setattr(reservations, "RETRY_SECONDS", 0.3)


def _project_with_graph(client, tmp_path, stub_url, synced=None):  # noqa: F811
    upstream, key, proj = setup_project(client, tmp_path)
    proj.post("/api/domains/loan/features", json={"key": "reject", "name": "reject"})
    settings_store.update_project(key, {"codebrain_provider": "http", "codebrain_url": stub_url})
    Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [{"repo_id": "monolith", "role": "monolith",
                                                                  "synced_sha": synced, "status": "synced"}]})
    Stub.answers[("POST", "/v1/impact")] = (200, {**OK, "files": [
        {"repo": "monolith", "path": "src/Loan.java", "reason": "carved out"}],
        "callers": [{"kind": "caller", "name": "Batch.run", "citations": [
            {"repo": "monolith", "sha": "a", "path": "src/Batch.java", "start_line": 1, "end_line": 2}]}],
        "hotspots": [{"repo": "monolith", "path": "src/Util.java", "reason": "hotspot"}]})
    Stub.answers[("PUT", "/v1/anchors")] = (200, {**OK, "registered": 0})
    return upstream, key, proj


def _held(run_id):
    return sorted(r.path for r in reservations.held(run_id))


def test_a_second_run_waits_for_the_files_the_first_holds(client, tmp_path, stub, fast_retry):  # noqa: F811
    _, key, proj = _project_with_graph(client, tmp_path, stub)
    first = proj.post("/api/runs", json={"domain": "loan", "operation": "approve"}).json()
    first = finish_workflow(proj, first["id"])
    assert first["status"] == "awaiting_commit"
    assert _held(first["id"]) == ["src/Batch.java", "src/Loan.java"]  # not the hotspot

    second = proj.post("/api/runs", json={"domain": "loan", "operation": "reject"}).json()
    run = wait_for(proj, second["id"], {"awaiting_branches"}, timeout=60)
    proj.post(f"/api/runs/{run['id']}/branches", json={"feature_branch": run["pending_branches"]["feature_branch"]})
    deadline = time.time() + 30
    while not (run := proj.get(f"/api/runs/{second['id']}").json()).get("waiting_on") and time.time() < deadline:
        time.sleep(0.05)
    assert run["status"] == "running" and "held by loan/approve" in run["waiting_on"]["reason"]
    assert run["waiting_on"]["files"] == ["src/Batch.java", "src/Loan.java"]
    assert [r["id"] for r in run["waiting_on"]["runs"]] == [first["id"]]
    assert _held(second["id"]) == []
    time.sleep(1)  # it tried again meanwhile, and still waits
    assert proj.get(f"/api/runs/{second['id']}").json()["waiting_on"]
    assert proj.get("/api/reservations").json()[0]["run_id"] == first["id"]

    # an admin releases the first run's files: the second takes them at its next try
    assert proj.post(f"/api/runs/{first['id']}/reservations/release").json() == {"released": 2}
    run = finish_workflow(proj, second["id"])
    assert run["status"] == "awaiting_commit" and run["waiting_on"] is None
    assert _held(second["id"]) == ["src/Batch.java", "src/Loan.java"]
    settings_store.update_project(key, {"codebrain_provider": "none"})


def test_stopping_a_waiting_run(client, tmp_path, stub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(reservations, "RETRY_SECONDS", 60)
    _, key, proj = _project_with_graph(client, tmp_path, stub)
    first = finish_workflow(proj, proj.post("/api/runs", json={"domain": "loan", "operation": "approve"}).json()["id"])
    second = proj.post("/api/runs", json={"domain": "loan", "operation": "reject"}).json()
    run = wait_for(proj, second["id"], {"awaiting_branches"}, timeout=60)
    proj.post(f"/api/runs/{run['id']}/branches", json={"feature_branch": run["pending_branches"]["feature_branch"]})
    deadline = time.time() + 30
    while not proj.get(f"/api/runs/{second['id']}").json().get("waiting_on") and time.time() < deadline:
        time.sleep(0.05)
    assert proj.post(f"/api/runs/{second['id']}/stop").status_code == 202
    run = proj.get(f"/api/runs/{second['id']}").json()
    assert run["status"] == "failed" and "while waiting" in run["error"] and run["waiting_on"] is None
    assert _held(first["id"])
    settings_store.update_project(key, {"codebrain_provider": "none"})


def _git(path, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=path, check=True,
                          capture_output=True, text=True).stdout.strip()


def test_a_code_step_waits_while_the_code_graph_is_behind_main(client, tmp_path, stub, fast_retry):  # noqa: F811
    upstream = tmp_path / "monolith"
    _, key, proj = _project_with_graph(client, tmp_path, stub)
    old = _git(upstream, "rev-parse", "main")
    (upstream / "Merged.java").write_text("class Merged {}\n")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-qm", "merged since the graph synced")
    head = _git(upstream, "rev-parse", "main")
    Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [{"repo_id": "monolith", "role": "monolith",
                                                                  "synced_sha": old, "status": "synced"}]})
    Stub.answers[("POST", "/v1/sync")] = (202, {**OK, "accepted": True, "repo_id": "monolith", "sha": head})

    run = proj.post("/api/runs", json={"domain": "loan", "operation": "approve"}).json()
    run = wait_for(proj, run["id"], {"awaiting_branches"}, timeout=60)
    proj.post(f"/api/runs/{run['id']}/branches", json={"feature_branch": run["pending_branches"]["feature_branch"]})
    deadline = time.time() + 30
    while not (detail := proj.get(f"/api/runs/{run['id']}").json()).get("waiting_on") and time.time() < deadline:
        time.sleep(0.05)
    assert "1 commit(s) behind" in detail["waiting_on"]["reason"] and "asked to sync" in detail["waiting_on"]["reason"]
    sync = next(c for c in Stub.seen if c["path"] == "/v1/sync")
    assert sync["body"] == {"project": key, "repo_id": "monolith", "sha": head}
    assert _held(run["id"]) == []

    # the graph catches up: the step goes on and reserves its files
    Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [{"repo_id": "monolith", "role": "monolith",
                                                                  "synced_sha": head, "status": "synced"}]})
    run = finish_workflow(proj, run["id"])
    assert run["status"] == "awaiting_commit" and _held(run["id"]) == ["src/Batch.java", "src/Loan.java"]
    settings_store.update_project(key, {"codebrain_provider": "none"})


def test_without_a_graph_a_run_holds_the_paths_its_inputs_name(client, tmp_path):
    _, key, proj = setup_project(client, tmp_path)
    run = proj.post("/api/runs", json={"domain": "loan", "operation": "approve",
                                       "inputs": {"paths": ["src/loan/"], "notes": ""}}).json()
    run = finish_workflow(proj, run["id"])
    assert _held(run["id"]) == ["src/loan/"]


def test_a_merge_releases_the_files_and_completion_without_a_pull_request_does_too(client):
    with session_scope() as s:
        from app.db.models import Run
        run = Run(project=projects.DEFAULT, domain="loan", operation=f"op-{time.time_ns()}", status="completed",
                  repository="https://gitlab.bank.local/bank/iprompt.git",
                  delivery={"repos": {"monolith": {"repository": "https://gitlab.bank.local/bank/iprompt.git",
                                                   "status": "pushed", "pull_request": {"state": "open"}}}})
        s.add(run)
        s.flush()
        run_id = run.id
        s.add(FileReservation(project=projects.DEFAULT, run_id=run_id, repository=run.repository, path="src/A.java"))
    reservations.after_run(run_id)
    assert _held(run_id) == ["src/A.java"]  # its merge request is open: held until merged
    assert reservations.release(run_id, "#5 was merged", repository="https://gitlab.bank.local/bank/iprompt") == 1
    with session_scope() as s:
        row = s.scalar(select(FileReservation).where(FileReservation.run_id == run_id))
        assert row.released_why == "#5 was merged" and row.released_at is not None


from tests.test_runqueue import queued, worker  # noqa: E402,F401 - agent worker fixtures


def test_on_agent_workers_a_waiting_run_frees_the_worker_and_is_queued_again(client, tmp_path, stub, fast_retry,  # noqa: F811
                                                                             worker):  # noqa: F811
    from app.db.models import RunJob
    _, key, proj = _project_with_graph(client, tmp_path, stub)
    first = finish_workflow(proj, proj.post("/api/runs", json={"domain": "loan", "operation": "approve"}).json()["id"])
    assert _held(first["id"])
    second = proj.post("/api/runs", json={"domain": "loan", "operation": "reject"}).json()
    run = wait_for(proj, second["id"], {"awaiting_branches"}, timeout=60)
    proj.post(f"/api/runs/{run['id']}/branches", json={"feature_branch": run["pending_branches"]["feature_branch"]})
    deadline = time.time() + 30
    while not (detail := proj.get(f"/api/runs/{second['id']}").json()).get("waiting_on") and time.time() < deadline:
        time.sleep(0.05)
    assert "held by loan/approve" in detail["waiting_on"]["reason"]
    time.sleep(1)
    with session_scope() as s:
        jobs = s.scalars(select(RunJob).where(RunJob.run_id == second["id"])).all()
    assert len(jobs) >= 3 and all(j.status in ("done", "queued", "claimed") for j in jobs)  # tried again and again
    assert worker.busy() <= 1  # waiting holds no worker
    proj.post(f"/api/runs/{first['id']}/reservations/release")
    run = finish_workflow(proj, second["id"])
    assert run["status"] == "awaiting_commit" and _held(second["id"])
    settings_store.update_project(key, {"codebrain_provider": "none"})


def _events_of(run_id, text):
    from app.db.models import AuditEvent
    with session_scope() as s:
        return [e.message for e in s.scalars(select(AuditEvent).where(AuditEvent.run_id == run_id))
                if text in e.message]


def test_a_run_that_finds_nothing_to_reserve_says_so_once(client, tmp_path, stub):  # noqa: F811
    _, key, proj = _project_with_graph(client, tmp_path, stub)
    Stub.answers[("POST", "/v1/impact")] = (200, {**OK, "files": [], "callers": [], "hotspots": []})
    run = finish_workflow(proj, proj.post("/api/runs", json={"domain": "loan", "operation": "approve"}).json()["id"])
    assert run["status"] == "awaiting_commit" and _held(run["id"]) == []
    warnings = _events_of(run["id"], "no monolith files are reserved")
    assert len(warnings) == 1 and "found none of the feature's code" in warnings[0]
    assert run["delivery"]["reservation"]["files"] == 0
    settings_store.update_project(key, {"codebrain_provider": "none"})


def test_a_graph_whose_sync_failed_or_that_stays_behind_doesnt_hold_the_run_forever(client, tmp_path, stub,  # noqa: F811
                                                                                    fast_retry, monkeypatch):
    upstream = tmp_path / "monolith"
    _, key, proj = _project_with_graph(client, tmp_path, stub)
    old = _git(upstream, "rev-parse", "main")
    (upstream / "Merged.java").write_text("class Merged {}\n")
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-qm", "merged since")
    Stub.answers[("POST", "/v1/sync")] = (202, {**OK, "accepted": True})
    Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [{"repo_id": "monolith", "role": "monolith",
                                                                  "synced_sha": old, "status": "failed"}]})
    run = finish_workflow(proj, proj.post("/api/runs", json={"domain": "loan", "operation": "approve"}).json()["id"])
    assert run["status"] == "awaiting_commit"  # the failed sync didn't make it wait
    assert _events_of(run["id"], "last sync of monolith failed")
    proj.post(f"/api/runs/{run['id']}/reservations/release")  # the next run's files are free

    # behind and syncing, but for longer than it waits: it goes on and says so
    monkeypatch.setattr(reservations, "GRAPH_WAIT_MINUTES", 0)
    Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [{"repo_id": "monolith", "role": "monolith",
                                                                  "synced_sha": old, "status": "syncing"}]})
    second = finish_workflow(proj, proj.post("/api/runs", json={"domain": "loan", "operation": "reject"}).json()["id"])
    assert second["status"] == "awaiting_commit"
    assert _events_of(second["id"], "Going on after waiting 0 minutes for the code graph")
    settings_store.update_project(key, {"codebrain_provider": "none"})


def test_a_deprecated_modules_files_arent_reserved(client, stub, monkeypatch):  # noqa: F811
    """Code all traffic has left (its service took over) is to delete, not to change: no run holds it, so its deletion
    or another domain's run never waits for it."""
    from types import SimpleNamespace
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "http", "codebrain_url": stub})
    Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [{"repo_id": "monolith", "role": "monolith",
                                                                  "synced_sha": "a", "status": "synced"}]})
    Stub.answers[("POST", "/v1/impact")] = (200, {**OK, "files": [
        {"repo": "monolith", "path": "src/Customer.java", "reason": "in the feature's code", "lifecycle": "legacy"},
        {"repo": "monolith", "path": "loan-domain/LoanModuleService.java", "lifecycle": "deprecated",
         "domain": "loan", "reason": "in a deprecated module: to delete, not to change"}],
        "callers": [{"kind": "caller", "name": "LoanApi.close", "lifecycle": "deprecated", "domain": "loan",
                     "citations": [{"repo": "monolith", "sha": "a", "path": "loan-domain/LoanApi.java",
                                    "start_line": 1, "end_line": 2}]},
                    {"kind": "caller", "name": "Batch.run", "citations": [
                        {"repo": "monolith", "sha": "a", "path": "src/Batch.java", "start_line": 1, "end_line": 2}]}]})
    logs = []
    monkeypatch.setattr(reservations, "emit", lambda run_id, kind, text: logs.append(text))
    run = SimpleNamespace(id="r", project=projects.DEFAULT, domain="customer", operation="close", inputs={},
                          legacy=None, base_sha="a")
    try:
        assert sorted(reservations._wanted(run, "url")) == ["src/Batch.java", "src/Customer.java"]
        assert logs == ["Not reserving 2 file(s) of deprecated modules: code to delete, not to change"]
    finally:
        settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "none", "codebrain_url": ""})


def test_the_commit_review_points_out_changes_to_a_deprecated_module(client, tmp_path, stub):  # noqa: F811
    from types import SimpleNamespace

    from app import delivery
    repo = tmp_path / "ws"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "src").mkdir()
    (repo / "src" / "Customer.java").write_text("class Customer {}\n")
    (repo / "loan-domain").mkdir()
    (repo / "loan-domain" / "LoanApi.java").write_text("class LoanApi {}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    (repo / "src" / "Customer.java").write_text("class Customer { int x; }\n")
    (repo / "loan-domain" / "LoanApi.java").write_text("class LoanApi { int x; }\n")
    _git(repo, "commit", "-qam", "the step's change")

    run = SimpleNamespace(id="r", project=projects.DEFAULT, workspace=str(repo))
    root = {"key": "monolith", "root": True, "path": ".", "base_sha": base}
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "http", "codebrain_url": stub})
    try:
        Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [], "deprecated_modules": ["loan"]})
        warnings = delivery._deprecated_changes(run, root)
        assert len(warnings) == 1 and warnings[0].startswith("1 file(s) changed in the loan domain's deprecated module")
        assert "loan-domain/LoanApi.java" in warnings[0] and "Customer" not in warnings[0]
        assert delivery._deprecated_changes(run, {**root, "root": False}) == []  # a service repository: not checked
        Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": []})
        assert delivery._deprecated_changes(run, root) == []
    finally:
        settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "none", "codebrain_url": ""})
