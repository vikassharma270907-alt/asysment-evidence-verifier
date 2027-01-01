"""Offline unit tests for the isolated bonus_sourcing/source.py CLI."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bonus_sourcing"))

import source  # noqa: E402


class TestBonusSourcingIsolated(unittest.TestCase):
    def test_refuses_vague_jd_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            jd = Path(tmp) / "vague.md"
            jd.write_text("Looking for a passionate rockstar ninja to build cool stuff fast!\n", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                rc = source.main(["--jd", str(jd), "--offline-fixture", str(ROOT / "bonus_sourcing/sample_fixture.json")])
            self.assertEqual(rc, 2)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["status"], "refused")

    def test_offline_fixture_ranks_non_forks_and_respects_denylist_and_redact(self):
        with tempfile.TemporaryDirectory() as tmp:
            jd = Path(tmp) / "jd.md"
            jd.write_text(
                "# Backend Intern\n"
                "## Must Have\n"
                "- Python and SQLite experience\n"
                "- Suite using pytest\n"
                "## Nice to Have\n"
                "- Docker container builds\n",
                encoding="utf-8",
            )
            deny = Path(tmp) / "deny.txt"
            deny.write_text("# exclude\nblocked-user\n", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                rc = source.main([
                    "--jd", str(jd),
                    "--offline-fixture", str(ROOT / "bonus_sourcing/sample_fixture.json"),
                    "--denylist", str(deny),
                    "--redact",
                ])
            self.assertEqual(rc, 0)
            data = json.loads(out.getvalue())
            self.assertTrue(data["isolated_from_docker"])
            self.assertEqual(data["mode"], "offline_fixture")
            cands = data["candidates"]
            self.assertEqual(len(cands), 2)
            # Strong Python/SQLite/pytest/Docker candidate ranks first, redacted.
            self.assertTrue(cands[0]["candidate"].startswith("candidate_"))
            self.assertEqual(cands[0]["profile_url"], "redacted")
            self.assertEqual(cands[0]["score_pct"], 100.0)
            self.assertEqual(cands[0]["non_fork_repos_checked"], 1)  # fork ignored

    def test_dockerignore_excludes_bonus_sourcing(self):
        ignore_lines = {ln.strip() for ln in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()}
        self.assertIn("bonus_sourcing", ignore_lines)
        self.assertIn("tests", ignore_lines)

    def test_core_modules_do_not_import_bonus_sourcing(self):
        for py in [ROOT / "copilot.py"] + list((ROOT / "verifier").glob("*.py")):
            txt = py.read_text(encoding="utf-8")
            self.assertNotIn("bonus_sourcing", txt, f"{py} must stay isolated from bonus_sourcing")

    def test_rate_limit_error_returns_exit_3(self):
        with tempfile.TemporaryDirectory() as tmp:
            jd = Path(tmp) / "jd.md"
            jd.write_text("# Role\n## Requirements\n- Python backend APIs\n- Docker containers\n", encoding="utf-8")
            orig = source.fetch_live_profiles
            try:
                def _boom(*_a, **_kw):
                    raise PermissionError("GitHub API rate limited (HTTP 429)")
                source.fetch_live_profiles = _boom
                err = io.StringIO()
                with redirect_stderr(err):
                    rc = source.main(["--jd", str(jd), "--live"])
                self.assertEqual(rc, 3)
                self.assertEqual(json.loads(err.getvalue())["status"], "rate_limited")
            finally:
                source.fetch_live_profiles = orig

    def test_markdown_min_score_breakdown_and_dry_run_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            jd = Path(tmp) / "jd.md"
            jd.write_text(
                "# Backend Intern\n"
                "## Must Have\n"
                "- Python and SQLite experience\n"
                "- Suite using pytest\n"
                "## Nice to Have\n"
                "- Docker container builds\n",
                encoding="utf-8",
            )
            dry_out = io.StringIO()
            with redirect_stdout(dry_out):
                rc_dry = source.main(["--jd", str(jd), "--dry-run-queries"])
            self.assertEqual(rc_dry, 0)
            dry_data = json.loads(dry_out.getvalue())
            self.assertEqual(dry_data["status"], "dry_run")
            self.assertGreaterEqual(len(dry_data["queries"]), 1)

            md_out = io.StringIO()
            with redirect_stdout(md_out):
                rc_md = source.main([
                    "--jd", str(jd),
                    "--offline-fixture", str(ROOT / "bonus_sourcing/sample_fixture.json"),
                    "--min-score", "80",
                    "--format", "markdown",
                ])
            self.assertEqual(rc_md, 0)
            md_txt = md_out.getvalue()
            self.assertIn("# Candidate Sourcing Report", md_txt)
            self.assertIn("100.0%", md_txt)
            self.assertIn("Must ", md_txt)


if __name__ == "__main__":
    unittest.main()
