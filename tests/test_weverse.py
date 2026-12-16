import importlib.util
import unittest
from datetime import datetime, timezone


def load_bot():
    spec = importlib.util.find_spec('weverse.bot') if importlib.util.find_spec('weverse') else None
    if spec is None:
        raise AssertionError('Weverse polling implementation is missing')
    from weverse.bot import poll_subscription
    return poll_subscription


def post(post_id, timestamp):
    return {'postId': post_id, 'publishedAt': timestamp, 'shareUrl': 'https://weverse.io/a/artist/' + post_id, 'plainBody': 'text'}


class PollTests(unittest.TestCase):
    def setUp(self):
        self.poll = load_bot()
        self.sent = []
        self.saved = []
        self.sub = {'community_id': '33', 'discord_channel_id': '123', 'subscribed_at': datetime.fromtimestamp(1, timezone.utc), 'cursor_ms': None, 'cursor_ids': []}

    def run_poll(self, posts, sub=None, send=None, fetch=None):
        self.poll(sub or self.sub, fetch or (lambda _: posts), send or (lambda c, p: self.sent.append((c, p['postId']))), lambda ms, ids: self.saved.append((ms, list(ids))))

    def test_first_poll_uses_subscription_time(self):
        self.run_poll([post('new', 1001), post('old', 1000)])
        self.assertEqual(self.sent, [('123', 'new')])
        self.assertEqual(self.saved, [(1001, ['new'])])

    def test_unresolved_server_timestamp_skips(self):
        self.sub['subscribed_at'] = None
        self.run_poll([post('x', 2000)])
        self.assertEqual((self.sent, self.saved), ([], []))

    def test_same_millisecond_ids(self):
        self.sub.update(cursor_ms=2000, cursor_ids=['a'])
        self.run_poll([post('c', 2000), post('a', 2000), post('b', 2000)])
        self.assertEqual(self.sent, [('123', 'b'), ('123', 'c')])
        self.assertEqual(self.saved[-1], (2000, ['a', 'b', 'c']))

    def test_send_failure_stops_without_advancing_past_failure(self):
        def send(channel, item):
            if item['postId'] == 'b':
                raise RuntimeError('discord failed')
            self.sent.append((channel, item['postId']))
        with self.assertRaises(RuntimeError):
            self.run_poll([post('c', 3000), post('b', 2000), post('a', 1500)], send=send)
        self.assertEqual(self.saved, [(1500, ['a'])])

    def test_channels_are_independent(self):
        self.run_poll([post('a', 1500)])
        other = dict(self.sub, discord_channel_id='456')
        self.run_poll([post('a', 1500)], sub=other)
        self.assertEqual(self.sent, [('123', 'a'), ('456', 'a')])

    def test_api_failure_never_updates(self):
        def fail(_):
            raise RuntimeError('API error')
        with self.assertRaises(RuntimeError):
            self.run_poll([], fetch=fail)
        self.assertEqual(self.saved, [])

    def test_full_page_with_no_safe_boundary_fails_closed(self):
        with self.assertRaises(RuntimeError):
            self.run_poll([post(str(i), 2000 + i) for i in range(20)])
        self.assertEqual((self.sent, self.saved), ([], []))

    def test_full_page_same_cursor_timestamp_fails_closed(self):
        self.sub.update(cursor_ms=2000, cursor_ids=['a'])
        with self.assertRaises(RuntimeError):
            self.run_poll([post(str(i), 2000) for i in range(20)])
        self.assertEqual((self.sent, self.saved), ([], []))

    def test_existing_cursor_processes_oldest_first(self):
        self.sub.update(cursor_ms=1500, cursor_ids=['a'])
        self.run_poll([post('c', 3000), post('a', 1500), post('b', 2000)])
        self.assertEqual(self.saved, [(2000, ['b']), (3000, ['c'])])


