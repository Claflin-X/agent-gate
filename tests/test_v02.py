import json
from pathlib import Path
import tempfile
import unittest

from agent_gate.config import ConfigError, InputFormatError, load_config, load_cases, load_traces, normalize_trace
from agent_gate.assertions import evaluate
from agent_gate.cli import main
from agent_gate.presets import apply_preset
from agent_gate.report import make_report, render, diff_reports


class PresetTests(unittest.TestCase):
    def test_default_and_openai(self):
        raw = {"case_id": "x", "output": "old"}
        self.assertIs(apply_preset(raw), raw)
        for message in ({"message": {"content": "yes", "tool_calls": [{"function": {"name": "f", "arguments": '{"x":1}'}}]}},
                        {"choices": [{"message": {"content": "yes", "tool_calls": [{"function": {"name": "f", "arguments": {"x": 1}}}]}}]}):
            trace = normalize_trace({"id": "x", **message}, preset="openai_chat")
            self.assertEqual((trace.case_id, trace.output, trace.tool_calls[0]["arguments"]["x"]), ("x", "yes", 1))

    def test_openai_bad_arguments(self):
        for args in ('{bad}', 'NaN', '{"x": 1, "x": 2}', '[1]', 'null', 3):
            with self.subTest(args=args), self.assertRaisesRegex(InputFormatError, r'message.tool_calls\[0\].function.arguments'):
                normalize_trace({"case_id": "x", "message": {"tool_calls": [{"function": {"name": "f", "arguments": args}}]}}, preset="openai_chat")
        for raw in ({"case_id": "x", "choices": []}, {"case_id": "x", "message": []}):
            with self.assertRaises(InputFormatError):
                normalize_trace(raw, preset="openai_chat")
        with self.assertRaises(ConfigError):
            apply_preset({}, "unknown")

    def test_langfuse(self):
        for key in ("observations", "spans"):
            raw = {"id": "x", "output": "answer", key: [{"type": "TOOL", "name": "search", "input": {"q": "a"}}, {"type": "RETRIEVER", "output": [{"id": "d1"}, {"document_id": "d2"}]}]}
            trace = normalize_trace(raw, preset="langfuse")
            self.assertEqual((trace.output, trace.tool_calls[0]["name"], trace.retrieved_ids), ("answer", "search", ("d1", "d2")))
        self.assertEqual(normalize_trace({"id": "x"}, preset="langfuse").tool_calls, ())
        with self.assertRaises(InputFormatError):
            normalize_trace({"id": "x", "spans": {}}, preset="langfuse")

    def test_dify_and_override(self):
        raw = {"id": "x", "answer": "base", "custom": {"answer": "override"}, "agent_thoughts": [{"tool": "search", "tool_input": {"q": "a"}}], "metadata": {"retriever_resources": [{"document_id": "d"}]}}
        trace = normalize_trace(raw, {"output": "custom.answer"}, "dify")
        self.assertEqual((trace.output, trace.tool_calls[0]["name"], trace.retrieved_ids), ("override", "search", ("d",)))
        self.assertEqual(normalize_trace({"id": "x", "data": {"outputs": {"answer": "ok"}}}, preset="dify").output, "ok")
        with self.assertRaises(InputFormatError):
            normalize_trace({"id": "x", "metadata": []}, preset="dify")


class ConfigAndCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
    def write(self, name, data):
        p = self.root / name
        p.write_text(json.dumps(data), encoding="utf-8")
        return p
    def test_targets(self):
        for target in ({"type": "command", "cmd": ["python", "-V"], "env": {"A": "B"}}, {"type": "http", "url": "https://example.org", "headers": {"Authorization": "${UNSET_TEST_KEY}"}}):
            cfg = load_config(self.write('config.json', {"target": target}))
            self.assertEqual(cfg['target']['timeout_s'], 30)
            if target['type'] == 'http':
                self.assertEqual(cfg['target']['method'], 'POST')
        for target in ({}, [], {"type": "command", "cmd": "echo hi"}, {"type": "command", "cmd": []}, {"type": "http", "url": "ftp://host"}, {"type": "http", "url": "http://"}, {"type": "command", "cmd": ["x"], "timeout_s": 0}, {"type": "command", "cmd": ["x"], "timeout_s": True}, {"type": "http", "url": "http://x", "headers": {"x": 1}}, {"type": "http", "url": "http://x", "extra": 1}):
            with self.subTest(target=target), self.assertRaises(ConfigError):
                load_config(self.write('config.json', {"target": target}))
        self.assertEqual(load_config(self.write('config.json', {})), {"field_mapping": {}, "preset": "default", "target": None})

    def test_audit_target_and_directories_and_case_extras(self):
        config = self.write('config.json', {"target": {"type": "http", "url": "https://example.org", "headers": {"x": "${ABSENT}"}}})
        cases = self.write('cases.jsonl', {"case_id": "x", "input": {"q": 1}, "stubs": {"x": 2}, "rules": {"must_contain": ["ok"]}})
        traces = self.write('traces.jsonl', {"case_id": "x", "output": "ok"})
        self.assertEqual(load_cases(cases)['x']['stubs'], {"x": 2})
        self.assertTrue(evaluate(load_cases(cases), load_traces(traces, {}))[0]['passed'])
        out, baseline = self.root / 'a/b/out.txt', self.root / 'c/d/base.json'
        self.assertEqual(main(['audit', '--config', str(config), '--cases', str(cases), '--traces', str(traces), '--out', str(out), '--save-baseline', str(baseline)]), 0)
        self.assertTrue(out.exists() and baseline.exists())
        self.assertIn('detail', out.read_text(encoding='utf-8'))

    def test_report_detail_redaction_and_truncation(self):
        case = {"case_id": "x", "rules": {"must_contain": ["secret"]}}
        old = make_report(evaluate({"x": case}, {"x": normalize_trace({"case_id": "x", "output": "secret"})}))
        new = make_report(evaluate({"x": case}, {"x": normalize_trace({"case_id": "x", "output": "no"})}), ("token",))
        for fmt in ('text', 'md'):
            self.assertIn('[REDACTED]', render(new, fmt))
            self.assertNotIn('secret', render(new, fmt))
            self.assertIn('PASS->FAIL: [REDACTED]', render(diff_reports(old, new), fmt))
        new['cases'][0]['assertions'][0]['message'] = 'z' * 300
        rendered = render(new, 'text')
        self.assertIn('...', rendered)
        self.assertNotIn('…', rendered)


if __name__ == '__main__':
    unittest.main()
