# Viktor-OSS

A self-hosted, open-source AI coworker for [Mattermost](https://mattermost.com/) —
your own alternative to hosted "AI in your chat" products. It runs entirely on your
hardware, routes across multiple LLM providers (Groq / Gemini / Claude) with automatic
key rotation and failover, remembers conversations, and optionally posts a twice-daily
brief and monitors your websites.

> **Bring your own API keys.** Viktor reads all credentials from a local `.env` you
> create. Nothing is hardcoded. See [SECURITY.md](SECURITY.md) before publishing forks.

## Features

- **Multi-provider LLM router** — round-robin key rotation + failover across Groq,
  Gemini, and Claude. Add multiple keys per provider for rate-limit headroom.
- **Conversation memory** — per-thread history (SQLite).
- **Mattermost-native** — responds to DMs and `@mentions`, replies in-thread.
- **Daily brief** (optional) — twice-daily summary of site health + Gmail + Calendar,
  posted to a channel (uses official, read-only Google APIs).
- **Website guardian** (optional) — monitors your domains, alerts on outages/cert
  expiry. Human-gated remediation (alerts you; does not auto-restart live sites).
- **Self-recovery** — runs under systemd with `Restart=always`.

## Requirements

- A Linux host (or Windows + WSL2 Ubuntu).
- Docker Engine (for the Mattermost + Postgres stack).
- Python 3.10+.
- At least one LLM API key (Groq is free and fast to start with).
- Recommended: [Tailscale](https://tailscale.com/) for secure remote access — do
  **not** expose Mattermost directly to the public internet.

## Quick start

```bash
git clone https://github.com/punksm4ck/vktr-mttrmst.git
cd viktor-oss

# 1. Configure secrets (copy the examples, fill in YOUR keys)
cp .env.example .env
cp .env.mattermost.example .env.mattermost
$EDITOR .env .env.mattermost          # add your API keys, set a DB password

# 2. Bring up Mattermost + Postgres
docker compose --env-file .env.mattermost up -d

# 3. In Mattermost: create a team, then a Bot Account
#    (Integrations > Bot Accounts), copy its token into MM_BOT_TOKEN in .env

# 4. Install the bot
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 5. Run it
.venv/bin/python -m app.mattermost_main
```

Then DM the bot or `@mention` it in a channel it belongs to.

## Run as a service (Linux/systemd)

See `systemd/` for unit files. Copy them to `/etc/systemd/system/`, adjust paths,
then `systemctl enable --now viktor-bot.service`. The bot is configured to restart
on failure.

## Optional: daily brief + website guardian

These require additional setup (Google OAuth for Gmail/Calendar, channel IDs). See
`SETUP_GOOGLE.md`. Both are off until you install their timers.

## Verify your install / posture

`bash viktor_verify.sh` audits wiring, self-recovery config, security posture, and
logging. `--repair` applies safe idempotent fixes. It reports honestly — a clean run
means "configured as intended," not "unbreakable."

## Security

Read [SECURITY.md](SECURITY.md). Short version: bring your own keys, never commit
`.env`, run `bash check_secrets.sh` before every push, keep it behind a private
network, and don't let the guardian take unattended action on production sites.

## License

[MIT](LICENSE).
