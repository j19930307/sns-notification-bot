import unittest
from unittest.mock import Mock, patch

from weverse.main import send_post


class MessageTests(unittest.TestCase):
    def post(self):
        return {'shareUrl': 'https://weverse.io/qwer/artist/2-182123749',
                'plainBody': 'AAA 때 사진 🥰\n자두 자두 졸려…💤', 'publishedAt': 1797324243763,
                'author': {'profileName': '밍', 'profileImageUrl': 'https://phinf.wevpstatic.net/avatar.jpg'},
                'orderedAttachments': [{'type': 'photo', 'data': {'url': 'https://phinf.wevpstatic.net/photo.jpg'}}]}

    def test_components_match_reference_and_include_time(self):
        sent = Mock()
        send_post('123', self.post(), sent)
        payload = sent.call_args.kwargs
        self.assertEqual(payload['channel_id'], '123')
        self.assertEqual(payload['flags'], 32768)
        self.assertEqual(payload['allowed_mentions'], {'parse': []})
        container = payload['components'][0]
        self.assertEqual(container['accent_color'], 709818)
        section, gallery, footer = container['components']
        self.assertEqual(section['type'], 9)
        self.assertEqual(section['components'][0]['content'], '**[밍](https://weverse.io/qwer/artist/2-182123749)**\n\nAAA 때 사진 🥰\n자두 자두 졸려…💤')
        self.assertEqual(section['accessory']['media']['url'], 'https://phinf.wevpstatic.net/avatar.jpg')
        self.assertEqual(gallery, {'type': 12, 'items': [{'media': {'url': 'https://phinf.wevpstatic.net/photo.jpg'}}]})
        self.assertEqual(footer['content'], '-# <:sns_weverse:1582336978165174323> Weverse · <t:1797324243:s>')

    def test_emoji_names_keep_emoji_outside_clickable_text(self):
        url = 'https://weverse.io/qwer/artist/2-182123749'
        cases = {
            '✨짱재이✨': f'**✨[짱재이]({url})✨**',
            '👩🏽‍💻재이🇹🇼': f'**👩🏽‍💻[재이]({url})🇹🇼**',
            '1️⃣재이☀️': f'**1️⃣[재이]({url})☀️**',
            '✨🔥': f'**✨🔥 [查看貼文]({url})**',
            '<:foo:123>': f'**<:foo:123> [查看貼文]({url})**',
            '<a:foo:123>재이': f'**<a:foo:123>재이 [查看貼文]({url})**',
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                post = self.post()
                post['author']['profileName'] = name
                sent = Mock()
                send_post('123', post, sent)
                text = sent.call_args.kwargs['components'][0]['components'][0]['components'][0]['content']
                self.assertEqual(text.split('\n\n')[0], expected)

    def test_adversarial_author_and_url_cannot_inject_markdown_or_mentions(self):
        post = self.post()
        post['shareUrl'] = 'https://weverse.io/qwer/a]b'
        post['author']['profileName'] = '@everyone [x](https://evil.test)\n# danger'
        sent = Mock()
        send_post('123', post, sent)
        title = sent.call_args.kwargs['components'][0]['components'][0]['components'][0]['content'].split('\n\n')[0]
        self.assertNotIn('@everyone', title)
        self.assertNotIn('\n', title)
        self.assertNotIn('](https://evil.test)', title)
        self.assertIn('https://weverse.io/qwer/a%5Db', title)
        self.assertEqual(sent.call_args.kwargs['allowed_mentions'], {'parse': []})

    def test_large_emoji_name_and_url_keep_component_bounded(self):
        post = self.post()
        post['shareUrl'] = 'https://weverse.io/' + 'a' * 1400
        post['author']['profileName'] = ('✨재이' * 10000)
        post['plainBody'] = 'x' * 10000
        sent = Mock()
        send_post('123', post, sent)
        text = sent.call_args.kwargs['components'][0]['components'][0]['components'][0]['content']
        self.assertLessEqual(len(text), 2000)
        self.assertEqual(text.count('https://weverse.io/'), 1)

    def test_share_link_drops_query_and_fragment(self):
        post = self.post()
        post['shareUrl'] += '?hl=zh-tw#fragment'
        sent = Mock()
        send_post('123', post, sent)
        text = sent.call_args.kwargs['components'][0]['components'][0]['components'][0]['content']
        self.assertIn('](https://weverse.io/qwer/artist/2-182123749)', text)

    def test_missing_and_invalid_media_uses_text_only(self):
        post = self.post()
        post['author'] = {'profileName': '', 'profileImageUrl': 'javascript:alert(1)'}
        post['orderedAttachments'] = [{'type': 'photo', 'data': {'url': 'https://evil.example/a'}}]
        sent = Mock()
        send_post('123', post, sent)
        components = sent.call_args.kwargs['components'][0]['components']
        self.assertEqual([item['type'] for item in components], [10, 10])
        self.assertIn('Weverse', components[0]['content'])

    def test_long_text_and_mentions_are_safe(self):
        post = self.post()
        post['plainBody'] = '@everyone ' + 'x' * 10000
        post['author']['profileName'] = '@here [name]'
        sent = Mock()
        send_post('123', post, sent)
        text = sent.call_args.kwargs['components'][0]['components'][0]['components'][0]['content']
        self.assertLessEqual(len(text), 4000)
        self.assertNotIn('@everyone', text)
        self.assertNotIn('@here', text)

    def test_gallery_bounds_duplicates_and_non_photo(self):
        post = self.post()
        post['orderedAttachments'] = ([{'type': 'photo', 'data': {'url': f'https://phinf.wevpstatic.net/{i}.jpg'}} for i in range(12)]
                                      + [{'type': 'video', 'data': {'url': 'https://phinf.wevpstatic.net/video.mp4'}}])
        sent = Mock()
        send_post('123', post, sent)
        galleries = [component for call in sent.call_args_list
                     for card in call.kwargs['components']
                     for component in card['components'] if component['type'] == 12]
        self.assertEqual([len(gallery['items']) for gallery in galleries], [10, 2])
        self.assertIn('Video unavailable', str(sent.call_args_list[-1].kwargs))

    def test_send_post_rejects_untrusted_link(self):
        post = self.post()
        post['shareUrl'] = 'https://evil.example/a'
        with self.assertRaises(ValueError):
            send_post('123', post, Mock())

    @patch('weverse.main.requests.post')
    @patch.dict('os.environ', {'BOT_TOKEN': 'test-token'})
    def test_transport_posts_components_and_checks_response(self, http):
        from weverse.main import post_components
        post_components(channel_id='123', flags=32768, components=[], allowed_mentions={'parse': []})
        self.assertEqual(http.call_args.kwargs['json']['flags'], 32768)
        http.return_value.raise_for_status.assert_called_once()

    def test_http_failure_propagates(self):
        send = Mock(side_effect=RuntimeError('failure'))
        with self.assertRaises(RuntimeError):
            send_post('123', self.post(), send)


if __name__ == '__main__':
    unittest.main()
