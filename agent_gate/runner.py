"""Sequential black-box evaluation. Only run_cases resolves target secrets."""
from http.client import HTTPException
import json
import os
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .assertions import evaluate_case
from .config import ConfigError, InputFormatError, MISSING, _parse, get_path, normalize_trace
from .presets import apply_preset


class _Failure(Exception):
    """Only safe, bounded diagnostics may reach the report."""


def _prepare(target):
    if not target:
        raise ConfigError("run requires target")
    key = "env" if target["type"] == "command" else "headers"
    secrets = set()

    def resolve(match):
        name = match.group(1)
        value = os.environ.get(name)
        if not value:
            raise ConfigError(f"missing or empty environment variable: {name}")
        secrets.add(value)
        return value

    options = {}
    for name, template in target.get(key, {}).items():
        value = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", resolve, template)
        options[name] = value
        if value:
            secrets.add(value)
    return {**target, key: options}, sorted(secrets, key=len, reverse=True)


def _mask(value, secrets):
    if not secrets:
        return value
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
    elif isinstance(value, dict):
        # Short settings such as "1" must not rename unrelated schema fields.
        return {("[REDACTED]" if k in secrets else _mask(k, [s for s in secrets if len(s) >= 4])):
                _mask(v, secrets) for k, v in value.items()}
    elif isinstance(value, list):
        return [_mask(v, secrets) for v in value]
    return value


def _command(target, payload, secrets):
    try:
        proc = subprocess.run(
            target["cmd"], shell=False, input=payload, capture_output=True,
            text=True, encoding="utf-8", timeout=target["timeout_s"],
            cwd=target.get("cwd"), env={**os.environ, **target["env"]},
        )
    except (FileNotFoundError, PermissionError, NotADirectoryError):
        raise ConfigError("target command or cwd not found or inaccessible") from None
    except UnicodeError:
        raise _Failure("invalid UTF-8 from command") from None
    except (ValueError, OverflowError):
        raise ConfigError("invalid command configuration") from None
    if proc.returncode:
        stderr = _mask(proc.stderr, secrets).strip()[:160]
        raise _Failure(f"command exit {proc.returncode}" + (f": {stderr}" if stderr else ""))
    return proc.stdout


class _NoRedirect(HTTPRedirectHandler):
    # A redirect must not forward credentials or the case to another endpoint.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http(target, payload):
    try:
        req = Request(target["url"], data=payload.encode("utf-8"), method=target["method"],
                      headers=target["headers"])
        if not req.has_header("Content-type"):
            req.add_header("Content-Type", "application/json")
        with build_opener(_NoRedirect).open(req, timeout=target["timeout_s"]) as response:
            body = response.read()
    except HTTPError as exc:
        exc.close()
        raise _Failure(f"HTTP {exc.code}") from None
    except URLError as exc:
        raise _Failure("timeout" if isinstance(exc.reason, TimeoutError) else "network error") from None
    except (ValueError, OverflowError):
        raise ConfigError("invalid HTTP target configuration") from None
    return body.decode("utf-8")


def _put_id(raw, path, case_id):
    node = raw
    *parents, leaf = path.split(".")
    for part in parents:
        node = node.setdefault(part, {})
    node[leaf] = case_id


def _normalize(raw, case_id, mapping, preset):
    if not isinstance(raw, dict):
        raise _Failure("expected JSON object")
    # Preserve the effective ID under the same mapping when replayed by audit.
    if "case_id" in mapping:
        path = mapping["case_id"]
        found = get_path(raw, path)
        if found is MISSING:
            _put_id(raw, path, case_id)
    else:
        found = apply_preset(raw, preset).get("case_id", MISSING)
    if found is not MISSING and found != case_id:
        raise _Failure("case_id mismatch")
    if raw.setdefault("case_id", case_id) != case_id:
        raise _Failure("case_id mismatch")
    return normalize_trace(raw, mapping, preset)


def _runtime(case_id, message):
    detail = dict(rule="__runtime__", severity="blocker", passed=False,
                  expected=None, actual=None, message=message)
    return dict(case_id=case_id, passed=False, blocker_failed=1,
                diagnostic_failed=0, assertions=[detail])


def run_cases(cases, config, *, fail_fast=False):
    target, secrets = _prepare(config["target"])
    results, traces = [], []
    for case_id, case in cases.items():
        payload = json.dumps({key: case.get(key) for key in ("case_id", "input", "stubs")})
        try:
            if target["type"] == "command":
                response = _command(target, payload, secrets)
            else:
                response = _http(target, payload)
            raw = _parse(response, "response")
            trace = _normalize(raw, case_id, config["field_mapping"], config["preset"])
            result = evaluate_case(case, trace)
            saved = _mask(raw, secrets)
            saved["case_id"] = case_id
            if "case_id" in config["field_mapping"]:
                _put_id(saved, config["field_mapping"]["case_id"], case_id)
            for row in result["assertions"]:
                for key in ("message", "expected", "actual"):
                    row[key] = _mask(row[key], secrets)
            traces.append(saved)
        except _Failure as exc:
            result = _runtime(case_id, str(exc))
        except (subprocess.TimeoutExpired, TimeoutError):
            result = _runtime(case_id, "timeout")
        except (OSError, HTTPException):
            result = _runtime(case_id, "target I/O error")
        except (InputFormatError, UnicodeError, RecursionError):
            result = _runtime(case_id, "invalid JSON or trace format")
        results.append(result)
        if fail_fast and not result["passed"]:
            break
    return results, traces
