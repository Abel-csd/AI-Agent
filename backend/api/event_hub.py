import asyncio


class ControllerEventHub:
    def __init__(self) -> None:
        self._connections: set = set()
        self._send_locks: dict[object, asyncio.Lock] = {}
        self._lock = asyncio.Lock()

    async def connect(self, websocket) -> None:
        async with self._lock:
            self._connections.add(websocket)
            self._send_locks.setdefault(websocket, asyncio.Lock())

    async def disconnect(self, websocket) -> None:
        async with self._lock:
            self._connections.discard(websocket)
            self._send_locks.pop(websocket, None)

    async def send(self, websocket, payload: dict) -> None:
        async with self._lock:
            send_lock = self._send_locks.setdefault(websocket, asyncio.Lock())
        async with send_lock:
            await websocket.send_json(payload)

    async def broadcast(self, payload: dict) -> None:
        async with self._lock:
            connections = tuple(self._connections)
        if not connections:
            return

        results = await asyncio.gather(
            *(self.send(connection, payload) for connection in connections),
            return_exceptions=True,
        )
        failed = [
            connection
            for connection, result in zip(connections, results)
            if isinstance(result, Exception)
        ]
        if failed:
            async with self._lock:
                for connection in failed:
                    self._connections.discard(connection)


controller_event_hub = ControllerEventHub()