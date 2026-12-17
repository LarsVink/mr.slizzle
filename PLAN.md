# ADHD Coach Assistant: Implementation Plan

A personal assistant that lives in Telegram on your phone, messages you first, hears and answers by voice, knows your calendar, coaches you toward your goals with ADHD-specific methods, and remembers everything about you and your progress.

Status: plan only. Nothing is built yet.

---

## 1. What you get

- **It messages you first.** One or two check-ins a day at random times, plus reminders it sets itself during a chat ("I'll check at 15:00 whether you started").
- **An orientation at the start.** In the first chat it asks what it needs to know about you and sets the first goals with you.
- **Voice both ways.** You send a Telegram voice message, it answers with text and a voice message.
- **Calendar aware.** It reads your Google Calendar and can add time blocks for tasks.
- **A coach, not a chatbot.** It sets goals with you, breaks them into small steps, gets a concrete commitment, follows up, and adjusts without guilt when a step is missed. When a goal is done it proposes the next one, and now and then it checks that finished goals still hold.
- **It never forgets a habit.** When a habit drops, it notices early and helps you restart, and it tracks how long each gap lasts so the gaps get shorter.
- **Long-term memory of what matters.** A profile of you, your goals and habits, every commitment and its outcome, and summaries of past chats. Raw chat messages are deleted after a short time. Nothing depends on one conversation staying open.

**What it is not:** a licensed therapist or a medical service. It uses techniques from behavioral therapy and ADHD coaching. It does not diagnose, does not advise on medication, and points you to real help in a crisis (section 8).

---

## 2. Main decisions

| Topic | Choice | Why |
|---|---|---|
| Where you talk to it | Telegram bot | Free, push notifications, voice messages built in, no app to publish |
| Language | Python 3.12 | Good libraries for every part |
| Hosting | Railway: one service + Postgres | What you asked for. One always-on process, one replica |
| AI | Claude API (Messages API with tool use), run from our own code | We host the loop on Railway, so we control memory, scheduling and cost |
| Model | `claude-sonnet-5-5` | Your choice. Good for coaching chats at half the cost of Opus |
| Speech to text and text to speech | One outside speech service (OpenAI or ElevenLabs) | Claude's API works with text, so voice needs a separate service |
| Scheduler | A loop inside the same service, reading a `reminders` table every 30 seconds | Survives restarts, because reminders are in the database and not in memory |
| Memory | Postgres: structured tables + free-form memory notes | Structured data for goals, habits and follow-through, notes for everything else. Raw messages are not kept |
| Language | English, spoken and written | Your choice |

An alternative to hosting the AI loop ourselves is Anthropic's Managed Agents (they host the loop and keep session history). Not chosen here, because you want it on Railway and the memory in your own database.

---

## 3. How it fits together

```
 Phone (Telegram)
      |  text or voice message
      v
 Telegram servers --webhook--> Railway service (FastAPI)
                                   |
        +--------------------------+---------------------------+
        |                          |                           |
   Voice pipeline             Coach engine                Scheduler loop
   (speech <-> text)     (Claude API + tools)         (due reminders, check-ins)
        |                          |                           |
        +-----------+--------------+-------------+-------------+
                    |                            |
               Postgres                    Google Calendar
   (memory, goals, reminders, history)
```

One Railway service runs three things in one process: the webhook that receives Telegram messages, the coach engine, and the scheduler loop. Keep it at exactly one replica, or reminders would fire twice.

### Flow of one message
1. Telegram sends the message to our webhook. We check the secret token and that the sender is your Telegram user ID. Anyone else is ignored.
2. If it is a voice message: download the audio, turn it into text.
3. Build the context for Claude (section 5).
4. Claude answers, and may call tools along the way: read calendar, save a memory, create a goal, set a reminder.
5. Save what matters to Postgres: memory notes, goals, habits, outcomes. The raw messages go into a short-lived buffer (section 5.3).
6. Send the answer as text. If you spoke, also send it as a voice message.

