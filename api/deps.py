"""Shared FastAPI dependencies: who is calling (from the bearer token) and what role they have."""
from fastapi import Depends, Header, HTTPException

from app import auth


def current_user(authorization: str | None = Header(default=None)) -> dict:
    """Resolves the bearer token to a user. 401 if missing, invalid or expired."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Please sign in.")
    claims = auth.read_token(authorization[len("Bearer "):].strip())
    if claims is None:
        raise HTTPException(401, "Your session has expired. Please sign in again.")
    user = auth.get_user(claims["user_id"])
    if user is None:
        raise HTTPException(401, "Please sign in.")
    return user


def require_role(role: str):
    """Dependency factory: 403 unless the signed-in user has `role`."""
    def _check(user: dict = Depends(current_user)) -> dict:
        if user.get("role") != role:
            raise HTTPException(403, "This page is for the IT team only.")
        return user
    return _check


require_dev = require_role("dev")
