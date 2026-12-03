"""The answers that read the whole graph stay quick on a large monolith: names are matched in memory when there are
many (the same code as one query per name), the whole-graph answers are worked out once per commit and set of
anchors, and they are ready after a sync without anyone asking."""

import threading

from sqlalchemy import select

from codebrain import discovery, query, view
from codebrain.db import Manifest, Node, session
from test_lifecycle import _repos


def _names(g) -> list[str]:
    """Every way the Studio names code, for every node of the graph, plus some that name nothing."""
    out = ["/nowhere.do", "Nope.missing", "NoSuchClass", "x.y.Z", "Missing.xml#gone", "gone.jsp", "Gone.java",
           "GET /nowhere"]
    for n in g.nodes(Node.kind.in_(("endpoint", "view", "sql", "method", "class", "interface", "enum"))):
        attrs = n.attrs or {}
        if n.kind == "endpoint":
            out += [n.name, n.name + "/", f"POST {n.name}"] + ([attrs["struts_path"]] if attrs.get("struts_path") else [])
        elif n.kind == "view":
            out += [n.fqn, "/" + n.fqn.rsplit("/", 1)[-1]]
        elif n.kind == "sql":
            file, _, sid = n.name.partition("#")
            out += [n.name, f"{(g.path(n.blob_sha) or '').rsplit('/', 1)[-1]}#{sid}", f"Other.xml#{sid}"]
        elif n.kind == "method":
            cls = attrs.get("class", "")
            out += [n.name, f"{cls}.{n.name.rsplit('.', 1)[-1]}", f"wrong.pkg.{n.name}"]
        else:
            out += [n.fqn, n.name]
    with session() as s:
        out += [p.rsplit("/", 1)[-1] for p in s.execute(select(Manifest.path).where(
            Manifest.snapshot_id == g.snap.id, Manifest.path.like("%.java"))).scalars()]
    return out


def test_matching_many_names_finds_what_matching_each_finds(tmp_path):
    _repos(tmp_path)
    with session() as s:
        for g in view._all_graphs(s, "p"):
            names = _names(g)
            assert len(names) >= g.MATCH_IN_MEMORY
            many = g.match_many(names)
            for name in names:
                assert sorted(n.id for n in many[name]) == sorted(n.id for n in g.match(name)), name
            assert any(many.values()) and not many["NoSuchClass"]


def test_whole_graph_answers_are_worked_out_once(tmp_path, monkeypatch):
    _repos(tmp_path)
    calls = {"map": 0, "drift": 0}
    real_map, real_measure = view._domain_map, discovery._measure

    def counted_map(*a):
        calls["map"] += 1
        return real_map(*a)

    def counted_measure(*a):
        calls["drift"] += 1
        return real_measure(*a)

    monkeypatch.setattr(view, "_domain_map", counted_map)
    monkeypatch.setattr(discovery, "_measure", counted_measure)
    view._maps.clear()
    discovery._drift.clear()
    first = view.domain_map("p")
    assert first["available"] and view.domain_map("p") == first and calls["map"] == 1
    assert discovery.drift("p")["available"] and discovery.drift("p")["available"] and calls["drift"] == 1

    # registering the domains again with an owner changed: a new answer
    query.register_anchors("p", [{"key": "loan", "owned_packages": ["com.acme.loan"], "owned_tables": ["LOAN"]}],
                           [{"feature": {"domain": "loan", "key": "create"}, "entry_points": ["/loan/create.do"]}])
    view.domain_map("p")
    discovery.drift("p")
    assert calls["map"] >= 2 and calls["drift"] >= 2


def test_two_requests_at_once_compute_it_once():
    cache, started, done = {}, threading.Event(), []

    def slow():
        started.set()
        threading.Event().wait(0.2)
        done.append(1)
        return {"answer": 42}

    t = threading.Thread(target=lambda: query.once(cache, ("k",), slow))
    t.start()
    started.wait()
    assert query.once(cache, ("k",), slow) == {"answer": 42}  # waits for the first one
    t.join()
    assert done == [1]


def test_the_cache_keeps_the_latest_answers():
    cache = {}
    for i in range(query.KEEP + 5):
        query.once(cache, (i,), lambda i=i: i)
    assert len(cache) == query.KEEP and (query.KEEP + 4,) in cache and (0,) not in cache


def test_a_sync_and_a_registration_get_the_answers_ready(tmp_path, monkeypatch):
    _repos(tmp_path)
    view._maps.clear()
    discovery._drift.clear()
    discovery._maps.clear()
    monkeypatch.setenv("CODEBRAIN_WARM", "1")
    query.warm("p", wait=True)
    assert view._maps and discovery._drift and discovery._maps

    started = []
    monkeypatch.setattr(threading.Thread, "start", lambda self: started.append(self.name))
    query.register_anchors("p", [{"key": "loan", "owned_packages": ["com.acme.loan"]}], [])
    assert started == ["warm-p"]  # in the background: the registration doesn't wait for it
    monkeypatch.setenv("CODEBRAIN_WARM", "0")
    query.register_anchors("p", [{"key": "loan", "owned_packages": ["com.acme.loan"]}], [])
    assert started == ["warm-p"]


def test_after_a_restart_every_indexed_project_is_warmed(tmp_path, monkeypatch):
    _repos(tmp_path)
    warmed = []
    monkeypatch.setattr(query, "warm", lambda project, wait=False: warmed.append(project))
    query.warm_all()
    assert warmed == ["p"]
