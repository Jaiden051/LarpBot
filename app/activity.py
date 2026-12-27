"""What each bot did: a lasting activity log, plus counts for the stats. Kept in the bot's activity.db (SQLite)."""
import logging
import sqlite3
import threading
import time
from pathlib import Path

log = logging.getLogger("larpbot.activity")

DB_FILE = "activity.db"
KEEP = 10_000    # log entries kept per bot; the counts are never trimmed
PAGE = 200       # log entries sent to the dashboard at a time
TOP = 10         # rows in each stats ranking
FIELDS = ("id", "ts", "kind", "detail", "ok", "channel", "guild", "guild_id", "source")

# Counts are kept per hour, so "the last 7 days" works whatever time zone the dashboard is opened in.
SCHEMA = """
CREATE TABLE IF NOT EXISTS log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL,
    ok INTEGER NOT NULL, channel TEXT NOT NULL, guild TEXT NOT NULL, guild_id TEXT NOT NULL, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS actions (
    hour INTEGER NOT NULL, guild_id TEXT NOT NULL, channel_id TEXT NOT NULL, kind TEXT NOT NULL,
    guild TEXT NOT NULL, channel TEXT NOT NULL, count INTEGER NOT NULL,
    PRIMARY KEY (hour, guild_id, channel_id, kind)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS uses (
    hour INTEGER NOT NULL, guild_id TEXT NOT NULL, type TEXT NOT NULL, key TEXT NOT NULL,
    label TEXT NOT NULL, count INTEGER NOT NULL,
    PRIMARY KEY (hour, guild_id, type, key)) WITHOUT ROWID;
"""


