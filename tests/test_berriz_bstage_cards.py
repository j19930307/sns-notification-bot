from datetime import datetime, timezone
import io
import unittest
from unittest.mock import Mock, patch

from sns_core import PostAuthor, SocialPlatform, SocialPost

from berriz.berriz_bot import BerrizBot
from bstage.bstage_bot import BstageBot
from shared import discord_card


class SharedVideoDispatchTests(unittest.TestCase):
    def test_download_m3u8_video_success_and_oversize(self):
        def fake_downloader(url, out_path):
            with open(out_path, "wb") as f:
                f.write(b"0123456789")
            return out_path

        buf = io.BytesIO()
        self.assertTrue(
            discord_card.download_m3u8_video(
                "https://media.static.bstage.in/a/video.m3u8",
                buf,
                limit=20,
                downloader=fake_downloader,
            )
        )
        self.assertEqual(buf.read(), b"0123456789")

        buf2 = io.BytesIO()
        self.assertFalse(
            discord_card.download_m3u8_video(
                "https://media.static.bstage.in/a/video.m3u8",
                buf2,
                limit=5,
                downloader=fake_downloader,
            )
        )
        self.assertEqual(buf2.getvalue(), b"")

    def test_download_m3u8_video_failure_returns_false(self):
        buf = io.BytesIO()
        self.assertFalse(
            discord_card.download_m3u8_video(
                "https://media.static.bstage.in/a/video.m3u8",
                buf,
                limit=100,
                downloader=lambda url, out: None,
            )
        )

    def test_download_media_video_dispatches_by_extension(self):
        buf = io.BytesIO()
        with patch("sns_core.utils.media.download_m3u8_video", return_value=True) as m3u8, \
             patch("sns_core.utils.media.download_http_video", return_value=True) as http:
            discord_card.download_media_video("https://cdn.example/a/stream.m3u8?sig=1", buf, 100)
            m3u8.assert_called_once()
            http.assert_not_called()

        with patch("sns_core.utils.media.download_m3u8_video", return_value=True) as m3u8, \
             patch("sns_core.utils.media.download_http_video", return_value=True) as http:
            discord_card.download_media_video("https://cdn.example/a/clip.mp4", buf, 100)
            http.assert_called_once()
            m3u8.assert_not_called()

    def test_author_title_with_link_keeps_emoji_outside_link(self):
        url = "https://berriz.in/en/ive/board/1/post/2/"
        self.assertEqual(discord_card.author_title("✨유진✨", url), f"**✨[유진]({url})✨**")
        self.assertEqual(discord_card.author_title("✨🔥", url), f"**✨🔥 [查看貼文]({url})**")

    def test_platform_config_supports_env_overrides(self):
        with patch.dict(
            "os.environ",
            {"DISCORD_CARD_COLOR_BERRIZ": "#112233", "DISCORD_CARD_EMOJI_BERRIZ": "custom_berriz"},
        ):
            cfg = discord_card.get_platform_config(SocialPlatform.BERRIZ)
            self.assertEqual(cfg.accent_color, 0x112233)
            self.assertEqual(cfg.resolved_emoji_name, "custom_berriz")

    def test_resolve_platform_emoji_auto_uploads_when_missing(self):
        app_resp = Mock()
        app_resp.json.return_value = {"id": "111111"}
        empty_emojis = Mock()
        empty_emojis.json.return_value = {"items": []}
        img_resp = Mock(content=b"\x89PNGfake", headers={"Content-Type": "image/png"})
        created_resp = Mock()
        created_resp.json.return_value = {"id": "333333", "name": "sns_berriz"}

        with patch.dict("os.environ", {"BOT_TOKEN": "secret-token"}), \
             patch("sns_core.clients.discord_cards.requests.get", side_effect=[app_resp, empty_emojis, img_resp]) as get, \
             patch("sns_core.clients.discord_cards.requests.post", return_value=created_resp) as post:
            result = discord_card.resolve_platform_emoji(SocialPlatform.BERRIZ)

        self.assertEqual(result, "<:sns_berriz:333333>")
        self.assertEqual(get.call_count, 3)
        post.assert_called_once()
        self.assertEqual(post.call_args.kwargs["json"]["name"], "sns_berriz")
        self.assertTrue(post.call_args.kwargs["json"]["image"].startswith("data:image/png;base64,"))


