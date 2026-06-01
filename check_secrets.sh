#!/usr/bin/env bash
# =============================================================================
# check_secrets.sh — Pre-publish secret scanner for Viktor-OSS
#
# Run this BEFORE every `git add`/commit/push. It scans the tree (or staged
# files) for credential patterns and EXITS NON-ZERO if it finds any, so you
# cannot accidentally publish a live secret.
#
#   bash check_secrets.sh           # scan whole working tree
#   bash check_secrets.sh --staged  # scan only git-staged files (use as a hook)
#
# Install as a pre-commit hook (recommended):
#   cp check_secrets.sh .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit
#   (edit the hook to call: bash check_secrets.sh --staged)
#
# NOTE: This is a safety net, not a guarantee. It catches common patterns.
# It does NOT replace: a correct .gitignore, rotating exposed keys, and
# checking git HISTORY (git log -p) before a first push.
# =============================================================================
set -uo pipefail

STAGED=0
[[ "${1:-}" == "--staged" ]] && STAGED=1

# Credential patterns (extend as needed)
declare -a PATTERNS=(
  'gsk_[A-Za-z0-9]{20,}'                 # Groq
  'sk-ant-[A-Za-z0-9_-]{20,}'            # Anthropic
  'AIza[A-Za-z0-9_-]{30,}'               # Google API key
  'ya29\.[A-Za-z0-9_-]+'                 # Google OAuth access token
  '1//[A-Za-z0-9_-]{20,}'                # Google refresh token
  'xox[baprs]-[A-Za-z0-9-]{10,}'         # Slack token
  '-----BEGIN [A-Z ]*PRIVATE KEY-----'   # private keys
  'password\s*[:=]\s*["'\'']?[^"'\'' ]{8,}'  # password = ...
)

# Files that legitimately contain placeholder/redaction strings — skip them
declare -a ALLOW=(
  '.env.example'
  '.env.mattermost.example'
  'check_secrets.sh'
  'README.md'
  'SECURITY.md'
)

is_allowed(){ for a in "${ALLOW[@]}"; do [[ "$1" == *"$a" ]] && return 0; done; return 1; }

if [[ $STAGED -eq 1 ]]; then
  mapfile -t FILES < <(git diff --cached --name-only --diff-filter=ACM 2>/dev/null)
else
  mapfile -t FILES < <(git ls-files 2>/dev/null || find . -type f \
    -not -path './.git/*' -not -path './.venv/*' -not -path '*/__pycache__/*')
fi

HITS=0
for f in "${FILES[@]}"; do
  [[ -f "$f" ]] || continue
  is_allowed "$f" && continue
  # Skip obvious binaries
  file "$f" 2>/dev/null | grep -qi 'text\|empty\|json\|script\|source' || continue
  for pat in "${PATTERNS[@]}"; do
    if grep -nEI "$pat" "$f" >/dev/null 2>&1; then
      echo "  ⛔ POSSIBLE SECRET in $f :"
      grep -nEI "$pat" "$f" | sed 's/^/      /' | head -3
      HITS=$((HITS+1))
    fi
  done
done

# Also flag if any secret FILES are tracked at all
for danger in .env .env.mattermost google_token.json google_client_secret.json; do
  if git ls-files --error-unmatch "$danger" >/dev/null 2>&1; then
    echo "  ⛔ SECRET FILE TRACKED BY GIT: $danger  (must be gitignored + removed)"
    HITS=$((HITS+1))
  fi
done

echo
if [[ $HITS -gt 0 ]]; then
  echo "❌ BLOCKED: $HITS potential secret(s) found. Do NOT commit/push."
  echo "   Fix: move secrets to .env (gitignored), use .env.example with placeholders,"
  echo "   rotate anything that was real, then re-run."
  exit 1
else
  echo "✅ No secret patterns detected in the scanned files."
  echo "   Still verify manually: (1) git log -p shows no secrets in history,"
  echo "   (2) you've rotated any key ever shown publicly, (3) .gitignore is committed."
  exit 0
fi
