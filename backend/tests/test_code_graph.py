"""Keeping the code graph in step with the project's domains and features (app/code_graph.py), the Code graph API,
and the agent tools that ask it. A stub answers contracts/codebrain/v1 (tests/test_codebrain_http.py)."""

import time
from types import SimpleNamespace

import pytest

from app import code_graph, projects, settings_store
from app.agents.common import CODE_GRAPH_TOOLS, tools_of
from app.agents.tools import Toolbox
from test_codebrain_http import CITE, Stub, stub  # noqa: F401 - the stub server fixture

OK = {"provider": "local", "available": True}


@pytest.fixture
def graph(client, stub, monkeypatch):  # noqa: F811
    monkeypatch.setattr(code_graph, "DELAY_SECONDS", 0.05)
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "http", "codebrain_url": stub})
    Stub.answers[("PUT", "/v1/anchors")] = (200, {**OK, "registered": 3, "unresolved": [
        {"feature": {"domain": "cg-loan", "key": "create-loan"}, "domain": "cg-loan", "value": "Gone.go",
         "reason": "no such entry point in the code"}]})
    Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [{"repo_id": "monolith", "role": "monolith",
                                                                  "synced_sha": "abc", "status": "synced"}]})
    yield stub
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "none", "codebrain_url": ""})
    for key in ("cg-loan",):
        client.delete(f"/api/domains/{key}?with_runs=true")


def _anchor_calls() -> list[dict]:
    return [c for c in Stub.seen if c["path"] == "/v1/anchors"]


def _wait_for_anchors(count: int, timeout: float = 5.0) -> list[dict]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        calls = _anchor_calls()
        if len(calls) >= count:
            return calls
        time.sleep(0.05)
    return _anchor_calls()


def test_without_a_graph_nothing_is_registered(client):
    assert client.get("/api/code-graph").json() == {"provider": "none", "url": "", "status": None, "anchors": None}
    assert client.post("/api/code-graph/connect").status_code == 409
    assert code_graph.register(projects.DEFAULT) is None


def test_changes_to_domains_and_features_reach_the_graph(client, graph):
    assert client.post("/api/domains", json={"key": "cg-loan", "name": "Loans"}).status_code == 201
    r = client.post("/api/domains/cg-loan/features", json={"key": "create-loan", "name": "Create a loan",
                                                           "entry_points": ["/loan/create.do", "Gone.go"]})
    assert r.status_code == 201
    calls = _wait_for_anchors(1)
    assert len(calls) == 1  # the two changes, close together, registered once
    body = calls[-1]["body"]
    assert body["project"] == projects.DEFAULT
    assert {"key": "cg-loan", "name": "Loans", "owned_packages": [], "owned_tables": [],
            "module_packages": ["com.acme.cgloan", "com.acme.orchestrator.cgloan"],
            "module_paths": ["cg-loan-domain", "cg-loan-orchestrator"]} in body["domains"]
    feature = next(f for f in body["features"] if f["feature"] == {"domain": "cg-loan", "key": "create-loan"})
    assert feature["entry_points"] == ["/loan/create.do", "Gone.go"]
    assert all(d["key"] != "_monolith" for d in body["domains"])

    # a failed change registers nothing
    assert client.post("/api/domains/cg-loan/features", json={"key": "create-loan", "name": "Again"}).status_code \
        == 409
    time.sleep(0.3)
    assert len(_anchor_calls()) == 1

    state = client.get("/api/code-graph").json()
    assert state["provider"] == "http" and state["status"]["repos"][0]["synced_sha"] == "abc"
    assert state["anchors"]["report"]["registered"] == 3
    assert state["anchors"]["report"]["unresolved"][0]["value"] == "Gone.go" and state["anchors"]["error"] is None


def test_connect_registers_now_and_keeps_what_failed(client, graph):
    state = client.post("/api/code-graph/connect").json()
    assert state["anchors"]["report"]["registered"] == 3
    Stub.answers[("PUT", "/v1/anchors")] = (500, {"detail": "down"})
    state = client.post("/api/code-graph/connect").json()
    assert state["anchors"]["report"]["registered"] == 3  # the last good report is kept
    assert "HTTP 500" in state["anchors"]["error"]


def test_manual_resync(client, graph):
    Stub.answers[("POST", "/v1/sync")] = (202, {**OK, "accepted": True, "repo_id": "monolith", "sha": "def"})
    r = client.post("/api/code-graph/sync", json={"repo_id": "monolith", "sha": "def"})
    assert r.json()["accepted"] and Stub.seen[-1]["body"] == {"project": projects.DEFAULT, "repo_id": "monolith",
                                                              "sha": "def"}


