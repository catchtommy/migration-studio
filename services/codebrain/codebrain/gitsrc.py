"""Reading a commit's files straight from git (a clone or a bare mirror): no checkout needed."""

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    pass


def _cmd(repo: Path) -> list[str]:
    """`git` pointed at the copy. A bare mirror is named with --git-dir: with safe.bareRepository=explicit (a
    hardening setting some machines have) git refuses a bare repository it finds through -C ("cannot use bare
    repository"), but always accepts one given explicitly. A clone with a working tree is reached with -C."""
    repo = Path(repo)
    if not (repo / ".git").exists() and (repo / "HEAD").is_file() and (repo / "objects").is_dir():
        return ["git", "--git-dir", str(repo)]
    return ["git", "-C", str(repo)]


def _git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    done = subprocess.run([*_cmd(repo), *args], input=data, capture_output=True)
    if done.returncode != 0:
        raise GitError(f"git {' '.join(args[:2])} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def resolve(repo: Path, ref: str) -> str:
    return _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()


def fetch(repo: Path) -> None:
    """Bring the copy up to date with its remotes: a bare mirror's branches and tags, a clone's remote branches.
    Credentials come from the copy's own git setup (a credential helper, an SSH key), as for any git command."""
    _git(repo, "fetch", "--quiet", "--all", "--tags", "--prune")


def clone_mirror(url: str, path: Path) -> None:
    """A bare mirror of a repository, to read its commits from (credentials: this machine's git setup)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(["git", "clone", "--quiet", "--mirror", "--", url, str(path)], capture_output=True)
    if done.returncode != 0:
        raise GitError(f"git clone {url} failed: {done.stderr.decode(errors='replace').strip()}")


def add_remote(repo: Path, name: str, url: str) -> None:
    _git(repo, "remote", "add", name, url)


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    return subprocess.run([*_cmd(repo), "merge-base", "--is-ancestor", ancestor, descendant],
                          capture_output=True).returncode == 0


def files(repo: Path, sha: str) -> list[tuple[str, str]]:
    """(path, blob sha) of every file at the commit."""
    out = []
    for line in _git(repo, "ls-tree", "-r", "-z", "--full-tree", sha).split(b"\0"):
        if not line:
            continue
        meta, path = line.split(b"\t", 1)
        mode, kind, blob = meta.split()
        if kind == b"blob":
            out.append((path.decode(errors="replace"), blob.decode()))
    return out


def read_blobs(repo: Path, blobs: list[str]) -> dict[str, bytes]:
    """The contents of blobs, in one git process."""
    if not blobs:
        return {}
    out = _git(repo, "cat-file", "--batch", data="".join(f"{b}\n" for b in blobs).encode())
    contents: dict[str, bytes] = {}
    at = 0
    for blob in blobs:
        end = out.index(b"\n", at)
        header = out[at:end].split()
        at = end + 1
        if len(header) < 3 or header[1] == b"missing":
            continue
        size = int(header[2])
        contents[blob] = out[at:at + size]
        at += size + 1  # the content is followed by a newline
    return contents


def grep_files(repo: Path, sha: str, pattern: str, globs: tuple[str, ...]) -> int:
    """How many files at the commit match an extended regular expression (git grep: no checkout needed)."""
    done = subprocess.run([*_cmd(repo), "grep", "-l", "-I", "-E", pattern, sha, "--", *globs],
                          capture_output=True)
    if done.returncode not in (0, 1):  # 1: nothing matched
        raise GitError(f"git grep failed: {done.stderr.decode(errors='replace').strip()}")
    return len([line for line in done.stdout.splitlines() if line])
