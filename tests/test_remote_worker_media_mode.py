import unittest

from backend.remote_worker import _media_capabilities


class RemoteWorkerMediaModeTests(unittest.TestCase):
    def test_auto_advertises_webrtc(self):
        self.assertEqual(_media_capabilities("auto"), ["webrtc"])

    def test_jpeg_does_not_advertise_webrtc(self):
        self.assertEqual(_media_capabilities(" JPEG "), [])

    def test_unknown_mode_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "WORKER_MEDIA_MODE"):
            _media_capabilities("relay")


if __name__ == "__main__":
    unittest.main()