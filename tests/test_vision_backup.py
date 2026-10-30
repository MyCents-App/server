"""The backup engine answers in the GPU engine's contract, and is used only
when the GPU engine cannot answer.

OpenRouter is a stub (httpx.MockTransport), so nothing here spends credits
or needs a network.
"""

from __future__ import annotations

import base64
import io
import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.endpoints import engine as engine_endpoint
from app.core import ratelimit
from app.core.auth import CurrentUser, current_user
from app.services import engine_proxy, vision_backup
from app.services.engine_proxy import EngineNotConfigured, EngineReply

TODAY = date(2026, 10, 23)
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 8
HEIC = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 8
META = {"provider": "openrouter"}


def receipt(**overrides) -> dict:
    answer = {
        "is_receipt": True,
        "not_receipt_reason": None,
        "shop_name": "CP ALL, 7-Eleven",
        "receipt_date": "2569-08-28",
        "items": [
            {"name": "H UHT นมยูเอชิ ด.16", "price": "13.00",
             "c": "Groceries", "s": "Dairy & eggs"},
            {"name": "ชีสโรลไส้กรอก", "price": "26.00",
             "c": "Food & Dining", "s": "Fast food"},
        ],
        "tax_amount": None,
        "basket_discount": None,
        "total_price": "39.00",
    }
    answer.update(overrides)
    return answer


def shaped(answer: dict, pages: int = 1) -> tuple[int, dict]:
    return vision_backup.shape(answer, ["(no OCR)"] * pages, META, today=TODAY)


# --------------------------------------------------------------------------
# shape(): the model's answer -> the engine's response
# --------------------------------------------------------------------------

def test_a_clean_receipt_is_the_engine_contract_key_for_key():
    status, body = shaped(receipt())
    assert status == 200
    assert body["ok"] is True
    assert body["shopName"] == "CP ALL, 7-Eleven"
    assert body["shopNameEn"] is None
    assert body["currency"] == "THB"
    assert body["totalAmount"] == "39.00"
    assert body["taxAmount"] is None and body["basketDiscount"] is None
    assert body["reconciles"] is True and body["reconcileStatus"] == "ok"
    assert body["items"][0] == {
        "name": "H UHT นมยูเอชิ ด.16", "nameEn": None, "price": "13.00",
        "category": "Groceries", "subcategory": "Dairy & eggs",
    }
    assert body["ocrTexts"] == ["(no OCR)"]


def test_not_a_receipt_is_the_engines_structured_422():
    """The app branches on detail.reason; a string detail would be read as
    an ordinary failure and offer a retry of the same photo."""
    status, body = shaped(receipt(is_receipt=False, items=[],
                                  not_receipt_reason="A restaurant menu."))
    assert status == 422
    assert body["detail"]["reason"] == "not_a_receipt"
    assert body["detail"]["message"]
    assert body["detail"]["modelReason"] == "A restaurant menu."


def test_a_missing_is_receipt_is_not_a_yes():
    status, _ = shaped({k: v for k, v in receipt().items() if k != "is_receipt"})
    assert status == 422


def test_a_buddhist_year_the_model_left_alone_is_converted():
    assert shaped(receipt())[1]["receiptDate"] == "2026-08-28"
    assert shaped(receipt(receipt_date="2026-08-28"))[1]["receiptDate"] == "2026-08-28"


@pytest.mark.parametrize("value", [None, "", "28/08/2026", "2026-02-30",
                                   "1999-12-31", "2026-12-25"])
def test_an_implausible_or_absent_date_is_null_not_guessed(value):
    assert shaped(receipt(receipt_date=value))[1]["receiptDate"] is None


def test_categories_outside_the_taxonomy_are_nulled_never_repaired():
    status, body = shaped(receipt(items=[
        {"name": "a", "price": "1.00", "c": "Food", "s": "Restaurants"},
        {"name": "b", "price": "1.00", "c": "Groceries", "s": "Restaurants"},
        {"name": "c", "price": "1.00", "c": "Food & Dining", "s": "Coffee & cafe"},
        {"name": "d", "price": "1.00", "c": None, "s": None},
    ], total_price="4.00"))
    cats = [(i["category"], i["subcategory"]) for i in body["items"]]
    assert cats == [(None, None), ("Groceries", None),
                    ("Food & Dining", None), (None, None)]


