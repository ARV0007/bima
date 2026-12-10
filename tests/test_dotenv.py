import os

from bima import config


def test_dotenv_fills_only_unset_values_and_strips_comments(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "bima.yaml").write_text("llm: {mode: scripted}\n")
    (tmp_path / ".env").write_text(
        "# comment\nBIMA_TEST_A=hello   # trailing note\nexport BIMA_TEST_B='quoted'\nBIMA_TEST_C=from-file\nEMPTY=\n")
    monkeypatch.setenv("BIMA_HOME", str(tmp_path))
    monkeypatch.setenv("BIMA_TEST_C", "from-env")
    monkeypatch.delenv("BIMA_NO_DOTENV", raising=False)
    monkeypatch.setattr(config, "_DOTENV_LOADED", False)
    for k in ("BIMA_TEST_A", "BIMA_TEST_B"):
        monkeypatch.delenv(k, raising=False)
    names = config.load_dotenv()
    try:
        assert os.environ["BIMA_TEST_A"] == "hello" and os.environ["BIMA_TEST_B"] == "quoted"
        assert os.environ["BIMA_TEST_C"] == "from-env"          # real env wins
        assert sorted(names) == ["BIMA_TEST_A", "BIMA_TEST_B"]
    finally:
        for k in names:
            os.environ.pop(k, None)
