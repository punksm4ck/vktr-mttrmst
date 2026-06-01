#!/usr/bin/env bash
# =============================================================================
# viktor_verify.sh  —  Honest audit + verify for the Viktor-OSS stack
#
# WHAT THIS DOES (honestly):
#   - Reports the ACTUAL state of every component we built (no assumptions).
#   - Verifies wiring: services/timers exist, enabled, active/scheduled.
#   - Verifies self-recovery config (Restart=always, Persistent timers).
#   - Verifies security POSTURE (unprivileged user, sandbox, 600 secrets,
#     firewall, tailnet-only exposure) and that LOGGING is on.
#   - With --repair: applies ONLY safe, idempotent fixes (re-enable a timer,
#     fix file ownership/permissions, reload units). It will NOT silently
#     change tokens, edit code, restart live sites, or "promote" updates.
#
# WHAT THIS DOES NOT DO (because no honest tool can):
#   - It does NOT make anything "impenetrable." Nothing is. It hardens and
#     observes. Treat every green check as "configured as intended," not
#     "cannot be breached."
#   - It does not auto-remediate production sites (human-gated by design).
#
# USAGE:
#   sudo bash viktor_verify.sh            # report only (safe, read-only)
#   sudo bash viktor_verify.sh --repair   # also apply safe idempotent fixes
# =============================================================================
set -uo pipefail   # deliberately NOT -e: we want all checks to run & report

APP=/opt/viktor
USER_NAME=viktor
REPAIR=0
[[ "${1:-}" == "--repair" ]] && REPAIR=1

PASS=0; WARN=0; FAIL=0
ok(){   echo -e "  [ OK ]  $*"; PASS=$((PASS+1)); }
warn(){ echo -e "  [WARN]  $*"; WARN=$((WARN+1)); }
bad(){  echo -e "  [FAIL]  $*"; FAIL=$((FAIL+1)); }
info(){ echo -e "  [info]  $*"; }
hdr(){  echo; echo "=== $* ==="; }

repair_note(){ [[ $REPAIR -eq 1 ]] && echo "          ↳ repairing: $*" || echo "          ↳ fix (run with --repair): $*"; }

# ---------------------------------------------------------------------------
hdr "1. Core files & venv"
for f in app/providers.py app/store.py app/coworker.py app/mattermost_main.py \
         app/daily_brief.py app/guardian.py app/site_monitor.py \
         app/google_reader.py app/google_auth_setup.py requirements.txt .env; do
  if [[ -e "$APP/$f" ]]; then ok "$f present"; else bad "$f MISSING"; fi
done
if [[ -x "$APP/.venv/bin/python" ]]; then
  ok "venv python present ($($APP/.venv/bin/python --version 2>&1))"
else
  bad "venv missing or python not executable"
fi

# ---------------------------------------------------------------------------
hdr "2. Secrets & permissions (defense-in-depth, not invincibility)"
for secret in .env google_client_secret.json google_token.json; do
  p="$APP/$secret"
  if [[ -e "$p" ]]; then
    mode=$(stat -c '%a' "$p")
    owner=$(stat -c '%U' "$p")
    if [[ "$mode" == "600" ]]; then ok "$secret is 600"; else
      warn "$secret is $mode (should be 600)"; repair_note "chmod 600 $p"
      [[ $REPAIR -eq 1 ]] && chmod 600 "$p"
    fi
    if [[ "$owner" != "$USER_NAME" ]]; then
      warn "$secret owned by $owner (should be $USER_NAME)"; repair_note "chown $USER_NAME $p"
      [[ $REPAIR -eq 1 ]] && chown "$USER_NAME:$USER_NAME" "$p"
    fi
  else
    info "$secret not present (ok if that feature isn't set up yet)"
  fi
done
# Check no secret values are world-readable via the dir
dmode=$(stat -c '%a' "$APP" 2>/dev/null || echo "?")
info "/opt/viktor dir mode: $dmode (owner should be $USER_NAME)"

