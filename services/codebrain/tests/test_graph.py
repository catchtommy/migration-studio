"""Indexing the sample monolith and asking it what the Studio asks."""

from collections import Counter

from sqlalchemy import select

from codebrain import indexer, query
from codebrain.db import Edge, Node, session
from conftest import J, commit

P = "default"
CREATE = {"domain": "loan", "key": "create-loan"}


def _index(monolith):
    repo, sha = monolith
    indexer.add_repo(P, "monolith", str(repo), "monolith")
    return indexer.index(P, "monolith", sha)


def _anchor(entry_points, key="create-loan"):
    return query.register_anchors(P, [{"key": "loan", "owned_packages": ["com.acme.loan"],
                                       "owned_tables": ["LOAN", "NOPE"]}],
                                  [{"feature": {"domain": "loan", "key": key}, "entry_points": entry_points}])


def _edges():
    with session() as s:
        names = {n.id: n.name for n in s.execute(select(Node)).scalars()}
        return {(names[e.src], names[e.dst], e.kind, e.confidence) for e in s.execute(select(Edge)).scalars()}


def test_the_baseline_index(monolith):
    stats = _index(monolith)
    assert stats["files"] == 15 and stats["parsed"] == 15  # README.md isn't indexed
    with session() as s:
        kinds = Counter(n.kind for n in s.execute(select(Node)).scalars())
    assert kinds["endpoint"] == 4  # /loan/create.do, /loan/list, /loan/all, /loan/view.do
    assert kinds["sql"] == 4 and kinds["module"] == 1
    edges = _edges()
    expected = {
        ("POST /loan/create.do" if False else "/loan/create.do", "LoanController.create", "routes_to", "high"),
        ("LoanController.create", "LoanService.create", "calls", "high"),
        ("LoanController.create", "LoanServiceImpl.create", "calls", "high"),  # the interface's only implementation
        ("LoanServiceImpl.create", "LoanServiceImpl.validate", "calls", "high"),
        ("LoanServiceImpl.create", "Util.stamp", "calls", "high"),  # a static call
        ("LoanServiceImpl.create", "CustomerDao.get", "calls", "high"),
        ("LoanServiceImpl.create", "LoanMapper.xml#insertLoan", "executes", "high"),  # MyBatis mapper interface
        ("CustomerDao.get", "Customer.xml#getCustomer", "executes", "high"),  # iBatis statement by name
        ("LoanMapper.xml#insertLoan", "LOAN", "writes", "high"),
        ("LoanMapper.xml#selectLoan", "LOAN", "reads", "high"),
        ("LoanMapper.xml#selectLoan", "BRANCH", "reads", "high"),
        ("Customer.xml#getCustomer", "CUSTOMER", "reads", "high"),
        ("/loan/view.do", "ViewLoanAction.execute", "routes_to", "high"),  # Struts
        ("ViewLoanAction.execute", "LoanServiceImpl.find", "calls", "high"),
        ("LoanServiceImpl", "LoanService", "implements", "high"),
        ("LoanServiceImpl", "LoanMapper", "injects", "high"),
        ("iprompt", "org.mybatis:mybatis", "depends_on", "high"),
    }
    missing = expected - edges
    assert not missing, missing


def test_a_features_code_from_its_entry_point_to_the_tables(monolith):
    _index(monolith)
    report = _anchor(["/loan/create.do"])
    assert report["registered"] == 4
    assert {(u["value"], u["reason"]) for u in report["unresolved"]} == {("NOPE", "no SQL uses this table")}
    pack = query.feature_context(P, "loan", "create-loan")
    assert pack["available"] and pack["graph_sha"] == monolith[1] and pack["message"] == ""
    names = [f["name"] for f in pack["facts"]]
    assert names[0] == "POST /loan/create.do"
    for name in ("LoanController.create", "LoanServiceImpl.create", "Util.stamp", "LoanMapper.xml#insertLoan",
                 "Customer.xml#getCustomer", "LOAN", "CUSTOMER"):
        assert name in names
    assert "LoanServiceImpl.find" not in names and "BRANCH" not in names  # not on this feature's path
    facts = {f["name"]: f for f in pack["facts"]}
    insert = facts["LoanMapper.xml#insertLoan"]
    assert insert["kind"] == "sql" and insert["summary"] == "insert; writes LOAN"
    assert insert["citations"][0]["path"] == "src/main/resources/mappers/LoanMapper.xml"
    assert insert["citations"][0]["start_line"] == 4
    create = facts["LoanServiceImpl.create"]["citations"][0]
    assert (create["repo"], create["sha"], create["path"]) == ("monolith", monolith[1],
                                                               f"{J}/loan/service/LoanServiceImpl.java")
    assert create["start_line"] == 15 and create["end_line"] == 21
    assert facts["LOAN"]["citations"] == [] and facts["LOAN"]["lifecycle"] == "legacy"


def test_every_way_the_studio_names_an_entry_point(monolith):
    _index(monolith)
    for value, first in (("LoanController.create", "LoanController.create"),
                         ("com.acme.loan.web.LoanController.create", "LoanController.create"),
                         ("LoanMapper.xml#insertLoan", "LoanMapper.xml#insertLoan"),
                         ("/loan/view.do", "/loan/view.do"), ("/loan/view", "/loan/view.do"),
                         ("POST /loan/create.do", "POST /loan/create.do"),
                         ("com.acme.loan.service.LoanServiceImpl", "LoanServiceImpl"),
                         (f"{J}/loan/dao/LoanMapper.java", "LoanMapper")):
        _anchor([value])
        pack = query.feature_context(P, "loan", "create-loan")
        assert pack["available"], value
        assert pack["facts"][0]["name"] == first, value
    _anchor(["NoSuchController.go"])
    pack = query.feature_context(P, "loan", "create-loan")
    assert not pack["available"] and "NoSuchController.go" in pack["message"]


