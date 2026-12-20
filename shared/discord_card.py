"""Shared Discord Components v2 card delivery for Weverse, Cosmo, Berriz, and b.stage."""

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import IntEnum
import json
import logging
import os
import re
import shutil
import tempfile
from urllib.parse import quote, urlsplit

import requests
from sns_core.clients.discord_messages import resolve_source
from sns_core.clients.weverse import MAX_BYTES, VideoUnavailable
from sns_core.utils.media import download_m3u8_to_mp4

DISCORD_API_BASE = 'https://discord.com/api/v10'
COMPONENTS_V2_FLAG = 1 << 15
MAX_GALLERY_ITEMS = 10
MAX_FILES_PER_MESSAGE = 10
MAX_COMPONENTS_PER_MESSAGE = 40
MAX_TEXT_LENGTH = 1900
MAX_URL_LENGTH = 1500
MAX_AUTHOR_NAME_LENGTH = 100
MAX_UNIX_TIMESTAMP = 253402300799
STREAM_CHUNK_BYTES = 65536
HTTP_TIMEOUT_SECONDS = 60
EMOJI_LOOKUP_TIMEOUT_SECONDS = 5
VIDEO_DOWNLOAD_TIMEOUT = (10, 30)
VIDEO_UNAVAILABLE_TEMPLATE = 'Video unavailable or exceeds upload limit; view it on {source_name}.'
CUSTOM_EMOJI_PATTERN = re.compile(r'(<a?:[A-Za-z0-9_]{2,32}:[0-9]{1,20}>)')
SNOWFLAKE_PATTERN = re.compile(r'[0-9]{1,20}')
LINKABLE_TEXT_PATTERN = re.compile(r'[A-Za-z\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3]+')
MARKDOWN_ESCAPE_CHARS = ('\\', '`', '*', '_', '~', '|', '<', '>', '[', ']', '(', ')')


class ComponentType(IntEnum):
    SECTION = 9
    TEXT_DISPLAY = 10
    THUMBNAIL = 11
    MEDIA_GALLERY = 12
    CONTAINER = 17


@dataclass(frozen=True)
class PlatformCardConfig:
    key: str
    source_name: str
    accent_color: int
    emoji_name: str | None = None
    icon_url: str | None = None
    link_host: str | None = None
    image_host: str | None = None

    @property
    def resolved_emoji_name(self) -> str:
        return self.emoji_name or f'sns_{self.key}'


PLATFORM_CONFIGS: dict[str, PlatformCardConfig] = {
    'weverse': PlatformCardConfig(
        key='weverse',
        source_name='Weverse',
        accent_color=0x0AD4BA,
        link_host='weverse.io',
        image_host='phinf.wevpstatic.net',
    ),
    'cosmo': PlatformCardConfig(
        key='cosmo',
        source_name='Cosmo Room',
        accent_color=0x7A5AF8,
        icon_url='https://is1-ssl.mzstatic.com/image/thumb/Purple221/v4/47/00/a9/4700a95a-88e5-39f8-27e1-d2d21c473a19/AppIcon-0-0-1x_U007ephone-0-1-85-220.png/512x512bb.jpg',
    ),
    'berriz': PlatformCardConfig(
        key='berriz',
        source_name='Berriz',
        accent_color=0x7856FF,
        icon_url='https://is1-ssl.mzstatic.com/image/thumb/Purple221/v4/bc/89/c1/bc89c180-8705-949a-2bd7-feaef8ddf7dc/AppIcon-0-0-1x_U007epad-0-1-sRGB-85-220.png/512x512bb.jpg',
    ),
    'bstage': PlatformCardConfig(
        key='bstage',
        source_name='b.stage',
        accent_color=0x2D2D2D,
        icon_url='https://is1-ssl.mzstatic.com/image/thumb/Purple211/v4/7a/a6/5f/7aa65f0d-8c9d-dcd0-823a-34d377288f05/AppIcon-0-0-1x_U007epad-0-1-85-220.png/512x512bb.jpg',
    ),
    'mnet_plus': PlatformCardConfig(
        key='mnet_plus',
        source_name='Plus Chat',
        accent_color=0xFF4081,
        emoji_name='sns_pluschat',
        icon_url='https://is1-ssl.mzstatic.com/image/thumb/Purple221/v4/a7/85/b4/a785b429-0680-f7ca-bee4-da76381dc4be/AppIcon-0-0-1x_U007epad-0-1-85-220.png/512x512bb.jpg',
    ),
}


