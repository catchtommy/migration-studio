"""Reading a commit's files straight from git (a clone or a bare mirror): no checkout needed."""

import subprocess
from pathlib import Path


class GitError(RuntimeError):
    pass


def _git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    done = subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True)
    if done.returncode != 0:
        raise GitError(f"git {' '.join(args[:2])} failed: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def resolve(repo: Path, ref: str) -> str:
    return _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()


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
    done = subprocess.run(["git", "-C", str(repo), "grep", "-l", "-I", "-E", pattern, sha, "--", *globs],
                          capture_output=True)
    if done.returncode not in (0, 1):  # 1: nothing matched
        raise GitError(f"git grep failed: {done.stderr.decode(errors='replace').strip()}")
    return len([line for line in done.stdout.splitlines() if line])
