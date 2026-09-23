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

    async def send(self, websocket, payload: dict) -> bool:
        async with self._lock:
            send_lock = self._send_locks.get(websocket)
        if send_lock is None:
            return False
        async with send_lock:
            async with self._lock:
                if websocket not in self._connections:
                    return False
            try:
                await websocket.send_json(payload)
                return True
            except Exception:
                await self.disconnect(websocket)
                return False

    async def broadcast(self, payload: dict) -> None:
        async with self._lock:
            connections = tuple(self._connections)
        if not connections:
            return

        await asyncio.gather(
            *(self.send(connection, payload) for connection in connections),
            return_exceptions=True,
        )


controller_event_hub = ControllerEventHub()