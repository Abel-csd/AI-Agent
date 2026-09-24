import base64
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from backend.app import app


class WorkerFrameRouteTests(unittest.TestCase):
    def test_returns_not_found_when_fresh_capture_fails(self):
        with patch(
            "backend.api.routes.worker_registry.request",
            new=AsyncMock(side_effect=TimeoutError),
        ) as request:
            with TestClient(app) as client:
                response = client.get("/api/workers/machine-a/frame")

        self.assertEqual(response.status_code, 404)
        request.assert_awaited_once_with("machine-a", "capture_preview", timeout=5.0)

    def test_captures_fresh_jpeg(self):
        jpeg = b"\xff\xd8\xffpreview"
        with patch(
            "backend.api.routes.worker_registry.request",
            new=AsyncMock(return_value={"jpeg_base64": base64.b64encode(jpeg).decode("ascii")}),
        ) as request:
            with TestClient(app) as client:
                response = client.get("/api/workers/machine-a/frame")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, jpeg)
        self.assertEqual(response.headers["content-type"], "image/jpeg")
        request.assert_awaited_once_with("machine-a", "capture_preview", timeout=5.0)


if __name__ == "__main__":
    unittest.main()