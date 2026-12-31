from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from importlib import metadata
from typing import Callable, Mapping, Protocol
from urllib.parse import quote

from .canary import MARKER_RE, PREFIX
from .core import ContextError


class Provider(Protocol):
    name: str
    model: str

    def generate(self, prompt: str) -> str: ...


Transport = Callable[[str, dict[str, str], dict], dict]
Factory = Callable[[str | None, Mapping[str, str]], Provider]
_REGISTRY: dict[str, Factory] = {}


def register_provider(name: str, factory: Factory) -> None:
    if not name or name in _REGISTRY:
        raise ContextError(f"Provider name is empty or already registered: {name!r}")
    _REGISTRY[name] = factory


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_transport(url: str, headers: dict[str, str], payload: dict) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=60) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ContextError(f"LLM API returned HTTP {exc.code}. Check the model name, credentials, and quota.") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ContextError(f"Could not reach the LLM API ({type(exc).__name__}).") from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ContextError("LLM API returned invalid JSON.") from None
    if not isinstance(data, dict):
        raise ContextError("LLM API returned an unexpected response.")
    return data


class MockProvider:
    name = "mock"

    def __init__(self, model: str | None = None, fail_canary: bool = False):
        self.model = model or "offline-mock"
        self.fail_canary = fail_canary

    def generate(self, prompt: str) -> str:
        sections: dict[str, str] = {}
        matches = list(re.finditer(r"(?m)^=== ([^=\n]+) ===$", prompt))
        for i, match in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(prompt)
            sections[match.group(1)] = prompt[match.end():end].strip()
        task = sections.get("TASK", prompt).split("\n\nReturn only the requested draft.")[0].strip()

        facts = [
            line[2:].strip()
            for line in sections.get("product/facts.md", "").splitlines()
            if line.startswith("- ")
        ]
        task_terms = set(re.findall(r"[a-z]{4,}", task.lower()))
        ranked = sorted(
            enumerate(facts),
            key=lambda item: (-len(task_terms & set(re.findall(r"[a-z]{4,}", item[1].lower()))), item[0]),
        )
        chosen = [fact for _, fact in ranked[:2]]
        if ranked and not any(task_terms & set(re.findall(r"[a-z]{4,}", fact.lower())) for fact in chosen):
            chosen = facts[:2]
        if any(w in task.lower() for w in ("privacy", "private", "safe", "safety", "profile")):
            relevant = [f for f in facts if any(w in f.lower() for w in ("profile", "public places", "block"))]
            if relevant:
                chosen = relevant[:2]

        body = ["[Offline mock draft - demo]", f"Task: {task}"]
        body.extend(chosen or ["No product facts were supplied."])
        body.append("Come find your kind of Saturday.")

        if not self.fail_canary:
            match = re.search(re.escape(PREFIX) + r"\s*(" + MARKER_RE.pattern + ")", prompt)
            if match and MARKER_RE.fullmatch(match.group(1)):
                body.append(match.group(1))
        return "\n".join(body) + "\n"


class HTTPProvider:
    def __init__(
        self,
        name: str,
        model: str,
        api_key: str,
        transport: Transport | None = None,
    ):
        self.name = name
        self.model = model
        self._api_key = api_key
        self._transport = transport

    def request(self, prompt: str) -> tuple[str, dict[str, str], dict]:
        if self.name == "openai":
            return (
                "https://api.openai.com/v1/chat/completions",
                {"Authorization": f"Bearer {self._api_key}"},
                {"model": self.model, "messages": [{"role": "user", "content": prompt}]},
            )
        if self.name == "anthropic":
            return (
                "https://api.anthropic.com/v1/messages",
                {"x-api-key": self._api_key, "anthropic-version": "2023-06-01"},
                {
                    "model": self.model,
                    "max_tokens": 1024,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
        if self.name == "gemini":
            model = self.model[len("models/"):] if self.model.startswith("models/") else self.model
            return (
                f"https://generativelanguage.googleapis.com/v1beta/models/{quote(model, safe='')}:generateContent",
                {"x-goog-api-key": self._api_key},
                {"contents": [{"role": "user", "parts": [{"text": prompt}]}]},
            )
        raise ContextError(f"Unknown HTTP provider: {self.name}")

    def generate(self, prompt: str) -> str:
        url, headers, payload = self.request(prompt)
        transport = self._transport or http_transport
        data = transport(url, headers, payload)
        try:
            if self.name == "openai":
                text = data["choices"][0]["message"]["content"]
            elif self.name == "anthropic":
                text = "".join(
                    block["text"] for block in data["content"] if block.get("type") == "text"
                )
            else:
                parts = data["candidates"][0]["content"]["parts"]
                text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ContextError(f"{self.name} returned no usable text.") from None
        if not isinstance(text, str) or not text.strip():
            raise ContextError(f"{self.name} returned no usable text.")
        return text


ENV_NAMES = {
    "openai": ("OPENAI_API_KEY", "OPENAI_MODEL"),
    "anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_MODEL"),
    "gemini": ("GEMINI_API_KEY", "GEMINI_MODEL"),
}


def _http_factory(name: str) -> Factory:
    def factory(model: str | None, env: Mapping[str, str]) -> Provider:
        key_env, model_env = ENV_NAMES[name]
        key = env.get(key_env, "").strip()
        if not key:
            raise ContextError(f"Set {key_env} to use the {name} provider.")
        chosen = model or env.get(model_env, "").strip() or env.get("CTXFOLDER_MODEL", "").strip()
        if not chosen:
            raise ContextError(f"Choose a model for {name} with --model or {model_env}.")
        return HTTPProvider(name, chosen, key)

    return factory


register_provider("mock", lambda model, env: MockProvider(model))
for _name in ENV_NAMES:
    register_provider(_name, _http_factory(_name))


def _load_plugins() -> None:
    entries = metadata.entry_points()
    selected = entries.select(group="ctxfolder.providers")
    for entry in selected:
        if entry.name not in _REGISTRY:
            try:
                register_provider(entry.name, entry.load())
            except Exception as exc:
                raise ContextError(f"Could not load provider plugin {entry.name}: {type(exc).__name__}") from None


def provider_names() -> list[str]:
    _load_plugins()
    return sorted(_REGISTRY)


def get_provider(
    name: str | None = None,
    model: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Provider:
    env = os.environ if env is None else env
    chosen = (name or env.get("CTXFOLDER_PROVIDER", "") or "mock").strip().lower()
    if chosen not in _REGISTRY:
        _load_plugins()
    if chosen not in _REGISTRY:
        raise ContextError(f"Unknown provider {chosen!r}. Available: {', '.join(sorted(_REGISTRY))}.")
    return _REGISTRY[chosen](model, env)
