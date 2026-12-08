"""In-memory ring buffer of what the bot recently did."""
import itertools
import time
from collections import deque


class ActivityLog:
    def __init__(self, maxlen: int = 200):
        self._items: deque[dict] = deque(maxlen=maxlen)
        self._ids = itertools.count(1)

    def add(self, kind: str, detail: str, *, ok: bool = True, channel: str = "",
            guild: str = "", source: str = "random") -> dict:
        entry = {
            "id": next(self._ids),
            "ts": time.time(),
            "kind": kind,          # text | image | reaction | system | error
            "detail": detail,
            "ok": ok,
            "channel": channel,
            "guild": guild,
            "source": source,      # random | manual | system
        }
        self._items.append(entry)
        return entry

    def list(self, after: int = 0) -> list[dict]:
        return [e for e in self._items if e["id"] > after]

    def clear(self) -> None:
        self._items.clear()
