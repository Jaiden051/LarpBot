"""Environment-driven configuration."""
import os
import contextvars
import logging
from pathlib import Path

DASHBOARD_HOST = os.getenv("DASHBOARD_HOST", "0.0.0.0")
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8000"))
# HTTP Basic auth for the dashboard. Strongly recommended: the dashboard manages bot tokens.
DASHBOARD_USER = os.getenv("DASHBOARD_USER", "admin")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")
DATA_DIR = Path(os.getenv("DATA_DIR", "./data")).resolve()
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
# Discord's upload limit for regular servers is 10 MiB.
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "10")) * 1024 * 1024
ALLOWED_UPLOAD_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
ALLOWED_SOUND_EXTS = {".mp3", ".ogg", ".oga", ".opus", ".wav", ".m4a", ".flac", ".webm"}
# Permissions for the generated invite link: View Channels, Send Messages, Send Messages in
# Threads, Embed Links, Attach Files, Read Message History, Add Reactions, Use External Emojis,
# Connect, Speak, Use Soundboard, Use External Sounds.
INVITE_PERMISSIONS = 274878286912 | (1 << 20) | (1 << 21) | (1 << 42) | (1 << 45)

# Name of the bot a log line came from (set per bot task in manager.py), shown as [name] in logs.
CURRENT_BOT: contextvars.ContextVar[str] = contextvars.ContextVar("larpbot_bot", default="")


class BotNameFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        name = CURRENT_BOT.get()
        record.bot = f"[{name}] " if name else ""
        return True
