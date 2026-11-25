"""GitLab (gitlab.com or self-managed), REST API v4: merge requests and their pipelines' jobs.

The token is the user's own for the host (My settings → Git), a personal access token with the `api` scope; it is sent
as PRIVATE-TOKEN."""

import re
import urllib.parse

from app.git_platform.http import PlatformError, call
from app.git_platform.models import Check, PullRequest

NAME = "gitlab"

MR_STATES = {"opened": "open", "merged": "merged", "closed": "closed", "locked": "closed"}
JOB_STATES = {"created": "pending", "waiting_for_resource": "pending", "preparing": "pending", "pending": "pending",
              "scheduled": "pending", "manual": "skipped", "running": "running", "success": "passed",
              "failed": "failed", "canceled": "cancelled", "canceling": "cancelled", "skipped": "skipped"}


def parse(url: str) -> tuple[str, str]:
    """(https://host[:port], group/project) of a GitLab repository URL: https, ssh://, or scp-like git@host:path."""
    m = re.match(r"^[\w.-]+@([\w.-]+):(?!/)(.+)$", url)  # git@host:group/project.git
    if m:
        host, path = m.group(1), m.group(2)
        origin = f"https://{host}"
    else:
        parts = urllib.parse.urlsplit(url)
        if not parts.hostname:
            raise PlatformError(f"{url} is not a GitLab repository URL")
        port = f":{parts.port}" if parts.port and parts.scheme in ("http", "https") else ""
        origin = f"{'http' if parts.scheme == 'http' else 'https'}://{parts.hostname}{port}"
        path = parts.path
    path = path.strip("/").removesuffix(".git")
    if "/" not in path:
        raise PlatformError(f"{url} names no GitLab group and project")
    return origin, path


class GitLab:
    name = NAME

    def __init__(self, url: str, token: str, api_url: str | None = None):
        origin, path = parse(url)
        self.api = (api_url or f"{origin}/api/v4").rstrip("/")
        self.project = urllib.parse.quote(path, safe="")
        self.headers = {"PRIVATE-TOKEN": token}

    def _get(self, path: str, **query):
        q = ("?" + urllib.parse.urlencode(query)) if query else ""
        return call("GET", f"{self.api}/projects/{self.project}{path}{q}", self.headers)

    def _pr(self, mr: dict) -> PullRequest:
        return PullRequest(platform=NAME, id=mr["iid"], url=mr.get("web_url") or "",
                           state=MR_STATES.get(mr.get("state"), "open"),
                           draft=bool(mr.get("draft", mr.get("work_in_progress", False))),
                           source_branch=mr.get("source_branch") or "", target_branch=mr.get("target_branch") or "",
                           title=mr.get("title") or "",
                           merge_sha=mr.get("merge_commit_sha") or mr.get("squash_commit_sha") or None)

    def find_open(self, source: str, target: str) -> PullRequest | None:
        found = self._get("/merge_requests", state="opened", source_branch=source, target_branch=target)
        return self._pr(found[0]) if found else None

    def open(self, source: str, target: str, title: str, description: str, draft: bool = True) -> PullRequest:
        """The open merge request from `source` into `target`, opened now if there is none."""
        existing = self.find_open(source, target)
        if existing is not None:
            return existing
        title = f"Draft: {title}" if draft and not title.lower().startswith("draft:") else title
        mr = call("POST", f"{self.api}/projects/{self.project}/merge_requests", self.headers,
                  {"source_branch": source, "target_branch": target, "title": title, "description": description,
                   "remove_source_branch": False})
        return self._pr(mr)

    def get(self, pr_id: int) -> PullRequest:
        return self._pr(self._get(f"/merge_requests/{pr_id}"))

    def checks(self, pr_id: int) -> list[Check]:
        """The jobs of the merge request's latest pipeline."""
        mr = self._get(f"/merge_requests/{pr_id}")
        pipeline = mr.get("head_pipeline")
        if not pipeline:
            pipelines = self._get(f"/merge_requests/{pr_id}/pipelines")
            pipeline = pipelines[0] if pipelines else None
        if not pipeline:
            return []
        jobs = self._get(f"/pipelines/{pipeline['id']}/jobs", per_page=100)
        if not jobs:
            return [Check(name=f"pipeline #{pipeline['id']}", state=JOB_STATES.get(pipeline.get("status"), "pending"),
                          url=pipeline.get("web_url"))]
        latest: dict[str, dict] = {}
        for job in jobs:  # a retried job appears twice: the newest counts
            if job["name"] not in latest or job["id"] > latest[job["name"]]["id"]:
                latest[job["name"]] = job
        checks = []
        for job in sorted(latest.values(), key=lambda j: j["id"]):
            state = JOB_STATES.get(job.get("status"), "pending")
            note = ""
            if state == "failed" and job.get("allow_failure"):
                state, note = "passed", "failed, allowed to fail"
            checks.append(Check(name=f"{job.get('stage') + ': ' if job.get('stage') else ''}{job['name']}",
                                state=state, url=job.get("web_url"), description=note))
        return checks
