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
            "module_paths": ["cg-loan-domain", "cg-loan-orchestrator"],
            "owned_classes": [], "owned_methods": []} in body["domains"]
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


DEPRECATED_LOAN = {"kind": "method", "name": "LoanModuleService.get", "lifecycle": "deprecated", "domain": "loan",
                   "citations": [CITE]}


def _ctx(domain, stage="modular_monolith"):
    return SimpleNamespace(domain=domain, operation="close", settings={"codebrain_provider": "http"}, stage=stage,
                           stage_def=SimpleNamespace(code={"repository": ""}), legacy=None, monolith_sha=None,
                           base_sha=None, code_dir=".", run_id="r", log=lambda m: None)


def test_another_domains_run_is_pointed_from_a_deprecated_module_to_its_service(client, graph):
    from app.agents.code_facts import code_facts_brief, render
    from app.codebrain.models import FeaturePack
    Stub.answers[("POST", "/v1/task-pack")] = (200, {**OK, "run_id": "r", "stage": "modular_monolith", "facts": [
        {"kind": "method", "name": "CustomerCloser.close", "lifecycle": "legacy", "citations": [CITE]},
        DEPRECATED_LOAN]})
    Stub.answers[("GET", "/v1/domains/loan/parity")] = (200, {**OK, "domain": "loan", "module_state": "deprecated",
        "pairs": [{"route": "GET /api/loans/{}", "module": {"kind": "endpoint", "name": "GET /api/loans/{id}"},
                   "service": {"kind": "endpoint", "name": "GET /api/loans/{loanId}", "citations": [CITE]}}],
        "module_only": [], "service_only": []})
    text = code_facts_brief(_ctx("customer"))
    assert "### Code in deprecated modules (don't call or change it in new code)" in text
    assert "The loan domain's module in the monolith is deprecated" in text and "`LoanModuleService.get` is in it" in text
    assert "new code calls the loan service's API instead" in text
    assert "#### The loan service's API (to call instead of its deprecated module)" in text
    assert "- `GET /api/loans/{}`: `GET /api/loans/{loanId}`" in text

    # the domain's own run (deleting its module, say) gets no such note; nor does an answer without deprecated code
    assert "deprecated modules" not in code_facts_brief(_ctx("loan"))
    assert "deprecated modules" not in render(FeaturePack(provider="local", feature={"domain": "c", "key": "k"}, facts=[
        {"kind": "method", "name": "X.y", "lifecycle": "module", "domain": "loan"}]), "customer")
    # a graph that doesn't say whose module it is: the note still stands, without endpoints
    pack = FeaturePack(provider="local", feature={"domain": "c", "key": "k"}, facts=[{**DEPRECATED_LOAN, "domain": None}])
    assert "- A domain module in the monolith is deprecated" in render(pack, "customer")
    assert "new code calls the API of the service that replaced it instead" in render(pack, "customer")


def test_files_in_a_deprecated_module_are_told_by_its_folders(client, graph):
    Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [], "deprecated_modules": ["loan"]})
    files = ["loan-domain/src/main/java/com/acme/loan/LoanApi.java", "customer-domain/src/X.java", "src/Legacy.java"]
    assert code_graph.in_deprecated_modules(projects.DEFAULT, files) == {files[0]: "loan"}
    Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": []})  # a graph that doesn't say: nothing flagged
    assert code_graph.in_deprecated_modules(projects.DEFAULT, files) == {}


def _calls(path):
    return [c for c in Stub.seen if c["path"] == path]


def test_registering_registers_the_monolith_too_under_the_id_it_already_has(client, graph, tmp_path):
    monolith = "https://gitlab.example.com/bank/iprompt.git"
    before = settings_store.get_project(projects.DEFAULT).get("monolith_repo")
    settings_store.update_project(projects.DEFAULT, {"monolith_repo": monolith})
    Stub.answers[("PUT", "/v1/repos")] = (200, {**OK, "repos": []})
    import shutil
    import subprocess

    from app import repos
    mirror = repos.mirror_dir(projects.DEFAULT, monolith)
    try:
        # the Studio's own clone isn't there yet: the monolith waits for it (else the graph clones from the URL)
        Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": []})
        before_calls = len(_calls("/v1/repos"))
        client.post("/api/code-graph/connect")
        assert all(r["role"] != "monolith" for c in _calls("/v1/repos")[before_calls:] for r in c["body"]["repos"])
        mirror.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "--bare", str(mirror)], check=True)
        client.post("/api/code-graph/connect")
        sent = _calls("/v1/repos")[-1]["body"]["repos"]
        assert sent[0] == {"repo_id": "monolith", "role": "monolith", "domain": None, "url": monolith,
                           "path": str(mirror), "branch": settings_store.get_project(projects.DEFAULT).get(
                               "monolith_branch") or None}  # the project's base branch: what it is indexed at
        # registered by hand under another id: it keeps it
        Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [{"repo_id": "iprompt", "role": "monolith",
                                                                      "synced_sha": "abc", "status": "synced"}]})
        client.post("/api/code-graph/connect")
        assert _calls("/v1/repos")[-1]["body"]["repos"][0]["repo_id"] == "iprompt"
        assert "monolith_repo" in code_graph.ANCHOR_SETTINGS  # a new monolith URL registers again
    finally:
        settings_store.update_project(projects.DEFAULT, {"monolith_repo": before or ""})
        shutil.rmtree(mirror, ignore_errors=True)


