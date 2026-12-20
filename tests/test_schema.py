import math
import unittest

from agent_gate.config import ConfigError
from agent_gate.schema import validate


class SchemaTests(unittest.TestCase):
    def test_type_matrix(self):
        values = [({}, "object"), ([], "array"), ("", "string"), (0, "integer"),
                  (0.5, "number"), (True, "boolean"), (False, "boolean"), (None, "null")]
        for value, kind in values:
            for _, target in values:
                with self.subTest(value=value, target=target):
                    ok = kind == target or (kind == "integer" and target == "number")
                    self.assertEqual(validate(value, {"type": target}) == [], ok)

    def test_nonfinite(self):
        for value in (math.nan, math.inf, -math.inf):
            self.assertTrue(validate(value, {"type": "number"}))

    def test_required_and_null(self):
        schema = {"required": ["x"], "properties": {"x": {"type": "null"}}}
        self.assertIn("$.x", validate({}, schema)[0])
        self.assertEqual(validate({"x": None}, schema), [])
        schema["properties"]["x"]["type"] = "integer"
        self.assertIn("integer", validate({"x": None}, schema)[0])

    def test_nested_paths_and_unknown_keys(self):
        item = {"type": "object", "properties": {"amount": {"type": "number"}},
                "additionalProperties": False}
        schema = {"properties": {"order": {"properties": {"items": {"items": item}}}}}
        issues = validate({"order": {"items": [{"amount": True, "extra": 1}, {"amount": "2"}]}}, schema)
        self.assertEqual([s.split(":")[0] for s in issues], [
            "$.order.items[0].amount", "$.order.items[0].extra", "$.order.items[1].amount"])
        self.assertTrue(validate({"a": False}, {"additionalProperties": {"type": "integer"}}))

    def test_enum_recursively_distinguishes_bool(self):
        self.assertTrue(validate({"x": [True]}, {"enum": [{"x": [1]}]}))
        self.assertEqual(validate(1, {"enum": [1.0]}), [])

    def test_inclusive_bounds(self):
        for spec, good, bad in [
            ({"minimum": 1, "maximum": 2}, [1, 1.5, 2], [0, 3]),
            ({"pattern": "^中", "minLength": 2, "maxLength": 3}, ["中文", "中文本"], ["中", "中文文本", "文中"])
        ]:
            for value in good:
                self.assertEqual(validate(value, spec), [])
            for value in bad:
                self.assertTrue(validate(value, spec))

    def test_invalid_schemas_even_on_unvisited_branches(self):
        for spec in [{"type": "typo"}, {"items": []}, {"optional": True}, {"enum": []},
                     {"properties": {"x": {"pattern": "["}}}, {"minimum": False},
                     {"maxLength": -1}, {"required": "x"}, {"additionalProperties": 0}]:
            with self.subTest(spec=spec), self.assertRaises(ConfigError):
                validate({}, spec)
