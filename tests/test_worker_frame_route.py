import base64
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from backend.app import app


class WorkerFrameRouteTests(unittest.TestCase):
    def test_returns_cached_jpeg_frame(self):
        with patch(
            "backend.api.routes.worker_registry.get_frame",
            new=AsyncMock(return_value=b"cached-jpeg"),
        ), patch(
            "backend.api.routes.worker_registry.request",
            new=AsyncMock(),
        ) as request:
            with TestClient(app) as client:
                response = client.get("/api/workers/machine-a/frame")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"cached-jpeg")
        self.assertEqual(response.headers["content-type"], "image/jpeg")
        request.assert_not_awaited()

    def test_captures_png_when_no_cached_frame_exists(self):
        png = b"\x89PNG\r\n\x1a\npreview"
        with patch(
            "backend.api.routes.worker_registry.get_frame",
            new=AsyncMock(return_value=None),
        ), patch(
            "backend.api.routes.worker_registry.request",
            new=AsyncMock(return_value={"screenshot": base64.b64encode(png).decode("ascii")}),
        ) as request:
            with TestClient(app) as client:
                response = client.get("/api/workers/machine-a/frame")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, png)
        self.assertEqual(response.headers["content-type"], "image/png")
        request.assert_awaited_once_with("machine-a", "capture", timeout=5.0)


if __name__ == "__main__":
    unittest.main()