import os

import pytest

os.environ.setdefault("BIMA_LLM_MODE", "scripted")
os.environ.setdefault("BIMA_NO_DOTENV", "1")   # a developer's .env must never change test results


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    monkeypatch.setenv("BIMA_DB_URL", f"sqlite:///{tmp_path}/bima.db")
    from bima.config import clear_caches
    clear_caches()
    yield
    clear_caches()
