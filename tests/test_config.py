import pytest

from fintrack.config import load_config


def test_paths_expand_environment_variables(tmp_path, monkeypatch):
    sync = tmp_path / "Cloud Drive"
    monkeypatch.setenv("FIN_TEST_SYNC", str(sync))
    (tmp_path / "config.toml").write_text('[paths]\nreports_dir = "%FIN_TEST_SYNC%/Money Reports"\n', encoding="utf-8")
    assert load_config(tmp_path).reports_dir == sync / "Money Reports"


def test_unset_variable_is_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.delenv("FIN_TEST_MISSING", raising=False)
    (tmp_path / "config.toml").write_text('[paths]\nreports_dir = "%FIN_TEST_MISSING%/x"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="not set"):
        load_config(tmp_path)


def test_config_with_byte_order_mark_loads(tmp_path):
    (tmp_path / "config.toml").write_bytes(b"\xef\xbb\xbf[llm]\nmodel = \"qwen2.5:1.5b\"\n")
    assert load_config(tmp_path).llm.model == "qwen2.5:1.5b"
