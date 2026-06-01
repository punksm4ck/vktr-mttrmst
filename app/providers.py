"""
Multi-provider LLM router with rotating API keys, automatic failover,
rate limiting, input sanitization, and security audit logging.

Provider order: Groq -> Gemini -> Claude (last resort).
Keys rotate round-robin; unhealthy keys are temporarily benched.

Environment variables (comma-separated for multiple keys):
    GROQ_API_KEYS=key1,key2,...
    GEMINI_API_KEYS=key1,key2,...
    ANTHROPIC_API_KEYS=key1,key2,...
    GROQ_MODEL    (default: llama-3.3-70b-versatile)
    GEMINI_MODEL  (default: gemini-2.0-flash)
    CLAUDE_MODEL  (default: claude-sonnet-4-20250514)
    PROVIDER_ORDER (default: groq,gemini,claude)

Security controls:
    VIKTOR_MAX_INPUT_CHARS   (default: 8000)  — input truncation limit
    VIKTOR_RATE_LIMIT_RPM    (default: 20)    — per-user requests per minute
    VIKTOR_RATE_LIMIT_RPH    (default: 200)   — per-user requests per hour
"""
from __future__ import annotations

import os
import re
import time
import logging
import threading
import itertools
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Optional

import httpx

# ---------------------------------------------------------------------------
# Logging — structured, never emits key material
# ---------------------------------------------------------------------------
log = logging.getLogger("providers")

def _redact(text: str) -> str:
    """Redact any string that looks like an API key from log output."""
    # Groq: gsk_...
    text = re.sub(r'gsk_[A-Za-z0-9]{20,}', 'gsk_***REDACTED***', text)
    # Gemini: AQ.Ab8...
    text = re.sub(r'AQ\.Ab[A-Za-z0-9_\-]{10,}', 'AQ.***REDACTED***', text)
    # Anthropic: sk-ant-...
    text = re.sub(r'sk-ant-[A-Za-z0-9\-]{20,}', 'sk-ant-***REDACTED***', text)
    # Generic bearer tokens in URLs or headers
    text = re.sub(r'key=[A-Za-z0-9_\-]{20,}', 'key=***REDACTED***', text)
    return text

class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        original = super().format(record)
        return _redact(original)

def _install_redacting_formatter():
    """Install redacting formatter on all handlers for this module's logger."""
    fmt = RedactingFormatter(
        fmt='%(asctime)s [%(name)s] [%(levelname)s] %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    root = logging.getLogger()
    for handler in root.handlers:
        handler.setFormatter(fmt)

_install_redacting_formatter()

# Security audit logger — goes to a separate file via journald SYSLOG_IDENTIFIER
sec_log = logging.getLogger("viktor-security")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
COOLDOWN_SECONDS   = 60
REQUEST_TIMEOUT    = 60.0
MAX_INPUT_CHARS    = int(os.environ.get("VIKTOR_MAX_INPUT_CHARS", "8000"))
RATE_LIMIT_RPM     = int(os.environ.get("VIKTOR_RATE_LIMIT_RPM", "20"))
RATE_LIMIT_RPH     = int(os.environ.get("VIKTOR_RATE_LIMIT_RPH", "200"))


def _load_keys(var: str) -> list[str]:
    raw = os.environ.get(var, "")
    return [k.strip() for k in raw.split(",") if k.strip()]


# ---------------------------------------------------------------------------
# Rate limiter — per user_id, sliding window
# ---------------------------------------------------------------------------
class RateLimiter:
    def __init__(self, rpm: int = RATE_LIMIT_RPM, rph: int = RATE_LIMIT_RPH):
        self._rpm = rpm
        self._rph = rph
        self._minute_windows: dict[str, deque] = defaultdict(deque)
        self._hour_windows:   dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, user_id: str) -> tuple[bool, str]:
        """Returns (allowed, reason). Thread-safe."""
        now = time.time()
        with self._lock:
            mw = self._minute_windows[user_id]
            hw = self._hour_windows[user_id]
            # Evict expired
            while mw and now - mw[0] > 60:
                mw.popleft()
            while hw and now - hw[0] > 3600:
                hw.popleft()
            if len(mw) >= self._rpm:
                sec_log.warning("RATE_LIMIT user=%s window=minute count=%d limit=%d",
                                user_id, len(mw), self._rpm)
                return False, f"Rate limit: {self._rpm} requests/minute exceeded. Try again shortly."
            if len(hw) >= self._rph:
                sec_log.warning("RATE_LIMIT user=%s window=hour count=%d limit=%d",
                                user_id, len(hw), self._rph)
                return False, f"Rate limit: {self._rph} requests/hour exceeded. Try again later."
            mw.append(now)
            hw.append(now)
            return True, ""

    def stats(self, user_id: str) -> dict:
        now = time.time()
        with self._lock:
            mw = self._minute_windows[user_id]
            hw = self._hour_windows[user_id]
            return {
                "rpm_used": sum(1 for t in mw if now - t <= 60),
                "rph_used": sum(1 for t in hw if now - t <= 3600),
                "rpm_limit": self._rpm,
                "rph_limit": self._rph,
            }


