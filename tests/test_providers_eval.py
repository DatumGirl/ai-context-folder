from __future__ import annotations

import importlib.util
import io
import json
import urllib.error

import pytest

from conftest import PROJECT
from ctxfolder import providers
from ctxfolder.core import ContextError
from ctxfolder.providers import HTTPProvider, get_provider


def test_default_mock_draft_saves_without_canary(context, cli, capsys):
    assert cli("draft", "Write a social ad", "--save", "drafts/ad.md", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["provider"] == "mock"
    assert data["canary_passed"] is True
    saved = (context / "drafts/ad.md").read_text()
    assert "Offline mock draft" in saved
    assert "[[CANARY-" not in saved


def test_failed_canary_is_not_saved(context, cli):
    assert cli("draft", "Write a social ad", "--mock-fail-canary", "--save", "drafts/bad.md") == 1
    assert not (context / "drafts/bad.md").exists()


def test_save_to_core_rejected(context, cli):
    before = (context / "brand/voice.md").read_bytes()
    assert cli("draft", "Write an ad", "--save", "brand/voice.md") == 2
    assert (context / "brand/voice.md").read_bytes() == before


def test_disable_canary(cli, capsys):
    assert cli("--context", "context", "draft", "Write an ad", "--no-canary", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert data["canary_passed"] is None
    assert "[[CANARY-" not in data["output"]


def test_lint_errors_stop_drafting(context, cli):
    (context / "brand/voice.md").unlink()
    assert cli("draft", "Write an ad") == 2


@pytest.mark.parametrize("name, env_prefix, response", [
    ("openai", "OPENAI", {"choices": [{"message": {"content": "OpenAI text"}}]}),
    ("anthropic", "ANTHROPIC", {"content": [{"type": "thinking", "thinking": "skip"}, {"type": "text", "text": "Anthropic text"}]}),
    ("gemini", "GEMINI", {"candidates": [{"content": {"parts": [{"text": "Gemini text"}]}}]}),
])
def test_http_adapters(name, env_prefix, response, monkeypatch):
    calls = []

    def fake(url, headers, payload):
        calls.append((url, headers, payload))
        return response

    monkeypatch.setattr(providers, "http_transport", fake)
    env = {
        "CTXFOLDER_PROVIDER": name,
        env_prefix + "_API_KEY": "test-placeholder",
        env_prefix + "_MODEL": "test-model",
    }
    provider = get_provider(env=env)
    text = provider.generate("Same portable prompt")
    assert text.lower() == name + " text"
    url, headers, payload = calls[0]
    assert "Same portable prompt" in json.dumps(payload)
    assert "test-placeholder" not in url
    assert "test-placeholder" in json.dumps(headers)
    if name == "gemini":
        assert url.endswith("/models/test-model:generateContent")
    else:
        assert payload["model"] == "test-model"


@pytest.mark.parametrize("name", ["openai", "anthropic", "gemini"])
def test_missing_live_configuration(name):
    with pytest.raises(ContextError, match="API_KEY"):
        get_provider(name, env={})
    key = providers.ENV_NAMES[name][0]
    with pytest.raises(ContextError, match="Choose a model"):
        get_provider(name, env={key: "test-placeholder"})


def test_cli_provider_override(cli, monkeypatch, capsys):
    class Custom:
        name = "custom"
        model = "custom-model"

        def generate(self, prompt):
            return "Custom response"

    monkeypatch.setitem(providers._REGISTRY, "custom", lambda model, env: Custom())
    monkeypatch.setenv("CTXFOLDER_PROVIDER", "anthropic")
    assert cli("draft", "Write an ad", "--provider", "mock", "--json") == 0
    assert json.loads(capsys.readouterr().out)["provider"] == "mock"
    assert cli("draft", "Write an ad", "--provider", "custom", "--no-canary", "--json") == 0
    assert json.loads(capsys.readouterr().out)["output"] == "Custom response"


def test_provider_errors(monkeypatch):
    provider = HTTPProvider("openai", "test", "test-placeholder", transport=lambda *a: {})
    with pytest.raises(ContextError, match="no usable text"):
        provider.generate("Hello")

    class Opener:
        def open(self, *args, **kwargs):
            raise urllib.error.HTTPError(
                "https://example.com", 401, "Unauthorized", {}, io.BytesIO(b"test-placeholder")
            )

    monkeypatch.setattr(providers.urllib.request, "build_opener", lambda *a: Opener())
    with pytest.raises(ContextError) as exc:
        providers.http_transport("https://example.com", {}, {})
    assert "401" in str(exc.value)
    assert "test-placeholder" not in str(exc.value)

    with pytest.raises(ContextError, match="Unknown provider"):
        get_provider("does-not-exist", env={})


def load_eval():
    spec = importlib.util.spec_from_file_location("run_eval", PROJECT / "scripts" / "eval.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_evaluation(context, tmp_path, capsys):
    module = load_eval()
    output = tmp_path / "report.json"
    assert module.main(["--context", str(context), "--output", str(output)]) == 0
    report = json.loads(output.read_text())
    assert report["tasks"] >= 5
    assert report["canary_pass_rate"] == 1
    assert report["negative_controls_detected"] == report["tasks"]
    assert report["lint"]["errors"] == 0
    assert "Canary pass rate" in capsys.readouterr().out


def test_evaluation_reports_lint_failure(context):
    (context / "AGENTS.md").unlink()
    report = load_eval().evaluate(context, PROJECT / "scripts" / "tasks.json")
    assert not report["ok"]
    assert report["lint"]["errors"] > 0
    assert report["canary_pass_rate"] == 0