class ActivityLog:
    """Never raises on a storage problem: a full disk must not stop the bot from replying."""

    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / DB_FILE
        self._lock = threading.RLock()
        self._db = self._open()

    # -- storage -----------------------------------------------------------
    def _connect(self, target) -> sqlite3.Connection:
        db = sqlite3.connect(target, check_same_thread=False, timeout=2)
        try:
            with db:
                db.executescript(SCHEMA)
        except sqlite3.Error:
            db.close()
            raise
        return db

    def _open(self) -> sqlite3.Connection:
        try:
            return self._connect(self.path)
        except sqlite3.OperationalError as exc:  # locked, read-only or full: the file itself may be fine
            log.error("%s can't be used (%s); this run's activity won't be saved", self.path, exc)
        except sqlite3.DatabaseError as exc:     # damaged file: keep a backup, start fresh
            backup = self.path.with_name(f"activity.corrupt-{int(time.time())}.db")
            log.error("%s is unreadable (%s); moved to %s", self.path, exc, backup.name)
            try:
                self.path.replace(backup)
                return self._connect(self.path)
            except (OSError, sqlite3.Error) as again:
                log.error("couldn't start a new %s (%s); this run's activity won't be saved", self.path, again)
        return self._connect(":memory:")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- writing -----------------------------------------------------------
    def add(self, kind: str, detail: str, *, ok: bool = True, channel: str = "", channel_id: str = "",
            guild: str = "", guild_id: str = "", source: str = "random",
            uses: list[tuple[str, str, str]] | None = None) -> None:
        """Log something the bot did.

        kind: text | image | ai | reaction | answer | watch | mirror | voice | rss | system | error
        source: random | manual | mention | qa | watch | mirror | voice | rss | ai | system
        uses: pass a list to count this in the stats, with a (type, key, label) for every saved reply, image,
        reaction or sound it used. An empty list counts the action alone. Failures are never counted.
        """
        now = time.time()
        guild_id = str(guild_id or "")
        try:
            with self._lock, self._db as db:
                new = db.execute("INSERT INTO log (ts, kind, detail, ok, channel, guild, guild_id, source) "
                                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                 (now, kind, detail, int(ok), channel, guild, guild_id, source)).lastrowid
                db.execute("DELETE FROM log WHERE id <= ?", (new - KEEP,))
                if not ok or uses is None:
                    return
                hour = int(now // 3600)
                db.execute("INSERT INTO actions (hour, guild_id, channel_id, kind, guild, channel, count) "
                           "VALUES (?, ?, ?, ?, ?, ?, 1) ON CONFLICT DO UPDATE SET count = count + 1, "
                           "guild = excluded.guild, channel = excluded.channel",
                           (hour, guild_id, str(channel_id or ""), kind, guild, channel))
                db.executemany("INSERT INTO uses (hour, guild_id, type, key, label, count) VALUES (?, ?, ?, ?, ?, 1) "
                               "ON CONFLICT DO UPDATE SET count = count + 1, label = excluded.label",
                               [(hour, guild_id, *use) for use in uses])
        except sqlite3.Error as exc:
            log.warning("couldn't save activity (%s): %s", exc, detail)

    def clear(self) -> None:
        """Empty the log. The stats stay."""
        with self._lock, self._db as db:
            db.execute("DELETE FROM log")

    def reset_stats(self) -> None:
        with self._lock, self._db as db:
            db.execute("DELETE FROM actions")
            db.execute("DELETE FROM uses")

    # -- reading -----------------------------------------------------------
    def _rows(self, sql: str, args: list) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def list(self, after: int = 0, before: int | None = None, guild_id: str | None = None) -> list[dict]:
        """Up to PAGE entries, oldest first: the newest ones after `after`, or the ones just before `before`.
        With guild_id, that server's entries plus the ones that belong to no server."""
        where_sql, args = "id > ?", [after]
        if before is not None:
            where_sql += " AND id < ?"
            args.append(before)
        if guild_id:
            where_sql += " AND guild_id IN (?, '')"
            args.append(guild_id)
        rows = self._rows(f"SELECT {', '.join(FIELDS)} FROM log WHERE {where_sql} ORDER BY id DESC LIMIT {PAGE}", args)
        return [{**dict(zip(FIELDS, row)), "ok": bool(row[4])} for row in reversed(rows)]

    def stats(self, days: int = 0, guild_id: str | None = None) -> dict:
        """Totals and rankings for the last `days` days (0 = everything), for one server or all of them."""
        cond, args = "hour >= ?", [int(time.time() // 3600) - days * 24 if days else 0]
        if guild_id:
            cond += " AND guild_id = ?"
            args.append(guild_id)
        kinds = self._rows(f"SELECT kind, SUM(count) AS n FROM actions WHERE {cond} GROUP BY kind ORDER BY n DESC, kind",
                           args)
        # SQLite fills plain columns from the row that holds MAX(hour), so names are the most recent ones.
        channels = self._rows("SELECT channel_id, channel, guild, SUM(count) AS n, MAX(hour) FROM actions "
                              f"WHERE {cond} AND channel_id != '' GROUP BY channel_id "
                              f"ORDER BY n DESC, MAX(hour) DESC LIMIT {TOP}", args)

        def top(kind: str) -> list[dict]:
            rows = self._rows(f"SELECT key, label, SUM(count) AS n, MAX(hour) FROM uses WHERE {cond} AND type = ? "
                              f"GROUP BY key ORDER BY n DESC, MAX(hour) DESC LIMIT {TOP}", [*args, kind])
            return [{"key": key, "label": label, "count": n} for key, label, n, _ in rows]

        return {
            "total": sum(n for _, n in kinds),
            "kinds": dict(kinds),
            "channels": [{"id": cid, "channel": name, "guild": guild, "count": n}
                         for cid, name, guild, n, _ in channels],
            "replies": top("reply"), "images": top("image"), "reactions": top("reaction"), "sounds": top("sound"),
        }


def where(channel) -> dict:
    """Where something happened in Discord, as keyword arguments for ActivityLog.add."""
    cid = getattr(channel, "id", None)
    name = getattr(channel, "name", None) or str(cid or "?")
    guild = getattr(channel, "guild", None)
    return {"channel": f"#{name}", "channel_id": str(cid or ""), "guild": getattr(guild, "name", "") or "",
            "guild_id": str(getattr(guild, "id", "") or getattr(channel, "guild_id", "") or "")}
