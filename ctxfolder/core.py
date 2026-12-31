from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path, PurePosixPath

import yaml


class ContextError(Exception):
    """An expected user-facing error."""


REQUIRED_FILES = (
    "AGENTS.md",
    "CLAUDE.md",
    "PERMISSIONS.yaml",
    "brand/voice.md",
    "product/facts.md",
    "lessons/lessons.md",
)
REQUIRED_DIRS = ("audience", "examples")
LEVELS = {"read-only": 2, "append-only": 1, "editable": 0}


class _UniqueLoader(yaml.SafeLoader):
    pass


def _construct_mapping(loader: _UniqueLoader, node: yaml.MappingNode, deep: bool = False):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in mapping
        except TypeError as exc:
            raise ContextError("PERMISSIONS.yaml contains an invalid key.") from exc
        if duplicate:
            raise ContextError(f"PERMISSIONS.yaml contains duplicate key: {key}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping
)


def validate_rel(path: str) -> str:
    if not isinstance(path, str) or not path:
        raise ContextError("A file path must be a non-empty relative path.")
    if "\\" in path or any(ord(c) < 32 for c in path):
        raise ContextError(f"Unsafe path: {path!r}")
    parts = path.split("/")
    if path.startswith("/") or any(p in ("", ".", "..", ".git") for p in parts):
        raise ContextError(f"Unsafe path: {path!r}")
    if re.match(r"^[A-Za-z]:", path):
        raise ContextError(f"Unsafe path: {path!r}")
    return path


def safe_path(root: Path, rel: str) -> Path:
    validate_rel(rel)
    current = root
    for part in PurePosixPath(rel).parts:
        current = current / part
        if current.is_symlink():
            raise ContextError(f"Symbolic links are not allowed: {rel}")
    return current


def snapshot(root: Path) -> dict[str, bytes]:
    if not root.is_dir():
        raise ContextError(f"Folder not found: {root}")
    if root.is_symlink():
        raise ContextError(f"Symbolic links are not allowed: {root}")
    result: dict[str, bytes] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        if ".git" in dirnames or ".git" in filenames:
            dirnames[:] = [d for d in dirnames if d != ".git"]
            filenames = [f for f in filenames if f != ".git"]
        for name in dirnames + filenames:
            p = base / name
            if p.is_symlink():
                raise ContextError(f"Symbolic links are not allowed: {p.relative_to(root).as_posix()}")
        for name in filenames:
            p = base / name
            rel = p.relative_to(root).as_posix()
            validate_rel(rel)
            if not p.is_file():
                raise ContextError(f"Not a regular file: {rel}")
            result[rel] = p.read_bytes()
    return dict(sorted(result.items()))


def read_text(root: Path, rel: str) -> str:
    p = safe_path(root, rel)
    try:
        return p.read_bytes().decode("utf-8")
    except FileNotFoundError as exc:
        raise ContextError(f"Missing file: {rel}") from exc
    except UnicodeDecodeError as exc:
        raise ContextError(f"File is not UTF-8 text: {rel}") from exc


def _glob_regex(pattern: str) -> re.Pattern[str]:
    out = ""
    i = 0
    while i < len(pattern):
        if pattern.startswith("/**", i) and i + 3 == len(pattern):
            out += "/.+"
            i += 3
        elif pattern.startswith("**/", i) and (i == 0 or pattern[i - 1] == "/"):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(r"\A" + out + r"\Z", re.DOTALL)


class Policy:
    def __init__(self, data: object):
        if not isinstance(data, dict):
            raise ContextError("PERMISSIONS.yaml must contain a mapping.")
        unknown = set(data) - {"version", "default", "limits", "permissions"}
        if unknown:
            raise ContextError(f"Unknown PERMISSIONS.yaml keys: {', '.join(sorted(map(str, unknown)))}")
        if data.get("version") != 1:
            raise ContextError("PERMISSIONS.yaml version must be 1.")
        self.default = data.get("default", "read-only")
        if self.default != "read-only":
            raise ContextError("PERMISSIONS.yaml default must be read-only.")
        perms = data.get("permissions")
        if not isinstance(perms, dict):
            raise ContextError("PERMISSIONS.yaml needs a permissions mapping.")
        self.rules: list[tuple[str, re.Pattern[str], str]] = []
        for pattern, level in perms.items():
            validate_rel(pattern)
            if not isinstance(level, str) or level not in LEVELS:
                raise ContextError(f"Invalid permission for {pattern}: {level!r}")
            self.rules.append((pattern, _glob_regex(pattern), level))
        limits = data.get("limits", {})
        if not isinstance(limits, dict) or set(limits) - {"root_max_words", "root_max_lines"}:
            raise ContextError("Invalid limits in PERMISSIONS.yaml.")
        self.root_max_words = limits.get("root_max_words", 220)
        self.root_max_lines = limits.get("root_max_lines", 30)
        for value in (self.root_max_words, self.root_max_lines):
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ContextError("Root size limits must be positive integers.")

    def matched(self, path: str) -> list[str]:
        validate_rel(path)
        return [level for _, rx, level in self.rules if rx.match(path)]

    def level(self, path: str) -> str:
        validate_rel(path)
        if path == "PERMISSIONS.yaml":
            return "read-only"
        matches = self.matched(path)
        if not matches:
            return "read-only"
        return max(matches, key=lambda x: LEVELS[x])


def parse_policy(content: bytes) -> Policy:
    try:
        data = yaml.load(content.decode("utf-8"), Loader=_UniqueLoader)
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise ContextError(f"Cannot parse PERMISSIONS.yaml: {exc}") from exc
    return Policy(data)


def load_policy(root: Path) -> Policy:
    p = safe_path(root, "PERMISSIONS.yaml")
    try:
        return parse_policy(p.read_bytes())
    except FileNotFoundError as exc:
        raise ContextError("Missing file: PERMISSIONS.yaml") from exc


def atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, tmp = tempfile.mkstemp(prefix=".ctxfolder-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False