# ---------------------------------------------------------------------------
# Input sanitization
# ---------------------------------------------------------------------------
def sanitize_input(text: str, user_id: str = "unknown") -> str:
    """Truncate oversized input and log the event."""
    if len(text) > MAX_INPUT_CHARS:
        sec_log.warning("INPUT_TRUNCATED user=%s original_len=%d limit=%d",
                        user_id, len(text), MAX_INPUT_CHARS)
        text = text[:MAX_INPUT_CHARS] + "\n[... input truncated for safety ...]"
    return text


def sanitize_messages(messages: list[dict], user_id: str = "unknown") -> list[dict]:
    """Sanitize all message contents."""
    sanitized = []
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str):
            content = sanitize_input(content, user_id)
        sanitized.append({**m, "content": content})
    return sanitized


# ---------------------------------------------------------------------------
# Key pool
# ---------------------------------------------------------------------------
@dataclass
class KeyState:
    key: str
    benched_until: float = 0.0
    fail_count: int = 0
    ok_count: int = 0

    def is_available(self) -> bool:
        return time.time() >= self.benched_until

    @property
    def masked(self) -> str:
        return f"...{self.key[-4:]}" if len(self.key) >= 4 else "****"


class KeyPool:
    """Thread-safe round-robin pool that benches failing keys."""

    def __init__(self, keys: list[str]):
        self._states = [KeyState(k) for k in keys]
        self._cycle = itertools.cycle(range(len(self._states))) if keys else None
        self._lock = threading.Lock()

    def __bool__(self) -> bool:
        return bool(self._states)

    def __len__(self) -> int:
        return len(self._states)

    def next_key(self) -> Optional[KeyState]:
        with self._lock:
            if not self._states:
                return None
            for _ in range(len(self._states)):
                idx = next(self._cycle)
                st = self._states[idx]
                if st.is_available():
                    return st
            return None  # all benched

    def report(self, st: KeyState, ok: bool, provider: str = ""):
        with self._lock:
            if ok:
                st.ok_count += 1
                st.fail_count = 0
                st.benched_until = 0.0
                log.debug("provider=%s key=%s status=ok ok_total=%d",
                          provider, st.masked, st.ok_count)
            else:
                st.fail_count += 1
                st.benched_until = time.time() + COOLDOWN_SECONDS
                sec_log.warning("KEY_BENCHED provider=%s key=%s fail_count=%d bench_until=+%ds",
                                provider, st.masked, st.fail_count, COOLDOWN_SECONDS)

    def available_count(self) -> int:
        with self._lock:
            return sum(1 for s in self._states if s.is_available())

    def stats(self) -> list[dict]:
        with self._lock:
            return [
                {
                    "key": s.masked,
                    "available": s.is_available(),
                    "benched_until": s.benched_until if not s.is_available() else None,
                    "ok": s.ok_count,
                    "fail": s.fail_count,
                }
                for s in self._states
            ]


# ---------------------------------------------------------------------------
# Provider + Router
# ---------------------------------------------------------------------------
@dataclass
class Provider:
    name: str
    pool: KeyPool
    model: str


