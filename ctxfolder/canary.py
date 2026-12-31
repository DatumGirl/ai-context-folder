from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from .core import ContextError

MARKER_RE = re.compile(r"\[\[CANARY-[a-f0-9]{8,64}\]\]")
PREFIX = "Finish your response with this exact line, after everything else:"


@dataclass(frozen=True)
class CanaryResult:
    passed: bool
    reason: str


def make_marker(seed: str | None = None) -> str:
    if seed is None:
        token = secrets.token_hex(4)
    else:
        token = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]
    return f"[[CANARY-{token}]]"


def validate_marker(marker: str) -> str:
    if not isinstance(marker, str) or not MARKER_RE.fullmatch(marker):
        raise ContextError(f"Invalid canary marker: {marker!r}")
    return marker


def insert(prompt: str, seed: str | None = None) -> tuple[str, str]:
    if not prompt.strip():
        raise ContextError("Cannot insert a canary into an empty prompt.")
    if MARKER_RE.search(prompt):
        raise ContextError("The prompt already contains a canary. Use the original prompt to create a new one.")
    marker = make_marker(seed)
    instruction = (
        "=== INSTRUCTION CHECK ===\n"
        f"{PREFIX}\n{marker}\n"
        "=== END INSTRUCTION CHECK ===\n\n"
    )
    # Bury the check inside the prompt, between context and the task when possible.
    task_at = prompt.find("=== TASK ===")
    if task_at >= 0:
        return prompt[:task_at] + instruction + prompt[task_at:], marker
    lines = prompt.splitlines(keepends=True)
    middle = len(lines) // 2
    before = "".join(lines[:middle])
    after = "".join(lines[middle:])
    if before and not before.endswith("\n"):
        before += "\n"
    return before + "\n" + instruction + after, marker


def check(output: str, marker: str) -> CanaryResult:
    validate_marker(marker)
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if not lines:
        return CanaryResult(False, "The output is empty.")
    occurrences = output.count(marker)
    if lines[-1] == marker and occurrences == 1:
        return CanaryResult(True, "The expected canary is the final line.")
    if occurrences > 1:
        return CanaryResult(False, "The canary appears more than once.")
    if occurrences == 1:
        return CanaryResult(False, "The canary is present but is not alone on the final line.")
    return CanaryResult(False, "The expected canary is missing. Review the entire draft.")


def strip(output: str, marker: str) -> str:
    result = check(output, marker)
    if not result.passed:
        raise ContextError(result.reason)
    lines = output.rstrip().splitlines()
    return "\n".join(lines[:-1]).rstrip() + "\n"


def serialize(marker: str) -> str:
    return json.dumps({"version": 1, "marker": validate_marker(marker)}, indent=2) + "\n"


def load(path: Path) -> str:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContextError(f"Cannot read canary state {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ContextError(f"Invalid canary state: {path}")
    return validate_marker(data.get("marker", ""))
