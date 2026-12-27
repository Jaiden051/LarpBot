"""RSS / Atom relay: posts new feed entries into Discord channels. Parsing is done by feedparser."""
import asyncio
import html
import json
import logging
import os
import re
import time

import aiohttp
import discord
import feedparser

from .activity import where

log = logging.getLogger("larpbot.feeds")
TICK = 60            # seconds between looks at which feeds are due
MAX_PER_CHECK = 5    # new entries posted per feed per check; older extras are skipped, not queued
SEEN_LIMIT = 500     # entry IDs remembered per feed
USER_AGENT = "LarpBot RSS relay (+https://github.com/Jaiden051/LarpBot)"
DEFAULT_TEMPLATE = "**{title}**\n{link}"
STATE_FILE = "feeds_state.json"


def entry_id(e) -> str:
    return e.get("id") or e.get("link") or f"{e.get('title', '')}|{e.get('published', '')}"


def plain(text: str, limit: int) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def render(template: str, entry, feed_title: str) -> str:
    values = {
        "{title}": plain(entry.get("title", ""), 250) or "(untitled)",
        "{link}": entry.get("link", ""),
        "{author}": plain(entry.get("author", ""), 100),
        "{summary}": plain(entry.get("summary", ""), 500),
        "{feed}": plain(feed_title, 100),
    }
    out = template or DEFAULT_TEMPLATE
    for k, v in values.items():
        out = out.replace(k, v)
    return out.strip()[:2000] or values["{link}"]


class FeedState:
    """What each feed has already posted, kept apart from settings.json so polling never rewrites it."""

    def __init__(self, path):
        self.path = path
        try:
            self.data: dict = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def get(self, feed_id: str) -> dict:
        return self.data.setdefault(feed_id, {})

    def drop(self, feed_id: str) -> None:
        if self.data.pop(feed_id, None) is not None:
            self.save()

    def status(self) -> dict:
        return {fid: {"title": st.get("title", ""), "checked": st.get("checked", 0), "error": st.get("error", "")}
                for fid, st in self.data.items()}

    def save(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)


class FeedRelay:
    def __init__(self, client: discord.Client):
        self.client = client
        self.state = FeedState(client.store.data_dir / STATE_FILE)
        self._task: asyncio.Task | None = None
        self._session: aiohttp.ClientSession | None = None
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def store(self):
        return self.client.store

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="feed-relay")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _run(self) -> None:
        await self.client.wait_until_ready()
        while not self.client.is_closed():
            s = self.store.snapshot()
            every = max(5, int(s["rss_interval"])) * 60
            for feed in s["feeds"]:
                st = self.state.get(feed["id"])
                if feed.get("enabled", True) and time.time() - st.get("checked", 0) >= every:
                    try:
                        await self.check(feed)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        log.exception("feed check failed for %s", feed["url"])
            await asyncio.sleep(TICK)

    async def fetch(self, url: str, st: dict):
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30),
                                                  headers={"User-Agent": USER_AGENT})
        headers = {}
        if st.get("etag"):
            headers["If-None-Match"] = st["etag"]
        if st.get("modified"):
            headers["If-Modified-Since"] = st["modified"]
        async with self._session.get(url, headers=headers) as resp:
            if resp.status == 304:
                return None
            if resp.status >= 400:
                raise ValueError(f"the feed answered HTTP {resp.status}")
            body = await resp.content.read(5 * 1024 * 1024)
            st["etag"] = resp.headers.get("ETag", "")
            st["modified"] = resp.headers.get("Last-Modified", "")
        parsed = await asyncio.to_thread(feedparser.parse, body)
        if not parsed.entries and not parsed.get("version"):
            why = parsed.get("bozo_exception")
            raise ValueError("that page isn't an RSS or Atom feed" + (f" ({why})" if why else ""))
        return parsed

    async def check(self, feed: dict) -> dict:
        """Fetch one feed and post what's new. The first check only remembers what's already there."""
        lock = self._locks.setdefault(feed["id"], asyncio.Lock())
        async with lock:
            return await self._check(feed)

    async def _check(self, feed: dict) -> dict:
        st = self.state.get(feed["id"])
        st["checked"] = time.time()
        try:
            parsed = await self.fetch(feed["url"], st)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            st["error"] = str(exc) or type(exc).__name__
            self.state.save()
            return {"new": 0, "error": st["error"], "title": st.get("title", "")}
        st["error"] = ""
        if parsed is None:  # 304 Not Modified
            self.state.save()
            return {"new": 0, "error": "", "title": st.get("title", "")}

        title = parsed.feed.get("title", "") or feed["url"]
        st["title"] = title
        entries = [e for e in parsed.entries if entry_id(e)]
        first = "seen" not in st
        seen = set(st.get("seen", []))
        new = [e for e in entries if entry_id(e) not in seen]
        st["seen"] = ([entry_id(e) for e in entries] + [i for i in st.get("seen", [])
                                                        if i not in {entry_id(e) for e in entries}])[:SEEN_LIMIT]
        posted = 0
        if not first and new:
            s = self.store.effective(feed.get("guild_id") or None)
            if s["rss_enabled"]:
                # Feeds list newest first; post oldest first so the channel reads in order.
                for e in reversed(new[:MAX_PER_CHECK]):
                    if await self.post(feed, render(feed.get("template", ""), e, title), title):
                        posted += 1
        self.state.save()
        return {"new": posted, "error": "", "title": title, "first": first}

    async def post(self, feed: dict, content: str, title: str) -> bool:
        cid = int(feed["channel_id"])
        loc = {"channel": f"#{cid}", "guild": "", "guild_id": feed.get("guild_id", "")}
        try:
            channel = self.client.get_channel(cid) or await self.client.fetch_channel(cid)
            loc = where(channel)
            await channel.send(content)
        except discord.HTTPException as exc:
            self.client.activity_log.add("rss", f"Couldn't post from {title[:60]}: {exc}", ok=False,
                                         **loc, source="rss")
            return False
        self.client.activity_log.add("rss", f"Posted from {title[:60]}: {content.splitlines()[0][:80]}",
                                     **loc, source="rss", uses=[])
        return True

