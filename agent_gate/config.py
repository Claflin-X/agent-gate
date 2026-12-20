"""Local JSON sources and the only adapter from external records to traces."""
from collections.abc import Mapping
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from types import MappingProxyType


class ConfigError(ValueError):
    """Invalid gate configuration or rule definition."""


class InputFormatError(ValueError):
    """Unreadable, ambiguous or malformed input."""


MISSING = object()
_FIELDS = ("case_id", "tool_calls", "retrieved_ids", "output", "post_state", "metrics")


def _parts(path):
    if not isinstance(path, str) or not all(path.split(".")):
        raise ConfigError(f"invalid dot-path {path!r}")
    return path.split(".")


def get_path(data, path):
    for i, key in enumerate(parts := _parts(path)):
        if not isinstance(data, (dict, MappingProxyType)):
            prefix = ".".join(parts[:i]) or "$"
            raise InputFormatError(f"{path}: expected object at {prefix}, got {type(data).__name__}")
        if key not in data:
            return MISSING
        data = data[key]
    return data


def _freeze(value):
    if isinstance(value, Mapping):
        if any(not isinstance(k, str) for k in value):
            raise InputFormatError("object keys must be strings")
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(map(_freeze, value))
    if value is None or type(value) in (str, bool, int):
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise InputFormatError(f"invalid JSON value {value!r}")


def thaw(value):
    if isinstance(value, Mapping):
        return {k: thaw(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return list(map(thaw, value))
    return value


def _id(value, label="case_id"):
    if not isinstance(value, str) or not value.strip():
        raise InputFormatError(f"missing or invalid {label}")
    return value


@dataclass(frozen=True, slots=True)
class NormalizedTrace:
    case_id: str
    tool_calls: tuple = ()
    retrieved_ids: tuple = ()
    output: str = ""
    post_state: Mapping = field(default_factory=dict)
    metrics: Mapping = field(default_factory=dict)

    def __post_init__(self):
        _id(self.case_id)
        for key in _FIELDS[1:]:
            object.__setattr__(self, key, _freeze(getattr(self, key)))
        for key in ("tool_calls", "retrieved_ids"):
            if not isinstance(getattr(self, key), tuple):
                raise InputFormatError(f"{key} must be an array")
        for i, call in enumerate(self.tool_calls):
            if not isinstance(call, Mapping):
                raise InputFormatError(f"tool_calls[{i}] must be an object")
            _id(call.get("name"), f"tool_calls[{i}].name")
        for doc in self.retrieved_ids:
            _id(doc, "retrieved_ids entry")
        if not isinstance(self.output, str):
            raise InputFormatError("output must be a string")
        for key in ("post_state", "metrics"):
            if not isinstance(getattr(self, key), Mapping):
                raise InputFormatError(f"{key} must be an object")
        steps = self.metrics.get("steps", MISSING)
        if steps is not MISSING and (type(steps) is not int or steps < 0):
            raise InputFormatError("metrics.steps must be a nonnegative integer")


def _mapping(mapping):
    if not isinstance(mapping, dict):
        raise ConfigError("field_mapping must be an object")
    for key, path in mapping.items():
        if key not in (*_FIELDS, "metrics.steps"):
            raise ConfigError(f"unknown field {key}")
        _parts(path)
    return mapping


def normalize_trace(raw, field_mapping=None, preset="default"):
    from .presets import apply_preset
    mapping = _mapping({} if field_mapping is None else field_mapping)
    base = apply_preset(raw, preset)
    values = {}
    for key in _FIELDS:
        path = mapping.get(key, key)
        value = get_path(raw if key in mapping else base, path)
        if value is not MISSING:
            values[key] = value
        elif key == "case_id" or key in mapping:
            raise InputFormatError(f"missing {key} at {path}")
    if "metrics.steps" in mapping:
        metrics = values.get("metrics", {})
        if not isinstance(metrics, dict):
            raise InputFormatError("metrics must be an object")
        metrics = metrics.copy()
        steps = get_path(raw, mapping["metrics.steps"])
        metrics.pop("steps", None)
        if steps is not MISSING:
            metrics["steps"] = steps
        values["metrics"] = metrics
    return NormalizedTrace(**values)


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key}")
        result[key] = value
    return result


def _finite(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"non-finite number {token}")
    return value


def _read(path, error=InputFormatError):
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise error(f"{path}: {exc}") from exc


def _parse(text, source, error=InputFormatError):
    try:
        return json.loads(text, object_pairs_hook=_object, parse_constant=_finite, parse_float=_finite)
    except (ValueError, RecursionError) as exc:
        raise error(f"{source}: {exc}") from exc


def load_config(path="eval.config.json"):
    from .presets import SUPPORTED_PRESETS
    data = _parse(_read(Path(path), ConfigError), path, ConfigError)
    if not isinstance(data, dict) or data.keys() - {"field_mapping", "preset", "target"}:
        raise ConfigError(f"{path}: invalid configuration keys")
    preset = data.get("preset", "default")
    if not isinstance(preset, str) or preset not in SUPPORTED_PRESETS:
        raise ConfigError(f"unknown preset {preset!r}")
    target = data.get("target")
    if target is not None:
        if not isinstance(target, dict) or target.get("type") not in ("command", "http"):
            raise ConfigError("target must be an object with type command or http")
        target = target.copy()
        kind = target["type"]
        allowed = {"type", "timeout_s"} | ({"cmd", "cwd", "env"} if kind == "command" else {"url", "method", "headers"})
        if target.keys() - allowed:
            raise ConfigError("unknown target field")
        if kind == "command":
            cmd = target.get("cmd")
            if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) and x.strip() for x in cmd):
                raise ConfigError("target.cmd must be a nonempty string array")
        else:
            url = target.get("url")
            if not isinstance(url, str) or not url.startswith(("http://", "https://")) or not url.split("://", 1)[1].strip():
                raise ConfigError("target.url must be an http or https URL")
            target.setdefault("method", "POST")
        for key in ("cwd", "method"):
            if key in target and (not isinstance(target[key], str) or not target[key].strip()):
                raise ConfigError(f"target.{key} must be a nonempty string")
        for key in ("env", "headers"):
            if key in target and (not isinstance(target[key], dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in target[key].items())):
                raise ConfigError(f"target.{key} must map strings to strings")
        timeout = target.setdefault("timeout_s", 30)
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ConfigError("target.timeout_s must be positive")
    return {"field_mapping": _mapping(data.get("field_mapping", {})), "preset": preset, "target": target}


