"""Offline Cosmo oversized video delivery regression."""
import unittest
import asyncio
from unittest.mock import Mock, patch

import requests

from cosmo.discord_card import send_post
from cosmo import main as cosmo_main


class CosmoOversizeLinkTests(unittest.TestCase):
    def run_video(self, url, *, length=None, chunks=(b'x',), status=200, limit=10):
        headers = {'Content-Type': 'video/mp4'}
        if length is not None:
            headers['Content-Length'] = str(length)
        response = Mock(status_code=status, headers=headers)
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.iter_content.return_value = chunks
        sent = Mock()
        post = {'author': {}, 'media': [{'kind': 'video', 'url': url}]}
        with patch('sns_core.clients.discord_cards._channel_upload_limit', return_value=limit), \
             patch('sns_core.utils.media.requests.get', return_value=response):
            send_post('123', post, sent)
        return sent.call_args.kwargs

    def test_streamed_oversize_and_exact_limit(self):
        url = 'https://resources.cosmo.fans/video.mp4'
        payload = self.run_video(url, chunks=(b'123456', b'78901'))
        self.assertIn(url, str(payload['components']))
        self.assertNotIn('files', payload)
        payload = self.run_video(url, length=10, chunks=(b'1234567890',))
        self.assertEqual(len(payload['files']), 1)
        self.assertTrue(payload['files'][0].closed)
        self.assertIn('attachment://video0.mp4', str(payload['components']))

    def test_unavailable_and_indeterminate_false_do_not_link(self):
        url = 'https://resources.cosmo.fans/video.mp4'
        payload = self.run_video(url, status=404)
        self.assertNotIn(url, str(payload))
        self.assertIn('Video unavailable', str(payload['components']))
        sent = Mock()
        with patch('sns_core.clients.discord_cards._channel_upload_limit', return_value=10):
            send_post('123', {'media': [{'kind': 'video', 'url': url}]}, sent, lambda *_: False)
        self.assertNotIn(url, str(sent.call_args.kwargs))

    def test_unsafe_or_signed_urls_are_not_exposed(self):
        urls = ['https://resources.cosmo.fans/video.mp4?signature=secret',
                'https://resources.cosmo.fans/video.mp4#secret',
                'https://resources.cosmo.fans.evil.test/video.mp4',
                'https://user@resources.cosmo.fans/video.mp4',
                'https://resources.cosmo.fans/%2e%2e/video.mp4',
                'https://resources.cosmo.fans/video.m3u8']
        for url in urls:
            with self.subTest(url=url):
                payload = self.run_video(url, length=11)
                self.assertNotIn(url, str(payload))
                self.assertIn('Video unavailable', str(payload['components']))

    def test_network_error_and_unknown_limit_never_send(self):
        url = 'https://resources.cosmo.fans/video.mp4?signature=secret'
        post = {'media': [{'kind': 'video', 'url': url}]}
        sent = Mock()
        with patch('sns_core.clients.discord_cards._channel_upload_limit', return_value=10), \
             patch('sns_core.utils.media.requests.get', side_effect=requests.Timeout(url)):
            with self.assertRaisesRegex(RuntimeError, '^Video download failed$'):
                send_post('123', post, sent)
        sent.assert_not_called()
        with patch('sns_core.clients.discord_cards._channel_upload_limit', return_value=None), \
             patch('sns_core.utils.media.requests.get') as get:
            response = Mock(status_code=200, headers={'Content-Length': str(30 * 1024 * 1024)})
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            get.return_value = response
            with self.assertRaisesRegex(RuntimeError, 'retry required'):
                send_post('123', post, sent)
        sent.assert_not_called()

    def test_scheduler_advances_cursor_after_oversize_link_delivery(self):
        url = 'https://resources.cosmo.fans/video.mp4'
        post = {'id': 10, 'kind': 'post', 'author': {}, 'media': [{'kind': 'video', 'url': url}]}
        class Response:
            status = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def json(self): return {'posts': [post]}
        session, firebase, sent = Mock(), Mock(), Mock()
        session.get.return_value = Response()
        firebase.get_latest_cosmo_room_post_info.return_value = {'id': 5}
        response = Mock(status_code=200, headers={'Content-Length': '11'})
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with patch.dict('os.environ', {'COSMO_USER_SESSION': 'sess', 'COSMO_ROOM_DISCORD_CHANNEL_ID': '123'}), \
             patch.object(cosmo_main, 'sync_posts_to_supabase'), \
             patch.object(cosmo_main, 'clear_session_failure'), \
             patch.object(cosmo_main, 'resolve_cosmo_emoji', return_value=''), \
             patch.object(cosmo_main, 'post_components', sent), \
             patch.object(cosmo_main.asyncio, 'sleep', return_value=None), \
             patch('sns_core.clients.discord_cards._channel_upload_limit', return_value=10), \
             patch('sns_core.utils.media.requests.get', return_value=response):
            asyncio.run(cosmo_main.process_cosmo_room_posts(firebase, session))
        payload = sent.call_args.kwargs
        urls = [item['media']['url'] for card in payload['components']
                for component in card['components'] if component['type'] == 12
                for item in component['items']]
        self.assertEqual(urls, [url])
        self.assertNotIn('files', payload)
        self.assertEqual(firebase.set_latest_cosmo_room_post_info.call_args.kwargs['post_id'], 10)

    def test_oversize_direct_mp4_is_gallery_item_in_source_order(self):
        url = 'https://resources.cosmo.fans/video.mp4'
        response = Mock(status_code=200, headers={'Content-Type': 'video/mp4', 'Content-Length': '101'})
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        sent = Mock()
        post = {'author': {}, 'media': [
            {'kind': 'image', 'url': 'https://static.cosmo.fans/one.jpg'},
            {'kind': 'video', 'url': url},
            {'kind': 'image', 'url': 'https://static.cosmo.fans/two.jpg'},
        ]}
        with patch('sns_core.clients.discord_cards._channel_upload_limit', return_value=100), \
             patch('sns_core.utils.media.requests.get', return_value=response):
            send_post('123', post, sent)
        components = sent.call_args.kwargs['components']
        urls = [item['media']['url'] for card in components for component in card['components']
                if component['type'] == 12 for item in component['items']]
        self.assertEqual(urls, ['https://static.cosmo.fans/one.jpg', url, 'https://static.cosmo.fans/two.jpg'])