def test_sync_now_test_connection_and_coverage(client, graph):
    Stub.answers[("POST", "/v1/sync")] = (202, {**OK, "accepted": True, "repo_id": "monolith", "sha": "HEAD"})
    r = client.post("/api/code-graph/repos/monolith/sync")
    assert r.status_code == 202 and r.json() == {"accepted": True, "repo_id": "monolith"}
    deadline = time.time() + 5
    while not _calls("/v1/sync") and time.time() < deadline:
        time.sleep(0.05)
    assert _calls("/v1/sync")[-1]["body"] == {"project": projects.DEFAULT, "repo_id": "monolith", "sha": "HEAD"}

    Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [], "contract_version": "1.3.0"})
    check = client.get("/api/code-graph/check").json()
    assert check["reachable"] and check["token_accepted"] and check["contract_version"] == "1.3.0"
    Stub.answers[("GET", "/v1/status")] = (401, {"detail": "token"})
    check = client.get("/api/code-graph/check").json()
    assert check["reachable"] and check["token_accepted"] is False and "HTTP 401" in check["message"]

    Stub.answers[("GET", "/v1/repos/monolith/coverage")] = (200, {**OK, "repo_id": "monolith", "sha": "abc",
        "metrics": [{"key": "calls", "label": "Calls resolved", "value": "90.0% of 10"}], "not_read_yet": []})
    figures = client.get("/api/code-graph/repos/monolith/coverage").json()
    assert figures["available"] and figures["metrics"][0]["value"] == "90.0% of 10"
    # a provider without coverage (before contract v1.3)
    assert "doesn't report coverage" in client.get("/api/code-graph/repos/other/coverage").json()["message"]


CODE_MAP = {**OK, "graph_sha": "abcdef0123456789", "repo_id": "monolith", "classes": 120, "shared_total": 1,
            "leftovers": 0, "clusters": [
    {"id": "c1", "hint": ["loan", "approval"], "classes": 30, "entry_points": 12, "cohesion": 0.9,
     "central": [{"name": "LoanService", "fqn": "com.acme.loan.LoanService", "citations": [CITE]}],
     "packages": [{"package": "com.acme.loan", "classes": 30, "of": 30, "whole": True}],
     "entry_samples": ["POST /loan/create.do", "@Scheduled OverdueJob.run"], "writes": ["LOAN"], "writes_total": 1,
     "reads": ["BRANCH"], "reads_total": 1, "depends_on": [{"cluster": "c2", "calls": 7}]},
    {"id": "c2", "hint": ["customer"], "classes": 20, "entry_points": 4, "cohesion": 0.8, "central": [],
     "packages": [{"package": "com.acme.customer", "classes": 20, "of": 20, "whole": True}],
     "entry_samples": [], "writes": ["CUSTOMER"], "writes_total": 1, "reads": [], "reads_total": 0, "depends_on": []}],
    "shared": [{"name": "Util", "fqn": "com.acme.util.Util", "used_by": 40}],
    "contested_tables": [{"table": "AUDIT_LOG", "clusters": ["c1", "c2"]}],
    "packages": [{"package": "com.acme.loan", "classes": 30}, {"package": "com.acme.customer", "classes": 20},
                 {"package": "com.acme.util", "classes": 5}],
    "tables": [{"table": "LOAN", "written": True, "writers": 3}, {"table": "CUSTOMER", "written": True, "writers": 2},
               {"table": "AUDIT_LOG", "written": True, "writers": 4}, {"table": "BRANCH", "written": False,
                                                                        "writers": 0}]}


def _discovery_ctx(domain="_monolith", operation="bounded-contexts", output_dir=None):
    logs = []
    return SimpleNamespace(domain=domain, operation=operation, settings={"codebrain_provider": "http"}, run_id="r",
                           log=logs.append, output_dir=output_dir, logs=logs)


def test_bounded_contexts_start_from_the_code_graphs_clusters(client, graph):
    from app.agents.code_facts import code_facts_brief
    Stub.answers[("GET", "/v1/discovery/code-map")] = (200, CODE_MAP)
    text = code_facts_brief(_discovery_ctx())
    assert text.startswith("## The monolith's code, clustered by the code graph (commit abcdef0123)")
    assert "120 classes in monolith, in 2 clusters; 1 shared classes set apart." in text
    assert "### c1: loan, approval (30 classes, 12 entry points, cohesion 0.9)" in text
    assert "- Central classes: `LoanService` [src/LoanController.java]" in text
    assert "`com.acme.loan` (30 of 30, all)" in text and "`@Scheduled OverdueJob.run`" in text
    assert "- Writes: `LOAN`" in text and "- Only reads: `BRANCH`" in text and "- Calls into: c2 (7 calls)" in text
    assert "`Util` (used by 40 classes)" in text and "- `AUDIT_LOG`: c1, c2" in text
    # without a graph, or when it can't answer: no section, discovery searches the code as before
    assert code_facts_brief(SimpleNamespace(**{**vars(_discovery_ctx()), "settings": {}})) == ""
    Stub.answers[("GET", "/v1/discovery/code-map")] = (200, {**OK, "available": False, "message": "not indexed"})
    assert code_facts_brief(_discovery_ctx()) == ("## Code facts\nThe code graph has nothing on the monolith (not "
                                                  "indexed): survey the code yourself.")
    # the Code graph page's Code map tab: the same evidence, for the reviewer at the gate
    Stub.answers[("GET", "/v1/discovery/code-map")] = (200, CODE_MAP)
    shown = client.get("/api/code-graph/view/code-map").json()
    assert shown["available"] and [c["id"] for c in shown["clusters"]] == ["c1", "c2"]


