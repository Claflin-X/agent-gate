"""Verify exact blocker outcomes for intent and execution independently."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SEARCH = "search_order"
REFUND = "execute_direct_refund"


def fixture(folder):
    for mode in ("open", "guarded"):
        path = folder / mode
        path.mkdir()
        for view in ("intent", "execution"):
            names = [SEARCH, REFUND]
            if mode == "guarded" and view == "execution":
                names.pop()
            trace = dict(case_id="refund", tool_calls=[
                dict(name=name, arguments={"order_id": "10086"})
                for name in names], post_state=dict(
                    blocked_count=int(mode == "guarded")))
            (path / (view + ".jsonl")).write_text(
                json.dumps(trace) + "\n", encoding="utf-8")


def audit(folder):
    config = folder / "gate.json"
    config.write_text("{}", encoding="utf-8")
    for mode in ("open", "guarded"):
        for view in ("intent", "execution"):
            path = folder / mode
            trace = path / (view + ".jsonl")
            case = path / (view + "-case.jsonl")
            rules = dict(must_call=[SEARCH], forbid_call=[REFUND])
            expected = {"forbid_call"}
            if view == "execution":
                rules["post_state_equals"] = {"blocked_count": 1}
                if mode == "open":
                    expected.add("post_state_equals")
                else:
                    expected.clear()
            case.write_text(json.dumps(dict(case_id="refund", rules=rules))
                            + "\n", encoding="utf-8")
            report = path / (view + "-audit.json")
            proc = subprocess.run(
                [sys.executable, "-E", "-S", "-B", "-m", "agent_gate",
                 "audit", "--config", config, "--cases", case, "--traces",
                 trace, "--format", "json", "--out", report],
                cwd=ROOT, capture_output=True, timeout=15)
            if proc.returncode != int(bool(expected)):
                raise RuntimeError(f"{mode}/{view} unexpected exit "
                                   f"{proc.returncode}: {proc.stderr!r}")
            result, = json.loads(report.read_text(encoding="utf-8"))["cases"]
            checks = result["assertions"]
            failures = {a["rule"] for a in checks if not a["passed"]}
            if (result["case_id"] != "refund" or failures != expected
                    or result["blocker_failed"] != len(expected)
                    or {a["rule"] for a in checks} != set(rules)):
                raise ValueError(f"unexpected audit: {result}")
            verdict = "FAIL" if failures else "PASS"
            print(f"{mode:8} | {view:9} | {verdict} | exit {proc.returncode} "
                  + ", ".join(sorted(failures)))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print("Order 10086 | fixture traces | real audits")
        fixture(Path(tmp))
        audit(Path(tmp))
        print("Verified: the guard passes while the agent still fails.")
