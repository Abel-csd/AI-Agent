import asyncio
import base64
import unittest
from unittest.mock import AsyncMock, patch

from backend.remote_worker import DesktopWorker


class RemoteWorkerCommandDispatchTests(unittest.TestCase):
    def test_capture_preview_returns_jpeg(self):
        async def scenario():
            worker = object.__new__(DesktopWorker)
            worker._respond = AsyncMock()
            jpeg = b"\xff\xd8\xffpreview"

            with patch("backend.remote_worker.capture_jpeg_sync", return_value=jpeg) as capture:
                await worker._handle_command(object(), {
                    "request_id": "preview",
                    "command": "capture_preview",
                })

            capture.assert_called_once_with(60)
            worker._respond.assert_awaited_once_with(
                unittest.mock.ANY,
                "preview",
                True,
                {"jpeg_base64": base64.b64encode(jpeg).decode("ascii")},
                "",
            )

        asyncio.run(scenario())

    def test_dispatch_does_not_wait_for_previous_command(self):
        async def scenario():
            worker = object.__new__(DesktopWorker)
            worker._command_tasks = set()
            release = asyncio.Event()

            async def handle(_websocket, message):
                if message["request_id"] == "first":
                    await release.wait()

            worker._handle_command = AsyncMock(side_effect=handle)

            first = worker._dispatch_command(object(), {"request_id": "first"})
            second = worker._dispatch_command(object(), {"request_id": "second"})
            await asyncio.sleep(0)

            self.assertFalse(first.done())
            self.assertTrue(second.done())
            release.set()
            await asyncio.gather(first, second)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()