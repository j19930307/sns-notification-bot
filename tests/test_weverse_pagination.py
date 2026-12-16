import unittest
from datetime import datetime, timezone
from weverse.bot import poll_subscription


def post(i, ms):
    return {'postId': str(i), 'publishedAt': ms}


def page(posts, after=None):
    return {'data': posts, 'paging': {'nextParams': {'after': after} if after else None}}


class PaginationTests(unittest.TestCase):
    def setUp(self):
        self.sub = {'community_id': '33', 'discord_channel_id': '123', 'subscribed_at': datetime.fromtimestamp(1, timezone.utc), 'cursor_ms': 1500, 'cursor_ids': ['old']}
        self.sent, self.saved = [], []

    def poll(self, fetch):
        poll_subscription(self.sub, fetch, lambda c, p: self.sent.append(p['postId']), lambda t, ids: self.saved.append((t, ids)))

    def test_more_than_twenty_sorted_and_deduplicated(self):
        pages = {None: page([post(i, 3000+i) for i in range(20)], 'a'), 'a': page([post(19, 3019), post('last', 2000), post('old', 1499)])}
        self.poll(lambda community, after=None: pages[after])
        self.assertEqual(self.sent, ['last'] + [str(i) for i in range(20)])

    def test_same_timestamp_across_pages(self):
        pages = {None: page([post(i, 1500) for i in range(20)], 'a'), 'a': page([post('last', 1500), post('older', 1499)])}
        self.poll(lambda community, after=None: pages[after])
        self.assertEqual(len(self.sent), 21)

    def test_initial_submillisecond_boundary_requires_strictly_older(self):
        self.sub.update(cursor_ms=None, subscribed_at=datetime.fromtimestamp(1.0005, timezone.utc))
        pages = {None: page([post(i, 1001) for i in range(20)], 'a'), 'a': page([post('old', 1000)])}
        self.poll(lambda community, after=None: pages[after])
        self.assertEqual(len(self.sent), 20)

    def test_repeated_cursor_fails_without_effects(self):
        with self.assertRaises(RuntimeError):
            self.poll(lambda community, after=None: page([post('x', 2000)], 'a'))
        self.assertEqual((self.sent, self.saved), ([], []))

    def test_limit_fails_without_effects(self):
        def fetch(community, after=None):
            return page([post('x', 2000)], str(int(after or 0)+1))
        with self.assertRaises(RuntimeError): self.poll(fetch)
        self.assertEqual((self.sent, self.saved), ([], []))

    def test_partial_error_has_no_effects(self):
        def fetch(community, after=None):
            if after: raise RuntimeError('partial failure')
            return page([post('x', 2000)], 'a')
        with self.assertRaises(RuntimeError): self.poll(fetch)
        self.assertEqual((self.sent, self.saved), ([], []))

    def test_exhausted_feed_delivers_new_posts_without_older_boundary(self):
        self.poll(lambda community, after=None: page([post('x', 2000)]))
        self.assertEqual(self.sent, ['x'])
        self.assertEqual(self.saved, [(2000, ['x'])])

    def test_empty_exhausted_feed_is_noop(self):
        self.poll(lambda community, after=None: page([]))
        self.assertEqual((self.sent, self.saved), ([], []))