def _records(path):
    text = _read(path)
    if path.suffix.lower() == ".jsonl":
        for line, row in enumerate(text.split("\n"), 1):
            if row.strip():
                yield f"{path}:{line}", _parse(row, f"{path}:{line}")
    elif path.suffix.lower() == ".json":
        data = _parse(text, path)
        for i, row in enumerate(data if isinstance(data, list) else [data]):
            yield f"{path}[{i}]", row
    else:
        raise InputFormatError(f"{path}: expected JSON or JSONL")


def _index(paths, convert):
    result = {}
    for path in paths:
        for source, row in _records(path):
            try:
                if not isinstance(row, dict):
                    raise InputFormatError("expected object")
                key, item = convert(row)
                if key in result:
                    raise InputFormatError(f"duplicate case_id {key!r}")
                result[key] = item
            except InputFormatError as exc:
                raise InputFormatError(f"{source}: {exc}") from exc
    if not result:
        raise InputFormatError("no records found")
    return result


def load_cases(path="cases"):
    path = Path(path)
    paths = sorted(path.glob("*.jsonl")) if path.is_dir() else [path]
    return _index(paths, lambda row: (_id(row.get("case_id")), row))


def load_traces(path, field_mapping=None, preset="default"):
    def convert(row):
        trace = normalize_trace(row, field_mapping, preset)
        return trace.case_id, trace

    return _index([Path(path)], convert)
