import asyncio
import os
import unittest
from unittest.mock import Mock, patch

import requests

from cosmo import main, session_alert


class FakeResponse:
    def __init__(self, status):
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def json(self):
        return {"posts": []}


class CosmoSessionAlertTests(unittest.TestCase):
    def test_authentication_failure_only_and_recovery(self):
        env = {"COSMO_USER_SESSION": "test", "COSMO_ROOM_DISCORD_CHANNEL_ID": "1"}
        with patch.dict(os.environ, env), \
             patch.object(main, "report_session_failure") as report, \
             patch.object(main, "clear_session_failure") as clear:
            for status in (401, 403, 500, 200):
                session = Mock()
                session.get.return_value = FakeResponse(status)
                asyncio.run(main.process_cosmo_room_posts(Mock(), session))
            report.assert_called_once_with()
            clear.assert_called_once_with()

    def test_alert_cooldown_and_retry_after_delivery_failure(self):
        state = {}
        state_file = Mock()
        def read_state(**kwargs):
            if "value" not in state:
                raise FileNotFoundError
            return state["value"]
        state_file.read_text.side_effect = read_state
        state_file.write_text.side_effect = lambda value, **kwargs: state.update(value=value)
        state_file.unlink.side_effect = lambda **kwargs: state.clear()
        with patch.object(session_alert, "STATE_FILE", state_file), \
             patch.dict(os.environ, {"BOT_TOKEN": "test"}), \
             patch.object(session_alert.time, "time", return_value=10000), \
             patch.object(session_alert.requests, "post") as post:
            post.side_effect = requests.ConnectionError()
            session_alert.report_session_failure()
            self.assertFalse(state)
            post.side_effect = None
            post.return_value.raise_for_status.return_value = None
            session_alert.report_session_failure()
            session_alert.report_session_failure()
            self.assertEqual(post.call_count, 2)
            self.assertEqual(post.call_args.args[0], f"https://discord.com/api/channels/{session_alert.ALERT_CHANNEL_ID}/messages")
            session_alert.clear_session_failure()
            session_alert.report_session_failure()
            self.assertEqual(post.call_count, 3)


if __name__ == "__main__":
    unittest.main()
