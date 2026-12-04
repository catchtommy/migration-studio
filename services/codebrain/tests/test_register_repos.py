"""The Studio registers each domain's service repositories (PUT /v1/repos). The Code Brain keeps its own mirror of
each, cloned in the background from the Studio's copy when it can read one (else from the URL), with the URL as a second
remote; one registered by hand keeps its id and copy; a new one is indexed at its default branch."""

import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from codebrain import indexer, query
from codebrain.api import app
from codebrain.db import Repo, session
from conftest import commit, git
from test_lifecycle import SERVICE


@pytest.fixture(autouse=True)
def own_data(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEBRAIN_DATA_DIR", str(tmp_path / "cb-data"))


def _service(tmp_path, name="loan-service"):
    repo = tmp_path / name
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    return repo, commit(repo, SERVICE, "the service")


def _row(repo_id) -> Repo:
    with session() as s:
        return s.query(Repo).filter(Repo.repo_id == repo_id).one()


def _settled(repo_id, timeout=30) -> Repo:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = _row(repo_id)
        if r.sync_status in ("synced", "failed"):
            return r
        time.sleep(0.1)
    raise AssertionError(f"{repo_id} still {_row(repo_id).sync_status}")


def test_the_studios_copy_is_cloned_into_its_own_mirror_and_indexed(tmp_path):
    studio_mirror, sha = _service(tmp_path)
    url = "https://dev.azure.com/bank/Loans/_git/loan-service"
    result = query.register_repos("p", [{"repo_id": "loan-service", "role": "service", "domain": "loan", "url": url,
                                         "path": str(studio_mirror)}])
    assert result["repos"] == [{"repo_id": "loan-service", "url": url, "status": "cloning", "message": ""}]
    r = _settled("loan-service")
    assert r.sync_status == "synced" and r.synced_sha == sha and r.domain == "loan"
    own = tmp_path / "cb-data" / "repos" / "p" / "loan-service.git"
    assert r.path == str(own)  # its own copy: the Studio's is only read
    remotes = subprocess.run(["git", "-C", str(own), "remote", "-v"], capture_output=True, text=True).stdout
    assert str(studio_mirror) in remotes and url in remotes


def test_a_merge_the_studios_copy_hasnt_fetched_is_fetched_from_the_url(tmp_path):
    upstream, first = _service(tmp_path, "upstream")
    studio_mirror = tmp_path / "studio-mirror.git"
    subprocess.run(["git", "clone", "-q", "--mirror", str(upstream), str(studio_mirror)], check=True)
    query.register_repos("p", [{"repo_id": "svc", "domain": "loan", "url": str(upstream), "path": str(studio_mirror)}])
    assert _settled("svc").synced_sha == first
    merged = commit(upstream, {"README.md": "merged\n"}, "merged; the Studio hasn't fetched it")
    indexer.index("p", "svc", merged)
    assert _row("svc").synced_sha == merged


def test_without_a_readable_copy_it_clones_from_the_url(tmp_path):
    repo, sha = _service(tmp_path)
    result = query.register_repos("p", [{"repo_id": "loan-service", "domain": "loan", "url": str(repo),
                                         "path": str(tmp_path / "not-here")}])
    assert result["repos"][0]["status"] == "cloning"
    assert _settled("loan-service").synced_sha == sha


def test_one_registered_by_hand_keeps_its_id_and_its_copy(tmp_path):
    repo, _ = _service(tmp_path)
    indexer.add_repo("p", "svc-loans", str(repo), "service", url="https://dev.azure.com/bank/Loans/_git/loan-service")
    result = query.register_repos("p", [{"repo_id": "loan-service", "domain": "loan", "path": str(repo),
                                         "url": "https://dev.azure.com/bank/Loans/_git/loan-service.git"}])
    assert result["repos"][0] == {"repo_id": "svc-loans", "url": "https://dev.azure.com/bank/Loans/_git/loan-service.git",
                                  "status": "updated", "message": ""}
    with session() as s:
        assert [(r.repo_id, r.domain, r.path) for r in s.query(Repo).all()] == [("svc-loans", "loan", str(repo))]


def test_a_repository_that_cant_be_cloned_says_why(tmp_path):
    result = TestClient(app).put("/v1/repos", json={"project": "p", "repos": [
        {"repo_id": "gone", "url": str(tmp_path / "nowhere")}]}).json()
    assert result["repos"][0]["status"] == "cloning"  # answered at once; the clone runs in the background
    r = _settled("gone")
    assert r.sync_status == "failed" and "Couldn't clone" in r.sync_error
    assert TestClient(app).put("/v1/repos", json={"project": "p", "repos": [
        {"repo_id": "x", "role": "library", "url": "u"}]}).status_code == 422
    assert query.register_repos("p", [{"repo_id": "y"}])["repos"][0]["status"] == "failed"


def test_a_new_repository_is_indexed_at_the_projects_branch(tmp_path):
    studio_mirror, main = _service(tmp_path)
    git(studio_mirror, "checkout", "-q", "-b", "develop")
    develop = commit(studio_mirror, {"NOTES.md": "develop\n"}, "on develop")
    git(studio_mirror, "checkout", "-q", "main")
    query.register_repos("p", [{"repo_id": "loan-service", "role": "service", "domain": "loan", "url": "",
                                "path": str(studio_mirror), "branch": "develop"}])
    assert _settled("loan-service").synced_sha == develop != main


def test_the_sync_api_takes_current(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(query, "sync", lambda project, repo_id, sha, wait=False, current=False:
                        asked.append(current) or {"accepted": True})
    client = TestClient(app)
    client.post("/v1/sync", json={"project": "p", "repo_id": "r", "sha": "abc"})
    client.post("/v1/sync", json={"project": "p", "repo_id": "r", "sha": "abc", "current": True})
    assert asked == [False, True]
