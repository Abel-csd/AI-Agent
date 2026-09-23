"""Worker-side WebRTC desktop video support."""

import asyncio
import logging
from fractions import Fraction

from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
from av import VideoFrame
from PIL import Image, ImageDraw, ImageFont

from backend.agent.screenshot import capture_display_image_sync

logger = logging.getLogger(__name__)


def _create_lost_screen_image(width: int, height: int) -> Image.Image:
    image = Image.new("RGB", (width, height), "#111318")
    draw = ImageDraw.Draw(image)
    font_size = max(18, min(72, min(width, height) // 8))
    try:
        font = ImageFont.truetype("arial.ttf", font_size)
    except OSError:
        font = ImageFont.load_default()
    message = "LOST SCREEN"
    left, top, right, bottom = draw.textbbox((0, 0), message, font=font)
    draw.text(
        ((width - (right - left)) // 2, (height - (bottom - top)) // 2),
        message,
        fill="#f3f4f6",
        font=font,
    )
    return image


class DesktopVideoTrack(VideoStreamTrack):
    """Capture the selected desktop and expose it as an H.264/VP8 WebRTC track."""

    def __init__(self, width: int, height: int, fps: int = 8) -> None:
        super().__init__()
        self.width = width
        self.height = height
        self.fps = max(1, min(fps, 30))
        self._next_frame_at = 0.0
        self._pts = 0
        self._lost_screen_image = _create_lost_screen_image(width, height)
        self._capture_unavailable = False

    async def recv(self) -> VideoFrame:
        loop = asyncio.get_running_loop()
        now = loop.time()
        if self._next_frame_at > now:
            await asyncio.sleep(self._next_frame_at - now)
        self._next_frame_at = max(self._next_frame_at + 1 / self.fps, loop.time())
        image = await asyncio.to_thread(
            capture_display_image_sync,
            self.width,
            self.height,
            log_errors=False,
        )
        if image is None:
            if not self._capture_unavailable:
                logger.warning("Desktop capture unavailable; showing LOST SCREEN")
            self._capture_unavailable = True
            image = self._lost_screen_image
        else:
            if self._capture_unavailable:
                logger.info("Desktop capture resumed")
            self._capture_unavailable = False
        frame = VideoFrame.from_image(image)
        self._pts += 90_000 // self.fps
        frame.pts = self._pts
        frame.time_base = Fraction(1, 90_000)
        return frame


class WorkerWebRTCManager:
    """Own RTCPeerConnections created by one remote worker process."""

    def __init__(self, width: int, height: int, fps: int = 8) -> None:
        self.width = width
        self.height = height
        self.fps = fps
        self._peers: dict[str, RTCPeerConnection] = {}
        self._watchdogs: dict[str, asyncio.Task] = {}

    async def answer(self, peer_id: str, offer: dict, ice_servers: list[dict] | None = None) -> dict:
        await self.close(peer_id)
        servers = [
            RTCIceServer(
                urls=item.get("urls"),
                username=item.get("username"),
                credential=item.get("credential"),
            )
            for item in (ice_servers or [])
            if item.get("urls")
        ]
        peer = RTCPeerConnection(RTCConfiguration(iceServers=servers))
        self._peers[peer_id] = peer
        peer.addTrack(DesktopVideoTrack(self.width, self.height, self.fps))

        @peer.on("connectionstatechange")
        async def on_connection_state_change() -> None:
            if peer.connectionState in {"failed", "closed"}:
                await self.close(peer_id, expected=peer)

        await peer.setRemoteDescription(RTCSessionDescription(sdp=offer["sdp"], type=offer["type"]))
        answer = await peer.createAnswer()
        await peer.setLocalDescription(answer)
        local = peer.localDescription
        self._watchdogs[peer_id] = asyncio.create_task(self._close_unconnected(peer_id, peer))
        return {"type": local.type, "sdp": local.sdp}

    async def _close_unconnected(self, peer_id: str, peer: RTCPeerConnection) -> None:
        await asyncio.sleep(20)
        if peer.connectionState not in {"connected", "closed"}:
            await self.close(peer_id, expected=peer)

    async def close(self, peer_id: str, expected: RTCPeerConnection | None = None) -> None:
        peer = self._peers.get(peer_id)
        if peer is None or (expected is not None and peer is not expected):
            return
        self._peers.pop(peer_id, None)
        watchdog = self._watchdogs.pop(peer_id, None)
        if watchdog and watchdog is not asyncio.current_task():
            watchdog.cancel()
        await peer.close()

    async def close_all(self) -> None:
        peers = list(self._peers.values())
        self._peers.clear()
        watchdogs = list(self._watchdogs.values())
        self._watchdogs.clear()
        for watchdog in watchdogs:
            watchdog.cancel()
        await asyncio.gather(*(peer.close() for peer in peers), return_exceptions=True)
