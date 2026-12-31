from __future__ import annotations

import difflib
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .core import (
    ContextError,
    Policy,
    atomic_write,
    parse_policy,
    safe_path,
    snapshot,
    validate_rel,
)


@dataclass
class Change:
    path: str
    before: bytes | None
    after: bytes | None
    permission: str
    allowed: bool
    reason: str

    @property
    def action(self) -> str:
        if self.before is None:
            return "create"
        if self.after is None:
            return "delete"
        return "modify"

    def diff(self) -> str:
        def lines(data: bytes | None) -> list[str]:
            if data is None:
                return []
            return data.decode("utf-8", errors="replace").splitlines(keepends=True)

        parts = difflib.unified_diff(
            lines(self.before),
            lines(self.after),
            fromfile="/dev/null" if self.before is None else "a/" + self.path,
            tofile="/dev/null" if self.after is None else "b/" + self.path,
        )
        output = []
        for part in parts:
            output.append(part)
            if not part.endswith("\n"):
                output.append("\n\\ No newline at end of file\n")
        return "".join(output)


@dataclass
class GuardReport:
    changes: list[Change] = field(default_factory=list)
    applied: bool = False

    @property
    def allowed(self) -> bool:
        return all(c.allowed for c in self.changes)

    def render(self) -> str:
        if not self.changes:
            return "No changes.\n"
        out = []
        for c in self.changes:
            status = "ALLOWED" if c.allowed else "BLOCKED"
            out.append(f"{status}: {c.action} {c.path} ({c.permission}) - {c.reason}\n")
            out.append(c.diff())
        if not self.allowed:
            out.append("Result: BLOCKED. No changes applied by the guard.\n")
        elif self.applied:
            out.append("Result: APPLIED.\n")
        else:
            out.append("Result: ALLOWED.\n")
        return "".join(out)


def evaluate(
    before: dict[str, bytes],
    proposed: dict[str, bytes | None],
    policy: Policy,
) -> GuardReport:
    """Evaluate only the listed paths. A proposed value of None means deletion."""
    report = GuardReport()
    final = dict(before)
    for path, content in proposed.items():
        validate_rel(path)
        if content is None:
            final.pop(path, None)
        else:
            final[path] = content

    for path in sorted(proposed):
        old = before.get(path)
        new = proposed[path]
        if old == new:
            continue
        level = policy.level(path)
        allowed = True
        reason = "within the active work zone"
        if level == "read-only":
            allowed = False
            reason = "core file; put a suggestion in proposals/ for human approval"
        elif level == "append-only":
            if old is None or new is None:
                allowed = False
                reason = "append-only file cannot be created or deleted by an agent"
            elif not new.startswith(old):
                allowed = False
                reason = "existing content must remain unchanged; append only at the end"
            elif old and not old.endswith(b"\n") :
                allowed = False
                reason = "existing append-only file lacks a final newline; ask a human to repair it"
            else:
                reason = "new content appended without changing earlier entries"

        if new is not None:
            try:
                new.decode("utf-8")
            except UnicodeDecodeError:
                allowed = False
                reason = "proposed content is not UTF-8 text"
            parts = path.split("/")
            for i in range(1, len(parts)):
                parent = "/".join(parts[:i])
                if parent in final:
                    allowed = False
                    reason = f"parent path is an existing file: {parent}"
            if any(p.startswith(path + "/") for p in final):
                allowed = False
                reason = "path conflicts with an existing directory"

        report.changes.append(Change(path, old, new, level, allowed, reason))
    return report


def compare_snapshots(before: dict[str, bytes], after: dict[str, bytes]) -> dict[str, bytes | None]:
    return {p: after.get(p) for p in sorted(set(before) | set(after))}


def guard(
    root: Path,
    proposed: dict[str, bytes | None],
    apply: bool = False,
) -> GuardReport:
    # Use policies and files from the current, trusted context folder.
    from .core import load_policy

    policy = load_policy(root)
    before = snapshot(root)
    for path in proposed:
        target = safe_path(root, path)
        if target.exists() and not target.is_file():
            raise ContextError(f"Target is not a regular file: {path}")
    report = evaluate(before, proposed, policy)
    if not apply or not report.allowed:
        return report

    # Re-read immediately before writing to reduce the chance of overwriting another edit.
    if snapshot(root) != before:
        raise ContextError("The context folder changed during the review. Run the guard again.")

    written: list[Change] = []
    try:
        for change in report.changes:
            target = safe_path(root, change.path)
            written.append(change)
            if change.after is None:
                target.unlink()
            else:
                atomic_write(target, change.after)
    except Exception:
        for change in reversed(written):
            target = safe_path(root, change.path)
            if change.before is None:
                if target.exists():
                    target.unlink()
            else:
                atomic_write(target, change.before)
        raise
    report.applied = True
    return report


def _git(root: Path, *args: str) -> bytes:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ContextError("Git is required for guard --git.") from exc
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ContextError(f"Git command failed: {detail}")
    return proc.stdout


def guard_git(root: Path, base: str = "HEAD") -> GuardReport:
    """Review existing edits against a Git revision and that revision's policy."""
    if not base or base.startswith("-"):
        raise ContextError("Invalid Git revision.")
    commit = _git(root, "rev-parse", "--verify", base + "^{commit}").decode().strip()
    prefix = _git(root, "rev-parse", "--show-prefix").decode().strip()
    top = Path(_git(root, "rev-parse", "--show-toplevel").decode().strip())
    listing = _git(root, "ls-tree", "-r", "-z", "--full-tree", commit, "--", prefix or ".")
    before: dict[str, bytes] = {}
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        meta, raw_path = entry.split(b"\t", 1)
        mode, kind, obj = meta.decode("ascii").split()
        full = os.fsdecode(raw_path)
        if not full.startswith(prefix):
            continue
        rel = validate_rel(full[len(prefix):])
        if kind != "blob" or mode not in ("100644", "100755"):
            raise ContextError(f"Unsupported file type in Git revision: {rel}")
        before[rel] = _git(top, "cat-file", "blob", obj)
    if "PERMISSIONS.yaml" not in before:
        raise ContextError("The chosen Git revision has no PERMISSIONS.yaml for this context folder.")
    policy = parse_policy(before["PERMISSIONS.yaml"])
    after = snapshot(root)
    return evaluate(before, compare_snapshots(before, after), policy)
