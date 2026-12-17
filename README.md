# ADHD Coach

A personal ADHD coach in your Telegram. It messages you first, understands voice messages and answers by voice, knows your Google Calendar, coaches you on goals and habits with methods from CBT for adult ADHD, and remembers what matters about you. It runs on Railway with Claude (`claude-sonnet-5-5`).

The design is in [PLAN.md](PLAN.md). This file is the setup guide.

It is a coach, not a therapist or a medical service. It does not diagnose or advise on medication, and it points to real help in a crisis.

---

## Setup (about an hour, once)

You need five accounts. Some steps give you a value to paste into Railway later; collect them in a private note as you go.

### 1. Telegram bot
1. In Telegram, open **@BotFather**, send `/newbot`, choose a name and a username.
2. Copy the **token** it gives you. This is `TELEGRAM_BOT_TOKEN`.
3. Open **@userinfobot** and send any message. Copy your numeric **Id**. This is `ALLOWED_TELEGRAM_USER_ID`. The bot ignores everyone else.

### 2. Claude API
1. Sign up at **console.anthropic.com** (separate from a Claude app subscription).
2. Add a payment method under Billing, and set a **monthly spend limit** (for example $40).
3. Create an API key. This is `ANTHROPIC_API_KEY`.

### 3. OpenAI (for voice)
1. Sign up at **platform.openai.com**, add a little credit and a usage limit.
2. Create an API key. This is `OPENAI_API_KEY`. Leave it out if you don't want voice.

### 4. Two random secrets
`TELEGRAM_WEBHOOK_SECRET` (Telegram allows only letters, digits, `_` and `-`; the app drops any other character):

```powershell
python -c "import secrets;print(secrets.token_urlsafe(32))"
```

`TOKEN_ENCRYPTION_KEY`:

```powershell
python -c "import secrets,base64;print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

Keep `TOKEN_ENCRYPTION_KEY` safe. If it changes, the calendar connection stops working and you'd reconnect.

### 5. Put the code on GitHub
1. Create a **private** repository on github.com.
2. Upload all files from this folder (on the repository page: Add file > Upload files). Do not upload any `.env` file.

### 6. Railway
1. On **railway.com**, create a new project: **Deploy from GitHub repo**, and pick your repository.
2. In the same project: **New > Database > PostgreSQL**.
3. Open your app service > **Variables**, and add:
   - `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, `ALLOWED_TELEGRAM_USER_ID`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `TOKEN_ENCRYPTION_KEY`
   - `DATABASE_URL` with the value `${{Postgres.DATABASE_URL}}` (Railway fills it in from the database)
4. Service > **Settings > Networking > Generate Domain**. Note the address, like `adhd-coach-production.up.railway.app`.
5. Redeploy. In the logs you should see `Telegram webhook set to https://.../telegram/webhook`.
6. Keep it at **one replica** (already set in `railway.json`). Two copies would send every reminder twice.

### 7. Google Calendar
1. Go to **console.cloud.google.com**, create a project.
2. **APIs & Services > Library**: enable **Google Calendar API**.
3. **OAuth consent screen** (Google Auth Platform): choose External, fill in an app name and your email, add yourself as a test user.
4. **Credentials > Create credentials > OAuth client ID**, type **Web application**. Under Authorized redirect URIs add `https://YOUR-RAILWAY-DOMAIN/google/callback`.
5. Copy the client ID and secret into Railway as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, and redeploy.
6. Back on the consent screen, **publish the app** ("In production"). In testing mode, Google ends the connection every 7 days. Google will show an "unverified app" warning when you connect; that's expected for a personal app: click Advanced, then continue.

### 8. Start
Open your bot in Telegram and send `/start`. The coach runs a short orientation: about you, your ADHD, how to coach you, practical settings (your time zone, quiet hours, crisis contacts, calendar), your first goals and habits. You can stop any time and continue later.

---

## Using it

Write or send a voice message whenever you want. Commands:

| Command | What it does |
|---|---|
| `/help` | What the coach can do |
| `/orientation` | Redo the intake |
| `/calendar` | Connect Google Calendar (in the app: Settings, Connections) |
| `/voice spoken` / `always` / `never` | When the coach answers with a voice message |
| `/pause`, `/resume` | Stop or restart all check-ins and reminders |
| `/cost` | Estimated Claude cost this month |
| `/export` | All your data as a JSON file |
| `/forget` | Delete calendar access or everything |