# ---------------------------------------------------------------------------
hdr "3. Services & timers — wired, enabled, running/scheduled"
check_unit(){
  local unit="$1" kind="$2"   # kind = service|timer
  if ! systemctl list-unit-files "$unit" >/dev/null 2>&1 || \
     [[ -z "$(systemctl list-unit-files "$unit" 2>/dev/null | grep "$unit")" ]]; then
    bad "$unit not installed"
    [[ -e "$APP/systemd/$unit" ]] && { repair_note "cp $APP/systemd/$unit /etc/systemd/system/ && daemon-reload"; \
       [[ $REPAIR -eq 1 ]] && { cp "$APP/systemd/$unit" /etc/systemd/system/ && systemctl daemon-reload && ok "installed $unit"; }; }
    return
  fi
  local en; en=$(systemctl is-enabled "$unit" 2>/dev/null || echo "disabled")
  if [[ "$en" == "enabled" || "$en" == "static" ]]; then ok "$unit enabled"; else
    warn "$unit is $en"; repair_note "systemctl enable $unit"
    [[ $REPAIR -eq 1 ]] && systemctl enable "$unit" >/dev/null 2>&1 && ok "enabled $unit"
  fi
  if [[ "$kind" == "service" ]]; then
    local act; act=$(systemctl is-active "$unit" 2>/dev/null || echo "inactive")
    if [[ "$act" == "active" ]]; then ok "$unit active"; else
      warn "$unit is $act"; repair_note "systemctl restart $unit"
      [[ $REPAIR -eq 1 ]] && systemctl restart "$unit" && ok "restarted $unit"
    fi
  else
    if systemctl list-timers "$unit" 2>/dev/null | grep -q "$unit"; then
      local nxt; nxt=$(systemctl list-timers "$unit" --no-pager 2>/dev/null | grep "$unit" | awk '{print $1,$2}')
      ok "$unit scheduled (next: ${nxt:-unknown})"
    else
      warn "$unit not scheduled"; repair_note "systemctl start $unit"
      [[ $REPAIR -eq 1 ]] && systemctl start "$unit" && ok "started $unit"
    fi
  fi
}
check_unit viktor-bot.service service
check_unit viktor-brief.timer timer
check_unit viktor-guardian.timer timer
# update timer is optional — report honestly
if [[ -n "$(systemctl list-unit-files viktor-update.timer 2>/dev/null | grep viktor-update.timer)" ]]; then
  check_unit viktor-update.timer timer
else
  info "viktor-update.timer not installed (nightly auto-update not configured — see notes)"
fi

# ---------------------------------------------------------------------------
hdr "4. Self-recovery configuration"
botfile=/etc/systemd/system/viktor-bot.service
if [[ -e "$botfile" ]]; then
  if grep -q '^Restart=always' "$botfile"; then ok "bot has Restart=always (auto-recovers on crash)"; else
    warn "bot missing Restart=always"; repair_note "add Restart=always to [Service]"
    if [[ $REPAIR -eq 1 ]]; then
      grep -q '^Restart=' "$botfile" && sed -i 's/^Restart=.*/Restart=always/' "$botfile" \
        || sed -i '/^\[Service\]/a Restart=always' "$botfile"
      systemctl daemon-reload && ok "set Restart=always"
    fi
  fi
  grep -q '^RestartSec=' "$botfile" && ok "RestartSec set ($(grep '^RestartSec=' "$botfile" | cut -d= -f2))" \
    || info "RestartSec not set (defaults to 100ms; consider 5s to avoid hot-loop)"
else
  bad "viktor-bot.service file not found in /etc/systemd/system/"
fi
for t in viktor-brief.timer viktor-guardian.timer; do
  tf="/etc/systemd/system/$t"
  [[ -e "$tf" ]] && { grep -q 'Persistent=true' "$tf" && ok "$t Persistent=true (catches missed runs)" \
    || info "$t not Persistent (missed runs while box was off won't backfill)"; }
done

