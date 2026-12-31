from __future__ import annotations

import shutil
import subprocess

import pytest

from conftest import append
from ctxfolder.core import ContextError, load_policy
from ctxfolder.guard import guard, guard_git
from ctxfolder.lessons import add_lesson


@pytest.mark.parametrize("path, expected", [
    ("AGENTS.md", "read-only"),
    ("CLAUDE.md", "read-only"),
    ("brand/voice.md", "read-only"),
    ("product/facts.md", "read-only"),
    ("audience/tea-curious-beginners.md", "read-only"),
    ("examples/ad.md", "read-only"),
    ("PERMISSIONS.yaml", "read-only"),
    ("lessons/lessons.md", "append-only"),
    ("drafts/ad.md", "editable"),
    ("drafts/nested/ad.md", "editable"),
    ("drafts/README.md", "read-only"),
    ("proposals/change.md", "editable"),
    ("unknown.md", "read-only"),
])
def test_permissions(context, path, expected):
    assert load_policy(context).level(path) == expected


def test_readonly_change_shows_diff_and_blocks(context, cli, tmp_path, capsys):
    original = (context / "product/facts.md").read_text()
    proposed = tmp_path / "proposed.md"
    proposed.write_text(original.replace("$14", "$140"))
    assert cli("guard", "--file", "product/facts.md", "--proposed", str(proposed), "--apply") == 1
    output = capsys.readouterr().out
    assert "BLOCKED" in output
    assert "+- Morning Mist is a light green tea. Steep at 175°F for 2 minutes. $140" in output
    assert (context / "product/facts.md").read_text() == original


def test_editable_dry_run_apply_and_delete(context, cli, tmp_path):
    proposed = tmp_path / "new.md"
    proposed.write_text("A new draft.\n")
    args = ("guard", "--file", "drafts/new.md", "--proposed", str(proposed))
    assert cli(*args) == 0
    assert not (context / "drafts/new.md").exists()
    assert cli(*args, "--apply") == 0
    assert (context / "drafts/new.md").read_text() == "A new draft.\n"
    assert cli("guard", "--file", "drafts/new.md", "--delete", "--apply") == 0
    assert not (context / "drafts/new.md").exists()


def test_directory_changes_are_all_or_nothing(context, cli, tmp_path):
    proposed = tmp_path / "proposed"
    shutil.copytree(context, proposed)
    (proposed / "drafts" / "ok.md").write_text("Fine.\n")
    (proposed / "brand" / "voice.md").unlink()
    assert cli("guard", "--proposed-dir", str(proposed), "--apply") == 1
    assert not (context / "drafts/ok.md").exists()
    assert (context / "brand/voice.md").exists()

    shutil.copyfile(context / "brand/voice.md", proposed / "brand/voice.md")
    assert cli("guard", "--proposed-dir", str(proposed), "--apply") == 0
    assert (context / "drafts/ok.md").exists()


def test_append_only(context):
    path = "lessons/lessons.md"
    old = (context / path).read_bytes()
    assert guard(context, {path: old + b"- Another entry\n"}).allowed
    assert not guard(context, {path: b"Rewritten\n" + old}).allowed
    assert not guard(context, {path: None}).allowed
    assert not guard(context, {path: old[:-5]}).allowed


@pytest.mark.parametrize("path", ["../outside.md", "/tmp/outside.md", "drafts/../AGENTS.md", "drafts\\x.md", ".git/config"])
def test_unsafe_paths(context, path):
    with pytest.raises(ContextError):
        guard(context, {path: b"data"}, apply=True)


def test_symlinks_blocked(context, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("Original\n")
    (context / "drafts" / "link.md").symlink_to(outside)
    with pytest.raises(ContextError, match="Symbolic"):
        guard(context, {"drafts/link.md": b"Changed\n"}, apply=True)
    assert outside.read_text() == "Original\n"


def test_policy_cannot_unlock_itself(context):
    path = context / "PERMISSIONS.yaml"
    path.write_text(path.read_text().replace("  PERMISSIONS.yaml: read-only", "  PERMISSIONS.yaml: editable"))
    assert load_policy(context).level("PERMISSIONS.yaml") == "read-only"


def _run_git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def test_git_guard_uses_committed_policy(context, cli):
    repo = context.parent
    _run_git(repo, "init", "-q", "-b", "main")
    _run_git(repo, "config", "user.name", "Test User")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "commit.gpgsign", "false")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", "Initial")

    (context / "drafts" / "draft.md").write_text("Allowed draft.\n")
    report = guard_git(context)
    assert report.allowed
    assert [c.path for c in report.changes] == ["drafts/draft.md"]
    assert cli("guard", "--git") == 0

    policy = context / "PERMISSIONS.yaml"
    policy.write_text(policy.read_text().replace("  product/**: read-only", "  product/**: editable"))
    append(context, "product/facts.md", "- An unauthorized change.\n")
    report = guard_git(context)
    blocked = {c.path for c in report.changes if not c.allowed}
    assert blocked == {"PERMISSIONS.yaml", "product/facts.md"}
    assert cli("guard", "--git") == 1


def test_lessons_append(context, cli, capsys):
    path = context / "lessons/lessons.md"
    before = path.read_bytes()
    assert cli(
        "lesson", "add", "Mention the neighborhood setting.",
        "--evidence", "Demo users asked about privacy.",
        "--source", "demo review", "--date", "2026-12-31",
    ) == 0
    after = path.read_bytes()
    assert after.startswith(before)
    assert b"2026-12-31 | status=supported" in after
    assert "Mention the neighborhood setting." in capsys.readouterr().out

    entry = add_lesson(context, "Try a shorter subject line.")
    assert "status=unverified" in entry


@pytest.mark.parametrize("text, day", [
    ("", None),
    ("two\nlines", None),
    ("has | delimiter", None),
    ("Valid lesson", "2026-02-30"),
])
def test_invalid_lessons(context, text, day):
    before = (context / "lessons/lessons.md").read_bytes()
    with pytest.raises(ContextError):
        add_lesson(context, text, day=day)
    assert (context / "lessons/lessons.md").read_bytes() == before
