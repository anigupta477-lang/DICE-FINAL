"""Tests for Supabase JWT verification and FastAPI auth helpers."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.auth import (
    AuthError,
    AuthenticatedUser,
    JWTVerifier,
    authenticate_websocket,
    extract_http_token,
    extract_ws_token,
    get_current_user,
)


def _make_settings(**overrides: object) -> SimpleNamespace:
    defaults = {
        "dice_auth_required": True,
        "supabase_url": "https://proj.supabase.co",
        "supabase_jwt_secret": "super-secret-hs256-key-at-least-32-bytes",
        "supabase_jwks_url": "",
        "supabase_jwt_audience": "authenticated",
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_hs256_token(
    secret: str = "super-secret-hs256-key-at-least-32-bytes",
    *,
    sub: str | None = "user-123",
    aud: str | None = "authenticated",
    exp_offset: int = 3600,
    email: str | None = "alice@example.com",
    role: str = "authenticated",
) -> str:
    payload: dict[str, object] = {"exp": int(time.time()) + exp_offset, "role": role}
    if sub is not None:
        payload["sub"] = sub
    if aud is not None:
        payload["aud"] = aud
    if email is not None:
        payload["email"] = email
    return jwt.encode(payload, secret, algorithm="HS256")


def _make_request(
    *,
    headers: dict[str, str] | None = None,
    settings: SimpleNamespace | None = None,
) -> SimpleNamespace:
    state = SimpleNamespace(settings=settings or _make_settings())
    return SimpleNamespace(
        headers=headers or {},
        app=SimpleNamespace(state=state),
    )


def _make_websocket(
    *,
    headers: dict[str, str] | None = None,
    query_params: dict[str, str] | None = None,
    settings: SimpleNamespace | None = None,
) -> SimpleNamespace:
    state = SimpleNamespace(settings=settings or _make_settings())
    return SimpleNamespace(
        headers=headers or {},
        query_params=query_params or {},
        app=SimpleNamespace(state=state),
    )


def test_hs256_valid_token_extracts_user() -> None:
    verifier = JWTVerifier(_make_settings())
    token = _make_hs256_token(sub="user-abc", email="bob@example.com", role="authenticated")
    user = verifier.verify(token)
    assert user == AuthenticatedUser(
        user_id="user-abc",
        email="bob@example.com",
        role="authenticated",
    )


def test_hs256_expired_token_raises_auth_error() -> None:
    verifier = JWTVerifier(_make_settings())
    token = _make_hs256_token(exp_offset=-60)
    with pytest.raises(AuthError) as exc_info:
        verifier.verify(token)
    assert exc_info.value.code == "AUTH_TOKEN_EXPIRED"
    assert exc_info.value.status_code == 401


def test_hs256_bad_signature_and_bad_audience_rejected() -> None:
    verifier = JWTVerifier(_make_settings())

    wrong_sig = _make_hs256_token(secret="different-secret-key-at-least-32-bytes")
    with pytest.raises(AuthError) as exc_sig:
        verifier.verify(wrong_sig)
    assert exc_sig.value.code == "AUTH_INVALID_TOKEN"

    wrong_aud = _make_hs256_token(aud="anon")
    with pytest.raises(AuthError) as exc_aud:
        verifier.verify(wrong_aud)
    assert exc_aud.value.code == "AUTH_INVALID_TOKEN"


def test_missing_sub_rejected() -> None:
    verifier = JWTVerifier(_make_settings())
    token = _make_hs256_token(sub=None)
    with pytest.raises(AuthError) as exc_info:
        verifier.verify(token)
    assert exc_info.value.code == "AUTH_INVALID_TOKEN"


def test_rs256_jwks_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    token = jwt.encode(
        {
            "sub": "rsa-user-1",
            "aud": "authenticated",
            "exp": int(time.time()) + 300,
            "email": "rsa@example.com",
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "test-kid"},
    )

    captured_urls: list[str] = []

    class FakeJWKClient:
        def __init__(self, url: str) -> None:
            captured_urls.append(url)

        def get_signing_key_from_jwt(self, raw_token: str) -> MagicMock:
            assert raw_token == token
            return MagicMock(key=public_key)

    monkeypatch.setattr("app.auth.jwt.PyJWKClient", FakeJWKClient)

    verifier = JWTVerifier(
        _make_settings(
            supabase_url="https://demo.supabase.co/",
            supabase_jwt_secret="",
            supabase_jwks_url="",
        )
    )
    assert captured_urls == ["https://demo.supabase.co/auth/v1/.well-known/jwks.json"]
    user = verifier.verify(token)
    assert user.user_id == "rsa-user-1"
    assert user.email == "rsa@example.com"


def test_extract_http_and_ws_tokens() -> None:
    req = _make_request(headers={"authorization": "Bearer http-tok-1"})
    assert extract_http_token(req) == "http-tok-1"
    assert extract_http_token(_make_request(headers={"authorization": "Basic abc"})) is None

    ws_auth = _make_websocket(
        headers={"authorization": "Bearer ws-hdr", "sec-websocket-protocol": "bearer.ws-proto"},
        query_params={"token": "ws-query"},
    )
    assert extract_ws_token(ws_auth) == "ws-hdr"

    ws_proto = _make_websocket(
        headers={"sec-websocket-protocol": "json, bearer.ws-proto"},
        query_params={"token": "ws-query"},
    )
    assert extract_ws_token(ws_proto) == "ws-proto"

    ws_query = _make_websocket(query_params={"token": "ws-query"})
    assert extract_ws_token(ws_query) == "ws-query"


def test_get_current_user_and_authenticate_websocket() -> None:
    local_settings = _make_settings(dice_auth_required=False)
    assert get_current_user(_make_request(settings=local_settings)) == AuthenticatedUser(
        user_id="local",
        email=None,
        role="local",
    )
    assert authenticate_websocket(_make_websocket(settings=local_settings)) == AuthenticatedUser(
        user_id="local",
        email=None,
        role="local",
    )

    auth_settings = _make_settings(dice_auth_required=True)
    with pytest.raises(AuthError) as missing_http:
        get_current_user(_make_request(settings=auth_settings))
    assert missing_http.value.code == "AUTH_REQUIRED"

    with pytest.raises(AuthError) as missing_ws:
        authenticate_websocket(_make_websocket(settings=auth_settings))
    assert missing_ws.value.code == "AUTH_REQUIRED"

    token = _make_hs256_token(sub="u-42")
    http_user = get_current_user(
        _make_request(headers={"authorization": f"Bearer {token}"}, settings=auth_settings)
    )
    ws_user = authenticate_websocket(
        _make_websocket(query_params={"token": token}, settings=auth_settings)
    )
    assert http_user.user_id == "u-42"
    assert ws_user.user_id == "u-42"
