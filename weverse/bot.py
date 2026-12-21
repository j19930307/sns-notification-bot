import logging
from copy import deepcopy
from datetime import datetime, timezone

from sns_core.clients.weverse import artist_document_id

LOG = logging.getLogger(__name__)
PAGE_SIZE = 20


def poll_subscription(subscription, fetch, send, save):
    subscribed = subscription.get('subscribed_at')
    if subscribed is None:
        LOG.warning('Skipping subscription with unresolved subscribed_at')
        return
    if not isinstance(subscribed, datetime) or subscribed.tzinfo is None:
        raise ValueError('Invalid subscribed_at')
    channel, community = subscription.get('discord_channel_id'), subscription.get('community_id')
    if not isinstance(channel, str) or not channel.isdecimal() or not isinstance(community, str) or not community.isdecimal():
        raise ValueError('Invalid subscription identifiers')
    cursor = subscription.get('cursor_ms')
    ids = subscription.get('cursor_ids') or []
    if cursor is not None and (type(cursor) is not int or cursor < 0):
        raise ValueError('Invalid cursor')
    if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids):
        raise ValueError('Invalid cursor IDs')
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    delta = subscribed.astimezone(timezone.utc) - epoch
    subscription_us = (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds
    result = fetch(community)
    posts, seen, cursors = [], {}, set()
    for page_number in range(10):
        legacy = isinstance(result, list)
        page_posts = result if legacy else result.get('data') if isinstance(result, dict) else None
        if not isinstance(page_posts, list) or len(page_posts) > PAGE_SIZE:
            raise ValueError('Invalid Weverse page')
        for post in page_posts:
            if not isinstance(post, dict) or not isinstance(post.get('postId'), str) or not post['postId'] or type(post.get('publishedAt')) is not int:
                raise ValueError('Invalid Weverse post')
            if 'membershipOnly' in post and type(post['membershipOnly']) is not bool:
                raise ValueError('Invalid Weverse membership flag')
            previous = seen.get(post['postId'])
            if previous is not None and (previous['publishedAt'] != post['publishedAt']
                                         or previous.get('membershipOnly', False) != post.get('membershipOnly', False)):
                raise ValueError('Conflicting Weverse post ID')
            if previous is None:
                seen[post['postId']] = post
                posts.append(post)
        if legacy:
            if len(page_posts) == PAGE_SIZE:
                oldest = min(p['publishedAt'] for p in posts)
                safe = oldest * 1000 <= subscription_us if cursor is None else oldest < cursor
                if not safe:
                    raise RuntimeError('Weverse first page overflow; cursor not advanced')
            break
        paging = result.get('paging')
        if not isinstance(paging, dict) or 'nextParams' not in paging:
            raise ValueError('Invalid Weverse paging')
        next_params = paging['nextParams']
        if next_params is not None and (not isinstance(next_params, dict) or set(next_params) != {'after'} or not isinstance(next_params['after'], str) or not next_params['after']):
            raise ValueError('Invalid Weverse page cursor')
        if next_params is not None and next_params['after'] in cursors:
            raise RuntimeError('Weverse pagination boundary not reached; cursor not advanced')
        boundary = any(p['publishedAt'] * 1000 < subscription_us if cursor is None else p['publishedAt'] < cursor for p in page_posts)
        if boundary or next_params is None:
            break
        if page_number == 9:
            raise RuntimeError('Weverse pagination boundary not reached; cursor not advanced')
        after = next_params['after']
        cursors.add(after)
        result = fetch(community, after)
    for post in sorted(posts, key=lambda p: (p['publishedAt'], p['postId'])):
        timestamp, post_id = post['publishedAt'], post['postId']
        if timestamp * 1000 <= subscription_us:
            continue
        if cursor is not None and (timestamp < cursor or (timestamp == cursor and post_id in ids)):
            continue
        if not post.get('membershipOnly', False):
            send(channel, post)
        ids = sorted(set(ids + [post_id])) if timestamp == cursor else [post_id]
        cursor = timestamp
        save(cursor, ids)


def run(db, fetch, send):
    failed = False
    cache = {}
    for doc in db.collection('Weverse').stream():
        try:
            sub = doc.to_dict()
            channel = sub.get('discord_channel_id') if isinstance(sub, dict) else None
            community = sub.get('community_id') if isinstance(sub, dict) else None
            artist = sub.get('artist_name') if isinstance(sub, dict) else None
            if (not isinstance(channel, str) or not channel.isdecimal()
                    or not isinstance(community, str) or not community.isdecimal()
                    or not isinstance(artist, str) or not isinstance(doc.id, str)
                    or doc.id != artist_document_id(artist)):
                raise ValueError('Invalid subscription document ID')
            fetched = {}
            def fetch_once(community, after=None):
                key = (community, after)
                if key in cache:
                    return deepcopy(cache[key])
                result = fetch(community) if after is None else fetch(community, after)
                fetched[key] = deepcopy(result)
                return result
            poll_subscription(sub, fetch_once, send, lambda ms, ids: doc.reference.update({'cursor_ms': ms, 'cursor_ids': ids}))
            cache.update(fetched)
        except Exception as error:
            failed = True
            safe_errors = {'Cannot locate active Weverse web signing configuration', 'Weverse first page overflow; cursor not advanced', 'Weverse pagination boundary not reached; cursor not advanced', 'Weverse API request or response failed'}
            reason = str(error) if type(error) is RuntimeError and str(error) in safe_errors else 'subscription processing failed'
            LOG.error('Weverse %s; cursor retained at last successful post', reason)
    if failed:
        raise RuntimeError('One or more Weverse subscriptions failed')