def _parse_color_override(raw: str | None, default: int) -> int:
    if not raw:
        return default
    text = raw.strip()
    try:
        if text.startswith('#'):
            value = int(text[1:], 16)
        elif text.lower().startswith('0x'):
            value = int(text, 16)
        else:
            value = int(text, 10)
    except ValueError:
        logging.warning('Invalid card color override; using default')
        return default
    return value if 0 <= value <= 0xFFFFFF else default


def get_platform_config(platform) -> PlatformCardConfig:
    key = getattr(platform, 'name', platform)
    key = str(key).strip().lower()
    if key not in PLATFORM_CONFIGS:
        raise ValueError(f'Unknown platform card config: {platform}')
    base = PLATFORM_CONFIGS[key]
    env_key = key.upper()
    accent_color = _parse_color_override(os.environ.get(f'DISCORD_CARD_COLOR_{env_key}'), base.accent_color)
    emoji_override = (os.environ.get(f'DISCORD_CARD_EMOJI_{env_key}') or '').strip()
    emoji_name = emoji_override or base.resolved_emoji_name
    return PlatformCardConfig(
        key=base.key,
        source_name=base.source_name,
        accent_color=accent_color,
        emoji_name=emoji_name,
        icon_url=base.icon_url,
        link_host=base.link_host,
        image_host=base.image_host,
    )


def safe_url(value, host=None):
    if (
        not isinstance(value, str)
        or len(value) > MAX_URL_LENGTH
        or any(c.isspace() or ord(c) < 32 or c in '<>()\\' for c in value)
    ):
        return False
    try:
        parsed = urlsplit(value)
        host_ok = parsed.netloc == host if host is not None else bool(parsed.netloc)
        return parsed.scheme == 'https' and host_ok and parsed.path.startswith('/')
    except ValueError:
        return False


def sanitize_link(value, host=None):
    if not safe_url(value, host):
        raise ValueError('Invalid post URL')
    parsed = urlsplit(value)
    try:
        link = f'{parsed.scheme}://{parsed.netloc}{quote(parsed.path, safe="/%-._~")}'
    except UnicodeError:
        raise ValueError('Invalid post URL') from None
    if len(link) > MAX_URL_LENGTH:
        raise ValueError('Invalid post URL')
    return link


def literal(value):
    for c in MARKDOWN_ESCAPE_CHARS:
        value = value.replace(c, '\\' + c)
    return value.replace('@', '@\u200b')


def author_title(name, link=None):
    # Only link characters known not to be emoji; ambiguous scripts fall back.
    name = ''.join(' ' if ord(c) < 32 or ord(c) == 127 else c for c in name[:MAX_AUTHOR_NAME_LENGTH])
    if link:
        match = None if '<' in name or '>' in name else LINKABLE_TEXT_PATTERN.search(name)
        if match and ((match.start() and name[match.start() - 1] == '\u200d') or
                      (match.end() < len(name) and name[match.end()] in '\u200d\ufe0e\ufe0f\u20e3')):
            match = None
        if match:
            content = literal(name[:match.start()]) + f'[{literal(match.group())}]({link})' + literal(name[match.end():])
        else:
            parts = CUSTOM_EMOJI_PATTERN.split(name)
            content = ''.join(part if i % 2 else literal(part) for i, part in enumerate(parts)) + f' [查看貼文]({link})'
    else:
        parts = CUSTOM_EMOJI_PATTERN.split(name)
        content = ''.join(part if i % 2 else literal(part) for i, part in enumerate(parts))
    return f'**{content}**'


