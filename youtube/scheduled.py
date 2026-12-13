"""Run the YouTube schedule and report failures to the operations channel."""
import os
from pathlib import Path
import subprocess
import sys
import time

from dotenv import load_dotenv
import requests

ALERT_CHANNEL_ID = "1580881520523219005"
ALERT_INTERVAL_SECONDS = 3600
RUN_TIMEOUT_SECONDS = 170
STATE_FILE = Path.home() / ".youtube_schedule_alert_time"


def report_failure(reason):
    try:
        last_sent = float(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        last_sent = 0
    except (OSError, ValueError):
        last_sent = 0
    if 0 <= time.time() - last_sent < ALERT_INTERVAL_SECONDS:
        print("YouTube error alert suppressed during cooldown", flush=True)
        return
    token = os.environ.get("BOT_TOKEN")
    if not token:
        print("YouTube error alert failed: BOT_TOKEN is missing", file=sys.stderr, flush=True)
        return
    try:
        response = requests.post(
            f"https://discord.com/api/channels/{ALERT_CHANNEL_ID}/messages",
            headers={"Authorization": f"Bot {token}"},
            json={"content": f"⚠️ YouTube 排程執行失敗（{reason}）。請查看 VM 的 ~/cron.log。相同持續錯誤最多每小時通知一次。", "allowed_mentions": {"parse": []}},
            timeout=5,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        print(f"YouTube error alert failed: {type(exc).__name__}", file=sys.stderr, flush=True)
        return
    try:
        STATE_FILE.write_text(str(time.time()), encoding="utf-8")
    except OSError as exc:
        print(f"Could not save YouTube alert cooldown: {type(exc).__name__}", file=sys.stderr, flush=True)


def main():
    load_dotenv()
    try:
        result = subprocess.run([sys.executable, "-u", "-m", "youtube.main"], timeout=RUN_TIMEOUT_SECONDS, check=False)
        status = result.returncode
        reason = f"結束代碼 {status}"
    except subprocess.TimeoutExpired:
        status = 124
        reason = f"超過 {RUN_TIMEOUT_SECONDS} 秒"
    except OSError as exc:
        status = 1
        reason = "無法啟動排程"
        print(f"Could not start YouTube schedule: {type(exc).__name__}", file=sys.stderr, flush=True)
    if status:
        report_failure(reason)
    else:
        try:
            STATE_FILE.unlink(missing_ok=True)
        except OSError as exc:
            print(f"Could not clear YouTube alert cooldown: {type(exc).__name__}", file=sys.stderr, flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
