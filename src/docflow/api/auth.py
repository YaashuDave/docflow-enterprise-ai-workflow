"""Authentication and role-based access for the API.

Modes (DOCFLOW_AUTH_MODE):
* `entra`   - production. Validates Microsoft Entra ID access tokens (RS256, signature via the tenant's JWKS,
              audience, issuer, expiry). Roles come from the token's `roles` claim, i.e. App Roles assigned
              to users/groups in Entra - so who may review is managed by IT, not by this service.
* `api_key` - service-to-service / demos. DOCFLOW_API_KEYS="<key>=<principal>:<role>|<role>;...".
* `none`    - local development only. Everyone is `dev` with every role; /readyz reports it loudly.

Roles: `submitter` (send documents, see own workflows), `reviewer` (see all, decide pending items),
`admin` (everything + audit trail). Identity for decisions always comes from the credential, never
from the request body, so a review cannot be attributed to someone else.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field
from typing import Any

from fastapi import HTTPException, Request

from docflow.config import Settings

ROLES = ("submitter", "reviewer", "admin")


@dataclass(frozen=True)
class Principal:
    name: str
    roles: frozenset[str] = field(default_factory=frozenset)

    def has(self, role: str) -> bool:
        return role in self.roles or "admin" in self.roles


DEV = Principal("dev", frozenset(ROLES))


def parse_api_keys(spec: str | None) -> dict[str, Principal]:
    keys: dict[str, Principal] = {}
    for entry in (spec or "").split(";"):
        entry = entry.strip()
        if not entry:
            continue
        key, _, rest = entry.partition("=")
        name, _, roles = rest.partition(":")
        bad = {r for r in roles.split("|") if r} - set(ROLES)
        if not key or not name or bad:
            raise ValueError(f"invalid DOCFLOW_API_KEYS entry for principal {name!r} (unknown roles: {bad})")
        keys[key.strip()] = Principal(name.strip(), frozenset(r for r in roles.split("|") if r))
    return keys


class Authenticator:
    def __init__(self, settings: Settings) -> None:
        self.mode = settings.docflow_auth_mode
        self.keys = parse_api_keys(settings.docflow_api_keys) if self.mode == "api_key" else {}
        self.tenant = settings.entra_tenant_id
        self.audience = settings.entra_audience
        self.jwks: Any = None
        if self.mode == "entra":
            if not (self.tenant and self.audience):
                raise ValueError("DOCFLOW_AUTH_MODE=entra requires ENTRA_TENANT_ID and ENTRA_AUDIENCE")
            import jwt

            self.jwks = jwt.PyJWKClient(f"https://login.microsoftonline.com/{self.tenant}/discovery/v2.0/keys",
                                        cache_keys=True)
        if self.mode == "api_key" and not self.keys:
            raise ValueError("DOCFLOW_AUTH_MODE=api_key requires DOCFLOW_API_KEYS")

    def authenticate(self, request: Request) -> Principal:
        if self.mode == "none":
            return DEV
        if self.mode == "api_key":
            supplied = request.headers.get("x-api-key", "")
            for key, principal in self.keys.items():
                if supplied and hmac.compare_digest(supplied, key):
                    return principal
            raise HTTPException(401, "missing or invalid API key", headers={"WWW-Authenticate": "ApiKey"})
        return self._entra(request)

    def _entra(self, request: Request) -> Principal:
        import jwt

        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            raise HTTPException(401, "bearer token required", headers={"WWW-Authenticate": "Bearer"})
        token = auth[7:]
        try:
            key = self.jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(token, key, algorithms=["RS256"], audience=self.audience,
                                issuer=f"https://login.microsoftonline.com/{self.tenant}/v2.0",
                                options={"require": ["exp", "iss", "aud"]})
        except jwt.PyJWTError as e:
            raise HTTPException(401, f"invalid token: {type(e).__name__}",
                                headers={"WWW-Authenticate": "Bearer"}) from e
        name = claims.get("preferred_username") or claims.get("upn") or claims.get("oid") or claims.get("sub")
        roles = frozenset(r for r in claims.get("roles", []) if r in ROLES)
        return Principal(str(name), roles)


def require(principal: Principal, role: str) -> None:
    if not principal.has(role):
        raise HTTPException(403, f"role '{role}' required")
