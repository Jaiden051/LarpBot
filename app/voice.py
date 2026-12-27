"""Voice: join voice channels where people are hanging out and play sounds now and then.

Uploaded sounds are streamed with discord.py's FFmpeg player; soundboard sounds go through Discord's
own soundboard (VoiceChannel.send_sound), so everyone sees the usual soundboard animation.
"""
import asyncio
import logging
import random
import shutil
import time

import discord

from .activity import where

log = logging.getLogger("larpbot.voice")
TICK = 15                  # seconds between checks of who's in voice
JOIN_RETRY = 30            # seconds to wait after a failed join before trying that server again
MANUAL_LEAVE_SNOOZE = 600  # after "leave" in the dashboard, don't auto-join that server for 10 minutes
RECONNECT_GRACE = 90       # seconds to let discord.py reconnect a dropped voice connection on its own


# All bots run in one process. When several of them joined voice at the same moment (e.g. right after
# startup), some handshakes stalled and timed out, so voice connections are made one at a time.
_connect_lock = asyncio.Lock()


def humans(channel) -> list:
    return [m for m in channel.members if not m.bot]


class VoiceAutopilot:
    def __init__(self, client: discord.Client):
        self.client = client
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._next_sound: dict[int, float] = {}
        self._snooze: dict[int, float] = {}
        self._dropped: dict[int, float] = {}  # guild id -> when its voice connection dropped
        self._defaults: list | None = None
        self.pinned: dict[int, int] = {}  # guild id -> voice channel joined from the dashboard

    @property
    def store(self):
        return self.client.store

    @property
    def activity(self):
        return self.client.activity_log

    # -- loop ----------------------------------------------------------------
    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="voice-autopilot")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def poke(self) -> None:
        self._wake.set()

    async def _run(self) -> None:
        await self.client.wait_until_ready()
        while not self.client.is_closed():
            self._wake.clear()
            for guild in list(self.client.guilds):
                try:
                    await self.tick(guild)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("voice check failed in %s", guild)
            try:
                await asyncio.wait_for(self._wake.wait(), TICK)
                await asyncio.sleep(1)  # let a burst of joins/leaves settle
            except asyncio.TimeoutError:
                pass

    async def tick(self, guild: discord.Guild) -> None:
        s = self.store.effective(guild.id)
        auto = s["enabled"] and s["voice_enabled"]
        vc = guild.voice_client
        if vc is not None and not vc.is_connected():
            # discord.py is reconnecting (or still handshaking). Starting a new connection now would
            # cancel its attempt, so leave it alone, and only start over if it stays stuck.
            since = self._dropped.setdefault(guild.id, time.monotonic())
            if time.monotonic() - since < RECONNECT_GRACE:
                return
            self._dropped.pop(guild.id, None)
            await vc.disconnect(force=True)
            self.activity.add("voice", "Voice connection was stuck reconnecting, so it was reset",
                              ok=False, guild=guild.name, guild_id=str(guild.id), source="voice")
            return
        self._dropped.pop(guild.id, None)
        current = vc.channel if vc else None

        target = None
        pinned = self.pinned.get(guild.id)
        if pinned is not None:
            ch = guild.get_channel(pinned)
            if ch is not None and humans(ch):
                target = ch
            else:
                self.pinned.pop(guild.id, None)
        if target is None and auto and time.monotonic() >= self._snooze.get(guild.id, 0):
            target = self.pick_channel(guild, s, current)

        if target is None:
            if vc is not None:
                await self.leave(guild, "not enough people" if auto else "voice is off")
            return
        if current is None:
            if not await self.join(target):
                return
        elif current != target:
            await guild.voice_client.move_to(target)
            self.activity.add("voice", f"Moved to 🔊{target.name} ({len(humans(target))} here)",
                              **where(target), source="voice")

        if not auto:
            return
        now = time.monotonic()
        due = self._next_sound.get(guild.id)
        if due is None:
            self.schedule(guild.id, s)
        elif now >= due:
            self.schedule(guild.id, s)
            await self.play_random(guild, s, source="random")

    def schedule(self, guild_id: int, s: dict) -> None:
        lo, hi = sorted((max(5, s["voice_interval_min"]), max(5, s["voice_interval_max"])))
        self._next_sound[guild_id] = time.monotonic() + random.uniform(lo, hi)

    # -- channels ------------------------------------------------------------
    def pick_channel(self, guild: discord.Guild, s: dict, current=None, min_members: int | None = None):
        """The voice channel to sit in: the current one while it's still busy, else the busiest."""
        allowed, blocked = set(s["voice_allowed_channels"]), set(s["voice_blocked_channels"])
        need = max(1, s["voice_min_members"] if min_members is None else min_members)
        me = guild.me
        candidates = []
        for ch in guild.voice_channels:
            cid = str(ch.id)
            if cid in blocked or (allowed and cid not in allowed) or ch == guild.afk_channel:
                continue
            perms = ch.permissions_for(me)
            if not (perms.connect and perms.speak):
                continue
            n = len(humans(ch))
            if n < need:
                continue
            if ch != current and ch.user_limit and len(ch.members) >= ch.user_limit and not perms.move_members:
                continue
            candidates.append((n, ch))
        if current is not None and any(ch == current for _, ch in candidates):
            return current
        return max(candidates, key=lambda c: c[0])[1] if candidates else None

    async def join(self, channel) -> bool:
        guild = channel.guild
        if guild.voice_client is not None:
            # discord.py is still connecting or reconnecting. Cutting it off here was the cause of
            # stalled handshakes, so let it finish.
            raise ValueError("The bot is still connecting to voice. Try again in a few seconds.")
        started = time.monotonic()
        try:
            async with _connect_lock:
                await channel.connect(self_deaf=False, timeout=30, reconnect=True)
        except (discord.ClientException, asyncio.TimeoutError, RuntimeError, discord.HTTPException) as exc:
            self._snooze[guild.id] = time.monotonic() + JOIN_RETRY
            self.activity.add("voice", f"Couldn't join 🔊{channel.name}: {exc or type(exc).__name__}",
                              ok=False, **where(channel), source="voice")
            return False
        self._next_sound.pop(guild.id, None)
        self.activity.add("voice", f"Joined 🔊{channel.name} ({len(humans(channel))} here, "
                          f"connected in {time.monotonic() - started:.1f}s)",
                          **where(channel), source="voice")
        return True

    async def leave(self, guild: discord.Guild, why: str = "") -> None:
        vc = guild.voice_client
        self._next_sound.pop(guild.id, None)
        if vc is None:
            return
        loc = where(vc.channel)
        name = getattr(vc.channel, "name", "voice")
        await vc.disconnect(force=True)
        self.activity.add("voice", f"Left 🔊{name}" + (f" ({why})" if why else ""), **loc, source="voice")

    # -- sounds --------------------------------------------------------------
    async def default_sounds(self) -> list:
        if self._defaults is None:
            try:
                self._defaults = await self.client.fetch_soundboard_default_sounds()
            except discord.HTTPException as exc:
                log.warning("couldn't load Discord's default sounds: %s", exc)
                return []
        return self._defaults

    async def sound_pool(self, guild: discord.Guild, s: dict, *, uploads=True, board=True, defaults=True) -> list:
        """Everything the bot could play in this server, as (key, name, kind, object)."""
        pool = []
        if uploads:
            for item in s["sounds"]:
                if (self.store.uploads_dir / item["value"]).is_file():
                    pool.append((f"upload:{item['id']}", item.get("name") or item["value"], "upload", item))
        if board:
            for snd in guild.soundboard_sounds:
                if snd.available:
                    pool.append((f"board:{snd.id}", snd.name, "board", snd))
        if defaults:
            for snd in await self.default_sounds():
                pool.append((f"default:{snd.id}", snd.name, "default", snd))
        return pool

    async def play_random(self, guild: discord.Guild, s: dict, source: str) -> bool:
        vc = guild.voice_client
        if vc is None or not vc.is_connected() or vc.is_playing():
            return False
        can_board = vc.channel.permissions_for(guild.me).use_soundboard
        pool = await self.sound_pool(guild, s, uploads=s["voice_uploads"],
                                     board=s["voice_soundboard"] and can_board,
                                     defaults=s["voice_default_sounds"] and can_board)
        muted = set(s["voice_muted_sounds"])
        pool = [e for e in pool if e[0] not in muted]
        if not pool:
            self.activity.add("voice", "No sounds to play: upload some, turn on soundboard sounds, "
                              "or switch some sounds back on",
                              ok=False, **where(vc.channel), source=source)
            return False
        return await self.play(guild, random.choice(pool), s, source)

    async def play(self, guild: discord.Guild, entry: tuple, s: dict, source: str) -> bool:
        key, name, kind, obj = entry
        vc = guild.voice_client
        loc = where(vc.channel)
        try:
            if kind == "upload":
                if shutil.which("ffmpeg") is None:
                    raise RuntimeError("ffmpeg isn't installed. Rebuild the image: docker compose build --no-cache")
                if vc.is_playing():
                    vc.stop()
                audio = discord.FFmpegPCMAudio(str(self.store.uploads_dir / obj["value"]))
                started = time.monotonic()

                def done(err, loc=loc, name=name):
                    # Runs on discord.py's audio thread when playback ends; report early stops and errors.
                    secs = time.monotonic() - started
                    if err is not None:
                        msg, ok = f"Playback of {name} failed after {secs:.1f}s: {err}", False
                    elif not vc.is_connected():
                        msg, ok = f"Playback of {name} stopped after {secs:.1f}s: lost the voice connection", False
                    else:
                        return
                    self.client.loop.call_soon_threadsafe(
                        lambda: self.activity.add("voice", msg, ok=ok, **loc, source=source))

                vc.play(discord.PCMVolumeTransformer(audio, volume=max(0, min(200, s["voice_volume"])) / 100),
                        after=done)
                what = f"Played {name}"
            else:
                await vc.channel.send_sound(obj)
                what = f"Played soundboard {name}"
        except (discord.HTTPException, discord.ClientException, RuntimeError, OSError) as exc:
            self.activity.add("voice", f"Couldn't play {name}: {exc}", ok=False, **loc, source=source)
            return False
        self.activity.add("voice", f"{what} in 🔊{vc.channel.name}", **loc, source=source,
                          uses=[("sound", key, name)])
        return True

    # -- dashboard helpers ---------------------------------------------------
    def state(self) -> list[dict]:
        out = []
        for guild in self.client.guilds:
            vc = guild.voice_client
            if vc is None or not vc.is_connected():
                continue
            out.append({"guild_id": str(guild.id), "guild": guild.name, "channel_id": str(vc.channel.id),
                        "channel": vc.channel.name, "people": len(humans(vc.channel)),
                        "playing": vc.is_playing(), "pinned": guild.id in self.pinned})
        return out

    async def list_sounds(self, guild: discord.Guild | None) -> list[dict]:
        """Soundboard sounds the dashboard can offer: the server's own, then Discord's defaults."""
        if guild is None:
            pool = [(f"default:{snd.id}", snd.name, "default", snd) for snd in await self.default_sounds()]
        else:
            pool = await self.sound_pool(guild, self.store.effective(guild.id), uploads=False)
        return [{"key": key, "name": name, "kind": kind, "emoji": str(obj.emoji) if obj.emoji else ""}
                for key, name, kind, obj in pool]

    async def join_channel(self, channel) -> None:
        if not isinstance(channel, discord.VoiceChannel):
            raise ValueError("That isn't a voice channel.")
        guild = channel.guild
        self.pinned[guild.id] = channel.id
        self._snooze.pop(guild.id, None)
        vc = guild.voice_client
        if vc is not None and vc.is_connected():
            if vc.channel != channel:
                await vc.move_to(channel)
            return
        if guild.voice_client is not None:
            raise ValueError("The bot is still connecting to voice. Try again in a few seconds.")
        if not await self.join(channel):
            raise ValueError("Couldn't join that channel. See the activity log.")

    async def leave_guild(self, guild: discord.Guild) -> None:
        self.pinned.pop(guild.id, None)
        self._snooze[guild.id] = time.monotonic() + MANUAL_LEAVE_SNOOZE
        await self.leave(guild, "from the dashboard")

    async def play_now(self, guild: discord.Guild, key: str) -> str:
        """Play a sound now, joining the busiest voice channel first if the bot isn't in one."""
        s = self.store.effective(guild.id)
        vc = guild.voice_client
        if vc is None or not vc.is_connected():
            ch = self.pick_channel(guild, s, min_members=1)
            if ch is None:
                raise ValueError("Nobody is in a voice channel the bot can join in that server.")
            await self.join_channel(ch)
        if key == "random":
            vc = guild.voice_client
            if vc.is_playing():
                vc.stop()
            ok = await self.play_random(guild, s, source="manual")
        else:
            entry = next((e for e in await self.sound_pool(guild, s) if e[0] == key), None)
            if entry is None:
                raise ValueError("That sound isn't available.")
            ok = await self.play(guild, entry, s, source="manual")
        return "played" if ok else "failed (see activity log)"