def test_agents_that_search_code_can_ask_the_graph(client, graph, tmp_path):
    ctx = SimpleNamespace(config={"tools": ["read_file", "search_code"]}, settings={"codebrain_provider": "http"},
                          stage_def=None, workspace=tmp_path, legacy_dir=None, base_sha=None, monolith_sha=None,
                          code_dir=".", run_id="r", stage="analysis")
    import app.agents.common as common
    ctx_checks = common.required_checks
    common.required_checks = lambda c: set()
    try:
        assert tools_of(ctx) == ["read_file", "search_code", *CODE_GRAPH_TOOLS]
        assert tools_of(SimpleNamespace(**{**vars(ctx), "settings": {"codebrain_provider": "none"}})) == \
            ["read_file", "search_code"]
        assert tools_of(SimpleNamespace(**{**vars(ctx), "config": {"tools": ["read_file"]}})) == ["read_file"]
        box = Toolbox(ctx, None)
    finally:
        common.required_checks = ctx_checks
    Stub.answers[("POST", "/v1/impact")] = (200, {**OK, "graph_sha": "abcdef0123456789",
                                                  "callers": [{"kind": "caller", "name": "Batch.run",
                                                               "summary": "calls LoanService.create",
                                                               "citations": [CITE]}]})
    answer = box.run("code_callers", {"path": "src/LoanService.java"})
    assert answer.startswith("Code graph (commit abcdef0123)")
    assert "- `Batch.run` (caller): calls LoanService.create [src/LoanController.java:12-30@abcdef0123]" in answer
    assert Stub.seen[-1]["body"]["files"] == [{"repo": "", "path": "src/LoanService.java", "reason": ""}]
    assert "Search the code instead" in box.run("code_feature", {"domain": "loan", "feature": "nope"})  # 404


def test_parity_and_deprecating_a_module(client, graph):
    Stub.answers[("GET", "/v1/domains/loan/parity")] = (200, {**OK, "graph_sha": "abc", "domain": "loan", "pairs": [
        {"route": "GET /api/loans/{}", "module": {"kind": "endpoint", "name": "GET /api/loans/{id}",
                                                  "lifecycle": "module", "citations": [CITE]},
         "service": {"kind": "endpoint", "name": "GET /api/loans/{loanId}", "lifecycle": "service"}}],
        "module_only": [{"kind": "endpoint", "name": "GET /api/loans/{id}/history", "lifecycle": "module"}],
        "service_only": [], "module_state": "active"})
    r = client.get("/api/code-graph/domains/loan/parity").json()
    assert r["pairs"][0]["route"] == "GET /api/loans/{}" and r["module_only"][0]["name"].endswith("/history")

    Stub.answers[("PUT", "/v1/domains/loan/module-state")] = (200, {**OK, "domain": "loan",
                                                                    "module_state": "deprecated"})
    r = client.put("/api/code-graph/domains/loan/module-state", json={"state": "deprecated"})
    assert r.status_code == 200 and r.json()["module_state"] == "deprecated"
    assert Stub.seen[-1]["body"] == {"project": projects.DEFAULT, "state": "deprecated"}
    assert client.put("/api/code-graph/domains/loan/module-state", json={"state": "gone"}).status_code == 422
    Stub.answers[("PUT", "/v1/domains/loan/module-state")] = (500, {"detail": "down"})
    assert client.put("/api/code-graph/domains/loan/module-state", json={"state": "active"}).status_code == 502


def test_steps_that_compare_module_and_service_get_the_parity_pairs(client, graph, tmp_path):
    from app.agents.code_facts import code_facts_brief
    Stub.answers[("POST", "/v1/task-pack")] = (200, {**OK, "graph_sha": "abcdef0123456789", "run_id": "r",
                                                     "stage": "monolith_integration", "facts": [
        {"kind": "caller", "name": "Batch.run", "summary": "calls LoanService.create", "citations": [CITE]}]})
    Stub.answers[("GET", "/v1/domains/loan/parity")] = (200, {**OK, "domain": "loan", "pairs": [
        {"route": "POST /api/loans", "module": {"kind": "endpoint", "name": "POST /api/loans", "citations": [CITE]},
         "service": {"kind": "endpoint", "name": "POST /api/loans"}}],
        "module_only": [], "service_only": [{"kind": "endpoint", "name": "DELETE /api/loans/{loanId}"}],
        "module_state": "active"})
    logs = []
    ctx = SimpleNamespace(domain="loan", operation="create", settings={"codebrain_provider": "http"},
                          stage="monolith_integration", stage_def=SimpleNamespace(code={"repository": ""}),
                          legacy=None, monolith_sha=None, base_sha=None, code_dir=".", run_id="r", log=logs.append)
    brief = code_facts_brief(ctx)
    assert "- `Batch.run` (caller)" in brief
    assert "- `POST /api/loans`: module `POST /api/loans` ↔ service `POST /api/loans`" in brief
    assert "### In the service only (nothing to compare in the module)" in brief and "DELETE /api/loans" in brief
    ctx.stage = "modular_monolith"
    assert "parity" not in code_facts_brief(ctx)


