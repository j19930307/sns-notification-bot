"""Report Cosmo Room authentication failures to the operations channel."""

import os
from pathlib import Path
import sys
import time

import requests

from youtube.scheduled import ALERT_CHANNEL_ID, ALERT_INTERVAL_SECONDS

STATE_FILE = Path.home() / ".cosmo_session_alert_time"


def report_session_failure():
    try:
        last_sent = float(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        last_sent = 0
    if 0 <= time.time() - last_sent < ALERT_INTERVAL_SECONDS:
        print("Cosmo session alert suppressed during cooldown", flush=True)
        return

    token = os.environ.get("BOT_TOKEN")
    if not token:
        print("Cosmo session alert failed: BOT_TOKEN is missing", file=sys.stderr, flush=True)
        return
    try:
        response = requests.post(
            f"https://discord.com/api/channels/{ALERT_CHANNEL_ID}/messages",
            headers={"Authorization": f"Bot {token}"},
            json={
                "content": "⚠️ Cosmo Room 登入已失效（API 回傳 401），貼文暫停更新。請重新登入 Cosmo 網站，並更新 VM 的 COSMO_USER_SESSION。持續失效時最多每小時通知一次。",
                "allowed_mentions": {"parse": []},
            },
            timeout=5,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        print(f"Cosmo session alert failed: {type(exc).__name__}", file=sys.stderr, flush=True)
        return
    try:
        STATE_FILE.write_text(str(time.time()), encoding="utf-8")
    except OSError as exc:
        print(f"Could not save Cosmo alert cooldown: {type(exc).__name__}", file=sys.stderr, flush=True)


def clear_session_failure():
    try:
        STATE_FILE.unlink(missing_ok=True)
    except OSError as exc:
        print(f"Could not clear Cosmo alert cooldown: {type(exc).__name__}", file=sys.stderr, flush=True)
