import asyncio
import io
import json
import os
import unittest
from unittest.mock import Mock, patch

import requests

from shared import discord_card as shared_card
from cosmo import main as cosmo_main
from cosmo.discord_card import (
    MAX_BYTES,
    VideoUnavailable,
    download_video,
    get_platform_config,
    post_components,
    resolve_cosmo_emoji,
    send_post,
)


def image(i):
    return {"kind": "image", "url": f"https://static.cosmo.fans/photo_{i}.jpg"}


def video(i):
    return {"kind": "video", "url": f"https://static.cosmo.fans/video_{i}.mp4"}


def make_post(media=None, **overrides):
    data = {
        "id": 101,
        "kind": "post",
        "author": {
            "nickname": "Yooyeon",
            "profileImage": "https://static.cosmo.fans/avatar.jpg",
        },
        "content": "오늘도 고마워요 🥰\n내일 만나요!",
        "createdAt": "2026-04-01T12:00:00.000Z",
        "media": media if media is not None else [image(0)],
    }
    data.update(overrides)
    return data


def events(payloads):
    result = []
    for payload in payloads:
        for card in payload["components"]:
            for component in card["components"]:
                if component["type"] == 12:
                    result.extend(item["media"]["url"] for item in component["items"])
                elif component["type"] == 10 and "Video unavailable" in component["content"]:
                    result.append("unavailable")
    return result


