"""FastAPI dashboard: bot management, per-bot settings API, and the static single-page UI."""
import asyncio
import base64
import copy
import re
import secrets
import tempfile
from pathlib import Path
from typing import Literal

import discord
from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from starlette.background import BackgroundTask

from . import backup, config
from .ai import PROVIDERS
from .feeds import STATE_FILE, FeedState
from .manager import BotManager, BotRuntime
from .store import DEFAULTS, GUILD_KEYS, LIST_KEYS, new_id

STATIC_DIR = Path(__file__).parent / "static"
SNOWFLAKE = re.compile(r"^\d{15,22}$")
LIST_KINDS = {"texts", "images", "reactions", "qa", "watches", "sounds", "feeds"}


def _clean_ids(values: list[str], what: str = "channel") -> list[str]:
    out: list[str] = []
    for v in values:
        v = str(v).strip()
        if not v:
            continue
        if not SNOWFLAKE.match(v):
            raise ValueError(f"'{v}' is not a valid Discord {what} ID")
        if v not in out:
            out.append(v)
    return out


class SettingsPatch(BaseModel):
    enabled: bool | None = None
    ignore_bots: bool | None = None
    reply_to_message: bool | None = None
    text_chance: float | None = Field(None, ge=0, le=100)
    image_chance: float | None = Field(None, ge=0, le=100)
    reaction_chance: float | None = Field(None, ge=0, le=100)
    global_cooldown: int | None = Field(None, ge=0, le=86400)
    channel_cooldown: int | None = Field(None, ge=0, le=86400)
    cooldown_reactions: bool | None = None
    mention_enabled: bool | None = None
    mention_action: Literal["text", "image", "both", "random"] | None = None
    mention_react: bool | None = None
    qa_enabled: bool | None = None
    watch_enabled: bool | None = None
    allow_pings: bool | None = None
    direct_cooldown: int | None = Field(None, ge=0, le=86400)
    allowed_channels: list[str] | None = None
    blocked_channels: list[str] | None = None
    mirror_enabled: bool | None = None
    mirror_user_ids: list[str] | None = None
    mirror_removals: bool | None = None
    voice_enabled: bool | None = None
    voice_min_members: int | None = Field(None, ge=1, le=99)
    voice_interval_min: int | None = Field(None, ge=5, le=86400)
    voice_interval_max: int | None = Field(None, ge=5, le=86400)
    voice_volume: int | None = Field(None, ge=0, le=200)
    voice_uploads: bool | None = None
    voice_soundboard: bool | None = None
    voice_default_sounds: bool | None = None
    voice_allowed_channels: list[str] | None = None
    voice_blocked_channels: list[str] | None = None
    voice_muted_sounds: list[str] | None = Field(None, max_length=1000)
    rss_enabled: bool | None = None
    rss_interval: int | None = Field(None, ge=5, le=1440)
    ai_enabled: bool | None = None
    ai_mentions: bool | None = None
    ai_random_share: float | None = Field(None, ge=0, le=100)
    ai_personality: str | None = Field(None, max_length=4000)
    ai_use_texts: bool | None = None
    ai_context: int | None = Field(None, ge=0, le=50)
    ai_max_chars: int | None = Field(None, ge=50, le=1900)
    ai_daily_limit: int | None = Field(None, ge=0, le=100000)

    _ids = field_validator("allowed_channels", "blocked_channels", "voice_allowed_channels",
                           "voice_blocked_channels")(
        lambda v: None if v is None else _clean_ids(v))
    @field_validator("voice_muted_sounds")
    @classmethod
    def _sound_keys(cls, v):
        if v is None:
            return v
        for k in v:
            if not re.match(r"^(upload|board|default):[\w-]{1,40}$", k):
                raise ValueError(f"'{k}' is not a sound")
        return list(dict.fromkeys(v))

    _uids = field_validator("mirror_user_ids")(
        lambda v: None if v is None else _clean_ids(v, "user"))


