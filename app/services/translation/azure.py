"""Azure AI Translator v3 client — the minimum needed for the catalog backfill.

    POST {endpoint}/translate?api-version=3.0&from=th&to=en
    Ocp-Apim-Subscription-Key: <key>
    Ocp-Apim-Subscription-Region: <region>
    [{"Text": "..."}, ...]  ->  [{"translations": [{"text": "...", "to": "en"}]}, ...]

Request limits are 1,000 elements and 50,000 characters; the free tier also
throttles per minute. Batches here are far smaller than the hard limits so a
429 costs one small retry, not a whole chunk of the catalog.

Synchronous httpx on purpose: the only caller is a CLI script that wants
back-pressure, not concurrency, against a free-tier quota.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

import httpx

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "https://api.cognitive.microsofttranslator.com"

# Per request. Well under Azure's 1,000 elements / 50,000 chars.
MAX_ITEMS = 100
MAX_CHARS = 10_000

# The free F0 tier also caps throughput at 33,300 characters per MINUTE, and
# it enforces it: 600 catalog rows in a burst got five 429s in a row with
# backoff up to 32s. Pacing below the cap costs the full catalog ~7 minutes
# and never trips it.
F0_CHARS_PER_MINUTE = 30_000


class TranslationError(RuntimeError):
    pass


def chunk(texts: list[str], max_items: int = MAX_ITEMS, max_chars: int = MAX_CHARS) -> list[list[str]]:
    """Split into request-sized batches, preserving order. A single string
    longer than max_chars still goes out alone rather than being dropped."""
    batches: list[list[str]] = []
    current: list[str] = []
    size = 0
    for text in texts:
        if current and (len(current) >= max_items or size + len(text) > max_chars):
            batches.append(current)
            current, size = [], 0
        current.append(text)
        size += len(text)
    if current:
        batches.append(current)
    return batches


@dataclass
class AzureTranslator:
    key: str
    region: str
    endpoint: str = DEFAULT_ENDPOINT
    source: str = "th"
    target: str = "en"
    max_retries: int = 8
    # Characters per minute to stay under; 0 disables pacing (tests).
    chars_per_minute: int = F0_CHARS_PER_MINUTE
    transport: httpx.BaseTransport | None = None  # tests inject a MockTransport

    def __post_init__(self) -> None:
        if not self.key:
            raise TranslationError("AZURE_TRANSLATOR_KEY is not set")
        self._client = httpx.Client(
            base_url=self.endpoint,
            headers={
                "Ocp-Apim-Subscription-Key": self.key,
                "Ocp-Apim-Subscription-Region": self.region,
                "Content-Type": "application/json",
            },
            timeout=60.0,
            transport=self.transport,
        )

    def close(self) -> None:
        self._client.close()

    # (monotonic timestamp, chars) per request in the last minute.
    _window: list[tuple[float, int]] = field(default_factory=list, init=False, repr=False)

    def _pace(self, chars: int) -> None:
        """Sleep until sending `chars` keeps the trailing minute under the cap."""
        if not self.chars_per_minute:
            return
        now = time.monotonic()
        self._window = [(t, c) for t, c in self._window if now - t < 60]
        used = sum(c for _, c in self._window)
        if used + chars > self.chars_per_minute and self._window:
            wait = 60 - (now - self._window[0][0]) + 0.5
            logger.info("pacing: %d chars in the last minute; sleeping %.0fs", used, wait)
            time.sleep(max(wait, 0))
            now = time.monotonic()
            self._window = [(t, c) for t, c in self._window if now - t < 60]
        self._window.append((now, chars))

    def translate_batch(self, texts: list[str]) -> list[str]:
        """Translate one request-sized batch. Returns one string per input,
        in order. Raises TranslationError after the retries are exhausted."""
        if not texts:
            return []
        if len(texts) > MAX_ITEMS:
            raise TranslationError(f"batch of {len(texts)} exceeds {MAX_ITEMS}; use chunk()")

        body = [{"Text": t} for t in texts]
        params = {"api-version": "3.0", "from": self.source, "to": self.target}
        delay = 2.0
        for attempt in range(1, self.max_retries + 1):
            self._pace(sum(len(t) for t in texts))
            response = self._client.post("/translate", params=params, json=body)
            if response.status_code == 200:
                return self._parse(response.json(), len(texts))
            if response.status_code in (429, 500, 502, 503, 504):
                # Honour Retry-After when the service names a wait; the free
                # tier does on 429.
                wait = float(response.headers.get("Retry-After", delay))
                logger.warning(
                    "translator %s on attempt %d/%d; sleeping %.0fs",
                    response.status_code, attempt, self.max_retries, wait,
                )
                time.sleep(wait)
                delay = min(delay * 2, 120.0)
                continue
            raise TranslationError(
                f"translator returned {response.status_code}: {response.text[:300]}"
            )
        raise TranslationError(f"gave up after {self.max_retries} attempts")

    def translate(self, texts: list[str]) -> list[str]:
        """Translate any number of strings, batching as needed."""
        out: list[str] = []
        for batch in chunk(texts):
            out.extend(self.translate_batch(batch))
        return out

    @staticmethod
    def _parse(payload: object, expected: int) -> list[str]:
        if not isinstance(payload, list) or len(payload) != expected:
            raise TranslationError(
                f"expected {expected} results, got "
                f"{len(payload) if isinstance(payload, list) else type(payload).__name__}"
            )
        results: list[str] = []
        for entry in payload:
            try:
                results.append(entry["translations"][0]["text"])
            except (KeyError, IndexError, TypeError) as exc:
                raise TranslationError(f"malformed result entry: {entry!r}") from exc
        return results
