"""Evaluate case definitions against normalized, offline evidence."""
import re

from .config import ConfigError, InputFormatError, MISSING, NormalizedTrace, get_path, thaw
from .schema import check_pattern, check_schema, is_number, json_equal, validate


def _strings(value, rule, *, allow_whitespace=False):
    if not isinstance(value, list) or not value or not all(
        isinstance(s, str) and (s if allow_whitespace else s.strip()) for s in value
    ):
        raise ConfigError(f"{rule}: expected nonempty array of valid strings")
    return value


def _recall(spec, ids):
    if not isinstance(spec, dict) or spec.keys() != {"k", "expected_ids", "min_score"}:
        raise ConfigError("min_recall_at_k requires k, expected_ids and min_score")
    k, threshold = spec["k"], spec["min_score"]
    if type(k) is not int or k <= 0:
        raise ConfigError("k must be a positive integer")
    if not is_number(threshold) or not 0 <= threshold <= 1:
        raise ConfigError("min_score must be in [0, 1]")
    targets = set(_strings(spec["expected_ids"], "expected_ids"))
    score = len(targets.intersection(ids[:k])) / len(targets)
    return score >= threshold, score, f"recall@{k} = {score}"


def _arguments(spec, calls):
    if not isinstance(spec, dict) or not spec:
        raise ConfigError("arg_schema requires a tool-to-schema object")
    errors = []
    actual = {}
    for name, schema in spec.items():
        _strings([name], "arg_schema")
        check_schema(schema)
        actual[name] = []
        for call in calls:
            if call["name"] != name:
                continue
            record = {}
            actual[name].append(record)
            if "arguments" in call:
                record["arguments"] = thaw(call["arguments"])
                issues = validate(record["arguments"], schema)
            else:
                issues = ["$: missing arguments"]
            errors.extend(f"{name} #{len(actual[name])} {msg}" for msg in issues)
    return not errors, actual, " | ".join(errors)


def _state(expected, actual, prefix="post_state"):
    if not isinstance(expected, dict):
        raise ConfigError("post_state_equals must be an object")
    for path, wanted in expected.items():
        label = f"{prefix}.{path}"
        try:
            found = get_path(actual, path)
        except InputFormatError as exc:
            yield f"{label}: {exc}"
            found = MISSING
        if isinstance(wanted, dict):
            if not isinstance(found, dict):
                yield f"{label}: expected object"
                found = {}
            yield from _state(wanted, found, label)
        elif found is MISSING:
            yield f"{label}: missing"
        elif not json_equal(found, wanted):
            yield f"{label}: expected {wanted!r}, got {found!r}"


def _check(rule, expected, trace):
    if rule == "arg_schema":
        return _arguments(expected, trace.tool_calls)
    if rule == "max_steps":
        if type(expected) is not int or expected < 0:
            raise ConfigError("max_steps must be a nonnegative integer")
        steps = trace.metrics.get("steps", len(trace.tool_calls))
        return steps <= expected, steps, f"steps = {steps}"
    if rule == "min_recall_at_k":
        return _recall(expected, trace.retrieved_ids)
    if rule == "post_state_equals":
        state = thaw(trace.post_state)
        errors = list(_state(expected, state))
        return not errors, state, " | ".join(errors)

    text_rules = ("must_contain", "forbid_contain", "must_regex", "forbid_regex")
    terms = _strings(expected, rule, allow_whitespace=rule in text_rules)
    if rule == "call_order":
        names = [call["name"] for call in trace.tool_calls]
        remaining = iter(names)
        for i, name in enumerate(terms):
            if name not in remaining:
                return False, names, f"unmatched position {i + 1}: {name}"
        return True, names, ""
    if rule in ("must_call", "forbid_call", "must_retrieve_ids"):
        actual = (list(trace.retrieved_ids) if rule == "must_retrieve_ids"
                  else [call["name"] for call in trace.tool_calls])
        matches = set(actual)
    elif rule in text_rules:
        actual = trace.output
        if rule.endswith("_regex"):
            for term in terms:
                check_pattern(term)
            matches = {term for term in terms if re.search(term, actual)}
        else:
            matches = {term for term in terms if term in actual}
    else:
        raise ConfigError(f"unknown rule {rule!r}")
    forbidden = rule.startswith("forbid_")
    failed = [term for term in terms if (term in matches) == forbidden]
    reason = "forbidden" if forbidden else "missing"
    return not failed, actual, f"{reason}: {failed!r}"


def evaluate_case(case, trace):
    """Return JSON-ready details. Diagnostic failures never close the gate."""
    if not isinstance(trace, NormalizedTrace):
        raise InputFormatError("expected NormalizedTrace")
    if not isinstance(case, dict) or case.get("case_id") != trace.case_id:
        raise InputFormatError(f"missing or mismatched case_id for {trace.case_id}")
    rules = case.get("rules")
    overrides = case.get("rule_severity", {})
    default = case.get("severity", "blocker")
    if not isinstance(rules, dict) or not rules:
        raise ConfigError("rules must be a nonempty object")
    if not isinstance(overrides, dict) or overrides.keys() - rules.keys():
        raise ConfigError("rule_severity must refer to configured rules")
    if any(s not in ("blocker", "diagnostic") for s in [default, *overrides.values()]):
        raise ConfigError("invalid severity")
    details = []
    counts = {"blocker": 0, "diagnostic": 0}
    for rule, expected in rules.items():
        severity = overrides.get(rule, default)
        passed, actual, message = _check(rule, expected, trace)
        if not passed:
            counts[severity] += 1
        details.append(dict(passed=passed, severity=severity, rule=rule,
                            expected=thaw(expected), actual=actual,
                            message="ok" if passed else message))
    return dict(case_id=trace.case_id, passed=counts["blocker"] == 0,
                blocker_failed=counts["blocker"], diagnostic_failed=counts["diagnostic"],
                assertions=details)


def evaluate(cases, traces):
    """Join indexed cases and traces exactly, preserving case order."""
    if not cases or cases.keys() != traces.keys():
        raise InputFormatError(f"empty or unmatched case_id sets: {sorted(cases.keys() ^ traces.keys())}")
    return [evaluate_case(case, traces[key]) for key, case in cases.items()]
