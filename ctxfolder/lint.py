from __future__ import annotations

import posixpath
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .core import (
    REQUIRED_DIRS,
    REQUIRED_FILES,
    ContextError,
    load_policy,
    safe_path,
    snapshot,
)


@dataclass(frozen=True)
class Issue:
    severity: str
    code: str
    path: str
    line: int
    message: str

    def as_dict(self) -> dict:
        return asdict(self)

    def __str__(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"{self.severity.upper()} [{self.code}] {where}: {self.message}"


VAGUE_PATTERNS = [
    r"(?:don't|do not|never|avoid)\s+(?:sound(?:ing)?|be(?:ing)?|writ(?:e|ing))\s+(?:too\s+)?(?:generic|robotic|ai-generated|corporate|boring|vague)",
    r"(?:don't|do not|never|avoid)\s+(?:add(?:ing)?|us(?:e|ing))\s+(?:any\s+)?(?:fluff|filler)",
    r"write\s+(?:clearly|well|naturally|engagingly)",
    r"(?:keep|make)\s+(?:the\s+|your\s+)?(?:tone|voice|writing|copy|it|this)\s+(?:sharp|persuasive|engaging|professional|catchy|good|interesting)",
    r"be\s+(?:authentic|creative|engaging|persuasive|professional)\b",
    r"(?:don't|do not|never)\s+make\s+(?:any\s+)?mistakes",
    r"make\s+it\s+pop\b",
]
VAGUE = re.compile(r"\b(?:" + "|".join(VAGUE_PATTERNS) + r")", re.IGNORECASE)

INLINE_LINK = re.compile(r"""!?\[[^\]\n]*\]\(\s*(<[^>\n]+>|(?:[^()\s]|\([^()\s]*\))+)(?:\s+["'][^\n]*?["'])?\s*\)""")
REF_DEF = re.compile(r"^\s{0,3}\[([^\]]+)\]:\s*(<[^>]+>|\S+)")
REF_USE = re.compile(r"!?\[([^\]\n]+)\]\[([^\]\n]*)\]")


def _content_lines(text: str) -> list[tuple[int, str]]:
    """Return lines outside fenced code blocks."""
    result = []
    fence = ""
    for n, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if m:
            marker = m.group(1)
            if not fence:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence) and not line.strip()[len(marker):].strip():
                fence = ""
            continue
        if not fence:
            result.append((n, line))
    return result


def _strip_code(line: str) -> str:
    return re.sub(r"`[^`\n]*`", "", line)


def _slug(heading: str) -> str:
    heading = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", heading)
    heading = re.sub(r"<[^>]+>", "", heading).strip().lower()
    heading = re.sub(r"[^\w\- ]", "", heading)
    return heading.replace(" ", "-")