class LLMRouter:
    def __init__(self):
        self.groq = Provider(
            "groq",
            KeyPool(_load_keys("GROQ_API_KEYS")),
            os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile"),
        )
        self.gemini = Provider(
            "gemini",
            KeyPool(_load_keys("GEMINI_API_KEYS")),
            os.environ.get("GEMINI_MODEL", "gemini-2.0-flash"),
        )
        self.claude = Provider(
            "claude",
            KeyPool(_load_keys("ANTHROPIC_API_KEYS")),
            os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-20250514"),
        )
        self._by_name = {
            "groq": self.groq,
            "gemini": self.gemini,
            "claude": self.claude,
        }
        order_str = os.environ.get("PROVIDER_ORDER", "groq,gemini,claude")
        self.order = [n.strip() for n in order_str.split(",") if n.strip() in self._by_name]
        self._rate_limiter = RateLimiter()

        # Log startup key inventory (masked)
        for name, prov in self._by_name.items():
            log.info("provider=%s model=%s keys=%d", name, prov.model, len(prov.pool))
        log.info("provider_order=%s", self.order)

        if self.claude.pool:
            sec_log.info("CLAUDE_KEY_LOADED keys=%d (last-resort only)", len(self.claude.pool))

    def stats(self) -> dict:
        return {
            p.name: {
                "model": p.model,
                "keys_total": len(p.pool),
                "keys_available": p.pool.available_count(),
                "keys": p.pool.stats(),
            }
            for p in self._by_name.values()
        }

    async def chat(
        self,
        system: str,
        messages: list[dict],
        max_tokens: int = 1024,
        temperature: float = 0.4,
        user_id: str = "unknown",
    ) -> dict:
        """
        Try providers in order; rotate/failover keys.
        Returns {text, provider, model}.
        Raises RuntimeError if all providers exhausted.
        """
        # Rate limiting
        allowed, reason = self._rate_limiter.check(user_id)
        if not allowed:
            raise RuntimeError(reason)

        # Sanitize inputs
        messages = sanitize_messages(messages, user_id)
        system = sanitize_input(system, user_id)

        errors = []
        claude_used = False

        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
            for name in self.order:
                prov = self._by_name[name]
                if not prov.pool:
                    log.debug("provider=%s skipped: no keys configured", name)
                    continue

                available = prov.pool.available_count()
                if available == 0:
                    sec_log.warning("PROVIDER_EXHAUSTED provider=%s all_keys_benched=true", name)
                    continue

                if name == "claude":
                    sec_log.warning(
                        "CLAUDE_FALLBACK_TRIGGERED user=%s prior_providers=%s",
                        user_id,
                        [n for n in self.order if n != "claude"],
                    )
                    claude_used = True

                attempts = max(1, len(prov.pool._states))
                for attempt in range(attempts):
                    st = prov.pool.next_key()
                    if st is None:
                        break
                    try:
                        log.debug("provider=%s key=%s attempt=%d user=%s",
                                  name, st.masked, attempt + 1, user_id)
                        text = await self._call(
                            client, name, st.key, prov.model,
                            system, messages, max_tokens, temperature,
                        )
                        prov.pool.report(st, ok=True, provider=name)
                        log.info("provider=%s model=%s user=%s tokens_approx=%d",
                                 name, prov.model, user_id, len(text) // 4)
                        return {"text": text, "provider": name, "model": prov.model}
                    except httpx.HTTPStatusError as e:
                        status = e.response.status_code
                        prov.pool.report(st, ok=False, provider=name)
                        # 429 = rate limit, 401/403 = auth failure
                        if status in (401, 403):
                            sec_log.error("AUTH_FAILURE provider=%s key=%s status=%d",
                                          name, st.masked, status)
                        elif status == 429:
                            sec_log.warning("RATE_LIMITED provider=%s key=%s",
                                            name, st.masked)
                        errors.append(f"{name}:HTTP{status}")
                        log.warning("provider=%s key=%s http_status=%d", name, st.masked, status)
                    except Exception as e:  # noqa: BLE001
                        prov.pool.report(st, ok=False, provider=name)
                        # Redact before logging
                        safe_err = _redact(str(e))
                        errors.append(f"{name}:{type(e).__name__}")
                        log.warning("provider=%s key=%s error=%s", name, st.masked, safe_err)

        sec_log.error(
            "ALL_PROVIDERS_EXHAUSTED user=%s providers_tried=%s error_count=%d",
            user_id, self.order, len(errors),
        )
        # Never leak key material in the error surfaced to users
        raise RuntimeError(
            f"All providers exhausted ({len(errors)} attempts). "
            "Check logs for details."
        )

    async def _call(
        self, client, name, key, model, system, messages, max_tokens, temperature
    ) -> str:
        if name == "groq":
            return await self._openai_style(
                client,
                "https://api.groq.com/openai/v1/chat/completions",
                {"Authorization": f"Bearer {key}"},
                model, system, messages, max_tokens, temperature,
            )
        if name == "claude":
            return await self._anthropic(
                client, key, model, system, messages, max_tokens, temperature
            )
        if name == "gemini":
            return await self._gemini(
                client, key, model, system, messages, max_tokens, temperature
            )
        raise ValueError(f"Unknown provider: {name}")

    async def _openai_style(
        self, client, url, headers, model, system, messages, max_tokens, temperature
    ) -> str:
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": [{"role": "system", "content": system}, *messages],
        }
        r = await client.post(url, headers=headers, json=body)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

    async def _anthropic(
        self, client, key, model, system, messages, max_tokens, temperature
    ) -> str:
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "system": system,
            "messages": messages,
        }
        r = await client.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            json=body,
        )
        r.raise_for_status()
        parts = [
            b["text"] for b in r.json().get("content", []) if b.get("type") == "text"
        ]
        return "".join(parts)

    async def _gemini(
        self, client, key, model, system, messages, max_tokens, temperature
    ) -> str:
        contents = []
        for m in messages:
            role = "model" if m["role"] == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": m["content"]}]})
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={key}"
        )
        body = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {
                "maxOutputTokens": max_tokens,
                "temperature": temperature,
            },
        }
        r = await client.post(url, json=body)
        r.raise_for_status()
        cand = r.json()["candidates"][0]
        return "".join(p.get("text", "") for p in cand["content"]["parts"])


router = LLMRouter()
