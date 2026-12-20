"""Deterministic, bounded reports and rule-level comparisons."""
import json

from .config import InputFormatError

LIMIT = 200
DEFAULT_KEYS = ("password", "secret", "token", "api_key", "authorization")
CATEGORIES = ("regressed", "recovered", "added", "removed", "severity_changed", "unchanged")


def _clean(value, keys, limit=LIMIT):
    if isinstance(value, dict):
        return {k: "[REDACTED]" if k.lower() in keys else _clean(v, keys, limit)
                for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_clean(v, keys, limit) for v in value[:limit]] + (["..."] if len(value) > limit else [])
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + "..."
    return value


def make_report(results, redact=()):
    keys = {k.lower() for k in redact}
    cases = []
    for case in sorted(results, key=lambda c: c["case_id"]):
        item = {k: case[k] for k in ("case_id", "passed", "blocker_failed", "diagnostic_failed")}
        item["assertions"] = []
        for assertion in sorted(case["assertions"], key=lambda a: a["rule"]):
            row = dict(assertion)
            # Messages may interpolate sensitive values without retaining their keys.
            if keys and not row["passed"]:
                row["message"] = "[REDACTED]"
            item["assertions"].append({k: (v if k in ("rule", "severity", "passed") else _clean(v, keys))
                                       for k, v in row.items()})
        cases.append(item)
    return {"version": 1, "cases": cases}


def _index(report):
    if not isinstance(report, dict) or type(report.get("version")) is not int or report["version"] != 1 or not isinstance(report.get("cases"), list) or not report["cases"]:
        raise InputFormatError("invalid report: expected version 1 and nonempty cases")
    rows = {}
    seen = set()
    for case in report["cases"]:
        if not isinstance(case, dict) or not isinstance(case.get("case_id"), str) or not case["case_id"].strip() or case["case_id"] in seen or not isinstance(case.get("assertions"), list) or not case["assertions"]:
            raise InputFormatError("invalid report case")
        seen.add(case["case_id"])
        counts = {"blocker": 0, "diagnostic": 0}
        for row in case["assertions"]:
            if not isinstance(row, dict) or not isinstance(row.get("rule"), str) or not row["rule"].strip() or type(row.get("passed")) is not bool or row.get("severity") not in counts:
                raise InputFormatError("invalid report assertion")
            key = (case["case_id"], row["rule"])
            if key in rows:
                raise InputFormatError("duplicate report assertion")
            rows[key] = row
            if not row["passed"]:
                counts[row["severity"]] += 1
        if (type(case.get("passed")) is not bool or case["passed"] != (counts["blocker"] == 0)
                or type(case.get("blocker_failed")) is not int or case["blocker_failed"] != counts["blocker"]
                or type(case.get("diagnostic_failed")) is not int or case["diagnostic_failed"] != counts["diagnostic"]):
            raise InputFormatError("inconsistent report totals")
    return rows


def diff_reports(baseline, current):
    old, new = _index(baseline), _index(current)
    changes = {category: [] for category in CATEGORIES}
    for key in sorted(old.keys() | new.keys()):
        before, after = old.get(key), new.get(key)
        entry = {"case_id": key[0], "rule": key[1], "baseline": before, "current": after}
        if before is None:
            category = "added"
        elif after is None:
            category = "removed"
        elif before["passed"] and not after["passed"]:
            category = "regressed"
        elif not before["passed"] and after["passed"]:
            category = "recovered"
        elif before["severity"] != after["severity"]:
            category = "severity_changed"
        else:
            category = "unchanged"
        changes[category].append(entry)
    return {"version": 1, "changes": changes}


def diff_failed(diff):
    # A failing diagnostic promoted to blocker also newly closes the gate.
    for category in ("regressed", "added", "severity_changed"):
        for row in diff["changes"][category]:
            now, old = row["current"], row["baseline"]
            if not now["passed"] and now["severity"] == "blocker" and (old is None or old["passed"] or old["severity"] != "blocker"):
                return True
    return False


def render(data, fmt="text"):
    if fmt == "json":
        return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    rows = []
    if "changes" in data:
        for category in CATEGORIES:
            for item in data["changes"][category]:
                before, after = item["baseline"], item["current"]
                if category == "added":
                    detail = "added(" + ("PASS" if after["passed"] else "FAIL") + ")"
                elif category == "removed":
                    detail = "removed"
                elif category == "severity_changed":
                    detail = before["severity"] + "->" + after["severity"]
                else:
                    detail = ("PASS" if before["passed"] else "FAIL") + "->" + ("PASS" if after["passed"] else "FAIL")
                if category in ("regressed", "added") and not after["passed"]:
                    detail += ": " + str(_clean(after.get("message", ""), set()))
                rows.append((item["case_id"], item["rule"], category, (after or before)["severity"], detail))
        headers = ("case_id", "rule", "change", "severity", "detail")
    else:
        for case in data["cases"]:
            for item in case["assertions"]:
                rows.append((case["case_id"], item["rule"], "PASS" if item["passed"] else "FAIL", item["severity"], item.get("message", "")))
        headers = ("case_id", "rule", "result", "severity", "detail")
    def escape(value):
        return str(_clean(str(value), set())).replace("\\", "\\\\").replace("|", "\\|").replace("\n", "\\n").replace("\r", "\\r")
    if fmt == "md":
        return "| " + " | ".join(headers) + " |\n| " + " | ".join("---" for _ in headers) + " |\n" + "".join("| " + " | ".join(map(escape, row)) + " |\n" for row in rows)
    return "  ".join(headers) + "\n" + "".join("  ".join(map(escape, row)) + "\n" for row in rows)
