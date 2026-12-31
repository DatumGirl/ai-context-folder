from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import canary
from .core import ContextError
from .guard import guard
from .lint import lint
from .prompt import build_prompt, estimate_tokens
from .providers import Provider


@dataclass
class DraftResult:
    output: str
    provider: str
    model: str
    estimated_tokens: int
    files: list[str]
    marker: str | None
    canary_passed: bool | None
    canary_reason: str
    saved: str | None = None


def run_draft(
    root: Path,
    task: str,
    provider: Provider,
    *,
    include: list[str] | None = None,
    include_all: bool = False,
    max_files: int = 3,
    lessons: int = 5,
    max_tokens: int | None = None,
    use_canary: bool = True,
    seed: str | None = None,
    save: str | None = None,
) -> DraftResult:
    errors = [i for i in lint(root) if i.severity == "error"]
    if errors:
        raise ContextError("Fix context lint errors before drafting:\n" + "\n".join(map(str, errors)))
    built = build_prompt(root, task, include, include_all, max_files, lessons, max_tokens=None)
    prompt = built.text
    marker = None
    if use_canary:
        prompt, marker = canary.insert(prompt, seed=seed)
    tokens = estimate_tokens(prompt)
    if max_tokens is not None:
        if max_tokens <= 0:
            raise ContextError("max-tokens must be greater than zero.")
        if tokens > max_tokens:
            raise ContextError(f"Prompt is about {tokens} tokens, over the limit of {max_tokens}.")

    # Reject a forbidden save destination before making a paid request.
    if save:
        from .core import load_policy
        level = load_policy(root).level(save)
        if level != "editable":
            raise ContextError(f"Cannot save a draft to {save}: it is {level}. Use drafts/.")

    output = provider.generate(prompt)
    passed = None
    reason = "Canary disabled."
    if marker:
        checked = canary.check(output, marker)
        passed, reason = checked.passed, checked.reason

    result = DraftResult(
        output=output,
        provider=provider.name,
        model=provider.model,
        estimated_tokens=tokens,
        files=[f["path"] for f in built.files],
        marker=marker,
        canary_passed=passed,
        canary_reason=reason,
    )
    if save and passed is not False:
        content = canary.strip(output, marker) if marker else output
        report = guard(root, {save: content.encode("utf-8")}, apply=True)
        if not report.allowed:
            raise ContextError(report.render().strip())
        result.saved = save
    return result