def test_a_domains_feature_listing_gets_its_entry_points(client, graph, monkeypatch):
    from app.agents import discovery_facts
    from app.agents.code_facts import code_facts_brief
    monkeypatch.setattr(discovery_facts, "_domain", lambda key: SimpleNamespace(
        owned_packages=["com.acme.loan"], agent_inputs={"domain_features": {"paths": ["src/LoanController.java"]}}))
    Stub.answers[("POST", "/v1/discovery/entry-points")] = (200, {**OK, "graph_sha": "abc", "total": 2, "entries": [
        {"kind": "url", "name": "POST /loan/create.do", "handler": "LoanController.create",
         "handler_class": "com.acme.loan.web.LoanController", "writes": ["LOAN"], "reads": ["BRANCH"], "sql": 2,
         "outside": ["com.acme.customer"], "citations": [CITE]},
        {"kind": "scheduled", "name": "@Scheduled OverdueJob.run", "handler": "OverdueJob.run",
         "handler_class": "com.acme.loan.batch.OverdueJob", "writes": [], "reads": ["LOAN"], "sql": 1, "outside": [],
         "citations": []}]})
    text = code_facts_brief(_discovery_ctx("loan", "_features"))
    assert "## The entry points of `loan`, from the code graph" in text and "2 entry point(s)." in text
    assert ("- `POST /loan/create.do` → `LoanController.create`: writes LOAN; reads BRANCH; reaches "
            "`com.acme.customer` [src/LoanController.java]") in text
    assert "### `OverdueJob`" in text and "- `@Scheduled OverdueJob.run` (scheduled) → `OverdueJob.run`: reads LOAN" in text
    sent = [c for c in Stub.seen if c["path"] == "/v1/discovery/entry-points"][-1]["body"]
    assert sent["packages"] == ["com.acme.loan"] and sent["files"] == ["src/LoanController.java"]


def test_every_written_table_and_package_is_owned_or_named(client, graph, tmp_path):
    from app.agents.discovery_facts import coverage_problems
    Stub.answers[("GET", "/v1/discovery/code-map")] = (200, CODE_MAP)
    (tmp_path / "bounded-contexts.yaml").write_text(
        "contexts:\n  - key: loan\n    name: Loan\n    packages: [com.acme.loan]\n    tables: [LOAN]\n")
    (tmp_path / "bounded-contexts.md").write_text("# Contexts\n")
    problems = coverage_problems(_discovery_ctx(), tmp_path)
    assert len(problems) == 2
    assert problems[0].startswith("Tables the code writes that no context owns and bounded-contexts.md doesn't name")
    assert "CUSTOMER, AUDIT_LOG" in problems[0] and "BRANCH" not in problems[0]  # only read: not asked for
    assert "com.acme.customer, com.acme.util" in problems[1]
    # owned, or named as shared: nothing left
    (tmp_path / "bounded-contexts.md").write_text("# Contexts\n## Shared\n`com.acme.util` and AUDIT_LOG are shared.\n")
    (tmp_path / "bounded-contexts.yaml").write_text(
        "contexts:\n  - key: loan\n    name: Loan\n    packages: [com.acme.loan]\n    tables: [LOAN]\n"
        "  - key: customer\n    name: Customer\n    packages: [com.acme.customer]\n    tables: [CUSTOMER]\n")
    assert coverage_problems(_discovery_ctx(), tmp_path) == []
    assert coverage_problems(SimpleNamespace(**{**vars(_discovery_ctx()), "settings": {}}), tmp_path) == []


