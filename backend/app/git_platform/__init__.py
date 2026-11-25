"""The git platforms repositories live on, for what git itself can't do: open a draft pull request after a push, read
the checks its pipelines report, see when it was merged. The monolith is on GitLab, the services on Azure DevOps.

Which platform a repository is on comes from its URL's host: dev.azure.com, *.visualstudio.com and URLs with /_git/
are Azure DevOps, hosts with "gitlab" in their name GitLab; the project setting `git_platforms` names the others
({host: "gitlab" | "azure_devops" | "none"}, e.g. an on-premises server). Calls are made as the person, with the access
token they saved for the host (My settings → Git), as their pushes are."""

from sqlalchemy import select

from app import git_auth, settings_store
from app.db.models import GitCredential
from app.db.session import session_scope
from app.git_platform.azure_devops import AzureDevOps
from app.git_platform.gitlab import GitLab
from app.git_platform.http import PlatformError
from app.git_platform.models import Check, PullRequest, summary

__all__ = ["Check", "PlatformError", "PullRequest", "client_for", "kind_of", "summary", "KINDS"]

KINDS = {"gitlab": "GitLab", "azure_devops": "Azure DevOps"}
_SSH_HOSTS = {"ssh.dev.azure.com": "dev.azure.com"}  # where the token for an SSH remote is saved


def _host(url: str) -> str | None:
    host = git_auth.host_of(url)
    if host is None:
        return None
    if host.startswith("ssh.") and host.endswith(".visualstudio.com"):
        return host[4:]
    return _SSH_HOSTS.get(host, host)


def kind_of(project: str, url: str | None) -> str | None:
    """gitlab | azure_devops for the repository at `url`, or None (a local path, another platform, or turned off)."""
    host = _host(url or "")
    if host is None:
        return None
    configured = settings_store.get_project(project).get("git_platforms") or {}
    if host in configured:
        return configured[host] if configured[host] in KINDS else None
    if host == "dev.azure.com" or host.endswith(".visualstudio.com") or "/_git/" in (url or ""):
        return "azure_devops"
    if "gitlab" in host:
        return "gitlab"
    return None


def _token(user_id: int | None, host: str) -> tuple[str, str] | None:
    if user_id is None:
        return None
    from app import secret_box

    with session_scope() as s:
        row = s.scalar(select(GitCredential).where(GitCredential.user_id == user_id, GitCredential.host == host))
        return (row.username or "", secret_box.decrypt(row.token)) if row else None


def client_for(project: str, url: str, user_id: int | None):
    """A client for the repository's platform acting as the person; None when the repository is on none we know.
    Raises PlatformError when the person has no access token for its host."""
    kind = kind_of(project, url)
    if kind is None:
        return None
    host = _host(url)
    found = _token(user_id, host)
    if found is None:
        raise PlatformError(f"add an access token for {host} in My settings → Git (it opens the "
                            f"{KINDS[kind]} pull request as you)")
    username, token = found
    if kind == "gitlab":
        return GitLab(url, token)
    return AzureDevOps(url, token, username=username if "dev.azure.com" not in host else "")
