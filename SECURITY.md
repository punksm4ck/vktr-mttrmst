# Security Policy

## ⚠️ Bring your own keys — never commit secrets

Viktor-OSS holds API keys and tokens to do its job. **You must supply your own**
via a local `.env` file, which is gitignored. Never commit real credentials.

Before pushing to any public remote:
1. Confirm `.env`, `.env.mattermost`, and any `*token*.json` / `*secret*.json`
   are **not** tracked (`git ls-files | grep -i 'env\|token\|secret'` returns nothing
   but the `.example` files).
2. Run `bash check_secrets.sh` and get a green result.
3. Check git **history**, not just the working tree: `git log -p | grep -iE 'gsk_|sk-ant-|AIza|password'`.
   If anything real ever landed in a commit, scrub history (e.g. `git filter-repo`)
   or start a fresh repo — deleting in a later commit does NOT remove it from history.
4. **Rotate any credential that was ever exposed** (shown in a screenshot, pasted in
   chat/logs, committed and pushed). Treat exposed-then-public keys as compromised.

## Honest scope of the security model

This project hardens and observes; it is **not** "impenetrable." No software is.
- The bot runs as an unprivileged user with systemd sandboxing.
- Secrets are read from the environment, never hardcoded; the LLM router redacts
  key patterns from logged output.
- Remote access is intended to run over a private overlay network (e.g. Tailscale),
  not exposed to the public internet.

The website "guardian" feature monitors and **alerts**; it does **not** auto-restart
or modify live sites. Remediation is human-gated by design. Do not wire it to take
unattended action on production infrastructure.

## Reporting

This is a personal open-source project provided as-is (see LICENSE). If you find a
vulnerability, open an issue describing it (without including any live secrets).