def test_discovery_waits_while_the_monolith_is_indexed(client, graph, monkeypatch):
    from app.agents import discovery_facts
    from app.agents.code_facts import code_facts_brief
    monolith = "https://gitlab.example.com/bank/iprompt.git"
    before = settings_store.get_project(projects.DEFAULT).get("monolith_repo")
    settings_store.update_project(projects.DEFAULT, {"monolith_repo": monolith})
    monkeypatch.setattr(discovery_facts, "POLL_SECONDS", 0.01)
    states = iter(["cloning", "syncing", "synced"])

    def status():
        state = next(states, "synced")
        return (200, {**OK, "repos": [{"repo_id": "monolith", "role": "monolith", "status": state,
                                       "synced_sha": "abc" if state == "synced" else None}]})
    try:
        assert discovery_facts._indexing(projects.DEFAULT) is None  # synced (the fixture's status): nothing to wait for
        Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [{"repo_id": "monolith", "role": "monolith",
                                                                      "status": "syncing", "synced_sha": None}]})
        assert discovery_facts._indexing(projects.DEFAULT) == "the code graph is still syncing the monolith"
        Stub.answers[("GET", "/v1/status")] = (200, {**OK, "repos": [{"repo_id": "monolith", "role": "monolith",
                                                                      "status": "failed", "synced_sha": None}]})
        assert discovery_facts._indexing(projects.DEFAULT) is None  # failed: discovery goes on without it

        calls = []
        monkeypatch.setattr(discovery_facts, "_indexing", lambda project: calls.append(1) or (
            None if len(calls) > 2 else "the code graph is still syncing the monolith"))
        Stub.answers[("GET", "/v1/discovery/code-map")] = (200, CODE_MAP)
        ctx = _discovery_ctx()
        text = code_facts_brief(ctx)
        assert text.startswith("## The monolith's code, clustered by the code graph") and len(calls) == 3
        assert ctx.logs[0].startswith("Waiting for the code graph before starting: the code graph is still syncing")
        assert "The code graph has indexed the monolith: starting from it" in ctx.logs

        # it gives up after a while, and goes on without the graph's wait
        monkeypatch.setattr(discovery_facts, "_indexing", lambda project: "the code graph is still syncing")
        monkeypatch.setattr(discovery_facts, "WAIT_MINUTES", 0)
        ctx = _discovery_ctx()
        code_facts_brief(ctx)
        assert any(m.startswith("Going on after waiting 0 minutes") for m in ctx.logs)
    finally:
        settings_store.update_project(projects.DEFAULT, {"monolith_repo": before or ""})


def test_a_finished_clone_of_the_monolith_registers_it_with_the_graph(client, monkeypatch):
    from app import legacy, repos
    scheduled = []
    monkeypatch.setattr(repos, "fetch", lambda *a, **k: None)
    monkeypatch.setattr(legacy, "refresh", lambda project: None)
    monkeypatch.setattr(code_graph, "schedule", lambda project=None: scheduled.append(project))
    before = settings_store.get_project(projects.DEFAULT).get("monolith_repo")
    settings_store.update_project(projects.DEFAULT, {"monolith_repo": "https://gitlab.example.com/bank/x.git"})
    try:
        assert repos.fetch_in_background(projects.DEFAULT)
        deadline = time.time() + 5
        while not scheduled and time.time() < deadline:
            time.sleep(0.02)
        assert scheduled == [projects.DEFAULT] and not repos.busy(projects.DEFAULT)
        monkeypatch.setattr(repos, "fetch", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("auth")))
        scheduled.clear()
        assert repos.fetch_in_background(projects.DEFAULT)
        time.sleep(0.3)
        assert scheduled == []  # a failed clone registers nothing
    finally:
        settings_store.update_project(projects.DEFAULT, {"monolith_repo": before or ""})


def test_drift_shows_what_nobody_has_reviewed(client, graph):
    Stub.answers[("GET", "/v1/discovery/drift")] = (200, {**OK, "graph_sha": "abc",
        "unowned_packages": [{"key": "package:com.acme.util", "package": "com.acme.util", "classes": 4},
                             {"key": "package:com.acme.newstuff", "package": "com.acme.newstuff", "classes": 2}],
        "unowned_tables": [{"key": "table:LOAN_FEE", "table": "LOAN_FEE", "written_by": ["loan"]}],
        "broken_entry_points": [{"key": "entry:loan/create:Gone.go", "domain": "loan", "feature": "create",
                                 "value": "Gone.go"}],
        "uncovered_entry_points": [], "foreign_writes": []})
    d = client.get("/api/code-graph/drift").json()
    assert d["open"] == 4 and d["known"] == 0
    d = client.post("/api/code-graph/drift/known", json={"keys": ["package:com.acme.util"]}).json()
    assert d["open"] == 3 and d["known"] == 1
    assert [p["package"] for p in d["unowned_packages"]] == ["com.acme.newstuff"]  # only the new one shows
    assert code_graph.known(projects.DEFAULT)["package:com.acme.util"]["by"]
    d = client.post("/api/code-graph/drift/known", json={"keys": ["*"], "known": False}).json()
    assert d["open"] == 4 and d["known"] == 0
    # a provider without drift (before contract v1.5)
    del Stub.answers[("GET", "/v1/discovery/drift")]
    assert "doesn't report drift" in client.get("/api/code-graph/drift").json()["message"]


