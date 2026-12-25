"""Discord Components v2 card delivery for Cosmo Room posts."""

import copy
import io
import json
import logging
import os
import re
import time
from urllib.parse import urlsplit

import requests

from shared.discord_card import (
    DISCORD_API_BASE,
    MAX_BYTES,
    MAX_FILES_PER_MESSAGE,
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

MEDIA_LOADING = 1
MEDIA_LOADED_SUCCESS = 2
MEDIA_LOADED_NOT_FOUND = 3
MEDIA_POLL_DELAY_SECONDS = 2.5
MEDIA_MAX_POLLS = 3
MEDIA_RETRY_DELAYS_SECONDS = (5.0, 10.0)
MEDIA_HTTP_TIMEOUT_SECONDS = 15
POST_HTTP_TIMEOUT_SECONDS = 60
_SNOWFLAKE_RE = re.compile(r'[0-9]{1,20}')
_IMAGE_CONTENT_TYPES = {
    'image/jpeg': '.jpg',
    'image/jpg': '.jpg',
    'image/png': '.png',
    'image/webp': '.webp',
    'image/gif': '.gif',
}
_VIDEO_EXTENSIONS = ('.mp4', '.m3u8', '.mov', '.webm')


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


def _is_downloadable_image_url(url):
    if not isinstance(url, str) or not url.startswith('https://'):
        return False
    path = urlsplit(url).path.lower()
    return not path.endswith(_VIDEO_EXTENSIONS)


def _download_image_bytes(url, max_bytes, *, http_get=None):
    if max_bytes <= 0 or not _is_downloadable_image_url(url):
        return None
    get = http_get or requests.get
    try:
        with get(url, stream=True, timeout=MEDIA_HTTP_TIMEOUT_SECONDS) as resp:
            if resp.status_code != 200:
                return None
            content_type = (resp.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
            ext = _IMAGE_CONTENT_TYPES.get(content_type)
            if not ext:
                return None
            raw_len = resp.headers.get('Content-Length')
            if raw_len is not None:
                try:
                    if int(raw_len) > max_bytes:
                        return None
                except ValueError:
                    pass
            buf = bytearray()
            for chunk in resp.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                if len(buf) + len(chunk) > max_bytes:
                    return None
                buf.extend(chunk)
            if not buf:
                return None
            return bytes(buf), content_type, ext
    except (requests.RequestException, ValueError, TypeError) as exc:
        logging.warning('Cosmo image download failed for %s; falling back to external URL: %s', url, exc)
        return None


def _resolve_upload_budget(channel_id):
    try:
        from sns_core.clients.discord_cards import _channel_upload_limit
        limit = _channel_upload_limit(channel_id)
        if isinstance(limit, int) and limit > 0:
            return limit
    except Exception:
        pass
    return MAX_BYTES


def _file_size(file_obj):
    try:
        return os.fstat(file_obj.fileno()).st_size
    except (AttributeError, OSError, ValueError):
        pos = file_obj.tell()
        file_obj.seek(0, os.SEEK_END)
        size = file_obj.tell()
        file_obj.seek(pos)
        return size


def _attach_gallery_images(components, existing_files, upload_budget, *, http_get=None):
    """Download gallery images and convert them to attachment:// uploads within Discord limits."""
    prepared = copy.deepcopy(components) if isinstance(components, list) else components
    file_entries = [
        (f'video{i}.mp4', f, 'video/mp4')
        for i, f in enumerate(existing_files or ())
    ]
    used_bytes = sum(_file_size(f) for _, f, _ in file_entries)
    img_idx = 0

    def walk(nodes):
        nonlocal used_bytes, img_idx
        if not isinstance(nodes, list):
            return
        for comp in nodes:
            if not isinstance(comp, dict):
                continue
            if comp.get('type') == 12:  # MEDIA_GALLERY
                for item in comp.get('items') or ():
                    media = item.get('media') if isinstance(item, dict) else None
                    if not isinstance(media, dict):
                        continue
                    if len(file_entries) >= MAX_FILES_PER_MESSAGE:
                        return
                    url = media.get('url')
                    if not _is_downloadable_image_url(url):
                        continue
                    remaining = upload_budget - used_bytes
                    downloaded = _download_image_bytes(url, remaining, http_get=http_get)
                    if downloaded is None:
                        continue
                    data, content_type, ext = downloaded
                    filename = f'image{img_idx}{ext}'
                    img_idx += 1
                    media['url'] = f'attachment://{filename}'
                    file_entries.append((filename, io.BytesIO(data), content_type))
                    used_bytes += len(data)
            if isinstance(comp.get('components'), list):
                walk(comp['components'])

    walk(prepared)
    return prepared, file_entries


def _cache_bust_components(components, attempt):
    """Append a retry query param to query-free resources.cosmo.fans URLs to bypass Discord negative cache."""
    updated = copy.deepcopy(components)
    for media in _iter_media_objects(updated):
        url = media.get('url')
        if (
            isinstance(url, str)
            and url.startswith('https://resources.cosmo.fans/')
            and '?' not in url
            and '#' not in url
        ):
            media['url'] = f'{url}?_retry={attempt}'
    return updated


def _iter_media_objects(components):
    if not isinstance(components, list):
        return
    for comp in components:
        if not isinstance(comp, dict):
            continue
        comp_type = comp.get('type')
        if comp_type == 12:  # MEDIA_GALLERY
            for item in comp.get('items') or ():
                media = item.get('media') if isinstance(item, dict) else None
                if isinstance(media, dict):
                    yield media
        elif comp_type == 11:  # THUMBNAIL
            media = comp.get('media')
            if isinstance(media, dict):
                yield media
        if isinstance(comp.get('accessory'), dict):
            yield from _iter_media_objects([comp['accessory']])
        if isinstance(comp.get('components'), list):
            yield from _iter_media_objects(comp['components'])


def _has_retryable_external_media(components):
    has_external = False
    for media in _iter_media_objects(components):
        url = media.get('url')
        if not isinstance(url, str):
            continue
        if url.startswith('attachment://'):
            return False
        if url.startswith('https://'):
            has_external = True
    return has_external


def _classify_media_item(media):
    state = media.get('loading_state')
    if state == MEDIA_LOADING:
        return 'loading'
    width = media.get('width')
    height = media.get('height')
    content_type = media.get('content_type')
    if (
        state == MEDIA_LOADED_SUCCESS
        and isinstance(width, int)
        and width > 0
        and isinstance(height, int)
        and height > 0
        and isinstance(content_type, str)
        and bool(content_type.strip())
    ):
        return 'ready'
    return 'failed'


def _external_media_statuses(components):
    statuses = []
    for media in _iter_media_objects(components):
        url = media.get('url')
        if isinstance(url, str) and url.startswith('https://'):
            statuses.append((
                _classify_media_item(media),
                media.get('loading_state'),
                media.get('width'),
                media.get('height'),
                media.get('content_type'),
            ))
    return statuses


def _verify_and_retry_media(
    channel_id,
    message_id,
    flags,
    components,
    initial_data=None,
    *,
    http_get=None,
    http_patch=None,
    sleep=time.sleep,
    poll_delay=MEDIA_POLL_DELAY_SECONDS,
    max_polls=MEDIA_MAX_POLLS,
    retry_delays=MEDIA_RETRY_DELAYS_SECONDS,
):
    token = os.environ.get('BOT_TOKEN')
    if not token or not isinstance(message_id, str) or not _SNOWFLAKE_RE.fullmatch(message_id):
        return
    headers = {'Authorization': f'Bot {token}'}
    url = f'{DISCORD_API_BASE}/channels/{channel_id}/messages/{message_id}'
    get = http_get or requests.get
    patch = http_patch or requests.patch

    def poll_until_settled(data):
        statuses = _external_media_statuses(data.get('components')) if isinstance(data, dict) else []
        for _ in range(max_polls):
            if statuses and all(s[0] == 'ready' for s in statuses):
                return statuses
            if statuses and all(s[0] != 'loading' for s in statuses):
                return statuses
            sleep(poll_delay)
            resp = get(url, headers=headers, timeout=MEDIA_HTTP_TIMEOUT_SECONDS)
            resp.raise_for_status()
            body = resp.json()
            statuses = _external_media_statuses(body.get('components')) if isinstance(body, dict) else []
        return statuses

    try:
        statuses = poll_until_settled(initial_data)
        if not statuses or all(s[0] == 'ready' for s in statuses):
            return
        for attempt, delay in enumerate(retry_delays, 1):
            logging.warning(
                'Cosmo Discord message %s has failed/incomplete media unfurl (%s); retrying PATCH (%d/%d) after %.1fs',
                message_id,
                statuses,
                attempt,
                len(retry_delays),
                delay,
            )
            sleep(delay)
            retry_components = _cache_bust_components(components, attempt)
            patch_resp = patch(
                url,
                headers=headers,
                json={'flags': flags, 'components': retry_components},
                timeout=MEDIA_HTTP_TIMEOUT_SECONDS,
            )
            patch_resp.raise_for_status()
            statuses = poll_until_settled(patch_resp.json())
            if all(s[0] == 'ready' for s in statuses):
                logging.info('Cosmo Discord message %s media unfurl recovered on retry %d', message_id, attempt)
                return
        if any(s[0] != 'ready' for s in statuses):
            logging.warning('Cosmo Discord message %s still has unfurl issues after retries: %s', message_id, statuses)
    except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
        logging.warning('Cosmo Discord media verification/retry skipped for message %s: %s', message_id, exc)


def _post_components_with_media_retry(channel_id, files=None, *, http_post=None, http_get=None, **payload):
    components = payload.get('components')
    upload_budget = _resolve_upload_budget(channel_id)
    prepared_components, file_entries = _attach_gallery_images(
        components,
        files,
        upload_budget,
        http_get=http_get,
    )
    attached_new_images = len(file_entries) > len(files or ())
    if attached_new_images:
        send_payload = dict(payload, components=prepared_components)
        post = http_post or requests.post
        response = post(
            f'{DISCORD_API_BASE}/channels/{channel_id}/messages',
            headers={'Authorization': f'Bot {os.environ["BOT_TOKEN"]}'},
            timeout=POST_HTTP_TIMEOUT_SECONDS,
            data={'payload_json': json.dumps(send_payload)},
            files={f'files[{i}]': entry for i, entry in enumerate(file_entries)},
        )
        response.raise_for_status()
        return response

    response = post_components(channel_id=channel_id, files=files, http_post=http_post, **payload)
    if not files and _has_retryable_external_media(components) and hasattr(response, 'json'):
        try:
            data = response.json()
        except (ValueError, TypeError):
            data = None
        message_id = data.get('id') if isinstance(data, dict) else None
        if message_id:
            _verify_and_retry_media(
                channel_id,
                message_id,
                payload.get('flags'),
                components,
                initial_data=data,
            )
    return response


def resolve_cosmo_emoji():
    return resolve_platform_emoji('cosmo')


def send_post(channel, post, post_message=post_components, download=_download_for_card, emoji=''):
    # The scheduler injects the legacy HTTP downloader and default poster; preserve custom injections.
    if download is download_video:
        download = _download_for_card
    if post_message is post_components:
        post_message = _post_components_with_media_retry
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
