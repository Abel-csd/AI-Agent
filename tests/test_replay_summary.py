import asyncio
from copy import deepcopy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from backend.agent.cost_tracker import CostTracker
from backend.agent.execution_context import ExecutionContext
from backend.agent.phase_cache import run_cache_phase
from backend.agent.replay import ReplayEngine
from backend.agent.replay_summary import build_replay_summary
from backend.agent.report_store import get_report, save_report
from backend.api.websocket import _report_log_entries


def step(index, test_indices, kind="click", **metadata):
    return {"replay_index": index, "test_step_indices": test_indices,
            "action_type": kind, "action_raw": {"type": kind}, **metadata}


def receipt(index, reply="YES: Page ready", **metadata):
    return {"replay_index": index, "execution_status": "succeeded",
            "verification_status": "passed", "verification_reply": reply, **metadata}


class ReplaySummaryTests(unittest.TestCase):
    def test_groups_calls_by_test_step_and_only_uses_current_observations(self):
        steps = [
            step(1, [1], test_step_description="Open browser", observed_outcome="HISTORICAL"),
            step(2, [1], test_step_description="Open browser", expected_outcome="INVENTED RESULT"),
            step(3, [2, 3, 2], test_step_description="Start tutorial"),
        ]
        log = [receipt(1, "YES: Browser opened"), receipt(2, "YES: URL loaded"),
               receipt(3, "YES: Tutorial started")]
        original = deepcopy((steps, log))
        text = build_replay_summary(steps, log)
        self.assertIn("FINAL_VERDICT: COMPLETE", text)
        self.assertIn("| 1 | Open browser | URL loaded | PASS |", text)
        self.assertNotIn("Browser opened", text)
        self.assertIn("| 2 | Start tutorial | Tutorial started | PASS |", text)
        self.assertIn("| 3 | Start tutorial | Tutorial started | PASS |", text)
        self.assertEqual(text.count("| 1 |"), 1)
        self.assertIn("OBSERVED_OUTCOME: Last verified observation: Tutorial started", text)
        self.assertNotIn("HISTORICAL", text)
        self.assertNotIn("INVENTED RESULT", text)
        self.assertEqual((steps, log), original)

    def test_last_result_wins_even_when_it_repeats_an_earlier_result(self):
        text = build_replay_summary(
            [step(1, [1]), step(2, [1]), step(3, [1])],
            [receipt(1, "YES: Start window visible"), receipt(2, "YES: Search opened"),
             receipt(3, "YES — Start window visible")],
        )
        self.assertIn("| 1 | — | Start window visible | PASS |", text)
        self.assertNotIn("Search opened", text)

    def test_last_result_does_not_hide_an_earlier_failure(self):
        text = build_replay_summary(
            [step(1, [1]), step(2, [1])],
            [receipt(1, "NO: Page missing", verification_status="failed"),
             receipt(2, "YES: Desktop visible")],
        )
        self.assertIn("| 1 | — | Desktop visible | FAIL |", text)
        self.assertIn("FINAL_VERDICT: FAIL", text)
        self.assertNotIn("Page missing", text)

    def test_unverified_call_prevents_test_step_pass(self):
        steps = [step(1, [1]), step(2, [1], "wait")]
        text = build_replay_summary(steps, [receipt(1), receipt(2, "", verification_status="skipped")])
        self.assertIn("| NOT VERIFIED |", text)
        self.assertNotIn("| PASS |", text)
        self.assertNotIn("summary — PASS", text)
        self.assertIn("Executed; no visual verification was performed", text)

    def test_absorbed_wait_has_its_own_step_and_requires_a_verified_readiness_criterion(self):
        for criterion, status in (("Editor ready", "PASS"), ("", "NOT VERIFIED")):
            with self.subTest(criterion=criterion):
                steps = [step(1, [1]), step(2, [2], "wait", expected_outcome=criterion)]
                log = [receipt(1, "YES: Editor ready", absorbed_wait={
                    "replay_index": 2, "execution_status": "succeeded",
                    "expected_outcome": criterion,
                })]
                text = build_replay_summary(steps, log)
                wait_row = next(line for line in text.splitlines() if line.startswith("| 2 |"))
                self.assertTrue(wait_row.endswith(f"| {status} |"), wait_row)
                self.assertIn("| 1 |", text)

    def test_absorbed_wait_original_criterion_is_verified_without_copying_history(self):
        text = build_replay_summary(
            [step(1, [1]), step(2, [2], "wait", original_expected_outcome="HISTORICAL CRITERION")],
            [receipt(1, "YES: Editor ready", absorbed_wait={
                "replay_index": 2, "execution_status": "succeeded", "expected_outcome": "",
            })],
        )
        self.assertIn("| 2 | — | Editor ready | PASS |", text)
        self.assertNotIn("HISTORICAL", text)

    def test_missing_and_invalid_mapping_does_not_invent_test_numbers(self):
        steps = [step(99, [True, 0, -1, "2"]), step(100, None)]
        text = build_replay_summary(steps, [receipt(99), receipt(100)])
        self.assertNotIn("| 99 |", text)
        self.assertNotIn("| 100 |", text)
        self.assertIn("| — | Unmapped test step |", text)
        self.assertNotIn("summary — PASS", text)

    def test_unattempted_or_failed_checkpoint_does_not_claim_pass(self):
        steps = [step(1, [1]), step(2, [2])]
        text = build_replay_summary(steps, [receipt(1, "NO: Page missing", verification_status="failed")])
        self.assertIn("FINAL_VERDICT: FAIL", text)
        self.assertIn("| 1 | — | Page missing | FAIL |", text)
        self.assertIn("| 2 | — | No current execution evidence | NOT VERIFIED |", text)
        self.assertNotIn("| PASS |", text)

    def test_yes_only_verification_passes_without_inventing_an_observation(self):
        text = build_replay_summary([step(1, [1])], [receipt(1, "YES")])
        self.assertIn("| 1 | — | AI verification passed; no detailed observation was returned | PASS |", text)
        self.assertIn("OBSERVED_OUTCOME: No current verified visual observation is available.", text)

    def test_table_cells_preserve_text_without_breaking_rows(self):
        text = build_replay_summary(
            [step(1, [1], test_step_description="Open | browser\nThen load URL")],
            [receipt(1, "YES: Nina | Test\nDescription accepted")],
        )
        self.assertIn("Open \\| browser Then load URL", text)
        self.assertIn("Nina \\| Test Description accepted", text)

    def test_legacy_verdict_and_screenshot_records_are_not_current_results(self):
        steps = [step(1, [1]), step(2, [2], "screenshot"), {
            "action_type": "verify", "action_raw": {}, "action_detail": "HISTORICAL PASS",
        }]
        text = build_replay_summary(steps, [receipt(1)])
        self.assertNotIn("HISTORICAL", text)
        self.assertNotIn("| 2 |", text)
        self.assertEqual(text.count("| PASS |"), 1)


