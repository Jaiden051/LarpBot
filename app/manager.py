"""Runs any number of bots in one process and keeps the bot registry (names + tokens) and AI connection."""
import asyncio
import contextvars
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

import discord

from . import backup, config
from .activity import ActivityLog
from .ai import AIResponder, AIService
from .bot import LarpBot
from .feeds import STATE_FILE, FeedState
from .store import Store

log = logging.getLogger("larpbot.manager")
TOKEN_SHAPE = re.compile(r"^[\w-]{20,}\.[\w-]{4,}\.[\w-]{20,}$")


def token_hint(token: str) -> str:
    return f"…{token[-4:]}" if token else ""


class BotRuntime:
    """One configured bot: its settings store, activity log and (when running) Discord client."""

    def __init__(self, meta: dict, data_dir: Path, ai_service: AIService):
        self.meta = meta
        self.dir = data_dir / "bots" / meta["id"]
        self.store = Store(self.dir)
        self.activity = ActivityLog(self.dir)
        self.ai = AIResponder(ai_service, self.dir)
        self.client: LarpBot | None = None
        self.task: asyncio.Task | None = None
        self.error: str | None = None

    @property
    def id(self) -> str:
        return self.meta["id"]

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def status(self) -> str:
        if not self.meta.get("token"):
            return "no_token"
        if not self.running:
            return "error" if self.error else "stopped"
        c = self.client
        if c is not None and c.is_ready():
            return c.status_text if c.status_text != "starting" else "online"
        return "connecting"

    def info(self) -> dict:
        c = self.client
        ready = bool(c and self.running and c.is_ready())
        user = c.user if ready else None
        return {
            "id": self.id,
            "name": self.meta["name"],
            "autostart": self.meta.get("autostart", True),
            "has_token": bool(self.meta.get("token")),
            "token_hint": token_hint(self.meta.get("token", "")),
            "status": self.status(),
            "error": self.error,
            "enabled": self.store.snapshot()["enabled"],
            "ai_used": self.ai.used_today(),
            "user": str(user) if user else None,
            "avatar": str(user.display_avatar.url) if user else None,
            "guilds": len(c.guilds) if ready else 0,
            "latency_ms": round(c.latency * 1000) if ready and c.latency == c.latency else None,
            "invite_url": (f"https://discord.com/oauth2/authorize?client_id={user.id}"
                           f"&scope=bot&permissions={config.INVITE_PERMISSIONS}") if user else None,
        }

    async def start(self) -> None:
        if self.running:
            return
        token = self.meta.get("token", "")
        if not token:
            raise ValueError("This bot has no token yet.")
        self.error = None
        self.client = LarpBot(self.store, self.activity, self.ai)
        # Tasks inherit context, so everything this bot (and discord.py inside it) logs gets its name.
        ctx = contextvars.copy_context()
        ctx.run(config.CURRENT_BOT.set, self.meta["name"])
        self.task = asyncio.create_task(self._run(self.client, token), name=f"bot-{self.id}", context=ctx)

    async def _run(self, client: LarpBot, token: str) -> None:
        err = None
        try:
            await client.start(token)
        except discord.LoginFailure:
            err = "Discord rejected the token. Paste a fresh one from the Developer Portal."
        except discord.PrivilegedIntentsRequired:
            err = ("Message Content Intent is off for this bot. Turn it on in the Developer Portal "
                   "(Bot → Privileged Gateway Intents), then press Start.")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # keep the dashboard and other bots alive
            err = f"{type(exc).__name__}: {exc}"
        finally:
            if not client.is_closed():
                await client.close()
        if err:
            self.error = err
            log.error("[%s] %s", self.meta["name"], err)
            self.activity.add("error", err, ok=False, source="system")

    async def stop(self) -> None:
        if self.client is not None:
            await self.client.close()
        if self.task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self.task), timeout=10)
            except (asyncio.TimeoutError, Exception):
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
        self.task = None
        self.client = None


