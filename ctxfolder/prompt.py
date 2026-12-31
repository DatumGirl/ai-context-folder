from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .core import ContextError, read_text, safe_path, snapshot

STOPWORDS = set("""
a an and are as at be by can do for from how i in is it me my of on or our
please that the their this to we what with write create draft make give me
about your you want some one an into using use
""".split())


def estimate_tokens(text: str) -> int:
    """Rough provider-independent estimate: about four characters per token."""
    if not text:
        return 0
    return math.ceil(len(text) / 4)


def _terms(text: str) -> set[str]:
    result = set()
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        if word in STOPWORDS or len(word) < 3:
            continue
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        result.add(word)
    return result


def _expand(terms: set[str], text: str) -> set[str]:
    expanded = set(terms)
    raw = set(re.findall(r"[a-z0-9]+", text.lower()))
    groups = [
        {"ad", "ads", "advert", "advertisement", "social", "campaign", "post"},
        {"email", "emails", "newsletter", "welcome", "inbox"},
        {"privacy", "private", "safe", "safety", "security", "faq"},
    ]
    for group in groups:
        if (raw | terms) & group:
            expanded |= _terms(" ".join(group)) | group
    return expanded


@dataclass
class BuiltPrompt:
    text: str
    files: list[dict]
    estimated_tokens: int

    def as_dict(self) -> dict:
        data = asdict(self)
        data["token_estimate_method"] = "characters / 4, rounded up"
        return data


def build_prompt(
    root: Path,
    task: str,
    include: list[str] | None = None,
    include_all: bool = False,
    max_files: int = 3,
    lessons: int = 5,
    max_tokens: int | None = None,
) -> BuiltPrompt:
    if not task.strip():
        raise ContextError("The task cannot be empty.")
    if max_files < 0 or lessons < 0:
        raise ContextError("max-files and lessons must be zero or greater.")
    if max_tokens is not None and max_tokens <= 0:
        raise ContextError("max-tokens must be greater than zero.")

    available = snapshot(root)
    selected: dict[str, str] = {}

    def add(rel: str, content: str | None = None) -> None:
        safe_path(root, rel)
        if not rel.endswith(".md"):
            raise ContextError(f"Only Markdown context files can be included: {rel}")
        selected[rel] = read_text(root, rel) if content is None else content

    for rel in ("AGENTS.md", "brand/voice.md", "product/facts.md"):
        add(rel)

    excluded = {"AGENTS.md", "CLAUDE.md", "GEMINI.md", "lessons/lessons.md"}
    candidates = [
        rel for rel in available
        if rel.endswith(".md")
        and rel not in excluded
        and rel not in selected
        and not rel.startswith(("drafts/", "proposals/"))
    ]
    task_terms = _expand(_terms(task), task)
    scored = []
    for rel in candidates:
        text = read_text(root, rel)
        name_terms = _terms(rel.replace("/", " ").replace("_", " ").replace("-", " "))
        score = len(task_terms & _terms(text)) + 3 * len(task_terms & name_terms)
        scored.append((score, rel))
    scored.sort(key=lambda item: (-item[0], item[1]))

    if include_all:
        for rel in candidates:
            add(rel)
    else:
        chosen = [rel for score, rel in scored if score > 0][:max_files]
        # Always give the model an audience description and a good example if available.
        for directory in ("audience/", "examples/"):
            matching = [rel for _, rel in scored if rel.startswith(directory)]
            if matching and not any(c.startswith(directory) for c in chosen):
                chosen.append(matching[0])
        for rel in chosen:
            add(rel)

    if lessons:
        lesson_text = read_text(root, "lessons/lessons.md")
        supported = [
            line for line in lesson_text.splitlines()
            if re.match(r"^- \d{4}-\d{2}-\d{2} \| status=supported \|", line)
        ]
        recent = supported[-lessons:]
        if recent:
            add("lessons/lessons.md", "# Recent supported lessons\n\n" + "\n".join(recent) + "\n")

    for rel in include or []:
        add(rel)

    chunks = []
    manifest = []
    for rel, content in selected.items():
        chunks.append(f"=== {rel} ===\n{content.rstrip()}\n")
        manifest.append({"path": rel, "estimated_tokens": estimate_tokens(content)})
    chunks.append(
        "=== TASK ===\n"
        + task.strip()
        + "\n\nReturn only the requested draft. Follow the root guide. "
        "Do not change or claim to change any context files.\n"
    )
    text = "\n".join(chunks)
    total = estimate_tokens(text)
    if max_tokens is not None and total > max_tokens:
        raise ContextError(
            f"Prompt is about {total} tokens, over the limit of {max_tokens}. "
            "Reduce --max-files or --lessons, or shorten the context."
        )
    return BuiltPrompt(text=text, files=manifest, estimated_tokens=total)
