import asyncio
from collections import deque
from dataclasses import dataclass, field
import json
import logging
from time import monotonic


logger = logging.getLogger(__name__)


def _log(level: int, event: str, details: dict) -> None:
    if not logger.isEnabledFor(level):
        return
    fields = {**details, "event": event}
    if "utf8_bytes" in fields:
        fields["message_bytes"] = fields["utf8_bytes"]
        fields["queue_ms"] = fields["queue_delay"] * 1000
        fields["send_ms"] = fields["send_duration"] * 1000
    if "code" in fields:
        fields["close_code"] = fields["code"]
    keys = (
        "client_id", "client_ip", "client_path", "message_type", "message_bytes",
        "queue_ms", "send_ms", "close_code", "reason", "error_chain",
    )
    metrics = " ".join(
        f"{key}={fields[key]:.3f}" if key in {"queue_ms", "send_ms"}
        else f"{key}={fields[key]!r}"
        for key in keys if key in fields
    )
    logger.log(level, "%s %s", event, metrics, extra=fields)


@dataclass
class _Message:
    text: str
    size: int
    kind: str
    queued_at: float
    result: asyncio.Future | None = None


@dataclass
class _Client:
    websocket: object
    diagnostics: dict
    queue: deque = field(default_factory=deque)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    writer: asyncio.Task | None = None
    count: int = 0
    size: int = 0


