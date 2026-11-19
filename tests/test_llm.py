import os

import pytest

from fintrack.config import LLMConfig
from fintrack.llm import LLMUnavailable, Ollama, ollama_incomplete


@pytest.mark.skipif(os.name != "nt", reason="Windows install layout")
def test_incomplete_ollama_install_is_detected(tmp_path):
    exe = tmp_path / "ollama.exe"
    exe.write_bytes(b"")
    assert ollama_incomplete(str(exe))
    (tmp_path / "lib" / "ollama").mkdir(parents=True)
    assert not ollama_incomplete(str(exe))
    assert not ollama_incomplete(None)


def test_unreachable_server_gives_actionable_error():
    client = Ollama(LLMConfig(host="http://127.0.0.1:9", auto_start=False))
    assert not client.is_up()
    with pytest.raises(LLMUnavailable, match="Ollama"):
        client.ensure_ready()


def test_disabled_llm_is_reported():
    with pytest.raises(LLMUnavailable, match="disabled"):
        Ollama(LLMConfig(enabled=False)).ensure_ready()
