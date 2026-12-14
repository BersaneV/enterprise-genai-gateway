"""Who is calling: the verified subject and the roles that decide what they may read and use."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    subject: str
    roles: frozenset[str] = frozenset()
