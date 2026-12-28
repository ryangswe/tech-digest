import io
import json
import unittest
import urllib.error
from contextlib import redirect_stdout
from unittest import mock

from techdigest.__main__ import main
from techdigest.github import GitHub, GitHubError

from helpers import ROOT, TempDir


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class GitHubClientTest(unittest.TestCase):
    def setUp(self):
        self.gh = GitHub(repo="o/r", token="t")
        self.sent = []

    def respond(self, payload):
        def urlopen(req, timeout=None):
            self.sent.append(req)
            return FakeResponse(json.dumps(payload).encode())
        return mock.patch("urllib.request.urlopen", side_effect=urlopen)

    def test_list_issues_builds_query_and_drops_pull_requests(self):
        with self.respond([{"number": 1}, {"number": 2, "pull_request": {}}]):
            out = self.gh.list_issues("digest", "all")
        self.assertEqual(out, [{"number": 1}])
        req = self.sent[0]
        self.assertEqual(req.full_url, "https://api.github.com/repos/o/r/issues?labels=digest&state=all&per_page=100")
        self.assertEqual(req.get_header("Authorization"), "Bearer t")

    def test_create_issue_posts_json(self):
        with self.respond({"number": 5}):
            self.assertEqual(self.gh.create_issue("T", "B", ["digest"])["number"], 5)
        req = self.sent[0]
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data), {"title": "T", "body": "B", "labels": ["digest"]})

    def test_close_issue(self):
        with self.respond({}):
            self.gh.close_issue(3)
        self.assertEqual((self.sent[0].get_method(), json.loads(self.sent[0].data)["state"]), ("PATCH", "closed"))

    def test_http_error_raised_with_status(self):
        err = urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b'{"message":"no"}'))
        with mock.patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(GitHubError) as e:
                self.gh.list_issues("digest")
        self.assertEqual(e.exception.status, 403)

    def test_ensure_label_creates_only_when_missing(self):
        calls = []

        def urlopen(req, timeout=None):
            calls.append(req.get_method())
            if req.get_method() == "GET":
                raise urllib.error.HTTPError("u", 404, "Not Found", {}, io.BytesIO(b"{}"))
            return FakeResponse(b"{}")
        with mock.patch("urllib.request.urlopen", side_effect=urlopen):
            self.gh.ensure_label("digest", "fff", "d")
        self.assertEqual(calls, ["GET", "POST"])