class RunnerTests(unittest.TestCase):
    def test_document_id_formats_and_identifier_validation(self):
        from weverse.bot import run

        class Document:
            def __init__(self, doc_id, channel, community, artist):
                self.id = doc_id
                self.reference = self
                self.values = {'discord_channel_id': channel, 'community_id': community,
                               'artist_name': artist,
                               'subscribed_at': datetime.fromtimestamp(1, timezone.utc)}
                self.updates = []
            def to_dict(self): return self.values
            def update(self, values): self.updates.append(values)

        class DB:
            def __init__(self, doc): self.doc = doc
            def collection(self, name): return self
            def stream(self): return [self.doc]

        cases = [
            ('QWER', '123', '33', 'QWER', True),
            ('Original _ Artist', '123', '33', 'Original / Artist', True),
            ('AB', '123', '33', 'A\x00\x1f\x7fB', True),
            ('artist', '123', '33', '', True),
            ('artist', '123', '33', '.', True),
            ('artist', '123', '33', '..', True),
            ('artist', '123', '33', '__reserved__', True),
            ('가' * 500, '123', '33', '가' * 501, True),
            ('a' * 1499, '123', '33', 'a' * 1499 + '가', True),
            ('QWER_33_123', '123', '33', 'QWER', False),
            ('123_33', '123', '33', 'QWER', False),
            ('other', '123', '33', 'QWER', False),
            ('QWER', 123, '33', 'QWER', False),
            ('QWER', '123', 33, 'QWER', False),
            ('QWER', 'x', '33', 'QWER', False),
            ('QWER', '123', 'x', 'QWER', False),
            ('artist', '123', '33', None, False),
            ('artist', '123', '33', 42, False),
        ]
        for doc_id, channel, community, artist, valid in cases:
            with self.subTest(doc_id=doc_id, channel=channel, community=community, artist=artist):
                doc, calls, sent = Document(doc_id, channel, community, artist), [], []
                def fetch(value):
                    calls.append(value)
                    return [post('a', 1500)]
                if valid:
                    run(DB(doc), fetch, lambda c, p: sent.append((c, p['postId'])))
                    self.assertEqual((calls, sent, doc.updates, doc.values['artist_name']),
                                     ([community], [(channel, 'a')], [{'cursor_ms': 1500, 'cursor_ids': ['a']}], artist))
                else:
                    with self.assertLogs('weverse.bot', 'ERROR'):
                        with self.assertRaises(RuntimeError):
                            run(DB(doc), fetch, lambda c, p: sent.append((c, p['postId'])))
                    self.assertEqual((calls, sent, doc.updates), ([], [], []))

    def test_reuses_validated_fetch_for_same_community(self):
        from weverse.bot import run
        class Doc:
            def __init__(self, channel):
                self.id = 'Artist' + channel
                self.channel = channel
                self.reference = self
            def to_dict(self):
                return {'artist_name': self.id, 'discord_channel_id': self.channel, 'community_id': '33', 'subscribed_at': datetime.fromtimestamp(1, timezone.utc)}
            def update(self, values): pass
        class DB:
            def collection(self, name): return self
            def stream(self): return [Doc('123'), Doc('456')]
        calls, sent = [], []
        def fetch(community):
            calls.append(community)
            return [post('a', 1500)]
        run(DB(), fetch, lambda channel, item: sent.append(channel))
        self.assertEqual((calls, sent), (['33'], ['123', '456']))

    def test_failed_fetch_is_retried_for_next_channel(self):
        from weverse.bot import run
        class Doc:
            def __init__(self, channel):
                self.id, self.channel, self.reference = 'Artist' + channel, channel, self
            def to_dict(self):
                return {'artist_name': self.id, 'discord_channel_id': self.channel, 'community_id': '33', 'subscribed_at': datetime.fromtimestamp(1, timezone.utc)}
            def update(self, values): pass
        class DB:
            def collection(self, name): return self
            def stream(self): return [Doc('123'), Doc('456')]
        calls, sent = [], []
        def fetch(community):
            calls.append(community)
            if len(calls) == 1: raise RuntimeError('temporary')
            return [post('a', 1500)]
        with self.assertRaises(RuntimeError):
            run(DB(), fetch, lambda channel, item: sent.append(channel))
        self.assertEqual((calls, sent), (['33', '33'], ['456']))

    def test_signing_configuration_failure_is_visible_in_logs(self):
        if not importlib.util.find_spec('weverse.bot'):
            raise AssertionError('Weverse runner implementation is missing')
        from weverse.bot import run
        class Doc:
            id = 'Artist'
            def to_dict(self):
                return {'artist_name': 'Artist', 'community_id': '33', 'discord_channel_id': '123', 'subscribed_at': datetime.fromtimestamp(1, timezone.utc)}
        class DB:
            def collection(self, name): return self
            def stream(self): return [Doc()]
        def fail(_): raise RuntimeError('Cannot locate active Weverse web signing configuration')
        with self.assertLogs('weverse.bot', 'ERROR') as logs:
            with self.assertRaises(RuntimeError): run(DB(), fail, lambda *args: None)
        self.assertIn('signing configuration', logs.output[0])

    def test_reads_subscription_and_updates_exact_document(self):
        if not importlib.util.find_spec('weverse'):
            raise AssertionError('Weverse runner implementation is missing')
        from weverse.bot import run
        class Document:
            id = 'Artist'
            def to_dict(self):
                return {'artist_name': 'Artist', 'community_id': '33', 'discord_channel_id': '123', 'subscribed_at': datetime.fromtimestamp(1, timezone.utc), 'cursor_ms': None, 'cursor_ids': []}
            @property
            def reference(self):
                return self
            def update(self, values):
                updates.append(values)
        class DB:
            def collection(self, name):
                self.name = name
                return self
            def stream(self):
                return [Document()]
        updates, sent = [], []
        db = DB()
        run(db, lambda community: [post('a', 1500)], lambda channel, item: sent.append((channel, item['postId'])))
        self.assertEqual((db.name, sent, updates), ('Weverse', [('123', 'a')], [{'cursor_ms': 1500, 'cursor_ids': ['a']}]))


if __name__ == '__main__':
    unittest.main()
