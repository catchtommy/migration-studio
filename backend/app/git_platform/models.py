"""What the Studio knows about a pull request (a GitLab merge request, an Azure DevOps pull request) and the checks
its pipelines report, the same for every platform."""

from typing import Literal

from pydantic import BaseModel

# The platforms' own states, mapped: GitLab opened/merged/closed/locked; Azure DevOps active/completed/abandoned
PullRequestState = Literal["open", "merged", "closed"]
# GitLab job and pipeline states; Azure DevOps status states and policy evaluations, mapped
CheckState = Literal["pending", "running", "passed", "failed", "cancelled", "skipped"]


class Check(BaseModel):
    name: str
    state: CheckState
    url: str | None = None
    description: str = ""


class PullRequest(BaseModel):
    platform: str  # gitlab | azure_devops
    id: int  # the MR's iid on GitLab, the PR's id on Azure DevOps
    url: str  # where people open it
    state: PullRequestState
    draft: bool = False
    source_branch: str
    target_branch: str
    title: str = ""
    merge_sha: str | None = None  # the commit the merge made on the target branch, once merged


def summary(checks: list[Check]) -> str:
    """One word for a pull request's checks: failed | running | passed | none."""
    states = {c.state for c in checks if c.state != "skipped"}
    if not states:
        return "none"
    if states & {"failed"}:
        return "failed"
    if states & {"pending", "running"}:
        return "running"
    if states <= {"passed"}:
        return "passed"
    return "failed"  # cancelled
