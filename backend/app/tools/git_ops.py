"""Thin wrapper over the git CLI. Every stage commits its output so it can be diffed and rolled back."""

import errno
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path

_AUTHOR = ["-c", "user.name=Migration Studio", "-c", "user.email=studio@localhost"]


def _allow_long_paths() -> None:
    """On Windows, let git create files whose full path is longer than 260 characters (deep Java packages under a
    run's workspace), which otherwise fail with "Filename too long". Set through the environment so it applies to
    every git command the studio and its agents run, clones included."""
    if os.name != "nt":
        return
    n = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
    os.environ[f"GIT_CONFIG_KEY_{n}"], os.environ[f"GIT_CONFIG_VALUE_{n}"] = "core.longpaths", "true"
    os.environ["GIT_CONFIG_COUNT"] = str(n + 1)


_allow_long_paths()


def at(repo: Path | str) -> list[str]:
    """`git` for a command run in `repo`. A bare repository (the monolith's mirror) is named with --git-dir: with
    safe.bareRepository=explicit (a hardening setting some machines have) git won't use a bare repository it finds
    from the working folder ("not in a git directory", "cannot use bare repository"), but always accepts one given
    explicitly. A checkout is found from the working folder, as before."""
    p = Path(repo)
    if not (p / ".git").exists() and (p / "HEAD").is_file() and (p / "objects").is_dir():
        return ["git", "--git-dir", str(p.resolve())]
    return ["git"]


class GitError(RuntimeError):
    pass


_BRANCH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}$")  # a plain ref name, never an option


# A file or folder another process still has open: on Windows a delete then leaves it "delete pending" and its folder
# can't go (145, directory not empty), or the file is in use (32) or locked (5); elsewhere the same shows as these.
_HELD_WINERRORS = {5, 32, 145}
_HELD_ERRNOS = {errno.ENOTEMPTY, errno.EBUSY, errno.EACCES}
_HELD_BACKOFF = (0.2, 0.5, 1.0, 1.0, 2.0, 2.0)  # seconds between tries: a scanner or indexer lets go within a few


class PathInUse(OSError):
    """A folder still held by another program after the retries: what to do about it is in the message."""


def _held(e: OSError) -> bool:
    return getattr(e, "winerror", None) in _HELD_WINERRORS or e.errno in _HELD_ERRNOS


def _in_use(path: Path, what: str, e: OSError) -> PathInUse:
    return PathInUse(e.errno, f"Couldn't {what} {path}: a program still has a file in it open (an Explorer or "
                              "editor window on it, antivirus or Windows Search scanning it, or a git process). "
                              "Close it, or exclude the studio's data folder from scanning and indexing, then retry "
                              f"the step. ({e})")


def _with_retries(action, path: Path, what: str) -> None:
    for wait in (*_HELD_BACKOFF, None):
        try:
            action()
            return
        except OSError as e:
            if not _held(e):
                raise
            if wait is None:
                raise _in_use(path, what, e) from e
            time.sleep(wait)


def remove_tree(path: Path) -> None:
    """Delete a directory tree, including read-only files and folders (git's object files, which Windows won't delete
    as they are, and the shared legacy copies, made read-only on purpose). A file another program still holds (a
    scanner, an indexer, an open window) is waited for a few seconds; after that PathInUse says what to do."""
    def retry_writable(func, p, _exc):
        # Read-only (git's objects): made writable and deleted again. Still failing means held: that error ends this
        # pass, and the whole delete is tried again shortly (_with_retries), continuing with what is left.
        os.chmod(os.path.dirname(p), stat.S_IRWXU)  # deleting needs a writable folder (off Windows)
        if os.path.lexists(p) and not os.path.islink(p):
            os.chmod(p, stat.S_IRWXU if os.path.isdir(p) else stat.S_IREAD | stat.S_IWRITE)
        func(p)

    def remove():
        if Path(path).exists():
            shutil.rmtree(path, onexc=retry_writable)

    _with_retries(remove, Path(path), "delete")


def rename_with_retry(src: Path, dst: Path) -> None:
    """Rename a folder, waiting a few seconds while another program still holds a file in it (see remove_tree)."""
    _with_retries(lambda: os.rename(src, dst), Path(src), "move")


