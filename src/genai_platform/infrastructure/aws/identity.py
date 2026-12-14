"""IdentityProvider for Amazon Cognito: verifies the RS256 JWT of a user pool against its JWKS.

Roles are the user's Cognito groups (`cognito:groups`). The JWKS is fetched by an injected callable
(by default an HTTPS GET of the pool's well-known document), so tests give it a fixture and nothing
touches the network. Expiry is checked against the injected clock.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping
from typing import Any

import jwt

from genai_platform.application.ports import AuthenticationError, IdentityUnavailableError
from genai_platform.domain.identity import Principal

TOKEN_USES = ("access", "id")
MIN_REFETCH_SECONDS = 60
FETCH_FAILURE_BACKOFF_SECONDS = 30
_REQUIRED = ["sub", "exp", "iss", "token_use"]


def _download(url: str) -> Mapping[str, Any]:
    if not url.startswith("https://"):
        raise ValueError(f"JWKS must be fetched over https: {url!r}")
    with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310 - https checked above
        data: Mapping[str, Any] = json.load(response)
    return data


class CognitoIdentity:
    def __init__(  # noqa: PLR0913 - one pool: where it is, which app client, how to fetch and tell time
        self,
        *,
        region: str,
        user_pool_id: str,
        client_id: str,
        fetch_jwks: Callable[[], Mapping[str, Any]] | None = None,
        clock: Callable[[], float] = time.time,
        jwks_ttl_seconds: float = 3600,
    ) -> None:
        self.issuer = f"https://cognito-idp.{region}.amazonaws.com/{user_pool_id}"
        self._client_id, self._clock, self._ttl = client_id, clock, jwks_ttl_seconds
        self._fetch = fetch_jwks or (lambda: _download(self.issuer + "/.well-known/jwks.json"))
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = float("-inf")
        self._retry_at = float("-inf")  # after a failed fetch: do not try again before this
        self._lock = threading.Lock()

    def _key(self, kid: str) -> jwt.PyJWK:
        with self._lock:
            now = self._clock()
            known = kid in self._keys
            # keys are refetched when the cache is older than its ttl (so a rotation or a revoked
            # key takes effect even for ids already known) or, at most once a minute, for an id we
            # have never seen (a new key); a failed fetch is remembered for a short while
            due = now - self._fetched_at >= self._ttl or (
                not known and now - self._fetched_at >= MIN_REFETCH_SECONDS
            )
            if due and now >= self._retry_at:
                try:
                    jwks = self._fetch()
                    keys = {k["kid"]: jwt.PyJWK.from_dict(k) for k in jwks.get("keys", [])}
                except (OSError, ValueError, KeyError, TypeError, jwt.PyJWTError) as error:
                    self._retry_at = now + FETCH_FAILURE_BACKOFF_SECONDS
                    if not self._keys:
                        raise IdentityUnavailableError(
                            f"signing keys of the user pool could not be fetched: {error}"
                        ) from error
                    # stale keys keep serving until the next try: better than refusing everyone
                else:
                    self._keys, self._fetched_at, self._retry_at = keys, now, float("-inf")
            if kid not in self._keys:
                if not self._keys:
                    raise IdentityUnavailableError("no signing keys available for the user pool")
                raise AuthenticationError("invalid token: signing key not recognised")
            return self._keys[kid]

    def authenticate(self, token: str) -> Principal:
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not header.get("kid"):
                raise AuthenticationError("invalid token: Cognito tokens are RS256 with a key id")
            claims = jwt.decode(
                token,
                self._key(header["kid"]).key,
                algorithms=["RS256"],
                issuer=self.issuer,
                options={"require": _REQUIRED, "verify_aud": False, "verify_exp": False,
                         "verify_iat": False, "verify_nbf": False},
            )  # fmt: skip
        except jwt.PyJWTError as error:
            raise AuthenticationError(f"invalid token: {error}") from error
        if claims["exp"] <= self._clock():
            raise AuthenticationError("token expired")
        use = claims["token_use"]
        if use not in TOKEN_USES:
            raise AuthenticationError("invalid token: unknown token_use")
        audience = claims.get("client_id") if use == "access" else claims.get("aud")
        if audience != self._client_id:
            raise AuthenticationError("invalid token: wrong audience (app client)")
        groups = claims.get("cognito:groups", [])
        if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
            raise AuthenticationError("invalid token: cognito:groups must be a list of strings")
        return Principal(str(claims["sub"]), frozenset(groups))
