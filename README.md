# LarpBot

A self-hosted Discord bot manager. Run any number of bots from one Docker container and control them all from a local web dashboard. Each bot can randomly chime in with text, images, GIFs and reactions, answer when it's pinged, reply to set questions, react when certain people are pinged, and copy a chosen user's reactions. Every setting changes live, with no restarts.

![The LarpBot dashboard with the cobalt accent: live tiles for status, the on/off switch, probabilities, counts, cooldowns and the latest activity, with settings, test buttons, responses and the activity log below](docs/dashboard.png)

## Features

- **Many bots, one container.** Add bots from the dashboard, paste their tokens, and start, stop or restart each one on its own.
- **Random replies, images and reactions** with separate probabilities for each, plus global and per-channel cooldowns.
- **Ping replies.** The bot always answers when it's @mentioned.
- **Questions & answers.** Set trigger phrases with one or more canned answers.
- **Watched pings.** Reply when specific people are @mentioned, but not when they're just replied to.
- **Reaction mirroring.** Copy the reactions of chosen users.
- **Safeguards.** A master on/off switch per bot, a channel allowlist and blocklist, an option to ignore other bots, and bot messages never ping anyone.
- **Dashboard.** A Metro-style tile dashboard that works on desktops, tablets and phones, with built-in test buttons, a live activity log, drag-and-drop image uploads, a server emoji picker and a one-click invite link. Tiles and pages animate in the Windows 8 / Windows Phone style; a **Reduce motion** switch at the bottom of the page turns that off (it defaults to your device's setting). Pick one of six accent colors (cobalt, magenta, emerald, orange, violet or red) and switch on a **pure black background** for OLED screens; the dashboard remembers your choices.
- **Everything persists** in one `data` folder.

Built with Python 3.12, [discord.py](https://github.com/Rapptz/discord.py) and [FastAPI](https://fastapi.tiangolo.com/). The dashboard is plain HTML/CSS/JS with no build step.

## Screenshots

The screenshots use made-up bots and data.

**Magenta accent with the pure black background**

![The dashboard with the magenta accent on a pure black background](docs/dashboard-black.png)

**On a phone** (emerald accent, and orange on pure black)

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
│   ├── web.py           # FastAPI: /api/bots and /api/bots/<id>/... endpoints
│   ├── store.py         # per-bot settings.json (atomic writes)
│   ├── activity.py      # per-bot recent-activity log
│   ├── config.py        # environment variables
│   └── static/          # dashboard UI
├── data/                # created on first run (the Docker volume)
│   ├── larpbot.json     # bot list: names and TOKENS
│   ├── bots/<id>/       # each bot's settings.json and uploads/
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
5. Once its dot is green, click **invite** at the top of the bot's page. The link already includes the permissions LarpBot needs: View Channels, Send Messages, Send Messages in Threads, Embed Links, Attach Files, Read Message History, Add Reactions and Use External Emojis.

Each bot needs its own application and token. LarpBot won't let two bots use the same token.

## Managing bots

The large bot names at the top switch between bots; everything below them belongs to the selected bot. The tiles give a live overview: status, the on/off switch, the three probabilities, how many texts, images, reactions, questions and watched pings it has (tap one to jump to that list), cooldowns and the latest activity. The buttons next to the bot names:

- **start / stop / restart** the bot without touching the others or the container.
- **name & token** renames it, replaces its token (it reconnects with the new one), and sets whether it starts automatically with LarpBot.
- **delete** stops it and moves its folder to `data/deleted/`.

## What each bot can do

- **Random behavior** tile (the on/off tile): the master on/off for the selected bot. Off means it stays connected but does nothing on its own. Manual triggers still work.
- **Probabilities**: the chance, per incoming message, of a text reply, an image or GIF, and a reaction. Each is rolled independently. If text and image both hit, they go out together in one message.
- **Cooldowns**: the global cooldown is the minimum time between any two bot messages anywhere. The per-channel cooldown is the minimum time between bot messages in the same channel. By default reactions ignore cooldowns; tick “Cooldowns also limit reactions” to change that.
- **Ignore other bots**: skips messages from bots and webhooks.
- **Pings & questions**: these always answer instead of rolling the dice. They skip the normal cooldowns and use their own short per-user cooldown (default 5 seconds), but still obey the master switch, the channel lists and “ignore bots”.
  - **When pinged**: an @mention of the bot (or of its role), or a reply to one of its messages with the ping left on, gets a reply. Choose text, image, both, or a random pick of text or image, and optionally a reaction too. If the chosen list is empty, the bot reacts instead.
  - **Questions & answers**: add a question and one or more answers (one per line). When a message matches, the bot replies with one of the answers at random. Matching ignores letter case and punctuation at the ends, so `Who are you??` matches `who are you`. “Contains” finds the question as whole words anywhere in the message (`hi` won't match `this`); “Exact” needs the whole message to be the question. A ping in front, like `@LarpBot who are you`, still matches. When a message matches a question, the question's answer is sent instead of the ping reply. Turn on “Reply with a random line from the text responses list” to skip custom answers and use the bot's text responses instead.
  - **When someone else is pinged**: add a person's user ID and one or more answers. When a message @mentions them, the bot replies with one of the answers at random. Only a typed @mention counts: replying to their message (which pings them automatically) doesn't trigger it, unless the reply also @mentions them in the text. Use `*` as the ID to cover anyone without their own entry. In answers, `{target}` is the pinged person's name and `{user}` is whoever pinged them. The same “random line from the text responses list” switch is here too. Order of priority: a matching question, then a ping of the bot, then a watched ping.
- **Mirror reactions**: paste one or more user IDs (Developer Mode on, then right-click a user → Copy User ID) and turn it on. Whenever one of them reacts to a message, the bot adds the same reaction. With “Remove the bot's reaction when they remove theirs” on (the default), it also takes it back when they do. Mirroring ignores probabilities and cooldowns but obeys the master switch and the channel lists. Custom emoji only work if the bot is in the server that owns them. **Poll votes can't be mirrored**: Discord's API doesn't allow bots to vote in polls.
- **Channels**: paste channel IDs (right-click a channel in Discord → Copy Channel ID; turn on Developer Mode under User Settings → Advanced first). An empty allowlist means every channel the bot can see. The blocklist always wins. Threads follow their parent channel's rules. Once the bot is online, the dropdown lists your channels so you can copy IDs.
- **Text responses**: `{user}` becomes the author's display name and `{channel}` the channel name. Bot messages never ping anyone.
- **Images & GIFs**: add direct links (Tenor/Giphy page links and direct `.gif` links both embed in Discord), or drag in PNG, JPG, GIF or WEBP files up to 10 MB.
- **Reactions**: standard emoji like `😂`, or custom emoji as `<:name:id>` (`<a:name:id>` for animated). When the bot is online, “Server emojis” lists your server's custom emoji; click one to add it.
- **Test now**: pick a channel and force a text, image, both, or a reaction to the latest message, ignoring probabilities and cooldowns.
- **Activity**: the last 200 things the bot did, including failures such as missing permissions. Entries marked `*` came from the dashboard, `@` answered a ping, `?` answered a question, `=` copied a reaction, and `!` replied to a watched ping. This log is kept in memory and resets on restart.

## Where tokens are stored

Tokens you enter are saved in `data/larpbot.json`, in plain text, inside the folder mounted into the container. The dashboard never shows a saved token again, only its last 4 characters. Because of that:

- **Set `DASHBOARD_PASSWORD`.** Without it, anyone who can open the dashboard can control your bots. A yellow banner reminds you while it's empty.
- Treat the `data` folder like a password file: don't share it, commit it, or upload it anywhere. If it leaks, reset the tokens in the Developer Portal.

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
| `MAX_UPLOAD_MB` | `10` | Max size for uploaded images. |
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

## Troubleshooting

- **A bot shows “Message Content Intent is off”**: turn it on in the Developer Portal (Bot → Privileged Gateway Intents), then press **Start**.
- **“Discord rejected the token”**: reset it in the Developer Portal and paste the new one under **name & token**.
- **Port already in use**: something else is using that port. Change `DASHBOARD_PORT` in `.env` and run `docker compose up -d` again.
- **Bot is online but never replies**: check its master switch, that the probabilities aren't 0, that the channel isn't blocked or missing from a non-empty allowlist, and the cooldowns. Use **test now**; failures show in the activity log.
- **Permission errors on `./data` (Linux)**: run `sudo chown -R 1000:1000 data`.

## Contributing

Issues and pull requests are welcome. Please don't include tokens, `.env` files or anything from your `data` folder in issues or commits.

## License

[MIT](LICENSE)
