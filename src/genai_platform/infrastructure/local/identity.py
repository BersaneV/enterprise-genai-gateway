"""IdentityProvider for local use: HS256 JWTs signed with a shared secret. Expiry is checked against
the injected clock, never PyJWT's own, so tests move time and production uses the real one."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence

import jwt

from genai_platform.application.ports import AuthenticationError
from genai_platform.domain.identity import Principal

MIN_SECRET_BYTES = 32  # RFC 7518 section 3.2: an HS256 key at least as long as the hash
ISSUER = "genai-gateway-local"
_REQUIRED = ["sub", "exp", "aud", "iss"]


class LocalJwtIdentity:
    def __init__(
        self,
        secret: bytes,
        *,
        audience: str,
        issuer: str = ISSUER,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if len(secret) < MIN_SECRET_BYTES:
            raise ValueError(f"the signing secret needs at least {MIN_SECRET_BYTES} bytes")
        self._secret, self._audience, self._issuer, self._clock = secret, audience, issuer, clock

    def issue(self, subject: str, roles: Sequence[str], *, ttl_seconds: int) -> str:
        now = self._clock()
        claims = {
            "sub": subject,
            "roles": list(roles),
            "aud": self._audience,
            "iss": self._issuer,
            "iat": int(now),
            "exp": int(now) + ttl_seconds,
        }
        return jwt.encode(claims, self._secret, algorithm="HS256")

    def authenticate(self, token: str) -> Principal:
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=[
                    "HS256"
                ],  # never the token's own choice: `none` and RS/HS confusion die here
                audience=self._audience,
                issuer=self._issuer,
                options={
                    "require": _REQUIRED,
                    "verify_exp": False,  # checked below against the injected clock
                    "verify_iat": False,
                    "verify_nbf": False,
                },
            )
        except jwt.PyJWTError as error:
            raise AuthenticationError(f"invalid token: {error}") from error
        if claims["exp"] <= self._clock():
            raise AuthenticationError("token expired")
        roles = claims.get("roles", [])
        if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles):
            raise AuthenticationError("invalid token: roles must be a list of strings")
        return Principal(str(claims["sub"]), frozenset(roles))