class ReplaySummaryIntegrationTests(unittest.TestCase):
    def test_success_emits_one_summary_before_completion_and_persists_it(self):
        steps = [step(1, [1]), step(2, [1]), step(3, [2])]
        ctx = ExecutionContext(task="Open browser", max_iterations=5, max_retries=1, mode="test")
        events = []

        async def notify(kind, data):
            events.append({"type": kind, "data": data})

        replay = ReplayEngine(
            client=object(), model="test", cost_input_per_m=0, cost_output_per_m=0,
            executor=SimpleNamespace(execute=AsyncMock(return_value={
                "success": True, "action_type": "click", "detail": "Click",
            })), notify_fn=notify, is_cancelled_fn=lambda: False,
            capture_screenshot=AsyncMock(return_value="screen"),
            verification_attempts=2, verification_delay_seconds=0,
        )
        replay.try_replay_cached = AsyncMock(return_value=steps)
        replay.verify_step_with_ai = AsyncMock(side_effect=[{
            "success": success, "reply": reply, "input_tokens": 1, "output_tokens": 1,
            "cost_usd": 0.1,
        } for success, reply in [(False, "NO: Loading"), (True, "YES: Browser opened"),
                                (True, "YES: URL loaded"), (True, "YES: Edge closed")]])
        tracker = CostTracker()
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            early, result = asyncio.run(run_cache_phase(ctx, notify, replay, tracker))
        summaries = [event for event in events if event["type"] == "assistant_output"]
        self.assertEqual(len(summaries), 1)
        self.assertTrue(early)
        self.assertTrue(result["success"])
        self.assertEqual(result["steps"], steps)
        text = summaries[0]["data"]["text"]
        self.assertIn("| 1 | — | URL loaded | PASS |", text)
        self.assertNotIn("Browser opened", text)
        self.assertNotIn("Loading", text)
        self.assertIn("Last verified observation: Edge closed", text)
        self.assertLess(events.index(summaries[0]), next(i for i, event in enumerate(events)
                                                       if event["type"] == "complete"))
        self.assertEqual(replay.verify_step_with_ai.await_count, 4)
        self.assertAlmostEqual(tracker.total_cost_usd, 0.4)
        self.assertEqual(next(event["data"]["total_steps"] for event in events
                              if event["type"] == "complete"), 3)
        logs = [entry for event in events for entry in _report_log_entries(event)]
        summary_log = next(entry for entry in logs if entry["message"].startswith("📝 AI says:"))
        self.assertEqual(summary_log["message"], f"📝 AI says: {text}")
        with tempfile.TemporaryDirectory() as directory, patch(
            "backend.agent.report_store.REPORTS_FILE", str(Path(directory) / "reports.json")
        ):
            report = save_report(
                task_description=ctx.task, team_id="shared", success=True, message="Complete",
                total_steps=3, total_cost_usd=tracker.total_cost_usd, duration_seconds=1,
                mode="test", execution_type="cost_saving", logs=logs,
            )
            stored = get_report(report["report_id"])
            self.assertIn(summary_log, stored["logs"])
            self.assertEqual(stored["total_steps"], 3)

    def test_real_absorbed_wait_uses_its_readiness_verification_in_the_summary(self):
        for criterion, status in (("Editor ready", "PASS"), ("", "NOT VERIFIED")):
            with self.subTest(criterion=criterion):
                steps = [step(1, [1]), step(2, [2], "wait", expected_outcome=criterion)]
                ctx = ExecutionContext(task="Open editor", max_iterations=1, max_retries=1, mode="test")
                notify = AsyncMock()
                replay = ReplayEngine(
                    client=object(), model="test", cost_input_per_m=0, cost_output_per_m=0,
                    executor=SimpleNamespace(execute=AsyncMock(return_value={
                        "success": True, "action_type": "click", "detail": "Click",
                    })), notify_fn=notify, is_cancelled_fn=lambda: False,
                    capture_screenshot=AsyncMock(return_value="screen"),
                    verification_delay_seconds=0,
                )
                replay.try_replay_cached = AsyncMock(return_value=steps)
                replay.verify_step_with_ai = AsyncMock(return_value={
                    "success": True, "reply": "YES: Editor ready", "input_tokens": 1,
                    "output_tokens": 1, "cost_usd": 0,
                })
                with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
                    early, result = asyncio.run(run_cache_phase(ctx, notify, replay, CostTracker()))
                self.assertTrue(early)
                self.assertTrue(result["success"])
                replay.executor.execute.assert_awaited_once()
                replay.verify_step_with_ai.assert_awaited_once()
                text = next(call.args[1]["text"] for call in notify.await_args_list
                            if call.args[0] == "assistant_output")
                row = next(line for line in text.splitlines() if line.startswith("| 2 |"))
                self.assertTrue(row.endswith(f"| {status} |"), row)
                if criterion:
                    self.assertIn(criterion, replay.verify_step_with_ai.await_args.kwargs["expected_outcome"])

    def test_failed_or_cancelled_replay_does_not_emit_a_premature_final_summary(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                ctx = ExecutionContext(task="case", max_iterations=1, max_retries=1, mode="test")
                notify = AsyncMock()
                replay = SimpleNamespace(
                    try_replay_cached=AsyncMock(return_value=[step(1, [1])]),
                    replay_steps=AsyncMock(return_value={
                        "ok": False, "failed_at": 0, "screenshot_b64": "screen",
                        "completed_steps": [], "cancelled": cancelled,
                    }),
                )
                early, _ = asyncio.run(run_cache_phase(ctx, notify, replay, CostTracker()))
                self.assertEqual(early, cancelled)
                self.assertFalse(any(call.args[0] == "assistant_output" for call in notify.await_args_list))


if __name__ == "__main__":
    unittest.main()
