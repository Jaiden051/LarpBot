"""In-memory ring buffer of what the bot recently did."""
import itertools
import time
from collections import deque


class ActivityLog:
    def __init__(self, maxlen: int = 200):
        self._items: deque[dict] = deque(maxlen=maxlen)
        self._ids = itertools.count(1)

    def add(self, kind: str, detail: str, *, ok: bool = True, channel: str = "",
            guild: str = "", guild_id: str = "", source: str = "random") -> dict:
        entry = {
            "id": next(self._ids),
            "ts": time.time(),
            "kind": kind,          # text | image | reaction | voice | rss | system | error
            "detail": detail,
            "ok": ok,
            "channel": channel,
            "guild": guild,
            "guild_id": str(guild_id or ""),
            "source": source,      # random | manual | system
        }
        self._items.append(entry)
        return entry

    def list(self, after: int = 0) -> list[dict]:
        return [e for e in self._items if e["id"] > after]

    def clear(self) -> None:
        self._items.clear()


def where(channel) -> dict:
    """Where something happened in Discord, as keyword arguments for ActivityLog.add."""
    name = getattr(channel, "name", None) or str(getattr(channel, "id", "?"))
    guild = getattr(channel, "guild", None)
    return {"channel": f"#{name}", "guild": getattr(guild, "name", "") or "",
            "guild_id": str(getattr(guild, "id", "") or getattr(channel, "guild_id", "") or "")}
