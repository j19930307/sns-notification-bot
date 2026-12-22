"""Discord Components v2 card delivery for Cosmo Room posts."""

import re

from shared.discord_card import (
    MAX_BYTES,
    VideoUnavailable,
    author_title,
    download_http_video as download_video,
    get_platform_config,
    literal,
    parse_timestamp,
    post_components,
    resolve_platform_emoji,
    safe_url,
    send_card_post,
)


def _download_for_card(url, file, limit):
    return download_video(url, file, limit, report_oversize=True)


def _oversize_video_link(url):
    # Only a query-free direct MP4 on the known public resource host is eligible.
    if not isinstance(url, str) or len(url) > 1500:
        return None
    if not re.fullmatch(r'https://resources\.cosmo\.fans/[A-Za-z0-9_./-]+\.mp4', url):
        return None
    if any(part in ('.', '..') for part in url.split('/')[3:]):
        return None
    return url


def resolve_cosmo_emoji():
    return resolve_platform_emoji('cosmo')


def send_post(channel, post, post_message=post_components, download=_download_for_card, emoji=''):
    # The scheduler injects the legacy HTTP downloader; preserve custom injections.
    if download is download_video:
        download = _download_for_card
    author = post.get('author') if isinstance(post.get('author'), dict) else {}
    media_list = post.get('media')
    media = [
        (item.get('kind'), item.get('url'))
        for item in media_list
        if isinstance(item, dict) and item.get('kind') in ('image', 'video')
    ] if isinstance(media_list, list) else []
    return send_card_post(
        channel,
        platform='cosmo',
        author_name=author.get('nickname'),
        author_avatar=author.get('profileImage'),
        body=post.get('content'),
        post_link=None,
        created_at=post.get('createdAt'),
        media=media,
        post_message=post_message,
        download=download,
        emoji=emoji,
        oversize_link=_oversize_video_link,
    )
