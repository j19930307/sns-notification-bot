"""Offline integration checks for the scheduled card adapters."""
import unittest
from unittest.mock import Mock, patch

from sns_core import PostAuthor, SocialPlatform, SocialPost
from berriz.berriz_bot import BerrizBot
from bstage.bstage_bot import BstageBot
from cosmo.discord_card import send_post as send_cosmo
from weverse.main import send_post as send_weverse


class ScheduledUploadLimitTests(unittest.TestCase):
    def test_each_adapter_uses_target_channel_limit(self):
        cases = ('cosmo', 'weverse', 'berriz', 'bstage')
        for platform in cases:
            with self.subTest(platform=platform), \
                 patch.dict('os.environ', {'BOT_TOKEN': 'test'}), \
                 patch('sns_core.clients.discord_cards.requests.get') as get:
                get.side_effect = [Mock(json=Mock(return_value={'guild_id': '456'})),
                                   Mock(json=Mock(return_value={'premium_tier': 0}))]
                sent, limits = Mock(), []
                def download(item, file, limit):
                    limits.append(limit)
                    file.write(b'x' * (9 * 1024 * 1024))
                    return True
                if platform == 'cosmo':
                    send_cosmo('123', {'author': {}, 'media': [{'kind': 'video', 'url': 'https://static.cosmo.fans/v.mp4'}]}, sent, download)
                elif platform == 'weverse':
                    send_weverse('123', {'shareUrl': 'https://weverse.io/a/b', 'orderedAttachments': [{'type': 'video', 'data': {}}]}, sent, download)
                else:
                    social = SocialPost(post_link='https://berriz.in/a' if platform == 'berriz' else 'https://h1key.bstage.in/a',
                                        author=PostAuthor(name='artist', url=''), text='', images=[], videos=['https://cdn.example/v.mp4'])
                    module = 'berriz.berriz_bot' if platform == 'berriz' else 'bstage.bstage_bot'
                    bot = BerrizBot(Mock()) if platform == 'berriz' else BstageBot(Mock())
                    with patch(f'{module}.post_components', sent), patch(f'{module}.download_media_video', download), \
                         patch(f'{module}.resolve_platform_emoji', return_value=''):
                        bot._send_social_post_with_all_media('123', social)
                self.assertEqual(limits, [20 * 1024 * 1024])
                self.assertEqual(len(sent.call_args.kwargs.get('files', [])), 1)
                self.assertEqual(get.call_count, 2)
