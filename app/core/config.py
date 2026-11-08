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

    # --- IDEN (optional second identity provider, "Continue with IDEN") ----
    # Both empty = IDEN disabled and auth is exactly the Firebase-only path.
    # IDEN_CLIENT_ID is the app's public client id from the IDEN dashboard;
    # only access tokens issued to it are accepted. See app/core/iden.py.
    iden_issuer: str = Field(default="", alias="IDEN_ISSUER")
    iden_client_id: str = Field(default="", alias="IDEN_CLIENT_ID")

    # --- extraction engine ------------------------------------------------
    # The GPU box running ocr_service.py + the extraction model. The app
    # reaches it ONLY through /api/v1/engine/* here, so the key below is the
    # only copy that exists outside the box. Empty URL = scanning disabled.
    engine_url: str = Field(default="", alias="ENGINE_URL")
    engine_api_key: str = Field(default="", alias="ENGINE_API_KEY")
    engine_timeout_s: float = Field(default=300.0, alias="ENGINE_TIMEOUT_S")

    # Stage 5 by the category the joint extraction model wrote into the
    # draft, ahead of the in-process n-gram classifier. Costs no extra call:
    # the label arrives with the item name (engine/RECEIPT_API.md). The
    # classifier still answers whatever the model declined, so turning this
    # on can add coverage but never remove it. Needs an engine serving the
    # joint checkpoint; off until one is deployed.
    categorize_with_engine: bool = Field(default=False, alias="CATEGORIZE_WITH_ENGINE")

    # --- backup engine (a hosted vision model, via OpenRouter) ------------
    # Reads the photo itself — no Surya, no GPU box — and answers in the
    # engine's contract, so the app cannot tell which one served it. A
    # BACKUP for when the GPU box is off, not the production path: it sends
    # the photo to a third party, which the self-hosted engine exists to
    # avoid. See services/vision_backup.py.
    #   fallback  used only when the GPU engine is unconfigured or unreachable
    #   always    every scan, GPU box or not — for comparing the two
    #   off       never
    # Inert without OPENROUTER_API_KEY whatever this says.
    openrouter_api_key: str = Field(default="", alias="OPENROUTER_API_KEY")
    backup_engine: str = Field(default="fallback", alias="BACKUP_ENGINE")
    backup_engine_model: str = Field(
        default="deepseek/deepseek-v4.1-flash", alias="BACKUP_ENGINE_MODEL"
    )
    backup_engine_timeout_s: float = Field(default=120.0, alias="BACKUP_ENGINE_TIMEOUT_S")
    # Demo only: hold each OpenRouter answer this many seconds before
    # returning it, to see how the app feels with a slower scanner. 0 = off.
    backup_engine_delay_s: float = Field(default=0.0, ge=0, le=30,
                                         alias="BACKUP_ENGINE_DELAY_S")

    # --- a user's own Gemini key -----------------------------------------
    # The app can send a key the USER pasted in (X-Gemini-Key); scans then go
    # to Gemini on their quota, before or after the engines (X-Gemini-Primary).
    # The server holds no Gemini key of its own — this only names the models,
    # comma-separated, tried in order when one is busy or over its quota.
    # 2.5 Flash first: 3.8 Flash answered 503 "high demand" on every one of
    # its first real scans (23 Oct), and each refusal cost seconds.
    gemini_model: str = Field(
        default="gemini-2.5-flash,gemini-3.8-flash", alias="GEMINI_MODEL"
    )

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
