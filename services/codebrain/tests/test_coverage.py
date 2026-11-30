"""What the Studio's Sync status tab shows of a repository: its coverage figures at the synced commit (numbers only),
a failed sync's reason, and the contract version this Code Brain answers."""

from fastapi.testclient import TestClient

from codebrain import indexer, query, report
from codebrain.api import app
from codebrain.db import Repo, session
from conftest import FILES, commit, git


def test_coverage_figures_of_the_synced_commit(tmp_path):
    repo = tmp_path / "iprompt"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, FILES, "baseline")
    indexer.add_repo("p", "monolith", str(repo), "monolith")
    client = TestClient(app)
    early = client.get("/v1/repos/monolith/coverage", params={"project": "p"}).json()
    assert not early["available"] and "isn't indexed yet" in early["message"]
    indexer.index("p", "monolith", sha)

    answer = client.get("/v1/repos/monolith/coverage", params={"project": "p"}).json()
    assert answer["available"] and answer["sha"] == sha and answer["graph_sha"] == sha
    figures = {m["key"]: m for m in answer["metrics"]}
    assert {"files", "calls", "sql_tables", "parse_errors", "low_confidence"} <= set(figures)
    assert figures["files"]["label"] == "Files indexed" and " of " in figures["files"]["value"]
    assert isinstance(answer["not_read_yet"], list)
    assert not client.get("/v1/repos/gone/coverage", params={"project": "p"}).json()["available"]


def test_status_says_why_a_sync_failed_and_which_contract_it_answers(tmp_path):
    repo = tmp_path / "iprompt"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, FILES, "baseline")
    indexer.add_repo("p", "monolith", str(repo), "monolith")
    with session() as s:
        row = s.query(Repo).one()
        row.sync_status, row.sync_error = "failed", "Couldn't fetch: auth"
    status = query.status("p")
    assert status["contract_version"] == query.CONTRACT_VERSION
    assert status["repos"][0]["status"] == "failed" and status["repos"][0]["message"] == "Couldn't fetch: auth"


def test_coverage_only_reads_and_says_when_the_copy_is_unreadable(tmp_path):
    import shutil
    repo = tmp_path / "iprompt"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, FILES, "baseline")
    indexer.add_repo("p", "monolith", str(repo), "monolith")
    indexer.index("p", "monolith", sha)
    shutil.rmtree(repo / ".git")  # the copy it reads is gone (cleaned up, moved)
    answer = report.coverage("p", "monolith")
    assert not answer["available"] and "Couldn't work out monolith's coverage" in answer["message"]
    assert query.status("p")["repos"][0]["status"] == "synced"  # asking changed nothing
