"""contracts/codebrain/v1 over HTTP."""

import time

from fastapi.testclient import TestClient

from codebrain.api import app
from conftest import commit

P = "default"


def _client(token: str | None = None) -> TestClient:
    return TestClient(app, headers={"Authorization": f"Bearer {token}"} if token else {})


def test_the_contract_over_http(monolith):
    repo, sha = monolith
    c = _client()
    assert c.put("/admin/repos", json={"project": P, "repo_id": "monolith", "role": "monolith",
                                       "path": str(repo)}).status_code == 200
    r = c.post("/v1/sync", json={"project": P, "repo_id": "monolith", "sha": sha})
    assert r.status_code == 202 and r.json()["accepted"]
    for _ in range(100):
        status = c.get("/v1/status", params={"project": P}).json()
        if status["repos"][0]["status"] == "synced":
            break
        time.sleep(0.1)
    assert status["repos"][0]["synced_sha"] == sha and status["provider"] == "local"
    anchors = {"project": P, "domains": [{"key": "loan", "owned_packages": ["com.acme.loan"]}],
               "features": [{"feature": {"domain": "loan", "key": "create loan"},
                             "entry_points": ["LoanController.create"]}]}
    assert c.put("/v1/anchors", json=anchors).json()["unresolved"] == []
    pack = c.get("/v1/features/loan/create%20loan/context", params={"project": P}).json()
    assert pack["available"] and pack["feature"] == {"domain": "loan", "key": "create loan"}
    assert {"provider", "available", "graph_sha", "message", "facts"} <= set(pack)
    fact = pack["facts"][0]
    assert {"kind", "name", "summary", "confidence", "lifecycle", "citations"} <= set(fact)
    impact = c.post("/v1/impact", json={"project": P, "feature": {"domain": "loan", "key": "create loan"}}).json()
    assert impact["available"] and impact["callers"]
    pack = c.post("/v1/task-pack", json={"project": P, "run_id": "r1", "stage": "modular_monolith",
                                         "feature": {"domain": "loan", "key": "create loan"}}).json()
    assert pack["run_id"] == "r1" and pack["facts"]
    assert c.get("/v1/reuse", params={"project": P, "capability": "create loan"}).json()["apis"] == []
    assert c.put("/admin/repos", json={"project": P, "repo_id": "x", "role": "other", "path": "/"}).status_code == 400


def test_a_token_is_asked_for_when_set(monkeypatch, monolith):
    monkeypatch.setenv("CODEBRAIN_TOKEN", "s3cret")
    assert _client().get("/v1/status", params={"project": P}).status_code == 401
    assert _client("wrong").get("/v1/status", params={"project": P}).status_code == 401
    assert _client("s3cret").get("/v1/status", params={"project": P}).status_code == 200
