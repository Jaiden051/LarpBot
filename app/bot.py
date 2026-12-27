"""The Discord side of LarpBot (one instance per bot): random replies, images and reactions."""
import contextlib
import logging
import random
import re
import time

import discord

from .activity import ActivityLog, where
from .ai import AIError, AIResponder
from .feeds import FeedRelay
from .store import Store
from .voice import VoiceAutopilot

log = logging.getLogger("larpbot.bot")


def roll(chance: float) -> bool:
    """True with `chance` percent probability (0-100)."""
    return chance > 0 and random.random() * 100 < chance


def normalize(text: str) -> str:
    """Lowercase, collapse whitespace, drop surrounding punctuation and curly quotes."""
    text = text.replace("\u2019", "'").replace("\u2018", "'").lower()
    return " ".join(text.split()).strip(" ?!.,;:~")


def qa_matches(item: dict, content: str) -> bool:
    q = normalize(item["question"])
    if not q:
        return False
    if item.get("match") == "exact":
        return content == q
    return re.search(r"(?<!\w)" + re.escape(q) + r"(?!\w)", content) is not None


def pick_weighted(items: list[dict]) -> dict:
    """A random text or image. An item with weight 0.1 comes up a tenth as often as one with weight 1."""
    return random.choices(items, weights=[i.get("weight", 1) for i in items])[0]


def pick_answer(item: dict, s: dict) -> str | None:
    """A random answer for a Q&A or watch entry: its own answers, or the text responses list."""
    if item.get("use_texts"):
        return pick_weighted(s["texts"])["text"] if s["texts"] else None
    pool = item.get("answers") or []
    return random.choice(pool) if pool else None


def fill(template: str, s: dict, channel, author=None, target=None) -> tuple[str, discord.AllowedMentions]:
    """Fill in a response's placeholders, and work out who it may ping.

    Only people the response itself tags can be pinged: {mention}, or <@user id> written in it. Tags that
    arrive through a filled-in name (someone nicknamed "<@123...>") don't count, nor do @everyone and roles.
    """
    values = {"{channel}": getattr(channel, "name", "")}
    if author is not None:
        values["{user}"] = author.display_name
        values["{mention}"] = f"<@{author.id}>"
    if target is not None:
        values["{target}"] = target.display_name
    ids: list[int] = []
    if s["allow_pings"]:
        ids = [int(i) for i in re.findall(r"<@!?(\d{15,22})>", template)]
        if author is not None and "{mention}" in template:
            ids.append(author.id)
        ids = list(dict.fromkeys(ids))[:100]  # Discord accepts at most 100
    text = re.sub(r"\{(?:user|mention|channel|target)\}", lambda m: values.get(m[0], m[0]), template)
    return text, discord.AllowedMentions(everyone=False, roles=False, replied_user=False,
                                         users=[discord.Object(i) for i in ids])


