"""Native Azure OpenAI Responses streaming helpers."""

import asyncio
from collections.abc import Callable

from backend.config import settings


async def create_response(
    client,
    notify_fn: Callable,
    *,
    iteration: int,
    **request,
):
    """Create a response and forward native text/reasoning token deltas."""
    if not settings.STREAM_RESPONSES:
        return await client.responses.create(**request)

    async with client.responses.stream(**request) as stream:
        events = stream.__aiter__()
        while True:
            try:
                event = await asyncio.wait_for(
                    anext(events),
                    timeout=settings.RESPONSE_STREAM_IDLE_TIMEOUT_SECONDS,
                )
            except StopAsyncIteration:
                break
            except TimeoutError as exc:
                raise TimeoutError(
                    "AI response stream was idle for "
                    f"{settings.RESPONSE_STREAM_IDLE_TIMEOUT_SECONDS:g} seconds"
                ) from exc
            event_type = getattr(event, "type", "")
            delta = getattr(event, "delta", "") or ""
            if not delta:
                continue
            if event_type == "response.output_text.delta":
                await notify_fn("assistant_output_delta", {
                    "delta": delta,
                    "iteration": iteration,
                })
            elif event_type in {
                "response.reasoning_summary_text.delta",
                "response.reasoning_text.delta",
            }:
                await notify_fn("reasoning_delta", {
                    "delta": delta,
                    "iteration": iteration,
                })

        try:
            return await asyncio.wait_for(
                stream.get_final_response(),
                timeout=settings.RESPONSE_STREAM_IDLE_TIMEOUT_SECONDS,
            )
        except TimeoutError as exc:
            raise TimeoutError(
                "AI response stream ended without a final response within "
                f"{settings.RESPONSE_STREAM_IDLE_TIMEOUT_SECONDS:g} seconds"
            ) from exc