def parse_timestamp(value):
    if type(value) is int:
        return value // 1000 if 0 <= value <= MAX_UNIX_TIMESTAMP * 1000 + 999 else None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        ts = int(dt.timestamp())
    elif isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ts = int(dt.timestamp())
    else:
        return None
    return ts if 0 <= ts <= MAX_UNIX_TIMESTAMP else None


def post_components(channel_id, files=None, http_post=None, **payload):
    options = {'json': payload} if not files else {
        'data': {'payload_json': json.dumps(payload)},
        'files': {f'files[{i}]': (f'video{i}.mp4', file, 'video/mp4') for i, file in enumerate(files)},
    }
    post = http_post or requests.post
    response = post(
        f'{DISCORD_API_BASE}/channels/{channel_id}/messages',
        headers={'Authorization': f'Bot {os.environ["BOT_TOKEN"]}'},
        timeout=HTTP_TIMEOUT_SECONDS,
        **options,
    )
    response.raise_for_status()
    return response


def resolve_application_emoji(emoji_name, *, icon_url=None, http_get=None, http_post=None):
    """Resolve this run's bot-owned application emoji, auto-uploading from icon_url if missing."""
    import base64

    token = os.environ.get('BOT_TOKEN')
    if not token or not emoji_name:
        return ''
    headers = {'Authorization': f'Bot {token}'}
    get = http_get or requests.get
    post = http_post or requests.post
    try:
        response = get(f'{DISCORD_API_BASE}/oauth2/applications/@me', headers=headers, timeout=EMOJI_LOOKUP_TIMEOUT_SECONDS)
        response.raise_for_status()
        app_id = response.json()['id']
        if not isinstance(app_id, str) or not SNOWFLAKE_PATTERN.fullmatch(app_id):
            logging.warning('Discord application ID invalid; using text footer')
            return ''
        response = get(f'{DISCORD_API_BASE}/applications/{app_id}/emojis', headers=headers, timeout=EMOJI_LOOKUP_TIMEOUT_SECONDS)
        response.raise_for_status()
        for emoji in response.json()['items']:
            emoji_id = emoji.get('id')
            if emoji.get('name') == emoji_name and isinstance(emoji_id, str) and SNOWFLAKE_PATTERN.fullmatch(emoji_id):
                return f'<{"a" if emoji.get("animated") is True else ""}:{emoji_name}:{emoji_id}>'
        if icon_url and safe_url(icon_url):
            img_resp = get(icon_url, timeout=15)
            img_resp.raise_for_status()
            ctype = (img_resp.headers.get('Content-Type') or 'image/png').split(';')[0].strip()
            data_uri = f'data:{ctype};base64,{base64.b64encode(img_resp.content).decode("ascii")}'
            created = post(
                f'{DISCORD_API_BASE}/applications/{app_id}/emojis',
                headers=headers,
                json={'name': emoji_name, 'image': data_uri},
                timeout=15,
            )
            created.raise_for_status()
            created_data = created.json()
            emoji_id = created_data.get('id')
            if isinstance(emoji_id, str) and SNOWFLAKE_PATTERN.fullmatch(emoji_id):
                return f'<{"a" if created_data.get("animated") is True else ""}:{emoji_name}:{emoji_id}>'
        logging.warning('Discord application emoji %s not found; using text footer', emoji_name)
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        logging.warning('Discord application emoji lookup failed; using text footer')
    return ''


def resolve_platform_emoji(platform, *, http_get=None, http_post=None):
    config = get_platform_config(platform)
    return resolve_application_emoji(
        config.resolved_emoji_name,
        icon_url=config.icon_url,
        http_get=http_get,
        http_post=http_post,
    )


