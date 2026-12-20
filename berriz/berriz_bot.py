import asyncio
import random
from datetime import datetime, timezone

import requests
from dateutil import parser
from fake_useragent import UserAgent
from sns_core import FirestoreSubscriptionStore, PostAuthor, SocialPlatform, SocialPost

from shared.discord_card import (
    download_media_video,
    post_components,
    resolve_platform_emoji,
    send_social_post,
)

VIDEO_URL_KEYS = ("videoUrl", "url", "hlsPath", "playUrl", "sourceUrl")


class BerrizBot:
    def __init__(self, firestore: FirestoreSubscriptionStore):
        self.__firestore = firestore
        self.__emoji: str | None = None

    def _request_headers(self) -> dict[str, str]:
        return {"user-agent": UserAgent().random}

    def _get_emoji(self) -> str:
        if self.__emoji is None:
            self.__emoji = resolve_platform_emoji(SocialPlatform.BERRIZ)
        return self.__emoji

    def _send_social_post_with_all_media(self, channel_id: str, social_post: SocialPost) -> None:
        """Send the post using Components v2 cards matching Weverse's layout and media handling."""
        send_social_post(
            channel_id,
            social_post,
            platform=SocialPlatform.BERRIZ,
            post_message=post_components,
            download=download_media_video,
            emoji=self._get_emoji(),
        )

    @staticmethod
    def _extract_video_urls(media: dict) -> list[str]:
        video_items = media.get("video") or media.get("videos") or []
        if isinstance(video_items, (str, dict)):
            video_items = [video_items]

        video_urls = []
        for item in video_items:
            if isinstance(item, str) and item:
                video_urls.append(item)
                continue
            if not isinstance(item, dict):
                continue
            for key in VIDEO_URL_KEYS:
                value = item.get(key)
                if isinstance(value, str) and value:
                    video_urls.append(value)
                    break
        return video_urls

    async def execute(self) -> None:
        subscribed_list = await self.__firestore.get_subscribed_list(SocialPlatform.BERRIZ)
        for doc in subscribed_list:
            await asyncio.sleep(random.uniform(3, 5))

            artist = doc.id
            community_id = doc.get("community_id")
            board_id = doc.get("board_id")
            discord_channel_id = doc.get("discord_channel_id")
            last_updated = doc.get("updated_at")
            print(f"{artist} 上次發文時間: {last_updated}")
            print("開始抓取 Berriz 資料...")
            posts = self._extract_posts_data(
                group_name=artist,
                community_id=community_id,
                board_id=board_id,
                last_updated=last_updated,
            )
            if not posts:
                print("沒有新的 Berriz 貼文")
                continue

            for post in sorted(posts, key=lambda item: item.created_at):
                self._send_social_post_with_all_media(discord_channel_id, post)
                if post.created_at is not None:
                    print(f"更新最後發文時間: {post.created_at}")
                    await self.__firestore.set_updated_at(SocialPlatform.BERRIZ, artist, post.created_at)

    def _extract_posts_data(
        self,
        group_name: str,
        community_id: str,
        board_id: str,
        last_updated: datetime,
    ) -> list[SocialPost]:
        url = f"https://svc-api.berriz.in/service/v1/community/{community_id}/boards/{board_id}/feed?pageSize=10"
        response = requests.get(url=url, headers=self._request_headers(), timeout=20)
        response.raise_for_status()
        contents = response.json()["data"]["contents"]

        posts = []
        for content in contents:
            post = content["post"]
            writer = content["writer"]
            created_at = parser.isoparse(post["createdAt"]).astimezone(timezone.utc)
            if created_at <= last_updated:
                continue

            media = post.get("media") or {}
            images = [
                photo["imageUrl"]
                for photo in media.get("photo") or []
                if isinstance(photo, dict) and photo.get("imageUrl")
            ]
            posts.append(
                SocialPost(
                    post_link=f"https://berriz.in/en/{group_name}/board/{board_id}/post/{post['postId']}/",
                    author=PostAuthor(name=writer["name"], url=writer["imageUrl"]),
                    text=post.get("body") or "",
                    images=images,
                    videos=self._extract_video_urls(media),
                    created_at=created_at,
                )
            )
        return posts
