import json
import os
import unittest
from unittest.mock import Mock, patch

from weverse.main import send_post, post_components


class VideoTests(unittest.TestCase):
    def setUp(self):
        lookup = patch('sns_core.clients.discord_cards._channel_upload_limit', return_value=20 * 1024 * 1024)
        lookup.start()
        self.addCleanup(lookup.stop)

    def post(self):
        return {'shareUrl': 'https://weverse.io/stayc/artist/3-244693325', 'orderedAttachments': [
            {'type': 'photo', 'data': {'url': 'https://phinf.wevpstatic.net/a.jpg'}},
            {'type': 'video', 'data': {'videoId': '4-3144509', 'uploadInfo': {'videoId': 'D06823E03D910E74239092DBE95EB725324B'}}}]}

    def test_video_and_photo_order_and_cleanup(self):
        paths = []
        def download(data, file, limit):
            paths.append(file.name)
            file.write(b'\x00\x00\x00\x18ftypmp42')
            return True
        def send(**payload):
            self.assertFalse(payload['files'][0].closed)
            gallery = payload['components'][0]['components'][1]['items']
            self.assertEqual([x['media']['url'] for x in gallery], ['https://phinf.wevpstatic.net/a.jpg', 'attachment://video0.mp4'])
        send_post('123', self.post(), send, download)
        self.assertTrue(all(not os.path.exists(p) for p in paths))

    def test_video_only_and_too_large_notice(self):
        post = self.post(); post['orderedAttachments'] = post['orderedAttachments'][1:]
        sent = Mock()
        send_post('123', post, sent, lambda data, file, limit: False)
        self.assertIn('video', str(sent.call_args.kwargs).lower())
        self.assertNotIn('files', sent.call_args.kwargs)

    def test_video_only_success(self):
        post = self.post(); post['orderedAttachments'] = post['orderedAttachments'][1:]
        def download(data, file, limit):
            file.write(b'\0\0\0\x18ftypmp42'); return True
        sent = Mock()
        send_post('123', post, sent, download)
        payload = sent.call_args.kwargs
        self.assertEqual(payload['components'][0]['components'][1]['items'][0]['media']['url'], 'attachment://video0.mp4')
        self.assertTrue(payload['files'][0].closed)

    def test_transient_failure_prevents_send_and_cleans_up(self):
        paths = []
        def download(data, file, limit):
            paths.append(file.name)
            raise RuntimeError('temporary')
        sent = Mock()
        with self.assertRaises(RuntimeError): send_post('123', self.post(), sent, download)
        sent.assert_not_called()
        self.assertTrue(all(not os.path.exists(p) for p in paths))

    @patch('weverse.main.requests.post')
    @patch.dict('os.environ', {'BOT_TOKEN': 'test'})
    def test_multipart_payload(self, http):
        import io
        f = io.BytesIO(b'video')
        post_components(channel_id='123', files=[f], flags=32768, components=[], allowed_mentions={'parse': []})
        kwargs = http.call_args.kwargs
        self.assertEqual(json.loads(kwargs['data']['payload_json'])['flags'], 32768)
        self.assertEqual(kwargs['files']['files[0]'][0], 'video0.mp4')

    def test_invalid_host_and_stream_limit(self):
        from weverse.video import download_url, VideoUnavailable
        with self.assertRaises(VideoUnavailable): download_url('https://evil.example/a', Mock(), 20)
        response = Mock(status_code=200, headers={})
        response.iter_content.return_value = [b'a' * 11, b'b' * 11]
        response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
        with patch('weverse.video.requests.get', return_value=response):
            import io
            f = io.BytesIO()
            self.assertFalse(download_url('https://weverse-rmcnmv.akamaized.net/a', f, 20))
            self.assertLessEqual(f.tell(), 20)

    def test_redirect_rejected_without_following(self):
        from weverse.video import download_url, VideoUnavailable
        import io
        response = Mock(status_code=302)
        response.__enter__ = Mock(return_value=response); response.__exit__ = Mock(return_value=False)
        with patch('weverse.video.requests.get', return_value=response) as get:
            with self.assertRaises(VideoUnavailable):
                download_url('https://weverse-rmcnmv.akamaized.net/a', io.BytesIO(), 100)
            self.assertFalse(get.call_args.kwargs['allow_redirects'])

    def test_quality_fallback_and_signed_api(self):
        from weverse.api import WeverseAPI
        from weverse.video import download_video
        import io
        api = WeverseAPI(); api._key = b'key'
        info = Mock(status_code=200); info.json.return_value = {'inKey': 'secret', 'serviceId': 'service'}
        playback = Mock(status_code=200)
        playback.json.return_value = {'MPD': [{'Period': [{'AdaptationSet': [
            {'@mimeType': 'video/mp4', 'Representation': [
                {'@bandwidth': '1', 'BaseURL': ['https://weverse-rmcnmv.akamaized.net/low']},
                {'@bandwidth': '2', 'BaseURL': ['https://weverse-rmcnmv.akamaized.net/high']}]}]}]}]}
        data = self.post()['orderedAttachments'][1]['data']
        with patch('weverse.api.requests.get', side_effect=[info, playback]) as get:
            urls = api.video_urls(data)
            self.assertTrue(urls[0].endswith('/high'))
            self.assertIn('/cvideo-4-3144509/inKey?', get.call_args_list[0].args[0])
            self.assertFalse(get.call_args_list[1].kwargs['allow_redirects'])
        with patch.object(api, 'video_urls', return_value=urls), patch('sns_core.clients.weverse.download_url', side_effect=[False, True]) as download:
            self.assertTrue(download_video(api, data, io.BytesIO(), 20))
            self.assertEqual([call.args[0] for call in download.call_args_list], urls)

    def test_send_failure_closes_temp(self):
        paths = []
        def download(data, file, limit):
            paths.append(file.name); file.write(b'\0\0\0\x18ftypmp42'); return True
        with self.assertRaises(RuntimeError):
            send_post('123', self.post(), Mock(side_effect=RuntimeError('discord')), download)
        self.assertTrue(all(not os.path.exists(p) for p in paths))