def download_http_video(url, file, limit=MAX_BYTES):
    if not safe_url(url):
        raise VideoUnavailable('Untrusted video URL')
    try:
        with requests.get(url, stream=True, timeout=VIDEO_DOWNLOAD_TIMEOUT) as response:
            if response.status_code in (404, 410):
                raise VideoUnavailable('Video unavailable')
            response.raise_for_status()
            content_type = (response.headers.get('Content-Type') or '').lower()
            if content_type.startswith('text/'):
                raise VideoUnavailable('Invalid video content type')
            length = response.headers.get('Content-Length')
            if length is not None:
                try:
                    if int(length) > limit:
                        return False
                except ValueError:
                    pass
            total = 0
            for chunk in response.iter_content(chunk_size=STREAM_CHUNK_BYTES):
                if not chunk:
                    continue
                total += len(chunk)
                if total > limit:
                    return False
                file.write(chunk)
            if total == 0:
                raise VideoUnavailable('Empty video')
            file.seek(0)
            return True
    except VideoUnavailable:
        raise
    except requests.RequestException:
        raise RuntimeError('Video download failed') from None


def download_m3u8_video(url, file, limit=MAX_BYTES, downloader=download_m3u8_to_mp4):
    if not safe_url(url):
        raise VideoUnavailable('Untrusted video URL')
    with tempfile.TemporaryDirectory(prefix='sns-video-') as tmp_dir:
        out_path = os.path.join(tmp_dir, 'video.mp4')
        result = downloader(url, out_path)
        if not result or not os.path.exists(result):
            return False
        size = os.path.getsize(result)
        if size == 0:
            raise VideoUnavailable('Empty video')
        if size > limit:
            return False
        with open(result, 'rb') as src:
            shutil.copyfileobj(src, file)
        file.seek(0)
        return True


def download_media_video(url, file, limit=MAX_BYTES):
    if not safe_url(url):
        raise VideoUnavailable('Untrusted video URL')
    if urlsplit(url).path.lower().endswith('.m3u8'):
        return download_m3u8_video(url, file, limit)
    return download_http_video(url, file, limit)


def _resolve_source_name(config: PlatformCardConfig, post_link: str | None) -> str:
    if post_link:
        host = urlsplit(post_link).netloc
        resolved = resolve_source(host)
        if resolved and resolved[0]:
            return resolved[0]
    return config.source_name


def send_card_post(
    channel,
    *,
    platform=None,
    source_name=None,
    accent_color=None,
    author_name,
    author_avatar=None,
    body='',
    post_link=None,
    created_at=None,
    media=(),
    image_host=None,
    link_host=None,
    post_message=post_components,
    download=download_media_video,
    emoji='',
):
    if platform is not None:
        config = get_platform_config(platform)
        source_name = source_name or _resolve_source_name(config, post_link)
        accent_color = config.accent_color if accent_color is None else accent_color
        image_host = config.image_host if image_host is None else image_host
        link_host = config.link_host if link_host is None else link_host
    if not source_name or accent_color is None:
        raise ValueError('platform or both source_name and accent_color are required')
    with ExitStack() as stack:
        return _send_card_post(
            channel=channel,
            source_name=source_name,
            accent_color=accent_color,
            author_name=author_name,
            author_avatar=author_avatar,
            body=body,
            post_link=post_link,
            created_at=created_at,
            media=media,
            image_host=image_host,
            link_host=link_host,
            post_message=post_message,
            download=download,
            stack=stack,
            emoji=emoji,
        )


def send_social_post(
    channel,
    social_post,
    *,
    platform,
    post_message=post_components,
    download=download_media_video,
    emoji='',
):
    media = [
        ('image', url) for url in (social_post.images or [])
    ] + [
        ('video', url) for url in (social_post.videos or [])
    ]
    return send_card_post(
        channel,
        platform=platform,
        author_name=social_post.author.name,
        author_avatar=social_post.author.url,
        body=social_post.text,
        post_link=social_post.post_link,
        created_at=social_post.created_at,
        media=media,
        post_message=post_message,
        download=download,
        emoji=emoji,
    )