def test_impact_callers_hotspots_and_shared_tables(monolith):
    _index(monolith)
    _anchor(["/loan/create.do"])
    result = query.impact(P, feature=CREATE)
    callers = {(c["name"], c["summary"]) for c in result["callers"] if c["kind"] == "caller"}
    assert ("BatchJob.run", "calls LoanService.create, LoanServiceImpl.create, Util.stamp") in callers
    assert ("ReportService.report", "calls Util.stamp") in callers
    # tables the rest of the code uses too: CUSTOMER (listCustomers), LOAN (selectLoan, behind LoanService.find)
    assert {c["name"] for c in result["callers"] if c["kind"] == "table"} == {"CUSTOMER", "LOAN"}
    assert [h["reason"] for h in result["hotspots"]] == ["Util.stamp: 3 callers outside the feature"]
    assert ("BatchJob.run", "calls LoanService.create, LoanServiceImpl.create, Util.stamp") in callers
    reasons = {(f["path"].rsplit("/", 1)[-1], f["reason"]) for f in result["files"]}
    assert ("LoanServiceImpl.java", "in the feature's code") in reasons
    assert ("BatchJob.java", "calls the feature's code") in reasons
    assert 0 < result["readiness"] < 1


def test_impact_of_files(monolith):
    _index(monolith)
    result = query.impact(P, files=[{"repo": "monolith", "path": f"{J}/common/Util.java"}])
    assert {c["name"] for c in result["callers"] if c["kind"] == "caller"} >= {"BatchJob.run", "AdminController.touch"}


def test_a_sync_parses_only_what_the_merge_changed(monolith):
    first = _index(monolith)
    repo, _ = monolith
    sha = commit(repo, {f"{J}/admin/AdminController.java": """package com.acme.admin;

import com.acme.loan.service.LoanService;

public class AdminController {
    private LoanService loanService;

    public void touch() {
        loanService.create(null);
    }
}
"""}, "admin creates loans")
    second = query.sync(P, "monolith", sha, wait=True)
    assert second["accepted"]
    status = query.status(P)["repos"][0]
    assert status == {"repo_id": "monolith", "role": "monolith", "synced_sha": sha, "status": "synced"}
    _anchor(["/loan/create.do"])
    now = {c["name"]: c["summary"] for c in query.impact(P, feature=CREATE)["callers"]}
    assert now["AdminController.touch"] == "calls LoanService.create, LoanServiceImpl.create"
    before = {c["name"]: c["summary"] for c in query.impact(P, feature=CREATE, sha=monolith[1])["callers"]}
    assert before["AdminController.touch"] == "calls Util.stamp"  # the earlier commit's graph is kept
    with session() as s:
        from codebrain.db import Snapshot
        stats = [x.stats for x in s.execute(select(Snapshot).order_by(Snapshot.id)).scalars()]
    assert stats[0]["parsed"] == first["parsed"] and stats[1]["parsed"] == 1


def test_a_commit_not_indexed_answers_from_the_latest(monolith):
    _index(monolith)
    _anchor(["/loan/create.do"])
    pack = query.feature_context(P, "loan", "create-loan", sha="f" * 40)
    assert pack["available"] and "isn't indexed at ffffffffff" in pack["message"]


def test_nothing_indexed(monolith):
    pack = query.feature_context(P, "loan", "create-loan")
    assert not pack["available"] and pack["message"] == "The monolith isn't indexed yet"
    assert not query.status(P)["available"]
    assert query.sync(P, "nope", "abc")["accepted"] is False


def test_task_pack_and_reuse_from_a_migrated_service(monolith, tmp_path):
    _index(monolith)
    _anchor(["/loan/create.do"])
    service = tmp_path / "loan-service"
    service.mkdir()
    from conftest import git
    git(service, "init", "-q")
    sha = commit(service, {"src/main/java/com/acme/loan/api/LoanApi.java": """package com.acme.loan.api;

@RestController
@RequestMapping("/api/loans")
public class LoanApi {
    @PostMapping
    public Object create(Object body) { return null; }
    @GetMapping("/{id}")
    public Object get(String id) { return null; }
}
"""}, "service")
    indexer.add_repo(P, "loan-service", str(service), "service")
    indexer.index(P, "loan-service", sha)
    reuse = query.reuse_check(P, "create loan", "loan")
    assert {a["name"] for a in reuse["apis"]} == {"POST /api/loans", "GET /api/loans/{id}"}
    assert all(a["lifecycle"] == "service" and a["citations"] for a in reuse["apis"])
    other = query.reuse_check(P, "list customers", "customer")
    assert other["apis"] == []
    pack = query.task_pack(P, "run-1", "modular_monolith", CREATE)
    assert pack["available"] and pack["run_id"] == "run-1" and pack["stage"] == "modular_monolith"
    assert "LoanServiceImpl.create" in {f["name"] for f in pack["facts"]}
    assert "BatchJob.run" in {f["name"] for f in pack["facts"]}
    assert len(pack["target_apis"]) == 2
