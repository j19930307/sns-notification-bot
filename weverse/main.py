import logging
import os
import json
import re
import tempfile
from contextlib import ExitStack
from urllib.parse import quote, urlsplit

import requests

from weverse.api import WeverseAPI
from weverse.bot import run
from weverse.video import MAX_BYTES, VideoUnavailable, download_video


def safe_url(value, host):
    if not isinstance(value, str) or len(value) > 1500 or any(c.isspace() or ord(c) < 32 or c in '<>()\\' for c in value):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme == 'https' and parsed.netloc == host and parsed.path.startswith('/')
    except ValueError:
        return False


def literal(value):
    for c in ('\\', '`', '*', '_', '~', '|', '<', '>', '[', ']', '(', ')'):
        value = value.replace(c, '\\' + c)
    return value.replace('@', '@\u200b')


def author_title(name, link):
    # Only link characters known not to be emoji; ambiguous scripts fall back.
    name = ''.join(' ' if ord(c) < 32 or ord(c) == 127 else c for c in name[:100])
    match = None if '<' in name or '>' in name else re.search(r'[A-Za-z\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3]+', name)
    if match and ((match.start() and name[match.start() - 1] == '\u200d') or
                  (match.end() < len(name) and name[match.end()] in '\u200d\ufe0e\ufe0f\u20e3')):
        match = None
    if match:
        content = literal(name[:match.start()]) + f'[{literal(match.group())}]({link})' + literal(name[match.end():])
    else:
        parts = re.split(r'(<a?:[A-Za-z0-9_]{2,32}:[0-9]{1,20}>)', name)
        content = ''.join(part if i % 2 else literal(part) for i, part in enumerate(parts)) + f' [查看貼文]({link})'
    return f'**{content}**'


def post_components(channel_id, files=None, **payload):
    options = {'json': payload} if not files else {
        'data': {'payload_json': json.dumps(payload)},
        'files': {f'files[{i}]': (f'video{i}.mp4', file, 'video/mp4') for i, file in enumerate(files)},
    }
    response = requests.post(
        f'https://discord.com/api/v10/channels/{channel_id}/messages',
        headers={'Authorization': f'Bot {os.environ["BOT_TOKEN"]}'},
        timeout=60, **options,
    )
    response.raise_for_status()
    return response


def resolve_weverse_emoji():
    """Resolve this run's bot-owned application emoji without blocking delivery."""
    headers = {'Authorization': f'Bot {os.environ["BOT_TOKEN"]}'}
    try:
        response = requests.get('https://discord.com/api/v10/oauth2/applications/@me', headers=headers, timeout=5)
        response.raise_for_status()
        app_id = response.json()['id']
        if not isinstance(app_id, str) or not re.fullmatch(r'[0-9]{1,20}', app_id):
            logging.warning('Discord application ID invalid; using text footer')
            return ''
        response = requests.get(f'https://discord.com/api/v10/applications/{app_id}/emojis', headers=headers, timeout=5)
        response.raise_for_status()
        for emoji in response.json()['items']:
            emoji_id = emoji.get('id')
            if emoji.get('name') == 'sns_weverse' and isinstance(emoji_id, str) and re.fullmatch(r'[0-9]{1,20}', emoji_id):
                return f'<{"a" if emoji.get("animated") is True else ""}:sns_weverse:{emoji_id}>'
        logging.warning('Discord application emoji sns_weverse not found; using text footer')
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        logging.warning('Discord application emoji lookup failed; using text footer')
    return ''


def send_post(channel, post, post_message, download=None, emoji=''):
    with ExitStack() as stack:
        return _send_post(channel, post, post_message, download, stack, emoji)