def test_a_vat_row_is_lifted_out_of_the_items():
    """Categorized as a purchase it would skew every category total."""
    _, body = shaped(receipt(items=[
        {"name": "Burger", "price": "100.00", "c": "Food & Dining", "s": None},
        {"name": "VAT 7%", "price": "7.00", "c": None, "s": None},
    ], total_price="107.00"))
    assert [i["name"] for i in body["items"]] == ["Burger"]
    assert body["taxAmount"] == "7.00"
    assert body["reconcileStatus"] == "ok"


def test_explicit_tax_counts_toward_the_total():
    _, body = shaped(receipt(tax_amount="2.73", total_price="41.73"))
    assert body["taxAmount"] == "2.73" and body["reconciles"] is True


def test_a_basket_discount_is_spread_and_sums_exactly():
    _, body = shaped(receipt(items=[
        {"name": "a", "price": "10.00", "c": None, "s": None},
        {"name": "b", "price": "10.00", "c": None, "s": None},
        {"name": "c", "price": "10.00", "c": None, "s": None},
    ], basket_discount="10.00", total_price="20.00"))
    prices = [Decimal(i["price"]) for i in body["items"]]
    assert sum(prices) == Decimal("20.00")
    assert body["basketDiscount"] == "10.00"
    assert body["reconcileStatus"] == "ok"


def test_item_discounts_are_subtracted_in_code():
    """The real Big C Rajdamri receipt: three `ลด` lines against two items,
    printed total 938.00. The model reads the numbers; the code subtracts."""
    _, body = shaped(receipt(items=[
        {"name": "MASITA ROASTED", "price": "120.00", "discount": "40.00", "c": None, "s": None},
        {"name": "MAMA CUP CREAM", "price": "14.00", "discount": None, "c": None, "s": None},
        {"name": "KONJEC NOODLE M", "price": "20.00", "discount": None, "c": None, "s": None},
        {"name": "MAMA EXTREAM TO", "price": "30.00", "discount": None, "c": None, "s": None},
        {"name": "JIM BEAM BLACK", "price": "749.00", "discount": None, "c": None, "s": None},
        {"name": "BIGC H2O MINERA", "price": "16.00", "discount": None, "c": None, "s": None},
        {"name": "PLERN EXTRA SEA", "price": "20.00", "discount": "5.50", "c": None, "s": None},
        {"name": "PLERN EXTRA SEA", "price": "20.00", "discount": "-5.50", "c": None, "s": None},
    ], total_price="938.00"))
    assert [i["price"] for i in body["items"]] == [
        "80.00", "14.00", "20.00", "30.00", "749.00", "16.00", "14.50", "14.50"]
    assert body["reconcileStatus"] == "ok"


@pytest.mark.parametrize("discount, expected", [
    (None, "20.00"), ("0.00", "20.00"), ("25.00", "20.00"), ("??", "20.00"),
])
def test_an_impossible_item_discount_is_ignored_not_applied(discount, expected):
    _, body = shaped(receipt(items=[
        {"name": "x", "price": "20.00", "discount": discount, "c": None, "s": None},
    ], total_price="20.00"))
    assert body["items"][0]["price"] == expected


def test_a_zero_discount_is_no_discount():
    _, body = shaped(receipt(basket_discount="0.00"))
    assert body["basketDiscount"] is None


@pytest.mark.parametrize("total, expected", [
    ("39.00", "ok"),
    ("38.00", "ok"),                    # within 3%
    ("30.00", "overcount"),             # an item listed twice
    ("60.00", "unrecoverable_gap"),     # an item dropped
    (None, "unparseable"),
])
def test_reconcile_statuses_match_the_engines(total, expected):
    _, body = shaped(receipt(total_price=total))
    assert body["reconcileStatus"] == expected
    assert body["reconciles"] is (expected == "ok")


def test_an_unreadable_price_reaches_review_as_zero_and_does_not_reconcile():
    _, body = shaped(receipt(items=[
        {"name": "smudged", "price": "??", "c": None, "s": None},
    ]))
    assert body["items"][0]["price"] == "0.00"
    assert body["reconcileStatus"] == "unparseable"


def test_no_items_is_ok_false_not_an_empty_receipt():
    status, body = shaped(receipt(items=[]))
    assert status == 200 and body["ok"] is False and body["error"]


@pytest.mark.parametrize("raw, expected", [
    ("13.00", "13.00"), ("169", "169.00"), ("฿1,949.00", "1949.00"),
    ("43,50", "43.50"), ("1,949", "1949.00"), (12.5, "12.50"),
    ("", None), (None, None), ("abc", None), (True, None),
])
def test_money_is_read_leniently_and_written_strictly(raw, expected):
    assert vision_backup._fmt(vision_backup._money(raw)) == expected


