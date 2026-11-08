"""IDEN access tokens are accepted next to Firebase, and only the right ones.

Signs tokens with a throwaway RSA key standing in for IDEN's, and stubs the
JWKS fetch and /userinfo, so this runs offline with no Firebase and no DB.
"""

from __future__ import annotations

import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core import auth, iden
from app.core.config import Settings, get_settings

ISS = "https://iden.example"
CLIENT = "mycents-app"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def settings(**over) -> Settings:
    values = dict(
        database_url="postgresql://x", firebase_project_id="p",
        google_application_credentials="/nonexistent", auth_dev_bypass=False,
        environment="development", iden_issuer=ISS, iden_client_id=CLIENT,
    )
    values.update(over)
    return Settings.model_construct(**values)


def token(key=KEY, typ="at+jwt", **over) -> str:
    now = int(time.time())
    claims = {
        "iss": ISS, "sub": "u-123", "aud": [ISS], "client_id": CLIENT,
        "scope": "email offline_access openid profile", "iat": now,
        "exp": now + 600, "auth_time": now, "jti": "j",
    }
    claims.update(over)
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"typ": typ, "kid": "k1"})


class _Key:
    key = KEY.public_key()


class _Jwks:
    def get_signing_key_from_jwt(self, _token):
        return _Key()


USERINFO = {"sub": "u-123", "email": "a@x.org", "email_verified": True, "name": "Ann"}


@pytest.fixture
def make_client(monkeypatch):
    calls: list[str] = []

    async def fake_userinfo(tok, sub, _settings):
        calls.append(sub)
        return dict(USERINFO)

    monkeypatch.setattr(iden, "_jwks_client", lambda _uri: _Jwks())
    monkeypatch.setattr(iden, "_userinfo", fake_userinfo)

    def build(s: Settings) -> TestClient:
        app = FastAPI()

        @app.get("/who")
        async def who(user: auth.CurrentUser = Depends(auth.current_user)):
            return {"uid": user.uid, "email": user.email, "name": user.name}

        app.dependency_overrides[get_settings] = lambda: s
        c = TestClient(app)
        c.calls = calls  # type: ignore[attr-defined]
        return c

    return build


def get(client, tok):
    return client.get("/who", headers={"Authorization": f"Bearer {tok}"})


def test_valid_token_maps_to_prefixed_uid(make_client):
    r = get(make_client(settings()), token())
    assert r.status_code == 200, r.text
    assert r.json() == {"uid": "iden_u-123", "email": "a@x.org", "name": "Ann"}


@pytest.mark.parametrize(
    "tok",
    [
        token(client_id="someone-else"),       # another app's token
        token(typ="JWT"),                      # an ID token, not an access token
        token(auth_time=None),                 # client_credentials, no person
        token(exp=int(time.time()) - 120),     # expired
        token(aud=["https://other-api"]),      # addressed elsewhere
        token(key=OTHER_KEY),                  # not signed by IDEN
    ],
)
def test_rejected(make_client, tok):
    assert get(make_client(settings()), tok).status_code == 401


def test_unverified_email_is_not_used(make_client, monkeypatch):
    async def unverified(tok, sub, _s):
        return {**USERINFO, "email_verified": False}

    monkeypatch.setattr(iden, "_userinfo", unverified)
    r = get(make_client(settings()), token())
    assert r.status_code == 200
    assert r.json()["email"] is None


def test_disabled_falls_through_to_firebase(make_client, monkeypatch):
    """With IDEN unset, an IDEN-looking token goes to Firebase as before."""
    seen = []

    def fake_firebase(tok):
        seen.append(tok)
        raise auth.firebase_auth.InvalidIdTokenError("nope")

    monkeypatch.setattr(auth.firebase_auth, "verify_id_token", fake_firebase)
    tok = token()
    r = get(make_client(settings(iden_issuer="", iden_client_id="")), tok)
    assert r.status_code == 401
    assert seen == [tok]


def test_firebase_tokens_never_reach_iden(make_client, monkeypatch):
    monkeypatch.setattr(
        auth.firebase_auth, "verify_id_token",
        lambda tok: {"uid": "fbUID", "email": "f@x.org"},
    )
    c = make_client(settings())
    fb = jwt.encode({"iss": "https://securetoken.google.com/p", "sub": "fbUID"}, "s")
    r = get(c, fb)
    assert r.status_code == 200
    assert r.json()["uid"] == "fbUID"
    assert c.calls == []
