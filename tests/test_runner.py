import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import URLError
import zipfile

from agent_gate.cli import main


SECRET = "dummy-credential-987"
STUB = r"""
import json, os, sys, time
req = json.load(sys.stdin)
assert set(req) == {"case_id", "input", "stubs"}
name = req["case_id"]
with open("calls", "a") as log:
    print(name, file=log)
token = os.getenv("STUB_VAR", "")
print(token + "stderr-only" + "x"*400, file=sys.stderr)
if name == "slow": time.sleep(4)
if name == "exit": sys.exit(7)
if name == "bad": print("garbage")
elif name == "dup": print('{"a":1,"a":2}')
elif name == "nan": print('{"a":NaN}')
elif name == "array": print("[]")
elif name == "wrong": print('{"case_id":"other"}')
elif name == "shape": print('{"output":1}')
else: print(json.dumps({"output": req["input"] or "hello", "echo": req["stubs"], "var":token}))
"""


def case(name, expected="hello", **extra):
    return dict(case_id=name, rules={"must_contain": [expected]}, **extra)


class Handler(BaseHTTPRequestHandler):
    def do_PUT(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        auth = self.headers.get("Authorization")
        self.server.calls.append((req, auth, self.headers.get("Content-Type")))
        name = req["case_id"]
        if name == "error":
            self.send_error(500, auth)
            return
        if name == "slow":
            time.sleep(2)
            return
        body = {"choices": [{"message": {"content": "hello " + str(auth)}}]}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *args):
        pass


