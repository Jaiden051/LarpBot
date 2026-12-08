"""JSON-backed settings store, persisted atomically to the data volume."""
import copy
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path

log = logging.getLogger("larpbot.store")

DEFAULTS: dict = {
    "enabled": True,
    "ignore_bots": True,
    "reply_to_message": False,
    "text_chance": 5.0,        # percent, 0-100
    "image_chance": 2.0,
    "reaction_chance": 10.0,
    "global_cooldown": 30,     # seconds between any two bot messages
    "channel_cooldown": 120,   # seconds between bot messages in the same channel
    "cooldown_reactions": False,
    "mention_enabled": True,   # always answer when the bot is @mentioned
    "mention_action": "random",  # text | image | both | random (text or image)
    "mention_react": False,    # also add a random reaction to the ping
    "qa_enabled": True,        # answer messages that match a saved question
    "watch_enabled": True,     # reply when a watched user is pinged
    "direct_cooldown": 5,      # seconds per user between ping / Q&A replies
    "mirror_enabled": False,   # copy reactions from the users below
    "mirror_user_ids": [],
    "mirror_removals": True,   # also remove when they remove theirs
    "allowed_channels": [],    # empty = all channels allowed
    "blocked_channels": [],    # always wins over the allowlist
    "texts": [
        {"id": "t-default-1", "text": "lol"},
        {"id": "t-default-2", "text": "real"},
        {"id": "t-default-3", "text": "that's crazy {user}"},
    ],
    "qa": [                    # {"id", "question", "match": "contains"|"exact", "answers": [...]}
        {"id": "q-default-1", "question": "who are you", "match": "contains",
         "answers": ["I'm a LarpBot.", "just a bot, {user}"]},
    ],
    "watches": [],             # {"id", "user_id" (or "*" for anyone), "label", "answers": [...]}
    "images": [],              # {"id", "kind": "url"|"upload", "value", "name"}
    "reactions": [
        {"id": "r-default-1", "emoji": "😂"},
        {"id": "r-default-2", "emoji": "👀"},
        {"id": "r-default-3", "emoji": "🔥"},
    ],
}

LIST_KEYS = ("texts", "images", "reactions", "qa", "watches")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class Store:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.uploads_dir = self.data_dir / "uploads"
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "settings.json"
        self._lock = threading.RLock()
        self._data = self._load()

    # -- persistence -------------------------------------------------------
    def _load(self) -> dict:
        data = copy.deepcopy(DEFAULTS)
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(loaded, dict):
                    raise ValueError("settings root is not an object")
                for key in DEFAULTS:
                    if key in loaded:
                        data[key] = loaded[key]
            except Exception as exc:  # corrupt file: keep a backup, start fresh
                backup = self.path.with_suffix(f".corrupt-{int(time.time())}.json")
                self.path.replace(backup)
                log.error("settings.json unreadable (%s); moved to %s", exc, backup.name)
        self._data = data
        self._save()
        return data

    def _save(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    # -- access ------------------------------------------------------------
    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)

    def patch(self, changes: dict) -> dict:
        with self._lock:
            for key, value in changes.items():
                if key in DEFAULTS and key not in LIST_KEYS:
                    self._data[key] = value
            self._save()
            return copy.deepcopy(self._data)

    def add_item(self, list_key: str, item: dict) -> dict:
        with self._lock:
            item = {"id": new_id(list_key[0]), **item}
            self._data[list_key].append(item)
            self._save()
            return item

    def update_item(self, list_key: str, item_id: str, changes: dict) -> dict | None:
        with self._lock:
            for item in self._data[list_key]:
                if item["id"] == item_id:
                    item.update({k: v for k, v in changes.items() if k != "id"})
                    self._save()
                    return copy.deepcopy(item)
            return None

    def delete_item(self, list_key: str, item_id: str) -> dict | None:
        with self._lock:
            items = self._data[list_key]
            for i, item in enumerate(items):
                if item["id"] == item_id:
                    removed = items.pop(i)
                    self._save()
                    return removed
            return None
