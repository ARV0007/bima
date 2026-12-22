import hashlib
import hmac
import json

from fastapi.testclient import TestClient

from bima.events import JobQueue, verify_signature
from bima.storage import Store


def test_jobs_are_idempotent_retried_and_dead_lettered():
    q = JobQueue(Store())
    calls = {"n": 0}

    def ok():
        calls["n"] += 1
        return {"fine": True}

    assert q.submit("sha1", ok)["status"] == "done"
    assert q.submit("sha1", ok)["duplicate"] and calls["n"] == 1      # GitHub redelivery: no rerun

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:          # fails once (n=2), succeeds on the retry (n=3)
            raise RuntimeError("provider down")
        return {"fine": True}

    job = q.submit("sha2", flaky)
    assert job["status"] == "done" and job["attempts"] == 2 and job["waited_s"] == 2.0

    def broken():
        raise RuntimeError("always")

    job = q.submit("sha3", broken)
    assert job["status"] == "dead" and job["waited_s"] == 2.0 + 4.0
    assert [d["key"] for d in q.dead_letters()] == ["sha3"]


def test_hmac_signature():
    body = b'{"after": "abc"}'
    sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert verify_signature(body, sig, "s3cret") and not verify_signature(body, "sha256=bad", "s3cret")
    assert verify_signature(body, None, "")          # verification off when no secret is set


def test_webhook_route_dedupes_by_sha(monkeypatch):
    import bima.events as ev
    monkeypatch.setattr(ev, "premium_check", lambda sha: {"sha": sha, "ok": True, "checks": []})
    from bima.api import app
    c = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))
    first = c.post("/webhooks/github", content=json.dumps({"after": "deadbeef"}))
    assert first.json()["duplicate"] is False
    assert c.get("/webhooks/deadbeef").json()["status"] == "done"
    assert c.post("/webhooks/github", content=json.dumps({"after": "deadbeef"})).json()["duplicate"] is True
