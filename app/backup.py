"""Bot backups: a .zip with a bot's settings, lists and uploaded files.

Tokens and AI API keys live in larpbot.json, not in a bot's own settings, so they never end up in here.
"""
import json
import re
import shutil
import tempfile
import time
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .store import new_id

FORMAT = "larpbot-backup"
VERSION = 1
MANIFEST = "backup.json"
MAX_MANIFEST_BYTES = 20 * 1024 * 1024
KEEP_SAFETY_COPIES = 5
NOT_A_BACKUP = "That file isn't a LarpBot backup."


def filename(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "bot"
    return f"larpbot-{slug}-{time.strftime('%Y-%m-%d')}.zip"


def uploads_in(settings: dict) -> list[dict]:
    """The images and sounds that have a file in uploads/."""
    return [i for i in settings["images"] if i.get("kind") == "upload"] + settings["sounds"]


def write(dest: Path, name: str, autostart: bool, settings: dict, uploads_dir: Path) -> None:
    manifest = {"format": FORMAT, "version": VERSION, "created": int(time.time()),
                "name": name, "autostart": autostart, "settings": settings}
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr(MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False), zipfile.ZIP_DEFLATED)
        for item in uploads_in(settings):
            path = uploads_dir / item["value"]
            if path.is_file():
                z.write(path, f"uploads/{path.name}")  # images and audio are already compressed


def write_safety_copy(folder: Path, bot_id: str, name: str, autostart: bool, settings: dict, uploads_dir: Path) -> None:
    """Save a bot's setup before a restore replaces it. Only the latest few per bot are kept."""
    folder.mkdir(exist_ok=True)
    write(folder / f"{bot_id}-{time.time_ns()}.zip", name, autostart, settings, uploads_dir)
    for old in sorted(folder.glob(f"{bot_id}-*.zip"))[:-KEEP_SAFETY_COPIES]:
        old.unlink()


@dataclass
class Backup:
    """An opened backup: checked settings, with its uploads unpacked into a temporary folder."""
    name: str
    autostart: bool
    settings: dict
    folder: tempfile.TemporaryDirectory
    skipped: list[str] = field(default_factory=list)

    def move_uploads(self, uploads_dir: Path) -> None:
        for path in Path(self.folder.name).iterdir():
            shutil.move(str(path), str(uploads_dir / path.name))

    def close(self) -> None:
        self.folder.cleanup()


def read(file, clean: Callable[[dict], tuple[dict, list[str]]], sniffers: dict[str, Callable[[bytes], bool]]) -> Backup:
    """Open a backup. Anything in it that isn't valid is left out and listed in `skipped`.

    `clean` checks the settings; `sniffers` check the content of "images" and "sounds" files.
    """
    folder = tempfile.TemporaryDirectory(prefix="larpbot-restore-")
    try:
        with zipfile.ZipFile(file) as z:
            with z.open(MANIFEST) as f:
                raw = f.read(MAX_MANIFEST_BYTES + 1)
            if len(raw) > MAX_MANIFEST_BYTES:
                raise ValueError(NOT_A_BACKUP)
            manifest = json.loads(raw)
            if (not isinstance(manifest, dict) or manifest.get("format") != FORMAT
                    or not isinstance(manifest.get("version"), int) or not isinstance(manifest.get("settings"), dict)):
                raise ValueError(NOT_A_BACKUP)
            if manifest["version"] > VERSION:
                raise ValueError("This backup was made by a newer LarpBot. Update LarpBot, then restore it.")
            settings, skipped = clean(manifest["settings"])
            for kind, exts in (("images", config.ALLOWED_UPLOAD_EXTS), ("sounds", config.ALLOWED_SOUND_EXTS)):
                kept = []
                for item in settings[kind]:
                    if kind == "images" and item["kind"] == "url":
                        kept.append(item)
                        continue
                    problem = _unpack(z, item, exts, sniffers[kind], Path(folder.name))
                    if problem:
                        skipped.append(f"{item['name'] or item['value']} ({problem})")
                    else:
                        kept.append(item)
                settings[kind] = kept
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, json.JSONDecodeError, RecursionError,
            RuntimeError, zlib.error, EOFError):
        folder.cleanup()
        raise ValueError(NOT_A_BACKUP) from None
    except BaseException:
        folder.cleanup()
        raise
    name = manifest.get("name")
    return Backup(name.strip()[:60] if isinstance(name, str) else "", manifest.get("autostart") is not False,
                  settings, folder, skipped)


def _unpack(z: zipfile.ZipFile, item: dict, exts: set[str], sniff: Callable[[bytes], bool], folder: Path) -> str:
    """Unpack one item's file under a fresh name. Returns what's wrong with it, or an empty string."""
    ext = Path(item["value"]).suffix.lower()
    if ext not in exts:
        return "unsupported file type"
    try:
        with z.open(f"uploads/{item['value']}") as f:
            data = f.read(config.MAX_UPLOAD_BYTES + 1)
    except KeyError:
        return "file missing from the backup"
    except (zipfile.BadZipFile, RuntimeError, zlib.error, EOFError):
        return "file damaged"
    if len(data) > config.MAX_UPLOAD_BYTES:
        return f"larger than {config.MAX_UPLOAD_BYTES // (1024 * 1024)} MB"
    if not sniff(data[:16]):
        return "unsupported file type"
    item["value"] = new_id("file") + ext
    (folder / item["value"]).write_bytes(data)
    return ""
