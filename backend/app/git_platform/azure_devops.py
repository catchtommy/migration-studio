"""Azure DevOps (Services, or Server on premises), Git REST API 7.0: pull requests, their statuses and the branch
policies' evaluations (build validation).

The token is the user's own for the host (My settings → Git), a personal access token with Code (read & write) and
Build (read); it is sent as basic authentication."""

import base64
import re
import urllib.parse

from app.git_platform.http import PlatformError, call
from app.git_platform.models import Check, PullRequest

NAME = "azure_devops"
API = "api-version=7.0"

PR_STATES = {"active": "open", "completed": "merged", "abandoned": "closed"}
STATUS_STATES = {"pending": "pending", "succeeded": "passed", "failed": "failed", "error": "failed",
                 "notSet": "skipped", "notApplicable": "skipped"}
POLICY_STATES = {"queued": "pending", "running": "running", "approved": "passed", "rejected": "failed",
                 "broken": "failed", "notApplicable": "skipped"}


def parse(url: str) -> tuple[str, str]:
    """(https://host/collection-or-org/project, repository) of an Azure DevOps repository URL.

    https://dev.azure.com/org/project/_git/repo, https://org.visualstudio.com/project/_git/repo,
    https://server/tfs/collection/project/_git/repo, git@ssh.dev.azure.com:v3/org/project/repo."""
    m = re.match(r"^[\w.-]+@ssh\.dev\.azure\.com:v3/([^/]+)/([^/]+)/([^/]+?)/?$", url)
    if m:
        org, project, repo = m.groups()
        return f"https://dev.azure.com/{org}/{project}", urllib.parse.unquote(repo)
    parts = urllib.parse.urlsplit(url)
    if not parts.hostname or "/_git/" not in parts.path:
        raise PlatformError(f"{url} is not an Azure DevOps repository URL (…/_git/<repository>)")
    root, repo = parts.path.split("/_git/", 1)
    host = parts.hostname
    if host.startswith("ssh.") and host.endswith(".visualstudio.com"):
        host = host[4:]
    port = f":{parts.port}" if parts.port and parts.scheme in ("http", "https") else ""
    scheme = "http" if parts.scheme == "http" else "https"
    return f"{scheme}://{host}{port}{root.rstrip('/')}", urllib.parse.unquote(repo.strip("/").removesuffix(".git"))


class AzureDevOps:
    name = NAME

    def __init__(self, url: str, token: str, api_url: str | None = None, username: str = ""):
        root, repo = parse(url)
        self.root = (api_url or root).rstrip("/")
        self.repo = repo
        self.web = f"{self.root}/_git/{urllib.parse.quote(repo)}"
        self.base = f"{self.root}/_apis/git/repositories/{urllib.parse.quote(repo)}"
        auth = base64.b64encode(f"{username}:{token}".encode()).decode()
        self.headers = {"Authorization": f"Basic {auth}"}

    def _pr(self, pr: dict) -> PullRequest:
        state = PR_STATES.get(pr.get("status"), "open")
        return PullRequest(platform=NAME, id=pr["pullRequestId"], url=f"{self.web}/pullrequest/{pr['pullRequestId']}",
                           state=state, draft=bool(pr.get("isDraft")),
                           source_branch=(pr.get("sourceRefName") or "").removeprefix("refs/heads/"),
                           target_branch=(pr.get("targetRefName") or "").removeprefix("refs/heads/"),
                           title=pr.get("title") or "",
                           merge_sha=((pr.get("lastMergeCommit") or {}).get("commitId") if state == "merged" else None))

    def find_open(self, source: str, target: str) -> PullRequest | None:
        query = urllib.parse.urlencode({"searchCriteria.status": "active",
                                        "searchCriteria.sourceRefName": f"refs/heads/{source}",
                                        "searchCriteria.targetRefName": f"refs/heads/{target}"})
        found = call("GET", f"{self.base}/pullrequests?{query}&{API}", self.headers).get("value") or []
        return self._pr(found[0]) if found else None

    def open(self, source: str, target: str, title: str, description: str, draft: bool = True) -> PullRequest:
        """The active pull request from `source` into `target`, opened now if there is none."""
        existing = self.find_open(source, target)
        if existing is not None:
            return existing
        pr = call("POST", f"{self.base}/pullrequests?{API}", self.headers,
                  {"sourceRefName": f"refs/heads/{source}", "targetRefName": f"refs/heads/{target}",
                   "title": title, "description": description[:4000], "isDraft": draft})
        return self._pr(pr)

    def get(self, pr_id: int) -> PullRequest:
        return self._pr(call("GET", f"{self.base}/pullrequests/{pr_id}?{API}", self.headers))

    def checks(self, pr_id: int) -> list[Check]:
        """The pull request's statuses (posted by pipelines and other services), newest per name, and its branch
        policies' evaluations other than reviewers (build validation and the like)."""
        checks: list[Check] = []
        statuses = call("GET", f"{self.base}/pullrequests/{pr_id}/statuses?{API}", self.headers).get("value") or []
        latest: dict[str, dict] = {}
        for st in statuses:
            ctx = st.get("context") or {}
            name = "/".join(p for p in (ctx.get("genre"), ctx.get("name")) if p) or "status"
            if name not in latest or st.get("id", 0) > latest[name].get("id", 0):
                latest[name] = st
        for name, st in latest.items():
            checks.append(Check(name=name, state=STATUS_STATES.get(st.get("state"), "pending"),
                                url=st.get("targetUrl"), description=st.get("description") or ""))
        try:
            pr = call("GET", f"{self.base}/pullrequests/{pr_id}?{API}", self.headers)
            project_id = ((pr.get("repository") or {}).get("project") or {}).get("id")
            if project_id:
                artifact = urllib.parse.quote(f"vstfs:///CodeReview/CodeReviewId/{project_id}/{pr_id}", safe="")
                evaluations = call("GET", f"{self.root}/_apis/policy/evaluations?artifactId={artifact}"
                                          f"&api-version=7.0-preview.1", self.headers).get("value") or []
                for ev in evaluations:
                    config = ev.get("configuration") or {}
                    kind = (config.get("type") or {}).get("displayName") or "Policy"
                    if "reviewer" in kind.lower() or "comment" in kind.lower() or "work item" in kind.lower():
                        continue  # people's approvals, not checks
                    label = (config.get("settings") or {}).get("displayName") or kind
                    checks.append(Check(name=label, state=POLICY_STATES.get(ev.get("status"), "pending"),
                                        description="required" if config.get("isBlocking") else "optional"))
        except PlatformError:
            pass  # policies need a permission the token may lack: the statuses are still shown
        return checks
