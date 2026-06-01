#!/usr/bin/env python3
"""Viktor-OSS — Mattermost adapter (fixed async websocket)"""
from __future__ import annotations
import os, json, asyncio, logging
from mattermostdriver import Driver
from . import store
from .coworker import handle
from .providers import router

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mm-main")
store.init_db()

def _required(name):
    val = os.environ.get(name)
    if not val:
        raise SystemExit(f"Missing required env var: {name}")
    return val

MM_URL = _required("MM_URL")
MM_BOT_TOKEN = _required("MM_BOT_TOKEN")
MM_SCHEME = os.environ.get("MM_SCHEME", "http")
MM_PORT = int(os.environ.get("MM_PORT", "8065"))

class ViktorMM:
    def __init__(self):
        self.driver = Driver({"url": MM_URL, "token": MM_BOT_TOKEN,
            "scheme": MM_SCHEME, "port": MM_PORT,
            "verify": MM_SCHEME == "https", "timeout": 30})
        self.bot_user_id = None
        self.bot_username = None

    def start(self):
        self.driver.login()
        me = self.driver.users.get_user("me")
        self.bot_user_id = me["id"]
        self.bot_username = me["username"]
        log.info("Logged in as @%s (%s)", self.bot_username, self.bot_user_id)
        log.info("Viktor-OSS listening on Mattermost websocket...")
        asyncio.run(self.driver.init_websocket(self._on_event))

    async def _on_event(self, raw):
        try:
            event = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            return
        if event.get("event") != "posted":
            return
        try:
            await self._handle_posted(event)
        except Exception:
            log.exception("error handling posted event")

    async def _handle_posted(self, event):
        data = event.get("data", {})
        post = json.loads(data["post"]) if isinstance(data.get("post"), str) else data.get("post", {})
        if not post:
            return
        sender_id = post.get("user_id")
        if sender_id == self.bot_user_id or post.get("props", {}).get("from_bot") == "true":
            return
        channel_id = post.get("channel_id")
        message = (post.get("message") or "").strip()
        if not message:
            return
        channel_type = data.get("channel_type")
        mentions = []
        raw_mentions = data.get("mentions")
        if raw_mentions:
            try:
                mentions = json.loads(raw_mentions)
            except (json.JSONDecodeError, TypeError):
                mentions = []
        is_dm = channel_type == "D"
        is_mention = self.bot_user_id in mentions
        if not (is_dm or is_mention):
            return
        clean = message.replace(f"@{self.bot_username}", "").strip()
        thread_root = post.get("root_id") or post.get("id")
        thread_key = f"{channel_id}:{thread_root}"
        low = clean.lower()
        if low in ("reset", "clear", "forget"):
            store.clear_thread(thread_key)
            self._post(channel_id, thread_root, "Memory cleared. :broom:")
            return
        if low in ("status", "health"):
            self._post(channel_id, thread_root, f"```\n{json.dumps(router.stats(), indent=2)}\n```")
            return
        if not clean:
            self._post(channel_id, thread_root, "Hey — what can I help with?")
            return
        try:
            result = await handle(thread_key, clean)
            footer = f"\n\n_via {result['provider']} ({result['model']})"
            self._post(channel_id, thread_root, result["text"] + footer)
        except Exception as e:
            log.exception("coworker handle failed")
            self._post(channel_id, thread_root, f":warning: All providers failed: `{e}`")

    def _post(self, channel_id, root_id, message):
        options = {"channel_id": channel_id, "message": message}
        if root_id:
            options["root_id"] = root_id
        self.driver.posts.create_post(options=options)

def main():
    bot = ViktorMM()
    try:
        bot.start()
    except KeyboardInterrupt:
        log.info("shutting down")

if __name__ == "__main__":
    main()
