from __future__ import annotations

from typing import Protocol, Sequence

from jobradar.models import Job


class ProviderError(RuntimeError):
    pass


class JobProvider(Protocol):
    name: str

    def fetch(self, query: str, cities: Sequence[str]) -> list[Job]:
        """Return provider results in the shared Job schema."""
