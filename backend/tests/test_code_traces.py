"""A feature's trace links (app/code_traces.py): its specification's ids followed from the legacy code that does them
(as-is.md) to the module, service and tests that cover them (each step's Functional coverage), the names resolved by
the code graph, and the gaps."""

import pytest

from app import code_traces, projects, settings_store, workspace
from test_codebrain_http import CITE, Stub, stub  # noqa: F401 - the stub server fixture

F = ".migration/loan/approve"
SPEC = """# Functional specification

## 5. Functional requirements
| ID | Requirement |
|---|---|
| FR-001 | A clerk approves a loan application |

## 6. Business rules
| ID | Rule |
|---|---|
| BR-001 | A loan over 50,000 needs a second approver |
| BR-002 | The applicant must be an existing customer |

## 9. Messages and outcomes
| ID | Message |
|---|---|
| MSG-01 | Loan approved |
"""
AS_IS = """# AS-IS

## Rule enforcement
| BR id | Enforced in (UI / server) | Code location | Condition as implemented | What the code does |
|---|---|---|---|---|
| BR-001 | server | `LoanServiceImpl.approve` (`LoanServiceImpl.java:120`) | `amount > MAX_LOAN` with `MAX_LOAN` | rejects |
| BR-002 | UI | `approve.jsp` | `Customer.lookup` in the page | blocks |

## Messages
| MSG id | Kind | Trigger | Produced by | View or message key |
|---|---|---|---|---|
| MSG-01 | confirmation | approved | `LoanController.approve` | `loan.approved` |
"""
MODULE = """## Functional coverage
| ID | Covered by | Status |
|---|---|---|
| BR-001 | `LoanApprovalService.approve` | covered |
| MSG-01 | `LoanApi.approve` | covered |
"""
TESTS = """## Functional coverage
| ID | Covered by | Status |
|---|---|---|
| FR-001 | `ApproveLoanIT.approvesALoan` | covered |
| BR-001 | `ApproveLoanIT.needsSecondApproverOver50k` | covered |
| BR-002 | | not covered: enforced in the UI |
"""
SCENARIOS = """## Scenarios
### TS-001 Approve
- Covers: FR-001, BR-001
- Expected result: approved
"""


@pytest.fixture
def documents(monkeypatch):
    docs = {f"{F}/functional-spec.md": SPEC, f"{F}/as-is.md": AS_IS, f"{F}/modular-monolith.md": MODULE,
            f"{F}/test-report.md": TESTS, f"{F}/test-scenarios.md": SCENARIOS}
    monkeypatch.setattr(code_traces, "latest_run", lambda p, d, k: "run-1")
    monkeypatch.setattr(workspace, "effective_documents", lambda run_id: docs)
    return docs


def _node(name, lifecycle, repo="monolith"):
    return {"kind": "method", "name": name, "ref": f"{repo}:1", "lifecycle": lifecycle, "repo": repo,
            "citations": [CITE]}


RESOLVED = {
    "LoanServiceImpl.approve": [_node("LoanServiceImpl.approve", "legacy")],
    "LoanServiceImpl.java": [_node("LoanServiceImpl", "legacy")],
    "LoanController.approve": [_node("LoanController.approve", "legacy")],
    "LoanApprovalService.approve": [_node("LoanApprovalService.approve", "module")],
    "LoanApi.approve": [],
    "ApproveLoanIT.approvesALoan": [_node("ApproveLoanIT.approvesALoan", "service", "loan-svc")],
    "ApproveLoanIT.needsSecondApproverOver50k": [_node("x", "service", "loan-svc")],
    "approve.jsp": [_node("approve.jsp", "legacy")]}


def _trace(stub_url):
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "http", "codebrain_url": stub_url})
    try:
        Stub.answers[("POST", "/v1/resolve")] = (200, {"provider": "local", "available": True, "graph_sha": "abc",
                                                       "found": RESOLVED})
        return code_traces.build(projects.DEFAULT, "loan", "approve")
    finally:
        settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "none", "codebrain_url": ""})


def test_before_its_merge_the_runs_own_code_is_pending_not_a_gap(client, stub, documents):  # noqa: F811
    trace = _trace(stub)  # the run's merge requests aren't merged
    msg = next(i for i in trace["items"] if i["id"] == "MSG-01")
    assert msg["module"] == [{"name": "LoanApi.approve", "nodes": [], "resolved": False, "pending": True}]
    assert msg["gaps"] == ["no test covers it yet"]  # missing coverage stays a gap
    assert trace["pending"] == 1 and trace["merged"] == {"monolith": False, "service": False}