def test_renaming_the_module_folders_registers_the_domains_again(client, graph):
    assert client.post("/api/domains", json={"key": "cg-loan", "name": "Loans"}).status_code == 201
    _wait_for_anchors(1)
    before = len(_anchor_calls())
    r = client.put(f"/api/projects/{projects.DEFAULT}/settings", json={"domain_module_dir_pattern": "modules/{domain}-domain"})
    assert r.status_code == 200, r.text
    try:
        calls = _wait_for_anchors(before + 1)
        domain = next(d for d in calls[-1]["body"]["domains"] if d["key"] == "cg-loan")
        assert domain["module_paths"][0] == "modules/cg-loan-domain"
        # a setting the anchors don't use: nothing registered
        count = len(_anchor_calls())
        client.put(f"/api/projects/{projects.DEFAULT}/settings", json={"event_topic_pattern": "{domain}.events"})
        time.sleep(0.3)
        assert len(_anchor_calls()) == count
    finally:
        settings_store.update_project(projects.DEFAULT, {"domain_module_dir_pattern": "{domain}-domain",
                                                         "event_topic_pattern": "{domain}-events"})


def test_each_domains_service_repositories_are_registered_with_the_graph(client, graph):
    assert client.post("/api/domains", json={"key": "cg-loan", "name": "Loans"}).status_code == 201
    svc = "https://dev.azure.com/bank/Loans/_git/loan-service"
    Stub.answers[("PUT", "/v1/repos")] = (200, {**OK, "repos": [{"repo_id": "loan-service", "url": svc,
                                                                 "status": "added", "message": ""}]})
    inputs = {"microservice_scaffold": {"paths": [], "notes": "", "repository": svc, "base_branch": "main"},
              "independent_tests": {"paths": [], "notes": "", "repository": svc + ".git", "base_branch": ""},
              "modernise_and_test": {"paths": [], "notes": "",
                                     "repository": "https://dev.azure.com/bank/Loans/_git/loan-modern"},
              "orchestrator_service": {"paths": [], "notes": "",
                                       "repository": "https://dev.azure.com/bank/Loans/_git/loan-orchestrator"}}
    assert client.put("/api/domains/cg-loan", json={"agent_inputs": inputs}).status_code == 200
    deadline = time.time() + 5
    while not [c for c in Stub.seen if c["path"] == "/v1/repos"] and time.time() < deadline:
        time.sleep(0.05)
    sent = [c for c in Stub.seen if c["path"] == "/v1/repos"][-1]["body"]
    assert sent["project"] == projects.DEFAULT
    assert sorted((r["repo_id"], r["domain"], r["url"]) for r in sent["repos"]) == [
        ("loan-modern", "cg-loan", "https://dev.azure.com/bank/Loans/_git/loan-modern"),
        ("loan-orchestrator", "cg-loan", "https://dev.azure.com/bank/Loans/_git/loan-orchestrator"),
        ("loan-service", "cg-loan", svc)]  # the service and its tests' repository: registered once
    assert all(r["role"] == "service" and r["path"] is None for r in sent["repos"])  # no mirror here yet
    time.sleep(0.2)
    state = client.get("/api/code-graph").json()
    assert state["anchors"]["report"]["repositories"][0]["repo_id"] == "loan-service"

    Stub.answers[("PUT", "/v1/repos")] = (200, {**OK, "available": False, "message": "x", "repos": [
        {"repo_id": "loan-service", "url": svc, "status": "failed", "message": "git clone failed: auth"}]})
    state = client.post("/api/code-graph/connect").json()
    assert "Service repositories not registered: loan-service: git clone failed: auth" in state["anchors"]["error"]


def test_only_the_steps_that_carve_out_or_lift_the_code_get_a_task_pack(client, graph):
    from app.agents.code_facts import code_facts_brief
    Stub.answers[("POST", "/v1/task-pack")] = (200, {**OK, "run_id": "r", "stage": "x", "facts": [
        {"kind": "method", "name": "LoanService.create", "citations": [CITE]}]})
    Stub.answers[("GET", "/v1/domains/loan/parity")] = (200, {**OK, "domain": "loan", "pairs": [
        {"route": "POST /api/loans", "module": {"kind": "endpoint", "name": "POST /api/loans"},
         "service": {"kind": "endpoint", "name": "POST /api/loans"}}], "module_only": [], "service_only": []})

    def brief(stage):
        before = len([c for c in Stub.seen if c["path"] == "/v1/task-pack"])
        ctx = SimpleNamespace(domain="loan", operation="create", settings={"codebrain_provider": "http"}, stage=stage,
                              stage_def=SimpleNamespace(code={"repository": ""}), legacy=None, monolith_sha=None,
                              base_sha=None, code_dir=".", run_id="r", log=lambda m: None)
        text = code_facts_brief(ctx)
        return text, len([c for c in Stub.seen if c["path"] == "/v1/task-pack"]) - before

    text, asked = brief("modular_monolith")
    assert asked == 1 and "LoanService.create" in text
    assert brief("modernise_and_test") == ("", 0)  # works on what the run built: nothing from the graph
    text, asked = brief("independent_tests")
    assert asked == 0 and "LoanService.create" not in text and "`POST /api/loans`: module" in text
