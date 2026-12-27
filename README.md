# LarpBot

A self-hosted Discord bot manager. Run any number of bots from one Docker container and control them all from a local web dashboard. Each bot can randomly chime in with text, images, GIFs and reactions, answer when it's pinged, reply to set questions, react when certain people are pinged, copy a chosen user's reactions, hang out in voice channels playing sounds, and post new entries from RSS feeds. Every setting changes live, with no restarts.

## Features

- **Many bots, one container.** Add bots from the dashboard, paste their tokens, and start, stop or restart each one on its own.
- **Random replies, images and reactions** with separate probabilities for each, plus global and per-channel cooldowns.
- **Rare responses.** Give each text or image a rarity, so some come up often and others almost never.
- **Real pings (optional).** Let a bot tag whoever it's replying to, or a set person. Off by default.
- **AI replies (optional).** Give each bot a personality and let an AI write its replies, using your own API key (OpenAI, Google Gemini, Anthropic Claude, Groq, OpenRouter or any OpenAI-compatible service) or a local model through Ollama. Off by default.
- **Ping replies.** The bot always answers when it's @mentioned.
- **Questions & answers.** Set trigger phrases with one or more canned answers.
- **Watched pings.** Reply when specific people are @mentioned, but not when they're just replied to.
- **Reaction mirroring.** Copy the reactions of chosen users.
- **Voice channels.** Joins a voice channel when people are in it, plays a random sound every so often (sounds you upload, the server's soundboard, or Discord's built-in sounds), and leaves when they go.
- **RSS relay.** Posts new entries from RSS or Atom feeds (blogs, news, YouTube channels, subreddits) into a channel.
- **Multi-server.** When a bot is in several servers, pick one at the top of the dashboard to give it its own settings; everything else follows the bot-wide defaults.
- **Stats.** The most used replies, images, reactions and sounds, and the busiest channels, over the last 24 hours, 7 days, 30 days or all time.
- **Safeguards.** A master on/off switch per bot, a channel allowlist and blocklist, an option to ignore other bots, and bot messages can't ping anyone unless you allow it (never @everyone or roles).
- **Dashboard.** A Metro-style tile dashboard that works on desktops, tablets and phones, with built-in test buttons, an activity log that survives restarts, drag-and-drop image uploads, a server emoji picker and a one-click invite link. Tiles and pages animate in the Windows 8 / Windows Phone style; a **Reduce motion** switch at the bottom of the page turns that off (it defaults to your device's setting). Pick one of six accent colors (cobalt, magenta, emerald, orange, violet or red) and switch on a **pure black background** for OLED screens; the dashboard remembers your choices.
- **Backup and copy.** Download a bot's whole setup as one file, restore it later, or copy it into a new bot. Tokens and API keys are never included.
- **Everything persists** in one `data` folder.

Built with Python 3.12, [discord.py](https://github.com/Rapptz/discord.py) (with its voice extras and FFmpeg), [feedparser](https://github.com/kurtmckee/feedparser) and [FastAPI](https://fastapi.tiangolo.com/). The dashboard is plain HTML/CSS/JS with no build step.

## Screenshots

The screenshots use made-up bots and data.

**Magenta accent with the pure black background**

![The dashboard with the magenta accent on a pure black background](docs/dashboard-black.png)

**Voice sounds**: uploads and soundboard sounds, each with a switch for the random rotation

![The sounds tab with uploaded sounds, the server's soundboard and Discord's built-in sounds](docs/sounds.png)

**AI replies**: a personality, how often the AI is used, and a box to try it out

<img src="docs/ai.png" alt="The AI replies panel with a pirate personality and a test reply" width="416">

**On a phone** (emerald accent, and orange on pure black with a server picked)

<p>
  <img src="docs/phone-emerald.png" alt="The dashboard on a phone with the emerald accent" width="300">
  &nbsp;
  <img src="docs/phone-black.png" alt="The dashboard on a phone with the orange accent on a pure black background" width="300">
</p>

## Project layout

```
larpbot/
├── app/
│   ├── main.py          # entrypoint: dashboard + every bot in one asyncio loop
│   ├── manager.py       # starts/stops bots, keeps the bot list and tokens
│   ├── bot.py           # one Discord client: replies, images, reactions, pings, Q&A, mirroring
│   ├── ai.py            # AI replies: service connection, prompt, daily limit
│   ├── voice.py         # joins busy voice channels and plays sounds
│   ├── feeds.py         # RSS / Atom relay
│   ├── web.py           # FastAPI: /api/bots and /api/bots/<id>/... endpoints
│   ├── store.py         # per-bot settings.json (atomic writes)
│   ├── backup.py        # writes and reads bot backups (.zip)
│   ├── activity.py      # per-bot activity log and stats (SQLite)
│   ├── config.py        # environment variables
│   └── static/          # dashboard UI
├── data/                # created on first run (the Docker volume)
│   ├── larpbot.json     # bot list: names and TOKENS, plus the AI service and its API KEYS
│   ├── bots/<id>/       # each bot's settings.json, activity.db, feeds_state.json, ai_usage.json and uploads/
│   ├── backups/         # a bot's old setup, saved each time a restore replaces it
│   └── deleted/         # deleted bots are moved here, not erased
├── docs/               # screenshots for this README
├── Dockerfile, docker-entrypoint.sh, docker-compose.yml
├── requirements.txt, .env.example
└── README.md
```

## Quick start

```bash
git clone https://github.com/<your-username>/larpbot.git
cd larpbot
cp .env.example .env            # Windows: copy .env.example .env
# edit .env and set DASHBOARD_PASSWORD
docker compose up -d --build
```

Open **http://localhost:8000**, sign in with `admin` and your password, and click **Add a bot**.

## Adding a new bot

1. In the [Discord Developer Portal](https://discord.com/developers/applications), click **New Application**.
2. Open **Bot**, click **Reset Token**, and copy the token.
3. On the same page, under **Privileged Gateway Intents**, turn on **Message Content Intent**. Without it the bot can't read messages and won't start.
4. In LarpBot, click **+ add bot** next to the bot names, give it a name and paste the token.
5. Once its dot is green, click **invite** at the top of the bot's page. The link already includes the permissions LarpBot needs: View Channels, Send Messages, Send Messages in Threads, Embed Links, Attach Files, Read Message History, Add Reactions, Use External Emojis, and for voice: Connect, Speak, Use Soundboard and Use External Sounds. A bot invited before voice support existed doesn't have the voice permissions yet: open the invite link again (it keeps the bot in the server and just updates its role), or give its role those permissions in Server Settings → Roles.

Each bot needs its own application and token. LarpBot won't let two bots use the same token.

## Managing bots

The large bot names at the top switch between bots; everything below them belongs to the selected bot. The tiles give a live overview: status, the on/off switch, the three probabilities, how many texts, images, reactions, questions and watched pings it has (tap one to jump to that list), cooldowns and the latest activity. The buttons next to the bot names:

- **start / stop / restart** the bot without touching the others or the container.
- **name & token** renames it, replaces its token (it reconnects with the new one), and sets whether it starts automatically with LarpBot.
- **backup & copy** downloads a backup, copies the bot, or restores a backup (see below).
- **delete** stops it and moves its folder to `data/deleted/`.

### Backups and copies

A backup is a `.zip` with the bot's settings, per-server settings, lists, uploaded images and sounds. Tokens and AI API keys are never in it, but everything else you typed is, including server, channel and user IDs and feed addresses, so look it over before you share it. The activity log and stats aren't included: a copy starts at zero, and restoring into a bot keeps the ones it has.

- **Download backup** saves the file to your computer.
- **Make a copy** creates a new bot with the same setup. Give the copy its own token to start it.
- **Restore** replaces the selected bot's setup and keeps its name and token. The setup it had before is saved to `data/backups/` first (the last 5 per bot), and those files can be restored the same way.
- To restore into a new bot, for example on another computer, click **+ add bot** and pick the file there.

If another bot already posts the same RSS feed to the same channel, the copied feed starts out paused so entries don't show up twice.

## Multiple servers

When the selected bot is in two or more servers, a row of server names appears above the tiles.

- **all servers** shows the bot-wide settings. Every server uses these unless you change something for it.
- **Pick a server** and everything you change on the page (probabilities, cooldowns, the on/off switch, pings, channel lists, voice and RSS switches, mirroring) applies to that server only. Settings it overrides get an accent-colored bar, the server's name gets a dot, and **use bot-wide settings** drops its overrides again.
- Picking a server also narrows the channel pickers, server emojis, voice status and activity log to that server, so you don't wade through every server's channels at once.
- The content lists (texts, images, reactions, questions, watched pings and sounds) are shared by every server. RSS feeds belong to the channel they post in.
- The global cooldown counts per server, so a reply in one server doesn't hold the bot back in another.

## Voice channels

Turn on the **voice** tile (or **Join voice channels when people are in them** in the voice panel). Every 15 seconds, and whenever someone joins or leaves a voice channel, the bot checks each server:

- If enough people (not bots; **people needed before it joins**, default 1) are in a voice channel it may use, it joins the busiest one. It stays in its channel while it's still busy, moves if that channel empties, and leaves when nobody's left. It never joins the AFK channel. The voice channel allowlist and blocklist work like the text ones.
- While it's in a channel it plays one random sound every **min to max** seconds (default 60 to 300). The pool can include sounds uploaded in the **sounds** tab (played through FFmpeg at the volume you set), the server's own soundboard (shown in Discord like a normal soundboard click), and Discord's built-in soundboard sounds (off by default). Each source has its own switch.
- **Sounds tab**: drag in MP3, OGG, OPUS, WAV, M4A, FLAC or WEBM files up to 10 MB. **listen** plays one in your browser; **play** plays it in Discord now. The soundboard section below lists the picked server's soundboard and Discord's built-in sounds, with a **play** button for each. If the bot isn't in voice yet, playing something makes it join the busiest voice channel first.
- **Choosing which sounds play**: every sound, uploaded or soundboard, has a switch. Switched off, it's left out of the random picks but can still be played with its **play** button. **all on** / **all off** flip the whole soundboard list at once. Like other settings, these choices can be made per server.
- **join now** puts the bot in a channel you pick, even with voice turned off. It stays until everyone leaves. **leave** makes it leave and not rejoin that server automatically for 10 minutes.

Voice uses discord.py's voice support (PyNaCl, plus `davey` 0.1.x for Discord's end-to-end encrypted voice; 0.2 makes discord.py 2.7.1 silent) and FFmpeg, all included in the Docker image.

## AI replies

1. In the **ai replies** panel, click **set up**, pick a service, paste your API key and click **Save & test**. This connection is shared by all your bots. The suggested model can be changed; after a successful connection the model box suggests the ones your key can use.
2. Turn on **Use AI replies** and describe the bot under **personality**. Each bot has its own, and a server can have its own too.
3. Type something in the box at the bottom and press **try** to see a reply without sending anything to Discord.

- **When it's used**: when someone pings the bot or replies to it with the ping on, and for a share of the random text replies (**random text replies written by AI**; the text reply probability still decides how often the bot speaks). Saved questions keep their set answers, and watched pings keep theirs. AI only answers people, never other bots.
- **What it sees**: the bot's name and personality, up to 15 of its text responses as style examples (can be turned off), the message it's answering, and the last 10 messages in that channel (**earlier messages it reads**, 0 to 50), with the display names of who wrote them. **All of that is sent to the service you picked**, so let your members know, or use a local model.
- **Limits**: each bot stops at its **daily limit** (100 by default, resets at midnight UTC), and replies are cut to **longest reply**. The per-user cooldown and normal cooldowns apply too. Hosted services may charge for each reply, so set a spending limit with the service as well.
- **If the AI fails** or the limit is reached, the bot uses its normal responses and the activity log says why.
- **Pings**: AI replies never ping anyone, even with “Let this bot ping people” on.
- Every personality comes with a few fixed rules: stay short, no slurs, harassment or encouraging self-harm, and don't claim to be human when someone sincerely asks.

**Local models with Ollama**: install [Ollama](https://ollama.com), pull a model (`ollama pull <model>`), pick **Ollama (local)** and enter the model's name. The address `http://host.docker.internal:11434/v1` reaches Ollama on the computer running Docker; without Docker, use `http://localhost:11434/v1`. On Linux, or if Ollama is on another computer, it also has to listen on the network (`OLLAMA_HOST=0.0.0.0`).

**Other services**: anything with an OpenAI-style `/chat/completions` endpoint works through **Other (OpenAI-compatible)** with its base address.

## RSS feeds

In the **rss feeds** tab, paste a feed URL and the channel to post in, and click **Add feed**. The first check only remembers what's already in the feed, so nothing old gets posted; after that, each new entry is posted once, oldest first, up to 5 per check. Feeds are checked every 10 minutes by default (**check each feed every**, at least 5). Each feed can have its own message template using `{title}`, `{link}`, `{author}`, `{summary}` and `{feed}`; the default is the title in bold with the link below. **check now** fetches a feed immediately, **pause** stops one feed, and **Post new feed entries** turns them all off (for the whole bot, or per server). Feed errors, like a 404 or a page that isn't a feed, show under the feed.

Some sources that offer feeds: YouTube (`https://www.youtube.com/feeds/videos.xml?channel_id=<channel id>`), Reddit (`https://www.reddit.com/r/<name>/.rss`), most blogs and news sites, and GitHub releases (`https://github.com/<owner>/<repo>/releases.atom`).

## What each bot can do

- **Random behavior** tile (the on/off tile): the master on/off for the selected bot. Off means it stays connected but does nothing on its own. Manual triggers still work.
- **Probabilities**: the chance, per incoming message, of a text reply, an image or GIF, and a reaction. Each is rolled independently. If text and image both hit, they go out together in one message.
- **Cooldowns**: the global cooldown is the minimum time between any two bot messages in the same server. The per-channel cooldown is the minimum time between bot messages in the same channel. By default reactions ignore cooldowns; tick “Cooldowns also limit reactions” to change that.
- **Ignore other bots**: skips messages from bots and webhooks.
- **Pings & questions**: these always answer instead of rolling the dice. They skip the normal cooldowns and use their own short per-user cooldown (default 5 seconds), but still obey the master switch, the channel lists and “ignore bots”.
  - **When pinged**: an @mention of the bot (or of its role), or a reply to one of its messages with the ping left on, gets a reply. Choose text, image, both, or a random pick of text or image, and optionally a reaction too. If the chosen list is empty, the bot reacts instead.
  - **Questions & answers**: add a question and one or more answers (one per line). When a message matches, the bot replies with one of the answers at random. Matching ignores letter case and punctuation at the ends, so `Who are you??` matches `who are you`. “Contains” finds the question as whole words anywhere in the message (`hi` won't match `this`); “Exact” needs the whole message to be the question. A ping in front, like `@LarpBot who are you`, still matches. When a message matches a question, the question's answer is sent instead of the ping reply. Turn on “Reply with a random line from the text responses list” to skip custom answers and use the bot's text responses instead.
  - **When someone else is pinged**: add a person's user ID and one or more answers. When a message @mentions them, the bot replies with one of the answers at random. Only a typed @mention counts: replying to their message (which pings them automatically) doesn't trigger it, unless the reply also @mentions them in the text. Use `*` as the ID to cover anyone without their own entry. In answers, `{target}` is the pinged person's name and `{user}` is whoever pinged them (`{mention}` tags them). The same “random line from the text responses list” switch is here too. Order of priority: a matching question, then a ping of the bot, then a watched ping.
- **Mirror reactions**: paste one or more user IDs (Developer Mode on, then right-click a user → Copy User ID) and turn it on. Whenever one of them reacts to a message, the bot adds the same reaction. With “Remove the bot's reaction when they remove theirs” on (the default), it also takes it back when they do. Mirroring ignores probabilities and cooldowns but obeys the master switch and the channel lists. Custom emoji only work if the bot is in the server that owns them. **Poll votes can't be mirrored**: Discord's API doesn't allow bots to vote in polls.
- **Channels**: paste channel IDs (right-click a channel in Discord → Copy Channel ID; turn on Developer Mode under User Settings → Advanced first). An empty allowlist means every channel the bot can see. The blocklist always wins. Threads follow their parent channel's rules. Once the bot is online, the dropdown lists your channels so you can copy IDs.
- **Text responses**: `{user}` becomes the author's display name and `{channel}` the channel name. `{mention}` tags the author. The menu under each response sets its rarity (see below).
- **Rarity**: every text and image is **normal** until you change it. **Often** comes up 3 times as much as a normal one, **uncommon** about a third as much, **rare** a tenth and **very rare** a hundredth. The menu shows the resulting share of picks. It decides *which* text or image gets sent; how often the bot speaks at all is still set by the probabilities. It also applies when questions and watched pings use the text responses list.
- **Let this bot ping people** (in “pings & questions”, off by default, can be set per server): when on, `{mention}` and `<@user ID>` in text responses and answers really notify that person. When off they show up as a name but notify nobody. The bot can only ping people tagged in the response you wrote, so a member can't make it ping others by putting a tag in their nickname. @everyone, @here and roles are never pinged, and RSS posts never ping. **Test now** isn't replying to anyone, so there `{user}` and `{mention}` are sent as written; `<@user ID>` does ping.
- **Images & GIFs**: add direct links (Tenor/Giphy page links and direct `.gif` links both embed in Discord), or drag in PNG, JPG, GIF or WEBP files up to 10 MB.
- **Reactions**: standard emoji like `😂`, or custom emoji as `<:name:id>` (`<a:name:id>` for animated). When the bot is online, “Server emojis” lists your server's custom emoji; click one to add it.
- **Test now**: pick a channel from the dropdown (grouped by server, or just the picked server's channels) and force a text, image, both, or a reaction to the latest message, ignoring probabilities and cooldowns.
- **Stats**: how much the bot did in the period you pick, its most used replies (text responses and the answers to questions and watched pings), images, reactions and sounds, and the busiest channels, meaning where the bot did the most. Pick a server at the top to see only that server. Replies are counted as you wrote them, so `{user}` stays `{user}`, and editing a reply starts a new count. AI replies are different every time, so they only count towards the totals. Things you trigger from the dashboard count; failures don't. **reset** sets everything back to zero.
- **Activity**: what the bot did, including failures such as missing permissions. Entries marked `*` came from the dashboard, `@` answered a ping, `?` answered a question, `=` copied a reaction, and `!` replied to a watched ping. The newest 200 are shown, and **show older** loads more. The last 10,000 are kept per bot, in `activity.db` in the bot's folder, and survive restarts. **clear** empties the log but keeps the stats. The log includes display names and the start of the bot's own messages.

## Where tokens are stored

Tokens you enter are saved in `data/larpbot.json`, in plain text, inside the folder mounted into the container. The dashboard never shows a saved token again, only its last 4 characters. Because of that:

- **Set `DASHBOARD_PASSWORD`.** Without it, anyone who can open the dashboard can control your bots. A yellow banner reminds you while it's empty.
- AI API keys are saved in the same file and shown the same way. A key is only sent to the service it was entered for, and changing a custom address forgets its key.
- Treat the `data` folder like a password file: don't share it, commit it, or upload it anywhere. If it leaks, reset the tokens in the Developer Portal and replace your AI API keys.

## Opening the dashboard on your network

By default only this computer can open the dashboard. To reach it from other devices:

1. Make sure `DASHBOARD_PASSWORD` is set in `.env`.
2. In `docker-compose.yml`, change the `ports` line to `"${DASHBOARD_PORT:-8000}:${DASHBOARD_PORT:-8000}"`.
3. Run `docker compose up -d`, then open `http://<this PC's IP>:8000`. Find the IP with `ipconfig`. Allow the port in Windows Firewall if needed.

The password travels over plain HTTP, which is fine at home but not across the internet.

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `DASHBOARD_PORT` | `8000` | Dashboard port, inside and outside the container. |
| `DASHBOARD_USER` / `DASHBOARD_PASSWORD` | `admin` / (empty) | Dashboard login. Set a password. |
| `DATA_DIR` | `/data` | Where the bot list, settings and uploads live. |
| `MAX_UPLOAD_MB` | `10` | Max size for uploaded images and sounds. |
| `LOG_LEVEL` | `INFO` | Python log level. |

Bot tokens no longer go in `.env`; they're managed in the dashboard.

## Running without Docker

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: . .venv/bin/activate
pip install -r requirements.txt
set DASHBOARD_PASSWORD=something  # macOS/Linux: export DASHBOARD_PASSWORD=something
python -m app.main               # data goes to ./data
```

Uploaded sounds need [FFmpeg](https://ffmpeg.org/download.html) on your `PATH` (Windows: `winget install ffmpeg`).

## Troubleshooting

- **A bot shows “Message Content Intent is off”**: turn it on in the Developer Portal (Bot → Privileged Gateway Intents), then press **Start**.
- **“Discord rejected the token”**: reset it in the Developer Portal and paste the new one under **name & token**.
- **Port already in use**: something else is using that port. Change `DASHBOARD_PORT` in `.env` and run `docker compose up -d` again.
- **Bot is online but never replies**: check its master switch, that the probabilities aren't 0, that the channel isn't blocked or missing from a non-empty allowlist, and the cooldowns. Use **test now**; failures show in the activity log.
- **The bot won't join voice, or sounds fail**: check the activity log. Usually the bot is missing Connect, Speak or Use Soundboard in that channel (re-open the **invite** link to add them), or the channel is full. Soundboard sounds also need the server to have soundboard sounds, and Discord's built-in sounds need their switch on.
- **AI replies don't work**: click **change** in the ai replies panel and **Save & test** to see the service's error. The activity log shows why a reply fell back to the normal responses.
- **A feed shows an error**: open the feed URL in a browser. It should show XML, not a normal web page. Some sites block unknown clients; try the site's other feed link if it has one.
- **Permission errors on `./data` (Linux)**: run `sudo chown -R 1000:1000 data`.

## Contributing

Issues and pull requests are welcome. Please don't include tokens, `.env` files or anything from your `data` folder in issues or commits.

## License

[MIT](LICENSE)
