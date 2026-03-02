# Fantasy Basketball Agent

An autonomous ESPN Fantasy Basketball agent powered by Claude. Manages your lineup, analyzes matchups, scouts the waiver wire, and sends updates via Telegram.

Built for **9-category H2H** ESPN leagues.

## What it does

- **Daily lineup optimization** (9 AM) — sets your best lineup based on today's games, injury status, and matchup strategy
- **Pre-game checks** (30 min before tip) — monitors injury reports and swaps out late scratches
- **Matchup analysis** (Monday 9 AM) — deep per-category breakdown with projections and strategy recommendations
- **Matchup progress** (daily 11 PM) — nightly score update with category trends
- **End-of-week recap** (Monday 7:45 AM) — final results and standings update
- **Free agent scanning** (daily 10 AM) — surfaces pickup opportunities that address matchup needs
- **Waiver scouting** (Tuesday 9 AM) — weekly deep dive on waiver wire
- **Interactive chat** — ask questions, request analysis, or manage your team via Telegram

## Setup

### 1. ESPN Cookies

Log into [fantasy.espn.com](https://fantasy.espn.com) in your browser, then:

1. Open DevTools (F12) > Application > Cookies > `espn.com`
2. Copy the values for `espn_s2` and `SWID`
3. Find your league ID and team ID from the URL: `fantasy.espn.com/basketball/team?leagueId=XXXXX&teamId=XX`

### 2. Telegram Bot

1. Message [@BotFather](https://t.me/BotFather) on Telegram
2. Send `/newbot` and follow the prompts
3. Copy the bot token
4. Send a message to your new bot, then visit `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` to find your chat ID

### 3. Anthropic API Key

Get an API key from [console.anthropic.com](https://console.anthropic.com)

### 4. Environment

```bash
cp .env.example .env
# Edit .env with your values
```

### 5. Local Development

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
```

### 6. Set Telegram Webhook

```bash
curl -X POST "https://api.telegram.org/bot<YOUR_TOKEN>/setWebhook" \
  -H "Content-Type: application/json" \
  -d '{"url": "https://your-app.fly.dev/webhooks/telegram", "secret_token": "your_webhook_secret"}'
```

### 7. Deploy to Fly.io

```bash
fly launch          # creates app and fly.toml app name
fly secrets set TELEGRAM_BOT_TOKEN=... TELEGRAM_ALLOWED_CHAT_ID=... ANTHROPIC_API_KEY=... ESPN_LEAGUE_ID=... ESPN_TEAM_ID=... ESPN_S2=... ESPN_SWID=...
fly volumes create data --region ord --size 1
fly deploy
```

### 8. Verify

```bash
# Health check
curl https://your-app.fly.dev/healthz
# {"status":"ok"}

# Scheduler check
curl https://your-app.fly.dev/healthz/scheduler
# {"scheduler_running":true,"jobs":[...]}
```

Send a test message to your Telegram bot to confirm everything works.

## Scheduled Jobs

| Job | Schedule | Description |
|-----|----------|-------------|
| `morning_lineup` | Daily 9:00 AM | Set optimal lineup for today's games |
| `daily_fa_scan` | Daily 10:00 AM | Scan free agents for pickup opportunities |
| `matchup_progress` | Daily 11:00 PM | Nightly matchup score update |
| `matchup_final` | Monday 7:45 AM | End-of-week matchup recap |
| `weekly_matchup_planning` | Monday 9:00 AM | Deep matchup analysis for the new week |
| `waiver_scout` | Tuesday 9:00 AM | Weekly waiver wire scouting report |

All times are in your configured timezone (`TZ` env var, default `America/Los_Angeles`).

## ESPN Cookie Refresh

ESPN cookies expire periodically. When they do:

1. The agent will notify you that ESPN tools are failing
2. Log into fantasy.espn.com in your browser
3. Copy fresh `espn_s2` and `SWID` from DevTools > Cookies
4. Paste them to the bot in Telegram — it will save them automatically

Or update via environment variables and redeploy.

## Architecture

```
Telegram → webhook → FastAPI → Claude agent loop → ESPN API
                                    ↓
                              APScheduler (6 cron jobs)
                                    ↓
                              Claude agent checkpoints
```

The agent uses Claude's tool-use capability with 23 ESPN-specific tools. Each scheduled job triggers an agent checkpoint with a specialized skill prompt (lineup optimization, matchup strategy, waiver scouting, etc.).

## License

MIT
