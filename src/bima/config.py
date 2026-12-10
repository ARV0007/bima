"""Load YAML config files with ${ENV_VAR:default} expansion.

Every tunable number in Bima lives in config/*.yaml so a reviewer can change an
assumption (a severity, a deductible, a failure rate) without touching code.
"""
from __future__ import annotations

import os
import re
from functools import cache
from pathlib import Path
from typing import Any

import yaml

_ENV_PATTERN = re.compile(r"\$\{([A-Z0-9_]+)(?::([^}]*))?\}")


def project_root() -> Path:
    """The repo root: the folder that holds config/. Override with BIMA_HOME."""
    env = os.environ.get("BIMA_HOME")
    if env:
        return Path(env).resolve()
    here = Path(__file__).resolve()
    for parent in [Path.cwd(), *here.parents]:
        if (parent / "config" / "bima.yaml").exists():
            return parent
    return Path.cwd()


_DOTENV_LOADED = False


def load_dotenv() -> list[str]:
    """Read the repo's .env once. Only fills variables that are NOT already set, so a real
    environment variable always wins. Returns the names it set (never the values)."""
    global _DOTENV_LOADED
    if _DOTENV_LOADED or os.environ.get("BIMA_NO_DOTENV"):
        return []
    _DOTENV_LOADED = True
    path = project_root() / ".env"
    if not path.exists():
        return []
    set_now = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        val = re.split(r"\s+#", val, maxsplit=1)[0].strip().strip('"').strip("'")   # drop "  # comment"
        if key and val and key not in os.environ:
            os.environ[key] = val
            set_now.append(key)
    return set_now


def llm_mode(override: str | None = None) -> str:
    """scripted (offline simulation) or openai (a real OpenAI-compatible model). One place decides."""
    load_dotenv()
    return override or os.environ.get("BIMA_LLM_MODE") or settings()["llm"]["mode"]


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        def repl(m: re.Match[str]) -> str:
            return os.environ.get(m.group(1), m.group(2) or "")
        return _ENV_PATTERN.sub(repl, value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


def load_yaml(name: str) -> dict[str, Any]:
    path = project_root() / "config" / name
    with open(path, encoding="utf-8") as f:
        return _expand(yaml.safe_load(f) or {})


@cache
def settings() -> dict[str, Any]:
    load_dotenv()
    return load_yaml("bima.yaml")


@cache
def severities() -> dict[str, Any]:
    return load_yaml("severity.yaml")["perils"]


@cache
def simulation() -> dict[str, Any]:
    return load_yaml("simulation.yaml")


@cache
def corpora_config() -> dict[str, Any]:
    return load_yaml("corpora.yaml")["corpora"]


def clear_caches() -> None:
    for fn in (settings, severities, simulation, corpora_config):
        fn.cache_clear()
