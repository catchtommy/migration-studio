"""The Code Graph view's answers (codebrain/view.py): search, walking the graph, a feature's flow, paths, what changed
between commits, the domain map, a node's source, and resolving the names documents use."""

from fastapi.testclient import TestClient

from codebrain import indexer, query, view
from codebrain.api import app
from conftest import FILES, J, commit, git
from test_lifecycle import MODULE, SERVICE, M, _repos


def _ref(name: str, kinds=None) -> str:
    return next(n["ref"] for n in view.search("p", name, kinds)["nodes"] if n["name"] == name)


def test_search_finds_classes_methods_endpoints_and_tables(tmp_path):
    _repos(tmp_path)
    found = view.search("p", "loancontroller")["nodes"]
    assert found[0]["name"] == "LoanController" and {n["repo"] for n in found} == {"monolith", "loan-svc"}
    service = next(n for n in found if n["repo"] == "loan-svc")
    assert service["lifecycle"] == "service" and service["domain"] == "loan"
    assert [n["kind"] for n in view.search("p", "LOAN", ["table"])["nodes"]] == ["table"]
    api = next(n for n in view.search("p", "LoanApi")["nodes"] if n["name"] == "LoanApi")
    assert api["lifecycle"] == "module" and api["domain"] == "loan"
    assert view.search("p", "x")["available"] is False


def test_walking_the_graph_forward_and_back(tmp_path):
    _repos(tmp_path)
    create = _ref("LoanServiceImpl.create")
    out = view.neighbors("p", create, "out")
    names = {n["name"] for n in out["nodes"]}
    assert "LoanMapper.insertLoan" in names or any("insertLoan" in n for n in names)
    assert all(e["src"] == create for e in out["edges"])
    back = view.neighbors("p", create, "in", hops=2)
    assert any(n["name"].startswith("POST /loan/create.do") or n["name"] == "LoanController.create"
               for n in back["nodes"])
    assert view.neighbors("p", "monolith:999999", "out")["available"] is False


def test_a_features_flow_and_the_path_from_its_url_to_a_table(tmp_path):
    _repos(tmp_path)
    flow = view.subgraph("p", "loan", "create")
    entries = [n for n in flow["nodes"] if n.get("entry")]
    assert entries and flow["edges"] and any(n["kind"] == "table" for n in flow["nodes"])
    url = next(n["ref"] for n in flow["nodes"] if n["name"] == "POST /loan/create.do")
    table = next(n["ref"] for n in flow["nodes"] if n["kind"] == "table" and n["name"] == "LOAN")
    route = view.path("p", url, table)
    assert route["available"] and route["nodes"][0]["ref"] == url and route["nodes"][-1]["ref"] == table
    assert len(route["edges"]) == len(route["nodes"]) - 1
    assert [e["kind"] for e in route["edges"]][0] == "routes_to"
    service = _ref("LoanController.create", None)  # the monolith's; the service's is in another repository
    other = next(n["ref"] for n in view.search("p", "LoanController.create")["nodes"] if n["repo"] == "loan-svc")
    assert "different repositories" in view.path("p", service, other)["message"]


def test_what_changed_between_two_commits(tmp_path):
    _repos(tmp_path)
    mono = tmp_path / "iprompt"
    before = git(mono, "rev-parse", "HEAD")
    after = commit(mono, {f"{M}/web/LoanApi.java": MODULE[f"{M}/web/LoanApi.java"].replace("history", "events"),
                          f"{M}/Rates.java": "package com.acme.loanmod;\n\npublic class Rates { }\n"}, "more")
    git(mono, "rm", "-q", f"{J}/loan/LoanForm.java")
    git(mono, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "drop the form")
    after = git(mono, "rev-parse", "HEAD")
    indexer.index("p", "monolith", after)
    changes = view.diff("p", "monolith", before[:10], after)
    assert [f["path"] for f in changes["added"]] == [f"{M}/Rates.java"]
    assert changes["added"][0]["types"] == ["com.acme.loanmod.Rates"] and changes["added"][0]["lifecycle"] == "module"
    assert [f["path"] for f in changes["removed"]] == [f"{J}/loan/LoanForm.java"]
    assert [f["path"] for f in changes["changed"]] == [f"{M}/web/LoanApi.java"]
    assert "isn't indexed" in view.diff("p", "monolith", before, "f" * 40)["message"]


def test_the_domain_map_shows_where_each_domain_stands_and_what_crosses(tmp_path):
    _repos(tmp_path)
    query.register_anchors("p", [{"key": "loan", "owned_packages": ["com.acme.loan"],
                                  "module_packages": ["com.acme.loanmod"]},
                                 {"key": "customer", "owned_packages": ["com.acme.customer"]}], [])
    m = view.domain_map("p")
    loan = next(d for d in m["domains"] if d["key"] == "loan")
    assert loan["classes"]["module"] >= 2 and loan["classes"]["legacy"] >= 3 and loan["classes"]["service"] == 3
    assert {"from": "loan", "to": "customer"} == {k: m["links"][0][k] for k in ("from", "to")}


def test_a_nodes_source_and_resolving_names_from_documents(tmp_path):
    _repos(tmp_path)
    src = view.source("p", _ref("LoanApi"))
    assert src["path"] == f"{M}/web/LoanApi.java" and src["lines"][0].startswith("@RestController")
    found = view.resolve("p", ["`LoanApi.create`", "LoanController.get", "/loan/create.do", "Nope.never"])["found"]
    assert [n["lifecycle"] for n in found["LoanApi.create"]] == ["module"]
    assert {n["repo"] for n in found["LoanController.get"]} == {"loan-svc"}
    assert found["/loan/create.do"] and found["Nope.never"] == []


def test_the_view_over_http(tmp_path):
    _repos(tmp_path)
    c = TestClient(app)
    assert c.get("/v1/search", params={"project": "p", "q": "LoanApi", "kinds": "class"}).json()["nodes"][0][
        "name"] == "LoanApi"
    ref = c.get("/v1/search", params={"project": "p", "q": "LoanApi"}).json()["nodes"][0]["ref"]
    assert c.get("/v1/neighbors", params={"project": "p", "ref": ref, "direction": "sideways"}).status_code == 422
    assert c.get("/v1/features/loan/create/subgraph", params={"project": "p"}).json()["nodes"]
    assert c.get("/v1/domain-map", params={"project": "p"}).json()["available"]
    assert c.post("/v1/resolve", json={"project": "p", "names": ["LoanApi"]}).json()["found"]["LoanApi"]