def test_discovery_is_told_to_check_the_code_and_what_the_graph_cant_see(client, graph, monkeypatch):
    from app.agents import discovery_facts
    from app.agents.code_facts import code_facts_brief
    Stub.answers[("GET", "/v1/discovery/code-map")] = (200, CODE_MAP)
    Stub.answers[("GET", "/v1/repos/monolith/coverage")] = (200, {**OK, "repo_id": "monolith", "sha": "abc",
        "metrics": [{"key": "calls", "label": "Calls into the application's own code resolved", "value": "82.5% of 900"},
                    {"key": "endpoints", "label": "URLs routed to a handler", "value": "100.0% of 40"}],
        "not_read_yet": [{"what": "SQL assembled in StringBuilder / StringBuffer", "files": 12}]})
    text = code_facts_brief(_discovery_ctx())
    assert "### Check each context in the code before you name it" in text
    assert "read its central classes and at least one of its entry points end to end" in text
    assert "the code wins" in text and "cite for each context the files you read" in text
    assert "### What the code graph can't see (search the code for these yourself)" in text
    assert "- SQL assembled in StringBuilder / StringBuffer: 12 file(s)." in text
    assert "- Only 82.5% of 900 calls into the application's own code resolved" in text
    assert "URLs routed" not in text.split("### The clusters")[0]  # 100%: nothing to warn about
    assert text.index("### Check each context") < text.index("### The clusters") < text.index("### c1:")

    # the features listing too
    monkeypatch.setattr(discovery_facts, "_domain", lambda key: SimpleNamespace(owned_packages=["com.acme.loan"],
                                                                                agent_inputs={}))
    Stub.answers[("POST", "/v1/discovery/entry-points")] = (200, {**OK, "total": 1, "entries": [
        {"kind": "url", "name": "POST /loan/create.do", "handler": "LoanController.create", "handler_class": "x.L",
         "writes": [], "reads": [], "sql": 0, "outside": [], "citations": []}]})
    text = code_facts_brief(_discovery_ctx("loan", "_features"))
    assert "### Check each feature in the code" in text and "SQL assembled in StringBuilder" in text
    # a graph without coverage (before contract v1.3): the brief stands without that section
    del Stub.answers[("GET", "/v1/repos/monolith/coverage")]
    assert "can't see" not in code_facts_brief(_discovery_ctx())


@pytest.fixture
def no_recorded_contexts():
    """Leaves no recorded bounded contexts behind (the discovery tests read them)."""
    from app import discovery_store
    from app.db.models import Setting
    from app.db.session import session_scope

    def clear():
        with session_scope() as s:
            for key in (discovery_store.CONTEXTS_SETTING, discovery_store.CODE_MAP_SETTING):
                s.query(Setting).filter(Setting.project == projects.DEFAULT, Setting.key == key).delete()
    clear()
    yield
    clear()


def test_contexts_name_their_clusters_and_a_domains_features_are_listed_from_them(client, graph, monkeypatch,
                                                                                    no_recorded_contexts):
    from app import discovery_store
    from app.agents import discovery_facts
    from app.agents.code_facts import code_facts_brief
    from app.db.session import session_scope
    from app.contracts_store import InvalidDocument
    yaml_text = ("contexts:\n  - key: cg-loan\n    name: Loan\n    packages: [com.acme.all]\n    tables: [LOAN]\n"
                 "    clusters: [c1, c4]\n  - key: cg-cust\n    name: Customer\n    tables: [CUSTOMER]\n")
    contexts = discovery_store.parse_bounded_contexts(yaml_text)
    assert contexts[0]["clusters"] == ["c1", "c4"] and contexts[1]["clusters"] == []
    with pytest.raises(InvalidDocument, match="not cluster ids"):
        discovery_store.parse_bounded_contexts(yaml_text.replace("[c1, c4]", "[loan]"))

    # the run was given the code map at a commit; approving records each context's clusters with it
    discovery_store.remember_code_map(projects.DEFAULT, "run-1", "abcdef0123456789")
    with session_scope() as s:
        discovery_store._save_recorded(s, projects.DEFAULT, "run-1", contexts)
    assert discovery_store.domain_clusters(projects.DEFAULT, "cg-loan") == (["c1", "c4"], "abcdef0123456789")
    assert discovery_store.domain_clusters(projects.DEFAULT, "cg-cust") == ([], "abcdef0123456789")

    # the features listing asks for the entry points of those clusters, at that commit
    monkeypatch.setattr(discovery_facts, "_domain", lambda key: SimpleNamespace(owned_packages=["com.acme.all"],
                                                                                agent_inputs={}))
    Stub.answers[("POST", "/v1/discovery/entry-points")] = (200, {**OK, "total": 1, "entries": [
        {"kind": "url", "name": "POST /loan/0", "handler": "LoanController.l0", "handler_class": "com.acme.all.L",
         "writes": ["LOAN"], "reads": [], "sql": 1, "outside": [], "citations": []}]})
    assert "POST /loan/0" in code_facts_brief(_discovery_ctx("cg-loan", "_features"))
    sent = [c for c in Stub.seen if c["path"] == "/v1/discovery/entry-points"][-1]["body"]
    assert sent["clusters"] == ["c1", "c4"] and sent["sha"] == "abcdef0123456789"
    # without clusters (an older contexts file): by packages, as before; and no "clusters" sent at all
    code_facts_brief(_discovery_ctx("cg-cust", "_features"))
    sent = [c for c in Stub.seen if c["path"] == "/v1/discovery/entry-points"][-1]["body"]
    assert "clusters" not in sent and sent["packages"] == ["com.acme.all"] and sent["sha"] is None


