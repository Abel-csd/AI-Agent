import asyncio
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import app


class ControllerMediaNonblockingTests(unittest.TestCase):
    def test_webrtc_setup_does_not_block_controller_messages(self):
        async def blocked_request(*_args, **_kwargs):
            await asyncio.sleep(60)

        with patch("backend.api.websocket.worker_registry.request", side_effect=blocked_request):
            with TestClient(app) as client:
                with client.websocket_connect("/ws") as websocket:
                    websocket.send_json({
                        "action": "webrtc_start",
                        "worker_id": "machine-c",
                        "peer_id": "peer-c",
                        "offer": {"type": "offer", "sdp": "test"},
                    })
                    websocket.send_json({"action": "ping"})

                    self.assertEqual(websocket.receive_json(), {"type": "pong", "data": {}})


if __name__ == "__main__":
    unittest.main()
