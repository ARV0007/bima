"""Issue, sign and verify policies; publish them on an agent card.

Signing proves the policy wasn't edited after Bima issued it. Ed25519 because it's small,
fast, standard, and has no parameters to get wrong.

Key handling: the private key comes from BIMA_SIGNING_KEY (base64 of 32 raw bytes). If it's
missing, a development key is generated in .bima/dev_signing_key and a warning is logged.
Never commit a real key.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import uuid
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from bima.config import project_root, settings
from bima.models import Policy, Quote, SignedPolicy

log = logging.getLogger("bima.policy")
EXTENSION_URI = "https://github.com/ARV0007/bima/ext/risk-quote/v1"


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()


def load_private_key() -> Ed25519PrivateKey:
    raw = os.environ.get("BIMA_SIGNING_KEY")
    if raw:
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(raw))
    path = project_root() / ".bima" / "dev_signing_key"
    if path.exists():
        return Ed25519PrivateKey.from_private_bytes(base64.b64decode(path.read_text().strip()))
    log.warning("BIMA_SIGNING_KEY not set: generating a DEVELOPMENT key at %s", path)
    key = Ed25519PrivateKey.generate()
    path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    # 0600 from the start: whoever reads this file can sign policies as Bima
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(base64.b64encode(raw_bytes).decode())
    return key


def _pub_b64(key: Ed25519PrivateKey) -> str:
    return base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()


def issue(quote: Quote, approved_by: str, evidence_run_ids: list[str], notes: list[str] | None = None) -> Policy:
    return Policy(policy_id=f"BIMA-{uuid.uuid4().hex[:10].upper()}", issuer=settings()["policy"]["issuer"],
                  quote=quote, approved_by=approved_by, evidence_run_ids=evidence_run_ids[:50], notes=notes or [])


def sign(policy: Policy, key: Ed25519PrivateKey | None = None) -> SignedPolicy:
    key = key or load_private_key()
    sig = key.sign(canonical(policy.model_dump(mode="json")))
    return SignedPolicy(policy=policy, signature_b64=base64.b64encode(sig).decode(), public_key_b64=_pub_b64(key))


def verify(sp: SignedPolicy, trusted_public_key_b64: str | None = None) -> bool:
    """True only if the signature matches AND (when given) the key is the one you trust."""
    if trusted_public_key_b64 and sp.public_key_b64 != trusted_public_key_b64:
        return False
    pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(sp.public_key_b64))
    try:
        pub.verify(base64.b64decode(sp.signature_b64), canonical(sp.policy.model_dump(mode="json")))
        return True
    except InvalidSignature:
        return False


def agent_card(name: str, url: str, description: str, sp: SignedPolicy) -> dict[str, Any]:
    """An A2A-style agent card with the signed policy attached as an extension.

    The extension shape here is Bima's own. Check field names against the A2A v1.0 schema
    before claiming conformance.
    """
    q = sp.policy.quote
    return {
        "name": name, "description": description, "url": url, "version": q.agent_version,
        "capabilities": {"extensions": [{
            "uri": EXTENSION_URI, "description": "Bima risk quote: expected loss per 1,000 tasks, signed",
            "required": False,
            "params": {"summary": {"expected_loss_inr": q.expected_loss_inr, "premium_inr": q.premium_inr,
                                   "interval_90_inr": list(q.interval_90_inr), "basis_tasks": q.basis_tasks,
                                   "model": q.model, "exclusions": q.exclusions},
                       "signed_policy": sp.model_dump(mode="json")}}]},
        "skills": [{"id": "support", "name": "Customer support", "description": description}],
    }


def choose_delegate(cards: list[dict[str, Any]], trusted_public_key_b64: str, max_expected_loss_inr: float) -> dict[str, Any] | None:
    """What a delegating agent does: verify each card's policy, drop risky ones, pick the cheapest in total."""
    best, best_cost = None, float("inf")
    for card in cards:
        ext = next((e for e in card.get("capabilities", {}).get("extensions", []) if e.get("uri") == EXTENSION_URI), None)
        if not ext:
            continue
        sp = SignedPolicy.model_validate(ext["params"]["signed_policy"])
        if not verify(sp, trusted_public_key_b64):
            continue
        q = sp.policy.quote
        if q.expected_loss_inr > max_expected_loss_inr:
            continue
        if q.total_cost_per_basis_inr < best_cost:
            best, best_cost = card, q.total_cost_per_basis_inr
    return best