def _send_card_post(
    *,
    channel,
    source_name,
    accent_color,
    author_name,
    author_avatar,
    body,
    post_link,
    created_at,
    media,
    image_host,
    link_host,
    post_message,
    download,
    stack,
    emoji,
):
    link = sanitize_link(post_link, host=link_host) if post_link is not None else None
    body = body or ''
    if not isinstance(body, str):
        raise ValueError(f'Invalid {source_name} post text')
    name = author_name if isinstance(author_name, str) and author_name.strip() else source_name
    title = author_title(name, link)
    text = title + ('\n\n' + literal(body)[:max(0, MAX_TEXT_LENGTH - len(title))] if body else '')
    text_component = {'type': int(ComponentType.TEXT_DISPLAY), 'content': text}
    if safe_url(author_avatar, host=image_host):
        first = {
            'type': int(ComponentType.SECTION),
            'components': [text_component],
            'accessory': {'type': int(ComponentType.THUMBNAIL), 'media': {'url': author_avatar}},
        }
    else:
        first = text_component
    footer = f'-# {emoji or source_name}'
    timestamp = parse_timestamp(created_at)
    if timestamp is not None:
        footer += f' · <t:{timestamp}:s>'

    images, pending_files, files, cards = [], [], [], []
    total_bytes = 0
    first_card = True
    component_count = 0

    def send_message():
        nonlocal cards, files, total_bytes, component_count
        if not cards:
            return
        kwargs = {'files': files} if files else {}
        post_message(
            channel_id=channel,
            flags=COMPONENTS_V2_FLAG,
            components=cards,
            allowed_mentions={'parse': []},
            **kwargs,
        )
        for file in files:
            file.close()
        cards, files, total_bytes, component_count = [], [], 0, 0

    def flush(notice=False, force=False):
        nonlocal images, pending_files, cards, files, first_card, component_count, total_bytes
        if not images and not notice and not force:
            return
        components = [first] if first_card else []
        # Count the container, all nested children, and a section's accessory.
        count = 1 + (3 if first_card and first.get('type') == ComponentType.SECTION else int(first_card))
        count += bool(images) + bool(notice) + 1
        if cards and component_count + count > MAX_COMPONENTS_PER_MESSAGE:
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
            components.append({'type': int(ComponentType.MEDIA_GALLERY), 'items': [{'media': {'url': url}} for url in urls]})
        if notice:
            components.append({
                'type': int(ComponentType.TEXT_DISPLAY),
                'content': VIDEO_UNAVAILABLE_TEMPLATE.format(source_name=source_name),
            })
        components.append({'type': int(ComponentType.TEXT_DISPLAY), 'content': footer})
        cards.append({'type': int(ComponentType.CONTAINER), 'accent_color': accent_color, 'components': components})
        component_count += count
        images, pending_files = [], []
        first_card = False

    for kind, item in media:
        if kind == 'image':
            if safe_url(item, host=image_host):
                if len(images) == MAX_GALLERY_ITEMS:
                    flush()
                images.append(item)
        elif kind == 'video':
            file = stack.enter_context(tempfile.NamedTemporaryFile(mode='w+b')) if download else None
            try:
                available = download(item, file, MAX_BYTES) if download else False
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
            if len(images) == MAX_GALLERY_ITEMS:
                flush()
            pending_bytes = sum(os.fstat(f.fileno()).st_size for f in pending_files)
            if len(files) + len(pending_files) >= MAX_FILES_PER_MESSAGE or total_bytes + pending_bytes + size > MAX_BYTES:
                flush()
                if len(files) >= MAX_FILES_PER_MESSAGE or total_bytes + size > MAX_BYTES:
                    send_message()
            file.seek(0)
            images.append(file)
            pending_files.append(file)

    flush(force=first_card)
    send_message()
