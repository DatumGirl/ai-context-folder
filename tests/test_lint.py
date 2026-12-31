from __future__ import annotations

import json

import pytest

from conftest import append
from ctxfolder.lint import lint


def codes(context):
    return [issue.code for issue in lint(context)]


def test_template_is_clean(cli, capsys):
    assert cli("lint", "--strict") == 0
    assert "0 error(s), 0 warning(s)" in capsys.readouterr().out


def test_root_budget(context, cli, capsys):
    append(context, "AGENTS.md", "\n" + "word " * 230 + "\n" + "line\n" * 31)
    issues = lint(context)
    assert sum(i.code == "root-size" for i in issues) == 2
    assert cli("lint", "--json") == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_missing_required_files(context):
    (context / "product" / "facts.md").unlink()
    for p in (context / "audience").iterdir():
        p.unlink()
    found = codes(context)
    assert "missing-file" in found
    assert "missing-directory" in found


@pytest.mark.parametrize("link", [
    "[missing](missing.md)",
    "[escape](../outside.md)",
    "[reference][unknown]",
    "[reference][ref]\n[ref]: nowhere.md",
])
def test_broken_links(context, link):
    append(context, "brand/voice.md", "\n" + link + "\n")
    assert "broken-link" in codes(context)


def test_valid_links_anchors_and_code(context):
    append(
        context, "brand/voice.md",
        "\n[details](../product/facts.md)\n"
        "[checks](voice.md#checks)\n"
        "[web](https://example.com)\n"
        "`[ignored](ignored.md)`\n"
        "```\n[also ignored](nothing.md)\n```\n",
    )
    assert "broken-link" not in codes(context)
    assert "broken-anchor" not in codes(context)
    append(context, "brand/voice.md", "\n[bad](voice.md#nonexistent)\n")
    assert "broken-anchor" in codes(context)


@pytest.mark.parametrize("phrase", [
    "Don't sound generic.",
    "Don’t sound generic.",
    "Never sound robotic.",
    "Write clearly.",
    "Make this persuasive.",
])
def test_vague_instructions(context, cli, phrase):
    append(context, "brand/voice.md", "\n" + phrase + "\n")
    assert "vague-instruction" in codes(context)
    assert cli("lint") == 0
    assert cli("lint", "--strict") == 1


def test_duplicate_and_conflicting_facts(context):
    append(context, "audience/tea-curious-beginners.md", "\n- The Starter Sampler includes 0.5 oz of each tea above for $15 with free shipping.\n")
    append(context, "product/facts.md", "- Price: $15\n")
    append(context, "brand/voice.md", "- Price: $20\n")
    found = codes(context)
    assert "duplicate-fact" in found
    assert "conflicting-fact" in found


def test_drafts_do_not_trigger_style_or_duplicate_checks(context):
    (context / "drafts" / "one.md").write_text(
        "Don't sound generic.\n\nThe Starter Sampler includes 0.5 oz of each tea above for $15 with free shipping.\n",
        encoding="utf-8",
    )
    assert lint(context) == []


def test_claude_pointer_required(context):
    (context / "CLAUDE.md").write_text("# Separate instructions\n", encoding="utf-8")
    assert "pointer" in codes(context)


def test_unlisted_file_and_invalid_permissions(context):
    (context / "extra.md").write_text("Extra.\n", encoding="utf-8")
    assert "unlisted-file" in codes(context)
    append(context, "PERMISSIONS.yaml", "\ndefault: editable\n")
    assert "permissions" in codes(context)
