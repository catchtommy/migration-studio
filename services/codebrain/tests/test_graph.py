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
    for value, first in (("LoanController.create", "POST /loan/create.do"),  # with the URL routed to it
                         ("com.acme.loan.web.LoanController.create", "POST /loan/create.do"),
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
    assert "Util.stamp: 3 callers outside the feature" in [h["reason"] for h in result["hotspots"]]
    # Util.java is shared code: a hotspot, not one of the feature's files to reserve
    shared = {h["path"].rsplit("/", 1)[-1]: h["reason"] for h in result["hotspots"] if h["reason"].startswith("shared")}
    assert shared == {"Util.java": "shared: used by 3 classes outside the feature (not one of its files to reserve)"}
    assert "Util.java" not in {f["path"].rsplit("/", 1)[-1] for f in result["files"]}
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
    assert status == {"repo_id": "monolith", "role": "monolith", "domain": None, "synced_sha": sha, "status": "synced",
                      "message": ""}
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


def test_overloads_constructors_and_parser_upgrades(tmp_path, monkeypatch):
    from conftest import git
    repo = tmp_path / "app"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, {"src/com/x/Result.java": """package com.x;

public class Result {
    public static Result failed(String message) { return null; }
    public static Result failed(Code code) { return null; }
}
""", "src/com/x/Code.java": "package com.x;\n\npublic class Code { }\n",
        "src/com/x/Dto.java": "package com.x;\n\npublic class Dto { }\n",
        "src/com/x/Api.java": """package com.x;

public class Api {
    private Code code;

    public Result a() { return Result.failed("no"); }
    public Result b() { return Result.failed(code); }
    public Result c() { new Dto(); return Result.failed(new Code()); }
}
"""}, "overloads")
    indexer.add_repo(P, "app", str(repo), "monolith")
    indexer.index(P, "app", sha)
    edges = _edges()
    with session() as s:
        lines = {n.id: n.start_line for n in s.execute(select(Node).where(Node.name == "Result.failed")).scalars()}
    assert sorted(lines.values()) == [4, 5]
    calls = {(a, b, c) for a, b, k, c in edges if k == "calls" and b == "Result.failed"}
    assert calls == {("Api.a", "Result.failed", "high"), ("Api.b", "Result.failed", "high"),
                     ("Api.c", "Result.failed", "high")}  # one overload each, not both
    with session() as s:
        dst = {names: e.dst for names, e in (((s.get(Node, e.src).name, s.get(Node, e.dst).name), e)
                                              for e in s.execute(select(Edge)).scalars())}
    assert lines[dst[("Api.a", "Result.failed")]] == 4 and lines[dst[("Api.b", "Result.failed")]] == 5
    assert lines[dst[("Api.c", "Result.failed")]] == 5
    assert ("Api.c", "Dto", "instantiates", "high") in edges

    # a newer parser parses every file again on the next index
    from codebrain import parsing
    monkeypatch.setattr(parsing, "PARSER_VERSION", "test-next")
    monkeypatch.setattr(indexer, "PARSER_VERSION", "test-next")
    sha2 = commit(repo, {"README.md": "x\n"}, "docs only")
    assert indexer.index(P, "app", sha2)["parsed"] == 4
    assert indexer.index(P, "app", sha2)["reused"] is True


def test_chained_calls_follow_return_types(tmp_path):
    from conftest import git
    repo = tmp_path / "app"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, {"src/com/x/Example.java": """package com.x;

public class Example {
    public Criteria createCriteria() { return new Criteria(); }

    public static class Criteria {
        public Criteria andIdIn(java.util.List<Long> ids) { return this; }
    }
}
""", "src/com/x/Order.java": """package com.x;

public class Order {
    public Example example() { return null; }
}
""", "src/com/x/Service.java": """package com.x;

public class Service {
    public void run(Order order) {
        Example example = new Example();
        example.createCriteria().andIdIn(null);
        order.example().createCriteria();
        ((Order) null).example();
        new Example().createCriteria();
    }
}
"""}, "chains")
    indexer.add_repo(P, "app", str(repo), "monolith")
    indexer.index(P, "app", sha)
    calls = {(a, b) for a, b, k, c in _edges() if k == "calls" and c == "high"}
    assert {("Service.run", "Example.createCriteria"), ("Service.run", "Criteria.andIdIn"),
            ("Service.run", "Order.example")} <= calls


def test_reflection_links_and_incidental_code_left_out_of_facts(tmp_path):
    from conftest import git
    repo = tmp_path / "app"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, {"src/com/x/PriceDao.java": """package com.x;

public interface PriceDao {
    int insertList(java.util.List list);
}
""", "src/main/resources/PriceDao.xml": """<mapper namespace="com.x.PriceDao">
  <insert id="insertList">INSERT INTO PRICE (ID) VALUES (1)</insert>
</mapper>
""", "src/com/x/Product.java": """package com.x;

/** @mbg.generated */
public class Product {
    private Long id;
    public Long getId() { return id; }
    public void setId(Long id) { this.id = id; }
}
""", "src/com/x/ProductService.java": """package com.x;

public class ProductService {
    private PriceDao priceDao;

    public void create(Product p) {
        p.setId(null);
        relate(priceDao, null);
    }

    private void relate(Object dao, java.util.List list) {
        try {
            dao.getClass().getMethod("insertList", java.util.List.class).invoke(dao, list);
        } catch (Exception e) {
            throw new RuntimeException(e);
        }
    }
}
"""}, "reflection")
    indexer.add_repo(P, "app", str(repo), "monolith")
    indexer.index(P, "app", sha)
    edges = _edges()
    assert ("ProductService.create", "PriceDao.insertList", "calls", "low") in edges
    assert ("ProductService.create", "PriceDao.xml#insertList", "executes", "low") in edges
    _anchor(["ProductService.create"])
    pack = query.feature_context(P, "loan", "create-loan")
    names = {f["name"]: f["confidence"] for f in pack["facts"]}
    assert names["PriceDao.xml#insertList"] == "low" and "PRICE" in names
    assert "Product.setId" not in names  # a setter of a generated class: left out, counted
    assert pack["message"] == "1 getters, setters and generated helpers on the path were left out"


def test_loop_catch_lambda_and_collection_element_types(tmp_path):
    from conftest import git
    repo = tmp_path / "app"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, {"src/com/x/Item.java": """package com.x;

public class Item {
    public java.math.BigDecimal price() { return null; }
}
""", "src/com/x/Line.java": """package com.x;

public class Line {
    public Item item() { return null; }
}
""", "src/com/x/BadThing.java": "package com.x;\\n\\npublic class BadThing extends Exception {\\n    public String code() { return null; }\\n}\\n",
        "src/com/x/Cart.java": """package com.x;

import java.util.List;
import java.util.Map;

public class Cart {
    private List<Line> lines;
    private Map<String, Item> byId;

    public void total() {
        for (Line line : lines) {
            line.item();
        }
        lines.get(0).item();
        byId.get("a").price();
        lines.forEach((Line l) -> l.item());
        try {
            total();
        } catch (BadThing e) {
            e.code();
        }
    }
}
"""}, "loops")
    indexer.add_repo(P, "app", str(repo), "monolith")
    indexer.index(P, "app", sha)
    calls = {(a, b) for a, b, k, c in _edges() if k == "calls"}
    assert {("Cart.total", "Line.item"), ("Cart.total", "Item.price"), ("Cart.total", "BadThing.code")} <= calls
