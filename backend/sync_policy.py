"""Google ingestion is held until a separately reviewed spending decision.

This is deliberately not an environment toggle. Token refresh, existing-index
reads and the other providers remain available. No credential is kept here.
"""
from dataclasses import dataclass


class IndexingHeld(RuntimeError):
    def __init__(self):
        super().__init__('Google indexing is held; existing documents are preserved.')


def is_indexing_held(provider: str) -> bool:
    return provider in ('google', 'gdrive')


def require_indexing_allowed(provider: str) -> None:
    if is_indexing_held(provider):
        raise IndexingHeld()


@dataclass(frozen=True)
class SyncHeld:
    # A refreshed token does not prove account identity or a successful sync.
    authentication: str
