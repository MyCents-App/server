"""`/api/v1/engine/*` forwards to the engine and nothing else.

Auth is overridden with a fixed user and the engine is a stub, so these run
without Firebase, a database or a GPU. The lifespan is skipped on purpose
(the router is mounted on a bare app) for the same reason.
"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints import engine as engine_endpoint
from app.core import ratelimit
from app.core.auth import CurrentUser, current_user
from app.services import engine_proxy
from app.services.engine_proxy import EngineNotConfigured, EngineReply

USER = CurrentUser(uid="proxy-test-user", email="p@test.local")


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(engine_endpoint.router, prefix="/api/v1")
    app.dependency_overrides[current_user] = lambda: USER
    ratelimit.reset_all()
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    ratelimit.reset_all()


@pytest.fixture
def engine(monkeypatch):
    """Records what reached the engine; answers with a canned reply."""
    calls: dict = {}
    reply = {"value": EngineReply(200, b'{"ok": true, "items": []}', "application/json")}

    async def fake_extract(files):
        calls["files"] = files
        r = reply["value"]
        if isinstance(r, Exception):
            raise r
        return r

    async def fake_extract_text(payload):
        calls["payload"] = payload
        return reply["value"]

    async def fake_ready():
        return {"ok": True, "model_loaded": True}

    monkeypatch.setattr(engine_proxy, "extract", fake_extract)
    monkeypatch.setattr(engine_proxy, "extract_text", fake_extract_text)
    monkeypatch.setattr(engine_proxy, "ready", fake_ready)
    calls["reply"] = reply
    return calls


def test_ready_passes_through(client, engine):
    r = client.get("/api/v1/engine/ready")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_extract_forwards_files_in_order_and_returns_body_verbatim(client, engine):
    r = client.post("/api/v1/engine/extract", files=[
        ("files", ("p1.jpg", b"AAA", "image/jpeg")),
        ("files", ("p2.jpg", b"BBB", "image/jpeg")),
    ])
    assert r.status_code == 200
    assert r.json() == {"ok": True, "items": []}
    assert [f[1] for f in engine["files"]] == [b"AAA", b"BBB"]


def test_engine_error_status_passes_through(client, engine):
    engine["reply"]["value"] = EngineReply(413, b'{"detail": "too long"}', "application/json")
    r = client.post("/api/v1/engine/extract", files=[("files", ("p.jpg", b"x", "image/jpeg"))])
    assert r.status_code == 413 and r.json()["detail"] == "too long"


def test_no_file_is_400(client, engine):
    assert client.post("/api/v1/engine/extract", files=[]).status_code in (400, 422)


def test_too_many_pages_is_400(client, engine):
    files = [("files", (f"p{i}.jpg", b"x", "image/jpeg")) for i in range(6)]
    assert client.post("/api/v1/engine/extract", files=files).status_code == 400
    assert "files" not in engine  # never reached the engine


def test_oversized_upload_is_413_before_the_engine(client, engine, monkeypatch):
    monkeypatch.setattr(engine_endpoint, "MAX_UPLOAD_BYTES", 10)
    r = client.post("/api/v1/engine/extract", files=[("files", ("p.jpg", b"x" * 11, "image/jpeg"))])
    assert r.status_code == 413
    assert "files" not in engine


def test_non_image_is_415(client, engine):
    r = client.post("/api/v1/engine/extract", files=[("files", ("x.txt", b"hi", "text/plain"))])
    assert r.status_code == 415


def test_unconfigured_engine_is_503(client, engine):
    engine["reply"]["value"] = EngineNotConfigured()
    r = client.post("/api/v1/engine/extract", files=[("files", ("p.jpg", b"x", "image/jpeg"))])
    assert r.status_code == 503


def test_unreachable_engine_is_502(client, engine):
    engine["reply"]["value"] = ConnectionError("tunnel down")
    r = client.post("/api/v1/engine/extract", files=[("files", ("p.jpg", b"x", "image/jpeg"))])
    assert r.status_code == 502


def test_extract_text_forwards_payload(client, engine):
    r = client.post("/api/v1/engine/extract-text", json={"pages": ["a", "b"]})
    assert r.status_code == 200
    assert engine["payload"] == {"pages": ["a", "b"]}


def test_extract_is_rate_limited_per_user(client, engine):
    burst = ratelimit.extract_limit.burst
    codes = [
        client.post("/api/v1/engine/extract",
                    files=[("files", ("p.jpg", b"x", "image/jpeg"))]).status_code
        for _ in range(burst + 1)
    ]
    assert codes[:burst] == [200] * burst
    assert codes[-1] == 429


# --- categorize: the one call that interprets the reply ---------------------

@pytest.fixture
def engine_url(monkeypatch):
    from app.core.config import get_settings
    settings = get_settings()
    monkeypatch.setattr(settings, "engine_url", "https://engine.test")
    monkeypatch.setattr(settings, "engine_api_key", "k")
    return settings


async def _categorize(monkeypatch, handler, items=None):
    """Run engine_proxy.categorize against a stubbed transport."""
    real_client = engine_proxy._client

    def client():
        c = real_client()
        c._transport = httpx.MockTransport(handler)
        return c

    monkeypatch.setattr(engine_proxy, "_client", client)
    return await engine_proxy.categorize(
        "7-Eleven", items or [{"name": "a", "name_en": None}, {"name": "b", "name_en": "B"}]
    )


async def test_categorize_returns_labels(engine_url, monkeypatch):
    def handler(request):
        body = json.loads(request.content)
        assert body["shopName"] == "7-Eleven"
        assert body["items"] == [{"name": "a", "nameEn": None}, {"name": "b", "nameEn": "B"}]
        return httpx.Response(200, json={"ok": True, "items": [
            {"category": "Groceries", "subcategory": None},
            {"category": "Food & Dining", "subcategory": "Restaurants"}]})

    assert await _categorize(monkeypatch, handler) == [
        {"category": "Groceries", "subcategory": None},
        {"category": "Food & Dining", "subcategory": "Restaurants"}]


async def test_categorize_decline_is_none(engine_url, monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"ok": False, "error": "model output unusable"})

    assert await _categorize(monkeypatch, handler) is None


async def test_categorize_wrong_length_is_none(engine_url, monkeypatch):
    """The positional contract: a short list cannot be matched back by name."""
    def handler(request):
        return httpx.Response(200, json={"ok": True, "items": [
            {"category": "Groceries", "subcategory": None}]})

    assert await _categorize(monkeypatch, handler) is None


async def test_categorize_http_error_is_none(engine_url, monkeypatch):
    def handler(request):
        return httpx.Response(503, text="overloaded")

    assert await _categorize(monkeypatch, handler) is None


async def test_categorize_html_from_a_dead_tunnel_is_none(engine_url, monkeypatch):
    def handler(request):
        return httpx.Response(200, text="<html>ERR_NGROK_3200</html>")

    assert await _categorize(monkeypatch, handler) is None


async def test_categorize_without_an_engine_is_none():
    assert await engine_proxy.categorize("shop", [{"name": "a"}]) is None


async def test_categorize_with_no_items_is_none(engine_url):
    assert await engine_proxy.categorize("shop", []) is None
