"""Whose code is this: the domain that owns legacy code, the most specific first (a method of a class split between
domains, the class, then the longest package; a table's owner), as every fact, the drift and the domain map tell it;
the code of a code map's clusters, as names that outlast the commit; and the owner of code a document cites."""

from codebrain import discovery, query
from test_tangled import N, _indexed


def _register(domains, features=()):
    query.register_anchors("t", domains, list(features))


def test_a_split_classs_methods_belong_to_different_domains(tmp_path):
    sha = _indexed(tmp_path)
    m = discovery.code_map("t")
    loan = next(c["id"] for c in m["clusters"] if "LOAN" in c["writes"])
    cust = next(c["id"] for c in m["clusters"] if "CUSTOMER" in c["writes"])
    members = discovery.cluster_members("t", [loan, cust], sha)["members"]
    assert "com.acme.all.CommonService#loan3" in members[loan]["methods"]
    assert "com.acme.all.CommonService#cust3" in members[cust]["methods"]
    assert "com.acme.all.CommonService" not in members[loan]["classes"] + members[cust]["classes"]  # split, not owned
    assert "com.acme.all.LoanDao" in members[loan]["classes"]
    assert not discovery.cluster_members("t", [loan], "f" * 40)["available"]  # another commit: ids mean nothing

    _register([{"key": "loan", "owned_classes": members[loan]["classes"], "owned_methods": members[loan]["methods"],
                "owned_tables": ["LOAN"]},
               {"key": "customer", "owned_classes": members[cust]["classes"],
                "owned_methods": members[cust]["methods"], "owned_tables": ["CUSTOMER"]},
               {"key": "everything", "owned_packages": ["com.acme.all"]}],
              [{"feature": {"domain": "loan", "key": "add"}, "entry_points": ["POST /loan/1"]}])
    facts = {f["name"]: f for f in query.feature_context("t", "loan", "add")["facts"]}
    assert facts["CommonService.loan1"]["domain"] == "loan"  # the method, before the package's owner
    assert facts["LOAN"]["domain"] == "loan"  # a table: its owner
    assert facts["LoanDao.insertLoan"]["domain"] == "loan"  # the class
    owners = discovery.owners("t", ["src/main/java/com/acme/all/CommonService.java:9",
                                    "src/main/java/com/acme/all/Facade.java", "nowhere.java:1"])["owners"]
    assert owners["src/main/java/com/acme/all/CommonService.java:9"]["domain"] in ("loan", "customer")
    assert owners["src/main/java/com/acme/all/Facade.java"]["domain"] == "everything"  # by its package
    assert owners["nowhere.java:1"] == {"domain": None, "code": None, "found": False}


def test_drift_counts_code_owned_method_by_method_as_owned(tmp_path):
    sha = _indexed(tmp_path)
    m = discovery.code_map("t")
    loan = next(c["id"] for c in m["clusters"] if "LOAN" in c["writes"])
    cust = next(c["id"] for c in m["clusters"] if "CUSTOMER" in c["writes"])
    members = discovery.cluster_members("t", [loan, cust], sha)["members"]
    _register([{"key": "loan", "owned_classes": members[loan]["classes"], "owned_methods": members[loan]["methods"],
                "owned_tables": ["LOAN"]},
               {"key": "customer", "owned_classes": members[cust]["classes"],
                "owned_methods": members[cust]["methods"], "owned_tables": ["CUSTOMER"]}])
    d = discovery.drift("t")
    assert d["available"] and d["foreign_writes"] == []  # each method writes its own domain's table
    unowned = {p["package"]: p["classes"] for p in d["unowned_packages"]}
    assert unowned.get("com.acme.all", 0) <= 1  # CommonService is owned method by method; Facade (a hub) isn't
    assert {u["domain"] for u in d["uncovered_entry_points"]} == {"loan", "customer"}
    assert len(d["uncovered_entry_points"]) == 2 * N  # no features registered: every entry point is uncovered