class BotManager:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "bots").mkdir(exist_ok=True)
        self.registry_path = self.data_dir / "larpbot.json"
        self._lock = threading.RLock()
        self.bots: dict[str, BotRuntime] = {}
        saved = self._load()
        self.ai = AIService(saved.get("ai"), self.save)
        for meta in saved["bots"]:
            self.bots[meta["id"]] = BotRuntime(meta, self.data_dir, self.ai)

    # -- registry ----------------------------------------------------------
    def _load(self) -> dict:
        if self.registry_path.exists():
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
            data.setdefault("bots", [])
            return data
        return {"bots": []}

    def save(self) -> None:
        with self._lock:
            data = {"bots": [rt.meta for rt in self.bots.values()], "ai": self.ai.dump()}
            tmp = self.registry_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)  # holds tokens and API keys: owner-only
            except OSError:
                pass
            os.replace(tmp, self.registry_path)

    # -- helpers -----------------------------------------------------------
    def get(self, bot_id: str) -> BotRuntime | None:
        return self.bots.get(bot_id)

    def check_token(self, token: str, exclude: str | None = None) -> str:
        token = token.strip()
        if token.lower().startswith("bot "):
            token = token[4:].strip()
        if not TOKEN_SHAPE.match(token):
            raise ValueError("That doesn't look like a bot token. Copy it from Developer Portal → Bot → Reset Token.")
        for rt in self.bots.values():
            if rt.id != exclude and rt.meta.get("token") == token:
                raise ValueError(f"That token is already used by “{rt.meta['name']}”.")
        return token

    def list(self) -> list[dict]:
        return [rt.info() for rt in self.bots.values()]

    # -- lifecycle ---------------------------------------------------------
    def create(self, name: str, token: str = "", autostart: bool = True) -> BotRuntime:
        name = name.strip() or "New bot"
        token = self.check_token(token) if token.strip() else ""
        meta = {"id": f"b-{uuid.uuid4().hex[:8]}", "name": name, "token": token,
                "autostart": autostart, "created": int(time.time())}
        rt = BotRuntime(meta, self.data_dir, self.ai)
        self.bots[rt.id] = rt
        self.save()
        return rt

    async def update(self, bot_id: str, *, name: str | None = None, token: str | None = None,
                     autostart: bool | None = None) -> BotRuntime:
        rt = self.bots[bot_id]
        if name is not None and name.strip():
            rt.meta["name"] = name.strip()
        if autostart is not None:
            rt.meta["autostart"] = autostart
        restart = False
        if token is not None and token.strip():
            new = self.check_token(token, exclude=bot_id)
            if new != rt.meta.get("token"):
                rt.meta["token"] = new
                rt.error = None
                restart = rt.running or rt.meta.get("autostart", True)
        self.save()
        if restart:
            await rt.stop()
            await rt.start()
        return rt

    # -- copies and backups ------------------------------------------------
    def _pause_shared_feeds(self, settings: dict, bot_id: str | None = None) -> int:
        """Switch off feeds that another bot already posts to the same channel, so entries don't show up twice."""
        taken = {(f["url"], f["channel_id"]) for rt in self.bots.values() if rt.id != bot_id
                 for f in rt.store.snapshot()["feeds"] if f.get("enabled", True)}
        paused = 0
        for feed in settings["feeds"]:
            if feed.get("enabled", True) and (feed["url"], feed["channel_id"]) in taken:
                feed["enabled"] = False
                paused += 1
        return paused

    async def clone(self, bot_id: str, name: str) -> tuple[BotRuntime, int]:
        """Copy a bot's setup into a new bot without a token. Also returns how many feeds were switched off."""
        source = self.bots[bot_id]
        settings = source.store.snapshot()
        paused = self._pause_shared_feeds(settings)
        rt = self.create(name, autostart=source.meta.get("autostart", True))
        for item in backup.uploads_in(settings):
            path = source.store.uploads_dir / item["value"]
            if path.is_file():
                await asyncio.to_thread(shutil.copyfile, path, rt.store.uploads_dir / path.name)
        rt.store.replace(settings)
        return rt, paused

    async def restore_new(self, saved: backup.Backup, name: str = "", token: str = "") -> tuple[BotRuntime, int]:
        paused = self._pause_shared_feeds(saved.settings)
        rt = self.create(name.strip() or saved.name, token, saved.autostart)
        await asyncio.to_thread(saved.move_uploads, rt.store.uploads_dir)
        rt.store.replace(saved.settings)
        return rt, paused

    async def restore_into(self, bot_id: str, saved: backup.Backup) -> int:
        """Replace a bot's setup, keeping its name and token. The old setup is saved to data/backups/ first."""
        rt = self.bots[bot_id]
        await asyncio.to_thread(backup.write_safety_copy, self.data_dir / "backups", rt.id, rt.meta["name"],
                                rt.meta.get("autostart", True), rt.store.snapshot(), rt.store.uploads_dir)
        await asyncio.to_thread(saved.move_uploads, rt.store.uploads_dir)
        paused = self._pause_shared_feeds(saved.settings, bot_id)
        old = rt.store.snapshot()
        rt.store.replace(saved.settings)
        for item in backup.uploads_in(old):
            (rt.store.uploads_dir / item["value"]).unlink(missing_ok=True)
        # Feeds that stay the same keep their list of posted entries; the others start over.
        live = rt.client is not None and rt.running
        state = rt.client.feeds.state if live else FeedState(rt.store.data_dir / STATE_FILE)
        kept = {(f["id"], f["url"]) for f in saved.settings["feeds"]}
        for feed in old["feeds"]:
            if (feed["id"], feed["url"]) not in kept:
                state.drop(feed["id"])
        if live:
            rt.client.voice.poke()
        rt.activity.add("system", "Setup restored from a backup", source="system")
        return paused

    async def delete(self, bot_id: str) -> None:
        rt = self.bots.pop(bot_id)
        await rt.stop()
        rt.activity.close()  # Windows can't move an open file
        self.save()
        # Keep the files in case of a mistake: move them to data/deleted/.
        if rt.dir.exists():
            dest = self.data_dir / "deleted" / f"{rt.meta['name']}-{bot_id}-{int(time.time())}"
            dest.parent.mkdir(exist_ok=True)
            shutil.move(str(rt.dir), str(dest))

    async def start_all(self) -> None:
        for rt in self.bots.values():
            if rt.meta.get("token") and rt.meta.get("autostart", True):
                await rt.start()

    async def stop_all(self) -> None:
        await asyncio.gather(*(rt.stop() for rt in self.bots.values()), return_exceptions=True)
        for rt in self.bots.values():
            rt.activity.close()
        await self.ai.close()
