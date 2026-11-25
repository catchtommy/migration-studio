"""Draft merge/pull requests on GitLab and Azure DevOps (app/git_platform, app/pull_requests.py), against stubs that
answer the platforms' REST APIs, and their checks shown for a run."""

from pathlib import Path

import pytest

from app import git_platform, projects, settings_store
from app.git_platform import AzureDevOps, GitLab, PlatformError, summary
from app.git_platform import azure_devops, gitlab
from app.git_platform.models import Check
from test_codebrain_http import Stub, stub  # noqa: F401 - the stub server fixture
from tests.test_delivery import finish_workflow, git, setup_project

GL = "/api/v4/projects/bank%2Fiprompt"
ADO = "/org/Loans/_apis/git/repositories/loan-service"


@pytest.mark.parametrize("url, expected", [
    ("https://gitlab.bank.local/bank/iprompt.git", ("https://gitlab.bank.local", "bank/iprompt")),
    ("git@gitlab.bank.local:bank/sub/iprompt.git", ("https://gitlab.bank.local", "bank/sub/iprompt")),
    ("ssh://git@gitlab.bank.local:2222/bank/iprompt.git", ("https://gitlab.bank.local", "bank/iprompt")),
    ("https://gitlab.bank.local:8443/bank/iprompt", ("https://gitlab.bank.local:8443", "bank/iprompt")),
])
def test_gitlab_urls(url, expected):
    assert gitlab.parse(url) == expected


@pytest.mark.parametrize("url, expected", [
    ("https://dev.azure.com/bank/Loans/_git/loan-service", ("https://dev.azure.com/bank/Loans", "loan-service")),
    ("https://bank@dev.azure.com/bank/Loans/_git/loan-service", ("https://dev.azure.com/bank/Loans", "loan-service")),
    ("https://bank.visualstudio.com/Loans/_git/loan%20service", ("https://bank.visualstudio.com/Loans", "loan service")),
    ("https://tfs.bank.local/tfs/Main/Loans/_git/loan-service", ("https://tfs.bank.local/tfs/Main/Loans", "loan-service")),
    ("git@ssh.dev.azure.com:v3/bank/Loans/loan-service", ("https://dev.azure.com/bank/Loans", "loan-service")),
])
def test_azure_devops_urls(url, expected):
    assert azure_devops.parse(url) == expected


def test_not_a_repository_url():
    with pytest.raises(PlatformError):
        azure_devops.parse("https://dev.azure.com/bank/Loans")
    with pytest.raises(PlatformError):
        gitlab.parse("https://gitlab.bank.local/iprompt")


def test_which_platform_a_repository_is_on(client):
    p = projects.DEFAULT
    assert git_platform.kind_of(p, "https://dev.azure.com/bank/Loans/_git/loan-service") == "azure_devops"
    assert git_platform.kind_of(p, "git@ssh.dev.azure.com:v3/bank/Loans/loan-service") == "azure_devops"
    assert git_platform.kind_of(p, "https://gitlab.bank.local/bank/iprompt.git") == "gitlab"
    assert git_platform.kind_of(p, "https://git.bank.local/bank/iprompt.git") is None
    assert git_platform.kind_of(p, "/srv/repos/iprompt") is None
    settings_store.update_project(p, {"git_platforms": {"git.bank.local": "gitlab", "gitlab.bank.local": "none"}})
    try:
        assert git_platform.kind_of(p, "https://git.bank.local/bank/iprompt.git") == "gitlab"
        assert git_platform.kind_of(p, "https://gitlab.bank.local/bank/iprompt.git") is None
        with pytest.raises(KeyError):
            settings_store.update_project(p, {"git_platforms": {"git.bank.local": "github"}})
    finally:
        settings_store.update_project(p, {"git_platforms": {}})


MR = {"iid": 5, "web_url": "https://gitlab.bank.local/bank/iprompt/-/merge_requests/5", "state": "opened",
      "draft": True, "source_branch": "migration/loan/approve", "target_branch": "main",
      "title": "Draft: Migrate loan/approve", "merge_commit_sha": None, "head_pipeline": {"id": 9, "status": "running"}}