class CosmoCardTests(unittest.TestCase):
    def setUp(self):
        lookup = patch('sns_core.clients.discord_cards._channel_upload_limit', return_value=20 * 1024 * 1024)
        lookup.start()
        self.addCleanup(lookup.stop)

    def test_components_match_weverse_layout_and_include_time(self):
        sent = Mock()
        send_post("123", make_post(), sent)
        payload = sent.call_args.kwargs
        self.assertEqual(payload["channel_id"], "123")
        self.assertEqual(payload["flags"], 32768)
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        container = payload["components"][0]
        self.assertEqual(container["type"], 17)
        self.assertEqual(container["accent_color"], get_platform_config("cosmo").accent_color)
        section, gallery, footer = container["components"]
        self.assertEqual(section["type"], 9)
        self.assertEqual(
            section["components"][0]["content"],
            "**Yooyeon**\n\n오늘도 고마워요 🥰\n내일 만나요!",
        )
        self.assertEqual(section["accessory"]["type"], 11)
        self.assertEqual(
            section["accessory"]["media"]["url"],
            "https://static.cosmo.fans/avatar.jpg",
        )
        self.assertEqual(
            gallery,
            {"type": 12, "items": [{"media": {"url": "https://static.cosmo.fans/photo_0.jpg"}}]},
        )
        self.assertEqual(footer["content"], "-# Cosmo Room · <t:1775044800:s>")

    def test_missing_avatar_and_unsafe_media_fallback(self):
        post = make_post(
            author={"nickname": "", "profileImage": "javascript:alert(1)"},
            media=[{"kind": "image", "url": "http://insecure.example/a.jpg"}],
            createdAt=None,
        )
        sent = Mock()
        send_post("123", post, sent)
        components = sent.call_args.kwargs["components"][0]["components"]
        self.assertEqual([c["type"] for c in components], [10, 10])
        self.assertTrue(components[0]["content"].startswith("**Cosmo Room**"))
        self.assertEqual(components[1]["content"], "-# Cosmo Room")

    def test_adversarial_author_and_body_escaped_and_bounded(self):
        post = make_post(
            author={"nickname": "@everyone [x](https://evil.test)\n<:hi:123>", "profileImage": ""},
            content="@here " + "a" * 5000,
            media=[],
        )
        sent = Mock()
        send_post("123", post, sent)
        text = sent.call_args.kwargs["components"][0]["components"][0]["content"]
        self.assertLessEqual(len(text), 2000)
        self.assertNotIn("@everyone", text)
        self.assertNotIn("@here", text)
        self.assertNotIn("](https://evil.test)", text)
        self.assertIn("<:hi:123>", text)

    def test_many_photos_batch_into_ten_item_galleries(self):
        for count in (12, 20, 21):
            with self.subTest(count=count):
                sent = Mock()
                send_post("123", make_post([image(i) for i in range(count)]), sent)
                payloads = [call.kwargs for call in sent.call_args_list]
                self.assertEqual(events(payloads), [image(i)["url"] for i in range(count)])
                self.assertEqual(len(payloads), 1)
                self.assertEqual(len(payloads[0]["components"]), (count + 9) // 10)
                for idx, card in enumerate(payloads[0]["components"]):
                    components = card["components"]
                    if idx > 0:
                        self.assertEqual(components[0]["type"], 12)
                    self.assertIn("Cosmo Room", components[-1]["content"])
                    galleries = [c for c in components if c["type"] == 12]
                    self.assertLessEqual(len(galleries[0]["items"]), 10)

    def test_mixed_images_and_videos_preserve_order_and_cleanup(self):
        paths = []
        payloads = []

        def fake_download(url, file, limit):
            paths.append(file.name)
            if "large" in url:
                return False
            file.write(b"x" * (13 * 1024 * 1024))
            return True

        def fake_send(**payload):
            payloads.append(payload)
            self.assertLessEqual(
                sum(os.fstat(f.fileno()).st_size for f in payload.get("files", [])),
                24 * 1024 * 1024 + 512 * 1024,
            )

        media = [image(0), video("a"), video("b"), image(1), video("large"), image(2)]
        send_post("123", make_post(media), fake_send, fake_download)
        self.assertEqual(
            events(payloads),
            [
                image(0)["url"],
                "attachment://video0.mp4",
                "attachment://video0.mp4",
                image(1)["url"],
                "unavailable",
                image(2)["url"],
            ],
        )
        self.assertTrue(paths and all(not os.path.exists(p) for p in paths))

    def test_ten_upload_limit_and_component_boundary(self):
        payloads = []

        def fake_download(url, file, limit):
            file.write(url.encode())
            return True

        def fake_send(**payload):
            payloads.append((payload, [f.read().decode() for f in payload.get("files", [])]))

        send_post("123", make_post([video(i) for i in range(11)]), fake_send, fake_download)
        self.assertEqual([len(files) for _, files in payloads], [10, 1])
        self.assertEqual(
            events([p for p, _ in payloads]),
            [f"attachment://video{i}.mp4" for i in range(10)] + ["attachment://video0.mp4"],
        )

    def test_component_boundary_keeps_pending_video_with_its_card(self):
        post = make_post([image(i) for i in range(120)] + [video("last")])
        payloads = []

        def fake_download(url, file, limit):
            file.write(b"video")
            return True

        def fake_send(**payload):
            payloads.append((payload, [f.read() for f in payload.get("files", [])]))

        send_post("123", post, fake_send, fake_download)
        self.assertEqual(len(payloads), 2)

        def count_components(component):
            return (
                1
                + sum(count_components(c) for c in component.get("components", []))
                + (count_components(component["accessory"]) if "accessory" in component else 0)
            )

        self.assertTrue(all(sum(count_components(c) for c in p["components"]) <= 40 for p, _ in payloads))
        self.assertEqual(payloads[0][1], [])
        self.assertEqual(payloads[1][1], [b"video"])
        self.assertEqual(
            events([p for p, _ in payloads]),
            [image(i)["url"] for i in range(120)] + ["attachment://video0.mp4"],
        )

    def test_transient_download_error_cleans_up_and_prevents_send(self):
        paths = []

        def fake_download(url, file, limit):
            paths.append(file.name)
            raise RuntimeError("network")

        sent = Mock()
        with self.assertRaises(RuntimeError):
            send_post("123", make_post([image(0), video(0)]), sent, fake_download)
        sent.assert_not_called()
        self.assertTrue(paths and all(not os.path.exists(p) for p in paths))

    @patch("sns_core.clients.discord_cards.requests.post")
    @patch.dict("os.environ", {"BOT_TOKEN": "test-token"})
    def test_post_components_json_and_multipart(self, http):
        post_components(channel_id="123", flags=32768, components=[], allowed_mentions={"parse": []})
        self.assertEqual(http.call_args.kwargs["json"]["flags"], 32768)

        f = io.BytesIO(b"video")
        post_components(channel_id="123", files=[f], flags=32768, components=[], allowed_mentions={"parse": []})
        kwargs = http.call_args.kwargs
        self.assertEqual(json.loads(kwargs["data"]["payload_json"])["flags"], 32768)
        self.assertEqual(kwargs["files"]["files[0]"][0], "video0.mp4")

    def test_download_video_validation_and_limits(self):
        with self.assertRaises(VideoUnavailable):
            download_video("http://insecure.example/a.mp4", io.BytesIO(), 100)

        # Oversized by Content-Length
        resp = Mock(status_code=200, headers={"Content-Length": "999", "Content-Type": "video/mp4"})
        resp.__enter__ = Mock(return_value=resp)
        resp.__exit__ = Mock(return_value=False)
        with patch("sns_core.utils.media.requests.get", return_value=resp):
            self.assertFalse(download_video("https://static.cosmo.fans/v.mp4", io.BytesIO(), 100))

        # Oversized by streamed chunks
        resp = Mock(status_code=200, headers={"Content-Type": "video/mp4"})
        resp.iter_content.return_value = [b"a" * 11, b"b" * 11]
        resp.__enter__ = Mock(return_value=resp)
        resp.__exit__ = Mock(return_value=False)
        buf = io.BytesIO()
        with patch("sns_core.utils.media.requests.get", return_value=resp):
            self.assertFalse(download_video("https://static.cosmo.fans/v.mp4", buf, 20))
            self.assertLessEqual(buf.tell(), 20)

        # 404 -> VideoUnavailable
        resp = Mock(status_code=404, headers={})
        resp.__enter__ = Mock(return_value=resp)
        resp.__exit__ = Mock(return_value=False)
        with patch("sns_core.utils.media.requests.get", return_value=resp):
            with self.assertRaises(VideoUnavailable):
                download_video("https://static.cosmo.fans/v.mp4", io.BytesIO(), 100)

        # HTML error page -> VideoUnavailable
        resp = Mock(status_code=200, headers={"Content-Type": "text/html"})
        resp.__enter__ = Mock(return_value=resp)
        resp.__exit__ = Mock(return_value=False)
        with patch("sns_core.utils.media.requests.get", return_value=resp):
            with self.assertRaises(VideoUnavailable):
                download_video("https://static.cosmo.fans/v.mp4", io.BytesIO(), 100)

    def test_resolve_cosmo_emoji_and_fallback(self):
        app_resp = Mock()
        app_resp.json.return_value = {"id": "111111"}
        emojis_resp = Mock()
        emojis_resp.json.return_value = {"items": [{"name": "sns_cosmo", "id": "222222"}]}
        with patch.dict("os.environ", {"BOT_TOKEN": "secret-token"}), \
             patch("sns_core.clients.discord_cards.requests.get", side_effect=[app_resp, emojis_resp]):
            self.assertEqual(resolve_cosmo_emoji(), "<:sns_cosmo:222222>")

        with patch.dict("os.environ", {"BOT_TOKEN": "secret-token"}), \
             patch("sns_core.clients.discord_cards.requests.get", side_effect=requests.Timeout("secret-token")), \
             patch("logging.warning") as warning:
            self.assertEqual(resolve_cosmo_emoji(), "")
            self.assertTrue(warning.called)
            self.assertNotIn("secret-token", str(warning.call_args_list))


class CosmoProcessPostsTests(unittest.TestCase):
    def test_process_posts_sends_cards_and_stops_on_failure(self):
        posts = [
            make_post(id=10, content="first"),
            make_post(id=11, content="second"),
            make_post(id=12, kind="live-clip", content="skip"),
        ]

        class FakeResp:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def json(self):
                return {"posts": posts}

        firebase = Mock()
        firebase.get_latest_cosmo_room_post_info.return_value = {"id": 5}
        session = Mock()
        session.get.return_value = FakeResp()

        env = {"COSMO_USER_SESSION": "sess", "COSMO_ROOM_DISCORD_CHANNEL_ID": "999"}
        with patch.dict(os.environ, env), \
             patch.object(cosmo_main, "sync_posts_to_supabase"), \
             patch.object(cosmo_main, "clear_session_failure"), \
             patch.object(cosmo_main, "resolve_cosmo_emoji", return_value="<:sns_cosmo:42>"), \
             patch.object(cosmo_main, "send_post", side_effect=[None, RuntimeError("discord")]) as send_mock, \
             patch.object(cosmo_main.asyncio, "sleep", return_value=None):
            asyncio.run(cosmo_main.process_cosmo_room_posts(firebase, session))

        self.assertEqual(send_mock.call_count, 2)
        self.assertEqual(send_mock.call_args_list[0].args[1]["id"], 10)
        self.assertEqual(send_mock.call_args_list[0].kwargs["emoji"], "<:sns_cosmo:42>")
        firebase.set_latest_cosmo_room_post_info.assert_called_once()
        self.assertEqual(firebase.set_latest_cosmo_room_post_info.call_args.kwargs["post_id"], 10)


class CosmoMediaRetryTests(unittest.TestCase):
    def _msg(self, items_spec, msg_id="1585622708282982512"):
        items = []
        for i, spec in enumerate(items_spec):
            if isinstance(spec, int):
                media = {
                    "url": f"https://resources.cosmo.fans/room-posts/p/{i}.jpeg",
                    "loading_state": spec,
                }
                if spec == 2:
                    media.update({"width": 3024, "height": 4032, "content_type": "image/jpeg"})
            else:
                media = {
                    "url": f"https://resources.cosmo.fans/room-posts/p/{i}.jpeg",
                    **spec,
                }
            items.append({"media": media})
        return {
            "id": msg_id,
            "components": [
                {
                    "type": 17,
                    "accent_color": 8018680,
                    "components": [{"type": 12, "items": items}],
                }
            ],
        }

    def _raw_components(self, count=2):
        return [
            {
                "type": 17,
                "accent_color": 8018680,
                "components": [
                    {
                        "type": 12,
                        "items": [
                            {"media": {"url": f"https://resources.cosmo.fans/room-posts/p/{i}.jpeg"}}
                            for i in range(count)
                        ],
                    }
                ],
            }
        ]

    @patch.dict("os.environ", {"BOT_TOKEN": "test-token"})
    def test_already_loaded_skips_get_and_patch(self):
        from cosmo.discord_card import _verify_and_retry_media

        http_get, http_patch, sleep = Mock(), Mock(), Mock()
        _verify_and_retry_media(
            "123",
            "999",
            32768,
            self._raw_components(2),
            initial_data=self._msg([2, 2], "999"),
            http_get=http_get,
            http_patch=http_patch,
            sleep=sleep,
        )
        http_get.assert_not_called()
        http_patch.assert_not_called()
        sleep.assert_not_called()

    @patch.dict("os.environ", {"BOT_TOKEN": "test-token"})
    def test_loading_then_success_polls_without_patch(self):
        from cosmo.discord_card import _verify_and_retry_media

        get_resp = Mock()
        get_resp.json.return_value = self._msg([2, 2], "999")
        http_get, http_patch, sleep = Mock(return_value=get_resp), Mock(), Mock()
        _verify_and_retry_media(
            "123",
            "999",
            32768,
            self._raw_components(2),
            initial_data=self._msg([1, 1], "999"),
            http_get=http_get,
            http_patch=http_patch,
            sleep=sleep,
        )
        self.assertEqual(http_get.call_count, 1)
        http_patch.assert_not_called()

    @patch.dict("os.environ", {"BOT_TOKEN": "test-token"})
    def test_failed_unfurl_retries_patch_and_recovers(self):
        from cosmo.discord_card import _verify_and_retry_media

        get_failed = Mock()
        get_failed.json.return_value = self._msg([3, 3], "999")
        patch_resp = Mock()
        patch_resp.json.return_value = self._msg([1, 1], "999")
        get_ok = Mock()
        get_ok.json.return_value = self._msg([2, 2], "999")

        http_get = Mock(side_effect=[get_failed, get_ok])
        http_patch = Mock(return_value=patch_resp)
        sleep = Mock()
        raw_components = self._raw_components(2)

        _verify_and_retry_media(
            "123",
            "999",
            32768,
            raw_components,
            initial_data=self._msg([1, 1], "999"),
            http_get=http_get,
            http_patch=http_patch,
            sleep=sleep,
        )
        self.assertEqual(http_patch.call_count, 1)
        patched_urls = [
            it["media"]["url"]
            for it in http_patch.call_args.kwargs["json"]["components"][0]["components"][0]["items"]
        ]
        self.assertEqual(
            patched_urls,
            [
                "https://resources.cosmo.fans/room-posts/p/0.jpeg?_retry=1",
                "https://resources.cosmo.fans/room-posts/p/1.jpeg?_retry=1",
            ],
        )
        self.assertEqual(http_get.call_count, 2)

    @patch.dict("os.environ", {"BOT_TOKEN": "test-token"})
    def test_zero_dimension_loaded_success_triggers_patch_retry(self):
        from cosmo.discord_card import _verify_and_retry_media

        broken = {"loading_state": 2, "width": 0, "height": 0, "content_type": ""}
        get_broken = Mock()
        get_broken.json.return_value = self._msg([broken], "999")
        patch_resp = Mock()
        patch_resp.json.return_value = self._msg([1], "999")
        get_ok = Mock()
        get_ok.json.return_value = self._msg([2], "999")

        http_get = Mock(side_effect=[get_broken, get_ok])
        http_patch = Mock(return_value=patch_resp)
        sleep = Mock()
        raw_components = self._raw_components(1)

        _verify_and_retry_media(
            "123",
            "999",
            32768,
            raw_components,
            initial_data=self._msg([1], "999"),
            http_get=http_get,
            http_patch=http_patch,
            sleep=sleep,
        )
        self.assertEqual(http_patch.call_count, 1)
        self.assertEqual(
            http_patch.call_args.kwargs["json"]["components"][0]["components"][0]["items"][0]["media"]["url"],
            "https://resources.cosmo.fans/room-posts/p/0.jpeg?_retry=1",
        )
        self.assertEqual(http_get.call_count, 2)

    @patch.dict("os.environ", {"BOT_TOKEN": "test-token"})
    def test_gallery_images_uploaded_directly_as_attachments(self):
        from cosmo.discord_card import _post_components_with_media_retry

        def fake_get(url, stream=True, timeout=15):
            resp = Mock(status_code=200, headers={"Content-Type": "image/jpeg", "Content-Length": "4"})
            resp.iter_content.return_value = [b"\xff\xd8\xff\xe0"]
            resp.__enter__ = Mock(return_value=resp)
            resp.__exit__ = Mock(return_value=False)
            return resp

        post_resp = Mock()
        http_post = Mock(return_value=post_resp)
        raw_components = self._raw_components(2)

        with patch("cosmo.discord_card._resolve_upload_budget", return_value=20 * 1024 * 1024):
            result = _post_components_with_media_retry(
                channel_id="123",
                flags=32768,
                components=raw_components,
                http_post=http_post,
                http_get=fake_get,
            )

        self.assertIs(result, post_resp)
        http_post.assert_called_once()
        kwargs = http_post.call_args.kwargs
        sent_payload = json.loads(kwargs["data"]["payload_json"])
        sent_urls = [it["media"]["url"] for it in sent_payload["components"][0]["components"][0]["items"]]
        self.assertEqual(sent_urls, ["attachment://image0.jpg", "attachment://image1.jpg"])
        self.assertEqual(list(kwargs["files"].keys()), ["files[0]", "files[1]"])
        self.assertEqual(kwargs["files"]["files[0]"][0], "image0.jpg")
        self.assertEqual(kwargs["files"]["files[0]"][2], "image/jpeg")
        # Original input components must remain unmodified
        self.assertTrue(raw_components[0]["components"][0]["items"][0]["media"]["url"].startswith("https://"))

    @patch.dict("os.environ", {"BOT_TOKEN": "test-token"})
    def test_mixed_video_and_image_preserves_video_file_order(self):
        from cosmo.discord_card import _post_components_with_media_retry

        def fake_get(url, stream=True, timeout=15):
            resp = Mock(status_code=200, headers={"Content-Type": "image/png", "Content-Length": "4"})
            resp.iter_content.return_value = [b"\x89PNG"]
            resp.__enter__ = Mock(return_value=resp)
            resp.__exit__ = Mock(return_value=False)
            return resp

        components = [
            {
                "type": 17,
                "accent_color": 8018680,
                "components": [
                    {
                        "type": 12,
                        "items": [
                            {"media": {"url": "attachment://video0.mp4"}},
                            {"media": {"url": "https://resources.cosmo.fans/room-posts/p/0.png"}},
                            {"media": {"url": "https://resources.cosmo.fans/room-posts/p/oversize.mp4"}},
                        ],
                    }
                ],
            }
        ]
        http_post = Mock(return_value=Mock())
        with patch("cosmo.discord_card._resolve_upload_budget", return_value=20 * 1024 * 1024):
            _post_components_with_media_retry(
                channel_id="123",
                files=[io.BytesIO(b"video-bytes")],
                flags=32768,
                components=components,
                http_post=http_post,
                http_get=fake_get,
            )

        kwargs = http_post.call_args.kwargs
        sent_payload = json.loads(kwargs["data"]["payload_json"])
        sent_urls = [it["media"]["url"] for it in sent_payload["components"][0]["components"][0]["items"]]
        self.assertEqual(
            sent_urls,
            [
                "attachment://video0.mp4",
                "attachment://image0.png",
                "https://resources.cosmo.fans/room-posts/p/oversize.mp4",
            ],
        )
        self.assertEqual(kwargs["files"]["files[0]"][0], "video0.mp4")
        self.assertEqual(kwargs["files"]["files[1]"][0], "image0.png")

    @patch.dict("os.environ", {"BOT_TOKEN": "test-token"})
    def test_verification_errors_do_not_raise_or_break_delivery(self):
        from cosmo.discord_card import _post_components_with_media_retry

        post_resp = Mock()
        post_resp.json.return_value = self._msg([1, 1], "999")
        with patch("cosmo.discord_card._resolve_upload_budget", return_value=20 * 1024 * 1024), \
             patch("cosmo.discord_card._download_image_bytes", return_value=None), \
             patch("cosmo.discord_card.post_components", return_value=post_resp), \
             patch("cosmo.discord_card.requests.get", side_effect=requests.Timeout("boom")), \
             patch("cosmo.discord_card.time.sleep"), \
             patch("logging.warning") as warning:
            result = _post_components_with_media_retry(
                channel_id="123",
                flags=32768,
                components=self._raw_components(2),
            )
        self.assertIs(result, post_resp)
        self.assertTrue(warning.called)

    def test_messages_with_files_or_attachments_skip_retry(self):
        from cosmo.discord_card import _post_components_with_media_retry

        post_resp = Mock()
        post_resp.json.return_value = self._msg([3], "999")
        with patch("cosmo.discord_card._resolve_upload_budget", return_value=20 * 1024 * 1024), \
             patch("cosmo.discord_card._download_image_bytes", return_value=None), \
             patch("cosmo.discord_card.post_components", return_value=post_resp), \
             patch("cosmo.discord_card._verify_and_retry_media") as verify:
            _post_components_with_media_retry(
                channel_id="123",
                files=[io.BytesIO(b"vid")],
                flags=32768,
                components=self._raw_components(1),
            )
        verify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
