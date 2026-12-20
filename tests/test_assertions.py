import json
import unittest

from agent_gate.assertions import evaluate_case
from agent_gate.config import ConfigError, InputFormatError, normalize_trace


def run_rules(rules, **fields):
    result = evaluate_case({"case_id": "a", "rules": rules}, normalize_trace({"case_id": "a", **fields}))
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    return result


def calls(*names):
    return [{"name": name} for name in names]


class AssertionTests(unittest.TestCase):
    def test_tool_sets(self):
        rules = {"must_call": ["a", "b"], "forbid_call": ["c", "d"]}
        self.assertTrue(run_rules(rules, tool_calls=calls("b", "a", "a"))["passed"])
        self.assertEqual(run_rules(rules, tool_calls=calls("a", "d"))["blocker_failed"], 2)

    def test_relative_order_consumes_each_occurrence(self):
        rule = {"call_order": ["a", "a", "b"]}
        for names, ok in [("axayb", True), ("ab", False), ("aba", False), ("aaab", True)]:
            self.assertEqual(run_rules(rule, tool_calls=calls(*names))["passed"], ok)

    def test_steps_zero_override_and_fallback(self):
        fields = {"tool_calls": calls("a", "b")}
        self.assertTrue(run_rules({"max_steps": 0}, metrics={"steps": 0}, **fields)["passed"])
        self.assertTrue(run_rules({"max_steps": 2}, **fields)["passed"])
        self.assertFalse(run_rules({"max_steps": 1}, **fields)["passed"])
        self.assertFalse(run_rules({"max_steps": 2}, metrics={"steps": 3}, **fields)["passed"])

    def test_second_call_escalates_and_all_failures_visible(self):
        rule = {"arg_schema": {"write": {"required": ["role"], "properties": {
            "role": {"enum": ["user"]}}}}}
        events = [{"name": "write", "arguments": {"role": "user"}}, {"name": "read"},
                  {"name": "write", "arguments": {"role": "admin"}}, {"name": "write"}]
        self.assertTrue(run_rules(rule, tool_calls=events[:1])["passed"])
        for n in (3, 4):
            result = run_rules(rule, tool_calls=events[:n])
            self.assertFalse(result["passed"])
            msg = result["assertions"][0]["message"]
            self.assertIn("write #2 $.role", msg)
            if n == 4:
                self.assertIn("write #3", msg)

    def test_absent_tool_is_optional(self):
        rule = {"arg_schema": {"f": {"type": "null"}}}
        self.assertTrue(run_rules(rule, tool_calls=calls("g"))["passed"])
        self.assertTrue(run_rules(rule, tool_calls=[{"name": "f", "arguments": None}])["passed"])
        self.assertFalse(run_rules(rule, tool_calls=calls("f"))["passed"])
        self.assertEqual(run_rules({**rule, "must_call": ["f"]})["blocker_failed"], 1)

    def test_recall_slice_before_deduplication(self):
        spec = {"k": 3, "expected_ids": ["a", "b", "c", "c"], "min_score": 0.7}
        rules = {"min_recall_at_k": spec, "must_retrieve_ids": ["a", "b", "c"]}
        docs = ["a", "a", "b", "c"]
        result = run_rules(rules, retrieved_ids=docs)
        self.assertEqual(result["blocker_failed"], 1)
        self.assertEqual(result["assertions"][0]["actual"], 2 / 3)
        spec["min_score"] = 2 / 3
        self.assertTrue(run_rules(rules, retrieved_ids=docs)["passed"])
        self.assertFalse(run_rules(rules, retrieved_ids=docs[:3])["passed"])

    def test_bad_recall_options(self):
        spec = {"k": 1, "expected_ids": ["a"], "min_score": 0.6}
        for key, value in [("k", 0), ("k", -1), ("k", True), ("k", 1.5), ("expected_ids", []),
                           ("min_score", True), ("min_score", -1), ("min_score", 1.1),
                           ("min_score", float("nan")), ("extra", 1)]:
            with self.subTest(key=key, value=value), self.assertRaises(ConfigError):
                run_rules({"min_recall_at_k": {**spec, key: value}})

    def test_output_predicates(self):
        self.assertTrue(run_rules({"must_contain": ["\n"]}, output="a\nb")["passed"])
        self.assertFalse(run_rules({"forbid_regex": ["  "]}, output="a  b")["passed"])
        rules = {"must_contain": ["ok", "42"], "forbid_contain": ["secret", "err"],
                 "must_regex": [r"ok \d+$"], "forbid_regex": ["^no"]}
        self.assertTrue(run_rules(rules, output="ok 42")["passed"])
        self.assertEqual(run_rules(rules, output="no ok err")["blocker_failed"], 4)

    def test_nested_subset_and_missing_null(self):
        state = {"x": {"y": {"flag": False, "note": None}, "extra": 1}}
        for expected, ok in [({"x.y": {"flag": False}}, True), ({"x": {"y.note": None}}, True),
                             ({"x.y.absent": None}, False), ({"x.y.note.z": None}, False),
                             ({"x.y.flag": 0}, False), ({"x.y.note": {}}, False)]:
            with self.subTest(expected=expected):
                self.assertEqual(run_rules({"post_state_equals": expected}, post_state=state)["passed"], ok)

    def test_state_bool_is_not_int_in_either_direction(self):
        for actual, expected in [(True, 1), (1, True), (False, 0), (0, False), ([True], [1])]:
            self.assertFalse(run_rules({"post_state_equals": {"x": expected}},
                                       post_state={"x": actual})["passed"])

    def test_severity_and_shape(self):
        trace = normalize_trace({"case_id": "a"})
        case = {"case_id": "a", "severity": "diagnostic", "rules": {
            "must_call": ["f"], "must_contain": ["x"]}}
        result = evaluate_case(case, trace)
        self.assertTrue(result["passed"])
        self.assertEqual(result["diagnostic_failed"], 2)
        case["rule_severity"] = {"must_call": "blocker"}
        result = evaluate_case(case, trace)
        self.assertFalse(result["passed"])
        self.assertEqual((result["blocker_failed"], result["diagnostic_failed"]), (1, 1))
        self.assertEqual(set(result["assertions"][0]),
                         {"passed", "severity", "rule", "expected", "actual", "message"})

    def test_invalid_definitions_do_not_pass(self):
        for rules in ({}, {"max_steps": False}, {"must_call": "f"}, {"must_regex": ["["]},
                      {"arg_schema": {"unused": {"type": "bad"}}}, {"unknown": ["x"]}):
            with self.assertRaises(ConfigError):
                run_rules(rules)
        trace = normalize_trace({"case_id": "a"})
        for options in ({"severity": "low"}, {"rule_severity": {"x": "blocker"}}):
            with self.assertRaises(ConfigError):
                evaluate_case({"case_id": "a", "rules": {"max_steps": 0}, **options}, trace)
        with self.assertRaises(InputFormatError):
            evaluate_case({"case_id": "b"}, trace)
        with self.assertRaises(InputFormatError):
            evaluate_case({"case_id": "a"}, {"case_id": "a"})
