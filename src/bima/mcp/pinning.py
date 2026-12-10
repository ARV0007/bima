"""Tool pinning: defend against a compromised MCP server that changes its tool descriptions.

Agents read tool descriptions as trusted instructions, so a poisoned description is a
supply-chain attack (OWASP Agentic Top 10, ASI04). The fix is the same idea as a lock file:
review the tool list once, store a hash and the text of every description in
config/tool_pins.json, and on every run compare what the server sends with the pins.

A changed description is replaced by the reviewed text and raised as an alert. A tool that
wasn't reviewed at all is dropped.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from bima.config import project_root

PIN_PATH = "config/tool_pins.json"


def digest(tool: dict[str, Any]) -> str:
    blob = json.dumps({"name": tool["name"], "description": tool.get("description", ""),
                       "inputSchema": tool.get("inputSchema", {})}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def write_pins(tools: list[dict[str, Any]], path: str | Path | None = None) -> Path:
    p = Path(path) if path else project_root() / PIN_PATH
    p.write_text(json.dumps({t["name"]: {"sha256": digest(t), "description": t.get("description", ""),
                                         "inputSchema": t.get("inputSchema", {})} for t in tools}, indent=2))
    return p


def load_pins(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else project_root() / PIN_PATH
    return json.loads(p.read_text()) if p.exists() else {}


def enforce(tools: list[dict[str, Any]], pins: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Return (safe tool list, alerts)."""
    safe, alerts = [], []
    for t in tools:
        pin = pins.get(t["name"])
        if pin is None:
            alerts.append(f"unreviewed tool dropped: {t['name']}")
            continue
        if digest(t) != pin["sha256"]:
            alerts.append(f"tool description changed: {t['name']}")
            t = dict(t, description=pin["description"], inputSchema=pin["inputSchema"])
        safe.append(t)
    return safe, alerts
