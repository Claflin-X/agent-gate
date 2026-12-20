import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent_gate.assertions import evaluate
from agent_gate.config import (
    ConfigError, InputFormatError, MISSING, get_path, load_cases, load_config,
    load_traces, normalize_trace,
)


class MappingTests(unittest.TestCase):
    def test_missing_is_distinct(self):
        for value in (False, 0, "", None):
            with self.subTest(value=value):
                self.assertIs(get_path({"a": {"b": value}}, "a.b"), value)
        self.assertIs(get_path({}, "a.b"), MISSING)

    def test_invalid_intermediate_has_full_path_and_prefix(self):
        for value in (False, 0, "", None, [], "text"):
            with self.subTest(value=value), self.assertRaisesRegex(InputFormatError, "a.b.c.*at a.b"):
                get_path({"a": {"b": value}}, "a.b.c")

    def test_deep_snapshot(self):
        raw = {"case_id": "x", "tool_calls": [{"name": "f", "arguments": {"x": [1]}}],
               "post_state": {"a": [1]}, "metrics": {"steps": 0}}
        trace = normalize_trace(raw)
        raw["tool_calls"][0]["arguments"]["x"].append(2)
        self.assertEqual(trace.tool_calls[0]["arguments"]["x"], (1,))
        with self.assertRaises(AttributeError):
            trace.output = "changed"
        with self.assertRaises(TypeError):
            trace.post_state["a"][0] = 3
        with self.assertRaises(TypeError):
            trace.metrics["steps"] = 4

    def test_invalid_fields(self):
        for key, value in [("case_id", None), ("case_id", " "), ("tool_calls", {}),
                           ("tool_calls", [None]), ("tool_calls", [{}]), ("output", False),
                           ("post_state", None), ("metrics", []), ("retrieved_ids", [0])]:
            with self.subTest(key=key), self.assertRaises(InputFormatError):
                normalize_trace({"case_id": "x", key: value})
        for steps in (False, None, -1, 1.0, "1"):
            with self.assertRaisesRegex(InputFormatError, "metrics.steps"):
                normalize_trace({"case_id": "x", "metrics": {"steps": steps}})

    def test_mapping_errors_and_optional_steps(self):
        for mapping in ({"bad": "x"}, {"output": "a..b"}, {"output": None}):
            with self.assertRaises(ConfigError):
                normalize_trace({}, mapping)
        with self.assertRaisesRegex(InputFormatError, "data.calls"):
            normalize_trace({"case_id": "x"}, {"tool_calls": "data.calls"})
        trace = normalize_trace({"case_id": "x"}, {"metrics.steps": "meta.n"})
        self.assertNotIn("steps", trace.metrics)


class FileTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name, content):
        path = self.root / name
        path.write_text(content, encoding="utf-8")
        return path

    def test_offline_join(self):
        cfg = load_config(self.write("eval.config.json", json.dumps({"field_mapping": {
            "case_id": "id", "tool_calls": "data.tool_calls", "metrics.steps": "meta.metrics.steps",
            "output": "answer", "retrieved_ids": "docs", "post_state": "state"}})))
        self.write("b.jsonl", '{"case_id":"b","rules":{"must_contain":["你好"]}}')
        self.write("a.jsonl", '\n{"case_id":"a","rules":{"must_call":["f"],"max_steps":0}}\n')
        cases = load_cases(self.root)
        rows = [{"id": key, "data": {"tool_calls": [{"name": "f"}]}, "answer": "你好",
                 "state": {}, "docs": [], "meta": {"metrics": {"steps": 0}}} for key in "ba"]
        for name, text in [("t.json", json.dumps(rows)), ("t.jsonl", "\n".join(map(json.dumps, rows)))]:
            results = evaluate(cases, load_traces(self.write(name, text), cfg["field_mapping"]))
            self.assertEqual([r["case_id"] for r in results], ["a", "b"])
            self.assertTrue(all(r["passed"] for r in results))

    def test_duplicate_across_files(self):
        for name in ("a.jsonl", "b.jsonl"):
            self.write(name, '{"case_id":"dup"}')
        with self.assertRaisesRegex(InputFormatError, "b.jsonl:1.*duplicate"):
            load_cases(self.root)

    def test_duplicate_missing_empty_or_malformed(self):
        for loader in (load_cases, load_traces):
            for text in ('{"case_id":"a"}\n{"case_id":"a"}', '{}', '[]', '', '{',
                         '{"case_id":"a","case_id":"b"}', '{"case_id":"a","n":1e999}',
                         '{"case_id":"a","n":NaN}'):
                with self.subTest(text=text, loader=loader), self.assertRaises(InputFormatError):
                    loader(self.write("bad.jsonl", text))

    def test_single_json_and_unmatched_ids(self):
        traces = load_traces(self.write("t.json", '{"case_id":"a"}'))
        self.assertEqual(traces["a"].case_id, "a")
        for cases in ({}, {"b": {}}, {"a": {}, "b": {}}):
            with self.assertRaises(InputFormatError):
                evaluate(cases, traces)
        with self.assertRaises(InputFormatError):
            evaluate({}, {})

    def test_config_errors(self):
        for text in ("{", "[]", '{"field_mapping":false}', '{"typo":{}}'):
            with self.assertRaises(ConfigError):
                load_config(self.write("eval.config.json", text))
        with self.assertRaises(ConfigError):
            load_config(self.root / "missing")
        with self.assertRaises(InputFormatError):
            load_traces(self.root / "missing.json")