You can also just say things like "what do you know about me?", "forget that I said...", "remind me at 3 to call the dentist", "move my check-ins later".

## How it behaves

- **Check-ins:** one or two a day at random times between 08:30 and 19:30, avoiding calendar events. If an earlier message that day is still unanswered, the next check-in is skipped. Sundays end with a weekly review.
- **Follow-ups:** an unanswered reminder or check-up gets one gentle follow-up after about 3 hours. Random check-ins get none. Ask the coach for more or fewer (0 to 5).
- **Quiet hours:** midnight to 08:00. Nothing is sent then. Change them by asking the coach.
- **Goals:** at most three active; other ideas go on a later list. When you finish one, it proposes the next. Finished goals get check-backs after about 1 week, 3 weeks and 2 months.
- **Habits:** a habit missed about twice is marked lapsed and brought up gently, spaced out (after 1, 3, 7, then every 14 days) until you restart, pause or retire it. Every gap is recorded, and the coach tells you when a gap was shorter than the last one.
- **Memory:** your profile, what works, patterns and preferences live in notes the coach maintains. Raw chat messages are deleted after 48 hours, after a nightly summary of each day. Voice audio is never stored.

- **Calendar:** it adds appointments after your yes, once or repeating (daily, weekdays, certain days of the week, every other week, monthly by date or weekday, yearly), with or without an end. Changing or removing them is done in Google Calendar.

## Costs (estimates, check current prices)

- Railway: about $5 to $10 a month.
- Claude Sonnet 5.5: roughly 1.5 to 3 cents per message (simulated; depends on how many notes there are and how fast you reply). `/cost` shows the running estimate; the Claude Console shows the real bill.
- OpenAI voice: a few dollars a month for a few minutes of voice a day.

## Privacy

Your data sits in your own Railway Postgres. Messages are sent to Anthropic to generate replies, voice audio to OpenAI to transcribe and speak, and everything passes through Telegram (bot chats are not end-to-end encrypted). Google tokens are stored encrypted. `/export` gives you everything; `/forget everything` deletes it.

## Settings you can change in Railway

| Variable | Default | Meaning |
|---|---|---|
| `CLAUDE_MODEL` | `claude-sonnet-5-5` | The Claude model |
| `CHAT_EFFORT` | `low` | How much the model thinks in normal chat (`low`, `medium`, `high`) |
| `DEEP_EFFORT` | `medium` | Effort for the weekly review |
| `TTS_VOICE` | `nova` | OpenAI voice name |
| `STT_MODEL`, `TTS_MODEL` | `gpt-4o-mini-transcribe`, `gpt-4o-mini-tts` | Speech models |
| `DEFAULT_TIMEZONE` | `UTC` | Used until the coach saves yours |
| `SIGNUPS_OPEN` | `true` | `false` stops new people from signing up; existing accounts keep working |
| `GUEST_DAILY_MESSAGES` | `40` | Messages per day for everyone except you |
| `GUEST_DAILY_BUDGET_USD` | `5` | What everyone except you may cost together per day |
| `CALENDAR_APPROVED` | `false` | Set to `true` once Google has approved the app, so he offers a calendar to everyone |
| `CONTACT_EMAIL` | none | Shown on the public privacy page |

## Accounts

- Account 1 is the owner: the Telegram bot, the Google Calendar connection and the Claude bill are theirs. Other people sign up in the phone app with Google (Firebase Authentication).
- All personal tables are `Owned` (`app/models.py`). `app/db.py` limits every query to the current user (`app/tenant.py`), and work without a user fails. A new personal table only needs `Owned`; `tests/test_accounts.py` checks the separation.
- `app/migrate.py` moves a database from before accounts existed, at startup and in one transaction.
- Guests have the limits above, get no check-ins after two weeks of silence, and can connect a calendar only as a test user, until Google has approved the app (then set `CALENDAR_APPROVED=true`).

## For developers

- Python 3.12, FastAPI, SQLAlchemy (async), the Anthropic Python SDK. Code is in `app/`, the coach's instructions in `app/coach/prompt.md`, the technique library in `skills/`.
- Tests: `pip install -r requirements-dev.txt` then `pytest`. They use SQLite and a fake Claude client, so they need no keys.
- Tables are created on startup. Adding a column to an existing table later needs a migration (for example with Alembic) or a manual `ALTER TABLE`.
