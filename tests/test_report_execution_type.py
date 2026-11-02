import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.agent.core import ComputerUseAgent
from backend.agent.cost_tracker import CostTracker
from backend.agent.execution_context import ExecutionContext
from backend.agent.phase_analysis import run_analysis_phase
from backend.agent.phase_cache import run_cache_phase


class ReportExecutionTypeTests(unittest.TestCase):
    def test_execution_path_distinguishes_replay_from_ai_recovery(self):
        async def check():
            for outcome in ("miss", "success", "failed", "cancelled", "error"):
                with self.subTest(outcome=outcome):
                    ctx = ExecutionContext(task="case", max_iterations=1, max_retries=1, mode="test")
                    replay = SimpleNamespace(
                        try_replay_cached=AsyncMock(return_value=[] if outcome == "miss" else [{}]),
                        replay_steps=AsyncMock(return_value={
                            "ok": outcome == "success", "failed_at": 0,
                            "screenshot_b64": "", "completed_steps": [],
                            "cancelled": outcome == "cancelled",
                        }),
                    )
                    tracker = CostTracker()
                    if outcome == "error":
                        replay.replay_steps.side_effect = ConnectionError("Disconnected")
                        with self.assertRaises(ConnectionError):
                            await run_cache_phase(ctx, AsyncMock(), replay, tracker)
                    else:
                        await run_cache_phase(ctx, AsyncMock(), replay, tracker)
                    agent = object.__new__(ComputerUseAgent)
                    agent._execution_context = ctx
                    self.assertEqual(
                        agent.execution_type(), "full_ai" if outcome == "miss" else "cost_saving"
                    )
                    if outcome not in {"miss", "failed"}:
                        continue

                    async def analysis(*args):
                        self.assertEqual(
                            agent.execution_type(),
                            "full_ai" if outcome == "miss" else "cost_saving_ai",
                        )
                        return {
                            "optimized_task": "case", "input_tokens": 0,
                            "output_tokens": 0, "cost_usd": 0,
                        }

                    with patch("backend.agent.phase_analysis._call_analysis_api", side_effect=analysis):
                        await run_analysis_phase(ctx, AsyncMock(), object(), "model", 0, 0, tracker)

        asyncio.run(check())

    def test_force_cancelling_before_ai_request_does_not_mark_ai_recovery(self):
        async def check():
            ctx = ExecutionContext(
                task="case", max_iterations=1, max_retries=1, mode="test",
                execution_type="cost_saving",
            )
            with patch("backend.agent.phase_analysis._call_analysis_api", new=AsyncMock()) as api:
                with self.assertRaises(asyncio.CancelledError):
                    await run_analysis_phase(
                        ctx, AsyncMock(side_effect=asyncio.CancelledError),
                        object(), "model", 0, 0, CostTracker(),
                    )
                api.assert_not_awaited()
            self.assertEqual(ctx.execution_type, "cost_saving")

        asyncio.run(check())
