from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

from . import __version__, canary
from .core import ContextError, atomic_write, is_inside, safe_path, snapshot
from .drafting import run_draft
from .guard import compare_snapshots, guard, guard_git
from .lessons import add_lesson
from .lint import lint
from .prompt import build_prompt, estimate_tokens
from .providers import MockProvider, get_provider


def _positive(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive integer") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--context", default=argparse.SUPPRESS, metavar="DIR",
        help="context folder (default: CTXFOLDER_CONTEXT, ./context, or current folder)",
    )
    parser = argparse.ArgumentParser(
        prog="ctxfolder",
        description="Maintain and use a portable folder of AI context.",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("lint", parents=[common], help="check the context folder")
    p.add_argument("--strict", action="store_true", help="treat warnings as failures")
    p.add_argument("--json", action="store_true")
    p.add_argument("--max-words", type=_positive)
    p.add_argument("--max-lines", type=_positive)

    def prompt_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("task", help="what you want the model to write")
        p.add_argument("--include", action="append", default=[], metavar="FILE", help="include an additional context file")
        p.add_argument("--all", action="store_true", help="include all core context files")
        p.add_argument("--max-files", type=int, default=3, help="number of task-specific files to select (default: 3)")
        p.add_argument("--lessons", type=int, default=5, help="number of recent supported lessons (default: 5)")
        p.add_argument("--max-tokens", type=_positive, help="fail if the estimated prompt size exceeds this")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("build-prompt", parents=[common], help="assemble context for a task")
    prompt_options(p)
    p.add_argument("--output", "-o", metavar="FILE", help="write the prompt to a file outside context/")

    p = sub.add_parser("canary", parents=[common], help="insert or check a Van Halen-style instruction")
    cs = p.add_subparsers(dest="canary_command", required=True)
    ci = cs.add_parser("insert", help="insert a canary into a prompt")
    ci.add_argument("input", nargs="?", default="-", help="prompt file, or - for stdin")
    ci.add_argument("--output", "-o", metavar="FILE")
    ci.add_argument("--state", default="runs/canary.json", help="where to store the expected marker")
    ci.add_argument("--seed", help="make the marker deterministic for tests")
    cc = cs.add_parser("check", help="check a model response")
    cc.add_argument("input", nargs="?", default="-", help="response file, or - for stdin")
    group = cc.add_mutually_exclusive_group()
    group.add_argument("--state", default="runs/canary.json")
    group.add_argument("--marker", help="expected marker, instead of a state file")
    cc.add_argument("--strip", action="store_true", help="print the response without the canary if it passes")

    p = sub.add_parser("guard", parents=[common], help="review a proposed change; dry run unless --apply")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--file", metavar="PATH", help="one file relative to the context folder")
    mode.add_argument("--proposed-dir", metavar="DIR", help="complete proposed copy; missing files count as deletions")
    mode.add_argument("--git", action="store_true", help="review existing changes against a Git revision")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--proposed", metavar="FILE", help="file containing the new content for --file")
    source.add_argument("--delete", action="store_true", help="propose deleting --file")
    p.add_argument("--base", help="Git revision for --git (default: HEAD)")
    p.add_argument("--apply", action="store_true", help="apply all changes only if every change is allowed")

    p = sub.add_parser("lesson", parents=[common], help="record lessons")
    ls = p.add_subparsers(dest="lesson_command", required=True)
    la = ls.add_parser("add", parents=[common], help="append a dated lesson")
    la.add_argument("text")
    la.add_argument("--evidence", default="", help="observed result supporting the lesson")
    la.add_argument("--source", default="", help="where the lesson came from")
    la.add_argument("--date", help="YYYY-MM-DD; default is today in America/Chicago")

    p = sub.add_parser("draft", parents=[common], help="generate a draft; offline mock by default")
    prompt_options(p)
    p.add_argument("--provider", help="mock, openai, anthropic, gemini, or a registered plugin")
    p.add_argument("--model", help="model name for the chosen provider")
    p.add_argument("--no-canary", action="store_true")
    p.add_argument("--seed", help="deterministic canary for reproducible tests")
    p.add_argument("--mock-fail-canary", action="store_true", help="simulate a mock response that misses the canary")
    p.add_argument("--save", metavar="PATH", help="save an accepted draft inside context/, e.g. drafts/ad.md")
    return parser


def _root(args: argparse.Namespace) -> Path:
    explicit = getattr(args, "context", None) or os.environ.get("CTXFOLDER_CONTEXT")
    if explicit:
        root = Path(explicit)
    elif Path("context").is_dir():
        root = Path("context")
    elif Path("AGENTS.md").is_file():
        root = Path(".")
    else:
        raise ContextError("No context folder found. Run from the project root or pass --context DIR.")
    if not root.is_dir():
        raise ContextError(f"Context folder not found: {root}")
    return root


def _read_input(value: str) -> str:
    if value == "-":
        return sys.stdin.read()
    try:
        return Path(value).read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ContextError(f"File is not UTF-8 text: {value}") from exc


def _external_output(root: Path, value: str) -> Path:
    path = Path(value)
    if is_inside(path, root):
        raise ContextError(f"Write this file outside the context folder: {value}. Use guard to change context files.")
    return path


def _write(path: Path, text: str) -> None:
    atomic_write(path, text.encode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        # Canary operations work on standalone files and do not require a context folder.
        if args.command == "canary":
            return _canary(args)
        root = _root(args)

        if args.command == "lint":
            issues = lint(root, args.max_words, args.max_lines)
            errors = sum(i.severity == "error" for i in issues)
            warnings = sum(i.severity == "warning" for i in issues)
            failed = bool(errors or (args.strict and warnings))
            if args.json:
                print(json.dumps({
                    "ok": not failed,
                    "errors": errors,
                    "warnings": warnings,
                    "issues": [i.as_dict() for i in issues],
                }, indent=2))
            else:
                for issue in issues:
                    print(issue)
                print(f"Lint: {errors} error(s), {warnings} warning(s).")
            return 1 if failed else 0

        if args.command == "build-prompt":
            built = build_prompt(root, args.task, args.include, args.all, args.max_files, args.lessons, args.max_tokens)
            if args.output:
                if args.json:
                    parser.error("--json and --output cannot be combined")
                _write(_external_output(root, args.output), built.text)
            if args.json:
                print(json.dumps(built.as_dict(), indent=2))
            else:
                if not args.output:
                    sys.stdout.write(built.text)
                names = ", ".join(f["path"] for f in built.files)
                print(f"Context files: {names}", file=sys.stderr)
                print(f"Estimated tokens: {built.estimated_tokens} (about 4 characters per token)", file=sys.stderr)
            return 0

        if args.command == "guard":
            if args.file:
                if not args.proposed and not args.delete:
                    parser.error("guard --file requires --proposed or --delete")
            elif args.proposed or args.delete:
                parser.error("--proposed and --delete require --file")
            if args.base and not args.git:
                parser.error("--base requires --git")
            if args.git:
                if args.apply:
                    parser.error("--git only reviews existing changes; it cannot be combined with --apply")
                report = guard_git(root, args.base or "HEAD")
            else:
                if args.file:
                    safe_path(root, args.file)
                    content = None if args.delete else Path(args.proposed).read_bytes()
                    proposed = {args.file: content}
                else:
                    proposed_dir = Path(args.proposed_dir)
                    if not proposed_dir.is_dir():
                        raise ContextError(f"Proposed folder not found: {proposed_dir}")
                    proposed = compare_snapshots(snapshot(root), snapshot(proposed_dir))
                report = guard(root, proposed, apply=args.apply)
            sys.stdout.write(report.render())
            return 0 if report.allowed else 1

        if args.command == "lesson":
            entry = add_lesson(root, args.text, args.evidence, args.source, args.date)
            sys.stdout.write(entry)
            return 0

        if args.command == "draft":
            provider = get_provider(args.provider, args.model)
            if args.mock_fail_canary:
                if not isinstance(provider, MockProvider):
                    raise ContextError("--mock-fail-canary only works with the mock provider.")
                provider.fail_canary = True
            result = run_draft(
                root, args.task, provider,
                include=args.include, include_all=args.all,
                max_files=args.max_files, lessons=args.lessons,
                max_tokens=args.max_tokens, use_canary=not args.no_canary,
                seed=args.seed, save=args.save,
            )
            if args.json:
                print(json.dumps(asdict(result), indent=2))
            else:
                sys.stdout.write(result.output)
                if not result.output.endswith("\n"):
                    print()
                print(f"Provider: {result.provider}; model: {result.model}; estimated input tokens: {result.estimated_tokens}", file=sys.stderr)
                if result.canary_passed is not None:
                    print(f"Canary: {'PASS' if result.canary_passed else 'FAIL'} - {result.canary_reason}", file=sys.stderr)
                if result.saved:
                    print(f"Saved: {result.saved} (canary removed)", file=sys.stderr)
            return 1 if result.canary_passed is False else 0

        parser.error("unknown command")
    except (ContextError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 2


def _canary(args: argparse.Namespace) -> int:
    explicit = getattr(args, "context", None) or os.environ.get("CTXFOLDER_CONTEXT")
    if explicit:
        root = Path(explicit)
    elif Path("context").is_dir():
        root = Path("context")
    elif Path("AGENTS.md").is_file():
        root = Path(".")
    else:
        root = None

    content = _read_input(args.input)
    if args.canary_command == "insert":
        prompt, marker = canary.insert(content, seed=args.seed)
        state = Path(args.state)
        output = Path(args.output) if args.output else None
        if root is not None:
            _external_output(root, str(state))
            if output is not None:
                _external_output(root, str(output))
        if output is not None and output.resolve() == state.resolve():
            raise ContextError("The output file and canary state file must be different.")
        if args.input != "-" and Path(args.input).resolve() == state.resolve():
            raise ContextError("The input file and canary state file must be different.")
        _write(state, canary.serialize(marker))
        if output is not None:
            _write(output, prompt)
        else:
            sys.stdout.write(prompt)
        print(f"Canary state: {state}; estimated tokens: {estimate_tokens(prompt)}", file=sys.stderr)
        return 0

    marker = canary.validate_marker(args.marker) if args.marker else canary.load(Path(args.state))
    result = canary.check(content, marker)
    if result.passed and args.strip:
        sys.stdout.write(canary.strip(content, marker))
    else:
        print(f"Canary: {'PASS' if result.passed else 'FAIL'} - {result.reason}")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
