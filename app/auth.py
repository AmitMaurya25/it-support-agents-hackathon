"""Login and signed tokens (part 2 leftover, required before any real use).
- Passwords: PBKDF2-SHA256 with per-user salt (stdlib only).
- Tokens: base64url(json claims) + '.' + HMAC-SHA256 signature, expiring after TOKEN_TTL_HOURS.
- AUTH_SECRET must be set in production. If unset, a random per-process secret is used (tokens die on restart).
Demo users (DEMO_USERS=true, default for dev) are created by ensure_demo_users(); change DEMO_PASSWORD."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time

from .db import conn, now

PBKDF2_ROUNDS = 200_000
TOKEN_TTL = int(float(os.getenv("TOKEN_TTL_HOURS", "12")) * 3600)
_SECRET = os.getenv("AUTH_SECRET") or secrets.token_hex(32)


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), PBKDF2_ROUNDS).hex()
    return f"{salt}${digest}"


def verify_password(pw: str, stored: str | None) -> bool:
    if not stored or "$" not in stored:
        return False
    salt, digest = stored.split("$", 1)
    cand = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), PBKDF2_ROUNDS).hex()
    return hmac.compare_digest(cand, digest)


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def make_token(user_id: str, role: str, ttl: int = TOKEN_TTL) -> str:
    body = _b64(json.dumps({"sub": user_id, "role": role, "exp": int(time.time()) + ttl}).encode())
    sig = _b64(hmac.new(_SECRET.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(token: str) -> dict | None:
    try:
        body, sig = token.split(".", 1)
    except (ValueError, AttributeError):
        return None
    expect = _b64(hmac.new(_SECRET.encode(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(expect, sig):
        return None
    claims = json.loads(_unb64(body))
    if claims.get("exp", 0) < time.time():
        return None
    return {"user_id": claims["sub"], "role": claims.get("role", "user")}


def get_user(user_id: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT user_id, email, name, department, role FROM users WHERE user_id=?", (user_id,)).fetchone()
    return dict(r) if r else None


def authenticate(email: str, password: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM users WHERE lower(email)=lower(?)", (email.strip(),)).fetchone()
    if r is None or not verify_password(password, r["pw_hash"]):
        return None
    return {"user_id": r["user_id"], "email": r["email"], "name": r["name"],
            "department": r["department"], "role": r["role"]}


def create_user(user_id: str, email: str, name: str, password: str, role: str = "user",
                department: str | None = None) -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO users (user_id, email, name, department, role, pw_hash, created_at) "
                  "VALUES (?,?,?,?,?,?,?)", (user_id, email.lower(), name, department, role,
                                           hash_password(password), now()))


def ensure_demo_users() -> None:
    """Dev only. Creates demo accounts when DEMO_USERS is true (default). Never run in production."""
    if os.getenv("DEMO_USERS", "true").lower() != "true":
        return
    pw = os.getenv("DEMO_PASSWORD", "demo-pass-123")
    create_user("u123", "asha@corp.example", "Asha K.", pw, "user", "Finance")
    create_user("dev1", "dev@corp.example", "Dev Team", pw, "dev", "IT")