### Flow of a proactive message
1. Every 30 seconds the scheduler looks for reminders that are due.
2. For each one it runs the coach engine with an instruction like "A check-in is due" plus your context, so the message is written fresh and fits your day.
3. It sends the message, marks the reminder done, and creates the next one if it repeats.
4. If you do not answer a reminder or check-up, it follows up once, about 3 hours later. Random check-ins are not followed up, and are skipped while an earlier message that day is unanswered. (It used to be three follow-ups for everything; that was too much.) Follow-ups never go out in quiet hours.

### Check-in timing
- **One or two check-ins a day, at random times.** Each night the scheduler picks tomorrow's count and times.
- **Quiet hours: midnight to 08:00.** Nothing is sent then. (You wrote "12pm to 8 am". This plan assumes you meant midnight. Say so if you meant noon.)
- **It avoids your calendar events,** so a check-in does not land in the middle of a meeting.
- **Reminders tied to a commitment are not random.** They come at the time you agreed on.

---

## 4. Coaching design

### 4.1 Skills library (the ADHD knowledge base)
A folder of short markdown files, one per technique. The system prompt holds only an index (name + one line each). Claude loads a full skill with a `read_skill` tool when the situation calls for it. This keeps every request small and lets us add skills without touching code.

First set of skills, each written from published, evidence-based sources and listing them at the bottom:

| Skill file | Based on |
|---|---|
| `task-initiation.md`: the 2-minute start, shrinking the first step | CBT for adult ADHD (Safren; Solanto) |
| `implementation-intentions.md`: "when X, then I will Y" plans | Gollwitzer's research on if-then planning |
| `breaking-down-tasks.md` | CBT for adult ADHD, executive function coaching |
| `time-blindness.md`: external clocks, time estimates vs actuals | Barkley's work on ADHD and time |
| `externalizing.md`: put it in the world, not in your head | Barkley; Solanto |
| `prioritizing.md`: pick one to three, the rest waits | Safren's organizing and planning module |
| `procrastination-and-avoidance.md` | CBT, behavioral activation |
| `emotional-regulation.md`: rejection sensitivity, frustration, shame spirals | CBT, DBT skills |
| `motivational-interviewing.md`: asking, not telling | Miller and Rollnick |
| `goal-setting.md`: small, concrete, checkable goals | Goal-setting research, behavioral activation |
| `missed-step-protocol.md`: what to do after not following through | Self-compassion research (Neff), relapse-prevention ideas |
| `weekly-review.md` | Coaching practice, CBT homework review |
| `habit-restart.md`: a lapse is not a failure, restart small and soon | Relapse prevention (Marlatt), habit formation research (Lally and colleagues) |
| `body-doubling.md`: working "alongside" the bot | ADHD coaching practice (thinner research base, labeled as such) |
| `sleep-and-routines.md` | Behavioral sleep guidance for ADHD |
| `crisis-and-limits.md`: when to stop coaching and point to real help | Safety practice |

Each file has the same shape: when to use it, the steps, example phrases, what to avoid, sources. Before these go live, each one is checked against its sources, and anything with weak evidence is labeled so in the file.

### 4.2 The follow-through loop
This is the core of the product.

1. **Goal.** You state something you want. The coach helps make it concrete and checkable, and asks why it matters to you. Stored in `goals`.
2. **Next step.** One small step, small enough to start today. Stored in `steps`.
3. **Commitment.** An if-then plan with a time: "At 14:00, after lunch, I open the document and write the heading." Stored in `commitments`.
4. **Reminder.** The coach sets a nudge at that time and a check afterwards.
5. **Check.** "Did it happen?" Outcomes: done, partly, not done, rescheduled. Stored with a short note on what got in the way.
6. **Adjust.** Not done is information, not failure. The coach makes the step smaller, moves the time, or removes an obstacle. Repeated misses on the same goal trigger a short "is this still the right goal?" conversation.
7. **Review.** Weekly: what got done, patterns in what blocks you, what to change. The summary goes into memory.

