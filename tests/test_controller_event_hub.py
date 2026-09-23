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


if __name__ == "__main__":
    unittest.main()