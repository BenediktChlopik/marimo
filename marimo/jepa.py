# Copyright 2026 Marimo. All rights reserved.
"""Connect a notebook to the JEPA listener of bun-engine.

The listener turns each message into one vector, its latent, and predicts the
latent of the next message. That tells whether something is new, a repetition,
or what was expected:

```python
from marimo.jepa import connect

jepa = connect("Why do sales drop in March?")
jepa.hear("Sales drop because of the holidays.")
# Heard(news=True, again=None, expected=None)
```

An agent in code mode can pass it what a cell computed: `jepa.hear(cell.trace)`.

The encoder, the predictor and the listener are bun-engine's own code, loaded
from a checkout: the folder in `BUN_ENGINE_DIR`, or else a copy that
`connect()` fetches with git on first use. The vectors come from its embedding
server (`bun-engine start embed`).

`python -m marimo.jepa` updates the copy and checks the connection.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

from marimo._utils.xdg import marimo_cache_dir, marimo_state_dir

if TYPE_CHECKING:
    from collections.abc import Iterator
    from types import ModuleType

__all__ = ["Heard", "Jepa", "JepaError", "connect", "fetch"]

REPOSITORY = "https://github.com/BenediktChlopik/bun-engine"
EMBED_URL = "http://127.0.0.1:8081/v1"
# What this module uses of bun-engine's `scripts/talk.py`.
_INTERFACE = ("Encoder", "Listener", "TalkError", "pack")


class JepaError(RuntimeError):
    """bun-engine is missing, has changed, or does not answer."""


@dataclass(frozen=True)
class Heard:
    """What the listener makes of one message.

    Attributes:
        news: Whether the message is neither a repetition nor expected.
        again: Similarity to the closest earlier message, up to 1. None for
            the first message.
        expected: Similarity to the predicted message, up to 1. None while the
            predictor is still learning.
    """

    news: bool
    again: float | None
    expected: float | None


class Jepa:
    """A listener for one topic. Create it with `connect()`."""

    def __init__(
        self, talk: ModuleType, topic: str, url: str, model: str, folder: Path
    ) -> None:
        self._talk = talk
        self._latents: list[str] = []
        self._folder = folder
        self._file = (
            folder / f"{time.strftime('%Y%m%d')}-{time.time_ns()}.json"
        )
        with self._errors():
            self._listener = talk.Listener(
                talk.Encoder(url, model), topic, str(folder)
            )

    @property
    def state(self) -> str:
        """Whether the predictor is at work, or how much it has yet to learn."""
        return str(self._listener.state)

    def hear(self, text: str) -> Heard:
        """Take in the next message."""
        with self._errors():
            heard = self._listener.hear(text)
        self._latents.append(heard["latent"])
        self._save()
        return Heard(
            news=bool(heard["news"]),
            again=heard["again"],
            expected=heard["expected"],
        )

    def ahead(self) -> bool:
        """Predict the next message: has something like it been said already?

        Always False while the predictor is still learning.
        """
        with self._errors():
            return bool(self._listener.ahead())

    def _save(self) -> None:
        """Keep the latents, which later predictors learn from, but no text."""
        listener = self._listener
        self._folder.mkdir(parents=True, exist_ok=True)
        partial = self._file.with_suffix(".tmp")
        partial.write_text(
            json.dumps(
                {
                    "encoder": listener.encoder.model,
                    "latent": self._talk.pack(listener.topic),
                    "messages": [{"latent": z} for z in self._latents],
                }
            ),
            encoding="utf-8",
        )
        partial.replace(self._file)

    @contextmanager
    def _errors(self) -> Iterator[None]:
        try:
            yield
        except self._talk.TalkError as e:
            raise JepaError(
                f"{e}\nIs the embedding server running? Start it with "
                "`bun-engine start embed`."
            ) from e


def connect(
    topic: str,
    *,
    url: str = EMBED_URL,
    model: str = "embed",
    folder: str | os.PathLike[str] | None = None,
) -> Jepa:
    """Start listening to messages about a topic.

    Fetches bun-engine if there is no checkout yet.

    Args:
        topic: What the messages are about. The predictor starts from it.
        url: An OpenAI-compatible address that serves embeddings.
        model: The embedding model's name there.
        folder: Where latents are kept, for the predictor to learn from.
            Defaults to a folder in marimo's state directory.
    """
    return Jepa(
        _load(_checkout() or fetch()),
        topic,
        url,
        model,
        Path(folder) if folder else marimo_state_dir() / "jepa",
    )


def fetch(repository: str = REPOSITORY) -> Path:
    """Fetch bun-engine, or update the fetched copy. Returns its folder.

    A checkout named by `BUN_ENGINE_DIR` is yours and is never changed.
    """
    own = os.environ.get("BUN_ENGINE_DIR")
    if own:
        return Path(own)
    target = marimo_cache_dir() / "bun-engine"
    if (target / ".git").exists():
        _git("-C", str(target), "fetch", "--depth=1", repository, "HEAD")
        _git("-C", str(target), "reset", "--hard", "FETCH_HEAD")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        # Without the submodules: they are the engines, several gigabytes.
        _git("clone", "--depth=1", repository, str(target))
    _load.cache_clear()
    return target


def _git(*args: str) -> None:
    try:
        subprocess.run(
            ["git", *args],
            check=True,
            capture_output=True,
            text=True,
            # Fail instead of waiting for a password nobody can type.
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.CalledProcessError) as e:
        reason = getattr(e, "stderr", None) or e
        raise JepaError(
            f"Could not fetch bun-engine: {str(reason).strip()}\n"
            "The repository is private: git needs access to it. Or set "
            "BUN_ENGINE_DIR to a checkout."
        ) from e


def _checkout() -> Path | None:
    own = os.environ.get("BUN_ENGINE_DIR")
    folder = Path(own) if own else marimo_cache_dir() / "bun-engine"
    return folder if own or folder.exists() else None


@lru_cache(maxsize=1)
def _load(checkout: Path) -> ModuleType:
    """Import bun-engine's `scripts/talk.py` without side effects.

    The script puts its folder on `sys.path` and imports a sibling called
    `users`. In a kernel, either could shadow the notebook's own modules.
    """
    path = checkout / "scripts" / "talk.py"
    spec = importlib.util.spec_from_file_location("_bun_engine_talk", path)
    if not path.is_file() or spec is None or spec.loader is None:
        raise JepaError(f"No bun-engine checkout in {checkout}.")

    siblings = {file.stem for file in path.parent.glob("*.py")}
    search_path, bytecode = list(sys.path), sys.dont_write_bytecode
    hidden: dict[str, Any] = {
        name: sys.modules.pop(name) for name in siblings & sys.modules.keys()
    }
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = search_path
        sys.dont_write_bytecode = bytecode
        for name in siblings & sys.modules.keys():
            del sys.modules[name]
        sys.modules.update(hidden)

    missing = [name for name in _INTERFACE if not hasattr(module, name)]
    if missing:
        raise JepaError(
            f"bun-engine in {checkout} has changed: {path.name} no longer has "
            f"{', '.join(missing)}."
        )
    if getattr(module, "np", True) is None:
        raise JepaError("The JEPA listener needs numpy.")
    return module


def _main() -> None:
    checkout = fetch()
    click.echo(f"bun-engine: {checkout}")
    jepa = Jepa(
        _load(checkout),
        "connection check",
        os.environ.get("BUN_ENGINE_EMBED_URL", EMBED_URL),
        "embed",
        marimo_state_dir() / "jepa",
    )
    click.echo(f"embeddings: answer\npredictor: {jepa.state}")


if __name__ == "__main__":
    try:
        _main()
    except JepaError as e:
        sys.exit(str(e))