def hash_bytes(repo: Path, data: bytes) -> str:
    """Store content as a blob in the repository; returns its id."""
    proc = subprocess.run([*at(repo), "hash-object", "-w", "--stdin"], cwd=repo, input=data, capture_output=True)
    if proc.returncode != 0:
        raise GitError(f"git hash-object failed: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout.decode().strip()


def valid_branch(name: str) -> bool:
    """A branch or tag name safe to pass to git: no leading dash, spaces, '..', '//', or trailing '/' or '.lock'."""
    return (isinstance(name, str) and bool(_BRANCH.match(name)) and ".." not in name and "//" not in name
            and not name.endswith(("/", ".lock", ".")))


def read_blob(repo: Path, rev: str, path: str) -> bytes | None:
    """A file's bytes at a commit (None when it doesn't exist there)."""
    proc = subprocess.run([*at(repo), "cat-file", "blob", f"{rev}:{path}"], cwd=repo, capture_output=True)
    return proc.stdout if proc.returncode == 0 else None


def merge_file(ours: bytes, base: bytes, theirs: bytes, labels: tuple[str, str, str]) -> tuple[bytes, int]:
    """Three-way merge of one file's contents: (result, number of conflicts; the result then has conflict markers)."""
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for name, content in (("ours", ours), ("base", base), ("theirs", theirs)):
            f = Path(tmp) / name
            f.write_bytes(content)
            files.append(str(f))
        proc = subprocess.run(["git", "merge-file", "-p", "-L", labels[0], "-L", labels[1], "-L", labels[2], *files],
                              capture_output=True)
    if proc.returncode < 0 or proc.returncode > 127:
        raise GitError(f"git merge-file failed: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout, proc.returncode


def git(repo: Path, *args: str, stdin: str | None = None, env: dict | None = None) -> str:
    """Run git in `repo`. `env` adds environment variables (e.g. a user's credentials, see app/git_auth.py)."""
    proc = subprocess.run([*at(repo), *_AUTHOR, *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", input=stdin,
                          env={**os.environ, **env} if env else None)
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout.strip()


def init_workspace(path: Path, source_repo: str | None, branch: str, base_sha: str | None = None,
                   source_branch: str | None = None) -> str:
    """Clone the monolith (or start an empty repo when none is configured) and check out the run branch: from
    `source_branch` (the repository's default branch when None), or at `base_sha` when rebuilding an existing run.
    Returns the commit the branch starts from."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if source_repo:
        start = ["--branch", source_branch] if source_branch and not base_sha else []
        proc = subprocess.run(["git", "clone", "--quiet", *start, "--", source_repo, str(path)], capture_output=True,
                              text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            on = f" (branch {source_branch})" if start else ""
            raise GitError(f"git clone {source_repo}{on} failed: {proc.stderr.strip()}")
        if not has_commits(path):  # cloned an empty repository: nothing to cut a branch from
            remove_tree(path)
            raise GitError(f"The repository {EMPTY}")
    else:
        path.mkdir(exist_ok=True)
        git(path, "init", "--quiet")
        (path / "README.md").write_text("# Migration workspace\n\nNo monolith repository configured.\n", encoding="utf-8")
        git(path, "add", "-A")
        git(path, "commit", "--quiet", "-m", "Initialise migration workspace")
        base_sha = None  # a fresh empty repo has new commit ids; its content is always the same
    if base_sha and not has_commit(path, base_sha):
        raise GitError(f"The monolith repository no longer has commit {base_sha[:12]} this run started from")
    git(path, "checkout", "--quiet", "-B", branch, *([base_sha] if base_sha else []))
    return head(path)


def network_env(env: dict | None) -> dict:
    """Variables for git commands that reach a remote: a transfer that stalls (under 1 KB/s for a minute: a dropped VPN,
    a proxy holding the connection) fails instead of holding the request or step forever, and git never waits for a
    password typed at a terminal nobody sees. A slow transfer that keeps moving is left alone."""
    return {"GIT_HTTP_LOW_SPEED_LIMIT": "1000", "GIT_HTTP_LOW_SPEED_TIME": "60", "GIT_TERMINAL_PROMPT": "0",
            **(env or {})}


def clone_mirror(url: str, path: Path, env: dict | None = None) -> None:
    """A bare mirror of a repository: every branch and tag, updated with fetch_mirror."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".partial")  # a failed or interrupted clone never looks like a mirror
    remove_tree(tmp)
    proc = subprocess.run(["git", "clone", "--quiet", "--mirror", "--", url, str(tmp)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env={**os.environ, **network_env(env)})
    if proc.returncode != 0:
        remove_tree(tmp)
        raise GitError(f"git clone {url} failed: {proc.stderr.strip()}")
    git(tmp, "config", "gc.auto", "0")  # never drop commits runs started from, even if upstream rewrites history
    rename_with_retry(tmp, path)


def _config_values(repo: Path, key: str) -> list[str]:
    """A config key's values in `repo` ([] when it isn't set: `git config --get` exits 1 then, with no message)."""
    proc = subprocess.run([*at(repo), "config", "--get-all", key], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode == 1:
        return []
    if proc.returncode != 0:
        raise GitError(f"git config --get-all {key} failed: {proc.stderr.strip()}")
    return [line for line in proc.stdout.splitlines() if line]


def is_mirror(path: Path) -> bool:
    """Whether `path` is itself a bare repository. False for a folder that isn't one (left by an interrupted clone,
    or emptied), where git would otherwise use whatever repository encloses it (the studio's own, when the data
    folder is inside it)."""
    proc = subprocess.run([*at(path), "rev-parse", "--is-bare-repository", "--absolute-git-dir"], cwd=path,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        if "not a git repository" in proc.stderr.lower():
            return False
        raise GitError(f"git rev-parse in {path} failed: {proc.stderr.strip()}")
    lines = proc.stdout.splitlines()
    if len(lines) < 2 or lines[0].strip() != "true":
        return False
    norm = lambda p: os.path.normcase(str(Path(p).resolve()))  # noqa: E731 - git prints C:/... on Windows
    return norm(lines[1].strip()) == norm(path)


MIRROR_REFSPEC = "+refs/*:refs/*"


def fetch_mirror(path: Path, url: str, env: dict | None = None) -> None:
    """Bring the mirror up to date with the repository (at `url`, which may have changed since it was cloned). A
    mirror whose origin lost its URL or fetch refspec (edited by hand, or made by an older version) gets them back."""
    if _config_values(path, "remote.origin.url") != [url]:
        git(path, "config", "--replace-all", "remote.origin.url", url)
    if not _config_values(path, "remote.origin.fetch"):
        git(path, "config", "remote.origin.fetch", MIRROR_REFSPEC)
        git(path, "config", "remote.origin.mirror", "true")
    git(path, "fetch", "--quiet", "--prune", "--tags", "origin", env=network_env(env))


def commit_info(repo: Path, ref: str) -> dict | None:
    """The commit `ref` points at: sha, subject, author and date (None when there's no such ref)."""
    proc = subprocess.run([*at(repo), "log", "-1", "--format=%H%x00%s%x00%an%x00%cI", ref, "--"], cwd=repo,
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    sha, subject, author, date = proc.stdout.strip().split("\x00")
    return {"sha": sha, "subject": subject, "author": author, "date": date}


def count_commits(repo: Path, since: str, until: str, exclude: str | None = None) -> int | None:
    """Commits in since..until; with `exclude` (a folder), only those that change something outside it."""
    paths = ["--", ".", f":(exclude){exclude}"] if exclude else []
    proc = subprocess.run([*at(repo), "rev-list", "--count", f"{since}..{until}", *paths], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return int(proc.stdout.strip()) if proc.returncode == 0 else None


EMPTY = ("has no commit yet (an empty repository): push a first commit to its base branch (a README is enough), then "
         "try again")


def is_empty(repo: Path) -> bool:
    """Whether a repository (a checkout or a mirror) has no commit at all: a new, empty repository."""
    proc = subprocess.run([*at(repo), "rev-list", "-n", "1", "--all"], cwd=repo, capture_output=True, text=True)
    return proc.returncode == 0 and not proc.stdout.strip()


def has_commits(repo: Path) -> bool:
    """Whether a checkout is usable: a git repository whose HEAD is a commit (not one left without any, by an
    interrupted clone or a `git init`)."""
    return has_commit(repo, "HEAD")


def has_commit(repo: Path, sha: str | None) -> bool:
    if not sha or not (repo / ".git").exists():
        return False
    return subprocess.run([*at(repo), "cat-file", "-e", f"{sha}^{{commit}}"], cwd=repo, capture_output=True).returncode == 0


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    """Whether `ancestor` is in the history of `descendant` (equal counts)."""
    proc = subprocess.run([*at(repo), "merge-base", "--is-ancestor", ancestor, descendant], cwd=repo, capture_output=True)
    return proc.returncode == 0


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD")


def commit_all(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    if git(repo, "status", "--porcelain"):
        git(repo, "commit", "--quiet", "-m", message)
    return head(repo)


def reset_hard(repo: Path, sha: str) -> None:
    git(repo, "reset", "--quiet", "--hard", sha)
    git(repo, "clean", "-fdq")


def diff(repo: Path, base: str, target: str, binary: bool = False) -> str:
    return git(repo, "diff", *(["--binary"] if binary else []), f"{base}..{target}")


def changed_files(repo: Path, base: str, target: str) -> list[str]:
    """Files added or modified between two commits (not deleted ones), relative to the repo."""
    out = git(repo, "diff", "--name-only", "--no-renames", "--diff-filter=AM", f"{base}..{target}")
    return [line for line in out.splitlines() if line]


def apply(repo: Path, patch: str, exclude: str | None = None) -> None:
    """Apply a diff made by `diff(..., binary=True)` to the working tree, skipping paths matching `exclude`."""
    if patch.strip():
        git(repo, "apply", "--whitespace=nowarn", *([f"--exclude={exclude}"] if exclude else []), "-",
            stdin=patch if patch.endswith("\n") else patch + "\n")