class ControllerEventHub:
    """FIFO socket writers with bounds covering queued and in-flight messages."""

    def __init__(
        self,
        *,
        max_messages: int = 128,
        max_bytes: int = 16 * 1024 * 1024,
        send_timeout: float = 5.0,
        close_timeout: float = 5.0,
    ) -> None:
        if min(max_messages, max_bytes, send_timeout, close_timeout) <= 0:
            raise ValueError("Outbound limits and timeouts must be positive")
        self._max_messages = max_messages
        self._max_bytes = max_bytes
        self._send_timeout = send_timeout
        self._close_timeout = close_timeout
        self._clients: dict[object, _Client] = {}
        self._closing: dict[object, asyncio.Task] = {}

    async def connect(self, websocket) -> None:
        closing = self._closing.get(websocket)
        if closing is not None:
            await asyncio.shield(closing)
        if websocket in self._clients:
            return
        client = getattr(websocket, "client", None)
        url = getattr(websocket, "url", None)
        diagnostics = {
            "client_id": str(id(websocket)),
            "client_ip": getattr(client, "host", "unknown"),
            "client_path": getattr(url, "path", "unknown"),
        }
        state = _Client(websocket, diagnostics)
        self._clients[websocket] = state
        state.writer = asyncio.create_task(self._write(state), name="event-hub-writer")
        _log(logging.INFO, "WebSocket connected", diagnostics)

    async def disconnect(self, websocket, code: int | None = None, reason: str = "") -> None:
        state = self._clients.get(websocket)
        closing = self._closing.get(websocket)
        if state is not None:
            closing = self._retire(state, code, reason)
        if closing is not None:
            try:
                await asyncio.shield(closing)
            except asyncio.CancelledError:
                # Explicit teardown must finish even if its caller is cancelled.
                await asyncio.shield(closing)
                raise

    @staticmethod
    def _serialize(payload: dict) -> tuple[str, int, str]:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return text, len(text.encode("utf-8")), str(payload.get("type", "unknown"))

    async def send(self, websocket, payload: dict) -> bool:
        state = self._clients.get(websocket)
        if state is None:
            return False
        try:
            text, size, kind = self._serialize(payload)
        except (TypeError, ValueError):
            self._retire(state, 1011, "Outbound serialization failed")
            return False
        result = asyncio.get_running_loop().create_future()
        if not self._enqueue(state, _Message(text, size, kind, monotonic(), result)):
            return False
        # Caller cancellation does not cancel or reorder an accepted message.
        return await asyncio.shield(result)

    async def broadcast(self, payload: dict) -> None:
        states = tuple(self._clients.values())
        if not states:
            return
        text, size, kind = self._serialize(payload)
        queued_at = monotonic()
        for state in states:
            self._enqueue(state, _Message(text, size, kind, queued_at))

    def _enqueue(self, state: _Client, message: _Message) -> bool:
        if state.count >= self._max_messages or state.size + message.size > self._max_bytes:
            self._resolve(message, False)
            self._retire(state, 1013, "Outbound queue overflow", message)
            return False
        state.queue.append(message)
        state.count += 1
        state.size += message.size
        state.ready.set()
        return True

    @staticmethod
    def _resolve(message: _Message, delivered: bool) -> None:
        if message.result is not None and not message.result.done():
            message.result.set_result(delivered)

    def _retire(self, state, code, reason, message=None, timing=None, error_chain=()) -> asyncio.Task:
        existing = self._closing.get(state.websocket)
        if existing is not None:
            return existing
        self._clients.pop(state.websocket, None)
        task = asyncio.create_task(
            self._close(state, code, reason, message, timing, error_chain), name="event-hub-closer"
        )
        self._closing[state.websocket] = task
        task.add_done_callback(lambda done: self._closing.pop(state.websocket, None))
        return task

    def _details(self, state, message, queue_delay=0.0, send_duration=0.0):
        return {
            **state.diagnostics,
            "message_type": message.kind,
            "utf8_bytes": message.size,
            "queue_delay": queue_delay,
            "send_duration": send_duration,
        }

    async def _write(self, state: _Client) -> None:
        message = None
        try:
            while True:
                await state.ready.wait()
                message = state.queue.popleft()
                if not state.queue:
                    state.ready.clear()
                started = monotonic()
                delay = started - message.queued_at
                delivered = False
                try:
                    send_text = getattr(state.websocket, "send_text", None)
                    if callable(send_text):
                        delivery = send_text(message.text)
                    else:
                        # Legacy socket fakes receive the same immutable JSON snapshot.
                        delivery = state.websocket.send_json(json.loads(message.text))
                    await asyncio.wait_for(delivery, timeout=self._send_timeout)
                    delivered = True
                    _log(
                        logging.DEBUG, "WebSocket message sent",
                        self._details(state, message, delay, monotonic() - started),
                    )
                except asyncio.TimeoutError:
                    self._retire(
                        state, 1013, "Outbound send timeout", message,
                        (delay, monotonic() - started),
                    )
                    return
                except Exception as error:
                    chain = []
                    seen = set()
                    while error is not None and id(error) not in seen:
                        seen.add(id(error))
                        chain.append(type(error).__name__)
                        error = error.__cause__ or (
                            None if error.__suppress_context__ else error.__context__
                        )
                    self._retire(
                        state, 1011, "Outbound send failed", message,
                        (delay, monotonic() - started), tuple(chain),
                    )
                    return
                finally:
                    state.count -= 1
                    state.size -= message.size
                    self._resolve(message, delivered)
                    message = None
        except asyncio.CancelledError:
            raise
        finally:
            while state.queue:
                queued = state.queue.popleft()
                state.count -= 1
                state.size -= queued.size
                self._resolve(queued, False)

    async def _close(self, state, code, reason, message, timing, error_chain) -> None:
        details = dict(state.diagnostics)
        if error_chain:
            details["error_chain"] = error_chain
        if message is not None:
            details.update(self._details(
                state, message, *(timing or (monotonic() - message.queued_at, 0.0))
            ))
        if code == 1013:
            _log(
                logging.WARNING, "Slow WebSocket disconnected",
                {**details, "code": code, "reason": reason},
            )
        elif code == 1011:
            _log(
                logging.WARNING, "WebSocket send failed",
                {**details, "code": code, "reason": reason},
            )
        try:
            if state.writer is not None:
                state.writer.cancel()
                await asyncio.gather(state.writer, return_exceptions=True)
            # A writer cancelled before its first step cannot run its finally block.
            while state.queue:
                queued = state.queue.popleft()
                state.count -= 1
                state.size -= queued.size
                self._resolve(queued, False)
            if code is not None:
                try:
                    await asyncio.wait_for(
                        state.websocket.close(code=code, reason=reason),
                        timeout=self._close_timeout,
                    )
                except Exception:
                    pass
        finally:
            _log(
                logging.INFO, "WebSocket closed",
                {**details, "code": code if code is not None else 1000, "reason": reason},
            )


controller_event_hub = ControllerEventHub()