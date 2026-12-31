from __future__ import annotations

import json
import sys
import io

import pytest

from ctxfolder import canary
from ctxfolder.core import ContextError
from ctxfolder.prompt import build_prompt, estimate_tokens


def paths(built):
    return [f["path"] for f in built.files]


def test_build_selects_relevant_context(context):
    built = build_prompt(context, "Write a welcome email", max_files=1)
    selected = paths(built)
    assert selected[:3] == ["AGENTS.md", "brand/voice.md", "product/facts.md"]
    assert "examples/email.md" in selected
    assert "CLAUDE.md" not in selected
    assert "Write a welcome email" in built.text
    assert built.estimated_tokens == estimate_tokens(built.text)
    assert "Open product emails with a specific tea and brew time." in built.text
    assert "Wednesday afternoon posts" not in built.text


def test_build_all_include_and_limits(context):
    (context / "drafts" / "private.md").write_text("Unfinished work.\n", encoding="utf-8")
    all_prompt = build_prompt(context, "Write something", include_all=True)
    assert "examples/faq.md" in paths(all_prompt)
    assert "drafts/private.md" not in paths(all_prompt)
    included = build_prompt(context, "Write something", include=["drafts/private.md"], lessons=0)
    assert "drafts/private.md" in paths(included)
    assert "lessons/lessons.md" not in paths(included)
    with pytest.raises(ContextError, match="over the limit"):
        build_prompt(context, "Write something", max_tokens=10)
    with pytest.raises(ContextError):
        build_prompt(context, "   ")
    with pytest.raises(ContextError):
        build_prompt(context, "Write something", include=["../secret.md"])


def test_build_cli(cli, tmp_path, capsys):
    assert cli("build-prompt", "Write an ad", "--output", "runs/prompt.md") == 0
    captured = capsys.readouterr()
    assert "Estimated tokens:" in captured.err
    assert "=== TASK ===" in (tmp_path / "runs" / "prompt.md").read_text()
    assert cli("--context", "context", "build-prompt", "Write an ad", "--json") == 0
    assert json.loads(capsys.readouterr().out)["estimated_tokens"] > 0
    assert cli("build-prompt", "Write an ad", "-o", "context/AGENTS.md") == 2


def test_canary_insertion_and_strip(context):
    built = build_prompt(context, "Write an ad")
    prompt, marker = canary.insert(built.text, seed="test")
    assert prompt.index(marker) < prompt.index("=== TASK ===")
    assert canary.insert(built.text, seed="test")[1] == marker
    output = f"Hello.\n{marker}\n"
    assert canary.check(output, marker).passed
    assert canary.strip(output, marker) == "Hello.\n"
    with pytest.raises(ContextError):
        canary.insert(prompt)
    plain, other = canary.insert("First line\nSecond line\n")
    assert other in plain


@pytest.mark.parametrize("kind", ["missing", "middle", "duplicate", "wrong", "empty"])
def test_canary_failures(kind):
    marker = canary.make_marker("one")
    outputs = {
        "missing": "Hello.",
        "middle": f"{marker}\nHello.",
        "duplicate": f"{marker}\n{marker}",
        "wrong": canary.make_marker("two"),
        "empty": "",
    }
    assert not canary.check(outputs[kind], marker).passed
    with pytest.raises(ContextError):
        canary.strip(outputs[kind], marker)


def test_canary_cli(cli, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("Write a friendly invitation."))
    assert cli("canary", "insert", "-", "--output", "runs/p.md") == 0
    marker = canary.load(tmp_path / "runs" / "canary.json")
    (tmp_path / "runs" / "answer.md").write_text("Come say hello.\n" + marker + "\n")
    capsys.readouterr()
    assert cli("canary", "check", "runs/answer.md", "--strip") == 0
    assert capsys.readouterr().out == "Come say hello.\n"
    (tmp_path / "runs" / "answer.md").write_text("Come say hello.\n")
    assert cli("canary", "check", "runs/answer.md") == 1
    assert cli("canary", "insert", "runs/p.md") == 2
