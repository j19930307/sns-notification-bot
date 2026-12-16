import importlib.util
import unittest
from unittest.mock import patch


class Response:
    def __init__(self, text='', payload=None):
        self.text = text
        self.payload = payload
    def raise_for_status(self):
        pass
    def json(self):
        return self.payload


class ApiTests(unittest.TestCase):
    def setUp(self):
        if not importlib.util.find_spec('weverse'):
            raise AssertionError('Weverse API implementation is missing')
        from weverse.api import WeverseAPI
        self.api = WeverseAPI()

    @patch('requests.get')
    def test_discovers_bundle_and_reads_posts(self, get):
        get.side_effect = [Response('<script src="https://cdn-v2pstatic.weverse.io/weverse3/v/assets/a.js"></script>'), Response('bt=o(()=>Qe(()=>"test-secret"'), Response(payload={'content': {'artistPosts': {'data': [{'postId': 'a'}]}}})]
        self.assertEqual(self.api.fetch('33'), [{'postId': 'a'}])
        self.assertIn('/community-33/ARTIST/tabContent?', get.call_args.args[0])

    @patch('requests.get')
    def test_fetch_page_uses_paging_endpoint_and_cursor(self, get):
        self.api._key = b'test-key'
        get.return_value = Response(payload={'data': [{'postId': 'b'}], 'paging': {'nextParams': {'after': 'next'}}})
        result = self.api.fetch_page('33', '123,456')
        self.assertEqual(result['data'][0]['postId'], 'b')
        self.assertIn('/post/v1.0/community-33/artistTabPosts?', get.call_args.args[0])
        self.assertIn('after=123%2C456', get.call_args.args[0])

    @patch('requests.get')
    def test_bundle_change_fails_explicitly(self, get):
        get.return_value = Response('<html></html>')
        with self.assertRaisesRegex(RuntimeError, 'signing'):
            self.api.fetch('33')


if __name__ == '__main__':
    unittest.main()