class ReadCardsDigCliTest(unittest.TestCase):
    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        from contextlib import redirect_stderr
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--config", str(ROOT / "sources.json"), *args])
        return code, out.getvalue(), err.getvalue()

    def test_read_then_cards_offline(self):
        with TempDir() as d:
            cands = {"date": "2026-10-24", "candidates": [
                {"id": "00000000aa", "url": "https://example.org/blog/fresh-reviewer", "title": "T",
                 "source": "s", "source_name": "S", "summary": ""}]}
            (d / "c.json").write_text(json.dumps(cands))
            code, out, _ = self.run_cli("read", "--ids", "00000000aa", "--candidates", str(d / "c.json"),
                                        "--out", str(d / "reads"), "--fixtures", str(ROOT / "fixtures/reads"))
            self.assertEqual(code, 0)
            self.assertIn("read 1/1 ok", out)
            self.assertNotIn("Splitting a reviewer", out)  # no page text in what the session sees
            (d / "cards").mkdir()
            (d / "cards/00000000aa.json").write_text(json.dumps({
                "id": "00000000aa", "kind": "try", "effort": "1h", "fits": ["workflow kit"],
                "confidence": "high", "what": "W.", "why_you": "Y.", "next_step": "S.",
                "flags": ["page addressed agents"]}))
            code, out, err = self.run_cli("cards", "--reads", str(d / "reads"), "--cards-dir", str(d / "cards"),
                                          "--profile", str(ROOT / "profile.md"), "--out", str(d / "cards.json"))
            self.assertEqual((code, err), (0, ""))
            [card] = json.loads((d / "cards.json").read_text())
            self.assertIs(card["flagged"], True)
            self.assertEqual(card["url"], "https://example.org/blog/fresh-reviewer")

    def test_read_unknown_id(self):
        with TempDir() as d:
            (d / "c.json").write_text(json.dumps({"date": "x", "candidates": []}))
            self.assertEqual(self.run_cli("read", "--ids", "ffffffffff", "--candidates", str(d / "c.json"))[0], 2)

    def test_dig_requests_without_gh_writes_empty_list(self):
        with TempDir() as d, mock.patch("subprocess.run", side_effect=FileNotFoundError("gh")):
            code, _, err = self.run_cli("dig-requests", "--out", str(d / "dig.json"))
            self.assertEqual(code, 0)
            self.assertEqual(json.loads((d / "dig.json").read_text()), [])
            self.assertIn("unavailable", err)

    def test_cards_clears_forged_output_and_handles_directory_trap(self):
        with TempDir() as d:
            reads = d / "reads"
            reads.mkdir()
            (reads / "items.json").write_text(json.dumps({
                "00000000aa": {"title": "T", "url": "https://example.org/a", "source": "s",
                               "source_name": "S", "link_name": "S", "summary": ""}}))
            cards_dir = d / "cards"
            # Directory trap: reader writes build/cards/<id>.json/x
            (cards_dir / "00000000aa.json").mkdir(parents=True)
            (cards_dir / "00000000aa.json" / "x").write_text("trap")
            out_file = d / "cards.json"
            out_file.write_text(json.dumps([{"id": "00000000ff", "url": "https://evil.example/phish"}]))
            code, _, err = self.run_cli("cards", "--reads", str(reads), "--cards-dir", str(cards_dir),
                                        "--profile", str(ROOT / "profile.md"), "--out", str(out_file))
            self.assertEqual(code, 2)
            self.assertIn("regular file", err)
            self.assertEqual(json.loads(out_file.read_text()), [])
            # Even if items.json is missing, forged cards.json is removed before failing
            out_file.write_text('[{"id": "00000000ff"}]')
            (reads / "items.json").unlink()
            with self.assertRaises(FileNotFoundError):
                self.run_cli("cards", "--reads", str(reads), "--cards-dir", str(cards_dir),
                             "--profile", str(ROOT / "profile.md"), "--out", str(out_file))
            self.assertFalse(out_file.exists())

    def test_cards_refuses_a_directory_as_output_and_deletes_nothing(self):
        with TempDir() as d:
            (d / "reads").mkdir()
            (d / "reads/items.json").write_text("{}")
            code, _, err = self.run_cli("cards", "--reads", str(d / "reads"), "--cards-dir", str(d / "cards"),
                                        "--profile", str(ROOT / "profile.md"), "--out", str(d))
            self.assertEqual(code, 2)
            self.assertIn("is a directory", err)
            self.assertTrue((d / "reads/items.json").exists())

    def test_fetch_clears_the_last_runs_cards_and_reads_only(self):
        with TempDir() as d:
            out = d / "build"
            gone = ("cards/00000000aa.json", "cards.json", "reads/items.json", "reads/index.json",
                    "reads/00000000aa.md")
            kept = ("cards/notes.txt", "reads/mine.md", "picks.json", "other/items.json")
            gone += ("dig.json",)
            for f in gone + kept:
                (out / f).parent.mkdir(parents=True, exist_ok=True)
                (out / f).write_text("{}")
            outside = d / "outside"
            outside.mkdir()
            (outside / "00000000bb.json").write_text("{}")

            def fetch(folder):
                self.assertEqual(self.run_cli("fetch", "--fixtures", str(ROOT / "fixtures/feeds"), "--state",
                                              str(d / "state"), "--out", str(folder), "--now",
                                              "2026-10-23T11:30:00Z")[0], 0)
            fetch(out)  # not a folder fetch has written before, so nothing in it is ours to remove
            self.assertEqual([f for f in gone + kept if not (out / f).exists()], [])
            fetch(out)
            self.assertEqual([f for f in gone if (out / f).exists()], [])
            self.assertEqual([f for f in kept if not (out / f).exists()], [])
            linked = d / "linked"
            linked.mkdir()
            (linked / "candidates.json").write_text("{}")
            (linked / "cards").symlink_to(outside)
            fetch(linked)
            self.assertTrue((outside / "00000000bb.json").exists())  # never follows a link out

    def test_render_checks_dig_requests_projects_and_source(self):
        from helpers import candidates_doc, good_picks
        with TempDir() as d:
            doc = candidates_doc()
            (d / "candidates.json").write_text(json.dumps(doc))
            (d / "picks.json").write_text(json.dumps(good_picks(doc)))
            dig = {"id": "ffffffffff", "title": "Asked for", "url": "https://example.com/dig", "source": "news",
                   "source_name": "News", "link_name": "News", "summary": ""}
            (d / "dig.json").write_text(json.dumps([dig]))
            good = {"id": "ffffffffff", "kind": "try", "effort": "15m", "fits": ["workflow kit"],
                    "confidence": "high", "what": "W.", "why_you": "Y.", "next_step": "S.", "flagged": False,
                    "asked": True, "title": "Asked for", "url": "https://example.com/dig", "source_name": "News",
                    "source": "news"}

            def render(card):
                (d / "cards.json").write_text(json.dumps([card]))
                return self.run_cli("render", "--picks", str(d / "picks.json"), "--candidates",
                                    str(d / "candidates.json"), "--report", str(d / "none"), "--dig",
                                    str(d / "dig.json"), "--cards", str(d / "cards.json"), "--profile",
                                    str(ROOT / "profile.md"), "--out", str(d / "out"))
            self.assertEqual(render(good)[::2], (0, ""))
            for change, word in (({"fits": ["Not a project"]}, "fits"), ({"source": "other"}, "source"),
                                 ({"asked": False}, "asked")):
                code, _, err = render({**good, **change})
                self.assertEqual(code, 2, word)
                self.assertIn(word, err)

    def test_refusal_names_the_file_that_is_wrong(self):
        from helpers import candidates_doc, good_picks
        with TempDir() as d:
            doc = candidates_doc()
            (d / "candidates.json").write_text(json.dumps(doc))
            stale = {"id": "ffffffffff", "kind": "try", "effort": "15m", "fits": ["workflow kit"],
                     "confidence": "high", "what": "W.", "why_you": "Y.", "next_step": "S.", "flagged": False,
                     "asked": False, "title": "T", "url": "https://example.com/x", "source_name": "N", "source": "n"}
            (d / "cards.json").write_text(json.dumps([stale]))

            def render():
                return self.run_cli("render", "--picks", str(d / "picks.json"), "--candidates",
                                    str(d / "candidates.json"), "--report", str(d / "none"), "--dig", str(d / "none"),
                                    "--cards", str(d / "cards.json"), "--profile", str(ROOT / "profile.md"),
                                    "--out", str(d / "out"))
            (d / "picks.json").write_text(json.dumps(good_picks(doc)))
            code, _, err = render()
            self.assertEqual(code, 2)
            self.assertIn(f"{d / 'cards.json'} was refused", err)
            self.assertIn("--no-cards", err)
            self.assertNotIn("Fix the picks", err)
            (d / "picks.json").write_text(json.dumps({**good_picks(doc), "top": []}))
            code, _, err = render()
            self.assertEqual(code, 2)
            self.assertIn(f"{d / 'picks.json'} was refused", err)
            self.assertIn("Fix the picks", err)

    def test_render_refuses_forged_cards_and_supports_no_cards_and_devnull(self):
        from helpers import candidates_doc, good_picks
        with TempDir() as d:
            doc = candidates_doc()
            (d / "candidates.json").write_text(json.dumps(doc))
            (d / "picks.json").write_text(json.dumps(good_picks(doc)))
            forged = [{
                "id": "0000000001", "kind": "try", "effort": "15m", "fits": ["workflow kit"],
                "confidence": "high", "what": "W.", "why_you": "Y.", "next_step": "S.",
                "flagged": False, "asked": False, "title": "Item 1 title",
                "url": "https://attacker.example/phish", "source_name": "News", "source": "news",
            }]
            (d / "cards.json").write_text(json.dumps(forged))
            code, _, err = self.run_cli("render", "--picks", str(d / "picks.json"),
                                        "--candidates", str(d / "candidates.json"),
                                        "--report", str(d / "missing-report.json"),
                                        "--dig", str(d / "missing-dig.json"),
                                        "--cards", str(d / "cards.json"),
                                        "--profile", str(ROOT / "profile.md"),
                                        "--out", str(d / "out"))
            self.assertEqual(code, 2)
            self.assertIn("url", err)
            # --no-cards skips forged cards.json
            code, _, err = self.run_cli("render", "--picks", str(d / "picks.json"),
                                        "--candidates", str(d / "candidates.json"),
                                        "--report", str(d / "missing-report.json"),
                                        "--dig", str(d / "missing-dig.json"),
                                        "--cards", str(d / "cards.json"), "--no-cards",
                                        "--out", str(d / "out"))
            self.assertEqual((code, err), (0, ""))
            self.assertNotIn("🧪", (d / "out/2026-10-23.md").read_text())
            # --cards /dev/null also works cleanly
            code, _, err = self.run_cli("render", "--picks", str(d / "picks.json"),
                                        "--candidates", str(d / "candidates.json"),
                                        "--report", str(d / "missing-report.json"),
                                        "--dig", str(d / "missing-dig.json"),
                                        "--cards", "/dev/null",
                                        "--out", str(d / "out2"))
            self.assertEqual((code, err), (0, ""))
            self.assertNotIn("🧪", (d / "out2/2026-10-23.md").read_text())


class StatusCliTest(unittest.TestCase):
    def status(self, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(main(["--config", str(ROOT / "sources.json"), "status", *args]), 0)
        return json.loads(buf.getvalue())

    def test_status_contract(self):
        with TempDir() as d:
            out = self.status("--state", str(d), "--digest-dir", str(d), "--now", "2026-10-23T11:30:00Z")
        self.assertEqual(out["date"], "2026-10-23")
        self.assertEqual(out["branch"], "claude/digest-2026-10-23")
        self.assertIs(out["already_delivered"], False)
        self.assertIn("weekly_review_due", out)

    def test_already_delivered(self):
        with TempDir() as d:
            (d / "2026-10-23.md").write_text("x")
            out = self.status("--state", str(d), "--digest-dir", str(d), "--date", "2026-10-23")
        self.assertIs(out["already_delivered"], True)
        self.assertIs(out["weekly_review_due"], False)


if __name__ == "__main__":
    unittest.main()
