import unittest
from unittest.mock import patch

from PIL import Image

from backend.agent.webrtc import DesktopVideoTrack, _create_lost_screen_image


class DesktopVideoTrackTests(unittest.IsolatedAsyncioTestCase):
    def test_lost_screen_image_contains_message(self):
        image = _create_lost_screen_image(320, 180)

        self.assertEqual(image.getpixel((0, 0)), (17, 19, 24))
        self.assertTrue(all(maximum > 200 for _, maximum in image.getextrema()))

    async def test_capture_failure_shows_lost_screen_and_recovers(self):
        first_image = Image.new("RGB", (16, 9), "red")
        recovered_image = Image.new("RGB", (16, 9), "green")
        track = DesktopVideoTrack(16, 9, fps=30)

        with patch(
            "backend.agent.webrtc.capture_display_image_sync",
            side_effect=[first_image, None, recovered_image],
        ):
            first_frame = await track.recv()
            held_frame = await track.recv()
            recovered_frame = await track.recv()

        self.assertEqual(first_frame.to_image().getpixel((0, 0)), (255, 0, 0))
        self.assertEqual(held_frame.to_image().getpixel((0, 0)), (17, 19, 24))
        self.assertEqual(recovered_frame.to_image().getpixel((0, 0)), (0, 128, 0))
        track.stop()


if __name__ == "__main__":
    unittest.main()