# ---------------------------------------------------------------------------
hdr "5. Security posture (hardening + exposure — NOT 'impenetrable')"
# 5a. bot runs unprivileged
if [[ -e "$botfile" ]]; then
  u=$(grep '^User=' "$botfile" | cut -d= -f2)
  [[ "$u" == "$USER_NAME" ]] && ok "bot runs as unprivileged '$USER_NAME'" || warn "bot User= is '${u:-root}' (should be $USER_NAME)"
  grep -q 'NoNewPrivileges=true' "$botfile" && ok "NoNewPrivileges=true" || warn "NoNewPrivileges not set"
  grep -q 'ProtectSystem=' "$botfile" && ok "ProtectSystem set ($(grep ProtectSystem= "$botfile" | cut -d= -f2))" || info "ProtectSystem not set"
fi
# 5b. firewall present
if command -v ufw >/dev/null 2>&1; then
  if ufw status 2>/dev/null | grep -q "Status: active"; then
    ok "ufw active"
    ufw status 2>/dev/null | grep -q "100.64.0.0/10" && ok "tailnet CIDR rule present" || info "no explicit tailnet rule (ok if default-deny + serve)"
  else
    warn "ufw installed but inactive"
  fi
else
  info "ufw not installed (check your firewall another way)"
fi
# 5c. exposure: is Mattermost port only on tailnet/localhost, not 0.0.0.0 public?
if command -v ss >/dev/null 2>&1; then
  if ss -tlnp 2>/dev/null | grep -q ':8065'; then
    bind=$(ss -tlnp 2>/dev/null | grep ':8065' | awk '{print $4}' | head -1)
    info "Mattermost listening on: $bind  (verify this is NOT a public interface)"
  fi
fi
# 5d. tailscale serve sanity
if command -v tailscale >/dev/null 2>&1; then
  tailscale serve status >/dev/null 2>&1 && ok "tailscale serve responding" || info "tailscale serve status not readable here"
fi

# ---------------------------------------------------------------------------
hdr "6. Logging & audit trail (observe everything — incl. failed access)"
# Bot/journal logging present?
if journalctl -u viktor-bot -n 1 >/dev/null 2>&1; then
  ok "journald is capturing viktor-bot logs (audit trail exists)"
  last=$(journalctl -u viktor-bot -n 1 --no-pager 2>/dev/null | tail -1)
  info "last bot log line: ${last:0:90}"
else
  warn "no journald history for viktor-bot"
fi
# Auth-attempt logging: Mattermost logs its own login attempts; surface where.
info "Mattermost login/audit logs: check the mattermost container logs"
info "  docker logs <mattermost_container> 2>&1 | grep -i 'login\\|denied\\|unauthorized'"
# SSH/host auth attempts (if exposed): point user at the real log
[[ -e /var/log/auth.log ]] && ok "host auth.log present (SSH/login attempts recorded)" \
  || info "no /var/log/auth.log (WSL may not run sshd; fine if not exposed)"

# ---------------------------------------------------------------------------
hdr "SUMMARY"
echo "  PASS: $PASS    WARN: $WARN    FAIL: $FAIL"
echo
if [[ $FAIL -gt 0 ]]; then
  echo "  → FAILures need attention. Re-run with --repair for the safe auto-fixes,"
  echo "    then address anything still failing by hand."
elif [[ $WARN -gt 0 ]]; then
  echo "  → No hard failures. WARNs are worth reviewing; --repair fixes the safe ones."
else
  echo "  → All checks passed. This means 'configured as intended' — keep watching"
  echo "    the logs. No system is impenetrable; observability is your real defense."
fi
echo
echo "  HONEST NOTES:"
echo "  • 'Self-healing' here = systemd restarts crashed services. It does NOT"
echo "    recover from a bad token, wrong config, or broken code — those need you."
echo "  • Nightly auto-update, if enabled, can break a working bot unattended."
echo "    Safer pattern: pull → health-check → only restart if healthy."
echo "  • Rotate the bot token that was shown in a screenshot earlier."
echo "  • Guardian alerts may false-positive on 403 bot-blocks; verify from the host."
exit $(( FAIL > 0 ? 1 : 0 ))
