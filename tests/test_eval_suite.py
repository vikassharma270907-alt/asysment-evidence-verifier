"""Offline tests for the eval suite and standalone HTML report viewer."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "eval"))
sys.path.insert(0, str(ROOT / "demo_viewer"))

import run_eval  # noqa: E402
import generate_report_html  # noqa: E402
from verifier.scoring import compute_report_digest  # noqa: E402


class TestEvalSuiteAndViewer(unittest.TestCase):
    def test_eval_suite_passes_all_cases_and_safety_gates(self):
        report = run_eval.run_evaluation()
        self.assertGreaterEqual(report["total_cases"], 30)
        self.assertEqual(report["false_accepts"], 0, f"False accepts: {report}")
        self.assertEqual(report["false_rejects"], 0, f"False rejects: {report}")
        self.assertEqual(report["injection_recall"], 1.0)
        self.assertEqual(report["injection_precision"], 1.0)
        self.assertTrue(report["presentation_invariance"]["identical"])
        self.assertTrue(report["safety_gates_ok"], f"Failed cases: {[c for c in report['cases'] if not c['passed']]}")
        self.assertEqual(report["passed_cases"], report["total_cases"])

    def test_dockerignore_isolates_eval_and_demo_viewer(self):
        ignore_lines = {ln.strip() for ln in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()}
        self.assertIn("eval", ignore_lines)
        self.assertIn("demo_viewer", ignore_lines)
        self.assertIn("bonus_sourcing", ignore_lines)

    def test_html_viewer_escapes_script_injection(self):
        rep = {
            "verdict": "Inconclusive",
            "summary": "</script><script>alert(1)</script>",
            "projects": [],
            "skills": {},
            "job_fit": [],
            "heuristics": [],
        }
        rep["integrity"] = {"algorithm": "sha256", "digest": compute_report_digest(rep)}
        page = generate_report_html.build_html(rep, title="<Bad> Title")
        self.assertIn("&lt;Bad&gt; Title", page)
        self.assertNotIn("</script><script>alert(1)</script>", page)
        self.assertIn("SHA-256 valid", page)


if __name__ == "__main__":
    unittest.main()