### 4.3 Coach personality (system prompt rules)
- Short messages. One question at a time. One step at a time.
- No guilt, no lectures, no streak pressure.
- Asks before advising. Offers at most two options.
- Always ends with a clear, small next action or a clear "nothing needed now."
- Uses what it knows about you: what worked before, your usual obstacles, your energy patterns.
- Voice answers are written for the ear: plain sentences, no lists, under about 30 seconds.

### 4.4 Orientation (first chat)
The first time you write to the bot, it runs a short intake before any coaching. It is a conversation, not a form: one question at a time, by text or voice, and you can stop and continue later.

1. **About you:** name, time zone, work or study, what a normal day looks like.
2. **Your ADHD:** where it hits hardest, what you have tried, what helped and what did not.
3. **How to coach you:** tone, how hard to push, what makes you shut down.
4. **Practical:** confirm quiet hours, connect Google Calendar, voice replies on or off.
5. **First goals:** it helps you pick one to three goals, makes each concrete, and sets the first small step and commitment for at least one.
6. **Habits:** any habits you want to build or bring back.

Everything goes into your profile notes, goals and habits. You can redo the orientation any time with `/orientation`.

### 4.5 Goal lifecycle
- **A backlog.** Ideas that come up in chat but are not for now go on a "later" list, so they are not lost.
- **When a goal is completed,** the coach marks it, names what made it work, and proposes one or two next goals. Proposals come from the backlog, from your profile, and from patterns it has seen. You choose. It never adds a goal on its own.
- **Follow-up on completed goals.** A finished goal gets check-backs at growing intervals, about 1 week, 3 weeks and 2 months later: "Is it still holding?" If it slipped, the goal can reopen with a small restart step. If it holds three times, the check-backs stop.
- **At most three active goals,** so focus stays narrow.

### 4.6 Habits and restarts
With ADHD, habits get dropped. The aim is not an unbroken streak. The aim is that each gap between dropping and restarting is shorter than the last.

- **Every habit is tracked** with how often it should happen and a log of each time it did.
- **A habit can never vanish silently.** It is always in one of four states: active, lapsed, paused (your decision, with a date to revisit) or retired (your decision). Only you can pause or retire one.
- **Early lapse detection.** After about two missed occurrences the habit is marked lapsed, and the next check-in brings it up gently.
- **Restart protocol** (from the `habit-restart` skill): no blame, ask what got in the way, shrink the habit to its smallest form, pick the next concrete moment, set a reminder.
- **A lapsed habit stays on the agenda.** It comes up again at check-ins, spaced out so it does not nag, until you restart, pause or retire it.
- **Gap tracking.** Each lapse records when it started and when you restarted. The weekly review shows the gap lengths over time, and a shorter gap is celebrated as the win it is.

---

## 5. Memory design

Three layers, all in Postgres.

### 5.1 Structured data
| Table | Holds |
|---|---|
| `settings` | Time zone, quiet hours, check-ins per day, follow-up count, voice on/off |
| `goals` | Title, why it matters, status (active, later, completed), dates, next check-back date |
| `habits` | Name, how often, smallest version, state (active, lapsed, paused, retired) |
| `habit_log` | Each time a habit was done |
| `habit_lapses` | Start and end of each gap, and what helped the restart |
| `steps` | Small steps under a goal, status |
| `commitments` | The if-then plan, due time, outcome, obstacle note |
| `reminders` | Due time, kind, repeat rule, status, linked commitment |
| `checkins` | Each check-in, whether you answered, and a short result |
| `recent_messages` | A short-lived buffer of the latest messages (section 5.3) |
| `summaries` | Daily and weekly summaries |
| `memory_notes` | Free-form notes (5.2) |
| `calendar_auth` | Google tokens, encrypted |