def test_gitlab_opens_a_draft_merge_request_once_and_reads_its_jobs(stub):  # noqa: F811
    lab = GitLab(f"{stub}/bank/iprompt.git", "glpat-x")
    Stub.answers[("GET", f"{GL}/merge_requests")] = (200, [])
    Stub.answers[("POST", f"{GL}/merge_requests")] = (201, MR)
    pr = lab.open("migration/loan/approve", "main", "Migrate loan/approve", "made by the Studio")
    assert (pr.platform, pr.id, pr.state, pr.draft) == ("gitlab", 5, "open", True)
    sent = Stub.seen[-1]
    assert sent["body"]["title"] == "Draft: Migrate loan/approve" and sent["body"]["target_branch"] == "main"
    assert "state=opened" in Stub.seen[0]["path"] and "source_branch=migration%2Floan%2Fapprove" in Stub.seen[0]["path"]

    Stub.answers[("GET", f"{GL}/merge_requests")] = (200, [MR])  # already open: reused, not opened again
    count = len(Stub.seen)
    assert lab.open("migration/loan/approve", "main", "Migrate loan/approve", "").id == 5
    assert [c["method"] for c in Stub.seen[count:]] == ["GET"]

    Stub.answers[("GET", f"{GL}/merge_requests/5")] = (200, MR)
    Stub.answers[("GET", f"{GL}/pipelines/9/jobs")] = (200, [
        {"id": 1, "name": "build", "stage": "build", "status": "success", "web_url": "u1"},
        {"id": 2, "name": "archunit", "stage": "test", "status": "failed", "web_url": "u2"},
        {"id": 4, "name": "archunit", "stage": "test", "status": "running", "web_url": "u4"},  # retried
        {"id": 3, "name": "lint", "stage": "test", "status": "failed", "allow_failure": True},
    ])
    checks = lab.checks(5)
    assert [(c.name, c.state) for c in checks] == [("build: build", "passed"), ("test: lint", "passed"),
                                                    ("test: archunit", "running")]
    assert summary(checks) == "running"

    Stub.answers[("GET", f"{GL}/merge_requests/5")] = (200, {**MR, "state": "merged", "merge_commit_sha": "f00d"})
    merged = lab.get(5)
    assert merged.state == "merged" and merged.merge_sha == "f00d"
    assert all(c["auth"] is None for c in Stub.seen)  # GitLab takes PRIVATE-TOKEN, not Authorization


PR = {"pullRequestId": 17, "status": "active", "isDraft": True, "sourceRefName": "refs/heads/migration/loan/approve",
      "targetRefName": "refs/heads/main", "title": "Migrate loan/approve",
      "repository": {"project": {"id": "p-1"}}}


def test_azure_devops_opens_a_draft_pull_request_and_reads_statuses_and_policies(stub):  # noqa: F811
    ado = AzureDevOps(f"{stub}/org/Loans/_git/loan-service", "pat", username="ada")
    Stub.answers[("GET", f"{ADO}/pullrequests")] = (200, {"value": []})
    Stub.answers[("POST", f"{ADO}/pullrequests")] = (201, PR)
    pr = ado.open("migration/loan/approve", "main", "Migrate loan/approve", "made by the Studio")
    assert (pr.platform, pr.id, pr.state, pr.draft) == ("azure_devops", 17, "open", True)
    assert pr.url.endswith("/org/Loans/_git/loan-service/pullrequest/17")
    body = Stub.seen[-1]["body"]
    assert body["isDraft"] is True and body["sourceRefName"] == "refs/heads/migration/loan/approve"
    assert Stub.seen[-1]["auth"].startswith("Basic ")

    Stub.answers[("GET", f"{ADO}/pullrequests/17/statuses")] = (200, {"value": [
        {"id": 1, "state": "pending", "context": {"genre": "ci", "name": "build"}},
        {"id": 2, "state": "succeeded", "context": {"genre": "ci", "name": "build"}, "targetUrl": "b"},
        {"id": 3, "state": "failed", "context": {"name": "parity"}, "description": "2 differences"},
    ]})
    Stub.answers[("GET", f"{ADO}/pullrequests/17")] = (200, PR)
    Stub.answers[("GET", "/org/Loans/_apis/policy/evaluations")] = (200, {"value": [
        {"status": "running", "configuration": {"isBlocking": True, "type": {"displayName": "Build"},
                                                "settings": {"displayName": "Service CI"}}},
        {"status": "approved", "configuration": {"type": {"displayName": "Minimum number of reviewers"}}},
    ]})
    checks = ado.checks(17)
    assert [(c.name, c.state) for c in checks] == [("ci/build", "passed"), ("parity", "failed"),
                                                    ("Service CI", "running")]
    assert summary(checks) == "failed"
    assert "CodeReviewId%2Fp-1%2F17" in Stub.seen[-1]["path"]

    Stub.answers[("GET", f"{ADO}/pullrequests/17")] = (200, {**PR, "status": "completed",
                                                             "lastMergeCommit": {"commitId": "beef"}})
    assert ado.get(17).merge_sha == "beef"


def test_summary():
    assert summary([]) == "none"
    assert summary([Check(name="a", state="passed"), Check(name="b", state="skipped")]) == "passed"
    assert summary([Check(name="a", state="cancelled")]) == "failed"


