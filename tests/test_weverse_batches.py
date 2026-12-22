import os
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from weverse.bot import poll_subscription
from weverse.main import send_post
from weverse.video import MAX_BYTES


def photo(i):
    return {'type': 'photo', 'data': {'url': f'https://phinf.wevpstatic.net/{i}.jpg'}}


def video(i):
    return {'type': 'video', 'data': {'id': i}}


def post(items):
    return {'postId': 'p', 'publishedAt': 2000, 'shareUrl': 'https://weverse.io/a/b',
            'author': {'profileName': '@everyone'}, 'orderedAttachments': items}


def events(payloads):
    result = []
    for payload in payloads:
        for card in payload['components']:
            for component in card['components']:
                if component['type'] == 12:
                    result.extend(item['media']['url'] for item in component['items'])
                elif component['type'] == 10 and 'Video unavailable' in component['content']:
                    result.append('unavailable')
    return result


class BatchTests(unittest.TestCase):
    def setUp(self):
        if self._testMethodName != 'test_lookup_failure_large_video_does_not_advance_cursor':
            lookup = patch('sns_core.clients.discord_cards._channel_upload_limit', return_value=20 * 1024 * 1024)
            lookup.start()
            self.addCleanup(lookup.stop)

    def test_lookup_failure_large_video_does_not_advance_cursor(self):
        import requests
        sent, save = Mock(), Mock()
        subscription = {'subscribed_at': datetime.fromtimestamp(0, timezone.utc),
                        'discord_channel_id': '123', 'community_id': '1'}
        def download(data, file, limit):
            return False if limit < 21 * 1024 * 1024 else True
        with patch.dict('os.environ', {'BOT_TOKEN': 'test'}), \
             patch('sns_core.clients.discord_cards.requests.get', side_effect=requests.Timeout('private')):
            with self.assertRaisesRegex(RuntimeError, 'upload limit'):
                poll_subscription(subscription, lambda community: [post([video('a')])],
                                  lambda channel, item: send_post(channel, item, sent, download), save)
        sent.assert_not_called()
        save.assert_not_called()

    def test_many_photos_and_exact_multiples(self):
        for count in (17, 18, 20, 21):
            with self.subTest(count=count):
                sent = Mock()
                send_post('123', post([photo(i) for i in range(count)]), sent)
                payloads = [call.kwargs for call in sent.call_args_list]
                self.assertEqual(events(payloads), [photo(i)['data']['url'] for i in range(count)])
                self.assertEqual(len(payloads), 1)
                self.assertEqual(len(payloads[0]['components']), (count + 9) // 10)
                for index, card in enumerate(payloads[0]['components']):
                    self.assertEqual(payloads[0]['allowed_mentions'], {'parse': []})
                    components = card['components']
                    if index == 0:
                        self.assertIn('https://weverse.io/a/b', str(components))
                    else:
                        self.assertEqual(components[0]['type'], 12)
                    self.assertIn('Weverse', components[-1]['content'])
                    galleries = [c for c in components if c['type'] == 12]
                    self.assertLessEqual(len(galleries[0]['items']), 10)

    def test_mixed_size_split_and_unavailable_in_order(self):
        payloads, limits = [], []
        def download(data, file, limit):
            limits.append(limit)
            if data['id'] == 'large':
                return False
            file.write(b'x' * (13 * 1024 * 1024))
            return True
        def send(**payload):
            payloads.append(payload)
            self.assertLessEqual(sum(os.fstat(f.fileno()).st_size for f in payload.get('files', [])), 24 * 1024 * 1024 + 512 * 1024)
        send_post('123', post([photo(0), video('a'), video('b'), photo(1), video('large'), photo(2)]), send, download)
        self.assertEqual(limits, [20 * 1024 * 1024] * 3)
        self.assertEqual(events(payloads), [photo(0)['data']['url'], 'attachment://video0.mp4',
                         'attachment://video0.mp4', photo(1)['data']['url'], 'unavailable', photo(2)['data']['url']])
        self.assertTrue(all(p['allowed_mentions'] == {'parse': []} for p in payloads))

    def test_component_boundary_keeps_pending_video_with_its_card(self):
        item = post([photo(i) for i in range(120)] + [video('last')])
        item['author']['profileImageUrl'] = 'https://phinf.wevpstatic.net/avatar.jpg'
        payloads = []
        def download(data, file, limit):
            file.write(b'video')
            return True
        def send(**payload):
            payloads.append((payload, [f.read() for f in payload.get('files', [])]))
        send_post('123', item, send, download)
        self.assertEqual(len(payloads), 2)
        def count(component):
            return 1 + sum(count(c) for c in component.get('components', [])) + (count(component['accessory']) if 'accessory' in component else 0)
        self.assertTrue(all(sum(count(c) for c in p['components']) <= 40 for p, _ in payloads))
        self.assertEqual(payloads[0][1], [])
        self.assertEqual(payloads[1][1], [b'video'])
        self.assertEqual(events([p for p, _ in payloads]), [photo(i)['data']['url'] for i in range(120)] + ['attachment://video0.mp4'])

    def test_component_split_avoids_extra_upload_limit_message(self):
        attachments = [video('a')] + [photo(i) for i in range(120)] + [video('b')]
        item = post(attachments)
        item['author']['profileImageUrl'] = 'https://phinf.wevpstatic.net/avatar.jpg'
        payloads = []
        def download(data, file, limit):
            file.write(b'x' * (5 * 1024 * 1024))
            return True
        def send(**payload):
            payloads.append(payload)
        send_post('123', item, send, download)
        self.assertEqual(len(payloads), 2)
        self.assertEqual(events(payloads), ['attachment://video0.mp4'] + [photo(i)['data']['url'] for i in range(120)] + ['attachment://video0.mp4'])

    def test_ten_upload_limit_and_source_order(self):
        payloads = []
        def download(data, file, limit):
            file.write(data['id'].encode())
            return True
        def send(**payload):
            payloads.append((payload, [f.read().decode() for f in payload.get('files', [])]))
        send_post('123', post([video(str(i)) for i in range(11)]), send, download)
        self.assertEqual([len(files) for _, files in payloads], [10, 1])
        self.assertEqual([value for _, files in payloads for value in files], [str(i) for i in range(11)])
        self.assertEqual(events([p for p, _ in payloads]), [f'attachment://video{i}.mp4' for i in range(10)] + ['attachment://video0.mp4'])

    def test_second_send_failure_does_not_save_and_cleans_files(self):
        paths = []
        def download(data, file, limit):
            paths.append(file.name)
            file.write(b'x' * (13 * 1024 * 1024))
            return True
        sent = Mock(side_effect=[None, RuntimeError('discord')])
        save = Mock()
        sub = {'subscribed_at': datetime.fromtimestamp(0, timezone.utc), 'discord_channel_id': '123', 'community_id': '1'}
        with self.assertRaises(RuntimeError):
            poll_subscription(sub, lambda community: [post([video('a'), video('b')])],
                              lambda channel, item: send_post(channel, item, sent, download), save)
        self.assertEqual(sent.call_count, 2)
        save.assert_not_called()
        self.assertTrue(paths and all(not os.path.exists(path) for path in paths))
