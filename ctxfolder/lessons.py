from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .core import ContextError, read_text, safe_path
from .guard import guard

LESSONS_PATH = "lessons/lessons.md"


def today() -> str:
    try:
        return datetime.now(ZoneInfo("America/Chicago")).date().isoformat()
    except ZoneInfoNotFoundError:
        return datetime.now().date().isoformat()


def _clean(value: str, name: str, required: bool = True) -> str:
    if any(c in value for c in ("\n", "\r", "|")):
        raise ContextError(f"{name} must be a single line without the | character.")
    value = value.strip()
    if required and not value:
        raise ContextError(f"{name} cannot be empty.")
    if len(value) > 1000:
        raise ContextError(f"{name} is too long; keep it under 1000 characters.")
    return value


@contextmanager
def _lock(root: Path):
    # Lock the directory itself on POSIX, avoiding an extra lock file in context/.
    try:
        import fcntl
    except ImportError:
        yield
        return
    import os

    fd = os.open(str(root), os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def add_lesson(
    root: Path,
    text: str,
    evidence: str = "",
    source: str = "",
    day: str | None = None,
) -> str:
    text = _clean(text, "Lesson")
    evidence = _clean(evidence, "Evidence", required=False)
    source = _clean(source, "Source", required=False)
    day = day or today()
    try:
        parsed = date.fromisoformat(day)
        if parsed.isoformat() != day:
            raise ValueError
    except ValueError as exc:
        raise ContextError("Date must use YYYY-MM-DD.") from exc

    status = "supported" if evidence else "unverified"
    entry = (
        f"- {day} | status={status} | lesson={text} | "
        f"evidence={evidence or 'Not provided'} | source={source or 'Not provided'}\n"
    )
    with _lock(root):
        safe_path(root, LESSONS_PATH)
        existing = read_text(root, LESSONS_PATH)
        if existing and not existing.endswith("\n"):
            raise ContextError("The lessons file lacks a final newline. Ask a human to repair it.")
        report = guard(root, {LESSONS_PATH: (existing + entry).encode("utf-8")}, apply=True)
        if not report.allowed:
            raise ContextError(report.render().strip())
    return entry
