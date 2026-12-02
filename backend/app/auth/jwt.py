"""Supabase JWT verification and FastAPI auth helpers."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any

import jwt
from fastapi import Request, WebSocket
from jwt import PyJWKClient

from app.config import get_settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """Authenticated caller identity extracted from a verified JWT or local mode."""

    user_id: str
    email: str | None = None
    role: str = "authenticated"


class AuthError(Exception):
    """Structured authentication error."""

    def __init__(self, code: str, message: str, status_code: int = 401) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class JWTVerifier:
    """Verifies Supabase-issued JWTs using HS256 secret or JWKS (RS256/ES256)."""

    _HMAC_ALGS = ("HS256",)
    _ASYMMETRIC_ALGS = ("RS256", "ES256")

    def __init__(self, settings: Any) -> None:
        self._jwt_secret: str = (getattr(settings, "supabase_jwt_secret", "") or "").strip()
        explicit_jwks = (getattr(settings, "supabase_jwks_url", "") or "").strip()
        supabase_url = (getattr(settings, "supabase_url", "") or "").strip().rstrip("/")
        if explicit_jwks:
            self._jwks_url = explicit_jwks
        elif supabase_url:
            self._jwks_url = f"{supabase_url}/auth/v1/.well-known/jwks.json"
        else:
            self._jwks_url = ""
        self._audience: str = (getattr(settings, "supabase_jwt_audience", "authenticated") or "").strip()
        self._jwk_client: PyJWKClient | None = (
            PyJWKClient(self._jwks_url) if self._jwks_url else None
        )

    def verify(self, token: str) -> AuthenticatedUser:
        """Verify a raw JWT string and return the AuthenticatedUser."""
        raw = token.strip()
        if not raw:
            raise AuthError("AUTH_REQUIRED", "Authentication token is required.", status_code=401)

        try:
            header = jwt.get_unverified_header(raw)
        except jwt.InvalidTokenError as exc:
            raise AuthError("AUTH_INVALID_TOKEN", "Invalid authentication token.", status_code=401) from exc

        alg = str(header.get("alg") or "")
        options: dict[str, Any] = {
            "require": ["exp", "sub"],
            "verify_exp": True,
            "verify_aud": bool(self._audience),
        }
        decode_kwargs: dict[str, Any] = {"options": options}
        if self._audience:
            decode_kwargs["audience"] = self._audience

        try:
            if alg in self._HMAC_ALGS:
                if not self._jwt_secret:
                    if not self._jwk_client:
                        raise AuthError(
                            "AUTH_MISCONFIGURED",
                            "JWT verification secret is not configured.",
                            status_code=500,
                        )
                    raise AuthError(
                        "AUTH_INVALID_TOKEN",
                        "Invalid authentication token.",
                        status_code=401,
                    )
                payload = jwt.decode(
                    raw,
                    self._jwt_secret,
                    algorithms=list(self._HMAC_ALGS),
                    **decode_kwargs,
                )
            elif alg in self._ASYMMETRIC_ALGS:
                if not self._jwk_client:
                    if not self._jwt_secret:
                        raise AuthError(
                            "AUTH_MISCONFIGURED",
                            "JWT JWKS endpoint is not configured.",
                            status_code=500,
                        )
                    raise AuthError(
                        "AUTH_INVALID_TOKEN",
                        "Invalid authentication token.",
                        status_code=401,
                    )
                signing_key = self._jwk_client.get_signing_key_from_jwt(raw)
                payload = jwt.decode(
                    raw,
                    signing_key.key,
                    algorithms=list(self._ASYMMETRIC_ALGS),
                    **decode_kwargs,
                )
            else:
                raise AuthError(
                    "AUTH_INVALID_TOKEN",
                    "Unsupported authentication token algorithm.",
                    status_code=401,
                )
        except AuthError:
            raise
        except jwt.ExpiredSignatureError as exc:
            raise AuthError(
                "AUTH_TOKEN_EXPIRED",
                "Authentication token has expired.",
                status_code=401,
            ) from exc
        except (jwt.InvalidTokenError, jwt.PyJWKClientError) as exc:
            raise AuthError(
                "AUTH_INVALID_TOKEN",
                "Invalid authentication token.",
                status_code=401,
            ) from exc

        sub = payload.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            raise AuthError(
                "AUTH_INVALID_TOKEN",
                "Authentication token is missing subject.",
                status_code=401,
            )

        email = payload.get("email")
        role = payload.get("role")
        return AuthenticatedUser(
            user_id=sub.strip(),
            email=email.strip() if isinstance(email, str) and email.strip() else None,
            role=role.strip() if isinstance(role, str) and role.strip() else "authenticated",
        )


def _extract_bearer(header_value: str | None) -> str | None:
    if not header_value:
        return None
    parts = header_value.strip().split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
        return parts[1].strip()
    return None


def extract_http_token(request: Request) -> str | None:
    """Extract Bearer token from HTTP Authorization header."""
    return _extract_bearer(request.headers.get("authorization"))


def extract_ws_token(websocket: WebSocket) -> str | None:
    """Extract token from Authorization header, Sec-WebSocket-Protocol, or ?token=."""
    token = _extract_bearer(websocket.headers.get("authorization"))
    if token:
        return token

    proto_header = websocket.headers.get("sec-websocket-protocol")
    if proto_header:
        for item in proto_header.split(","):
            candidate = item.strip()
            if len(candidate) > 7 and candidate[:7].lower() == "bearer.":
                extracted = candidate[7:].strip()
                if extracted:
                    return extracted

    query_token = websocket.query_params.get("token")
    if query_token and query_token.strip():
        logger.warning(
            "Deprecated WebSocket ?token= query parameter used; prefer Authorization header or Sec-WebSocket-Protocol."
        )
        return query_token.strip()
    return None


def _resolve_settings(app: Any) -> Any:
    state = getattr(app, "state", None)
    settings = getattr(state, "settings", None) if state is not None else None
    return settings if settings is not None else get_settings()


def _resolve_verifier(app: Any, settings: Any) -> JWTVerifier:
    state = getattr(app, "state", None)
    verifier = getattr(state, "jwt_verifier", None) if state is not None else None
    if isinstance(verifier, JWTVerifier):
        return verifier
    verifier = JWTVerifier(settings)
    if state is not None:
        state.jwt_verifier = verifier
    return verifier


def get_current_user(request: Request) -> AuthenticatedUser:
    """Return AuthenticatedUser for an HTTP request (or local user when auth is disabled)."""
    settings = _resolve_settings(getattr(request, "app", None))
    if not getattr(settings, "dice_auth_required", False):
        return AuthenticatedUser(user_id="local", email=None, role="local")

    token = extract_http_token(request)
    if not token:
        raise AuthError("AUTH_REQUIRED", "Authentication token is required.", status_code=401)
    verifier = _resolve_verifier(getattr(request, "app", None), settings)
    return verifier.verify(token)


def authenticate_websocket(websocket: WebSocket) -> AuthenticatedUser:
    """Return AuthenticatedUser for a WebSocket connection (or local user when auth is disabled)."""
    settings = _resolve_settings(getattr(websocket, "app", None))
    if not getattr(settings, "dice_auth_required", False):
        return AuthenticatedUser(user_id="local", email=None, role="local")

    token = extract_ws_token(websocket)
    if not token:
        raise AuthError("AUTH_REQUIRED", "Authentication token is required.", status_code=401)
    verifier = _resolve_verifier(getattr(websocket, "app", None), settings)
    return verifier.verify(token)
