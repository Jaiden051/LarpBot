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
    "global_cooldown": 30,     # seconds between any two bot messages in the same server
    "channel_cooldown": 120,   # seconds between bot messages in the same channel
    "cooldown_reactions": False,
    "mention_enabled": True,   # always answer when the bot is @mentioned
    "mention_action": "random",  # text | image | both | random (text or image)
    "mention_react": False,    # also add a random reaction to the ping
    "qa_enabled": True,        # answer messages that match a saved question
    "watch_enabled": True,     # reply when a watched user is pinged
    "allow_pings": False,      # let {mention} and <@user id> in responses notify people (never @everyone or roles)
    "direct_cooldown": 5,      # seconds per user between ping / Q&A replies
    "mirror_enabled": False,   # copy reactions from the users below
    "mirror_user_ids": [],
    "mirror_removals": True,   # also remove when they remove theirs
    "allowed_channels": [],    # empty = all channels allowed
    "blocked_channels": [],    # always wins over the allowlist
    # Voice: join voice channels where people are hanging out and play sounds now and then.
    "voice_enabled": False,
    "voice_min_members": 1,    # people (not bots) needed in a voice channel before the bot joins
    "voice_interval_min": 60,  # seconds between sounds: a random time between min and max
    "voice_interval_max": 300,
    "voice_volume": 80,        # percent, for uploaded sounds
    "voice_uploads": True,     # play sounds uploaded in the dashboard
    "voice_soundboard": True,  # use the server's own soundboard sounds
    "voice_default_sounds": False,  # use Discord's built-in soundboard sounds
    "voice_muted_sounds": [],  # sounds left out of the random picks: "upload:<id>", "board:<id>", "default:<id>"
    "voice_allowed_channels": [],   # empty = any voice channel
    "voice_blocked_channels": [],
    # RSS / Atom feeds posted into channels.
    "rss_enabled": True,
    "rss_interval": 10,        # minutes between checks of each feed (whole bot, not per server)
    # AI replies. The service, API key and model are shared by all bots and live in larpbot.json.
    "ai_enabled": False,
    "ai_mentions": True,       # answer pings of the bot with AI
    "ai_random_share": 25.0,   # percent of random text replies written by AI instead of picked from the list
    "ai_personality": "",
    "ai_use_texts": True,      # show the model some of the text responses as style examples
    "ai_context": 10,          # earlier messages in the channel the model gets to see
    "ai_max_chars": 300,
    "ai_daily_limit": 100,     # AI replies per day (whole bot, not per server)
    # Texts and images can carry a "weight": how often they get picked next to the others (missing = 1).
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
    "sounds": [],              # {"id", "value" (file in uploads/), "name"}
    "feeds": [],               # {"id", "url", "channel_id", "guild_id", "template", "enabled"}
    "reactions": [
        {"id": "r-default-1", "emoji": "😂"},
        {"id": "r-default-2", "emoji": "👀"},
        {"id": "r-default-3", "emoji": "🔥"},
    ],
    # Per-server overrides: {"<guild id>": {"<setting>": value, ...}}. A server uses the bot-wide
    # value for every setting it doesn't override.
    "guilds": {},
}

LIST_KEYS = ("texts", "images", "reactions", "qa", "watches", "sounds", "feeds")
# Settings a server can override. Content lists are shared by every server; rss_interval drives one
# loop for the whole bot, and ai_daily_limit is one count for the whole bot.
GUILD_KEYS = tuple(k for k in DEFAULTS if k not in LIST_KEYS
                   and k not in ("guilds", "rss_interval", "ai_daily_limit"))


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

    def effective(self, guild_id=None) -> dict:
        """Settings as one server sees them: bot-wide values with that server's overrides on top."""
        with self._lock:
            data = copy.deepcopy(self._data)
        if guild_id is not None:
            data.update(data["guilds"].get(str(guild_id), {}))
        return data

    def patch(self, changes: dict, guild_id=None) -> dict:
        """Change bot-wide settings, or with guild_id, that server's overrides."""
        with self._lock:
            if guild_id is None:
                target = self._data
                keys = [k for k in DEFAULTS if k not in LIST_KEYS and k != "guilds"]
            else:
                target = self._data["guilds"].setdefault(str(guild_id), {})
                keys = GUILD_KEYS
            for key, value in changes.items():
                if key in keys:
                    target[key] = value
            self._save()
        return self.effective(guild_id)

    def reset_guild(self, guild_id, key: str | None = None) -> dict:
        """Drop a server's overrides (all of them, or one setting) so it follows the bot-wide values."""
        with self._lock:
            overrides = self._data["guilds"].get(str(guild_id), {})
            if key is None:
                overrides.clear()
            else:
                overrides.pop(key, None)
            if not overrides:
                self._data["guilds"].pop(str(guild_id), None)
            self._save()
        return self.effective(guild_id)

    def replace(self, data: dict) -> None:
        """Swap in a whole other setup, e.g. from a backup. Anything it doesn't have gets the default."""
        with self._lock:
            self._data = copy.deepcopy({key: data.get(key, default) for key, default in DEFAULTS.items()})
            self._save()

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
