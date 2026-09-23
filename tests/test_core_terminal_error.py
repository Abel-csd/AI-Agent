import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from backend.agent.core import ComputerUseAgent


class CoreTerminalErrorTests(unittest.TestCase):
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