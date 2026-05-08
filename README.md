# 🤖 Chief of Staff — Personal AI Assistant for Telegram

A self-hosted, single-user AI assistant that lives in Telegram and acts as your personal chief of staff. Built on Claude (Anthropic), it manages tasks, triages Gmail, preps you for meetings, and remembers everything — all controlled through plain-language messages and inline confirmation buttons.

> **Stack:** Python 3.11 · python-telegram-bot · Anthropic SDK · SQLAlchemy + SQLite · APScheduler · Docker

---

## ✨ Features

### 🧠 Conversation Memory
Remembers facts about you and maintains recent message history across sessions. Context persists in SQLite so nothing is lost between restarts.

### 📧 Gmail Triage
Runs on a configurable hourly schedule. Automatically classifies emails by priority (urgent, reply-needed, newsletter, FYI) and pre-drafts replies in your own writing voice — synthesised with Claude Opus from your past email history.

### 📬 Reply Zero Tracking
Tracks two queues: emails you owe replies to, and emails waiting on someone else. Ask for a summary anytime with `/followups` or let it surface them proactively.

### 📅 Meeting Prep Briefs
Sends a Telegram message 15 minutes before each calendar event with relevant context — who's attending, recent email threads, and notes from your last interaction with those contacts.

### 🔒 Inline Confirmation Buttons
Any action that sends, creates, or deletes something requires a tap-to-confirm in Telegram before it fires. Nothing happens automatically without your approval.

### 👥 Contact Memory (Lightweight CRM)
Remembers people across conversations. Auto-updated from email and calendar activity — so it knows who you last talked to, about what, and when.

### 🍎 Apple Reminders Mirror *(optional)*
Syncs reminders to iCloud via CalDAV. Tasks created in Telegram show up on your iPhone, Mac, and Apple Watch automatically.

### 🎙️ Voice & Media Support
Send voice messages and get voice replies. Transcription via `faster-whisper`, TTS via `piper-tts`. Also accepts photos (whiteboard, documents) and PDFs — Claude reasons about them natively.

### 🔍 Web Search *(optional)*
Toggle with `/websearch on` — uses Anthropic's native web search for current events, weather, prices, and anything time-sensitive.

### 💰 Daily Spend Cap
Configurable ceiling on Anthropic API cost. Background jobs pause when exceeded; your chat still goes through, with a warning.

### ⚡ Multi-Model Architecture

| Model | Used For |
|-------|----------|
| Claude Sonnet | Everyday replies and task management |
| Claude Opus | Weekly reviews, writing-voice synthesis |
| Claude Haiku | Background jobs (email classification, scheduling) |

---

## 🏗️ Architecture

```
Telegram ──► Bot Handler (python-telegram-bot)
                │
                ▼
         Claude Tool Use (Anthropic SDK)
         30 registered tools
                │
        ┌───────┴────────────┐
        │                    │
    SQLite DB           APScheduler
    (memory,            (hourly Gmail triage,
     contacts,           meeting briefs,
     tasks,              weekly review,
     emails)             nightly backup)
        │
    ┌───┴──────────────┐
    │                  │
  Gmail API     Google Calendar API
  (read/label/  (event fetch,
   draft/send)   CalDAV sync)
```

---

## 🚀 Getting Started

### Prerequisites

