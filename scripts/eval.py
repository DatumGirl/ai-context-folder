#!/usr/bin/env python3
"""Run offline sample tasks and report lint and canary results."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from ctxfolder.core import ContextError
from ctxfolder.drafting import run_draft
from ctxfolder.lint import lint
from ctxfolder.providers import MockProvider


def evaluate(root: Path, tasks_path: Path) -> dict:
    issues = lint(root)
    errors = sum(i.severity == "error" for i in issues)
    warnings = sum(i.severity == "warning" for i in issues)
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))
    if not isinstance(tasks, list) or not tasks:
        raise ContextError("The evaluation tasks file must contain a non-empty JSON list.")

    results = []
    controls = []
    for index, task in enumerate(tasks):
        if not isinstance(task, dict) or not isinstance(task.get("prompt"), str):
            raise ContextError(f"Invalid evaluation task at index {index}.")
        name = str(task.get("id", index + 1))
        try:
            draft = run_draft(root, task["prompt"], MockProvider(), seed="eval-" + name)
            expected = task.get("expected_files", [])
            missing = [f for f in expected if f not in draft.files]
            results.append({
                "id": name,
                "canary_passed": bool(draft.canary_passed),
                "estimated_tokens": draft.estimated_tokens,
                "missing_expected_files": missing,
            })
            control = run_draft(
                root, task["prompt"], MockProvider(fail_canary=True),
                seed="control-" + name,
            )
            controls.append({"id": name, "detected": control.canary_passed is False})
        except ContextError as exc:
            results.append({
                "id": name,
                "canary_passed": False,
                "estimated_tokens": 0,
                "missing_expected_files": [],
                "error": str(exc),
            })

    passed = sum(r["canary_passed"] for r in results)
    detected = sum(c["detected"] for c in controls)
    retrieval_ok = all(not r["missing_expected_files"] and "error" not in r for r in results)
    ok = (
        errors == 0
        and passed == len(results)
        and detected == len(results)
        and retrieval_ok
    )
    return {
        "ok": ok,
        "provider": "mock",
        "note": "Offline mock results test the workflow, not the quality or instruction-following of a real model.",
        "lint": {
            "errors": errors,
            "warnings": warnings,
            "issues": [i.as_dict() for i in issues],
        },
        "tasks": len(results),
        "canary_passed": passed,
        "canary_pass_rate": passed / len(results),
        "negative_controls_detected": detected,
        "negative_controls": len(controls),
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", type=Path, default=PROJECT / "context")
    parser.add_argument("--tasks", type=Path, default=PROJECT / "scripts" / "tasks.json")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--output", type=Path, help="also save a JSON report to this path")
    args = parser.parse_args(argv)
    try:
        report = evaluate(args.context, args.tasks)
        if args.output:
            output = args.output.resolve()
            try:
                output.relative_to(args.context.resolve())
            except ValueError:
                pass
            else:
                raise ContextError("Save evaluation reports outside the context folder.")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except (ContextError, OSError, json.JSONDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Lint: {report['lint']['errors']} error(s), {report['lint']['warnings']} warning(s).")
        for issue in report["lint"]["issues"]:
            print(f"  {issue['severity'].upper()} [{issue['code']}] {issue['path']}: {issue['message']}")
        for r in report["results"]:
            status = "PASS" if r["canary_passed"] else "FAIL"
            extra = ""
            if r["missing_expected_files"]:
                extra = " missing context: " + ", ".join(r["missing_expected_files"])
            if "error" in r:
                extra += " error: " + r["error"]
            print(f"{r['id']}: canary {status}; estimated tokens {r['estimated_tokens']}{extra}")
        print(
            f"Canary pass rate: {report['canary_passed']}/{report['tasks']} "
            f"({report['canary_pass_rate']:.0%})"
        )
        print(
            f"Missing canaries detected in negative controls: "
            f"{report['negative_controls_detected']}/{report['negative_controls']}"
        )
        print(report["note"])
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