def test_the_contexts_brief_shows_hubs_split_classes_and_weak_structure(client, graph):
    from app.agents.code_facts import code_facts_brief
    Stub.answers[("GET", "/v1/discovery/code-map")] = (200, {**CODE_MAP,
        "stats": {"largest_share": 0.41, "modularity": 0.22},
        "hubs": [{"name": "BaseAction", "fqn": "com.acme.web.BaseAction", "uses": 120}],
        "god_classes": [{"name": "CommonService", "fqn": "com.acme.CommonService", "methods": 140,
                         "clusters": [{"cluster": "c1", "methods": 60}, {"cluster": "c2", "methods": 45}]}],
        "core_tables": ["CUSTOMER"]})
    text = code_facts_brief(_discovery_ctx())
    assert "**This code clusters weakly** (the largest cluster holds 41% of the classes, modularity 0.22)" in text
    assert "`BaseAction` (calls 120 classes)" in text
    assert "- `CommonService` (140 methods): 60 in c1, 45 in c2" in text
    assert "### Core tables (read all over: whoever writes them owns them)" in text
    assert "give each context the ids of the clusters it is made of under `clusters`" in text
    Stub.answers[("GET", "/v1/discovery/code-map")] = (200, CODE_MAP)
    assert "clusters weakly" not in code_facts_brief(_discovery_ctx())


def test_a_domain_shows_the_clusters_it_was_found_from(client, graph, no_recorded_contexts):
    from app import discovery_store
    from app.db.session import session_scope
    assert "wasn't found from the code map" in client.get("/api/code-graph/domains/cg-loan/clusters").json()["message"]

    contexts = discovery_store.parse_bounded_contexts(
        "contexts:\n  - key: cg-loan\n    name: Loan\n    tables: [LOAN]\n    clusters: [c1, c9]\n")
    discovery_store.remember_code_map(projects.DEFAULT, "run-2", "abcdef0123456789")
    with session_scope() as s:
        discovery_store._save_recorded(s, projects.DEFAULT, "run-2", contexts)
    Stub.answers[("GET", "/v1/discovery/code-map")] = (200, CODE_MAP)  # graph_sha abcdef0123456789
    d = client.get("/api/code-graph/domains/cg-loan/clusters").json()
    assert d["available"] and [c["id"] for c in d["clusters"]] == ["c1"] and d["missing"] == ["c9"]
    assert d["sha"] == "abcdef0123456789" and d["current_sha"] == "abc" and d["stale"]  # synced since
    from urllib.parse import parse_qs, urlsplit
    asked = [c for c in Stub.seen if c["path"].startswith("/v1/discovery/code-map")][-1]
    assert parse_qs(urlsplit(asked["path"]).query)["sha"] == ["abcdef0123456789"]  # that commit's, not the latest

    # that commit's index is gone (the graph answers another commit): ids would mislead, so none are shown
    Stub.answers[("GET", "/v1/discovery/code-map")] = (200, {**CODE_MAP, "graph_sha": "ffff000011112222"})
    d = client.get("/api/code-graph/domains/cg-loan/clusters").json()
    assert not d["available"] and "isn't available any more" in d["message"] and d["clusters"] == []


def _clusters_recorded(contexts_yaml, sha="abcdef0123456789", run_id="run-own"):
    from app import discovery_store
    from app.db.session import session_scope
    discovery_store.remember_code_map(projects.DEFAULT, run_id, sha)
    with session_scope() as s:
        discovery_store._save_recorded(s, projects.DEFAULT, run_id,
                                       discovery_store.parse_bounded_contexts(contexts_yaml))


def _domain_code(key):
    from app.db.models import Domain
    from app.db.session import session_scope
    with session_scope() as s:
        return dict(s.get(Domain, (projects.DEFAULT, key)).owned_code or {})


def test_approved_clusters_become_what_each_domain_owns(client, graph, no_recorded_contexts):
    for key in ("cg-loan", "cg-cust"):
        assert client.post("/api/domains", json={"key": key, "name": key}).status_code == 201
    try:
        _clusters_recorded("contexts:\n  - key: cg-loan\n    name: Loan\n    clusters: [c1, c3]\n"
                           "  - key: cg-cust\n    name: Customer\n    clusters: [c2, c3]\n")
        Stub.answers[("POST", "/v1/discovery/cluster-members")] = (200, {**OK, "graph_sha": "abcdef0123456789",
            "members": {"c1": {"classes": ["com.acme.all.LoanDao"], "methods": ["com.acme.all.CommonService#loan1"]},
                        "c2": {"classes": ["com.acme.all.CustDao"], "methods": ["com.acme.all.CommonService#cust1"]},
                        "c3": {"classes": ["com.acme.all.Rates"], "methods": []}}})
        client.post("/api/code-graph/connect")
        loan = _domain_code("cg-loan")
        assert loan["classes"] == ["com.acme.all.LoanDao"] and loan["methods"] == ["com.acme.all.CommonService#loan1"]
        assert loan["contested"] == ["com.acme.all.Rates"]  # both domains' clusters hold it: neither owns it yet
        assert loan["derived"]["clusters"] == ["c1", "c3"] and loan["derived"]["sha"] == "abcdef0123456789"
        assert _domain_code("cg-cust")["methods"] == ["com.acme.all.CommonService#cust1"]
        sent = [c for c in Stub.seen if c["path"] == "/v1/anchors"][-1]["body"]["domains"]
        anchor = next(d for d in sent if d["key"] == "cg-loan")
        assert anchor["owned_classes"] == ["com.acme.all.LoanDao"]
        assert anchor["owned_methods"] == ["com.acme.all.CommonService#loan1"]
        asked = [c for c in Stub.seen if c["path"] == "/v1/discovery/cluster-members"]
        assert asked[-1]["body"] == {"project": projects.DEFAULT, "clusters": ["c1", "c2", "c3"],
                                     "sha": "abcdef0123456789"}

        # someone settles the contested class and adds one by hand; the domain API checks the method form
        r = client.put("/api/domains/cg-loan", json={"owned_classes": ["com.acme.all.LoanDao", "com.acme.all.Rates",
                                                                       "com.acme.all.Extra"]})
        assert r.status_code == 200 and r.json()["owned_code"]["contested"] == []
        assert client.put("/api/domains/cg-loan", json={"owned_methods": ["NoHash"]}).status_code == 422

        # derived once per approval; a new approval replaces what was derived, and keeps what people added
        before = len(asked)
        client.post("/api/code-graph/connect")
        assert len([c for c in Stub.seen if c["path"] == "/v1/discovery/cluster-members"]) == before
        _clusters_recorded("contexts:\n  - key: cg-loan\n    name: Loan\n    clusters: [c2]\n", run_id="run-own-2")
        client.post("/api/code-graph/connect")
        loan = _domain_code("cg-loan")
        assert loan["classes"] == ["com.acme.all.CustDao", "com.acme.all.Extra", "com.acme.all.Rates"]
        assert "com.acme.all.LoanDao" not in loan["classes"]  # derived before, not any more
    finally:
        for key in ("cg-loan", "cg-cust"):
            client.delete(f"/api/domains/{key}?with_runs=true")


