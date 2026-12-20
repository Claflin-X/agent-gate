"""Small, closed JSON Schema subset. Invalid schemas are configuration errors."""
import json
import math
import re

from .config import ConfigError


def is_number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def json_equal(a, b):
    if type(a) is not type(b):
        return is_number(a) and is_number(b) and a == b
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(json_equal(x, y) for x, y in zip(a, b))
    return a == b


_TYPES = {
    "object": dict, "array": list, "string": str, "integer": int,
    "boolean": bool, "null": type(None),
}
_KEYWORDS = {
    "type", "required", "properties", "enum", "pattern", "minimum", "maximum",
    "minLength", "maxLength", "items", "additionalProperties",
}


def check_pattern(pattern):
    try:
        re.compile(pattern)
    except (TypeError, re.error, OverflowError, RecursionError) as exc:
        raise ConfigError(f"invalid regex {pattern!r}: {exc}") from exc


def check_schema(schema, path="$"):
    if not isinstance(schema, dict):
        raise ConfigError(f"{path}: expected schema object")
    unknown = schema.keys() - _KEYWORDS
    if unknown:
        raise ConfigError(f"{path}: unsupported keywords {sorted(unknown)}")
    if "type" in schema:
        kind = schema["type"]
        if not isinstance(kind, str) or kind not in (*_TYPES, "number"):
            raise ConfigError(f"{path}: invalid type {kind!r}")
    required = schema.get("required", [])
    if not isinstance(required, list) or not all(isinstance(k, str) for k in required):
        raise ConfigError(f"{path}: required must be a string array")
    props = schema.get("properties", {})
    if not isinstance(props, dict):
        raise ConfigError(f"{path}: properties must be an object")
    for name, sub in props.items():
        check_schema(sub, f"{path}.properties.{name}")
    if "items" in schema:
        check_schema(schema["items"], f"{path}.items")
    extra = schema.get("additionalProperties", True)
    if not isinstance(extra, bool):
        check_schema(extra, f"{path}.additionalProperties")
    if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
        raise ConfigError(f"{path}: enum must be a nonempty array")
    if "pattern" in schema:
        if not isinstance(schema["pattern"], str):
            raise ConfigError(f"{path}: pattern must be a string")
        check_pattern(schema["pattern"])
    for key in ("minimum", "maximum"):
        if key in schema and not is_number(schema[key]):
            raise ConfigError(f"{path}: invalid {key}")
    for key in ("minLength", "maxLength"):
        value = schema.get(key, 0)
        if type(value) is not int or value < 0:
            raise ConfigError(f"{path}: invalid {key}")


def _child(path, key):
    return f"{path}.{key}" if key.isidentifier() else f"{path}[{json.dumps(key)}]"


def _validate(value, schema, path):
    kind = schema.get("type")
    if kind is not None:
        valid = is_number(value) if kind == "number" else type(value) is _TYPES[kind]
        if not valid:
            yield f"{path}: expected {kind}, got {value!r}"
            return
    if "enum" in schema and not any(json_equal(value, e) for e in schema["enum"]):
        yield f"{path}: outside enum"
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                yield f"{_child(path, key)}: required key missing"
        for key, item in value.items():
            sub = props.get(key, schema.get("additionalProperties", True))
            if sub is False:
                yield f"{_child(path, key)}: additional property forbidden"
            elif sub is not True:
                yield from _validate(item, sub, _child(path, key))
    elif isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            yield from _validate(item, schema["items"], f"{path}[{i}]")
    elif isinstance(value, str):
        if "pattern" in schema and not re.search(schema["pattern"], value):
            yield f"{path}: pattern mismatch"
        if len(value) < schema.get("minLength", 0):
            yield f"{path}: below minLength"
        if len(value) > schema.get("maxLength", len(value)):
            yield f"{path}: above maxLength"
    elif is_number(value):
        if value < schema.get("minimum", value):
            yield f"{path}: below minimum"
        if value > schema.get("maximum", value):
            yield f"{path}: above maximum"
    elif type(value) is float:
        yield f"{path}: non-finite number"


def validate(value, schema):
    check_schema(schema)
    return list(_validate(value, schema, "$"))
