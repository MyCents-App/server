"""Application settings, read once from server/.env.

Field names match the keys already documented in .env.example, so there is a
single place a value is named and db/DATABASE.md §3 stays accurate.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# server/app/core/config.py -> server/
SERVER_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=SERVER_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",  # .env also carries Supabase keys this app doesn't read
    )

    # --- database ---------------------------------------------------------
    # Supabase session pooler DSN. The direct db.<ref>.supabase.co host is
    # IPv6-only and fails on many networks (db/DATABASE.md §3).
    database_url: str = Field(alias="DATABASE_URL")

    # REQUIRED on Supabase: pg_trgm lives in the `extensions` schema, not
    # `public`, so similarity() and the % operator do not resolve on a plain
    # connection and stage-2 fuzzy matching dies with
    #   function similarity(text, unknown) does not exist
    # Set once per connection in db/session.py, never per query.
    db_search_path: str = Field(default="public,extensions", alias="DB_SEARCH_PATH")

    # --- categorization pipeline -----------------------------------------
    # Stage-2 (fuzzy) cutoff on pg_trgm similarity(). NOT transferable from
    # the prototype's rapidfuzz `token_sort_ratio >= 85` — different metric,
    # different scale. Derived from the 233 human-verified gold item names in
    # test/overfit-test/dataset via scripts/tune_fuzzy_threshold.py: every
    # match at or above 0.40 was the correct product, while 0.333 already
    # produced a wrong-category hit ("Coffee" -> "Mocha Coffee 4 Pound",
    # Health & Wellness). Evidence base is small (6 matches) — re-run the
    # script as the corpus grows.
    fuzzy_min_similarity: float = Field(default=0.40, alias="FUZZY_MIN_SIMILARITY")

    db_pool_min: int = Field(default=1, alias="DB_POOL_MIN")
    db_pool_max: int = Field(default=10, alias="DB_POOL_MAX")

    # --- firebase (identity provider) ------------------------------------
    firebase_project_id: str = Field(alias="FIREBASE_PROJECT_ID")
    google_application_credentials: Path = Field(alias="GOOGLE_APPLICATION_CREDENTIALS")

    # Lets local development exercise every endpoint without minting real
    # Firebase tokens. Refuses to combine with a non-local database, and
    # main.py logs a loud banner whenever it is on — see auth.py.
    auth_dev_bypass: bool = Field(default=False, alias="AUTH_DEV_BYPASS")

    # --- extraction engine ------------------------------------------------
    # The GPU box running ocr_service.py + the extraction model. The app
    # reaches it ONLY through /api/v1/engine/* here, so the key below is the
    # only copy that exists outside the box. Empty URL = scanning disabled.
    engine_url: str = Field(default="", alias="ENGINE_URL")
    engine_api_key: str = Field(default="", alias="ENGINE_API_KEY")
    engine_timeout_s: float = Field(default=300.0, alias="ENGINE_TIMEOUT_S")

    # Stage 5 by the fine-tuned Qwen adapter on the GPU box instead of the
    # in-process n-gram classifier. Off by default: it needs a checkpoint
    # that does not exist yet (engine/train/CATEGORIZATION.md). When on, the
    # classifier still answers whatever the model declines, so turning this
    # on can add coverage but never remove it.
    categorize_with_engine: bool = Field(default=False, alias="CATEGORIZE_WITH_ENGINE")
    # A receipt's unresolved items go in one request; beyond this they are
    # chunked. Mirrors the engine's own ENGINE_MAX_CATEGORIZE_ITEMS.
    categorize_batch_size: int = Field(default=100, alias="CATEGORIZE_BATCH_SIZE")

    # --- translation (backfill only) ----------------------------------------
    # Azure AI Translator, used ONLY by scripts/backfill_translations.py to
    # fill products.name_alt once. The request path never calls a translation
    # API: item names are served from the catalog or translated on the phone.
    # Free tier is 2M chars/month; the whole catalog is ~100K.
    azure_translator_key: str = Field(default="", alias="AZURE_TRANSLATOR_KEY")
    azure_translator_region: str = Field(default="", alias="AZURE_TRANSLATOR_REGION")

    # --- app --------------------------------------------------------------
    environment: str = Field(default="development", alias="ENVIRONMENT")
    cors_origins: str = Field(default="*", alias="CORS_ORIGINS")

    @field_validator("google_application_credentials")
    @classmethod
    def _resolve_credentials_path(cls, value: Path) -> Path:
        """.env stores this relative to server/ (./secrets/...). Resolve it
        against SERVER_ROOT so the app works regardless of the working
        directory uvicorn was started from."""
        return value if value.is_absolute() else (SERVER_ROOT / value).resolve()

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def is_production(self) -> bool:
        return self.environment.lower() in {"production", "prod"}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from .env
