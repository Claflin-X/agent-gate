"""Adapters for selected offline platform export shapes."""
from .config import ConfigError, InputFormatError, _parse

SUPPORTED_PRESETS = ("default", "openai_chat", "langfuse", "dify")


def _array(value, path):
    if not isinstance(value, list):
        raise InputFormatError(f"{path}: expected array")
    return value


def _obj(value, path):
    if not isinstance(value, dict):
        raise InputFormatError(f"{path}: expected object")
    return value


def _calls(items, path, openai=False):
    result = []
    for i, item in enumerate(_array(items, path)):
        label = f"{path}[{i}]"
        item = _obj(item, label)
        fn = _obj(item.get("function"), label + ".function") if openai else item
        name = fn.get("name") if openai else fn.get("name", fn.get("tool_name", fn.get("tool")))
        call = {"name": name}
        args = fn.get("arguments", fn.get("input", fn.get("tool_input")))
        if openai and isinstance(args, str):
            args = _parse(args, label + ".function.arguments")
            if not isinstance(args, dict):
                raise InputFormatError(f"{label}.function.arguments: expected JSON object")
        if openai and args is not None and not isinstance(args, dict):
            raise InputFormatError(f"{label}.function.arguments: expected object")
        if args is not None:
            call["arguments"] = args
        result.append(call)
    return result


def _ids(resources, path):
    result = []
    for i, item in enumerate(_array(resources, path)):
        if isinstance(item, str):
            result.append(item)
        elif isinstance(item, dict):
            doc = item.get("document_id", item.get("id"))
            if doc is not None:
                result.append(doc)
        else:
            raise InputFormatError(f"{path}[{i}]: expected document object or id")
    return result


def apply_preset(raw, preset="default"):
    if not isinstance(preset, str) or preset not in SUPPORTED_PRESETS:
        raise ConfigError(f"unknown preset {preset!r}")
    _obj(raw, "record")
    if preset == "default":
        return raw
    out = {k: raw[k] for k in ("case_id", "id", "retrieved_ids", "post_state", "metrics") if k in raw}
    if "case_id" not in out and "id" in out:
        out["case_id"] = out["id"]
    if preset == "openai_chat":
        if "choices" in raw:
            choices = _array(raw["choices"], "choices")
            if not choices:
                raise InputFormatError("choices: expected nonempty array")
            msg = _obj(_obj(choices[0], "choices[0]").get("message"), "choices[0].message")
            path = "choices[0].message"
        else:
            msg = _obj(raw.get("message"), "message")
            path = "message"
        if msg.get("content") is not None:
            out["output"] = msg["content"]
        out["tool_calls"] = _calls(msg.get("tool_calls", []), path + ".tool_calls", True)
    elif preset == "langfuse":
        key = "observations" if "observations" in raw else "spans"
        nodes = _array(raw.get(key, []), key)
        calls, ids = [], []
        for i, node in enumerate(nodes):
            label = f"{key}[{i}]"
            node = _obj(node, label)
            kind = str(node.get("type", "")).upper()
            name = node.get("tool_name", node.get("name"))
            if kind == "TOOL" or ("tool_name" in node and ("input" in node or "tool_input" in node)):
                call = {"name": name}
                if "input" in node or "tool_input" in node:
                    call["arguments"] = node.get("input", node.get("tool_input"))
                calls.append(call)
            if kind in ("RETRIEVER", "RETRIEVAL"):
                docs = node.get("output", [])
                if isinstance(docs, dict):
                    docs = docs.get("documents", docs.get("resources", []))
                ids.extend(_ids(docs, label + ".output"))
        out["tool_calls"] = calls
        if ids or "retrieved_ids" not in out:
            out["retrieved_ids"] = ids
        if "output" in raw:
            out["output"] = raw["output"]
    else:
        data = _obj(raw.get("data", {}), "data")
        output = raw.get("answer", data.get("outputs", ""))
        if isinstance(output, dict):
            output = output.get("answer", output.get("output", ""))
        out["output"] = output
        calls = raw.get("agent_thoughts", raw.get("tool_calls", data.get("tool_calls", [])))
        out["tool_calls"] = _calls(calls, "agent_thoughts/tool_calls")
        metadata = _obj(raw.get("metadata", {}), "metadata")
        if "retriever_resources" in metadata:
            out["retrieved_ids"] = _ids(metadata["retriever_resources"], "metadata.retriever_resources")
    return out
