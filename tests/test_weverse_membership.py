import unittest
from datetime import datetime, timezone

from weverse.bot import poll_subscription


def post(post_id, timestamp, **fields):
    return {'postId': post_id, 'publishedAt': timestamp, **fields}


def page(posts, after=None):
    return {'data': posts, 'paging': {'nextParams': {'after': after} if after else None}}


class MembershipTests(unittest.TestCase):
    def setUp(self):
        self.sub = {'community_id': '33', 'discord_channel_id': '123',
                    'subscribed_at': datetime.fromtimestamp(1, timezone.utc),
                    'cursor_ms': 1500, 'cursor_ids': ['old']}
        self.events = []

    def send(self, channel, item):
        self.events.append(('send', item['postId']))

    def save(self, timestamp, ids):
        self.events.append(('save', timestamp, list(ids)))
        self.sub.update(cursor_ms=timestamp, cursor_ids=list(ids))

    def poll(self, pages, send=None, save=None):
        poll_subscription(self.sub, lambda community, after=None: pages[after],
                          send or self.send, save or self.save)

    def test_mixed_pages_skip_membership_preserving_cursor_and_repeat_poll(self):
        pages = {None: page([post('c', 2000, membershipOnly=True),
                             post('b', 2000, membershipOnly=False)], 'next'),
                 'next': page([post('a', 2000, membershipOnly=True),
                               post('old', 1499, membershipOnly=True)])}
        self.poll(pages)
        self.assertEqual(self.events, [('save', 2000, ['a']), ('send', 'b'),
                                      ('save', 2000, ['a', 'b']),
                                      ('save', 2000, ['a', 'b', 'c'])])
        self.poll(pages)
        self.assertEqual(len(self.events), 4)

    def test_all_membership_posts_advance_without_sending(self):
        self.poll({None: page([post('b', 2500, membershipOnly=True),
                               post('a', 2000, membershipOnly=True)])})
        self.assertEqual(self.events, [('save', 2000, ['a']), ('save', 2500, ['b'])])

    def test_false_and_missing_flags_send_even_when_locked_or_empty(self):
        self.poll({None: page([post('a', 2000, membershipOnly=False, locked=True, plainBody='', attachments=None),
                               post('b', 2500, locked=True, plainBody='', attachments=None)])})
        self.assertEqual(self.events, [('send', 'a'), ('save', 2000, ['a']),
                                      ('send', 'b'), ('save', 2500, ['b'])])

    def test_malformed_flags_fail_before_any_effect_even_on_later_page(self):
        for invalid in (None, 0, 1, 'false', [], {}):
            with self.subTest(invalid=invalid):
                pages = {None: page([post('a', 2000, membershipOnly=False)], 'next'),
                         'next': page([post('b', 2500, membershipOnly=invalid)])}
                with self.assertRaises(ValueError):
                    self.poll(pages)
                self.assertEqual(self.events, [])

    def test_conflicting_duplicate_membership_values_fail_before_effects(self):
        for first, second in ((True, False), (False, True), (None, True), (True, None)):
            with self.subTest(first=first, second=second):
                a = post('duplicate', 2000, **({} if first is None else {'membershipOnly': first}))
                b = post('duplicate', 2000, **({} if second is None else {'membershipOnly': second}))
                pages = {None: page([a], 'next'), 'next': page([b])}
                with self.assertRaises(ValueError):
                    self.poll(pages)
                self.assertEqual(self.events, [])

    def test_send_failure_stops_before_later_membership_skip(self):
        def fail(channel, item):
            self.events.append(('attempt', item['postId']))
            raise RuntimeError('send failed')
        with self.assertRaises(RuntimeError):
            self.poll({None: page([post('a', 2000, membershipOnly=False),
                                   post('b', 2500, membershipOnly=True)])}, send=fail)
        self.assertEqual(self.events, [('attempt', 'a')])

    def test_skip_save_failure_stops_before_later_post(self):
        def fail_save(timestamp, ids):
            self.events.append(('save attempt', timestamp, list(ids)))
            raise RuntimeError('save failed')
        with self.assertRaises(RuntimeError):
            self.poll({None: page([post('a', 2000, membershipOnly=True),
                                   post('b', 2500, membershipOnly=False)])}, save=fail_save)
        self.assertEqual(self.events, [('save attempt', 2000, ['a'])])
