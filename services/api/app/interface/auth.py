"""Authentication: who is calling? (diagram: "Auth + policies.py: logged in?").

TEMPORARY, DEVELOPMENT-ONLY MECHANISM. Callers send `Authorization: Bearer
<token>`; the server hashes the token (SHA-256) and looks it up in api_tokens.
The user's id and role come only from that server-side record, never from the
request body. There is no login, expiry, refresh or password: production must
replace this with a real identity provider (e.g. OIDC/JWT validation).
"""

from __future__ import annotations

import hashlib
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import tracing
from app.core.db import get_session
from app.domain_model.kg_draft.value_objects import Actor
from app.persistence.models import ApiTokenRow, UserRow

_bearer = HTTPBearer(auto_error=False, description="Development bearer token")


class AuthenticationError(Exception):
    """Missing or invalid credentials (HTTP 401)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def get_current_actor(
    session: Annotated[Session, Depends(get_session)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Actor:
    with tracing.timed("authentication"):
        if credentials is None or not credentials.credentials:
            tracing.record("authentication", "failed", "no bearer token", method="dev bearer token")
            raise AuthenticationError(
                "AUTH_MISSING", "Authentication required: send 'Authorization: Bearer <token>'."
            )
        row = session.execute(
            select(UserRow)
            .join(ApiTokenRow, ApiTokenRow.user_id == UserRow.id)
            .where(
                ApiTokenRow.token_sha256 == hash_token(credentials.credentials),
                ApiTokenRow.revoked_at.is_(None),
            )
        ).scalar_one_or_none()
        if row is None:
            tracing.record(
                "authentication", "failed", "token not recognised", method="dev bearer token"
            )
            raise AuthenticationError("AUTH_INVALID", "The bearer token is invalid or revoked.")
    tracing.record(
        "authentication",
        "ok",
        f"authenticated as {row.id}",
        method="dev bearer token (temporary)",
        user_id=row.id,
        role=row.role,
    )
    return Actor(user_id=row.id, display_name=row.display_name, role=row.role)


CurrentActor = Annotated[Actor, Depends(get_current_actor)]
