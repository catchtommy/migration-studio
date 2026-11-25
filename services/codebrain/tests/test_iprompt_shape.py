"""The graph on code shaped like the bank's monolith (tests/iprompt_sample.py): Spring XML wiring, XML-mapped
controllers, iBatis DAOs and fragments, Struts forwards, SQL in Java strings, JSP pages."""

import pytest

from codebrain import indexer, query
from conftest import commit, git
from iprompt_sample import FILES
from test_graph import _edges

P = "bank"


@pytest.fixture
def sample(tmp_path):
    repo = tmp_path / "iprompt"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, FILES, "baseline")
    indexer.add_repo(P, "iprompt", str(repo), "monolith")
    return indexer.index(P, "iprompt", sha)


def _feature(entry_points: list[str], key: str = "f") -> dict:
    query.register_anchors(P, [], [{"feature": {"domain": "d", "key": key}, "entry_points": entry_points}])
    return query.feature_context(P, "d", key)


def test_the_sample_indexes_every_kind_of_file(sample):
    assert sample["files"] == len(FILES) and sample["unresolved_calls"] < 10


def test_xml_mapped_controller_to_ibatis_sql_through_spring_wiring(sample):
    edges = _edges()
    assert ("/customer/search.do", "CustomerSearchController.handleRequestInternal", "routes_to", "high") in edges
    assert ("/customer/view.do", "CustomerViewController.handleRequestInternal", "routes_to", "high") in edges
    # two implementations of CustomerService: the XML wiring says which one the controller gets
    assert ("CustomerSearchController.handleRequestInternal", "CustomerServiceImpl.search", "calls", "high") in edges
    assert not any(b == "LegacyCustomerServiceImpl.search" for a, b, k, c in edges)
    assert ("CustomerSearchController", "CustomerServiceImpl", "injects", "high") in edges
    assert ("SqlMapCustomerDao.findByName", "Customer.xml#findByName", "executes", "high") in edges
    assert ("CustomerSearchController.handleRequestInternal", "search.jsp", "renders", "high") in edges
    assert ("CustomerViewController.handleRequestInternal", "view.jsp", "renders", "high") in edges  # a constant

    pack = _feature(["/customer/search.do"])
    names = [f["name"] for f in pack["facts"]]
    for name in ("/customer/search.do", "CustomerSearchController.handleRequestInternal", "CustomerServiceImpl.search",
                 "SqlMapCustomerDao.findByName", "Customer.xml#findByName", "CUSTOMER", "ADDRESS", "search.jsp"):
        assert name in names, name
    assert "LegacyCustomerServiceImpl.search" not in names
    sql = next(f for f in pack["facts"] if f["name"] == "Customer.xml#findByName")
    assert sql["summary"] == "select; reads ADDRESS, CUSTOMER"  # tables from the <include>d fragment


def test_struts_action_jdbc_sql_in_strings_and_forwards(sample):
    pack = _feature(["/account/open.do"])
    facts = {f["name"]: f for f in pack["facts"]}
    assert "AccountOpenAction.execute" in facts and "AccountServiceImpl.open" in facts
    inline = [f for f in pack["facts"] if f["kind"] == "sql"]
    assert sorted(f["summary"] for f in inline) == ["insert; writes ACCOUNT", "insert; writes ACCOUNT_AUDIT",
                                                    "select; reads ACCOUNT_BALANCE"]  # the last from constants
    assert all(f["citations"][0]["path"].endswith("AccountServiceImpl.java") for f in inline)
    assert {"open.jsp", "opened.jsp"} <= set(facts)  # the input page and the success forward


def test_a_feature_that_starts_at_a_page(sample):
    edges = _edges()
    assert ("search.jsp", "/customer/search.do", "links_to", "high") in edges
    assert ("search.jsp", "/customer/view.do", "links_to", "high") in edges
    assert ("search.jsp", "header.jspf", "includes", "high") in edges
    assert ("view.jsp", "/account/open.do", "links_to", "high") in edges  # a .do in a script
    assert ("open.jsp", "/account/open.do", "links_to", "high") in edges  # <html:form action="/account/open">
    assert not any(b.endswith(".gif") for a, b, k, c in edges)
    pack = _feature(["WEB-INF/jsp/customer/search.jsp"])
    names = {f["name"] for f in pack["facts"]}
    assert {"search.jsp", "/customer/search.do", "/customer/view.do", "header.jspf", "CustomerServiceImpl.search",
            "CustomerServiceImpl.find", "Customer.xml#findById"} <= names
    assert "/home.do" not in names  # links of an included page aren't the feature's


def test_impact_shows_the_pages_that_call_a_feature(sample):
    query.register_anchors(P, [], [{"feature": {"domain": "d", "key": "open"}, "entry_points": ["/account/open.do"]}])
    callers = {c["name"]: c["summary"] for c in query.impact(P, feature={"domain": "d", "key": "open"})["callers"]
               if c["kind"] == "caller"}
    assert callers["view.jsp"] == "links to /account/open.do"