def _anchors(text: str) -> set[str]:
    found: set[str] = set()
    counts: dict[str, int] = {}
    for _, line in _content_lines(text):
        m = re.match(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if m:
            slug = _slug(m.group(1))
            count = counts.get(slug, 0)
            counts[slug] = count + 1
            found.add(slug if count == 0 else f"{slug}-{count}")
    return found


def _links(text: str) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    lines = [(n, _strip_code(line)) for n, line in _content_lines(text)]
    refs: dict[str, str] = {}
    links: list[tuple[int, str]] = []
    for n, line in lines:
        m = REF_DEF.match(line)
        if m:
            refs[m.group(1).strip().lower()] = m.group(2)
            links.append((n, m.group(2)))
        for link in INLINE_LINK.finditer(line):
            links.append((n, link.group(1)))
    missing = []
    for n, line in lines:
        for use in REF_USE.finditer(line):
            key = (use.group(2) or use.group(1)).strip().lower()
            if key not in refs:
                missing.append((n, key))
    return links, missing


def _normalize(text: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.lower().replace("’", "'")
    return " ".join(re.findall(r"[a-z0-9$]+(?:'[a-z]+)?", text))


def _facts(text: str) -> list[tuple[int, str, str]]:
    result = []
    for n, line in _content_lines(text):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        s = re.sub(r"^(?:>\s*|[-*+]\s+|\d+[.)]\s+)", "", s)
        for sentence in re.split(r"(?<=[.!?])\s+", s):
            norm = _normalize(sentence)
            if len(norm.split()) >= 6:
                result.append((n, norm, sentence.strip()))
    return result


def lint(root: Path, max_words: int | None = None, max_lines: int | None = None) -> list[Issue]:
    if not root.is_dir():
        raise ContextError(f"Context folder not found: {root}")
    issues: list[Issue] = []

    def add(severity: str, code: str, path: str, line: int, message: str) -> None:
        issues.append(Issue(severity, code, path, line, message))

    files = snapshot(root)
    for rel in REQUIRED_FILES:
        if rel not in files:
            add("error", "missing-file", rel, 0, "Required file is missing.")
        elif not files[rel].strip():
            add("error", "empty-file", rel, 0, "Required file is empty.")
    for directory in REQUIRED_DIRS:
        if not any(p.startswith(directory + "/") and p.endswith(".md") and files[p].strip() for p in files):
            add("error", "missing-directory", directory + "/", 0, "Required folder needs at least one non-empty Markdown file.")

    policy = None
    if "PERMISSIONS.yaml" in files:
        try:
            policy = load_policy(root)
        except ContextError as exc:
            add("error", "permissions", "PERMISSIONS.yaml", 0, str(exc))

    texts: dict[str, str] = {}
    for rel, data in files.items():
        if rel.endswith(".md"):
            try:
                texts[rel] = data.decode("utf-8")
            except UnicodeDecodeError:
                add("error", "encoding", rel, 0, "File is not UTF-8 text.")

    if "AGENTS.md" in texts:
        root_text = texts["AGENTS.md"]
        word_limit = max_words if max_words is not None else (policy.root_max_words if policy else 220)
        line_limit = max_lines if max_lines is not None else (policy.root_max_lines if policy else 30)
        words = len(root_text.split())
        line_count = len(root_text.splitlines())
        if words > word_limit:
            add("error", "root-size", "AGENTS.md", 0, f"Root file has {words} words; limit is {word_limit}.")
        if line_count > line_limit:
            add("error", "root-size", "AGENTS.md", 0, f"Root file has {line_count} lines; limit is {line_limit}.")

    for pointer in ("CLAUDE.md", "GEMINI.md"):
        if pointer in texts:
            t = texts[pointer]
            if not re.search(r"(?m)^\s*@AGENTS\.md\s*$", t) and "](AGENTS.md)" not in t:
                add("error", "pointer", pointer, 0, "This file must point to AGENTS.md.")

    for rel, text in texts.items():
        links, missing = _links(text)
        for n, key in missing:
            add("error", "broken-link", rel, n, f"Undefined link reference: {key}")
        for n, raw in links:
            target = raw[1:-1] if raw.startswith("<") and raw.endswith(">") else raw
            try:
                parts = urlsplit(target)
            except ValueError:
                add("error", "broken-link", rel, n, f"Invalid link: {target}")
                continue
            if parts.scheme or parts.netloc:
                continue
            local = unquote(parts.path)
            if local.startswith("/"):
                joined = posixpath.normpath(local.lstrip("/"))
            elif local:
                joined = posixpath.normpath(posixpath.join(posixpath.dirname(rel), local))
            else:
                joined = rel
            if joined == ".." or joined.startswith("../"):
                add("error", "broken-link", rel, n, f"Link leaves the context folder: {target}")
                continue
            exists = True
            if joined not in ("", "."):
                try:
                    exists = safe_path(root, joined).exists()
                except ContextError:
                    exists = False
            if not exists:
                add("error", "broken-link", rel, n, f"Link target does not exist: {target}")
                continue
            if parts.fragment and joined in texts:
                if unquote(parts.fragment) not in _anchors(texts[joined]):
                    add("error", "broken-anchor", rel, n, f"Heading does not exist: {target}")

        # Working drafts and proposals may intentionally quote bad wording.
        if not rel.startswith(("drafts/", "proposals/")):
            for n, line in _content_lines(text):
                m = VAGUE.search(line.replace("’", "'"))
                if m:
                    add("warning", "vague-instruction", rel, n,
                        f'Vague instruction "{m.group(0)}". Replace it with a concrete example or a checkable requirement.')

    seen: list[tuple[str, int, str]] = []
    labeled: dict[str, tuple[str, int, str]] = {}
    for rel, text in texts.items():
        if rel.startswith(("drafts/", "proposals/")):
            continue
        for n, norm, original in _facts(text):
            tokens = set(norm.split())
            duplicate = None
            for prev_rel, prev_n, prev_norm in seen:
                if norm == prev_norm:
                    duplicate = (prev_rel, prev_n)
                    break
                prev_tokens = set(prev_norm.split())
                if len(tokens) >= 8 and len(prev_tokens) >= 8:
                    nums = {x for x in tokens if any(c.isdigit() for c in x)}
                    prev_nums = {x for x in prev_tokens if any(c.isdigit() for c in x)}
                    union = tokens | prev_tokens
                    if nums == prev_nums and len(tokens & prev_tokens) / len(union) >= 0.85:
                        duplicate = (prev_rel, prev_n)
                        break
            if duplicate:
                add("warning", "duplicate-fact", rel, n,
                    f'Repeats {duplicate[0]}:{duplicate[1]}: "{original}" Keep each fact in one place.')
            else:
                seen.append((rel, n, norm))

        if rel == "PERMISSIONS.yaml":
            continue
        for n, line in _content_lines(text):
            m = re.match(r"^\s*[-*]\s+(?:\*\*)?([A-Za-z][A-Za-z0-9 _-]{0,40}?)(?:\*\*)?:\s*(?:\*\*)?\s*(.+)$", line)
            if not m:
                continue
            key = m.group(1).strip().lower()
            value = _normalize(m.group(2))
            if key in labeled:
                prev_rel, prev_n, prev_value = labeled[key]
                if value != prev_value:
                    add("warning", "conflicting-fact", rel, n, f'Fact "{key}" differs from {prev_rel}:{prev_n}.')
                elif not any(i.path == rel and i.line == n and i.code == "duplicate-fact" for i in issues):
                    add("warning", "duplicate-fact", rel, n, f'Fact "{key}" is already defined in {prev_rel}:{prev_n}.')
            else:
                labeled[key] = (rel, n, value)

    if policy:
        for rel in files:
            if not policy.matched(rel):
                add("warning", "unlisted-file", rel, 0, "No permission rule matches; treated as read-only.")

    return issues