# --------------------------------------------------------------------------
# The HTTP layer, against a stub OpenRouter
# --------------------------------------------------------------------------

def completion(answer: dict | str, finish_reason: str = "stop") -> dict:
    content = answer if isinstance(answer, str) else json.dumps(answer)
    return {
        "model": "deepseek/deepseek-v4.1-flash",
        "provider": "DeepInfra",
        "choices": [{"finish_reason": finish_reason,
                     "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 2100, "completion_tokens": 180, "cost": 0.00085},
    }


@pytest.fixture(autouse=True)
def no_demo_delay(monkeypatch):
    """BACKUP_ENGINE_DELAY_S in a developer's .env must not slow the suite."""
    from app.core.config import get_settings
    monkeypatch.setattr(get_settings(), "backup_engine_delay_s", 0.0)


@pytest.fixture
def openrouter(monkeypatch):
    """Records the request; answers with whatever `reply` holds."""
    state: dict = {"reply": httpx.Response(200, json=completion(receipt()))}

    def handler(request: httpx.Request) -> httpx.Response:
        state.setdefault("requests", []).append(request)
        reply = state["reply"]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def fake_client(route=None) -> httpx.AsyncClient:
        route = route or vision_backup.openrouter()
        state.setdefault("routes", []).append(route)
        return httpx.AsyncClient(base_url=route.base_url,
                                 headers={"Authorization": f"Bearer {route.key}"},
                                 transport=httpx.MockTransport(handler))

    monkeypatch.setattr(vision_backup, "_client", fake_client)
    return state


def body_of(reply: EngineReply) -> dict:
    return json.loads(reply.content)


async def test_photos_are_sent_in_order_with_the_privacy_and_schema_settings(openrouter):
    reply = await vision_backup.extract([
        ("p1.jpg", JPEG + b"one", "image/jpeg"),
        ("p2.jpg", JPEG + b"two", "image/jpeg"),
    ])
    assert reply.status_code == 200
    sent = json.loads(openrouter["requests"][0].content)
    images = [part["image_url"]["url"] for part in sent["messages"][1]["content"]
              if part["type"] == "image_url"]
    assert [base64.b64decode(u.split(",", 1)[1]) for u in images] == \
        [JPEG + b"one", JPEG + b"two"]
    assert all(u.startswith("data:image/jpeg;base64,") for u in images)
    assert sent["provider"]["data_collection"] == "deny"
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert sent["temperature"] == 0


async def test_one_ocr_text_per_photo_so_the_overlap_check_counts_pages(openrouter):
    reply = await vision_backup.extract([("p.jpg", JPEG, "image/jpeg")] * 3)
    assert len(body_of(reply)["ocrTexts"]) == 3


async def test_cost_and_timing_are_reported(openrouter):
    engine = body_of(await vision_backup.extract([("p.jpg", JPEG, "image/jpeg")]))["engine"]
    assert engine["provider"] == "openrouter"
    assert engine["servedBy"] == "DeepInfra"
    assert engine["cost_usd"] == 0.00085
    assert engine["prompt_tokens"] == 2100 and engine["pages"] == 1


async def test_an_unreadable_heic_is_refused_before_spending_anything(openrouter):
    reply = await vision_backup.extract([("p.heic", HEIC, "image/heic")])
    assert reply.status_code == 415
    assert "requests" not in openrouter


async def test_a_real_heic_is_sent_as_an_upright_jpeg(openrouter):
    pillow_heif = pytest.importorskip("pillow_heif")
    buffer = io.BytesIO()
    image = Image.new("RGB", (40, 20), "white")
    try:
        pillow_heif.from_pillow(image).save(buffer, quality=80)
    except Exception:  # a wheel built without an encoder
        pytest.skip("pillow-heif cannot encode here")
    reply = await vision_backup.extract([("p.heic", buffer.getvalue(), "image/heic")])
    assert reply.status_code == 200
    sent = json.loads(openrouter["requests"][0].content)
    url = sent["messages"][1]["content"][1]["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(url.split(",", 1)[1])[:3] == b"\xff\xd8\xff"


@pytest.mark.parametrize("code, status", [(402, 503), (401, 503), (429, 503),
                                          (404, 503), (500, 502)])
async def test_upstream_failures_become_the_engines_unavailable(openrouter, code, status):
    openrouter["reply"] = httpx.Response(code, json={"error": {"message": "x"}})
    reply = await vision_backup.extract([("p.jpg", JPEG, "image/jpeg")])
    assert reply.status_code == status
    assert isinstance(body_of(reply)["detail"], str)


async def test_out_of_credits_says_so(openrouter):
    openrouter["reply"] = httpx.Response(402, json={"error": {"message": "x"}})
    reply = await vision_backup.extract([("p.jpg", JPEG, "image/jpeg")])
    assert "credits" in body_of(reply)["detail"]


async def test_a_timeout_is_504(openrouter):
    openrouter["reply"] = httpx.ReadTimeout("slow")
    assert (await vision_backup.extract([("p.jpg", JPEG, "image/jpeg")])).status_code == 504


async def test_a_cut_off_answer_is_ok_false(openrouter):
    openrouter["reply"] = httpx.Response(200, json=completion('{"is_receipt": tr', "length"))
    body = body_of(await vision_backup.extract([("p.jpg", JPEG, "image/jpeg")]))
    assert body["ok"] is False


async def test_a_fenced_answer_is_still_read(openrouter):
    fenced = "```json\n" + json.dumps(receipt()) + "\n```"
    openrouter["reply"] = httpx.Response(200, json=completion(fenced))
    body = body_of(await vision_backup.extract([("p.jpg", JPEG, "image/jpeg")]))
    assert body["ok"] is True and len(body["items"]) == 2


async def test_extract_text_sends_the_pages_as_text(openrouter):
    reply = await vision_backup.extract_text({"pages": ["top half", "bottom half"]})
    assert reply.status_code == 200
    sent = json.loads(openrouter["requests"][0].content)
    text = sent["messages"][1]["content"][0]["text"]
    assert "top half" in text and "bottom half" in text
    assert body_of(reply)["ocrTexts"] == ["top half", "bottom half"]


# --------------------------------------------------------------------------
# upright(): what the phone stores is not what the receipt looks like
# --------------------------------------------------------------------------

def jpeg(width: int, height: int, orientation: int | None = None) -> bytes:
    from PIL import Image

    image = Image.new("RGB", (width, height), "white")
    exif = Image.Exif()
    if orientation is not None:
        exif[0x0112] = orientation
    out = io.BytesIO()
    image.save(out, format="JPEG", exif=exif)
    return out.getvalue()


def size_of(data: bytes) -> tuple[int, int]:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as image:
        return image.size


def test_a_sideways_phone_photo_is_turned_upright():
    """A Pixel stores a portrait receipt as 4032x2268 + "rotate 90°"."""
    data, ctype = vision_backup.upright(jpeg(40, 20, orientation=6), "image/jpeg")
    assert size_of(data) == (20, 40)
    assert ctype == "image/jpeg"


@pytest.mark.parametrize("orientation", [None, 1])
def test_an_upright_photo_is_sent_byte_for_byte(orientation):
    original = jpeg(20, 40, orientation)
    assert vision_backup.upright(original, "image/jpeg") == (original, "image/jpeg")


def test_an_unreadable_photo_is_sent_as_it_came():
    assert vision_backup.upright(JPEG, "image/jpeg") == (JPEG, "image/jpeg")


async def test_the_upright_photo_is_what_reaches_the_model(openrouter):
    await vision_backup.extract([("p.jpg", jpeg(40, 20, orientation=6), "image/jpeg")])
    sent = json.loads(openrouter["requests"][0].content)
    url = next(p["image_url"]["url"] for p in sent["messages"][1]["content"]
               if p["type"] == "image_url")
    assert size_of(base64.b64decode(url.split(",", 1)[1])) == (20, 40)


# --------------------------------------------------------------------------
# mode(): no key, no backup
# --------------------------------------------------------------------------

@pytest.mark.parametrize("key, setting, expected", [
    ("", "always", "off"),
    ("sk-or-x", "fallback", "fallback"),
    ("sk-or-x", "ALWAYS", "always"),
    ("sk-or-x", "off", "off"),
    ("sk-or-x", "nonsense", "off"),
])
def test_mode(monkeypatch, key, setting, expected):
    monkeypatch.setattr(vision_backup, "get_settings", lambda: SimpleNamespace(
        openrouter_api_key=key, backup_engine=setting))
    assert vision_backup.mode() == expected


# --------------------------------------------------------------------------
# Routing: the backup serves only when the GPU engine cannot answer
# --------------------------------------------------------------------------

USER = CurrentUser(uid="backup-test-user", email="b@test.local")
BACKUP_BODY = b'{"ok": true, "engine": {"provider": "openrouter"}}'
LOCAL_BODY = b'{"ok": true, "engine": {"pages": 1}}'


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(engine_endpoint.router, prefix="/api/v1")
    app.dependency_overrides[current_user] = lambda: USER
    ratelimit.reset_all()
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    ratelimit.reset_all()


@pytest.fixture
def engines(monkeypatch):
    state = {"mode": "fallback", "calls": [],
             "local": EngineReply(200, LOCAL_BODY, "application/json"),
             "local_ready": {"ok": True}}

    async def local(files):
        state["calls"].append("local")
        if isinstance(state["local"], Exception):
            raise state["local"]
        return state["local"]

    async def backup(files):
        state["calls"].append("backup")
        return EngineReply(200, BACKUP_BODY, "application/json")

    async def local_ready():
        return state["local_ready"]

    async def backup_ready():
        return {"ok": True, "provider": "openrouter", "backup": True}

    monkeypatch.setattr(engine_proxy, "extract", local)
    monkeypatch.setattr(engine_proxy, "ready", local_ready)
    monkeypatch.setattr(vision_backup, "extract", backup)
    monkeypatch.setattr(vision_backup, "ready", backup_ready)
    monkeypatch.setattr(vision_backup, "mode", lambda: state["mode"])
    return state


def post_photo(client):
    return client.post("/api/v1/engine/extract",
                       files=[("files", ("p.jpg", JPEG, "image/jpeg"))])


def test_a_healthy_gpu_engine_is_used_and_the_backup_is_not(client, engines):
    assert post_photo(client).content == LOCAL_BODY
    assert engines["calls"] == ["local"]


@pytest.mark.parametrize("failure", [
    EngineNotConfigured(),
    httpx.ConnectError("tunnel down"),
    EngineReply(404, b"<html>ERR_NGROK_3200</html>", "text/html"),
    EngineReply(503, b'{"detail": "model loading"}', "application/json"),
    EngineReply(502, b'{"detail": "OCR unreachable"}', "application/json"),
])
def test_an_unavailable_gpu_engine_falls_back(client, engines, failure):
    engines["local"] = failure
    r = post_photo(client)
    assert r.status_code == 200 and r.content == BACKUP_BODY


@pytest.mark.parametrize("verdict", [
    EngineReply(422, b'{"detail": {"reason": "not_a_receipt"}}', "application/json"),
    EngineReply(413, b'{"detail": "too long"}', "application/json"),
    EngineReply(200, b'{"ok": false, "error": "bad json"}', "application/json"),
])
def test_a_gpu_engine_verdict_stands(client, engines, verdict):
    """It read the receipt and answered. Asking the backup would be shopping
    for a second opinion on the user's money."""
    engines["local"] = verdict
    r = post_photo(client)
    assert r.status_code == verdict.status_code
    assert engines["calls"] == ["local"]


def test_always_skips_the_gpu_engine(client, engines):
    engines["mode"] = "always"
    assert post_photo(client).content == BACKUP_BODY
    assert engines["calls"] == ["backup"]


def test_off_keeps_the_old_errors(client, engines):
    engines["mode"] = "off"
    engines["local"] = httpx.ConnectError("tunnel down")
    assert post_photo(client).status_code == 502
    assert engines["calls"] == ["local"]


def test_ready_reports_the_backup_when_the_gpu_box_is_off(client, engines):
    engines["local_ready"] = {"ok": False, "reason": "engine unreachable"}
    body = client.get("/api/v1/engine/ready").json()
    assert body["ok"] is True and body["backup"] is True
    assert body["local"] == "engine unreachable"


def test_ready_prefers_the_gpu_engine(client, engines):
    assert client.get("/api/v1/engine/ready").json() == {"ok": True}


# --------------------------------------------------------------------------
# A user's own Gemini key (X-Gemini-Key)
# --------------------------------------------------------------------------

OWN_BODY = b'{"ok": true, "engine": {"provider": "gemini"}}'


@pytest.fixture
def own(monkeypatch, engines):
    """The engines fixture plus a Gemini route answering `own_reply`."""
    engines["own_reply"] = EngineReply(200, OWN_BODY, "application/json")

    async def extract(files, route=None):
        if route is None:
            engines["calls"].append("backup")
            return EngineReply(200, BACKUP_BODY, "application/json")
        engines["calls"].append("own")
        engines["own_key"] = route.key
        return engines["own_reply"]

    monkeypatch.setattr(vision_backup, "extract", extract)
    return engines


def post_with_key(client, primary: bool):
    headers = {"X-Gemini-Key": "AIza-test"}
    if primary:
        headers["X-Gemini-Primary"] = "1"
    return client.post("/api/v1/engine/extract", headers=headers,
                       files=[("files", ("p.jpg", JPEG, "image/jpeg"))])


def test_a_primary_key_is_tried_first_and_the_engines_are_not(client, own):
    assert post_with_key(client, primary=True).content == OWN_BODY
    assert own["calls"] == ["own"] and own["own_key"] == "AIza-test"


def test_a_primary_key_over_its_limit_falls_to_the_gpu_engine(client, own):
    own["own_reply"] = EngineReply(503, b'{"detail": "over its limit"}',
                                   "application/json")
    assert post_with_key(client, primary=True).content == LOCAL_BODY
    assert own["calls"] == ["own", "local"]


def test_a_secondary_key_waits_for_the_gpu_engine(client, own):
    assert post_with_key(client, primary=False).content == LOCAL_BODY
    assert own["calls"] == ["local"]


def test_a_secondary_key_serves_before_the_projects_backup(client, own):
    own["local"] = httpx.ConnectError("tunnel down")
    assert post_with_key(client, primary=False).content == OWN_BODY
    assert own["calls"] == ["local", "own"]


def test_everything_down_but_the_backup_still_serves(client, own):
    own["local"] = httpx.ConnectError("tunnel down")
    own["own_reply"] = EngineReply(503, b'{"detail": "refused"}', "application/json")
    assert post_with_key(client, primary=False).content == BACKUP_BODY
    assert own["calls"] == ["local", "own", "backup"]


def test_a_keys_verdict_stands(client, own):
    own["own_reply"] = EngineReply(422, b'{"detail": {"reason": "not_a_receipt"}}',
                                   "application/json")
    assert post_with_key(client, primary=True).status_code == 422
    assert own["calls"] == ["own"]


async def test_the_gemini_route_sends_the_users_key_and_low_thinking(openrouter):
    reply = await vision_backup.extract([("p.jpg", JPEG, "image/jpeg")],
                                        vision_backup.gemini(" AIza-user "))
    assert reply.status_code == 200
    request = openrouter["requests"][0]
    assert str(request.url).startswith(vision_backup.GEMINI_BASE)
    assert request.headers["Authorization"] == "Bearer AIza-user"
    sent = json.loads(request.content)
    assert sent["reasoning_effort"] == "low"
    # OpenRouter-only fields would be rejected or ignored by Gemini.
    assert "provider" not in sent and "reasoning" not in sent
    assert body_of(reply)["engine"]["provider"] == "gemini"


async def test_a_gemini_rate_limit_is_unavailable_not_a_verdict(openrouter):
    openrouter["reply"] = httpx.Response(429, json={"error": {"code": 429}})
    reply = await vision_backup.extract([("p.jpg", JPEG, "image/jpeg")],
                                        vision_backup.gemini("AIza-user"))
    assert reply.status_code == 503
    assert "Your Gemini key" in body_of(reply)["detail"]


async def test_a_busy_gemini_model_hands_over_to_the_next_one(openrouter):
    answers = iter([
        httpx.Response(503, json=[{"error": {"code": 503, "status": "UNAVAILABLE"}}]),
        httpx.Response(200, json=completion(receipt())),
    ])
    openrouter["reply"] = None

    def next_answer(request):
        openrouter.setdefault("requests", []).append(request)
        return next(answers)

    route = vision_backup.Route(
        provider="gemini", base_url=vision_backup.GEMINI_BASE, key="k",
        model="busy-model", label="Your Gemini key",
        fallback_models=("spare-model",))

    def fake_client(route=None):
        return httpx.AsyncClient(base_url=route.base_url,
                                 transport=httpx.MockTransport(next_answer))

    vision_backup._client, original = fake_client, vision_backup._client
    try:
        reply = await vision_backup.extract([("p.jpg", JPEG, "image/jpeg")], route)
    finally:
        vision_backup._client = original
    assert reply.status_code == 200
    models = [json.loads(r.content)["model"] for r in openrouter["requests"]]
    assert models == ["busy-model", "spare-model"]