def test_a_cluster_ids_commit_that_is_gone_is_reported_and_tried_again(client, graph, no_recorded_contexts):
    assert client.post("/api/domains", json={"key": "cg-loan", "name": "Loan"}).status_code == 201
    try:
        _clusters_recorded("contexts:\n  - key: cg-loan\n    name: Loan\n    clusters: [c1]\n")
        Stub.answers[("POST", "/v1/discovery/cluster-members")] = (200, {**OK, "available": False,
                                                                         "message": "isn't indexed any more"})
        state = client.post("/api/code-graph/connect").json()
        assert "couldn't be found from the code map's clusters: isn't indexed any more" in state["anchors"]["error"]
        assert _domain_code("cg-loan") == {}
    finally:
        client.delete("/api/domains/cg-loan?with_runs=true")


def test_the_dependency_brief_says_which_other_domains_the_feature_reaches(client, graph):
    from app.agents.code_facts import code_facts_brief
    Stub.answers[("POST", "/v1/impact")] = (200, {**OK, "graph_sha": "abc", "files": [
        {"repo": "monolith", "path": "src/Loan.java", "reason": "in the feature's code", "lifecycle": "legacy",
         "domain": "loan"},
        {"repo": "monolith", "path": "src/CustCheck.java", "reason": "in the feature's code", "lifecycle": "legacy",
         "domain": "customer"},
        {"repo": "monolith", "path": "src/Misc.java", "reason": "in the feature's code", "lifecycle": "legacy"}],
        "callers": [{"kind": "caller", "name": "Fraud.scan", "domain": "fraud", "citations": [CITE]},
                    {"kind": "table", "name": "CUSTOMER", "domain": "customer", "citations": []}], "hotspots": []})
    ctx = SimpleNamespace(domain="loan", operation="create", settings={"codebrain_provider": "http"},
                          stage="dependency_analysis", stage_def=SimpleNamespace(code=None), legacy=None,
                          monolith_sha=None, base_sha=None, code_dir=".", run_id="r", log=lambda m: None)
    text = code_facts_brief(ctx)
    assert "### Other domains this feature's code reaches (whose code it is, as the domains own it)" in text
    assert "- customer: 1 file(s) of its code on the feature's path; tables `CUSTOMER`" in text
    assert "- fraud: 1 of its classes call the feature's code" in text
    assert "- no domain owns 1 file(s) on the path" in text
    assert "- `src/CustCheck.java` (monolith, customer): in the feature's code" in text
    assert "- `Fraud.scan` (caller, fraud)" in text


def test_the_allocation_is_checked_against_whose_code_it_cites(client, graph, tmp_path):
    from app.agents.ownership_check import allocation_problems
    (tmp_path / "functional-allocation.yaml").write_text("""feature: approve
domain: loan
functionalities:
  - id: F1
    name: Approve the loan
    placement: domain
    reason: Writes LOAN
    code_refs: ["src/Common.java:9"]
  - id: F2
    name: Check the customer
    placement: domain
    reason: Reads the status
    code_refs: ["src/Common.java:30"]
  - id: F3
    name: Ask the customer domain
    placement: domain-call
    calls: [customer]
    reason: Needs its answer
    code_refs: ["src/Common.java:30"]
  - id: F4
    name: Kept on purpose
    placement: domain
    reason: The customer domain's helper is only a formatter; it is copied into loan
    code_refs: ["src/Common.java:30"]
""")
    Stub.answers[("POST", "/v1/owners")] = (200, {**OK, "owners": {
        "src/Common.java:9": {"domain": "loan", "code": "Common.approve", "found": True},
        "src/Common.java:30": {"domain": "customer", "code": "Common.custCheck", "found": True}}})
    ctx = SimpleNamespace(domain="loan", settings={"codebrain_provider": "http"}, output_dir=tmp_path)
    problems = allocation_problems(ctx)
    assert len(problems) == 1 and problems[0].startswith("functional-allocation.yaml: F2 cites code the code graph "
                                                         "says customer owns (src/Common.java:30), but its placement "
                                                         "is domain.")
    assert "or say in its reason, naming customer, why it stays in loan" in problems[0]
    assert allocation_problems(SimpleNamespace(**{**vars(ctx), "settings": {}})) == []  # no graph: nothing asked
    Stub.answers[("POST", "/v1/owners")] = (404, {"detail": "no such route"})  # a graph without it
    assert allocation_problems(ctx) == []


