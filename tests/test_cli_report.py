import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from agent_gate.assertions import evaluate
from agent_gate.config import normalize_trace
from agent_gate.report import diff_failed, diff_reports, make_report, render

ROOT = Path(__file__).resolve().parents[1]


def row(case, rule, passed=True, severity="blocker"):
    return {"case_id": case, "passed": passed or severity == "diagnostic", "blocker_failed": int(not passed and severity == "blocker"), "diagnostic_failed": int(not passed and severity == "diagnostic"), "assertions": [{"rule": rule, "passed": passed, "severity": severity, "expected": {}, "actual": {}, "message": "ok"}]}


def run(*args, cwd=ROOT):
    return subprocess.run([sys.executable, *map(str, args)], cwd=cwd, text=True, encoding="utf-8", capture_output=True)


class ReportTests(unittest.TestCase):
    def test_sort_redact_and_truncate(self):
        cases = {"z": {"case_id": "z", "rules": {"post_state_equals": {"token": "hidden"}, "must_contain": ["x"]}}, "a": {"case_id": "a", "rules": {"max_steps": 0}}}
        traces = {"z": normalize_trace({"case_id": "z", "output": "x" * 300, "post_state": {"token": "hidden"}}), "a": normalize_trace({"case_id": "a"})}
        report = make_report(evaluate(cases, traces), ("token",))
        self.assertEqual([c["case_id"] for c in report["cases"]], ["a", "z"])
        assertions = report["cases"][1]["assertions"]
        self.assertEqual([a["rule"] for a in assertions], ["must_contain", "post_state_equals"])
        self.assertEqual(len(assertions[0]["actual"]), 203)
        self.assertNotIn("hidden", render(report, "json"))
        self.assertIn("[REDACTED]", render(report, "json"))
        self.assertIn("| case_id |", render(report, "md"))

    def test_diff_categories_and_gate(self):
        old = make_report([row("reg", "r"), row("rec", "r", False), row("rem", "r"), row("sev", "r", False, "diagnostic"), row("same", "r")])
        new = make_report([row("reg", "r", False), row("rec", "r"), row("add", "r"), row("sev", "r", False), row("same", "r")])
        diff = diff_reports(old, new)
        self.assertTrue(all(len(v) == 1 for v in diff["changes"].values()))
        self.assertTrue(diff_failed(diff))
        self.assertFalse(diff_failed(diff_reports(make_report([row("x", "r")]), make_report([row("x", "r", False, "diagnostic")]))))
        self.assertTrue(diff_failed(diff_reports(make_report([row("x", "r", False, "diagnostic")]), make_report([row("x", "r", False)]))))

    def test_invalid_report(self):
        from agent_gate.config import InputFormatError
        report = make_report([row("x", "r")])
        report["cases"][0]["blocker_failed"] = 1
        with self.assertRaises(InputFormatError):
            diff_reports(report, report)


class CliTests(unittest.TestCase):
    def test_source_and_zipapp_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            archive = root / "app.pyz"
            packed = run("-m", "agent_gate", "pack", "--out", archive)
            self.assertEqual(packed.returncode, 0, packed.stderr)
            with zipfile.ZipFile(archive) as z:
                names = z.namelist()
                self.assertIn("__main__.py", names)
                self.assertTrue(all(n == "__main__.py" or (n.startswith("agent_gate/") and (n.endswith(".py") or n.endswith("/"))) for n in names))
            outputs = []
            for i, entry in enumerate((("-m", "agent_gate"), (archive,))):
                folder = root / str(i)
                result = run(*entry, "init", "--dir", folder)
                self.assertEqual(result.returncode, 0, result.stderr)
                sample = folder / "traces" / "sample.jsonl"
                before = sample.read_bytes()
                self.assertEqual(run(*entry, "init", "--dir", folder).returncode, 2)
                self.assertEqual(sample.read_bytes(), before)
                audit = ("audit", "--config", folder / "eval.config.json", "--cases", folder / "cases/sample.jsonl", "--traces", sample, "--format", "json")
                base = folder / "base.json"
                first = run(*entry, *audit, "--save-baseline", base)
                self.assertEqual(first.returncode, 0, first.stderr)
                data = [json.loads(line) for line in sample.read_text(encoding="utf-8").splitlines()]
                data[0]["output"] = "regression"
                sample.write_text("\n".join(json.dumps(x) for x in data) + "\n", encoding="utf-8")
                current = folder / "current.json"
                second = run(*entry, *audit, "--out", current)
                self.assertEqual(second.returncode, 1, second.stderr)
                diff = run(*entry, "diff", "--baseline", base, "--current", current, "--format", "json")
                self.assertEqual(diff.returncode, 1, diff.stderr)
                self.assertEqual(len(json.loads(diff.stdout)["changes"]["regressed"]), 1)
                self.assertEqual(run(*entry, "diff", "--baseline", base, "--current", base).returncode, 0)
                self.assertEqual(run(*entry, "diff", "--baseline", base, "--current", sample).returncode, 2)
                self.assertEqual(run(*entry, "audit", "--config", folder / "missing", "--cases", sample, "--traces", sample).returncode, 2)
                outputs.append((first.stdout, current.read_text(encoding="utf-8"), diff.stdout))
                self.assertEqual(run(*entry, "init", "--dir", folder, "--force").returncode, 0)
            self.assertEqual(outputs[0], outputs[1])


if __name__ == "__main__":
    unittest.main()