class BerrizCardTests(unittest.TestCase):
    def setUp(self):
        lookup = patch('sns_core.clients.discord_cards._channel_upload_limit', return_value=20 * 1024 * 1024)
        lookup.start()
        self.addCleanup(lookup.stop)

    def test_berriz_sends_components_v2_card_with_images_and_video(self):
        bot = BerrizBot(Mock())
        post = SocialPost(
            post_link="https://berriz.in/en/ive/board/1/post/99/",
            author=PostAuthor(name="유진", url="https://cdn.berriz.in/avatar.jpg"),
            text="안녕!",
            images=[f"https://cdn.berriz.in/{i}.jpg" for i in range(12)],
            videos=["https://cdn.berriz.in/clip.m3u8"],
            created_at=datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc),
        )
        sent = Mock()

        def fake_download(url, file, limit):
            file.write(b"video-bytes")
            return True

        with patch("berriz.berriz_bot.resolve_platform_emoji", return_value="<:sns_berriz:11>"), \
             patch("berriz.berriz_bot.post_components", sent), \
             patch("berriz.berriz_bot.download_media_video", fake_download):
            bot._send_social_post_with_all_media("555", post)

        sent.assert_called_once()
        payload = sent.call_args.kwargs
        self.assertEqual(payload["channel_id"], "555")
        self.assertEqual(payload["flags"], 32768)
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertEqual(len(payload["components"]), 2)
        first_card, second_card = payload["components"]
        self.assertEqual(first_card["accent_color"], discord_card.get_platform_config(SocialPlatform.BERRIZ).accent_color)
        section = first_card["components"][0]
        self.assertEqual(section["type"], 9)
        self.assertEqual(
            section["components"][0]["content"],
            "**[유진](https://berriz.in/en/ive/board/1/post/99/)**\n\n안녕!",
        )
        self.assertEqual(len(first_card["components"][1]["items"]), 10)
        self.assertEqual(
            [item["media"]["url"] for item in second_card["components"][0]["items"]],
            [
                "https://cdn.berriz.in/10.jpg",
                "https://cdn.berriz.in/11.jpg",
                "attachment://video0.mp4",
            ],
        )
        self.assertEqual(
            second_card["components"][-1]["content"],
            "-# <:sns_berriz:11> · <t:1775044800:s>",
        )


class BstageCardTests(unittest.TestCase):
    def setUp(self):
        lookup = patch('sns_core.clients.discord_cards._channel_upload_limit', return_value=20 * 1024 * 1024)
        lookup.start()
        self.addCleanup(lookup.stop)

    def test_bstage_and_plus_chat_cards_and_video_fallback(self):
        bot = BstageBot(Mock())
        bstage_post = SocialPost(
            post_link="https://h1key.bstage.in/story/feed/42",
            author=PostAuthor(name="Seoi", url="https://media.static.bstage.in/avatar.jpg"),
            text="Hello",
            images=["https://media.static.bstage.in/p1.jpg"],
            videos=["https://media.static.bstage.in/v1.m3u8"],
            created_at=datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc),
        )
        plus_post = SocialPost(
            post_link="https://artist.mnetplus.world/main/stg/zb1/story/feed/77",
            author=PostAuthor(name="Hanbin", url="https://cdn.mnetplus.world/avatar.jpg"),
            text="Hi",
            images=["https://cdn.mnetplus.world/p1.jpg"],
            videos=[],
            created_at=datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc),
        )
        sent = Mock()

        with patch(
            "bstage.bstage_bot.resolve_platform_emoji",
            side_effect=lambda platform: f"<:{discord_card.get_platform_config(platform).resolved_emoji_name}:99>",
        ), \
             patch("bstage.bstage_bot.post_components", sent), \
             patch("bstage.bstage_bot.download_media_video", return_value=False):
            bot._send_social_post_with_all_media("100", bstage_post, platform=SocialPlatform.BSTAGE)
            bot._send_social_post_with_all_media("200", plus_post, platform=SocialPlatform.MNET_PLUS)

        self.assertEqual(sent.call_count, 2)
        bstage_payload = sent.call_args_list[0].kwargs
        self.assertEqual(bstage_payload["flags"], 32768)
        self.assertEqual(
            bstage_payload["components"][0]["accent_color"],
            discord_card.get_platform_config(SocialPlatform.BSTAGE).accent_color,
        )
        self.assertEqual(
            bstage_payload["components"][0]["components"][-1]["content"],
            "-# <:sns_bstage:99> · <t:1775044800:s>",
        )
        self.assertIn("Video unavailable or exceeds upload limit; view it on b.stage.", str(bstage_payload))

        plus_payload = sent.call_args_list[1].kwargs
        self.assertEqual(
            plus_payload["components"][0]["accent_color"],
            discord_card.get_platform_config(SocialPlatform.MNET_PLUS).accent_color,
        )
        self.assertEqual(
            plus_payload["components"][0]["components"][-1]["content"],
            "-# <:sns_pluschat:99> · <t:1775044800:s>",
        )


if __name__ == "__main__":
    unittest.main()