class LarpBot(discord.Client):
    def __init__(self, store: Store, activity: ActivityLog, ai: AIResponder):
        intents = discord.Intents.default()
        intents.message_content = True  # privileged: enable in the Developer Portal
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.store = store
        self.activity_log = activity
        self.ai = ai
        self._ai_problem = ("", 0.0)               # last AI failure logged, and when
        self.status_text = "starting"
        self.last_error: str | None = None
        self._last_global: dict[int, float] = {}   # per server
        self._last_channel: dict[int, float] = {}
        self._last_mention: dict[int, float] = {}
        self.voice = VoiceAutopilot(self)
        self.feeds = FeedRelay(self)

    async def setup_hook(self) -> None:
        self.voice.start()
        self.feeds.start()

    async def close(self) -> None:
        await self.voice.stop()
        await self.feeds.stop()
        await super().close()

    # -- lifecycle ---------------------------------------------------------
    async def on_ready(self):
        self.status_text = "online"
        self.last_error = None
        msg = f"Logged in as {self.user} in {len(self.guilds)} server(s)"
        log.info(msg)
        self.activity_log.add("system", msg, source="system")

    async def on_disconnect(self):
        if self.status_text == "online":
            self.status_text = "reconnecting"

    async def on_resumed(self):
        self.status_text = "online"

    async def on_voice_state_update(self, member, before, after):
        # React quickly when people join or leave instead of waiting for the next check.
        if before.channel != after.channel and not member.bot:
            self.voice.poke()

    # -- rules -------------------------------------------------------------
    @staticmethod
    def channel_allowed(settings: dict, channel) -> bool:
        ids = {str(channel.id)}
        parent_id = getattr(channel, "parent_id", None)  # threads inherit parent rules
        if parent_id:
            ids.add(str(parent_id))
        if ids & set(settings["blocked_channels"]):
            return False
        allowed = settings["allowed_channels"]
        return not allowed or bool(ids & set(allowed))

    def cooldown_remaining(self, settings: dict, guild_id: int, channel_id: int) -> float:
        now = time.monotonic()
        g = settings["global_cooldown"] - (now - self._last_global.get(guild_id, float("-inf")))
        c = settings["channel_cooldown"] - (now - self._last_channel.get(channel_id, float("-inf")))
        return max(0.0, g, c)

    def mark_cooldown(self, guild_id: int, channel_id: int) -> None:
        now = time.monotonic()
        self._last_global[guild_id] = now
        self._last_channel[channel_id] = now

    # -- events ------------------------------------------------------------
    async def on_message(self, message: discord.Message):
        if self.user is None or message.author.id == self.user.id:
            return
        if message.guild is None:  # ignore DMs
            return
        s = self.store.effective(message.guild.id)
        if not s["enabled"]:
            return
        if s["ignore_bots"] and (message.author.bot or message.webhook_id):
            return
        if not self.channel_allowed(s, message.channel):
            return

        if s["qa_enabled"] and s["qa"]:
            item = self.find_qa(s, message)
            if item is not None:
                await self.answer_question(message, s, item)
                return

        if s["mention_enabled"] and self.is_mentioned(message):
            await self.handle_mention(message, s)
            return

        if s["watch_enabled"] and s["watches"]:
            hit = self.find_watch(s, message)
            if hit is not None:
                await self.answer_watch(message, s, *hit)
                return

        cid = message.channel.id
        gid = message.guild.id
        cooldown_ok = self.cooldown_remaining(s, gid, cid) == 0
        acted = False

        if s["reactions"] and roll(s["reaction_chance"]) and (cooldown_ok or not s["cooldown_reactions"]):
            if await self.do_reaction(message, s, source="random") and s["cooldown_reactions"]:
                acted = True

        ai_share = s["ai_random_share"] if self.ai_may_answer(message, s) else 0
        want_text = bool(s["texts"] or ai_share) and roll(s["text_chance"])
        want_image = bool(s["images"]) and roll(s["image_chance"])
        if (want_text or want_image) and cooldown_ok:
            body = None
            if want_text and roll(ai_share):
                self.mark_cooldown(gid, cid)  # now, so nothing else goes out while the AI is writing
                body = await self.ai_text(message, s)
            want_text = want_text and bool(body or s["texts"])
            if (want_text or want_image) and await self.do_send(
                    message.channel, s, text=want_text, image=want_image, trigger=message, source="random",
                    ai_body=body):
                acted = True

        if acted:
            self.mark_cooldown(gid, cid)

    def is_mentioned(self, message: discord.Message) -> bool:
        """True for a direct @mention of the bot or a reply-ping to one of its messages."""
        if self.user in message.mentions:
            return True
        me = message.guild.me if message.guild else None
        bot_role = me and next((r for r in me.roles if r.is_bot_managed()), None)
        return bool(bot_role and bot_role in message.role_mentions)

    def direct_cooldown_ok(self, s: dict, uid: int) -> bool:
        return time.monotonic() - self._last_mention.get(uid, float("-inf")) >= s["direct_cooldown"]

    def find_qa(self, s: dict, message: discord.Message) -> dict | None:
        content = message.content
        if self.user is not None:  # "@Bot who are you" should still match "who are you"
            content = re.sub(rf"<@!?{self.user.id}>", " ", content)
        content = normalize(content)
        if not content:
            return None
        return next((item for item in s["qa"] if qa_matches(item, content)), None)

    async def answer_question(self, message: discord.Message, s: dict, item: dict) -> None:
        """Q&A answers skip probabilities and normal cooldowns, but keep a per-user cooldown."""
        uid = message.author.id
        if not self.direct_cooldown_ok(s, uid):
            return
        template = pick_answer(item, s)
        if template is None:
            return
        answer, pings = fill(template, s, message.channel, message.author)
        loc = where(message.channel)
        try:
            await message.reply(answer, mention_author=False, allowed_mentions=pings)
            self._last_mention[uid] = time.monotonic()
            self.activity_log.add("answer", f'Answered "{item["question"][:60]}" with "{answer[:80]}"',
                                  **loc, source="qa", uses=[("reply", template, template)])
        except discord.HTTPException as exc:
            self.activity_log.add("answer", f"Failed to answer: {exc}", ok=False,
                                  **loc, source="qa")

    def find_watch(self, s: dict, message: discord.Message):
        """First (watch, pinged user) pair where a watched user is @mentioned. Specific IDs beat '*'.

        Only explicit <@id> mentions in the text count: the automatic ping Discord adds when you
        reply to someone's message is ignored, unless the reply also @mentions them in the text.
        """
        explicit = set(message.raw_mentions)
        targets = [u for u in message.mentions
                   if u.id in explicit and u.id != message.author.id
                   and (self.user is None or u.id != self.user.id)]
        for wildcard in (False, True):
            for item in s["watches"]:
                if (item["user_id"] == "*") != wildcard:
                    continue
                for u in targets:
                    if wildcard or str(u.id) == item["user_id"]:
                        return item, u
        return None

    async def answer_watch(self, message: discord.Message, s: dict, item: dict, target) -> None:
        uid = message.author.id
        if not self.direct_cooldown_ok(s, uid):
            return
        template = pick_answer(item, s)
        if template is None:
            return
        answer, pings = fill(template, s, message.channel, message.author, target)
        loc = where(message.channel)
        try:
            await message.reply(answer, mention_author=False, allowed_mentions=pings)
            self._last_mention[uid] = time.monotonic()
            self.activity_log.add("watch", f'{target.display_name} was pinged: "{answer[:80]}"',
                                  **loc, source="watch", uses=[("reply", template, template)])
        except discord.HTTPException as exc:
            self.activity_log.add("watch", f"Failed to reply to ping of {target.display_name}: {exc}",
                                  ok=False, **loc, source="watch")

    async def handle_mention(self, message: discord.Message, s: dict) -> None:
        """Mentions skip the probability rolls and normal cooldowns, but keep a per-user cooldown."""
        uid = message.author.id
        now = time.monotonic()
        if not self.direct_cooldown_ok(s, uid):
            return
        if s["ai_mentions"] and self.ai_may_answer(message, s):
            self._last_mention[uid] = now  # now, so more pings don't pile up while the AI is writing
            with contextlib.suppress(discord.HTTPException):
                await message.channel.typing()
            body = await self.ai_text(message, s)
            if body:
                if s["mention_react"] and s["reactions"]:
                    await self.do_reaction(message, s, source="mention")
                await self.do_send(message.channel, s, text=True, image=False, trigger=message,
                                   source="mention", reply=True, ai_body=body)
                return
        action = s["mention_action"]
        if action == "random":
            options = [k for k in ("text", "image") if s[k + "s"]]
            action = random.choice(options) if options else "none"
        want_text = action in ("text", "both") and bool(s["texts"])
        want_image = action in ("image", "both") and bool(s["images"])
        acted = False
        if s["mention_react"] and s["reactions"]:
            acted = await self.do_reaction(message, s, source="mention") or acted
        if want_text or want_image:
            acted = await self.do_send(message.channel, s, text=want_text, image=want_image,
                                       trigger=message, source="mention", reply=True) or acted
        elif not acted and s["reactions"]:
            # Nothing to send for the chosen action: fall back to a reaction so the ping isn't ignored.
            acted = await self.do_reaction(message, s, source="mention")
        if acted:
            self._last_mention[uid] = now

    # -- AI ----------------------------------------------------------------
    @staticmethod
    def ai_may_answer(message: discord.Message, s: dict) -> bool:
        """AI only answers people, so two bots can't keep each other talking on your bill."""
        return s["ai_enabled"] and not message.author.bot and not message.webhook_id

    async def ai_text(self, message: discord.Message, s: dict) -> str | None:
        """An AI reply to this message, or None if there isn't one and a normal response should go out."""
        me = message.guild.me if message.guild else None
        try:
            text = await self.ai.reply(s, me.display_name if me else self.user.name,
                                       await self.ai_turns(message, s["ai_context"]))
            self._ai_problem = ("", 0.0)
            return text
        except AIError as exc:
            # Log a repeating problem every 10 minutes instead of on every message.
            last, when = self._ai_problem
            if str(exc) != last or time.monotonic() - when > 600:
                self._ai_problem = (str(exc), time.monotonic())
                self.activity_log.add("ai", f"No AI reply, using the normal responses. {exc}", ok=False,
                                      **where(message.channel), source="ai")
            return None

    async def ai_turns(self, message: discord.Message, limit: int) -> list[tuple[str | None, str]]:
        """The recent chat, oldest first, ending with the message to answer."""
        history: list[discord.Message] = []
        if limit:
            with contextlib.suppress(discord.HTTPException):  # e.g. no Read Message History permission
                history = [m async for m in message.channel.history(limit=limit, before=message)]
                history.reverse()
            replied_to = message.reference and message.reference.resolved
            if isinstance(replied_to, discord.Message) and all(m.id != replied_to.id for m in history):
                history.insert(0, replied_to)
        turns = []
        for m in [*history, message]:
            text = m.clean_content.strip()[:2000 if m is message else 500]
            if m.attachments:
                text = f"{text} [sent a file]".strip()
            if text or m is message:
                turns.append((None if m.author.id == self.user.id else m.author.display_name, text or "[no text]"))
        return turns

    # -- reaction mirroring ------------------------------------------------
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        await self.mirror_reaction(payload, add=True)

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        await self.mirror_reaction(payload, add=False)

    async def mirror_reaction(self, payload: discord.RawReactionActionEvent, *, add: bool) -> None:
        """Copy reactions added (and optionally removed) by the configured users."""
        if payload.guild_id is None or self.user is None or payload.user_id == self.user.id:
            return
        s = self.store.effective(payload.guild_id)
        if not (s["enabled"] and s["mirror_enabled"]) or str(payload.user_id) not in s["mirror_user_ids"]:
            return
        if not add and not s["mirror_removals"]:
            return
        channel = self.get_channel(payload.channel_id)
        if channel is None:
            guild = self.get_guild(payload.guild_id)
            channel = guild and guild.get_thread(payload.channel_id)
        if channel is None:
            channel = self.get_partial_messageable(payload.channel_id, guild_id=payload.guild_id)
        if not self.channel_allowed(s, channel):
            return
        guild = self.get_guild(payload.guild_id)
        member = payload.member or (guild and guild.get_member(payload.user_id))
        who = member.display_name if member else str(payload.user_id)
        loc = {**where(channel), "guild_id": str(payload.guild_id)}
        loc["guild"] = loc["guild"] or (guild.name if guild else "")
        message = channel.get_partial_message(payload.message_id)
        try:
            if add:
                await message.add_reaction(payload.emoji)
            else:
                await message.remove_reaction(payload.emoji, discord.Object(id=self.user.id))
            verb = "Copied" if add else "Removed"
            self.activity_log.add("mirror", f"{verb} {payload.emoji} after {who}",
                                  **loc, source="mirror", uses=[] if add else None)
        except discord.HTTPException as exc:
            self.activity_log.add("mirror", f"Couldn't mirror {payload.emoji} from {who}: {exc}", ok=False,
                                  **loc, source="mirror")

    # -- actions -----------------------------------------------------------
    async def do_reaction(self, message: discord.Message, s: dict, source: str) -> bool:
        item = random.choice(s["reactions"])
        loc = where(message.channel)
        try:
            await message.add_reaction(discord.PartialEmoji.from_str(item["emoji"].strip()))
            self.activity_log.add("reaction", f"Reacted {item['emoji']} to {message.author.display_name}",
                              **loc, source=source, uses=[("reaction", item["emoji"].strip(), "")])
            return True
        except discord.HTTPException as exc:
            self.activity_log.add("reaction", f"Failed to react {item['emoji']}: {exc}", ok=False,
                              **loc, source=source)
            return False

    async def do_send(self, channel, s: dict, *, text: bool, image: bool,
                      trigger: discord.Message | None = None, source: str = "random",
                      reply: bool = False, ai_body: str | None = None) -> bool:
        """Send a text and/or an image. ai_body is a text the AI wrote: it's sent as is and never pings anyone."""
        parts: list[str] = []
        pings = discord.AllowedMentions.none()
        file = None
        summary: list[str] = []
        uses: list[tuple[str, str, str]] = []
        kind = "image" if image else "text"

        if text and ai_body:
            kind = "ai"
            parts.append(ai_body)
            summary.append(f'"{ai_body[:80]}"')
        elif text and s["texts"]:
            template = pick_weighted(s["texts"])["text"]
            body, pings = fill(template, s, channel, trigger.author if trigger else None)
            parts.append(body)
            uses.append(("reply", template, template))
            summary.append(f'"{body[:80]}"')
        if image and s["images"]:
            item = pick_weighted(s["images"])
            if item["kind"] == "url":
                parts.append(item["value"])
                uses.append(("image", item["value"], ""))
                summary.append(item["value"][:80])
            else:
                path = self.store.uploads_dir / item["value"]
                if path.is_file():
                    file = discord.File(path, filename=item.get("name") or item["value"])
                    summary.append(f"upload {item.get('name') or item['value']}")
                    uses.append(("image", f"upload:{item['id']}", item.get("name") or item["value"]))
                else:
                    summary.append(f"missing upload {item['value']}")

        loc = where(channel)
        if not parts and file is None:
            self.activity_log.add(kind, "Nothing to send (" + ", ".join(summary or ["empty list"]) + ")",
                              ok=False, **loc, source=source)
            return False
        try:
            kwargs = {"content": "\n".join(parts) or None, "allowed_mentions": pings}
            if file is not None:
                kwargs["file"] = file
            if trigger is not None and (reply or s.get("reply_to_message")):
                await trigger.reply(mention_author=False, **kwargs)
            else:
                await channel.send(**kwargs)
            self.activity_log.add(kind, "Sent " + " + ".join(summary), **loc, source=source, uses=uses)
            return True
        except discord.HTTPException as exc:
            self.activity_log.add(kind, f"Failed to send: {exc}", ok=False, **loc, source=source)
            return False

    # -- dashboard helpers -------------------------------------------------
    async def resolve_channel(self, channel_id: int):
        channel = self.get_channel(channel_id)
        if channel is None:
            channel = await self.fetch_channel(channel_id)
        return channel

    async def trigger(self, channel_id: int, action: str) -> str:
        """Force an action now, ignoring probabilities and cooldowns."""
        channel = await self.resolve_channel(channel_id)
        guild = getattr(channel, "guild", None)
        s = self.store.effective(guild.id if guild else None)
        if action in ("text", "image", "both"):
            lst = {"text": ["texts"], "image": ["images"], "both": ["texts", "images"]}[action]
            if not any(s[k] for k in lst):
                raise ValueError(f"The {' / '.join(lst)} list is empty.")
            ok = await self.do_send(channel, s, text=action in ("text", "both"),
                                    image=action in ("image", "both"), source="manual")
            return "sent" if ok else "failed (see activity log)"
        if action == "reaction":
            if not s["reactions"]:
                raise ValueError("The reactions list is empty.")
            last = None
            async for m in channel.history(limit=1):
                last = m
            if last is None:
                raise ValueError("That channel has no messages to react to.")
            ok = await self.do_reaction(last, s, source="manual")
            return "reacted" if ok else "failed (see activity log)"
        raise ValueError(f"Unknown action {action!r}")

    def list_guilds(self) -> list[dict]:
        return [{"id": str(g.id), "name": g.name, "icon": str(g.icon.url) if g.icon else None,
                 "members": g.member_count}
                for g in sorted(self.guilds, key=lambda g: g.name.lower())]

    def list_channels(self) -> list[dict]:
        out = []
        for g in self.guilds:
            for c in g.text_channels:
                out.append({"id": str(c.id), "name": c.name, "guild": g.name, "guild_id": str(g.id),
                            "kind": "text"})
            for c in g.voice_channels:
                out.append({"id": str(c.id), "name": c.name, "guild": g.name, "guild_id": str(g.id),
                            "kind": "voice"})
        return out

    def list_emojis(self) -> list[dict]:
        out = []
        for g in self.guilds:
            for e in g.emojis:
                out.append({"id": str(e.id), "name": e.name, "animated": e.animated,
                            "guild": g.name, "guild_id": str(g.id), "value": str(e), "url": str(e.url)})
        return out