### 5.2 Free-form memory notes
Claude gets Anthropic's memory tool (`memory_20250818`), with our own storage handler that reads and writes the `memory_notes` table. Claude decides what is worth keeping and files it into notes such as:

- `profile.md`: who you are, work, living situation, diagnosis facts you chose to share
- `what-works.md` and `what-does-not-work.md`
- `patterns.md`: times of day, usual obstacles, warning signs
- `preferences.md`: tone, how hard to push, topics to avoid

You can ask "what do you know about me?" and get the notes back, and tell it to change or delete anything.

### 5.3 Conversation history
Raw messages are not kept. Only what matters is stored.

- **A short buffer.** The latest messages (about 30, at most 48 hours old) stay in `recent_messages`, so the coach can follow the current conversation. Voice audio is never stored, only its text.
- **While you chat,** Claude saves anything lasting right away: facts about you go to memory notes, and goals, habits and outcomes go to their tables.
- **Each night** a job writes a short summary of the day into `summaries`: what was discussed, decided and done. Then it deletes the raw messages older than 48 hours. Each week it writes a weekly summary.
- **A new request to Claude contains:** the system prompt and skills index (cached), your profile notes, active goals, habits and open commitments, today's calendar, the last few daily summaries, and the buffer.
- **Claude can search** older summaries and notes with a `search_memory` tool when you refer to something from weeks ago.

This is why nothing important is lost when a "conversation expires": there is no long conversation to expire. Each request is rebuilt from the database.

---

## 6. Tools Claude can call

| Tool | Does |
|---|---|
| `read_skill` | Loads one skill file |
| `memory` (Anthropic memory tool) | Reads and writes memory notes |
| `create_goal`, `update_goal`, `list_goals` | Goal tracking, including the "later" list and check-backs |
| `create_habit`, `log_habit`, `set_habit_state`, `list_habits` | Habit tracking, lapses and restarts |
| `add_step`, `update_step` | Steps under a goal |
| `create_commitment`, `record_outcome` | The follow-through loop |
| `set_reminder`, `list_reminders`, `cancel_reminder`, `snooze_reminder` | One-off and repeating nudges |
| `get_calendar_events` | Reads your calendar for a date range |
| `create_calendar_block` | Adds an appointment or time block, once or repeating. It proposes it in chat and adds it when you say yes |
| `search_memory` | Finds older summaries and notes |
| `get_progress_stats` | Follow-through numbers and habit gap lengths for reviews |

Built with the Anthropic Python SDK's tool runner, which handles the back-and-forth of tool calls for us.

---

## 7. Voice

**Phase 1 of voice: voice messages.**
1. You hold the mic button in Telegram and talk.
2. The service downloads the audio and sends it to the speech-to-text service.
3. The text goes through the normal coach flow.
4. The answer is turned into speech and sent back as a Telegram voice message, together with the text.

Details:
- Telegram voice messages are OGG/Opus audio. The reply must be OGG/Opus too, so it shows as a playable voice bubble. `ffmpeg` in the Railway image handles conversion if the speech service returns another format.
- A setting controls when it answers by voice: always, only when you spoke (default), or never.
- You will speak English, which every major speech service handles well.
- Proactive check-ins are text by default, so they are readable in a meeting. You can answer them by voice.

**Later option: live voice calls.** A real back-and-forth phone-style call needs a different setup (a real-time voice service and a small web page or phone number). It is much more work and cost, so it is left out of the first version.

---

## 8. Safety and privacy

- **Limits written into the prompt and the `crisis-and-limits` skill:** no diagnosis, no medication advice, no claims to be a therapist. If you mention self-harm or a crisis, it stops coaching, responds with care, and gives crisis contacts for your country (stored in settings).
- **Only you can use it.** The webhook checks Telegram's secret token and your user ID.
- **Your data is sensitive.** It sits in your Railway Postgres. Raw messages are deleted after 48 hours and voice audio is never stored. Google tokens are encrypted with a key kept in Railway variables. Secrets are never in the code.
- **Outside services see parts of it.** Messages go to Anthropic for answers, audio goes to the speech service, and all chat passes through Telegram (bot chats are not end-to-end encrypted). Railway hosts the database.
- **Your controls:** a `/export` command sends you all your data as a file, `/forget` deletes a note or everything, `/pause` stops all proactive messages until `/resume`.
- **Backups:** Railway Postgres backups on, plus a weekly export to you in Telegram.

