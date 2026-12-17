"""Zero-dependency HS256 JWT + Admin credential verifier for the Web Dashboard API."""

import base64
import hashlib
import hmac
import json
import os
import time

TOKEN_TTL_SEC = 7 * 24 * 3600  # 7 days


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64url(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _get_admin_user() -> str:
    return (os.getenv("ADMIN_USER") or "admin").strip()


def _get_admin_pass() -> str:
    return (os.getenv("ADMIN_PASS") or "").strip()


def _get_jwt_secret() -> str:
    explicit = (os.getenv("JWT_SECRET") or "").strip()
    if explicit:
        return explicit
    admin_pass = _get_admin_pass()
    if admin_pass:
        return hashlib.sha256(f"{admin_pass}:yuno-userbot-jwt".encode("utf-8")).hexdigest()
    return ""


def is_auth_configured() -> bool:
    return bool(_get_admin_pass())


def verify_admin_credentials(username: str, password: str) -> bool:
    admin_pass = _get_admin_pass()
    if not admin_pass:
        return False
    if not hmac.compare_digest(str(username or "").strip(), _get_admin_user()):
        return False
    if admin_pass.startswith("sha256:"):
        expected = admin_pass[7:].lower()
        got = hashlib.sha256(str(password or "").encode("utf-8")).hexdigest()
        return hmac.compare_digest(got, expected)
    return hmac.compare_digest(str(password or ""), admin_pass)


def sign_jwt(extra: dict | None = None) -> tuple[str, int]:
    secret = _get_jwt_secret()
    if not secret:
        raise RuntimeError("ADMIN_PASS / JWT_SECRET is not configured")
    now = int(time.time())
    payload = {
        "sub": _get_admin_user(),
        "role": "admin",
        "iat": now,
        "exp": now + TOKEN_TTL_SEC,
    }
    if extra:
        payload.update(extra)
    header_part = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload_part = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_part}.{payload_part}".encode("ascii")
    sig = _b64url(hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest())
    return f"{header_part}.{payload_part}.{sig}", TOKEN_TTL_SEC


def verify_jwt(token: str) -> dict | None:
    secret = _get_jwt_secret()
    if not secret or not token or not token.isascii():
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    header_part, payload_part, sig_part = parts
    signing_input = f"{header_part}.{payload_part}".encode("ascii")
    expected_sig = _b64url(hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest())
    if not hmac.compare_digest(sig_part, expected_sig):
        return None
    try:
        payload = json.loads(_unb64url(payload_part).decode("utf-8"))
        header = json.loads(_unb64url(header_part).decode("utf-8"))
    except Exception:
        return None
    if (
        not isinstance(header, dict) or header.get("alg") != "HS256"
        or not isinstance(payload, dict) or payload.get("service") != "telegram"
        or payload.get("role") != "admin" or payload.get("sub") != _get_admin_user()
        or type(payload.get("exp")) is not int or payload["exp"] <= int(time.time())
    ):
        return None
    return payload

