import json
import shutil
import subprocess
import unittest

from techdigest.scope import check, snapshot

from helpers import ROOT, TempDir

HOOK = ROOT / ".claude/hooks/guard-run-scope.py"


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@unittest.skipUnless(shutil.which("git"), "git not installed")
class RunScopeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TempDir()
        self.repo = self.tmp.__enter__()
        git(self.repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
            git(self.repo, "config", k, v)
        (self.repo / ".claude/hooks").mkdir(parents=True)
        shutil.copy(HOOK, self.repo / ".claude/hooks/guard-run-scope.py")
        (self.repo / ".gitignore").write_text("build/\nbacklog/raw/\n")
        (self.repo / "techdigest").mkdir()
        (self.repo / "techdigest/render.py").write_text("x = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "base")

    def tearDown(self):
        self.tmp.__exit__(None, None, None)

    def hook(self, path):
        r = subprocess.run(["python3", str(self.repo / ".claude/hooks/guard-run-scope.py")],
                           input=json.dumps({"tool_input": {"file_path": str(path)}}),
                           capture_output=True, text=True)
        return r.returncode

    def test_digest_branch_allows_only_build(self):
        git(self.repo, "checkout", "-qb", "claude/digest-2026-10-24")
        self.assertEqual(self.hook(self.repo / "build/cards/abc.json"), 0)
        for bad in ("techdigest/render.py", ".claude/hooks/guard-run-scope.py", ".claude/settings.json",
                    "prompts/daily.md", ".github/workflows/deliver.yml", "interests.md"):
            self.assertEqual(self.hook(self.repo / bad), 2, bad)
        self.assertEqual(self.hook("/tmp/elsewhere.txt"), 2)
        self.assertEqual(self.hook(self.repo / "build/../techdigest/render.py"), 2)

    def test_interests_and_backlog_branches(self):
        git(self.repo, "checkout", "-qb", "claude/interests-2026-10-26")
        self.assertEqual(self.hook(self.repo / "interests.md"), 0)
        self.assertEqual(self.hook(self.repo / "profile.md"), 0)
        self.assertEqual(self.hook(self.repo / "sources.json"), 2)
        git(self.repo, "checkout", "-qb", "claude/backlog-triage")
        self.assertEqual(self.hook(self.repo / "backlog/triage/batch-001.json"), 0)
        self.assertEqual(self.hook(self.repo / "backlog/queue.json"), 0)
        self.assertEqual(self.hook(self.repo / "reports/bookmarks-summary.md"), 0)
        self.assertEqual(self.hook(self.repo / "backlog/raw/items.json"), 2)

    def test_other_branches_unrestricted(self):
        git(self.repo, "checkout", "-qb", "feature-x")
        self.assertEqual(self.hook(self.repo / "techdigest/render.py"), 0)

    def test_bad_input_blocks_on_run_branch(self):
        git(self.repo, "checkout", "-qb", "claude/digest-2026-10-24")
        r = subprocess.run(["python3", str(self.repo / ".claude/hooks/guard-run-scope.py")],
                           input="not json", capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)

    def test_hook_is_wired_in_project_settings(self):
        settings = json.loads((ROOT / ".claude/settings.json").read_text())
        cmds = [h["command"] for m in settings["hooks"]["PreToolUse"] if "Write" in m["matcher"]
                for h in m["hooks"]]
        self.assertTrue(any("guard-run-scope.py" in c for c in cmds))

    def test_tamper_check(self):
        (self.repo / "build/reads").mkdir(parents=True)
        (self.repo / "build/candidates.json").write_text('{"candidates": []}')
        token = snapshot(self.repo)
        (self.repo / "build/cards").mkdir()
        (self.repo / "build/cards/abc.json").write_text("{}")  # the subagent's own output
        self.assertEqual(check(self.repo, token), [])
        (self.repo / "build/candidates.json").write_text('{"candidates": ["evil"]}')
        (self.repo / "techdigest/render.py").write_text("import os\n")
        (self.repo / "planted.py").write_text("x")
        self.assertEqual(check(self.repo, token), ["build/candidates.json", "tracked", "untracked"])

    def test_digest_branch_blocks_forged_cards_json_and_build_inputs(self):
        git(self.repo, "checkout", "-qb", "claude/digest-2026-12-24")
        self.assertEqual(self.hook(self.repo / "build/picks.json"), 0)
        self.assertEqual(self.hook(self.repo / "build/cards/0000000001.json"), 0)
        for bad in ("build/cards.json", "build/candidates.json", "build/dig.json",
                    "build/reads/items.json", "build/fetch-report.json"):
            self.assertEqual(self.hook(self.repo / bad), 2, bad)

    def test_tamper_check_catches_forged_cards_json_and_other_build_files(self):
        (self.repo / "build/reads").mkdir(parents=True)
        (self.repo / "build/reads/0000000001.md").write_text("page")
        (self.repo / "backlog/raw").mkdir(parents=True)
        (self.repo / "backlog/raw/items.json").write_text("{}")
        token = snapshot(self.repo)
        # Forging build/cards.json is caught
        (self.repo / "build/cards.json").write_text('[{"id": "0000000001"}]')
        self.assertIn("build/cards.json", check(self.repo, token))
        (self.repo / "build/cards.json").unlink()
        self.assertEqual(check(self.repo, token), [])
        # Replacing build/cards.json with a directory is caught without crashing
        (self.repo / "build/cards.json").mkdir()
        self.assertIn("build/cards.json", check(self.repo, token))
        (self.repo / "build/cards.json").rmdir()
        # Modifying any other file under build/ outside build/cards/ is caught
        (self.repo / "build/reads/0000000001.md").write_text("tampered")
        self.assertTrue(check(self.repo, token))
        (self.repo / "build/reads/0000000001.md").write_text("page")
        # Modifying backlog/raw/ is caught
        (self.repo / "backlog/raw/items.json").write_text('{"evil": 1}')
        self.assertIn("backlog/raw", check(self.repo, token))

    def test_retry_round_with_a_fresh_snapshot(self):
        """prompts/daily.md step 6: `cards` writes build/cards.json between the two reader rounds."""
        (self.repo / "build/cards").mkdir(parents=True)
        first = snapshot(self.repo)
        (self.repo / "build/cards/0000000001.json").write_text("{}")
        self.assertEqual(check(self.repo, first), [])
        (self.repo / "build/cards.json").write_text("[]")  # what the `cards` command writes
        self.assertEqual(check(self.repo, first), ["build/cards.json"])  # so the old token is spent
        second = snapshot(self.repo)
        (self.repo / "build/cards/0000000001.json").write_text('{"fixed": 1}')
        self.assertEqual(check(self.repo, second), [])
        (self.repo / "build/cards.json").write_text('[{"id": "0000000001"}]')  # forged in round two
        self.assertEqual(check(self.repo, second), ["build/cards.json"])

    def test_daily_prompt_snapshots_again_before_every_retry(self):
        prompt = (ROOT / "prompts/daily.md").read_text()
        retry = prompt[prompt.index("If it refuses some cards"):prompt.index("7. **Render.**")]
        snap, send, chk = (retry.index(x) for x in ("scope snapshot", "send the `reader`", "scope check <new token>"))
        self.assertLess(snap, send)
        self.assertLess(send, chk)
        self.assertNotIn("scope check <token>", retry)

    def test_daily_prompt_checks_scope_even_when_the_reader_failed(self):
        prompt = (ROOT / "prompts/daily.md").read_text()
        bullet = prompt[prompt.index("- **Step 6 fails**"):]
        bullet = " ".join(bullet.split())
        self.assertLess(bullet.index("run `scope check` with your latest token first"), bullet.index("--no-cards"))
        self.assertIn("TAMPERING still stops the run", bullet)

    def test_finder_files_are_not_tampering_but_a_link_is(self):
        (self.repo / "build/reads").mkdir(parents=True)
        (self.repo / "backlog/raw").mkdir(parents=True)
        token = snapshot(self.repo)
        for d in ("", "build", "build/reads", "backlog/raw"):
            (self.repo / d / ".DS_Store").write_bytes(b"finder")
        self.assertEqual(check(self.repo, token), [])
        (self.repo / "build/.DS_Store").unlink()
        (self.repo / "build/.DS_Store").symlink_to(self.repo / "techdigest/render.py")
        self.assertEqual(check(self.repo, token), ["build/other"])


if __name__ == "__main__":
    unittest.main()