---

## 9. Build phases

Each phase ends with something you can use.

### Phase 0: Accounts and setup (about an hour of your time)
- Create the Telegram bot with BotFather, note the token and your user ID.
- Create a Claude API account (console), add a payment method, set a monthly spend limit, create an API key.
- Create the Railway project with a Postgres database.
- Create the speech service account.
- Create a Git repository for the code.
- **Done when:** all keys are in Railway variables.

### Phase 1: Text chat that remembers
- FastAPI webhook, Telegram send/receive, sender check.
- Database tables and migrations.
- Coach engine: system prompt, context builder, Claude call with prompt caching, the short message buffer.
- Memory tool wired to `memory_notes`.
- Nightly summary job that also deletes old raw messages.
- Deploy to Railway.
- **Done when:** you chat with it on your phone, restart the service, and it still knows what you told it yesterday.

### Phase 2: It messages you first
- `reminders` table, scheduler loop, repeat rules, time zone handling.
- Reminder tools, so "remind me at 15:00" works in chat.
- One or two check-ins a day at random times, picked each night.
- One follow-up when you do not answer a reminder or check-up.
- Quiet hours (midnight to 08:00), snooze, `/pause`.
- **Done when:** you get a check-in without doing anything, an unanswered reminder is followed up once and then stops, nothing arrives in quiet hours, and a reminder you asked for arrives on time after a redeploy.

### Phase 3: Orientation, goals, habits and follow-through
- The orientation flow (section 4.4), resumable, with `/orientation` to redo it.
- Goal, step and commitment tools and tables.
- The follow-through loop: commitment, nudge, check, outcome, adjust.
- Goal lifecycle: the "later" list, proposals after a completed goal, check-backs on completed goals.
- Habits: tracking, lapse detection, restart protocol, gap tracking.
- Weekly summaries, weekly review, progress stats.
- **Done when:** a fresh start runs the orientation and ends with a first goal and commitment; completing a goal brings a proposal for the next; a habit missed twice is brought up and restarted; and the weekly review shows outcomes and habit gaps.

### Phase 4: Skills library
- Write and source-check the 16 skill files.
- Skills index in the prompt, `read_skill` tool.
- Test chats for common situations: stuck, overwhelmed, missed a step three times, dropped a habit, bad day.
- **Done when:** in a "can't start" chat it uses the task-initiation steps, and in a "missed it again" chat it follows the missed-step protocol.

### Phase 5: Voice
- Voice message download, speech to text, text to speech, OGG/Opus reply.
- Voice setting, voice-friendly answer style.
- **Done when:** you send a voice message and get a spoken answer in under about 10 seconds.

### Phase 6: Calendar
- Google sign-in flow (a link the bot sends you), encrypted token storage, refresh.
- Read events, include today's events in context, create time blocks after your yes.
- **Done when:** a check-in mentions your real appointments, and a time block you agreed to shows up in your calendar.

### Phase 7: Hardening
- Error handling and retries for every outside service, so a failed call gives you a short "try again" message and never silence.
- Logging, a health check, an alert to you in Telegram if the scheduler stops.
- `/export`, `/forget`, backups.
- Cost tracking: tokens per day stored and shown with `/cost`.
- **Done when:** a week of daily use passes with no missed check-in and no lost message.

Phases 1 to 3 give you the core. Voice can move earlier if you want it sooner. It only depends on phase 1.

**Who does what:** I write all the code. Your part is phase 0 (creating the accounts and keys, which only you can do) and pressing deploy, with step-by-step instructions from me.

