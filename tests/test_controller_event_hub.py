import asyncio
import unittest

from backend.api.event_hub import ControllerEventHub


class FakeWebSocket:
    def __init__(self, should_fail=False):
        self.messages = []
        self.should_fail = should_fail

    async def send_json(self, payload):
        if self.should_fail:
            raise ConnectionError("closed")
        self.messages.append(payload)


class ConcurrentWriteDetectingWebSocket(FakeWebSocket):
    def __init__(self):
        super().__init__()
        self.sending = False

    async def send_json(self, payload):
        if self.sending:
            raise RuntimeError("concurrent websocket write")
        self.sending = True
        try:
            await asyncio.sleep(0)
            self.messages.append(payload)
        finally:
            self.sending = False


class ControllerEventHubTests(unittest.TestCase):
    def test_broadcast_reaches_all_connected_browsers(self):
        async def scenario():
            hub = ControllerEventHub()
            first = FakeWebSocket()
            second = FakeWebSocket()
            closed = FakeWebSocket(should_fail=True)
            await hub.connect(first)
            await hub.connect(second)
            await hub.connect(closed)

            payload = {
                "type": "ai_message",
                "data": {"worker_id": "machine-a", "messages": ["Working"]},
            }
            await hub.broadcast(payload)
            await hub.broadcast({"type": "complete", "data": {"worker_id": "machine-a"}})

            self.assertEqual(first.messages[0], payload)
            self.assertEqual(second.messages[0], payload)
            self.assertEqual(len(first.messages), 2)
            self.assertEqual(len(second.messages), 2)

        asyncio.run(scenario())

    def test_concurrent_broadcasts_serialize_writes_per_connection(self):
        async def scenario():
            hub = ControllerEventHub()
            websocket = ConcurrentWriteDetectingWebSocket()
            await hub.connect(websocket)

            await asyncio.gather(
                hub.broadcast({"type": "status", "data": {"status": "cancelling"}}),
                hub.broadcast({"type": "complete", "data": {"success": False}}),
            )

            self.assertEqual(len(websocket.messages), 2)

        asyncio.run(scenario())

    def test_direct_send_and_broadcast_share_connection_lock(self):
        async def scenario():
            hub = ControllerEventHub()
            websocket = ConcurrentWriteDetectingWebSocket()
            await hub.connect(websocket)

            await asyncio.gather(
                hub.send(websocket, {"type": "status", "data": {"status": "cancelling"}}),
                hub.broadcast({"type": "complete", "data": {"success": False}}),
            )

            self.assertEqual(len(websocket.messages), 2)

        asyncio.run(scenario())

    def test_direct_send_to_closed_connection_is_safely_removed(self):
        async def scenario():
            hub = ControllerEventHub()
            websocket = FakeWebSocket(should_fail=True)
            await hub.connect(websocket)

            sent = await hub.send(websocket, {"type": "final_result", "data": {}})
            websocket.should_fail = False
            await hub.broadcast({"type": "status", "data": {}})

            self.assertFalse(sent)
            self.assertEqual(websocket.messages, [])

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()