def test_the_trace_follows_each_id_from_legacy_code_to_tests(client, stub, documents, monkeypatch):  # noqa: F811
    monkeypatch.setattr(code_traces, "merged_sides", lambda run_id: {"monolith": True, "service": True})
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "http", "codebrain_url": stub})
    try:
        Stub.answers[("POST", "/v1/resolve")] = (200, {"provider": "local", "available": True, "graph_sha": "abc",
                                                       "found": {
            "LoanServiceImpl.approve": [_node("LoanServiceImpl.approve", "legacy")],
            "LoanServiceImpl.java": [_node("LoanServiceImpl", "legacy")],
            "LoanController.approve": [_node("LoanController.approve", "legacy")],
            "LoanApprovalService.approve": [_node("LoanApprovalService.approve", "module")],
            "LoanApi.approve": [],
            "ApproveLoanIT.approvesALoan": [_node("ApproveLoanIT.approvesALoan", "service", "loan-svc")],
            "ApproveLoanIT.needsSecondApproverOver50k": [_node("x", "service", "loan-svc")],
            "approve.jsp": [_node("approve.jsp", "legacy")]}})
        trace = code_traces.build(projects.DEFAULT, "loan", "approve")
    finally:
        settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "none", "codebrain_url": ""})
    asked = Stub.seen[-1]["body"]["names"]
    assert "LoanServiceImpl.java" in asked and "LoanServiceImpl.java:120" not in asked
    # conditions and message keys aren't code to look for
    assert not {"MAX_LOAN", "Customer.lookup", "loan.approved"} & set(asked)
    items = {i["id"]: i for i in trace["items"]}
    assert list(items) == ["FR-001", "BR-001", "BR-002", "MSG-01"]
    br1 = items["BR-001"]
    assert br1["text"] == "A loan over 50,000 needs a second approver" and br1["enforced_in"] == "server"
    assert [e["name"] for e in br1["legacy"]] == ["LoanServiceImpl.approve", "LoanServiceImpl.java"]
    assert br1["module"][0]["nodes"][0]["lifecycle"] == "module" and br1["tests"][0]["resolved"]
    assert br1["scenarios"] == ["TS-001"]
    assert br1["gaps"] == []
    assert items["MSG-01"]["gaps"] == ["no test covers it yet", "`LoanApi.approve` isn't in the code graph"]
    assert items["BR-002"]["enforced_in"] == "ui" and "nothing in the module covers it yet" in items["BR-002"]["gaps"]
    assert trace["ran"] == ["module", "tests"] and trace["graph_sha"] == "abc"


def test_without_a_graph_the_trace_shows_the_names(client, documents):
    trace = code_traces.build(projects.DEFAULT, "loan", "approve")
    br1 = next(i for i in trace["items"] if i["id"] == "BR-001")
    assert br1["legacy"][0] == {"name": "LoanServiceImpl.approve", "nodes": None, "resolved": False, "pending": False}
    assert "No code graph" in trace["message"] and not any("isn't in the code graph" in g for g in br1["gaps"])


def test_no_run_no_trace(client, monkeypatch):
    monkeypatch.setattr(code_traces, "latest_run", lambda p, d, k: None)
    assert code_traces.build(projects.DEFAULT, "loan", "approve")["available"] is False


def test_which_side_is_merged_comes_from_the_runs_pull_requests(client):
    import time
    from app.db.models import Run
    from app.db.session import session_scope
    mono, svc = "https://gitlab.bank.local/bank/iprompt.git", "https://dev.azure.com/bank/Loans/_git/loan-service"
    with session_scope() as s:
        run = Run(project=projects.DEFAULT, domain="loan", operation=f"op-{time.time_ns()}", repository=mono,
                  delivery={"repos": {"monolith": {"repository": mono, "pull_request": {"state": "open"}},
                                      "svc": {"repository": svc, "pull_request": {"state": "merged"}}}})
        s.add(run)
        s.flush()
        run_id = run.id
    assert code_traces.merged_sides(run_id) == {"monolith": False, "service": True}
