import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.agent import task_memory
from backend.agent.cost_tracker import CostTracker
from backend.agent.replay import ReplayEngine


class CaseIdentityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(task_memory, "MEMORY_FILE", str(Path(directory) / "memory.json")))
        self.description = "Open settings and verify the application language is English"
        self.steps = [{"step_index": 1, "action_raw": {"type": "click", "x": 10, "y": 20}}]
        self.notify = AsyncMock()
        self.create = AsyncMock(return_value=SimpleNamespace(output_text="YES", usage=None))
        self.engine = ReplayEngine(
            client=SimpleNamespace(responses=SimpleNamespace(create=self.create)),
            model="test", cost_input_per_m=2, cost_output_per_m=4,
            executor=object(), notify_fn=self.notify, is_cancelled_fn=lambda: False,
        )

    def save(self, case_id="", team="shared", description=None):
        return task_memory.save_replay_task(
            description or self.description, "", self.steps, team, case_id,
        )

    async def test_exact_id_takes_priority_over_description_without_identity_ai_call(self):
        saved = self.save("TC-1")
        self.save("TC-2", description="Entirely different task")
        steps = await self.engine.try_replay_cached("Entirely different task", test_case_id=" TC-1 ")
        self.assertEqual(steps, saved["steps"])
        self.create.assert_not_awaited()
        self.assertEqual(self.notify.await_args.args[0], "cached_hit")

    async def test_id_is_team_scoped(self):
        self.save("TC-1", "team-a")
        steps = await self.engine.try_replay_cached("Entirely different task", "team-b", "TC-1")
        self.assertIsNone(steps)
        self.create.assert_not_awaited()

    async def test_blank_and_unknown_ids_require_ai_confirmation(self):
        saved = self.save("TC-1")
        for case_id in ("", "TC-unknown"):
            with self.subTest(case_id=case_id):
                self.create.reset_mock()
                steps = await self.engine.try_replay_cached(self.description, test_case_id=case_id)
                self.assertEqual(steps, saved["steps"])
                self.create.assert_awaited_once()
                self.assertIn(self.description, self.create.await_args.kwargs["input"])

    async def test_ai_rejects_similar_case_with_different_required_value(self):
        self.save()
        self.create.return_value.output_text = "NO"
        result = await self.engine.try_replay_cached(self.description.replace("English", "French"))
        self.assertIsNone(result)
        self.create.assert_awaited_once()
        self.assertFalse(any(call.args[0] == "cached_hit" for call in self.notify.await_args_list))

    async def test_ai_uncertain_or_unreadable_reply_cannot_enable_replay(self):
        self.save()
        for reply in ("", "MAYBE", "YES, except use a different language"):
            with self.subTest(reply=reply):
                self.create.return_value.output_text = reply
                self.assertIsNone(await self.engine.try_replay_cached(self.description))

    async def test_api_failure_is_visible_and_does_not_enable_replay(self):
        self.save()
        self.create.side_effect = TimeoutError("verification timed out")
        self.assertIsNone(await self.engine.try_replay_cached(self.description))
        self.assertIn("failed", self.notify.await_args.args[1]["messages"][0])

    async def test_below_threshold_does_not_call_ai(self):
        self.save()
        self.assertIsNone(await self.engine.try_replay_cached("Delete a folder"))
        self.create.assert_not_awaited()

    async def test_matching_usage_includes_rejected_candidates(self):
        self.save()
        self.create.return_value = SimpleNamespace(
            output=[SimpleNamespace(content=[SimpleNamespace(text="NO")])],
            usage=SimpleNamespace(input_tokens=100, output_tokens=10),
        )
        tracker = CostTracker()
        self.assertIsNone(await self.engine.try_replay_cached(self.description, cost_tracker=tracker))
        tracker.add_analysis({"input_tokens": 5, "output_tokens": 2, "cost_usd": 0.000018})
        self.assertEqual(tracker.cost_details["totals"]["input_tokens"], 105)
        self.assertAlmostEqual(tracker.total_cost_usd, 0.000258)

    async def test_legacy_candidate_can_be_confirmed_with_nested_response_text(self):
        saved = self.save()
        self.create.return_value = SimpleNamespace(
            output=[SimpleNamespace(content=[SimpleNamespace(text="YES")])], usage=None,
        )
        self.assertEqual(await self.engine.try_replay_cached(self.description), saved["steps"])

    def test_same_id_updates_existing_case_even_with_changed_description(self):
        original = self.save("TC-1")
        updated = self.save("TC-1", description="Open advanced settings")
        self.assertEqual(updated["task_id"], original["task_id"])
        self.assertEqual(updated["task_description"], "Open advanced settings")
        self.assertEqual(len(task_memory.list_all_tasks()), 1)

    def test_distinct_ids_do_not_overwrite_identical_descriptions(self):
        records = [self.save(case_id) for case_id in ("TC-1", "TC-2", "tc-1")]
        self.assertEqual(len({record["task_id"] for record in records}), 3)
        self.assertEqual(len(task_memory.list_all_tasks()), 3)
        for record in records:
            matched = task_memory.find_matching_task("", test_case_id=record["test_case_id"])
            self.assertEqual(matched["task_id"], record["task_id"])

    def test_manual_and_legacy_cases_can_be_saved_with_optional_id(self):
        manual = task_memory.create_manual_test_case(self.description, "shared")
        saved = self.save("TC-1")
        self.assertEqual(saved["task_id"], manual["task_id"])
        self.assertEqual(task_memory.list_all_tasks()[0]["test_case_id"], "TC-1")
        self.save()
        self.assertEqual(len(task_memory.list_all_tasks()), 1)
        self.assertEqual(task_memory.list_all_tasks()[0]["test_case_id"], "TC-1")


if __name__ == "__main__":
    unittest.main()