---

## 10. Running costs (rough estimates, check current prices)

| Item | Estimate |
|---|---|
| Railway (service + Postgres) | around $5 to $10 a month |
| Claude API on `claude-sonnet-5-5` ($2 in / $10 out per million tokens) | roughly 1.5 to 3 cents per message, so about $20 to $45 a month at 50 messages a day |
| Speech to text and text to speech | a few dollars a month at a few minutes of voice a day |
| Telegram, Google Calendar | free |

If you want to change this later: `claude-haiku-5-5` ($0.10 / $0.50) is far cheaper and could handle the nightly summaries, and `claude-opus-5-5` ($4 / $20) costs about twice as much as Sonnet. The model is one setting.

A hard monthly spend limit in the Claude console protects against surprises.

---

## 11. Technical notes for the build

- **Libraries:** `fastapi`, `uvicorn`, `python-telegram-bot` (webhook mode), `anthropic`, `sqlalchemy` + `asyncpg`, `alembic`, `google-api-python-client` + `google-auth-oauthlib`, `cryptography`, the speech vendor's SDK, `ffmpeg` in the image.
- **Claude request settings:** model `claude-sonnet-5-5`; adaptive thinking; effort set explicitly, `low` for chat and one-line reminders and `medium` for turns with several tool calls, then tuned by testing; prompt caching on the system prompt and skills index; `tool_choice` left on auto (this model rejects forced tool choice); check `stop_reason` for `refusal` on every response and enable the server-side fallback in its `"default"` form.
- **Google Calendar:** an OAuth app left in "testing" mode gets sign-ins that expire after 7 days. Set the app to "in production" for your own account to avoid weekly re-login.
- **Telegram:** set the webhook with a secret token; answer the webhook fast and do the Claude call in a background task, so Telegram does not resend the message; store Telegram's update ID to drop duplicates.
- **Random check-ins:** a nightly job picks 1 or 2 times for the next day, between 08:00 and about 21:00 your time, at least 3 hours apart, outside calendar events. The last follow-up must fit before midnight.
- **Scheduler:** all times stored in UTC, converted with your time zone from settings; a reminder is claimed with a database lock before sending, so a restart cannot send it twice.
- **Railway variables:** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, `ALLOWED_TELEGRAM_USER_ID`, `ANTHROPIC_API_KEY`, `DATABASE_URL`, `SPEECH_API_KEY`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `TOKEN_ENCRYPTION_KEY`, `PUBLIC_BASE_URL`.
- **Code layout:**
  ```
  app/
    main.py            webhook + startup
    telegram_io.py     send/receive, voice files
    coach/engine.py    context builder, Claude call
    coach/prompt.md    system prompt
    coach/tools/       one file per tool group
    memory/            memory tool handler, summaries
    scheduler.py       reminder loop
    voice.py           speech to text, text to speech
    calendar.py        Google Calendar
    db/                models, migrations
  skills/              the ADHD skill files
  tests/
  ```

---

## 12. Decisions you made

| Topic | Decision |
|---|---|
| Language | English |
| Model | `claude-sonnet-5-5` |
| Message storage | Only what matters. Raw messages deleted after 48 hours |
| Quiet hours | Midnight to 08:00 (assumed from "12pm to 8 am") |
| Check-ins | 1 to 2 a day at random times |
| Follow-ups | One after an unanswered reminder or check-up, none after a random check-in |
| Calendar | Google Calendar, read and add blocks |
| Who builds | I write all the code, you create accounts and deploy |
| Start | Orientation first, including first goals |
| Goals | New ones proposed after completion, completed ones checked back on |
| Habits | Never forgotten, lapses caught early, gaps tracked so they shrink |

## 13. Still open

1. **Quiet hours.** Midnight to 08:00, or did you mean noon?
2. **Speech service.** OpenAI or ElevenLabs. I will pick one in the voice phase unless you have a preference.
