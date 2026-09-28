"""Azure on the request path, for names the catalog does not know.

The rule every test here defends: a translation is display-only, so nothing
it does may fail a receipt. No key, no network, a timeout, a 429, a malformed
answer — all of them return what was already known and let the caller fall
back to the phone's version.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.core.config import get_settings
from app.services.translation import live
from app.services.translation.azure import AzureTranslator, TranslationError


@pytest.fixture(autouse=True)
def clean():
    live.reset()
    yield
    live.reset()


@pytest.fixture
def azure(monkeypatch):
    """A stubbed translator; `answers` maps input -> output."""
    state = {"answers": {}, "raise": None, "calls": []}

    def handler(request: httpx.Request) -> httpx.Response:
        import json
        texts = [e["Text"] for e in json.loads(request.content)]
        state["calls"].append(texts)
        return httpx.Response(200, json=[
            {"translations": [{"text": state["answers"].get(t, f"EN:{t}")}]}
            for t in texts
        ])

    def fake_get():
        if state["raise"]:
            return None
        return AzureTranslator(key="k", region="r", chars_per_minute=0,
                               transport=httpx.MockTransport(handler))

    monkeypatch.setattr(live, "_get_translator", fake_get)
    return state


async def test_translates_thai_names(azure):
    azure["answers"] = {"ชีสโรลไส้กรอก": "Cheese roll sausage"}
    out = await live.translate_names(["ชีสโรลไส้กรอก"])
    assert out == {"ชีสโรลไส้กรอก": "Cheese roll sausage"}


async def test_english_names_never_leave_the_process(azure):
    """Quota spent to have a translator 'improve' an English product name."""
    assert await live.translate_names(["ARO Chicken Egg 30 pcs"]) == {}
    assert azure["calls"] == []


async def test_a_name_is_paid_for_once(azure):
    await live.translate_names(["ไข่ไก่"])
    await live.translate_names(["ไข่ไก่"])
    assert len(azure["calls"]) == 1


async def test_duplicates_within_one_receipt_are_sent_once(azure):
    await live.translate_names(["ไข่ไก่", "ไข่ไก่", "นม"])
    assert sorted(azure["calls"][0]) == ["นม", "ไข่ไก่"]


async def test_no_key_is_silent(monkeypatch):
    monkeypatch.setattr(get_settings(), "azure_translator_key", "")
    assert await live.translate_names(["ไข่ไก่"]) == {}


async def test_a_failure_returns_nothing_rather_than_raising(monkeypatch):
    def boom():
        t = AzureTranslator(key="k", region="r", chars_per_minute=0,
                            transport=httpx.MockTransport(
                                lambda r: httpx.Response(401, text="bad key")))
        return t

    monkeypatch.setattr(live, "_get_translator", boom)
    assert await live.translate_names(["ไข่ไก่"]) == {}


async def test_a_timeout_returns_nothing(monkeypatch):
    async def slow(*a, **k):
        await asyncio.sleep(5)

    monkeypatch.setattr(live.asyncio, "to_thread", slow)
    monkeypatch.setattr(live, "_TIMEOUT_S", 0.05)
    monkeypatch.setattr(live, "_get_translator",
                        lambda: AzureTranslator(key="k", region="r", chars_per_minute=0))
    assert await live.translate_names(["ไข่ไก่"]) == {}


async def test_an_unchanged_answer_is_not_stored(azure):
    """It means the translator could not do anything with it; keeping that
    would block a better answer later."""
    azure["answers"] = {"ไข่ไก่": "ไข่ไก่"}
    assert await live.translate_names(["ไข่ไก่"]) == {}


async def test_trailing_separators_are_trimmed(azure):
    azure["answers"] = {"หอมใหญ่": "500 g peeled onion;"}
    out = await live.translate_names(["หอมใหญ่"])
    assert out["หอมใหญ่"] == "500 g peeled onion"


async def test_a_trailing_period_is_kept(azure):
    """'500 ml.' is how the unit is written, not a stray separator."""
    azure["answers"] = {"นม": "Milk 500 ml."}
    out = await live.translate_names(["นม"])
    assert out["นม"] == "Milk 500 ml."


async def test_empty_input(azure):
    assert await live.translate_names([]) == {}
    assert azure["calls"] == []
