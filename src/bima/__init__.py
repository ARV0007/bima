"""Bima: an AI underwriter for AI agents."""

from bima.config import load_dotenv as _load_dotenv

__version__ = "2.1.0"

# Read .env before ANY code looks at a setting. Reading it lazily (on the first settings() call)
# let `bima real-run` check BIMA_LLM_MODE too early and quietly fall back to the simulation.
_load_dotenv()
