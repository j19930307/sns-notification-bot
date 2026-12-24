"""Discord Components v2 card delivery for Cosmo Room posts."""

import logging
import os
import re
import time

import requests

from shared.discord_card import (
    DISCORD_API_BASE,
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

MEDIA_LOADING = 1
MEDIA_LOADED_SUCCESS = 2
MEDIA_LOADED_NOT_FOUND = 3
MEDIA_POLL_DELAY_SECONDS = 2.5
MEDIA_MAX_POLLS = 3
MEDIA_RETRY_DELAYS_SECONDS = (5.0, 10.0)
MEDIA_HTTP_TIMEOUT_SECONDS = 15
_SNOWFLAKE_RE = re.compile(r'[0-9]{1,20}')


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
            patch_resp = patch(
                url,
                headers=headers,
                json={'flags': flags, 'components': components},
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


def _post_components_with_media_retry(channel_id, files=None, **payload):
    response = post_components(channel_id=channel_id, files=files, **payload)
    components = payload.get('components')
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
