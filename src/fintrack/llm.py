"""Minimal client for a local Ollama server (stdlib only - nothing leaves localhost)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .config import LLMConfig


class LLMError(RuntimeError):
    pass


class LLMUnavailable(LLMError):
    pass


def find_ollama() -> str | None:
    exe = shutil.which("ollama")
    if exe:
        return exe
    if sys.platform == "darwin":  # the Mac app bundles the command and may not have linked it yet
        candidate = Path("/Applications/Ollama.app/Contents/Resources/ollama")
    else:
        candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
    return str(candidate) if candidate.is_file() else None


def install_hint() -> str:
    how = {"win32": "winget install Ollama.Ollama", "darwin": "brew install ollama"}.get(
        sys.platform, "curl -fsSL https://ollama.com/install.sh | sh")
    return f"https://ollama.com/download or with:  {how}"


def ollama_incomplete(exe: str | None) -> bool:
    """A Windows install with only ollama.exe (no lib\\ollama runtime) can download models but not run them."""
    if not exe or os.name != "nt":
        return False
    folder = Path(exe).resolve().parent
    return not ((folder / "lib" / "ollama").is_dir() or (folder / "llama-server.exe").is_file())


class Ollama:
    def __init__(self, cfg: LLMConfig):
        self.cfg = cfg
        self.host = cfg.host.rstrip("/")
        self.model = cfg.model

    # ----------------------------------------------------------------- transport
    def _request(self, path: str, payload: dict | None = None, timeout: float = 5.0) -> dict:
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            self.host + path, data=data, method="POST" if data is not None else "GET",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            low = body.lower()
            if exc.code == 404 and "not found" in low:
                raise LLMUnavailable(
                    f"The model '{self.model}' is not downloaded yet. Run:  ollama pull {self.model}"
                ) from exc
            if "llama-server" in low or ("runner" in low and "not found" in low):
                raise LLMUnavailable(
                    "Your Ollama installation is incomplete (its model runner is missing), so models cannot run. "
                    f"Reinstall it from {install_hint()}"
                ) from exc
            if "memory" in low:
                raise LLMUnavailable(
                    f"Not enough free memory to load '{self.model}'. Close some apps, or set a smaller model in "
                    "config.toml (e.g. qwen2.5:1.5b)."
                ) from exc
            raise LLMError(f"Ollama returned HTTP {exc.code}: {body[:300]}") from exc
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            raise LLMUnavailable(f"Cannot reach Ollama at {self.host} ({exc}).") from exc

    def is_up(self) -> bool:
        try:
            self._request("/api/version", timeout=2)
            return True
        except LLMError:
            return False

    def start_server(self, wait_seconds: float = 25.0) -> bool:
        exe = find_ollama()
        if not exe:
            return False
        flags = 0
        if os.name == "nt":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        log = open(Path(tempfile.gettempdir()) / "fintrack-ollama.log", "ab")
        # start_new_session (ignored on Windows) keeps Ctrl+C in this terminal from stopping the server
        subprocess.Popen([exe, "serve"], stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                         creationflags=flags, close_fds=True, start_new_session=True)
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            if self.is_up():
                return True
            time.sleep(0.5)
        return False

    def models(self) -> list[str]:
        data = self._request("/api/tags", timeout=5)
        return [m.get("name", "") for m in data.get("models", [])]

    def has_model(self) -> bool:
        names = self.models()
        want = self.model if ":" in self.model else self.model + ":latest"
        return want in names or self.model in names

    def ensure_ready(self) -> None:
        if not self.cfg.enabled:
            raise LLMUnavailable("The local LLM is disabled in config.toml ([llm] enabled = false).")
        if not self.is_up():
            local = any(h in self.host for h in ("127.0.0.1", "localhost"))
            if local and ollama_incomplete(find_ollama()):
                raise LLMUnavailable(
                    "Your Ollama installation is incomplete (only ollama.exe, without its lib\\ollama runtime), so "
                    f"models cannot run. Reinstall it from {install_hint()}")
            if not (self.cfg.auto_start and self.start_server()):
                hint = "Start it with:  ollama serve" if find_ollama() else f"Install it from {install_hint()}"
                raise LLMUnavailable(f"Ollama is not running. {hint}")
        if not self.has_model():
            raise LLMUnavailable(f"The model '{self.model}' is not downloaded yet. Run:  ollama pull {self.model}")
        # load it now: surfaces runner/memory problems up front and makes the first answer faster
        self._request("/api/generate", {"model": self.model, "prompt": "", "keep_alive": self.cfg.keep_alive},
                      timeout=self.cfg.timeout_seconds)

    # ----------------------------------------------------------------- chat
    def chat(self, messages: list[dict], schema: dict | None = None, temperature: float = 0.0,
             max_tokens: int | None = None) -> str:
        # repeat_penalty 1.0: SQL and JSON are legitimately repetitive, and the default penalty
        # pushes small models away from the few-shot examples they are meant to follow
        options: dict = {"temperature": temperature, "num_ctx": self.cfg.num_ctx, "repeat_penalty": 1.0}
        if max_tokens:
            options["num_predict"] = max_tokens
        payload: dict = {"model": self.model, "messages": messages, "stream": False,
                         "keep_alive": self.cfg.keep_alive, "options": options}
        if schema is not None:
            payload["format"] = schema
        data = self._request("/api/chat", payload, timeout=self.cfg.timeout_seconds)
        content = (data.get("message") or {}).get("content", "")
        return re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()

    def chat_json(self, system: str, user: str, schema: dict, max_tokens: int | None = None) -> dict:
        text = self.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                         schema=schema, max_tokens=max_tokens)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            m = re.search(r"\{.*\}", text, re.S)
            if m:
                try:
                    return json.loads(m.group(0))
                except json.JSONDecodeError:
                    pass
        raise LLMError(f"The model returned invalid JSON: {text[:200]}")
