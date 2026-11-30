"""What discovery gets from the graph before any domain exists: the monolith's code clustered into candidate bounded
contexts with the evidence for each, and a domain's entry points (URLs, scheduled jobs) with what each reaches."""

from fastapi.testclient import TestClient

from codebrain import discovery, indexer
from codebrain.api import app
from conftest import FILES, J, commit, git

JOB = {f"{J}/loan/batch/OverdueJob.java": """package com.acme.loan.batch;

import com.acme.loan.service.LoanService;

@Component
public class OverdueJob {
    @Autowired
    private LoanService loanService;

    @Scheduled(cron = "0 0 1 * * ?")
    public void markOverdue() { loanService.create(null); }
}
""", f"{J}/loan/batch/ReminderJob.java": """package com.acme.loan.batch;

public class ReminderJob extends QuartzJobBean {
    protected void executeInternal(JobExecutionContext context) { }
}
"""}


def _indexed(tmp_path):
    repo = tmp_path / "iprompt"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, {**FILES, **JOB}, "baseline")
    indexer.add_repo("p", "monolith", str(repo), "monolith")
    indexer.index("p", "monolith", sha)
    return sha


def test_the_code_map_clusters_the_code_with_its_evidence(tmp_path):
    sha = _indexed(tmp_path)
    m = discovery.code_map("p")
    assert m["available"] and m["graph_sha"] == sha and m["classes"] > 5
    cluster_of = {x["fqn"]: c["id"] for c in m["clusters"] for x in c["central"]}
    loan = next(c for c in m["clusters"] if "LOAN" in c["writes"])
    assert loan["entry_points"] >= 1 and any("/loan" in e for e in loan["entry_samples"])
    assert any(p["package"].startswith("com.acme.loan") for p in loan["packages"])
    assert all(x["citations"] and x["citations"][0]["path"].endswith(".java") for x in loan["central"])
    assert cluster_of.get("com.acme.loan.service.LoanServiceImpl", loan["id"]) == loan["id"]
    assert {t["table"] for t in m["tables"]} >= {"LOAN", "CUSTOMER"}
    assert any(p["package"] == "com.acme.loan.web" for p in m["packages"])
    assert discovery.code_map("p") == m  # the same commit: the same clusters (and the cached answer)


def test_scheduled_and_quartz_jobs_are_entry_points(tmp_path):
    _indexed(tmp_path)
    e = discovery.entry_points("p", packages=["com.acme.loan"])
    names = {x["name"]: x for x in e["entries"]}
    assert "@Scheduled OverdueJob.markOverdue" in names and names["@Scheduled OverdueJob.markOverdue"]["kind"] == "scheduled"
    assert "@Quartz ReminderJob.executeInternal" in names
    assert any(x["kind"] == "url" and x["name"].startswith("POST /loan") for x in e["entries"])
    create = next(x for x in e["entries"] if x["kind"] == "url" and "create" in x["name"])
    assert "LOAN" in create["writes"] and create["citations"]
    assert all(x["handler_class"].startswith("com.acme.loan") for x in e["entries"])
    assert e["total"] == len(e["entries"])


def test_over_http(tmp_path):
    _indexed(tmp_path)
    client = TestClient(app)
    assert client.get("/v1/discovery/code-map", params={"project": "p"}).json()["clusters"]
    answer = client.post("/v1/discovery/entry-points", json={"project": "p", "packages": ["com.acme.customer"]}).json()
    assert answer["available"] and all(x["handler_class"].startswith("com.acme.customer") for x in answer["entries"])
    assert not client.get("/v1/discovery/code-map", params={"project": "none"}).json()["available"]


def test_an_upgraded_parser_reads_a_commit_already_indexed_again(tmp_path, monkeypatch):
    sha = _indexed(tmp_path)
    assert indexer.index("p", "monolith", sha)["reused"]
    monkeypatch.setattr(indexer, "PARSER_VERSION", "next")  # the Code Brain was upgraded to read more
    again = indexer.index("p", "monolith", sha)
    assert not again.get("reused") and again["parsed"] > 0 and again["sha"] == sha
    assert indexer.index("p", "monolith", sha)["reused"]  # parsed by this one now
    assert discovery.entry_points("p", packages=["com.acme.loan"])["entries"]  # the graph still answers


def test_drift_measures_the_code_against_the_registered_domains(tmp_path):
    from codebrain import query
    _indexed(tmp_path)
    assert not discovery.drift("p")["available"]  # nothing registered yet: nothing to measure against
    query.register_anchors("p", [{"key": "loan", "owned_packages": ["com.acme.loan"], "owned_tables": ["LOAN"]}],
                           [{"feature": {"domain": "loan", "key": "create"},
                             "entry_points": ["/loan/create.do", "LoanController.gone"]}])
    d = discovery.drift("p")
    assert d["available"]
    assert [b["value"] for b in d["broken_entry_points"]] == ["LoanController.gone"]
    assert d["broken_entry_points"][0]["key"] == "entry:loan/create:LoanController.gone"
    uncovered = {u["name"] for u in d["uncovered_entry_points"]}
    assert "@Scheduled OverdueJob.markOverdue" in uncovered and "/loan/create.do" not in uncovered
    assert all(u["domain"] == "loan" for u in d["uncovered_entry_points"])
    packages = {p["package"] for p in d["unowned_packages"]}
    assert any(p.startswith("com.acme.customer") for p in packages)  # no domain registered for it
    assert not any(p.startswith("com.acme.loan") for p in packages)
    assert all(t["table"] != "LOAN" for t in d["unowned_tables"])
    keys = [i["key"] for g in ("unowned_packages", "unowned_tables", "broken_entry_points",
                               "uncovered_entry_points", "foreign_writes") for i in d[g]]
    assert len(keys) == len(set(keys))  # stable, unique keys: the Studio keeps the reviewed ones by them

    # a table one domain owns that another domain's code writes
    query.register_anchors("p", [{"key": "loan", "owned_packages": ["com.acme.loan"]},
                                 {"key": "ledger", "owned_tables": ["LOAN"]}], [])
    foreign = discovery.drift("p")["foreign_writes"]
    assert {(f["table"], f["owner"], f["written_by"]) for f in foreign} == {("LOAN", "ledger", "loan")}
