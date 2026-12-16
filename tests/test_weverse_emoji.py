import unittest
from unittest.mock import Mock, patch

import requests
from weverse import main as worker


class ApplicationEmojiTests(unittest.TestCase):
    def execute_run(self, responses):
        sent = Mock()
        post = {'shareUrl': 'https://weverse.io/a/b', 'publishedAt': 2000,
                'orderedAttachments': [{'type': 'photo', 'data': {'url': f'https://phinf.wevpstatic.net/{i}.jpg'}} for i in range(21)]}
        def run(db, fetch, send):
            send('123', post)
            send('123', post)
        with patch.dict('os.environ', {'BOT_TOKEN': 'sensitive-token', 'FIREBASE_ADMIN_KEY': 'fake'}), \
             patch('dotenv.load_dotenv'), patch('sns_core.decode_base64_json', return_value={}), \
             patch('firebase_admin.credentials.Certificate'), patch('firebase_admin.initialize_app'), \
             patch('firebase_admin.firestore.client'), patch.object(worker, 'WeverseAPI'), \
             patch.object(worker, 'run', side_effect=run), patch.object(worker, 'post_components', sent), \
             patch.object(worker.requests, 'get', side_effect=responses) as get:
            worker.main()
        return sent, get

    @staticmethod
    def response(data):
        result = Mock()
        result.json.return_value = data
        return result

    def test_resolves_current_application_each_run_and_uses_it_for_every_card(self):
        for app_id, emoji_id in [('111111111111111111', '222222222222222222'), ('333333333333333333', '444444444444444444')]:
            with self.subTest(app_id=app_id):
                sent, get = self.execute_run([self.response({'id': app_id}), self.response({'items': [
                    {'name': 'other', 'id': '999'}, {'name': 'sns_weverse', 'id': emoji_id}]})])
                self.assertEqual(get.call_count, 2)
                self.assertEqual(get.call_args_list[0].args[0], 'https://discord.com/api/v10/oauth2/applications/@me')
                self.assertEqual(get.call_args_list[1].args[0], f'https://discord.com/api/v10/applications/{app_id}/emojis')
                for call in get.call_args_list:
                    self.assertGreater(call.kwargs['timeout'], 0)
                    self.assertEqual(call.kwargs['headers']['Authorization'], 'Bot sensitive-token')
                self.assertEqual(sent.call_count, 2)
                for call in sent.call_args_list:
                    self.assertEqual(len(call.kwargs['components']), 3)
                    for card in call.kwargs['components']:
                        self.assertEqual(card['components'][-1]['content'], f'-# <:sns_weverse:{emoji_id}> Weverse · <t:2:s>')

    def test_missing_or_failed_lookup_falls_back_without_leaking_token(self):
        cases = [
            [self.response({'id': '111'}), self.response({'items': []})],
            [requests.Timeout('sensitive-token')],
            [self.response({'id': '111'}), requests.ConnectionError('sensitive-token')],
        ]
        for responses in cases:
            with self.subTest(responses=responses), patch('logging.warning') as warning, patch('logging.error') as error:
                sent, _ = self.execute_run(responses)
                self.assertEqual(sent.call_count, 2)
                self.assertTrue(warning.called)
                for call in sent.call_args_list:
                    for card in call.kwargs['components']:
                        self.assertEqual(card['components'][-1]['content'], '-# Weverse · <t:2:s>')
                self.assertNotIn('sensitive-token', str(warning.call_args_list) + str(error.call_args_list))
