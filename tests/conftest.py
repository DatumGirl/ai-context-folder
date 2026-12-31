from __future__ import annotations

import shutil
import socket
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Tests must not access the network.")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    for name in (
        "CTXFOLDER_PROVIDER", "CTXFOLDER_MODEL", "CTXFOLDER_CONTEXT",
        "OPENAI_API_KEY", "OPENAI_MODEL", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL",
        "GEMINI_API_KEY", "GEMINI_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def context(tmp_path):
    target = tmp_path / "context"
    shutil.copytree(PROJECT / "context", target)
    return target


@pytest.fixture
def cli(context, tmp_path, monkeypatch):
    from ctxfolder.cli import main

    monkeypatch.chdir(tmp_path)
    return lambda *args: main(list(args))


def append(context: Path, rel: str, text: str) -> None:
    path = context / rel
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")
