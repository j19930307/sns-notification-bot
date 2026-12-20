import logging
import os

import requests

from shared.discord_card import (
    author_title,
    get_platform_config,
    literal,
    post_components as _post_components,
    resolve_application_emoji,
    safe_url,
    send_card_post,
)
from weverse.api import WeverseAPI
from weverse.bot import run
from weverse.video import download_video


def post_components(channel_id, files=None, **payload):
    return _post_components(channel_id, files=files, http_post=requests.post, **payload)


def resolve_weverse_emoji():
    """Resolve this run's bot-owned application emoji without blocking delivery."""
    return resolve_application_emoji(get_platform_config('weverse').resolved_emoji_name, http_get=requests.get)


def send_post(channel, post, post_message, download=None, emoji=''):
    link = post.get('shareUrl')
    if link is None:
        raise ValueError('Invalid Weverse post URL')
    author = post.get('author') if isinstance(post.get('author'), dict) else {}
    attachments = post.get('orderedAttachments')
    media = []
    if isinstance(attachments, list):
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            data = attachment.get('data')
            if attachment.get('type') == 'photo' and isinstance(data, dict):
                media.append(('image', data.get('url')))
            elif attachment.get('type') == 'video':
                media.append(('video', data))
    return send_card_post(
        channel,
        platform='weverse',
        author_name=author.get('profileName'),
        author_avatar=author.get('profileImageUrl'),
        body=post.get('plainBody'),
        post_link=link,
        created_at=post.get('publishedAt'),
        media=media,
        post_message=post_message,
        download=download,
        emoji=emoji,
    )


def main():
    from dotenv import load_dotenv
    import firebase_admin
    from firebase_admin import credentials, firestore
    from sns_core import decode_base64_json

    load_dotenv()
    key = os.getenv('FIREBASE_ADMIN_KEY')
    if not key or not os.getenv('BOT_TOKEN'):
        raise RuntimeError('FIREBASE_ADMIN_KEY and BOT_TOKEN are required')
    firebase_admin.initialize_app(credentials.Certificate(decode_base64_json(key)))
    api = WeverseAPI()
    emoji = resolve_weverse_emoji()
    run(firestore.client(), api.fetch_page, lambda channel, post: send_post(channel, post, post_components, lambda data, file, limit: download_video(api, data, file, limit), emoji))


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    try:
        main()
    except Exception:
        logging.error('Weverse polling failed; see subscription warnings')
        raise SystemExit(1) from None
