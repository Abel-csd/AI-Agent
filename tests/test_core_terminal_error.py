import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from backend.agent.core import ComputerUseAgent


class CoreTerminalErrorTests(unittest.TestCase):
    def test_forced_cancellation_keeps_task_cost_snapshot(self):
        async def check():
            agent = object.__new__(ComputerUseAgent)
            agent._mode = "gpt54"
            agent._cancelled = False
            agent.replay = object()
            agent.on_status = AsyncMock()
            started = asyncio.Event()

            async def paid_phase(ctx, notify, replay, tracker):
                tracker.add_analysis({"input_tokens": 100, "output_tokens": 10, "cost_usd": 0.01})
                started.set()
                await asyncio.Event().wait()

            with patch("backend.agent.core.run_cache_phase", side_effect=paid_phase):
                task = asyncio.create_task(agent.run_task("Paid task"))
                await started.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            snapshot = agent.cost_summary()
            self.assertAlmostEqual(snapshot["total_cost_usd"], 0.01)
            self.assertEqual(snapshot["cost_details"]["totals"]["input_tokens"], 100)
            self.assertEqual(snapshot["cost_details"]["totals"]["output_tokens"], 10)

        asyncio.run(check())

    def test_unrecoverable_error_notifies_frontend_as_terminal(self):
        notifications = []
        agent = object.__new__(ComputerUseAgent)
        agent._mode = "gpt54"
        agent._cancelled = False
        agent.replay = object()

        async def on_status(payload):
            notifications.append(payload)

        agent.on_status = on_status

        with patch(
            "backend.agent.core.run_cache_phase",
            new=AsyncMock(side_effect=ConnectionError("Remote worker disconnected")),
        ):
            result = asyncio.run(agent.run_task("test task"))

        self.assertFalse(result["success"])
        self.assertEqual(result["message"], "Remote worker disconnected")
        self.assertIn(
            {
                "type": "error",
                "data": {"message": "Remote worker disconnected", "terminal": True},
            },
            notifications,
        )


if __name__ == "__main__":
    unittest.main()