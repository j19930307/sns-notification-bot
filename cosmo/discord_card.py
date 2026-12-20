"""Discord Components v2 card delivery for Cosmo Room posts."""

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


def resolve_cosmo_emoji():
    return resolve_platform_emoji('cosmo')


def send_post(channel, post, post_message=post_components, download=download_video, emoji=''):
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
    )
