# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import TYPE_CHECKING

import pytest

import marimo
from marimo import jepa

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

# `test_api` lists what `import marimo` alone makes available.
del marimo.jepa

BUN_ENGINE = os.environ.get("BUN_ENGINE_DIR")

# Has the interface and the import habits of bun-engine's `talk.py`.
TALK = """
import os, sys
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(__file__))
import users

class TalkError(RuntimeError): pass

class Encoder:
    def __init__(self, url, model): self.url, self.model = url, model

class Listener:
    state = "learning"
    def __init__(self, encoder, topic, folder):
        if encoder.url == "down": raise TalkError("no answer")
        self.encoder, self.topic, self.said = encoder, topic, []
    def ahead(self): return False
    def hear(self, text):
        again = 1.0 if text in self.said else 0.0 if self.said else None
        self.said.append(text)
        return {"latent": users.NAME, "again": again, "expected": None, "news": not again}

def pack(z): return "z"
"""


@pytest.fixture(autouse=True)
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    jepa._load.cache_clear()


def make_checkout(folder: Path, talk: str = TALK) -> Path:
    scripts = folder / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "talk.py").write_text(talk)
    (scripts / "users.py").write_text("NAME = 'bun-engine'")
    return folder


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = make_checkout(tmp_path / "bun")
    monkeypatch.setenv("BUN_ENGINE_DIR", str(folder))
    return folder


@pytest.mark.usefixtures("checkout")
def test_hear_tells_news_from_repetition(tmp_path: Path) -> None:
    listener = jepa.connect("tea", folder=tmp_path / "latents")
    assert listener.hear("a") == jepa.Heard(True, None, None)
    assert listener.hear("a") == jepa.Heard(False, 1.0, None)

    (saved,) = (tmp_path / "latents").glob("*.json")
    assert json.loads(saved.read_text()) == {
        "encoder": "embed",
        "latent": "z",
        "messages": [{"latent": "bun-engine"}] * 2,
    }


@pytest.mark.usefixtures("checkout")
def test_loading_leaves_the_notebooks_modules_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = types.ModuleType("users")
    monkeypatch.setitem(sys.modules, "users", own)
    before = list(sys.path), sys.dont_write_bytecode

    assert jepa.connect("tea").hear("a").news

    assert sys.modules["users"] is own
    assert (sys.path, sys.dont_write_bytecode) == before


@pytest.mark.usefixtures("checkout")
def test_unreachable_server_says_what_to_start() -> None:
    with pytest.raises(jepa.JepaError, match="bun-engine start embed"):
        jepa.connect("tea", url="down")


def test_changed_interface_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = make_checkout(
        tmp_path / "bun", TALK.replace("def pack", "def pack_all")
    )
    monkeypatch.setenv("BUN_ENGINE_DIR", str(folder))
    with pytest.raises(jepa.JepaError, match="no longer has pack"):
        jepa.connect("tea")


def test_fetch_clones_then_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BUN_ENGINE_DIR", raising=False)
    origin = make_checkout(tmp_path / "origin")

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=origin,
            check=True,
            capture_output=True,
        )

    git("init")
    git("add", ".")
    git("commit", "-m", "one", "--no-gpg-sign")
    fetched = jepa.fetch(origin.as_uri())
    assert jepa._checkout() == fetched

    (origin / "scripts" / "users.py").write_text("NAME = 'newer'")
    git("commit", "-am", "two", "--no-gpg-sign")
    assert jepa.fetch(origin.as_uri()) == fetched
    assert "newer" in (fetched / "scripts" / "users.py").read_text()


def test_failed_fetch_names_the_way_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BUN_ENGINE_DIR", raising=False)
    with pytest.raises(jepa.JepaError, match="BUN_ENGINE_DIR"):
        jepa.fetch((tmp_path / "nothing").as_uri())


class _Embeddings(BaseHTTPRequestHandler):
    """Stands in for `bun-engine start embed`: counts letters."""

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        rows = [
            [float(text.count(chr(97 + i))) + 0.01 for i in range(26)]
            for text in body["input"]
        ]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(
            json.dumps({"data": [{"embedding": row} for row in rows]}).encode()
        )

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def embeddings() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), _Embeddings)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()


@pytest.mark.skipif(not BUN_ENGINE, reason="needs BUN_ENGINE_DIR")
def test_real_bun_engine_learns_from_saved_latents(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, embeddings: str
) -> None:
    assert BUN_ENGINE is not None
    monkeypatch.setenv("BUN_ENGINE_DIR", BUN_ENGINE)
    folder = tmp_path / "latents"

    def listen() -> jepa.Jepa:
        return jepa.connect("tea or coffee", url=embeddings, folder=folder)

    for n in range(5):
        listener = listen()
        assert listener.hear(f"{'tea ' * n}for the office").news
        assert not listener.hear(f"{'tea ' * n}for the office").news
        listener.hear("zzz xxx")
        listener.hear("quick brown fox")
        assert "learning" in listener.state or "0." in listener.state
    # Five talks with four messages each are enough to try the predictor.
    assert "learning" not in listen().state
