"""The http provider against a Code Brain stub that answers contracts/codebrain/v1, and the code facts an agent's
opening message gets from it. A Code Brain that fails never fails the step: it gets no graph and says why."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from app import projects, settings_store
from app.agents.code_facts import LIMIT, code_facts_brief
from app.codebrain import HttpCodeBrain, get_codebrain
from app.codebrain.models import DomainAnchor, FeatureAnchor, FeatureRef, FileRef
from app.orchestrator.stages import StageDef

FEATURE = FeatureRef(domain="loan", key="create loan")
CITE = {"repo": "monolith", "sha": "abcdef0123456789", "path": "src/LoanController.java", "start_line": 12,
        "end_line": 30}


class Stub(BaseHTTPRequestHandler):
    answers: dict = {}  # (method, path without query) -> (status, body)
    seen: list = []

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        path = self.path.split("?")[0]
        Stub.seen.append({"method": self.command, "path": self.path, "body": body,
                          "auth": self.headers.get("Authorization")})
        status, answer = Stub.answers.get((self.command, path), (404, {"detail": "no such route"}))
        data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = _answer

    def log_message(self, *args):
        pass


@pytest.fixture
def stub():
    server = HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Stub.answers, Stub.seen = {}, []
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def http_project(client, stub):
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "http", "codebrain_url": stub})
    yield stub
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "none", "codebrain_url": ""})


PACK = {"provider": "local", "available": True, "graph_sha": "abcdef0123456789",
        "feature": {"domain": "loan", "key": "create loan"},
        "facts": [{"kind": "endpoint", "name": "/loan/create.do", "summary": "creates a loan", "citations": [CITE]},
                  {"kind": "table", "name": "LOAN", "confidence": "low", "citations": [CITE]}]}


def test_the_project_gets_the_http_provider(http_project):
    brain = get_codebrain()
    assert isinstance(brain, HttpCodeBrain) and brain.url == http_project


def test_feature_context_over_http(stub):
    Stub.answers[("GET", "/v1/features/loan/create%20loan/context")] = (200, PACK)
    pack = HttpCodeBrain(stub, token="secret").feature_context("default", FEATURE, "abc")
    assert pack.available and pack.provider == "local" and pack.graph_sha == "abcdef0123456789"
    assert [f.name for f in pack.facts] == ["/loan/create.do", "LOAN"]
    assert Stub.seen[0]["auth"] == "Bearer secret" and "sha=abc" in Stub.seen[0]["path"]


def test_every_method_reaches_its_contract_route(stub):
    ok = {"provider": "local", "available": True}
    for route in (("POST", "/v1/task-pack"), ("POST", "/v1/impact"), ("GET", "/v1/reuse"), ("POST", "/v1/sync"),
                  ("GET", "/v1/status"), ("PUT", "/v1/anchors")):
        Stub.answers[route] = (200, ok)
    brain = HttpCodeBrain(stub)
    results = [brain.task_pack("default", "run-1", "modular_monolith", FEATURE),
               brain.impact("default", files=[FileRef(repo="monolith", path="a.java")]),
               brain.reuse_check("default", "create loan", "loan"), brain.sync("default", "monolith", "abc"),
               brain.status("default"),
               brain.register_anchors("default", [DomainAnchor(key="loan")], [FeatureAnchor(feature=FEATURE)])]
    assert all(r.available for r in results)
    assert results[0].run_id == "run-1" and results[0].stage == "modular_monolith"  # filled in when not answered
    assert Stub.seen[0]["body"]["feature"] == {"domain": "loan", "key": "create loan"}
    assert Stub.seen[5]["body"]["features"][0]["feature"]["key"] == "create loan"
    assert Stub.seen[1]["auth"] is None  # no token set: none sent


@pytest.mark.parametrize("answer", [(500, {"detail": "boom"}), (200, b"not json"),
                                    (200, {"available": True, "facts": "not a list"}), None])
def test_a_failing_code_brain_gives_no_graph_and_says_why(stub, answer):
    if answer is not None:
        Stub.answers[("GET", "/v1/features/loan/create%20loan/context")] = answer
        url = stub
    else:
        url = "http://127.0.0.1:9"  # nothing listens there
    pack = HttpCodeBrain(url, timeout=2).feature_context("default", FEATURE)
    assert pack.available is False and pack.provider == "http" and pack.feature == FEATURE
    assert "didn't answer" in pack.message


def test_http_without_a_url_works_without_a_graph(client):
    settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "http", "codebrain_url": ""})
    try:
        brain = get_codebrain()
        assert brain.name == "none" and "codebrain_url" in brain.message
    finally:
        settings_store.update_project(projects.DEFAULT, {"codebrain_provider": "none"})


def _ctx(stage: str, code: dict | None = None, domain: str = "loan", operation: str = "create loan", **settings):
    logged: list[str] = []
    ctx = SimpleNamespace(run_id="run-1", domain=domain, operation=operation, stage=stage,
                          stage_def=StageDef(stage, stage, "agent", "", code=code),
                          settings={"codebrain_provider": "http", **settings},
                          legacy={"sha": "abcdef0123456789"}, monolith_sha=None, base_sha=None, code_dir=".",
                          log=logged.append)
    return ctx, logged


def test_analysis_gets_the_features_code_facts(http_project):
    Stub.answers[("GET", "/v1/features/loan/create%20loan/context")] = (200, PACK)
    ctx, logged = _ctx("analysis")
    text = code_facts_brief(ctx)
    assert text.startswith("## Code facts from the code graph (commit abcdef0123)")
    assert "- `/loan/create.do` (endpoint): creates a loan [src/LoanController.java:12-30@abcdef0123]" in text
    assert "- `LOAN` (table) *low confidence*" in text
    assert "sha=abcdef0123456789" in Stub.seen[0]["path"]  # the commit the run reads
    assert logged == ["Code graph: 2 facts given (commit abcdef0123)"]


def test_each_step_asks_its_own_question(http_project):
    ok = {"provider": "local", "available": True}
    Stub.answers[("POST", "/v1/impact")] = (200, {**ok, "readiness": 0.75,
                                                  "hotspots": [{"repo": "monolith", "path": "Util.java",
                                                                "reason": "41 callers"}],
                                                  "callers": [{"kind": "caller", "name": "Batch.run"}]})
    Stub.answers[("GET", "/v1/reuse")] = (200, {**ok, "apis": [{"name": "GET /customers/{id}", "domain": "customer",
                                                               "lifecycle": "service"}]})
    Stub.answers[("POST", "/v1/task-pack")] = (200, {**ok, "facts": [{"kind": "class", "name": "LoanService"}]})
    impact = code_facts_brief(_ctx("dependency_analysis")[0])
    assert "Extraction readiness: 75%" in impact and "- `Util.java` (monolith): 41 callers" in impact
    assert "- `Batch.run` (caller)" in impact
    reuse = code_facts_brief(_ctx("modulith_design")[0])
    assert "- `GET /customers/{id}` (rest, customer, service)" in reuse
    code = code_facts_brief(_ctx("modular_monolith", code={"repository": ""})[0])
    assert "- `LoanService` (class)" in code
    assert Stub.seen[-1]["body"]["stage"] == "modular_monolith"
    assert code_facts_brief(_ctx("gate_like_step_with_no_question")[0]) == ""


def test_no_code_facts_without_a_graph_or_in_discovery(http_project):
    assert code_facts_brief(_ctx("analysis", codebrain_provider="none")[0]) == ""
    assert code_facts_brief(_ctx("bounded_contexts", domain="_monolith")[0]) == ""
    assert code_facts_brief(_ctx("domain_features", operation="_features")[0]) == ""
    assert Stub.seen == []


def test_a_graph_that_cant_answer_is_said_and_the_step_goes_on(http_project):
    ctx, logged = _ctx("analysis")  # the stub has no answer for it: 404
    text = code_facts_brief(ctx)
    assert text.startswith("## Code facts\nThe code graph didn't answer (HTTP 404)")
    assert logged and "didn't answer" in logged[0]


def test_code_facts_are_cut_to_the_limit(http_project):
    many = [{"kind": "method", "name": f"LoanService.step{i}", "summary": "x" * 200} for i in range(400)]
    Stub.answers[("GET", "/v1/features/loan/create%20loan/context")] = (200, {**PACK, "facts": many})
    text = code_facts_brief(_ctx("analysis")[0])
    assert len(text) < LIMIT + 200 and text.endswith("search the code for what you don't find above.)")


def test_a_slow_answer_says_how_long_it_waited_and_whole_graph_calls_wait_longer(monkeypatch):
    import urllib.request

    from app.codebrain import http

    waited = []

    def slow(request, timeout):
        waited.append((request.full_url.split("?")[0].split("/v1/", 1)[1], timeout))
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", slow)
    brain = HttpCodeBrain("http://codebrain.invalid")
    answer = brain.domain_map("p")
    assert not answer.available and "no answer within 120 s" in answer.message
    assert "try again shortly" in answer.message
    brain.drift("p")
    brain.resolve("p", ["LoanService"])
    brain.owners("p", ["src/A.java:3"])
    brain.search("p", "loan")
    brain.status("p")
    assert dict(waited) == {"domain-map": http.COVERAGE_TIMEOUT_SECONDS, "discovery/drift": http.COVERAGE_TIMEOUT_SECONDS,
                            "resolve": http.COVERAGE_TIMEOUT_SECONDS, "owners": http.COVERAGE_TIMEOUT_SECONDS,
                            "search": http.VIEW_TIMEOUT_SECONDS, "status": http.TIMEOUT_SECONDS}
