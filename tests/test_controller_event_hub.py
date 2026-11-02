import asyncio
import json
import logging
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend.api.event_hub import ControllerEventHub


class FakeWebSocket:
    def __init__(self, *, blocked=False, should_fail=False, close_blocked=False):
        self.messages = []
        self.texts = []
        self.should_fail = should_fail
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        if not blocked:
            self.release.set()
        self.close_started = asyncio.Event()
        self.close_release = asyncio.Event()
        if not close_blocked:
            self.close_release.set()
        self.closes = []
        self.sending = False
        self.client = SimpleNamespace(host="127.0.0.1")
        self.url = SimpleNamespace(path="/ws/controller", query="token=SECRET")

    async def send_text(self, text):
        if self.sending:
            raise AssertionError("concurrent websocket write")
        self.sending = True
        self.started.set()
        try:
            await self.release.wait()
            await asyncio.sleep(0)
            if self.should_fail:
                try:
                    raise ValueError("SECRET payload")
                except ValueError as error:
                    raise ConnectionError("SECRET credentials") from error
            self.texts.append(text)
            self.messages.append(json.loads(text))
        finally:
            self.sending = False

    async def close(self, *, code, reason):
        self.closes.append((code, reason))
        self.close_started.set()
        await self.close_release.wait()


class ControllerEventHubTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hubs = []

    def hub(self, **limits):
        hub = ControllerEventHub(**limits)
        self.hubs.append(hub)
        return hub

    async def asyncTearDown(self):
        for hub in self.hubs:
            for websocket in set(hub._clients) | set(hub._closing):
                await hub.disconnect(websocket)
            self.assertFalse(hub._clients)
            self.assertFalse(hub._closing)
        self.assertFalse([
            task for task in asyncio.all_tasks()
            if task.get_name() in {"event-hub-writer", "event-hub-closer"}
            and not task.done()
        ])

    async def test_broadcast_reaches_all_connected_browsers(self):
        hub = self.hub()
        first, second = FakeWebSocket(), FakeWebSocket()
        for socket in (first, second):
            await hub.connect(socket)
        payload = {"type": "ai_message", "data": {"messages": ["Working"]}}
        await hub.broadcast(payload)
        for socket in (first, second):
            self.assertTrue(await hub.send(socket, {"type": "complete"}))
            self.assertEqual(socket.messages, [payload, {"type": "complete"}])

    async def test_broadcast_returns_before_socket_send_and_snapshots_once(self):
        hub = self.hub()
        first, second = FakeWebSocket(blocked=True), FakeWebSocket(blocked=True)
        for socket in (first, second):
            await hub.connect(socket)
        payload = {"type": "status", "data": {"items": ["original"]}}
        with patch("backend.api.event_hub.json.dumps", wraps=json.dumps) as dumps:
            await hub.broadcast(payload)
            self.assertEqual(dumps.call_count, 1)
        self.assertFalse(first.started.is_set())
        self.assertFalse(second.started.is_set())
        payload["data"]["items"].append("changed")
        for socket in (first, second):
            socket.release.set()
            await hub.send(socket, {"type": "barrier"})
            self.assertEqual(socket.messages[0]["data"]["items"], ["original"])
        self.assertEqual(first.texts[0], second.texts[0])

    async def test_slow_client_isolation_and_count_includes_in_flight(self):
        hub = self.hub(max_messages=2)
        slow, fast = FakeWebSocket(blocked=True), FakeWebSocket()
        await hub.connect(slow)
        await hub.connect(fast)
        await hub.broadcast({"type": "first"})
        await slow.started.wait()
        await hub.send(fast, {"type": "barrier"})
        state = hub._clients[slow]
        self.assertEqual(state.count, 1)
        self.assertEqual(len(state.queue), 0)
        await hub.broadcast({"type": "second"})
        await hub.send(fast, {"type": "barrier"})
        self.assertEqual(state.count, 2)
        await hub.broadcast({"type": "third"})
        self.assertFalse(slow.close_started.is_set())
        await hub.send(fast, {"type": "barrier"})
        await hub.disconnect(slow)
        self.assertEqual(slow.closes[0][0], 1013)
        self.assertEqual((state.count, state.size), (0, 0))
        self.assertEqual([m["type"] for m in fast.messages if m["type"] != "barrier"],
                         ["first", "second", "third"])
        self.assertFalse(fast.closes)

    async def test_byte_bound_includes_in_flight_and_counts_utf8(self):
        payload = {"type": "status", "data": "\u00e9\U0001f600"}
        text, size, _ = ControllerEventHub._serialize(payload)
        self.assertGreater(size, len(text))
        hub = self.hub(max_bytes=2 * size)
        socket = FakeWebSocket(blocked=True)
        await hub.connect(socket)
        await hub.broadcast(payload)
        await socket.started.wait()
        state = hub._clients[socket]
        await hub.broadcast(payload)
        self.assertEqual((state.count, state.size), (2, 2 * size))
        await hub.broadcast(payload)
        await hub.disconnect(socket)
        self.assertEqual(socket.closes[0][0], 1013)
        self.assertEqual((state.count, state.size), (0, 0))

    async def test_oversized_message_closes_without_starting_writer(self):
        hub = self.hub(max_bytes=1)
        socket = FakeWebSocket()
        await hub.connect(socket)
        state = hub._clients[socket]
        self.assertFalse(await hub.send(socket, {"type": "large"}))
        await hub.disconnect(socket)
        self.assertFalse(socket.started.is_set())
        self.assertEqual(socket.closes[0][0], 1013)
        self.assertEqual((state.count, state.size), (0, 0))

    async def test_default_count_limit_and_prestart_queue_cleanup(self):
        hub = self.hub()
        socket = FakeWebSocket(blocked=True)
        await hub.connect(socket)
        state = hub._clients[socket]
        self.assertEqual(hub._max_bytes, 16 * 1024 * 1024)
        self.assertEqual(hub._send_timeout, 5)
        for _ in range(128):
            await hub.broadcast({"type": "status"})
        self.assertEqual(state.count, 128)
        await hub.broadcast({"type": "overflow"})
        await hub.disconnect(socket)
        self.assertEqual(socket.closes[0][0], 1013)
        self.assertEqual((state.count, state.size), (0, 0))
        self.assertFalse(state.queue)

    async def test_fifo_direct_and_concurrent_broadcasts_single_writer(self):
        hub = self.hub()
        socket = FakeWebSocket(blocked=True)
        await hub.connect(socket)
        direct = asyncio.create_task(hub.send(socket, {"type": "direct"}))
        await socket.started.wait()
        await asyncio.gather(
            hub.broadcast({"type": "second"}), hub.broadcast({"type": "third"})
        )
        socket.release.set()
        self.assertTrue(await direct)
        self.assertTrue(await hub.send(socket, {"type": "last"}))
        self.assertEqual([m["type"] for m in socket.messages],
                         ["direct", "second", "third", "last"])

    async def test_direct_send_awaits_actual_delivery(self):
        hub = self.hub()
        socket = FakeWebSocket(blocked=True)
        await hub.connect(socket)
        direct = asyncio.create_task(hub.send(socket, {"type": "direct"}))
        await socket.started.wait()
        self.assertFalse(direct.done())
        socket.release.set()
        self.assertTrue(await direct)
        self.assertEqual(socket.messages, [{"type": "direct"}])
        self.assertFalse(await hub.send(FakeWebSocket(), {"type": "missing"}))

    async def test_timeout_closes_only_slow_client_and_resolves_waiters(self):
        hub = self.hub(send_timeout=0.02)
        socket, fast = FakeWebSocket(blocked=True), FakeWebSocket()
        await hub.connect(socket)
        await hub.connect(fast)
        first = asyncio.create_task(hub.send(socket, {"type": "first"}))
        await socket.started.wait()
        second = asyncio.create_task(hub.send(socket, {"type": "second"}))
        self.assertTrue(await hub.send(fast, {"type": "healthy"}))
        self.assertEqual(await asyncio.gather(first, second), [False, False])
        await hub.disconnect(socket)
        self.assertEqual(socket.closes, [(1013, "Outbound send timeout")])
        self.assertFalse(fast.closes)

    async def test_send_failure_drains_waiters_and_logs_safe_cause_chain(self):
        hub = self.hub()
        socket = FakeWebSocket(blocked=True, should_fail=True)
        await hub.connect(socket)
        with self.assertLogs("backend.api.event_hub", level="DEBUG") as captured:
            first = asyncio.create_task(hub.send(socket, {"type": "first", "data": "SECRET"}))
            await socket.started.wait()
            second = asyncio.create_task(hub.send(socket, {"type": "second"}))
            await asyncio.sleep(0)
            socket.release.set()
            self.assertEqual(await asyncio.gather(first, second), [False, False])
            await hub.disconnect(socket)
        warning = next(r for r in captured.records if r.event == "WebSocket send failed")
        self.assertEqual(warning.error_chain, ("ConnectionError", "ValueError"))
        self.assertNotIn("SECRET", str([r.__dict__ for r in captured.records]))
        self.assertEqual(socket.closes[0][0], 1011)
        socket.should_fail = False
        await hub.broadcast({"type": "ignored"})
        self.assertFalse(await hub.send(socket, {"type": "ignored"}))
        self.assertFalse(socket.messages)

    async def test_cancelling_direct_waiter_preserves_accepted_message(self):
        hub = self.hub()
        socket = FakeWebSocket(blocked=True)
        await hub.connect(socket)
        first = asyncio.create_task(hub.send(socket, {"type": "first"}))
        await socket.started.wait()
        second = asyncio.create_task(hub.send(socket, {"type": "second"}))
        await asyncio.sleep(0)
        second.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await second
        self.assertFalse(hub._clients[socket].writer.done())
        socket.release.set()
        self.assertTrue(await first)
        await hub.send(socket, {"type": "barrier"})
        self.assertEqual([m["type"] for m in socket.messages], ["first", "second", "barrier"])
        self.assertEqual(hub._clients[socket].count, 0)

    async def test_explicit_disconnect_cancels_writer_and_drains_waiters(self):
        hub = self.hub()
        socket = FakeWebSocket(blocked=True)
        await hub.connect(socket)
        first = asyncio.create_task(hub.send(socket, {"type": "first"}))
        await socket.started.wait()
        second = asyncio.create_task(hub.send(socket, {"type": "second"}))
        await asyncio.sleep(0)
        state = hub._clients[socket]
        await hub.disconnect(socket)
        self.assertEqual(await asyncio.gather(first, second), [False, False])
        self.assertTrue(state.writer.done())
        self.assertEqual((state.count, state.size), (0, 0))
        self.assertFalse(socket.closes)
        await hub.disconnect(socket)

    async def test_cancelled_disconnect_finishes_bounded_close(self):
        hub = self.hub(close_timeout=0.02)
        socket = FakeWebSocket(blocked=True, close_blocked=True)
        await hub.connect(socket)
        await hub.broadcast({"type": "first"})
        await socket.started.wait()
        state = hub._clients[socket]
        disconnect = asyncio.create_task(hub.disconnect(socket, code=1001, reason="Going away"))
        await socket.close_started.wait()
        disconnect.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(disconnect, timeout=0.5)
        self.assertTrue(state.writer.done())
        self.assertFalse(hub._closing)
        self.assertEqual((state.count, state.size), (0, 0))

    async def test_overflow_waiters_and_bounded_close_failure_cleanup(self):
        hub = self.hub(max_messages=1, close_timeout=0.02)
        socket = FakeWebSocket(blocked=True, close_blocked=True)
        await hub.connect(socket)
        first = asyncio.create_task(hub.send(socket, {"type": "first"}))
        await socket.started.wait()
        self.assertFalse(await hub.send(socket, {"type": "overflow"}))
        self.assertFalse(await first)
        await asyncio.wait_for(hub.disconnect(socket), timeout=0.5)
        self.assertEqual(socket.closes[0][0], 1013)

    async def test_structured_connection_success_slow_and_close_diagnostics(self):
        hub = self.hub(send_timeout=0.02)
        socket = FakeWebSocket()
        with self.assertLogs("backend.api.event_hub", level="DEBUG") as captured:
            await hub.connect(socket)
            await hub.send(socket, {"type": "status", "data": "SECRET\u00e9"})
            socket.release.clear()
            self.assertFalse(await hub.send(socket, {"type": "slow"}))
            await hub.disconnect(socket)
        self.assertTrue(any(r.event == "WebSocket connected" for r in captured.records))
        success = next(r for r in captured.records if r.levelname == "DEBUG")
        slow = next(r for r in captured.records if r.levelname == "WARNING")
        closed = next(r for r in captured.records if r.event == "WebSocket closed")
        for record in (success, slow, closed):
            self.assertEqual(record.client_id, str(id(socket)))
            self.assertEqual(record.client_ip, "127.0.0.1")
            self.assertEqual(record.client_path, "/ws/controller")
            self.assertGreater(record.utf8_bytes, 0)
            self.assertGreaterEqual(record.queue_delay, 0)
            self.assertGreaterEqual(record.send_duration, 0)
        self.assertEqual(success.message_type, "status")
        self.assertEqual(success.utf8_bytes, len(socket.texts[0].encode("utf-8")))
        self.assertEqual((closed.code, closed.reason), (1013, "Outbound send timeout"))
        self.assertNotIn("SECRET", str([r.__dict__ for r in captured.records]))

    async def test_default_console_formatter_exposes_diagnostics(self):
        hub = self.hub(send_timeout=0.02)
        socket = FakeWebSocket()
        with self.assertLogs("backend.api.event_hub", level="DEBUG") as captured:
            await hub.connect(socket)
            await hub.send(socket, {"type": "status", "data": "SECRET"})
            socket.release.clear()
            await hub.send(socket, {"type": "slow"})
            await hub.disconnect(socket)
        formatter = logging.Formatter("%(levelname)s:%(name)s:%(message)s")
        rendered = {r.event: formatter.format(r) for r in captured.records}
        for line in rendered.values():
            self.assertIn("client_ip='127.0.0.1'", line)
            self.assertIn("client_path='/ws/controller'", line)
            self.assertIn(f"client_id='{id(socket)}'", line)
            self.assertNotIn("SECRET", line)
        for event in ("WebSocket message sent", "Slow WebSocket disconnected", "WebSocket closed"):
            self.assertIn("message_bytes=", rendered[event])
            self.assertRegex(rendered[event], r"queue_ms=\d+\.\d{3}")
            self.assertRegex(rendered[event], r"send_ms=\d+\.\d{3}")
        for event in ("Slow WebSocket disconnected", "WebSocket closed"):
            self.assertIn("close_code=1013", rendered[event])
            self.assertIn("reason='Outbound send timeout'", rendered[event])
        success = next(r for r in captured.records if r.event == "WebSocket message sent")
        self.assertEqual(success.message_bytes, success.utf8_bytes)
        self.assertEqual(success.send_ms, success.send_duration * 1000)

    async def test_repeated_overflow_creates_only_one_closer(self):
        hub = self.hub(max_messages=1, close_timeout=0.02)
        socket = FakeWebSocket(blocked=True, close_blocked=True)
        await hub.connect(socket)
        await hub.broadcast({"type": "first"})
        await socket.started.wait()
        state = hub._clients[socket]
        await hub.broadcast({"type": "overflow"})
        closer = hub._closing[socket]
        for _ in range(10):
            await hub.broadcast({"type": "more"})
            self.assertFalse(await hub.send(socket, {"type": "more"}))
        self.assertEqual(len(hub._closing), 1)
        self.assertIs(hub._closing[socket], closer)
        self.assertIs(hub._retire(state, 1013, "Outbound queue overflow"), closer)
        await hub.disconnect(socket)
        self.assertEqual(len(socket.closes), 1)
        self.assertFalse(hub._closing)

    async def test_explicit_close_telemetry_and_close_exception(self):
        hub = self.hub()
        socket = FakeWebSocket()
        await hub.connect(socket)
        async def failing_close(**kwargs):
            raise ConnectionError("already closed")
        socket.close = failing_close
        with self.assertLogs("backend.api.event_hub", level="INFO") as captured:
            await hub.disconnect(socket, code=1001, reason="Browser left")
        closed = captured.records[-1]
        self.assertEqual((closed.code, closed.reason), (1001, "Browser left"))

    async def test_invalid_serialization_direct_send_returns_false(self):
        hub = self.hub()
        socket = FakeWebSocket()
        await hub.connect(socket)
        self.assertFalse(await hub.send(socket, {"type": "invalid", "data": object()}))
        await hub.disconnect(socket)
        self.assertEqual(socket.closes[0][0], 1011)

    async def test_json_only_socket_compatibility_preserves_snapshot_and_delivery(self):
        class JsonOnlySocket:
            def __init__(self):
                self.messages = []

            async def send_json(self, payload):
                await asyncio.sleep(0)
                self.messages.append(payload)

        hub = self.hub()
        socket = JsonOnlySocket()
        await hub.connect(socket)
        payload = {"type": "status", "data": {"items": ["original"]}}
        await hub.broadcast(payload)
        self.assertFalse(socket.messages)
        payload["data"]["items"].append("changed")
        self.assertTrue(await hub.send(socket, {"type": "direct"}))
        self.assertEqual(socket.messages, [
            {"type": "status", "data": {"items": ["original"]}},
            {"type": "direct"},
        ])

    async def test_text_capable_socket_never_uses_json_fallback(self):
        socket = FakeWebSocket()
        async def forbidden_json(payload):
            raise AssertionError("Production sockets must use send_text")
        socket.send_json = forbidden_json
        hub = self.hub()
        await hub.connect(socket)
        await hub.broadcast({"type": "broadcast"})
        self.assertTrue(await hub.send(socket, {"type": "direct"}))
        self.assertEqual([m["type"] for m in socket.messages], ["broadcast", "direct"])

    async def test_duplicate_connect_is_idempotent(self):
        hub = self.hub()
        socket = FakeWebSocket()
        await hub.connect(socket)
        writer = hub._clients[socket].writer
        await hub.connect(socket)
        self.assertIs(hub._clients[socket].writer, writer)
        await hub.send(socket, {"type": "once"})
        self.assertEqual(len(socket.messages), 1)

    def test_nonpositive_constructor_limits_rejected(self):
        for name in ("max_messages", "max_bytes", "send_timeout", "close_timeout"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                ControllerEventHub(**{name: 0})


if __name__ == "__main__":
    unittest.main()