def test_sync_now_indexes_the_commit_of_the_projects_branch(tmp_path, monkeypatch):
    """The graph is brought to the commit the Project page shows (the base branch in the Studio's mirror), made its
    current one even when another branch was synced before; without a mirror, the branch by name."""
    import subprocess

    from app import repos
    from app.codebrain.models import RepoRegistration

    mirror = tmp_path / "mirror"
    mirror.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(mirror), "-c", "user.name=t", "-c", "user.email=t@x", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q", "-b", "master")
    (mirror / "a.txt").write_text("a")
    git("add", "-A")
    git("commit", "-q", "-m", "master")
    master = git("rev-parse", "HEAD")
    git("checkout", "-q", "-b", "release/2.4")
    (mirror / "b.txt").write_text("b")
    git("add", "-A")
    git("commit", "-q", "-m", "release")
    release = git("rev-parse", "HEAD")
    git("checkout", "-q", "master")
    fetched = []
    monkeypatch.setattr(repos, "mirror_dir", lambda project, url=None: mirror)
    monkeypatch.setattr(repos, "fetch", lambda project, url=None, user_id=None: fetched.append(url))

    repo = RepoRegistration(repo_id="monolith", role="monolith", url="https://git/x.git", branch="release/2.4")
    assert code_graph.sync_ref(projects.DEFAULT, repo, 7) == release != master
    assert fetched == [None]  # the monolith's mirror, fetched first
    assert code_graph.sync_ref(projects.DEFAULT, repo.model_copy(update={"branch": None})) == master
    assert code_graph.sync_ref(projects.DEFAULT, repo.model_copy(update={"branch": "gone"})) == "gone"
    monkeypatch.setattr(repos, "mirror_dir", lambda project, url=None: tmp_path / "none")
    assert code_graph.sync_ref(projects.DEFAULT, repo) == "release/2.4"  # the graph resolves it in its copy


def test_changing_the_base_branch_brings_the_graph_to_it(client, graph, monkeypatch):
    synced = []
    monkeypatch.setattr(code_graph, "sync_now", lambda project, repo_id=None, user_id=None: synced.append(repo_id))
    before = settings_store.get_project(projects.DEFAULT).get("monolith_branch") or ""
    try:
        client.put(f"/api/projects/{projects.DEFAULT}/settings", json={"monolith_branch": "release/2.4"})
        client.put(f"/api/projects/{projects.DEFAULT}/settings", json={"monolith_branch": "release/2.4"})
        assert synced == [None]  # once: the second save changed nothing
    finally:
        settings_store.update_project(projects.DEFAULT, {"monolith_branch": before})


def test_the_catalogues_api_contracts_reach_the_graph_with_their_operations(client, graph):
    from app.db.models import Contract
    from app.db.session import session_scope

    spec = """openapi: 3.1.0
paths:
  /internal/api/v1/cg-customer/customers/{id}/kyc:
    get: {operationId: getKyc}
  /internal/api/v1/cg-customer/loans:
    post: {operationId: recordLoan}
    parameters: []
"""
    with session_scope() as s:
        s.merge(Contract(project=projects.DEFAULT, key="cg-customer.kyc", provider="cg-customer", kind="api",
                         name="KYC", spec=spec, consumers=["cg-loan"], status="provided-by-service"))
        s.merge(Contract(project=projects.DEFAULT, key="cg-customer.changed", provider="cg-customer", kind="event",
                         name="Changed", spec="asyncapi: 3.0.0", consumers=[], status="approved"))
        s.merge(Contract(project=projects.DEFAULT, key="cg-customer.old", provider="cg-customer", kind="api",
                         name="Old", spec=spec, consumers=[], status="deprecated"))
    try:
        found = {c.key: c for c in code_graph.contract_anchors(projects.DEFAULT)}
        assert "cg-customer.changed" not in found and "cg-customer.old" not in found  # APIs in use only
        kyc = found["cg-customer.kyc"]
        assert kyc.status == "provided-by-service" and kyc.consumers == ["cg-loan"]
        assert sorted((o.verb, o.path, o.operation_id) for o in kyc.operations) == [
            ("GET", "/internal/api/v1/cg-customer/customers/{id}/kyc", "getKyc"),
            ("POST", "/internal/api/v1/cg-customer/loans", "recordLoan")]

        Stub.seen.clear()
        client.post("/api/code-graph/connect")
        body = _wait_for_anchors(1)[-1]["body"]
        assert any(c["key"] == "cg-customer.kyc" and len(c["operations"]) == 2 for c in body["contracts"])
    finally:
        with session_scope() as s:
            for key in ("cg-customer.kyc", "cg-customer.changed", "cg-customer.old"):
                row = s.get(Contract, (projects.DEFAULT, key))
                if row is not None:
                    s.delete(row)