class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "config.json"
        self.cases = self.root / "cases.json"
        self.traces = self.root / "out" / "raw.jsonl"
        self.base = self.root / "out" / "base.json"
        self.common = ["--config", str(self.config), "--cases", str(self.cases), "--format", "json"]
        self.command = dict(type="command", cmd=[sys.executable, "-c", STUB], cwd=tmp.name,
                            env={"STUB_VAR": ""})
        self.setup_files([case("pass")], self.command)

    def setup_files(self, cases, target, **options):
        self.config.write_text(json.dumps(dict(target=target, **options)), encoding="utf-8")
        self.cases.write_text(json.dumps(cases), encoding="utf-8")

    def invoke(self, code, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            actual = main(list(map(str, args)))
        self.assertNotIn(SECRET, out.getvalue() + err.getvalue())
        self.assertEqual(actual, code, err.getvalue() + out.getvalue())
        return json.loads(out.getvalue()) if out.getvalue() else None

    def test_command_replay_mapped_id_and_diagnostic(self):
        cases = [case("a", "你好", input="你好", stubs={"x": 2}),
                 case("b", "missing", severity="diagnostic")]
        self.setup_files(cases, self.command, field_mapping={"case_id": "meta.id"})
        report = self.invoke(0, "run", *self.common, "--save-traces", self.traces)
        rows = list(map(json.loads, self.traces.read_text().splitlines()))
        self.assertEqual(rows[0], dict(case_id="a", meta={"id": "a"}, output="你好", echo={"x": 2}, var=""))
        self.assertIsNone(rows[1]["echo"])
        self.assertEqual(report["cases"][1]["diagnostic_failed"], 1)
        self.assertEqual(report, self.invoke(0, "audit", *self.common, "--traces", self.traces))

    def test_command_failures_continue_and_diff(self):
        names = ["slow", "exit", "bad", "dup", "nan", "array", "wrong", "shape", "pass"]
        self.setup_files([case(n) for n in names], self.command)
        self.traces.parent.mkdir()
        self.traces.write_text("".join(json.dumps(dict(case_id=n, output="hello")) + "\n" for n in names))
        self.invoke(0, "audit", *self.common, "--traces", self.traces, "--save-baseline", self.base)
        self.command.update(timeout_s=1, env={"STUB_VAR": "${GATE_TEST_TOKEN}"})
        self.setup_files([case(n) for n in names], self.command)
        current = self.root / "current.json"
        with patch.dict(os.environ, GATE_TEST_TOKEN=SECRET):
            report = self.invoke(1, "run", *self.common, "--save-baseline", current, "--save-traces", self.traces)
        self.assertNotIn(SECRET, current.read_text() + self.traces.read_text())
        self.assertEqual(json.loads(self.traces.read_text())["var"], "[REDACTED]")
        rows = {c["case_id"]: c for c in report["cases"]}
        self.assertTrue(rows["pass"]["passed"])
        for name in names[:-1]:
            row = rows[name]
            self.assertEqual((row["passed"], row["blocker_failed"], row["diagnostic_failed"]), (False, 1, 0))
            detail, = row["assertions"]
            self.assertEqual((detail["rule"], detail["severity"], detail["passed"]), ("__runtime__", "blocker", False))
        self.assertIn("timeout", rows["slow"]["assertions"][0]["message"])
        message = rows["exit"]["assertions"][0]["message"]
        self.assertIn("stderr-only", message)
        self.assertLess(len(message), 200)
        diff = self.invoke(1, "diff", "--format", "json", "--baseline", self.base, "--current", current)
        self.assertEqual(len(diff["changes"]["added"]), len(names)-1)

    def test_fail_fast(self):
        for failure in ("bad", "blocker"):
            self.setup_files([case("diag", "no", severity="diagnostic"), case(failure, "no"), case("later")], self.command)
            log = self.root / "calls"
            log.write_text("")
            report = self.invoke(1, "run", *self.common, "--fail-fast", "--redact")
            self.assertEqual(log.read_text().splitlines(), ["diag", failure])
            self.assertEqual(len(report["cases"]), 2)
            self.assertEqual(report["cases"][0]["assertions"][0]["message"], "[REDACTED]")

    def test_configuration_errors(self):
        for target in (None, dict(type="command", cmd=[str(self.root / "absent.exe")])):
            self.setup_files([case("a")], target)
            self.invoke(2, "run", *self.common)
        with patch("agent_gate.runner.subprocess.run", side_effect=PermissionError(SECRET)) as proc:
            self.setup_files([case("a"), case("b")], self.command)
            self.invoke(2, "run", *self.common)
            proc.assert_called_once()
            self.assertIs(proc.call_args.kwargs["shell"], False)
        self.cases.write_text("[]")
        self.invoke(2, "run", *self.common)

    def test_env_preflight_and_mapped_replay(self):
        self.command.update(env={"STUB_VAR": "${GATE_TEST_TOKEN}"})
        self.setup_files([case("case1")], self.command, field_mapping={"case_id": "meta.id"})
        with patch.dict(os.environ, GATE_TEST_TOKEN=""):
            self.invoke(2, "run", *self.common)
            self.assertFalse((self.root / "calls").exists())
            os.environ["GATE_TEST_TOKEN"] = "1"
            report = self.invoke(0, "run", *self.common, "--save-traces", self.traces)
        self.assertEqual(report, self.invoke(0, "audit", *self.common, "--traces", self.traces))

    def test_network_error_and_default_post(self):
        target = dict(type="http", url="http://127.0.0.1:1/", headers={"X-Key": SECRET})
        self.setup_files([case("a"), case("b")], target)
        with patch("agent_gate.runner.build_opener") as opener:
            request = opener.return_value.open
            request.side_effect = URLError(SECRET)
            report = self.invoke(1, "run", *self.common)
            self.assertEqual(request.call_count, 2)
            self.assertEqual(request.call_args.args[0].get_method(), "POST")
            self.assertEqual(report["cases"][0]["assertions"][0]["message"], "network error")

    def test_http_preset_and_secret_isolation(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.calls = []
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        target = dict(type="http", url="http://127.0.0.1:%d/" % server.server_port,
                      method="PUT", timeout_s=0.6, headers={"Authorization": "Bearer ${GATE_TEST_TOKEN}"})
        cases = [case("error"), case("slow"), case("success")]
        self.setup_files(cases, target, preset="openai_chat")
        with patch.dict(os.environ, NO_PROXY="127.0.0.1"):
            os.environ.pop("GATE_TEST_TOKEN", None)
            self.invoke(2, "run", *self.common)
            os.environ["GATE_TEST_TOKEN"] = ""
            self.invoke(2, "run", *self.common)
            self.assertFalse(server.calls)
            os.environ["GATE_TEST_TOKEN"] = SECRET
            report = self.invoke(1, "run", *self.common, "--save-traces", self.traces)
        error, slow, success = report["cases"]
        self.assertIn("500", error["assertions"][0]["message"])
        self.assertIn("timeout", slow["assertions"][0]["message"])
        self.assertTrue(success["passed"])
        self.assertEqual(server.calls, [({"case_id": c["case_id"], "input": None, "stubs": None},
                                         "Bearer " + SECRET, "application/json") for c in cases])
        saved = self.traces.read_text()
        self.assertNotIn(SECRET, saved)
        self.assertEqual(json.loads(saved)["case_id"], "success")

    def test_zipapp_roundtrip(self):
        archive = self.root / "gate.pyz"
        self.invoke(0, "pack", "--out", archive)
        with zipfile.ZipFile(archive) as z:
            files = {p for p in z.namelist() if not p.endswith("/")}
        package = Path(__file__).resolve().parents[1] / "agent_gate"
        self.assertEqual(files, {"__main__.py"} | {"agent_gate/" + p.name for p in package.glob("*.py")})
        def packed(*args):
            proc = subprocess.run([sys.executable, "-I", str(archive), *map(str, args)],
                                  cwd=self.root, capture_output=True, timeout=15)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)
        current = self.root / "audit.json"
        result = packed("run", *self.common, "--save-traces", self.traces, "--save-baseline", self.base)
        self.assertEqual(result, self.invoke(0, "run", *self.common))
        self.assertEqual(result, packed("audit", *self.common, "--traces", self.traces, "--save-baseline", current))
        diff = packed("diff", "--baseline", self.base, "--current", current, "--format", "json")
        self.assertEqual(len(diff["changes"]["unchanged"]), 1)