def _send_post(channel, post, post_message, download, stack, emoji):
    link = post.get('shareUrl')
    if not safe_url(link, 'weverse.io'):
        raise ValueError('Invalid Weverse post URL')
    parsed = urlsplit(link)
    try:
        link = f'{parsed.scheme}://{parsed.netloc}{quote(parsed.path, safe="/%-._~")}'
    except UnicodeError:
        raise ValueError('Invalid Weverse post URL') from None
    if len(link) > 1500:
        raise ValueError('Invalid Weverse post URL')
    body = post.get('plainBody') or ''
    if not isinstance(body, str):
        raise ValueError('Invalid Weverse post text')
    author = post.get('author') if isinstance(post.get('author'), dict) else {}
    name = author.get('profileName')
    name = name if isinstance(name, str) and name.strip() else 'Weverse'
    title = author_title(name, link)
    text = title + ('\n\n' + literal(body)[:max(0, 1900 - len(title))] if body else '')
    text_component = {'type': 10, 'content': text}
    avatar = author.get('profileImageUrl')
    if safe_url(avatar, 'phinf.wevpstatic.net'):
        first = {'type': 9, 'components': [text_component], 'accessory': {'type': 11, 'media': {'url': avatar}}}
    else:
        first = text_component
    footer = f'-# {emoji + " " if emoji else ""}Weverse'
    timestamp = post.get('publishedAt')
    if type(timestamp) is int and 0 <= timestamp <= 253402300799999:
        footer += f' · <t:{timestamp // 1000}:s>'
    images, pending_files, files, cards = [], [], [], []
    total_bytes = 0
    first_card = True
    component_count = 0

    def send_message():
        nonlocal cards, files, total_bytes, component_count
        if not cards:
            return
        kwargs = {'files': files} if files else {}
        post_message(channel_id=channel, flags=32768, components=cards, allowed_mentions={'parse': []}, **kwargs)
        for file in files:
            file.close()
        cards, files, total_bytes, component_count = [], [], 0, 0

    def flush(notice=False, force=False):
        nonlocal images, pending_files, cards, files, first_card, component_count, total_bytes
        if not images and not notice and not force:
            return
        components = [first] if first_card else []
        # Count the container, all nested children, and a section's accessory.
        count = 1 + (3 if first_card and first.get('type') == 9 else int(first_card))
        count += bool(images) + bool(notice) + 1
        if cards and component_count + count > 40:
            send_message()
        if images:
            urls = []
            for item in images:
                if isinstance(item, str):
                    urls.append(item)
                else:
                    urls.append(f'attachment://video{len(files)}.mp4')
                    files.append(item)
                    total_bytes += os.fstat(item.fileno()).st_size
            components.append({'type': 12, 'items': [{'media': {'url': url}} for url in urls]})
        if notice:
            components.append({'type': 10, 'content': 'Video unavailable or exceeds upload limit; view it on Weverse.'})
        components.append({'type': 10, 'content': footer})
        cards.append({'type': 17, 'accent_color': 709818, 'components': components})
        component_count += count
        images, pending_files = [], []
        first_card = False

    attachments = post.get('orderedAttachments')
    if isinstance(attachments, list):
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            data = attachment.get('data')
            if attachment.get('type') == 'photo' and isinstance(data, dict):
                url = data.get('url')
                if safe_url(url, 'phinf.wevpstatic.net'):
                    if len(images) == 10:
                        flush()
                    images.append(url)
            elif attachment.get('type') == 'video':
                file = stack.enter_context(tempfile.NamedTemporaryFile(mode='w+b')) if download else None
                try:
                    available = download(data, file, MAX_BYTES) if download else False
                except VideoUnavailable:
                    available = False
                if available and file is not None:
                    file.seek(0, os.SEEK_END)
                    size = file.tell()
                    available = size <= MAX_BYTES
                if not available or file is None:
                    if file:
                        file.close()
                    flush()
                    flush(notice=True)
                    continue
                if len(images) == 10:
                    flush()
                pending_bytes = sum(os.fstat(f.fileno()).st_size for f in pending_files)
                if len(files) + len(pending_files) >= 10 or total_bytes + pending_bytes + size > MAX_BYTES:
                    flush()
                    if len(files) >= 10 or total_bytes + size > MAX_BYTES:
                        send_message()
                file.seek(0)
                images.append(file)
                pending_files.append(file)
    flush(force=first_card)
    send_message()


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
