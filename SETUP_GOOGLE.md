# Viktor Daily Brief + Website Guardian — Setup

Two capabilities added to Viktor:
1. **Daily Brief** (7 AM + 6 PM): site health + Gmail + Calendar → Gemini summary → posted to Mattermost.
2. **Guardian** (every 5 min): monitors your four domains, alerts to Mattermost on problems with a human-approved restart suggestion.

Built on legitimate Google APIs (read-only) — no scraping, no stored password.

---

## Part 1 — Deploy the code (inside Ubuntu on 1337PC2)

Copy the new files into `/opt/viktor/app/`:
```bash
# from wherever you saved these (e.g. /mnt/c/.../viktor-brief)
sudo cp app/google_auth_setup.py app/google_reader.py app/site_monitor.py \
        app/daily_brief.py app/guardian.py /opt/viktor/app/
sudo cp systemd/viktor-brief.* systemd/viktor-guardian.* /opt/viktor/systemd/
sudo chown -R viktor:viktor /opt/viktor/app
```

Install the new Python deps into Viktor's venv:
```bash
sudo -u viktor /opt/viktor/.venv/bin/pip install \
  google-auth google-auth-oauthlib google-api-python-client
```

---

## Part 2 — Google Cloud Console (you do this in a browser on the PC)

This is the part that can't be scripted — you authorize access through Google.

1. Go to **console.cloud.google.com** → create a project (e.g. "viktor-brief").
2. **APIs & Services → Library** → enable **Gmail API** and **Google Calendar API**.
3. **APIs & Services → OAuth consent screen**:
   - User type: **External**.
   - Fill app name (e.g. "Viktor"), your email.
   - **Scopes**: add `.../auth/gmail.readonly` and `.../auth/calendar.readonly`.
   - Add `tsannasardo@gmail.com` as a test user.
   - **IMPORTANT**: click **PUBLISH APP** (move from "Testing" to "Production").
     If you leave it in "Testing", the refresh token **expires every 7 days**
     and the brief breaks weekly. Publishing to Production gives a long-lived token.
     (For a personal read-only app Google may show an "unverified app" warning —
     that's fine for your own account; click through "Advanced → go to app".)
4. **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   - Application type: **Desktop app**.
   - Download the JSON.
5. Save that JSON on 1337PC2 as `/opt/viktor/google_client_secret.json`:
   ```bash
   sudo cp /mnt/c/path/to/downloaded.json /opt/viktor/google_client_secret.json
   sudo chown viktor:viktor /opt/viktor/google_client_secret.json
   sudo chmod 600 /opt/viktor/google_client_secret.json
   ```

---

## Part 3 — One-time authorization

Run the consent flow (it prints a URL, you approve in a browser, paste the code back):
```bash
cd /opt/viktor
sudo -u viktor .venv/bin/python app/google_auth_setup.py
```
Sign in as `tsannasardo@gmail.com`, grant the read-only permissions. This saves
`/opt/viktor/google_token.json`. Viktor can now read Gmail + Calendar unattended.

> Revoke anytime at **myaccount.google.com/permissions**. Scopes are read-only —
> Viktor cannot send, delete, or modify anything.

---

## Part 4 — Configure channels + install timers

Add to `/opt/viktor/.env`:
```
BRIEF_CHANNEL_ID=<channel id for the daily brief>
ALERT_CHANNEL_ID=<channel id for guardian alerts>
```
(Get a channel ID in Mattermost: open the channel → ☰ → View Info, or it's in the URL.)

Install + enable the timers:
```bash
sudo cp /opt/viktor/systemd/viktor-brief.* /etc/systemd/system/
sudo cp /opt/viktor/systemd/viktor-guardian.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now viktor-brief.timer viktor-guardian.timer
```

Test immediately (don't wait for the timer):
```bash
sudo -u viktor /opt/viktor/.venv/bin/python -m app.daily_brief    # posts a brief now
sudo -u viktor /opt/viktor/.venv/bin/python -m app.guardian       # runs one monitor pass
```

---

## Important notes

**Guardian false positives.** When tested from outside your network, all four
domains returned HTTP 403 (likely Cloudflare/host bot-blocking). Run the guardian
**from 1337PC2** (which it does) — but if your own host also blocks the local
check, you may need to whitelist the local IP or have the monitor check an
internal health endpoint instead of the public URL. Tune `site_monitor.py`
`SLOW_THRESHOLD_MS` and the 403 handling to match your real setup.

**Restart is human-gated by design.** The guardian posts an alert + the suggested
restart command; it does NOT restart your live IIS sites automatically. You approve
and run the command. This is intentional — auto-remediation of production sites can
turn a small blip into an outage, and during an attack an automated responder can
do the attacker's work for them. Keep the human in the loop.

**The cert warning is real.** The monitor found your TLS certs expire in ~29 days.
It'll warn in Mattermost when any drops under 14 days.
