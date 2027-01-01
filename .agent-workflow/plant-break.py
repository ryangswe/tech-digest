#!/usr/bin/env python3
"""Plant one temporary break in a disposable worktree, run a test command, and restore the file.

    python3 .agent-workflow/plant-break.py --repo R --file path/to/src.py \
        --find "old" --replace "new" [--timeout 100] [--expect-untracked PATH...] -- <test cmd...>

    python3 .agent-workflow/plant-break.py --repo R --file path/to/src.py \
        --line 42 --replace-line "    raise RuntimeError('REVIEWER-PLANT')" -- <test cmd...>

Copied into the repository by the workflow kit (managed: `workflow-kit sync` updates it).
Enforces the reviewer's break-planting safety rules in code:
- R must be a linked or detached worktree (never the main checkout) and never on main/master.
- R must pass `check.py --trust-checkout` (never runs code from an unattended agent/ or copilot/ PR).
- R's `git status --porcelain` must hold only `--expect-untracked` paths before and after.
- Target file must be tracked, inside R, and not a test, fixture, fake or generated file.
- The edit must change the file; `--find` must match exactly once so edits never silently miss.
- The test command runs in its own process group with a hard timeout; every child is terminated
  before restoring the exact original file bytes in a finally block.

Exit codes:
  0  plant ran and restored cleanly (read RESULT: CAUGHT | NOT CAUGHT | INCONCLUSIVE)
  2  precondition failed before planting (nothing modified)
  3  cleanup check failed (worktree holds unexpected changes after restore)
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

DEFAULT_BRANCHES = ("main", "master")
TEST_OR_GENERATED = re.compile(
    r"(^|/)(tests?|__tests__|fixtures?|fakes?|mocks?|generated|dist|build)/"
    r"|\.(test|spec)\.[^/]+$|_test\.[^/]+$|(^|/)test_[^/]+$"
)
KILL_WAIT = 5


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30,
    )


def _porcelain_paths(repo: Path) -> set[str]:
    out = _git(repo, "status", "--porcelain=v1", "-z")
    if out.returncode != 0:
        raise RuntimeError(f"git status failed: {out.stderr.strip()}")
    paths: set[str] = set()
    entries = out.stdout.split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        if len(entry) >= 4:
            status, path = entry[:2], entry[3:]
            paths.add(path.rstrip("/"))
            if "R" in status or "C" in status:
                i += 1
        i += 1
    return paths


def _trust_checkout(repo: Path, pr: str | None) -> tuple[bool, str]:
    check_script = Path(__file__).resolve().parent / "check.py"
    if not check_script.is_file():
        return False, "UNTRUSTED: .agent-workflow/check.py missing beside plant-break.py"
    spec = importlib.util.spec_from_file_location("_aw_check", check_script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.check_trust_checkout(repo, pr=pr)


def _kill_group(proc: subprocess.Popen) -> None:
    if hasattr(os, "killpg"):
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=KILL_WAIT)
                except subprocess.TimeoutExpired:
                    pass
            return
        try:
            proc.wait(timeout=KILL_WAIT)
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        if proc.poll() is None:
            try:
                proc.wait(timeout=KILL_WAIT)
            except subprocess.TimeoutExpired:
                pass
    else:
        proc.terminate()
        try:
            proc.wait(timeout=KILL_WAIT)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=KILL_WAIT)
            except subprocess.TimeoutExpired:
                pass


def _apply_edit(original: bytes, args: argparse.Namespace) -> bytes:
    text = original.decode("utf-8")
    if args.line is not None:
        lines = text.splitlines(keepends=True)
        idx = args.line - 1
        if idx < 0 or idx >= len(lines):
            raise ValueError(f"--line {args.line} out of range (file has {len(lines)} lines)")
        ending = "\r\n" if lines[idx].endswith("\r\n") else ("\n" if lines[idx].endswith("\n") else "")
        lines[idx] = args.replace_line + ending
        new_text = "".join(lines)
    else:
        count = text.count(args.find)
        if count != 1:
            raise ValueError(f"--find matched {count} time(s); must match exactly once")
        new_text = text.replace(args.find, args.replace, 1)
    planted = new_text.encode("utf-8")
    if planted == original:
        raise ValueError("PLANT-NOT-APPLIED: edit produced identical file contents")
    return planted


def _tail(path: Path, n: int = 12) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = [line.rstrip() for line in text.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    return lines[-n:]


def _drop_pyc(target: Path) -> None:
    """Remove cached Python bytecode for `target` so back-to-back same-size/same-second edits
    cannot load stale `.pyc` files from a prior plant."""
    cache = target.parent / "__pycache__"
    if cache.is_dir():
        for pyc in cache.glob(f"{target.stem}.*.pyc"):
            try:
                pyc.unlink()
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", required=True, help="path to disposable linked/detached worktree")
    parser.add_argument("--file", required=True, help="relative path to tracked non-test source file")
    parser.add_argument("--find", help="exact substring to replace (must occur once)")
    parser.add_argument("--replace", help="replacement substring for --find")
    parser.add_argument("--line", type=int, help="1-indexed line number to replace")
    parser.add_argument("--replace-line", help="replacement text for --line")
    parser.add_argument("--timeout", type=float, default=100.0, help="test command timeout in seconds")
    parser.add_argument("--expect-untracked", action="append", default=[],
                        help="expected untracked relative path (repeatable)")
    parser.add_argument("--pr", help="optional PR number to verify via --trust-checkout")
    parser.add_argument("cmd", nargs=argparse.REMAINDER, help="test command after `--`")
    args = parser.parse_args(argv)

    cmd = args.cmd[1:] if args.cmd and args.cmd[0] == "--" else args.cmd
    if not cmd:
        print("REFUSED: provide the test command after `--`", file=sys.stderr)
        return 2
    using_line = args.line is not None
    using_find = args.find is not None
    if using_line == using_find:
        print("REFUSED: provide either --line/--replace-line or --find/--replace", file=sys.stderr)
        return 2
    if using_line and args.replace_line is None:
        print("REFUSED: --line requires --replace-line", file=sys.stderr)
        return 2
    if using_find and args.replace is None:
        print("REFUSED: --find requires --replace", file=sys.stderr)
        return 2

    repo = Path(args.repo).resolve()
    if not repo.is_dir():
        print(f"REFUSED: --repo {repo} does not exist", file=sys.stderr)
        return 2
    # Linked/detached worktrees have a `.git` file pointing to the main repo; the main checkout has a `.git` dir.
    if not (repo / ".git").is_file():
        print("REFUSED: --repo must be a disposable linked/detached worktree, never the main checkout",
              file=sys.stderr)
        return 2
    branch = _git(repo, "branch", "--show-current").stdout.strip()
    if branch in DEFAULT_BRANCHES:
        print(f"REFUSED: worktree is on default branch '{branch}'", file=sys.stderr)
        return 2
    trusted, trust_msg = _trust_checkout(repo, args.pr)
    if not trusted:
        print(f"REFUSED: {trust_msg}", file=sys.stderr)
        return 2

    expected = {p.rstrip("/") for p in args.expect_untracked}
    before = _porcelain_paths(repo)
    unexpected_before = sorted(before - expected)
    if unexpected_before:
        print(f"REFUSED: worktree has unexpected dirty/untracked paths: {', '.join(unexpected_before)}",
              file=sys.stderr)
        return 2

    rel = Path(args.file)
    if rel.is_absolute():
        print("REFUSED: --file must be relative to --repo", file=sys.stderr)
        return 2
    target = (repo / rel).resolve()
    if not (target == repo or str(target).startswith(str(repo) + os.sep)) or not target.is_file():
        print(f"REFUSED: target file not found inside worktree: {args.file}", file=sys.stderr)
        return 2
    rel_posix = target.relative_to(repo).as_posix()
    if TEST_OR_GENERATED.search(rel_posix):
        print(f"REFUSED: never plant breaks in test, fixture or generated files ({rel_posix})",
              file=sys.stderr)
        return 2
    if _git(repo, "ls-files", "--error-unmatch", "--", rel_posix).returncode != 0:
        print(f"REFUSED: target file is not tracked by git ({rel_posix})", file=sys.stderr)
        return 2

    original = target.read_bytes()
    try:
        planted = _apply_edit(original, args)
    except (UnicodeDecodeError, ValueError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2

    managed_sigs = [signal.SIGINT, signal.SIGTERM]
    if hasattr(signal, "SIGHUP"):
        managed_sigs.append(signal.SIGHUP)
    old_handlers = {sig: signal.getsignal(sig) for sig in managed_sigs}

    def _mask_signals() -> None:
        for sig in managed_sigs:
            signal.signal(sig, signal.SIG_IGN)

    def _handle_sigint(_signum, _frame):
        _mask_signals()
        raise KeyboardInterrupt

    def _handle_signal(signum, _frame):
        _mask_signals()
        raise SystemExit(128 + signum)

    log_path: Path | None = None
    proc: subprocess.Popen | None = None
    planted_written = False
    timed_out = False
    code: int | None = None
    try:
        if old_handlers[signal.SIGINT] != signal.SIG_IGN:
            signal.signal(signal.SIGINT, _handle_sigint)
        signal.signal(signal.SIGTERM, _handle_signal)
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, _handle_signal)

        with tempfile.NamedTemporaryFile(prefix="plant-break-", suffix=".log", delete=False) as tf:
            log_path = Path(tf.name)

        try:
            planted_written = True
            target.write_bytes(planted)
            _drop_pyc(target)
            if _git(repo, "diff", "--quiet", "--", rel_posix).returncode == 0:
                print("REFUSED: PLANT-NOT-APPLIED (git diff saw no change)", file=sys.stderr)
                return 2
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            with open(log_path, "wb") as out:
                proc = subprocess.Popen(
                    cmd, cwd=repo, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                    env=env, start_new_session=hasattr(os, "killpg"),
                )
                try:
                    code = proc.wait(timeout=max(args.timeout, 0.1))
                except subprocess.TimeoutExpired:
                    timed_out = True
        finally:
            _mask_signals()
            try:
                if proc is not None:
                    _kill_group(proc)
            finally:
                if planted_written:
                    target.write_bytes(original)
                    _drop_pyc(target)

        tail = _tail(log_path)
    finally:
        try:
            if log_path is not None:
                log_path.unlink(missing_ok=True)
        finally:
            for sig, handler in old_handlers.items():
                signal.signal(sig, handler if handler is not None else signal.SIG_DFL)

    diff_clean = _git(repo, "diff", "--quiet", "--", rel_posix).returncode == 0
    after = _porcelain_paths(repo)
    unexpected_after = sorted(after - expected)

    print(f"PLANT: {rel_posix} (applied and verified)")
    if timed_out:
        print(f"RESULT: INCONCLUSIVE (timed out after {args.timeout:g}s)")
    elif code == 0:
        print("RESULT: NOT CAUGHT (exit 0)")
    else:
        print(f"RESULT: CAUGHT (exit {code})")
        for line in tail:
            print(f"  {line}")

    if not diff_clean or unexpected_after:
        print(f"DIRTY AFTER RESTORE: {', '.join(unexpected_after or [rel_posix])}", file=sys.stderr)
        return 3
    print(f"CLEANUP: restored {rel_posix}, worktree clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
