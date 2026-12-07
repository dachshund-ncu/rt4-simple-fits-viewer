"""Browser workspaces for the single-process viewer."""

from dataclasses import dataclass
from threading import Lock
from time import monotonic
from uuid import uuid4

from .datasets import Dataset, ViewerError


@dataclass(frozen=True)
class Revision:
    dataset: Dataset
    revision: str


class Workspaces:
    def __init__(self):
        self._lock = Lock()
        self._entries = {}

    def _expire(self, now, ttl):
        if ttl is None:
            return
        for owner, (_, touched) in list(self._entries.items()):
            if now - touched >= ttl:
                del self._entries[owner]

    def current(self, owner, ttl):
        with self._lock:
            now = monotonic()
            self._expire(now, ttl)
            entry = self._entries.get(owner)
            if entry is None:
                return None
            self._entries[owner] = entry[0], now
            return entry[0]

    def replace(self, owner, expected, dataset, *, ttl, capacity):
        with self._lock:
            now = monotonic()
            self._expire(now, ttl)
            entry = self._entries.get(owner)
            actual = entry[0].revision if entry else ""
            if actual != expected:
                raise ViewerError("stale_workspace", "The workspace changed or expired. Reload the page and try again.", 409)
            if dataset is None:
                self._entries.pop(owner, None)
                return None
            if entry is None and capacity is not None and len(self._entries) >= capacity:
                raise ViewerError("workspace_limit", "All workspace slots are in use. Close a dataset or try again later.", 503)
            revision = Revision(dataset, uuid4().hex)
            self._entries[owner] = revision, now
            return revision