class TextItem(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class WeightItem(BaseModel):
    weight: float = Field(ge=0.001, le=100)


class ImageUrlItem(BaseModel):
    value: str = Field(min_length=8, max_length=2000)

    @field_validator("value")
    @classmethod
    def _url(cls, v: str) -> str:
        v = v.strip()
        if not re.match(r"^https?://\S+$", v):
            raise ValueError("Image URL must start with http:// or https://")
        return v


class ReactionItem(BaseModel):
    emoji: str = Field(min_length=1, max_length=100)

    @field_validator("emoji")
    @classmethod
    def _emoji(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Emoji cannot be empty")
        return v


class QAItem(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    match: Literal["contains", "exact"] = "contains"
    answers: list[str] = Field(default_factory=list, max_length=50)
    use_texts: bool = False    # reply with a random entry from the text responses list instead

    @field_validator("question")
    @classmethod
    def _q(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("Question cannot be empty")
        return v

    @field_validator("answers")
    @classmethod
    def _a(cls, v: list[str]) -> list[str]:
        out = [a.strip() for a in v if a.strip()]
        if any(len(a) > 2000 for a in out):
            raise ValueError("Answers must be 2000 characters or fewer")
        return out

    @model_validator(mode="after")
    def _need_answers(self):
        if not self.use_texts and not self.answers:
            raise ValueError("Add at least one answer, or turn on the random text responses option")
        return self


class WatchItem(BaseModel):
    user_id: str
    label: str = Field("", max_length=100)
    answers: list[str] = Field(default_factory=list, max_length=50)
    use_texts: bool = False

    @field_validator("user_id")
    @classmethod
    def _uid(cls, v: str) -> str:
        v = v.strip()
        if v != "*" and not SNOWFLAKE.match(v):
            raise ValueError(f"'{v}' is not a valid Discord user ID (use * for anyone)")
        return v

    _answers = field_validator("answers")(QAItem._a.__func__)

    @model_validator(mode="after")
    def _need_answers(self):
        if not self.use_texts and not self.answers:
            raise ValueError("Add at least one answer, or turn on the random text responses option")
        return self


class FeedItem(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    channel_id: str
    template: str = Field("", max_length=1000)
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def _url(cls, v: str) -> str:
        v = v.strip()
        if not re.match(r"^https?://\S+$", v):
            raise ValueError("Feed URL must start with http:// or https://")
        return v

    @field_validator("channel_id")
    @classmethod
    def _cid(cls, v: str) -> str:
        v = v.strip()
        if not SNOWFLAKE.match(v):
            raise ValueError("Pick the channel to post in")
        return v


class VoiceJoin(BaseModel):
    channel_id: str


class VoicePlay(BaseModel):
    guild_id: str
    sound: str = Field("random", max_length=60)   # random | upload:<id> | board:<id> | default:<id>


class TriggerRequest(BaseModel):
    channel_id: str
    action: Literal["text", "image", "both", "reaction"]


def _sniff_sound(head: bytes) -> bool:
    return (head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2", b"\xff\xf1", b"\xff\xf9")
            or head.startswith(b"OggS") or head.startswith(b"fLaC") or head[4:8] == b"ftyp"
            or (head[:4] == b"RIFF" and head[8:12] == b"WAVE") or head.startswith(b"\x1a\x45\xdf\xa3"))


def _sniff_image(head: bytes) -> bool:
    return (head.startswith(b"\x89PNG") or head.startswith(b"\xff\xd8\xff")
            or head.startswith(b"GIF8") or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"))


class BotCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    token: str = Field("", max_length=200)
    start: bool = True


class BotClone(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class BotUpdate(BaseModel):
    name: str | None = Field(None, max_length=60)
    token: str | None = Field(None, max_length=200)
    autostart: bool | None = None


class AIServiceUpdate(BaseModel):
    provider: str
    url: str = Field("", max_length=500)
    key: str = Field("", max_length=500)    # empty keeps the saved key
    model: str = Field("", max_length=200)  # empty uses the service's suggested model
    forget_key: bool = False

    @field_validator("provider")
    @classmethod
    def _provider(cls, v: str) -> str:
        if v not in PROVIDERS:
            raise ValueError("Pick an AI service from the list")
        return v


class AITry(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class StoredFile(BaseModel):
    value: str = Field(pattern=r"^[\w-]{1,80}\.\w{1,5}$")
    name: str = Field("", max_length=255)


ITEM_MODELS = {"texts": TextItem, "reactions": ReactionItem, "qa": QAItem, "watches": WatchItem,
               "sounds": StoredFile, "feeds": FeedItem}


def _clean_values(raw, keys, skipped: list[str], where: str = "") -> dict:
    out = {}
    for key in keys:
        if not isinstance(raw, dict) or key not in raw:
            continue
        try:
            value = SettingsPatch.model_validate({key: raw[key]}).model_dump()[key]
        except ValidationError:
            value = None
        if value is None:
            skipped.append(f"setting {key}{where}")
        else:
            out[key] = value
    return out


def _clean_item(kind: str, raw: dict) -> dict:
    if kind == "images":
        upload = raw.get("kind") == "upload"
        item = {"kind": "upload" if upload else "url", "name": "",
                **(StoredFile if upload else ImageUrlItem).model_validate(raw).model_dump()}
    else:
        item = ITEM_MODELS[kind].model_validate(raw).model_dump()
    if kind in ("texts", "images") and "weight" in raw:
        item.update(WeightItem.model_validate(raw).model_dump())
    if kind == "feeds":
        gid = raw.get("guild_id")
        item["guild_id"] = gid if isinstance(gid, str) and SNOWFLAKE.match(gid) else ""
    return item


def clean_settings(raw: dict) -> tuple[dict, list[str]]:
    """Put settings from a backup through the same checks as the dashboard. Returns them and what was left out."""
    skipped: list[str] = []
    out = copy.deepcopy(DEFAULTS)
    out.update(_clean_values(raw, [k for k in DEFAULTS if k not in LIST_KEYS and k != "guilds"], skipped))
    for kind in LIST_KEYS:
        if kind not in raw:
            continue
        out[kind], seen = [], set()
        for n, entry in enumerate(raw[kind] if isinstance(raw[kind], list) else [], 1):
            try:
                item = _clean_item(kind, entry if isinstance(entry, dict) else {})
            except ValidationError:
                skipped.append(f"{kind} entry {n}")
                continue
            # IDs are kept because the list of switched-off sounds refers to them.
            item_id = entry.get("id")
            if not isinstance(item_id, str) or not re.match(r"^[\w-]{1,40}$", item_id) or item_id in seen:
                item_id = new_id(kind[0])
            seen.add(item_id)
            out[kind].append({"id": item_id, **item})
    guilds = raw.get("guilds")
    for gid, overrides in (guilds.items() if isinstance(guilds, dict) else ()):
        if SNOWFLAKE.match(gid):
            values = _clean_values(overrides, GUILD_KEYS, skipped, f" for server {gid}")
            if values:
                out["guilds"][gid] = values
    return out, skipped


def open_backup(file: UploadFile) -> backup.Backup:
    return backup.read(file.file, clean_settings, {"images": _sniff_image, "sounds": _sniff_sound})


def create_app(manager: BotManager) -> FastAPI:
    app = FastAPI(title="LarpBot dashboard", docs_url="/api/docs", redoc_url=None)

    # HTTP Basic auth over everything except the health check.
    if config.DASHBOARD_PASSWORD:
        expected = f"{config.DASHBOARD_USER}:{config.DASHBOARD_PASSWORD}".encode()

        @app.middleware("http")
        async def basic_auth(request: Request, call_next):
            if request.url.path == "/api/health":
                return await call_next(request)
            header = request.headers.get("authorization", "")
            if header.lower().startswith("basic "):
                try:
                    given = base64.b64decode(header[6:])
                except Exception:
                    given = b""
                if secrets.compare_digest(given, expected):
                    return await call_next(request)
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="LarpBot"'})

    @app.exception_handler(ValueError)
    async def value_error(_: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/api/health")
    async def health():
        return {"ok": True}

    @app.get("/api/meta")
    async def meta():
        return {"password_set": bool(config.DASHBOARD_PASSWORD)}

    # -- AI service (shared by every bot) ----------------------------------
    @app.get("/api/ai")
    async def ai_info():
        return manager.ai.info()

    @app.put("/api/ai")
    async def ai_update(body: AIServiceUpdate):
        manager.ai.update(body.provider, url=body.url, key=body.key, model=body.model, forget_key=body.forget_key)
        return manager.ai.info()

    @app.get("/api/ai/models")
    async def ai_models():
        return await manager.ai.list_models()

    @app.post("/api/ai/test")
    async def ai_test():
        await manager.ai.complete([{"role": "user", "content": "Reply with the word: ready"}])
        return {"ok": True}

    # -- bot management ----------------------------------------------------
    def runtime(bot_id: str) -> BotRuntime:
        rt = manager.get(bot_id)
        if rt is None:
            raise HTTPException(404, "No such bot.")
        return rt

    @app.get("/api/bots")
    async def list_bots():
        return manager.list()

    @app.post("/api/bots")
    async def create_bot(body: BotCreate):
        rt = manager.create(body.name, body.token)
        if body.start and rt.meta["token"]:
            await rt.start()
        return rt.info()

    @app.patch("/api/bots/{bot_id}")
    async def update_bot(body: BotUpdate, rt: BotRuntime = Depends(runtime)):
        await manager.update(rt.id, name=body.name, token=body.token, autostart=body.autostart)
        return rt.info()

    @app.delete("/api/bots/{bot_id}")
    async def delete_bot(rt: BotRuntime = Depends(runtime)):
        await manager.delete(rt.id)
        return {"deleted": rt.id}

    # -- backups and copies ------------------------------------------------
    @app.get("/api/bots/{bot_id}/backup")
    async def download_backup(rt: BotRuntime = Depends(runtime)):
        folder = tempfile.TemporaryDirectory(prefix="larpbot-backup-")
        path = Path(folder.name) / "backup.zip"
        try:
            await asyncio.to_thread(backup.write, path, rt.meta["name"], rt.meta.get("autostart", True),
                                    rt.store.snapshot(), rt.store.uploads_dir)
        except BaseException:
            folder.cleanup()
            raise
        return FileResponse(path, media_type="application/zip", filename=backup.filename(rt.meta["name"]),
                            headers={"Cache-Control": "no-store"}, background=BackgroundTask(folder.cleanup))

    @app.post("/api/bots/{bot_id}/clone")
    async def clone_bot(body: BotClone, rt: BotRuntime = Depends(runtime)):
        new, paused = await manager.clone(rt.id, body.name)
        return {**new.info(), "paused_feeds": paused, "skipped": []}

    @app.post("/api/bots/restore")
    async def restore_new_bot(file: UploadFile = File(...), name: str = Form("", max_length=60),
                              token: str = Form("", max_length=200)):
        saved = await asyncio.to_thread(open_backup, file)
        try:
            rt, paused = await manager.restore_new(saved, name, token)
        finally:
            saved.close()
        if rt.meta["token"]:
            await rt.start()
        return {**rt.info(), "paused_feeds": paused, "skipped": saved.skipped}

    @app.post("/api/bots/{bot_id}/restore")
    async def restore_bot(file: UploadFile = File(...), rt: BotRuntime = Depends(runtime)):
        saved = await asyncio.to_thread(open_backup, file)
        try:
            paused = await manager.restore_into(rt.id, saved)
        finally:
            saved.close()
        return {**rt.info(), "paused_feeds": paused, "skipped": saved.skipped}

    @app.post("/api/bots/{bot_id}/start")
    async def start_bot(rt: BotRuntime = Depends(runtime)):
        await rt.start()
        return rt.info()

    @app.post("/api/bots/{bot_id}/stop")
    async def stop_bot(rt: BotRuntime = Depends(runtime)):
        await rt.stop()
        rt.error = None
        rt.activity.add("system", "Bot stopped from the dashboard", source="system")
        return rt.info()

    @app.post("/api/bots/{bot_id}/restart")
    async def restart_bot(rt: BotRuntime = Depends(runtime)):
        await rt.stop()
        await rt.start()
        return rt.info()

    @app.get("/api/bots/{bot_id}")
    async def bot_info(rt: BotRuntime = Depends(runtime)):
        return rt.info()

    # -- per-bot settings & content ---------------------------------------
    r = APIRouter(prefix="/api/bots/{bot_id}")

    def ready_client(rt: BotRuntime):
        if not rt.meta.get("token"):
            raise HTTPException(503, "This bot has no token yet.")
        if rt.client is None or not rt.running:
            raise HTTPException(503, "This bot isn't running. Press Start first.")
        if not rt.client.is_ready():
            raise HTTPException(503, "This bot is still connecting.")
        return rt.client

    def scope_id(guild: str | None) -> str | None:
        if guild in (None, "", "all"):
            return None
        if not SNOWFLAKE.match(guild):
            raise HTTPException(400, "Not a server ID.")
        return guild

    def settings_view(rt: BotRuntime, guild: str | None) -> dict:
        """Settings as the chosen server sees them, plus which ones it overrides."""
        data = rt.store.effective(guild)
        overrides = data.pop("guilds")
        data["scope"] = guild
        data["overridden"] = sorted(overrides.get(guild, {})) if guild else []
        data["custom_guilds"] = {g: len(o) for g, o in overrides.items() if o}
        data["guild_keys"] = list(GUILD_KEYS)
        return data

    @r.get("/settings")
    async def get_settings(guild: str | None = None, rt: BotRuntime = Depends(runtime)):
        return settings_view(rt, scope_id(guild))

    @r.patch("/settings")
    async def patch_settings(body: SettingsPatch, guild: str | None = None, rt: BotRuntime = Depends(runtime)):
        gid = scope_id(guild)
        changes = body.model_dump(exclude_none=True)
        if gid and set(changes) - set(GUILD_KEYS):
            raise HTTPException(400, "That setting applies to the whole bot. Switch to “all servers” to change it.")
        if "enabled" in changes:
            rt.activity.add("system", "Random behavior " + ("enabled" if changes["enabled"] else "disabled")
                            + (" for one server" if gid else ""), guild_id=gid or "", source="system")
        rt.store.patch(changes, gid)
        if rt.client is not None and any(k.startswith("voice_") or k == "enabled" for k in changes):
            rt.client.voice.poke()
        return settings_view(rt, gid)

    @r.delete("/settings/guilds/{guild_id}")
    async def reset_guild(guild_id: str, key: str | None = None, rt: BotRuntime = Depends(runtime)):
        gid = scope_id(guild_id)
        rt.store.reset_guild(gid, key)
        if rt.client is not None:
            rt.client.voice.poke()
        return settings_view(rt, gid)

    @r.post("/ai-reply")
    async def ai_reply(body: AITry, guild: str | None = None, rt: BotRuntime = Depends(runtime)):
        """Try the personality from the dashboard. Nothing is sent to Discord, but it counts towards the daily limit."""
        s = rt.store.effective(scope_id(guild))
        return {"reply": await rt.ai.reply(s, rt.meta["name"], [("Someone", body.message)])}

    def _edit(rt: BotRuntime, kind: str, item_id: str, changes: dict):
        item = rt.store.update_item(kind, item_id, changes)
        if item is None:
            raise HTTPException(404, "Not found")
        return item

    @r.post("/texts")
    async def add_text(body: TextItem, rt: BotRuntime = Depends(runtime)):
        return rt.store.add_item("texts", {"text": body.text})

    @r.put("/texts/{item_id}")
    async def edit_text(item_id: str, body: TextItem, rt: BotRuntime = Depends(runtime)):
        return _edit(rt, "texts", item_id, {"text": body.text})

    @r.post("/images")
    async def add_image_url(body: ImageUrlItem, rt: BotRuntime = Depends(runtime)):
        return rt.store.add_item("images", {"kind": "url", "value": body.value, "name": ""})

    @r.put("/images/{item_id}")
    async def edit_image_url(item_id: str, body: ImageUrlItem, rt: BotRuntime = Depends(runtime)):
        current = next((i for i in rt.store.snapshot()["images"] if i["id"] == item_id), None)
        if current is None:
            raise HTTPException(404, "Not found")
        if current["kind"] != "url":
            raise HTTPException(400, "Uploaded images can't be edited, only deleted and re-uploaded.")
        return _edit(rt, "images", item_id, {"value": body.value})

    @r.put("/{kind}/{item_id}/weight")
    async def set_weight(kind: Literal["texts", "images"], item_id: str, body: WeightItem,
                         rt: BotRuntime = Depends(runtime)):
        return _edit(rt, kind, item_id, {"weight": body.weight})

    @r.post("/images/upload")
    async def upload_image(file: UploadFile = File(...), rt: BotRuntime = Depends(runtime)):
        original = Path(file.filename or "image").name
        ext = Path(original).suffix.lower()
        if ext not in config.ALLOWED_UPLOAD_EXTS:
            raise HTTPException(400, f"Unsupported file type '{ext}'. Use PNG, JPG, GIF or WEBP.")
        data = await file.read(config.MAX_UPLOAD_BYTES + 1)
        if len(data) > config.MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"File is larger than {config.MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
        if not _sniff_image(data[:16]):
            raise HTTPException(400, "That file doesn't look like a PNG, JPG, GIF or WEBP image.")
        stored = f"{new_id('img')}{ext}"
        (rt.store.uploads_dir / stored).write_bytes(data)
        return rt.store.add_item("images", {"kind": "upload", "value": stored, "name": original})

    @r.post("/sounds/upload")
    async def upload_sound(file: UploadFile = File(...), rt: BotRuntime = Depends(runtime)):
        original = Path(file.filename or "sound").name
        ext = Path(original).suffix.lower()
        if ext not in config.ALLOWED_SOUND_EXTS:
            raise HTTPException(400, f"Unsupported file type '{ext}'. Use MP3, OGG, OPUS, WAV, M4A, FLAC or WEBM.")
        data = await file.read(config.MAX_UPLOAD_BYTES + 1)
        if len(data) > config.MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"File is larger than {config.MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
        if not _sniff_sound(data[:16]):
            raise HTTPException(400, "That file doesn't look like an audio file.")
        stored = f"{new_id('snd')}{ext}"
        (rt.store.uploads_dir / stored).write_bytes(data)
        return rt.store.add_item("sounds", {"value": stored, "name": Path(original).stem[:80]})

    def feed_guild(rt: BotRuntime, channel_id: str) -> str:
        """The server a channel belongs to, so feeds can follow that server's settings."""
        c = rt.client
        ch = c.get_channel(int(channel_id)) if c and rt.running and c.is_ready() else None
        guild = getattr(ch, "guild", None)
        return str(guild.id) if guild else ""

    async def first_check(rt: BotRuntime, item: dict) -> dict:
        c = rt.client
        if c and rt.running and c.is_ready():
            item = {**item, "check": await c.feeds.check(item)}
        return item

    @r.post("/feeds")
    async def add_feed(body: FeedItem, rt: BotRuntime = Depends(runtime)):
        item = rt.store.add_item("feeds", {**body.model_dump(), "guild_id": feed_guild(rt, body.channel_id)})
        return await first_check(rt, item)

    @r.put("/feeds/{item_id}")
    async def edit_feed(item_id: str, body: FeedItem, rt: BotRuntime = Depends(runtime)):
        return _edit(rt, "feeds", item_id, {**body.model_dump(), "guild_id": feed_guild(rt, body.channel_id)})

    @r.post("/feeds/{item_id}/check")
    async def check_feed(item_id: str, rt: BotRuntime = Depends(runtime)):
        client = ready_client(rt)
        item = next((f for f in rt.store.snapshot()["feeds"] if f["id"] == item_id), None)
        if item is None:
            raise HTTPException(404, "Not found")
        return await client.feeds.check(item)

    @r.get("/feeds/status")
    async def feed_status(rt: BotRuntime = Depends(runtime)):
        c = rt.client
        state = c.feeds.state if c is not None and rt.running else FeedState(rt.store.data_dir / STATE_FILE)
        return state.status()

    @r.get("/voice")
    async def voice_state(rt: BotRuntime = Depends(runtime)):
        c = rt.client
        return c.voice.state() if c and rt.running and c.is_ready() else []

    def guild_of(client, guild_id: str):
        guild = client.get_guild(int(guild_id)) if SNOWFLAKE.match(guild_id or "") else None
        if guild is None:
            raise HTTPException(404, "The bot isn't in that server.")
        return guild

    @r.post("/voice/join")
    async def voice_join(body: VoiceJoin, rt: BotRuntime = Depends(runtime)):
        client = ready_client(rt)
        if not SNOWFLAKE.match(body.channel_id.strip()):
            raise HTTPException(400, "Pick a voice channel.")
        channel = client.get_channel(int(body.channel_id))
        if channel is None:
            raise HTTPException(404, "Channel not found, or the bot can't see it.")
        await client.voice.join_channel(channel)
        return client.voice.state()

    @r.post("/voice/leave")
    async def voice_leave(body: VoicePlay, rt: BotRuntime = Depends(runtime)):
        client = ready_client(rt)
        await client.voice.leave_guild(guild_of(client, body.guild_id))
        return client.voice.state()

    @r.post("/voice/play")
    async def voice_play(body: VoicePlay, rt: BotRuntime = Depends(runtime)):
        client = ready_client(rt)
        return {"result": await client.voice.play_now(guild_of(client, body.guild_id), body.sound)}

    @r.get("/discord/sounds")
    async def soundboard(guild: str | None = None, rt: BotRuntime = Depends(runtime)):
        c = rt.client
        if not (c and rt.running and c.is_ready()):
            return []
        return await c.voice.list_sounds(guild_of(c, guild) if guild else None)

    @r.get("/discord/guilds")
    async def guilds(rt: BotRuntime = Depends(runtime)):
        c = rt.client
        return c.list_guilds() if c and rt.running and c.is_ready() else []

    @r.post("/reactions")
    async def add_reaction(body: ReactionItem, rt: BotRuntime = Depends(runtime)):
        return rt.store.add_item("reactions", {"emoji": body.emoji})

    @r.put("/reactions/{item_id}")
    async def edit_reaction(item_id: str, body: ReactionItem, rt: BotRuntime = Depends(runtime)):
        return _edit(rt, "reactions", item_id, {"emoji": body.emoji})

    @r.post("/qa")
    async def add_qa(body: QAItem, rt: BotRuntime = Depends(runtime)):
        return rt.store.add_item("qa", body.model_dump())

    @r.put("/qa/{item_id}")
    async def edit_qa(item_id: str, body: QAItem, rt: BotRuntime = Depends(runtime)):
        return _edit(rt, "qa", item_id, body.model_dump())

    @r.post("/watches")
    async def add_watch(body: WatchItem, rt: BotRuntime = Depends(runtime)):
        return rt.store.add_item("watches", body.model_dump())

    @r.put("/watches/{item_id}")
    async def edit_watch(item_id: str, body: WatchItem, rt: BotRuntime = Depends(runtime)):
        return _edit(rt, "watches", item_id, body.model_dump())

    @r.delete("/{kind}/{item_id}")
    async def delete_item(kind: str, item_id: str, rt: BotRuntime = Depends(runtime)):
        if kind not in LIST_KINDS:
            raise HTTPException(404, "Unknown list")
        removed = rt.store.delete_item(kind, item_id)
        if removed is None:
            raise HTTPException(404, "Not found")
        if (kind == "images" and removed.get("kind") == "upload") or kind == "sounds":
            path = (rt.store.uploads_dir / removed["value"]).resolve()
            if path.parent == rt.store.uploads_dir.resolve() and path.is_file():
                path.unlink()
        if kind == "feeds":
            c = rt.client
            (c.feeds.state if c is not None and rt.running else FeedState(rt.store.data_dir / STATE_FILE)).drop(item_id)
        return {"deleted": item_id}

    @r.get("/activity")
    async def get_activity(after: int = 0, before: int | None = None, guild: str | None = None,
                           rt: BotRuntime = Depends(runtime)):
        return rt.activity.list(after, before, scope_id(guild))

    @r.delete("/activity")
    async def clear_activity(rt: BotRuntime = Depends(runtime)):
        rt.activity.clear()
        return {"cleared": True}

    @r.get("/stats")
    async def get_stats(days: int = Query(0, ge=0, le=3650), guild: str | None = None,
                        rt: BotRuntime = Depends(runtime)):
        return rt.activity.stats(days, scope_id(guild))

    @r.delete("/stats")
    async def reset_stats(rt: BotRuntime = Depends(runtime)):
        rt.activity.reset_stats()
        return {"reset": True}

    @r.post("/trigger")
    async def trigger(body: TriggerRequest, rt: BotRuntime = Depends(runtime)):
        client = ready_client(rt)
        if not SNOWFLAKE.match(body.channel_id.strip()):
            raise HTTPException(400, "Enter a valid channel ID.")
        try:
            result = await client.trigger(int(body.channel_id), body.action)
        except discord.NotFound:
            raise HTTPException(404, "Channel not found, or the bot can't see it.")
        except discord.Forbidden:
            raise HTTPException(403, "The bot lacks permission in that channel.")
        except discord.HTTPException as exc:
            raise HTTPException(502, f"Discord error: {exc}")
        return {"result": result}

    @r.get("/discord/channels")
    async def channels(rt: BotRuntime = Depends(runtime)):
        c = rt.client
        return c.list_channels() if c and rt.running and c.is_ready() else []

    @r.get("/discord/emojis")
    async def emojis(rt: BotRuntime = Depends(runtime)):
        c = rt.client
        return c.list_emojis() if c and rt.running and c.is_ready() else []

    app.include_router(r)

    # -- uploads + static --------------------------------------------------
    @app.get("/uploads/{bot_id}/{filename}")
    async def uploaded(bot_id: str, filename: str):
        rt = runtime(bot_id)
        if not re.match(r"^[\w.-]+$", filename):
            raise HTTPException(404)
        path = rt.store.uploads_dir / filename
        if not path.is_file():
            raise HTTPException(404)
        return FileResponse(path)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # Stamp the CSS/JS links with their file times, so browsers fetch the new files after an update
    # instead of mixing a cached old stylesheet with new HTML.
    def versioned_index() -> str:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        for name in ("style.css", "app.js"):
            v = int((STATIC_DIR / name).stat().st_mtime)
            html = html.replace(f'/static/{name}"', f'/static/{name}?v={v}"')
        return html

    @app.get("/")
    async def index():
        return HTMLResponse(versioned_index(), headers={"Cache-Control": "no-cache"})

    return app
