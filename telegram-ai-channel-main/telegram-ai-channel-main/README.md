# Automated AI News Telegram Channel (free)

Posts 3 AI news stories a day to your Telegram channel, fully automatic, at zero cost.

**How it works:** GitHub Actions (free) runs `bot.py` at 09:00, 15:00 and 21:00 Baku time.
The script reads 8 AI news feeds (TechCrunch, The Verge, VentureBeat, MIT Tech Review,
Hugging Face, Google AI, OpenAI, Hacker News), skips anything already posted, lets Google
Gemini (free tier) pick the best story and write a short post, creates a custom AI picture
for it (Pollinations.ai, free, no key) with a bold headline stamped on it, and publishes it with the
article picture and a "Read full article" button. If Gemini is down it tries Groq (also free), and if both fail it still posts
the headline and summary so the channel never goes quiet.

## Setup (about 15 minutes, all free)

### 1. Create the channel and the bot
1. In Telegram, create a **public channel** (e.g. `@ai_daily_news_xyz`).
2. Open **@BotFather**, send `/newbot`, follow the prompts, copy the **bot token**.
3. Open your channel → Administrators → Add Admin → search your bot → allow **Post Messages**.

### 2. Get a free AI key
- Go to https://aistudio.google.com/apikey, sign in with Google, click **Create API key**. No card needed.
- Optional backup: https://console.groq.com/keys → Create API Key.

### 3. Put the code on GitHub
1. Create a free account at https://github.com if you don't have one.
2. Create a new **public** repository (public = unlimited free Actions minutes).
3. Upload everything in this folder, including the hidden `.github/workflows/post.yml`
   (on the upload page you can drag the whole folder in).

### 4. Add the secrets
Repo → **Settings → Secrets and variables → Actions → New repository secret**:

| Name | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | token from BotFather |
| `TELEGRAM_CHANNEL_ID` | `@your_channel_username` |
| `GEMINI_API_KEY` | key from Google AI Studio |
| `GROQ_API_KEY` | optional backup key |

Optional, on the **Variables** tab:
- `POST_LANGUAGE` — e.g. `Russian`, `Azerbaijani`, `Turkish` (default `English`)
- `CHANNEL_SIGNATURE` — e.g. `@your_channel_username`, added under every post

### 5. Test it
Repo → **Actions** tab → enable workflows if asked → **Post AI news to Telegram** → **Run workflow**.
A post should appear in your channel within a minute. After that it runs by itself.

## Changing things
- **Post times / count:** edit the `cron` lines in `.github/workflows/post.yml` (times are UTC).
- **News sources:** edit the `FEEDS` list at the top of `bot.py`.
- **Post style:** edit `PROMPT` in `bot.py`.
- **Test without posting:** `DRY_RUN=1 python bot.py` (needs only `GEMINI_API_KEY`).

Note: GitHub cron can start a few minutes late at busy times; that's normal.