def test_a_push_opens_the_draft_merge_request_and_the_run_shows_its_checks(client, tmp_path, stub, monkeypatch):  # noqa: F811
    upstream, _key, proj = setup_project(client, tmp_path)
    run = proj.post("/api/runs", json={"domain": "loan", "operation": "approve"}).json()
    run = finish_workflow(proj, run["id"])
    ws = Path(proj.get(f"/api/runs/{run['id']}").json()["workspace"])
    (ws / "LoanService.java").write_text("class LoanService {}\n")
    git(ws, "add", "-A")
    git(ws, "commit", "-qm", "agent work")

    tokens = []

    def client_for(project, url, user_id):
        if user_id is None:
            raise PlatformError("no token")
        tokens.append(user_id)
        return GitLab(f"{stub}/bank/iprompt.git", "glpat-x")

    monkeypatch.setattr(git_platform, "client_for", client_for)
    Stub.answers[("GET", f"{GL}/merge_requests")] = (200, [])
    Stub.answers[("POST", f"{GL}/merge_requests")] = (201, MR)
    changes = proj.get(f"/api/runs/{run['id']}/changes").json()
    files = [f["path"] for f in changes["files"] if not f["document"]]
    r = proj.post(f"/api/runs/{run['id']}/commit", json={"message": "Migrate loan approve", "branch":
                  "migration/loan/approve", "files": files, "latest_sha": changes["latest_sha"],
                  "head_sha": changes["head_sha"]})
    assert r.status_code == 200, r.text
    assert r.json()["pull_request"]["id"] == 5
    detail = proj.get(f"/api/runs/{run['id']}").json()
    assert detail["delivery"]["repos"]["monolith"]["pull_request"]["url"].endswith("/merge_requests/5")
    from tests.test_runqueue import _events
    assert _events(run["id"], "Opened draft merge request #5 in")

    Stub.answers[("GET", f"{GL}/merge_requests/5")] = (200, {**MR, "state": "merged", "merge_commit_sha": "f00d"})
    Stub.answers[("GET", f"{GL}/pipelines/9/jobs")] = (200, [{"id": 1, "name": "build", "status": "success"}])
    [pr] = proj.get(f"/api/runs/{run['id']}/pull-requests").json()
    assert pr["repo"] == "monolith" and pr["summary"] == "passed" and pr["checks"][0]["name"] == "build"
    assert pr["pull_request"]["state"] == "merged" and pr["pull_request"]["merge_sha"] == "f00d"
    stored = proj.get(f"/api/runs/{run['id']}").json()["delivery"]["repos"]["monolith"]["pull_request"]
    assert stored["state"] == "merged"  # the merge is kept on the run


def test_a_pull_request_that_couldnt_be_opened_says_why_and_opens_on_request(client, tmp_path, stub, monkeypatch):  # noqa: F811
    upstream, _key, proj = setup_project(client, tmp_path)
    run = finish_workflow(proj, proj.post("/api/runs", json={"domain": "loan", "operation": "approve"}).json()["id"])
    ws = Path(proj.get(f"/api/runs/{run['id']}").json()["workspace"])
    (ws / "LoanService.java").write_text("class LoanService {}\n")
    git(ws, "add", "-A")
    git(ws, "commit", "-qm", "agent work")

    def no_token(project, url, user_id):
        raise PlatformError("add an access token for gitlab.bank.local in My settings → Git")

    monkeypatch.setattr(git_platform, "client_for", no_token)
    changes = proj.get(f"/api/runs/{run['id']}/changes").json()
    files = [f["path"] for f in changes["files"] if not f["document"]]
    r = proj.post(f"/api/runs/{run['id']}/commit", json={"message": "m", "branch": "migration/loan/approve",
                  "files": files, "latest_sha": changes["latest_sha"], "head_sha": changes["head_sha"]})
    assert r.status_code == 200 and "pull_request" not in r.json()  # the commit itself succeeded
    [pr] = proj.get(f"/api/runs/{run['id']}/pull-requests").json()
    assert pr["pull_request"] is None and "access token" in pr["error"]
    assert proj.post(f"/api/runs/{run['id']}/pull-requests/monolith").status_code == 409

    monkeypatch.setattr(git_platform, "client_for", lambda p, u, user: GitLab(f"{stub}/bank/iprompt.git", "t"))
    Stub.answers[("GET", f"{GL}/merge_requests")] = (200, [])
    Stub.answers[("POST", f"{GL}/merge_requests")] = (201, MR)
    r = proj.post(f"/api/runs/{run['id']}/pull-requests/monolith")
    assert r.status_code == 200 and r.json()["id"] == 5
    assert "pull_request_error" not in proj.get(f"/api/runs/{run['id']}").json()["delivery"]["repos"]["monolith"]
