"""Tamper check around a quarantined subagent (`reader`, `triage`).

    python3 -m techdigest scope snapshot      -> prints a token
    (the subagent runs)
    python3 -m techdigest scope check TOKEN   -> exit 0, or 2 naming what changed

The token is a fingerprint of everything the subagent must not touch: tracked files (diff and
status), untracked files, HEAD, and the build files the renderer trusts (candidates, picks, the
item list, 🔍 requests). It lives only in the calling session's context, which the subagent can't
reach, so the subagent can't rewrite the evidence too. Its own output folders are left out.
A token covers one subagent run: `cards` rewrites build/cards.json, so take a new snapshot after it
before sending the reader back for a retry. Finder's .DS_Store files are ignored.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

PROTECTED_BUILD = ("build/candidates.json", "build/picks.json", "build/reads/items.json",
                   "build/dig.json", "build/fetch-report.json", "build/reads/index.json",
                   "build/cards.json")
OUTPUT_DIRS = ("build/cards/", "backlog/triage/")


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True).stdout


def _h(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def _is_finder_file(p: Path) -> bool:
    return p.name == ".DS_Store" and p.is_file() and not p.is_symlink()


def _path_sig(p: Path) -> str:
    if p.is_symlink():
        return "symlink"
    if p.is_file():
        return _h(p.read_bytes())
    if p.exists():
        return "dir"
    return "-"


def _walk_entries(directory: Path, repo: Path, skip_files: set[str],
                  skip_dirs: set[str], parts: list[bytes]) -> None:
    for entry in sorted(directory.iterdir(), key=lambda p: p.name):
        if _is_finder_file(entry):
            continue
        rel = entry.relative_to(repo).as_posix()
        if entry.is_symlink():
            if rel not in skip_files:
                parts.append(rel.encode() + b"\0symlink\0")
        elif entry.is_dir():
            if rel not in skip_dirs:
                _walk_entries(entry, repo, skip_files, skip_dirs, parts)
        elif rel not in skip_files:
            parts.append(rel.encode() + b"\0" + _path_sig(entry).encode() + b"\0")


def _tree_sig(base: Path, repo: Path, skip_files: set[str] | None = None,
              skip_dirs: set[str] | None = None) -> str:
    if base.is_symlink() or not base.exists() or not base.is_dir():
        return _path_sig(base)
    parts: list[bytes] = []
    _walk_entries(base, repo, skip_files or set(), skip_dirs or set(), parts)
    return _h(b"".join(parts)) if parts else "-"


def components(repo: Path) -> dict[str, str]:
    repo = Path(repo)
    untracked = [p for p in _git(repo, "ls-files", "--others", "--exclude-standard", "-z").split(b"\0") if p]
    untracked = [p for p in untracked if not p.decode().startswith(OUTPUT_DIRS)
                 and not _is_finder_file(repo / p.decode())]
    blob = b"".join(p + b"\0" + _path_sig(repo / p.decode()).encode() + b"\0" for p in sorted(untracked))
    out = {
        "head": _git(repo, "rev-parse", "HEAD").decode().strip()[:12],
        "tracked": _h(_git(repo, "diff", "HEAD", "--binary")),
        "untracked": _h(blob),
    }
    for rel in PROTECTED_BUILD:
        out[rel] = _path_sig(repo / rel)
    out["build/other"] = _tree_sig(repo / "build", repo, skip_files=set(PROTECTED_BUILD),
                                   skip_dirs={"build/cards"})
    out["backlog/raw"] = _tree_sig(repo / "backlog/raw", repo)
    return out


def snapshot(repo: Path) -> str:
    return ",".join(f"{k}={v}" for k, v in components(repo).items())


def check(repo: Path, token: str) -> list[str]:
    """Names of the components that changed since `token`; empty means untouched."""
    before = dict(part.split("=", 1) for part in token.split(",") if "=" in part)
    now = components(repo)
    return sorted(k for k in set(before) | set(now) if before.get(k) != now.get(k))
