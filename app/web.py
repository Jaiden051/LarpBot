"""FastAPI dashboard: bot management, per-bot settings API, and the static single-page UI."""
import base64
import re
import secrets
from pathlib import Path
from typing import Literal

import discord
from fastapi import APIRouter, Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator

from . import config
from .manager import BotManager, BotRuntime
from .store import new_id

STATIC_DIR = Path(__file__).parent / "static"
SNOWFLAKE = re.compile(r"^\d{15,22}$")
LIST_KINDS = {"texts": "texts", "images": "images", "reactions": "reactions", "qa": "qa", "watches": "watches"}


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
    direct_cooldown: int | None = Field(None, ge=0, le=86400)
    allowed_channels: list[str] | None = None
    blocked_channels: list[str] | None = None
    mirror_enabled: bool | None = None
    mirror_user_ids: list[str] | None = None
    mirror_removals: bool | None = None

    _ids = field_validator("allowed_channels", "blocked_channels")(
        lambda v: None if v is None else _clean_ids(v))
    _uids = field_validator("mirror_user_ids")(
        lambda v: None if v is None else _clean_ids(v, "user"))


class TextItem(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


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


class TriggerRequest(BaseModel):
    channel_id: str
    action: Literal["text", "image", "both", "reaction"]


def _sniff_image(head: bytes) -> bool:
    return (head.startswith(b"\x89PNG") or head.startswith(b"\xff\xd8\xff")
            or head.startswith(b"GIF8") or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"))


class BotCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    token: str = Field("", max_length=200)
    start: bool = True


class BotUpdate(BaseModel):
    name: str | None = Field(None, max_length=60)
    token: str | None = Field(None, max_length=200)
    autostart: bool | None = None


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

    @r.get("/settings")
    async def get_settings(rt: BotRuntime = Depends(runtime)):
        return rt.store.snapshot()

    @r.patch("/settings")
    async def patch_settings(body: SettingsPatch, rt: BotRuntime = Depends(runtime)):
        changes = body.model_dump(exclude_none=True)
        if "enabled" in changes:
            rt.activity.add("system", "Random behavior " + ("enabled" if changes["enabled"] else "disabled"),
                            source="system")
        return rt.store.patch(changes)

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
        if kind == "images" and removed.get("kind") == "upload":
            path = (rt.store.uploads_dir / removed["value"]).resolve()
            if path.parent == rt.store.uploads_dir.resolve() and path.is_file():
                path.unlink()
        return {"deleted": item_id}

    @r.get("/activity")
    async def get_activity(after: int = 0, rt: BotRuntime = Depends(runtime)):
        return rt.activity.list(after)

    @r.delete("/activity")
    async def clear_activity(rt: BotRuntime = Depends(runtime)):
        rt.activity.clear()
        return {"cleared": True}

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

    @app.get("/")
    async def index():
        return FileResponse(STATIC_DIR / "index.html")

    return app
