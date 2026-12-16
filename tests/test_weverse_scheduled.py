import importlib.util
import subprocess
import unittest
from unittest.mock import Mock, patch


class DeploymentTests(unittest.TestCase):
    def test_cron_runs_alert_wrapper_inside_existing_lock(self):
        from pathlib import Path
        workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/deploy.yml').read_text(encoding='utf-8')
        self.assertIn('flock -n ~/.weverse-poll.lock ./venv/bin/python -m weverse.scheduled', workflow)


class ScheduledTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('weverse.scheduled'), 'scheduled failure reporter is missing')
        from weverse import scheduled
        self.worker = scheduled
        self.state = Mock()
        self.state.read_text.side_effect = FileNotFoundError()
        self.patches = [patch.object(scheduled, 'STATE_FILE', self.state),
                        patch.object(scheduled, 'load_dotenv'),
                        patch.dict('os.environ', {'BOT_TOKEN': 'test-token'}),
                        patch.object(scheduled.time, 'time', return_value=10000),
                        patch.object(scheduled.subprocess, 'run'),
                        patch.object(scheduled.requests, 'post')]
        self.mocks = [p.start() for p in self.patches]
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])
        self.process = self.mocks[4]
        self.post = self.mocks[5]

    def test_success_clears_cooldown_without_alert(self):
        self.process.return_value.returncode = 0
        self.assertEqual(self.worker.main(), 0)
        self.assertEqual(self.process.call_args.args[0][1:], ['-u', '-m', 'weverse.main'])
        self.assertEqual(self.process.call_args.kwargs['timeout'], 270)
        self.post.assert_not_called()
        self.state.unlink.assert_called_once_with(missing_ok=True)

    def test_failed_worker_alert_is_sanitized(self):
        self.process.return_value.returncode = 1
        self.assertEqual(self.worker.main(), 1)
        args, kwargs = self.post.call_args
        self.assertIn(self.worker.ALERT_CHANNEL_ID, args[0])
        self.assertEqual(kwargs['json']['allowed_mentions'], {'parse': []})
        self.assertIn('cron_weverse.log', kwargs['json']['content'])
        self.assertNotIn('test-token', kwargs['json']['content'])
        self.state.write_text.assert_called_once()

    def test_timeout_reports_and_returns_failure(self):
        self.process.side_effect = subprocess.TimeoutExpired('https://secret.invalid/?signature=SECRET', 270)
        self.assertEqual(self.worker.main(), 124)
        self.assertNotIn('SECRET', str(self.post.call_args))

    def test_cooldown_suppresses_duplicate(self):
        self.process.return_value.returncode = 1
        self.state.read_text.side_effect = None
        self.state.read_text.return_value = '9900'
        self.assertEqual(self.worker.main(), 1)
        self.post.assert_not_called()

    def test_failed_alert_does_not_mask_worker_failure_or_start_cooldown(self):
        self.process.return_value.returncode = 7
        self.post.side_effect = self.worker.requests.RequestException('SECRET https://secret.invalid')
        with patch('sys.stderr') as stderr:
            self.assertEqual(self.worker.main(), 7)
        self.state.write_text.assert_not_called()
        self.assertNotIn('SECRET', str(stderr.write.call_args_list))

    def test_process_start_failure_alerts_without_exposing_exception(self):
        self.process.side_effect = OSError('SECRET https://secret.invalid')
        with patch('sys.stderr') as stderr:
            self.assertEqual(self.worker.main(), 1)
        self.post.assert_called_once()
        self.assertNotIn('SECRET', str(stderr.write.call_args_list) + str(self.post.call_args))

    def test_worker_failures_trigger_alert_without_advancing_failed_cursor(self):
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from weverse import main as weverse_main
        import firebase_admin
        from firebase_admin import credentials, firestore
        import sns_core

        for stage in ('firebase', 'api', 'discord', 'save'):
            with self.subTest(stage=stage):
                doc = Mock(id='Artist')
                doc.to_dict.return_value = {'artist_name': 'Artist', 'community_id': '33',
                    'discord_channel_id': '123', 'subscribed_at': datetime.fromtimestamp(1, timezone.utc)}
                db = Mock()
                db.collection.return_value.stream.return_value = [doc]
                api = Mock()
                api.fetch_page.return_value = [{'postId': 'p', 'publishedAt': 1500}]
                error = RuntimeError('SECRET https://secret.invalid/?signature=SECRET')
                if stage == 'api': api.fetch_page.side_effect = error
                if stage == 'save': doc.reference.update.side_effect = error
                def execute(*args, **kwargs):
                    try:
                        weverse_main.main()
                        return SimpleNamespace(returncode=0)
                    except Exception:
                        return SimpleNamespace(returncode=1)
                with patch.dict('os.environ', {'FIREBASE_ADMIN_KEY': 'test'}), \
                     patch('dotenv.load_dotenv'), patch.object(sns_core, 'decode_base64_json', return_value={}), \
                     patch.object(credentials, 'Certificate', return_value=Mock()), \
                     patch.object(firebase_admin, 'initialize_app', side_effect=error if stage == 'firebase' else None), \
                     patch.object(firestore, 'client', return_value=db), \
                     patch.object(weverse_main, 'WeverseAPI', return_value=api), \
                     patch.object(weverse_main, 'resolve_weverse_emoji', return_value=''), \
                     patch.object(weverse_main, 'send_post', side_effect=error if stage == 'discord' else None), \
                     patch.object(self.worker.subprocess, 'run', side_effect=execute):
                    self.post.reset_mock()
                    self.state.write_text.reset_mock()
                    self.assertEqual(self.worker.main(), 1)
                    self.post.assert_called_once()
                    self.assertNotIn('SECRET', str(self.post.call_args))
                    if stage in ('api', 'discord'):
                        doc.reference.update.assert_not_called()

    def test_missing_token_reports_delivery_failure(self):
        self.process.return_value.returncode = 1
        with patch.dict('os.environ', {}, clear=True), patch('sys.stderr') as stderr:
            self.assertEqual(self.worker.main(), 1)
        self.post.assert_not_called()
        self.assertIn('BOT_TOKEN', str(stderr.write.call_args_list))
        self.state.write_text.assert_not_called()
