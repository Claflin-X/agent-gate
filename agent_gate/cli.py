"""Command-line entry points for offline and black-box evaluation."""
import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
import zipapp

from .assertions import evaluate
from .config import ConfigError, InputFormatError, _parse, _read, load_cases, load_config, load_traces
from .report import DEFAULT_KEYS, diff_failed, diff_reports, make_report, render


def _write(path, content):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(content, encoding="utf-8")


def _init(directory, force):
    root = Path(directory)
    files = {
        "eval.config.json": "{\n  \"field_mapping\": {}\n}\n",
        "cases/sample.jsonl": '\n'.join((
            json.dumps({"case_id": "pass", "rules": {"must_contain": ["hello"]}}),
            json.dumps({"case_id": "warning", "rules": {"must_call": ["search"]}, "rule_severity": {"must_call": "diagnostic"}}))) + '\n',
        "traces/sample.jsonl": '\n'.join((
            json.dumps({"case_id": "pass", "output": "hello"}),
            json.dumps({"case_id": "warning", "tool_calls": []}))) + '\n',
        "README.md": "# agent-gate sample\n\nThe pass case succeeds; warning demonstrates a diagnostic failure that does not block the gate.\n\nRun: `python -m agent_gate audit --config eval.config.json --cases cases/sample.jsonl --traces traces/sample.jsonl`\n",
    }
    existing = [root / name for name in files if (root / name).exists()]
    if existing and not force:
        raise InputFormatError("refusing to overwrite: " + ", ".join(map(str, existing)))
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, content)


def _pack(out):
    destination = Path(out).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parent
    if not source.is_dir():
        raise InputFormatError("pack must be run from the source package")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        package = root / "agent_gate"
        package.mkdir()
        for path in sorted(source.glob("*.py")):
            shutil.copyfile(path, package / path.name)
        _write(root / "__main__.py", "from agent_gate.cli import main\nraise SystemExit(main())\n")
        zipapp.create_archive(root, target=destination, interpreter="/usr/bin/env python3")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agent-gate")
    subs = parser.add_subparsers(dest="command", required=True)
    init = subs.add_parser("init", help="create a minimal offline example")
    init.add_argument("--dir", default=".")
    init.add_argument("--force", action="store_true")
    audit = subs.add_parser("audit", help="evaluate offline traces")
    audit.add_argument("--traces", required=True)
    run = subs.add_parser("run", help="execute a trusted command or HTTP target")
    run.add_argument("--save-traces", help="save valid responses as JSONL")
    run.add_argument("--fail-fast", action="store_true")
    for command in (audit, run):
        command.add_argument("--config", required=True)
        command.add_argument("--cases", required=True)
        command.add_argument("--save-baseline")
        command.add_argument("--redact", nargs="*", metavar="KEY", help="redact standard keys and optionally additional keys")
    diff = subs.add_parser("diff", help="compare two JSON reports")
    diff.add_argument("--baseline", required=True)
    diff.add_argument("--current", required=True)
    for command in (audit, run, diff):
        command.add_argument("--format", choices=("text", "md", "json"), default="text")
        command.add_argument("--out")
    pack = subs.add_parser("pack", help="build a standard-library zipapp from source")
    pack.add_argument("--out", default="dist/agent-gate.pyz")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            _init(args.dir, args.force)
            return 0
        if args.command == "pack":
            _pack(args.out)
            return 0
        if args.command in ("audit", "run"):
            config = load_config(args.config)
            cases = load_cases(args.cases)
            if args.command == "run":
                from .runner import run_cases
                results, traces = run_cases(cases, config, fail_fast=args.fail_fast)
                if args.save_traces:
                    _write(args.save_traces, "".join(json.dumps(row) + "\n" for row in traces))
            else:
                results = evaluate(cases, load_traces(args.traces, field_mapping=config["field_mapping"], preset=config["preset"]))
            keys = () if args.redact is None else (*DEFAULT_KEYS, *args.redact)
            report = make_report(results, keys)
            code = int(any(not case["passed"] for case in results))
            if args.save_baseline:
                _write(args.save_baseline, render(report, "json"))
        else:
            baseline = _parse(_read(Path(args.baseline)), args.baseline)
            current = _parse(_read(Path(args.current)), args.current)
            report = diff_reports(baseline, current)
            code = int(diff_failed(report))
        output = render(report, args.format)
        if args.out:
            _write(args.out, output)
        else:
            sys.stdout.write(output)
        return code
    except (ConfigError, InputFormatError, OSError, UnicodeError, ValueError, RecursionError) as exc:
        print(f"agent-gate: {exc}", file=sys.stderr)
        return 2
