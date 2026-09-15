"""Translation helpers: what gets sent out, how it is batched, how the
answer is read. No network — httpx.MockTransport plays Azure.

The expensive mistake is the quiet one: a Latin name sent to the API costs
quota and comes back "improved"; a response read out of order attaches the
wrong English to a Thai name and nobody notices until a user does.
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.services.translation import needs_translation
from app.services.translation.azure import (
    MAX_ITEMS,
    AzureTranslator,
    TranslationError,
    chunk,
)
from scripts.backfill_translations import clean, split_pending


# --- needs_translation ---------------------------------------------------

@pytest.mark.parametrize("text", [
    "ชีสโรลไส้กรอก",
    "H UHT นมยูเอชิ ด.16",       # mostly Latin, one Thai token
    "นม UHT 250 มล.",
])
def test_thai_text_needs_translation(text):
    assert needs_translation(text)


@pytest.mark.parametrize("text", [
    "ARO Chicken Egg no.3-4 with Cover 30 pcs",
    "7-ELEVEN",
    "Coca-Cola 325ml x 6",
    "",
    None,
])
def test_latin_or_empty_does_not(text):
    assert not needs_translation(text)


def test_split_pending_keeps_ids_with_rows():
    rows = [("1", "ไข่ไก่"), ("2", "Egg"), ("3", "นม")]
    thai, latin = split_pending(rows)
    assert thai == [("1", "ไข่ไก่"), ("3", "นม")]
    assert latin == [("2", "Egg")]


def test_clean_collapses_whitespace():
    assert clean("  Chicken   Egg \n 30 pcs ") == "Chicken Egg 30 pcs"


# --- chunk ---------------------------------------------------------------

def test_chunk_respects_item_limit_and_order():
    texts = [f"t{i}" for i in range(MAX_ITEMS * 2 + 1)]
    batches = chunk(texts)
    assert [len(b) for b in batches] == [MAX_ITEMS, MAX_ITEMS, 1]
    assert [t for b in batches for t in b] == texts


def test_chunk_respects_char_limit():
    batches = chunk(["a" * 60, "b" * 60, "c" * 60], max_items=10, max_chars=100)
    assert batches == [["a" * 60], ["b" * 60], ["c" * 60]]


def test_chunk_oversized_single_string_still_goes_out():
    assert chunk(["x" * 500], max_chars=100) == [["x" * 500]]


def test_chunk_empty():
    assert chunk([]) == []


# --- AzureTranslator -----------------------------------------------------

def _translator(handler) -> AzureTranslator:
    return AzureTranslator(key="k", region="r", chars_per_minute=0,
                           transport=httpx.MockTransport(handler))


def test_pacing_sleeps_once_the_minute_budget_is_spent(monkeypatch):
    slept = []
    monkeypatch.setattr("app.services.translation.azure.time.sleep", slept.append)
    t = AzureTranslator(key="k", region="r", chars_per_minute=100,
                        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=[
                            {"translations": [{"text": "x"}]}])))
    try:
        t.translate_batch(["a" * 60])   # 60 in the window
        assert slept == []
        t.translate_batch(["b" * 60])   # 120 > 100 -> must wait
        assert len(slept) == 1 and 0 < slept[0] <= 60.5
    finally:
        t.close()


def test_translate_batch_sends_headers_and_reads_in_order():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = request.headers
        seen["params"] = dict(request.url.params)
        body = json.loads(request.content)
        return httpx.Response(200, json=[
            {"translations": [{"text": f"EN:{e['Text']}", "to": "en"}]} for e in body
        ])

    t = _translator(handler)
    try:
        out = t.translate_batch(["ไข่", "นม"])
    finally:
        t.close()

    assert out == ["EN:ไข่", "EN:นม"]
    assert seen["headers"]["Ocp-Apim-Subscription-Key"] == "k"
    assert seen["headers"]["Ocp-Apim-Subscription-Region"] == "r"
    assert seen["params"] == {"api-version": "3.0", "from": "th", "to": "en"}


def test_translate_batch_retries_on_429(monkeypatch):
    calls = {"n": 0}
    monkeypatch.setattr("app.services.translation.azure.time.sleep", lambda s: None)

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json=[{"translations": [{"text": "Egg", "to": "en"}]}])

    t = _translator(handler)
    try:
        assert t.translate_batch(["ไข่"]) == ["Egg"]
    finally:
        t.close()
    assert calls["n"] == 2


def test_translate_batch_length_mismatch_is_an_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"translations": [{"text": "only one"}]}])

    t = _translator(handler)
    try:
        with pytest.raises(TranslationError):
            t.translate_batch(["ไข่", "นม"])
    finally:
        t.close()


def test_translate_batch_4xx_is_not_retried():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401, text="bad key")

    t = _translator(handler)
    try:
        with pytest.raises(TranslationError, match="401"):
            t.translate_batch(["ไข่"])
    finally:
        t.close()
    assert calls["n"] == 1


def test_missing_key_refuses_to_construct():
    with pytest.raises(TranslationError):
        AzureTranslator(key="", region="r")


def test_empty_batch_is_a_noop():
    t = _translator(lambda r: httpx.Response(500))
    try:
        assert t.translate_batch([]) == []
    finally:
        t.close()
