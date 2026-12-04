"""Keeping up with the repositories: a merge CI reports is fetched when the Code Brain's copy doesn't have it yet, and
indexing an older commit never makes the graph's answers older."""

import subprocess

import pytest

from codebrain import indexer, query
from codebrain.db import Repo, session
from conftest import FILES, J, commit, git


def _copy(tmp_path):
    """An upstream repository and the Code Brain's own clone of it."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    git(upstream, "init", "-q")
    first = commit(upstream, FILES, "baseline")
    clone = tmp_path / "copy"
    subprocess.run(["git", "clone", "-q", str(upstream), str(clone)], check=True)
    indexer.add_repo("p", "monolith", str(clone), "monolith")
    return upstream, clone, first


def _repo() -> Repo:
    with session() as s:
        return s.query(Repo).filter(Repo.repo_id == "monolith").one()


def test_a_merge_the_copy_doesnt_have_yet_is_fetched(tmp_path):
    upstream, clone, first = _copy(tmp_path)
    indexer.index("p", "monolith", first)
    merged = commit(upstream, {f"{J}/loan/LoanForm.java": "package com.acme.loan;\n\npublic class LoanForm { int x; }\n"},
                    "merged after the copy was made")
    result = query.sync("p", "monolith", merged, wait=True)
    assert result["accepted"]
    assert _repo().synced_sha == merged and _repo().sync_status == "synced"


def test_an_older_commit_is_indexed_without_making_the_graph_older(tmp_path):
    upstream, clone, first = _copy(tmp_path)
    second = commit(upstream, {"README.md": "more\n"}, "second")
    indexer.index("p", "monolith", second)
    indexer.index("p", "monolith", first)  # a run's pinned commit, indexed on demand
    assert _repo().synced_sha == second
    assert query.feature_context("p", "loan", "x", sha=first)["available"] is False  # (no anchors) but no error


def test_a_commit_nowhere_to_be_found_fails_the_sync_and_says_why(tmp_path):
    _copy(tmp_path)
    with pytest.raises(indexer.IndexingError, match="isn't in monolith's copy"):
        indexer.index("p", "monolith", "f" * 40)
    assert _repo().sync_status == "failed" and "f" * 40 in _repo().sync_error


def test_two_merges_synced_at_once_are_indexed_one_after_the_other(tmp_path):
    upstream, clone, first = _copy(tmp_path)
    indexer.index("p", "monolith", first)
    a = commit(upstream, {f"{J}/loan/NewA.java": "package com.acme.loan;\n\npublic class NewA { }\n",
                          f"{J}/shared/Both.java": "package com.acme.shared;\n\npublic class Both { }\n"}, "a")
    b = commit(upstream, {f"{J}/loan/NewB.java": "package com.acme.loan;\n\npublic class NewB { }\n"}, "b")
    import threading
    errors = []

    def sync(sha):
        try:
            indexer.index("p", "monolith", sha)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=sync, args=(sha,)) for sha in (a, b)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert errors == [] and _repo().synced_sha == b and _repo().sync_status == "synced"


def test_the_projects_branch_becomes_the_current_commit_when_asked(tmp_path):
    upstream, clone, first = _copy(tmp_path)
    default = commit(upstream, {"README.md": "on the default branch\n"}, "default branch moves on")
    git(upstream, "checkout", "-q", "-b", "release/2.4", first)
    branch = commit(upstream, {"NOTES.md": "on the project's branch\n"}, "the project's branch")
    indexer.index("p", "monolith", default)
    indexer.index("p", "monolith", branch)  # not after `default`: indexed, but not the default answers
    assert _repo().synced_sha == default
    query.sync("p", "monolith", branch, wait=True, current=True)  # the project works on release/2.4
    assert _repo().synced_sha == branch and _repo().sync_status == "synced"
    query.sync("p", "monolith", "origin/release/2.4", wait=True, current=True)  # by name: the same commit
    assert _repo().synced_sha == branch
