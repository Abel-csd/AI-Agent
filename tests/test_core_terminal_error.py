import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.agent.core import ComputerUseAgent
from backend.agent.replay_progress import can_save_recording


class CoreTerminalErrorTests(unittest.TestCase):
    def test_successful_ai_fallback_returns_a_complete_saveable_recovery(self):
        agent = object.__new__(ComputerUseAgent)
        agent._mode = "gpt54"
        agent._cancelled = False
        agent.replay = object()
        agent.client = object()
        agent.executor = object()
        agent.strategy = SimpleNamespace(model="test", cost_input_per_m=0, cost_output_per_m=0)
        agent._capture_screenshot = AsyncMock()
        agent.on_status = AsyncMock()
        original_action = {"type": "click", "x": 1, "y": 2}
        recovery_action = {"type": "keypress", "keys": ["ESC"]}

        async def cache_phase(ctx, *args):
            ctx.resume_from_failed_at = 0
            ctx.resume_failed_step = {
                "replay_index": 1, "test_step_indices": [1], "action_type": "click",
                "action_raw": original_action, "expected_outcome": "Editor ready",
            }
            ctx.replay_execution_log.append({
                "execution_status": "succeeded", "verification_status": "failed",
                "actions": [{"status": "succeeded", "action_raw": original_action}],
            })
            return False, None

        async def execution_phase(ctx, *args, **kwargs):
            ctx.final_verdict = "PASS"
            ctx.successful_steps.append({
                "step_index": 1, "action_type": "keypress", "action_raw": recovery_action,
                "expected_outcome": "Editor ready",
            })
            ctx.last_verbal_output = {"text": "PASS: Editor ready", "reasoning": []}
            return False

        with (
            patch("backend.agent.core.run_cache_phase", side_effect=cache_phase),
            patch("backend.agent.core.run_analysis_phase", new=AsyncMock()),
            patch("backend.agent.core.run_planning_phase", new=AsyncMock(return_value=(object(), None))),
            patch("backend.agent.core.run_execution_phase", side_effect=execution_phase),
        ):
            result = asyncio.run(agent.run_task("Create project"))
        self.assertTrue(result["success"])
        self.assertTrue(can_save_recording(result["replay_recording"]))
        self.assertEqual(result["steps"][0]["action_raw"]["actions"], [original_action, recovery_action])
        self.assertEqual(result["steps"][-1]["action_type"], "verify")
        self.assertEqual(result["replay_recording"], agent.replay_recording_metadata())

    def test_final_verdicts_preserve_completion_payload_and_result(self):
        verdicts = (
            ("COMPLETE", True, "Task execution complete"),
            ("PASS", True, "Task completed with PASS verdict"),
            ("FAIL", False, "Task completed with FAIL verdict"),
            ("BLOCKED", False, "Task stopped with BLOCKED verdict"),
            (None, False, "Task stopped without a final verdict"),
            ("UNKNOWN", False, "Task stopped without a final verdict"),
        )
        for verdict, success, message in verdicts:
            with self.subTest(verdict=verdict):
                agent = object.__new__(ComputerUseAgent)
                agent._mode = "gpt54"
                agent._cancelled = False
                agent.replay = object()
                agent.client = object()
                agent.executor = object()
                agent.strategy = SimpleNamespace(
                    model="test", cost_input_per_m=0, cost_output_per_m=0,
                )
                agent._capture_screenshot = AsyncMock()
                agent.on_status = AsyncMock()

                async def cache_phase(ctx, notify, replay, tracker):
                    tracker.add_analysis({
                        "input_tokens": 100, "output_tokens": 10, "cost_usd": 0.01,
                    })
                    return False, None

                async def execution_phase(ctx, *args, **kwargs):
                    ctx.final_verdict = verdict
                    ctx.optimized_task = "1. Optimized task"
                    ctx.successful_steps.extend([
                        {"step_index": 1, "action_type": "screenshot",
                         "action_raw": {"type": "screenshot"}},
                        {"step_index": 1, "action_type": "click",
                         "action_raw": {"type": "click", "x": 1, "y": 2}},
                    ])
                    ctx.last_verbal_output = {"text": "Final observation", "reasoning": []}
                    return False

                with (
                    patch("backend.agent.core.run_cache_phase", side_effect=cache_phase),
                    patch("backend.agent.core.run_analysis_phase", new=AsyncMock()),
                    patch("backend.agent.core.run_planning_phase",
                          new=AsyncMock(return_value=(object(), None))),
                    patch("backend.agent.core.run_execution_phase", side_effect=execution_phase),
                ):
                    result = asyncio.run(agent.run_task("Test task"))

                self.assertEqual(set(result), {
                    "success", "steps", "replay_recording", "message",
                    "total_cost_usd", "cost_details", "from_cache", "optimized_task",
                })
                self.assertIs(result["success"], success)
                self.assertEqual(result["message"], message)
                self.assertFalse(result["from_cache"])
                self.assertEqual(result["optimized_task"], "1. Optimized task")
                self.assertEqual(result["total_cost_usd"], 0.01)
                self.assertEqual(result["cost_details"], agent.cost_summary()["cost_details"])
                self.assertEqual(result["replay_recording"], agent.replay_recording_metadata())
                self.assertEqual(result["steps"][-1]["action_type"], "verify")
                self.assertEqual(result["steps"][-1]["action_raw"], {})
                completions = [
                    call.args[0] for call in agent.on_status.await_args_list
                    if call.args[0]["type"] == "complete"
                ]
                self.assertEqual(completions, [{
                    "type": "complete",
                    "data": {
                        "success": success, "message": message,
                        "total_steps": 1, "total_cost_usd": 0.01,
                    },
                }])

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