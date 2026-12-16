import unittest

from sns_core.clients import weverse as shared
from weverse import api, video


class SharedWeverseTests(unittest.TestCase):
    def test_legacy_imports_use_shared_implementation(self):
        self.assertIs(api.WeverseAPI, shared.WeverseAPI)
        self.assertIs(video.download_video, shared.download_video)
        self.assertIs(video.VideoUnavailable, shared.VideoUnavailable)
        self.assertEqual(video.MAX_BYTES, shared.MAX_BYTES)