- Python 3.11+
- A Telegram bot token (from [@BotFather](https://t.me/BotFather))
- An Anthropic API key (from [console.anthropic.com](https://console.anthropic.com/))
- Your Telegram user ID (from [@userinfobot](https://t.me/userinfobot))

### 1. Clone and install

```bash
git clone https://github.com/RonVais25/chief-of-staff-bot
cd chief-of-staff-bot
python -m venv .venv && source .venv/bin/activate
pip install -e .
```

### 2. Configure

```bash
cp .env.example .env
# Edit .env — at minimum set TELEGRAM_TOKEN, ANTHROPIC_API_KEY, ALLOWED_USER_IDS
```

### 3. Run

```bash
python -m assistant.main
```

Send `/start` in Telegram to verify the bot responds.

---

## ⚙️ BotFather Setup

1. Open Telegram → search **@BotFather** → `/newbot`
2. Choose a name and username (must end in `bot`)
3. Copy the token into `TELEGRAM_TOKEN` in `.env`

---

## 🔑 Google OAuth Setup (Calendar + Gmail)

One `credentials.json` covers both Calendar and Gmail — request all scopes at once so you only authorise once.

1. Go to [Google Cloud Console](https://console.cloud.google.com/) → create a project
2. Enable **Google Calendar API** and **Gmail API**
3. Create an **OAuth 2.0 Desktop Client** credential → download as `credentials.json`
4. Set in `.env`:
   ```
   GOOGLE_CREDENTIALS_PATH=credentials.json
   ENABLE_CALENDAR=true
   ENABLE_GMAIL=true
   ```
5. On first run the bot prints an auth URL — open it, authorise, paste the code back

Required scopes (authorised automatically during the OAuth flow):
- `calendar.events`, `calendar.readonly`
- `gmail.modify`, `gmail.send`, `gmail.readonly`

---

## 🍎 Apple Reminders *(optional)*

Mirror bot-created reminders into iCloud so they appear natively on iPhone / Mac / Apple Watch.

1. Go to [appleid.apple.com](https://appleid.apple.com) → **Sign-In and Security** → **App-Specific Passwords**
2. Click **+** → name it "Telegram Assistant" → copy the `xxxx-xxxx-xxxx-xxxx` password
3. Set in `.env`:
   ```
   ENABLE_APPLE_REMINDERS=true
   APPLE_ID=you@icloud.com
   APPLE_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
   DEFAULT_REMINDER_LIST=Reminders
   ```

---

## 🌐 Web Search *(optional)*

```
ENABLE_WEB_SEARCH=true   # uses Anthropic native web_search, billed per query
```

Toggle at runtime: `/websearch on` or `/websearch off`

---

## 🚢 Deployment

### Docker Compose *(easiest)*

```bash
cp .env.example .env  # fill in your values
docker compose up -d
```

Credentials files (`credentials.json`, `token.json`) are bind-mounted automatically — see `docker-compose.yml`.

### Railway

```bash
railway up
```

Set all env vars under **Variables** in the Railway dashboard. A `railway.toml` is included.

### macOS (run on login, auto-restart)

Copy the LaunchAgent plist to start the bot automatically when you log in:

```bash
cp deploy/com.yourname.telegram-assistant.plist ~/Library/LaunchAgents/
# Edit the plist: update the python path and working directory
launchctl load ~/Library/LaunchAgents/com.yourname.telegram-assistant.plist
```

Logs are written to `~/Library/Logs/telegram-assistant.log`.

---

## 🛠️ Operations

### Daily spend cap

`DAILY_SPEND_CAP_USD=1.00` — background jobs pause when exceeded; chat still works with a warning. Check today's spend with `/usage`.

### Nightly backups *(optional)*

Uses any S3-compatible bucket (Backblaze B2 recommended — ~$0.005/GB/month).

```
ENABLE_BACKUPS=true
BACKUP_S3_ENDPOINT=s3.us-west-002.backblazeb2.com
BACKUP_S3_BUCKET=my-assistant-backups
BACKUP_S3_KEY=...
BACKUP_S3_SECRET=...
BACKUP_RETENTION_DAYS=14
```

Manual trigger: `python scripts/backup_now.py`

---

## 💬 Commands

| Command | Description |
|---------|-------------|
| `/start` | Initialise your user profile |
| `/help` | Show available commands |
| `/today` | Tasks + reminders + today's events |
| `/inbox` | Gmail triage summary |
| `/followups` | Reply Zero — emails you owe and are owed |
| `/contacts` | List saved contacts |
| `/usage` | Today's Anthropic API spend vs. cap |
| `/websearch on\|off` | Toggle web search for this session |
| `/quiet HH:MM HH:MM` | Set quiet hours (or `off` to disable) |

---

## 📁 Project Structure

```
chief-of-staff-bot/
├── src/assistant/
│   ├── main.py                  # Entry point — bot + scheduler startup
│   ├── telegram_bot.py          # Telegram handler setup and command routing
│   ├── agent_loop.py            # Claude tool-use loop
│   ├── config.py                # Pydantic settings (reads from .env)
│   ├── confirmations.py         # Inline keyboard confirmation flow
│   ├── usage.py                 # Token tracking and spend cap
│   ├── claude_client.py         # Anthropic SDK wrapper
│   ├── tools/                   # 30 registered Claude tools
│   │   ├── registry.py
│   │   ├── reminders.py
│   │   ├── tasks.py
│   │   ├── calendar_tools.py
│   │   ├── email_tools.py
│   │   ├── contact_tools.py
│   │   ├── followup_tools.py
│   │   ├── memory_tools.py
│   │   ├── quiet_hours_tools.py
│   │   ├── apple_reminders_tools.py
│   │   └── web_search_tool.py
│   ├── integrations/            # External service clients
│   │   ├── gmail.py
│   │   ├── google_calendar.py
│   │   └── apple_reminders.py
│   ├── scheduler/               # APScheduler background jobs
│   │   ├── jobs.py
│   │   ├── email_triage.py
│   │   ├── briefings.py
│   │   ├── meeting_prep.py
│   │   ├── weekly_review.py
│   │   ├── spend_guard.py
│   │   └── backup.py
│   ├── storage/                 # SQLAlchemy models + helpers
│   │   ├── models.py
│   │   ├── db.py
│   │   └── memory.py
│   └── voice/                   # STT + TTS
│       ├── transcribe.py        # faster-whisper
│       └── synthesize.py        # piper-tts
├── tests/                       # pytest suite (async, in-memory SQLite)
├── scripts/                     # One-off admin scripts
├── Dockerfile
├── docker-compose.yml
├── railway.toml
├── pyproject.toml
└── .env.example
```

---

## 🔐 Security

This bot is designed for **single-user, self-hosted** deployment. Only Telegram user IDs listed in `ALLOWED_USER_IDS` can interact with it. No data is sent to third parties beyond the Anthropic API and your own Google account.

Secrets checklist before pushing:
- `.env` — gitignored ✅
- `credentials.json` — gitignored ✅
- `token.json` — gitignored ✅
- `*.db` — gitignored ✅

---

## 🛠️ Built With

- [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot)
- [Anthropic Python SDK](https://github.com/anthropics/anthropic-sdk-python)
- [SQLAlchemy](https://www.sqlalchemy.org/)
- [APScheduler](https://apscheduler.readthedocs.io/)
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper)
- [piper-tts](https://github.com/rhasspy/piper)
- [caldav](https://github.com/python-caldav/caldav)

---

## 📄 License

MIT
