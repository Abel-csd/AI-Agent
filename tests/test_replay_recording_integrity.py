"""Recording evidence regressions; all API, executor and screenshot IO is mocked."""

import asyncio
import json
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.agent.cost_tracker import CostTracker
from backend.agent.execution_context import ExecutionContext
from backend.agent.phase_cache import run_cache_phase
from backend.agent.phase_planning import build_task_context
from backend.agent.prompt.verify import step_verify_prompt
from backend.agent.replay import ReplayEngine
from backend.agent.replay_progress import (
    can_save_recording, finalize_recovered_recording, recording_metadata, unresolved_executions,
)
from backend.agent.task_memory import coalesce_replay_steps


def step(index=1, raw=None, **fields):
    raw = raw if raw is not None else {"type": "click", "x": index, "y": 20}
    return {
        "replay_index": index, "test_step_indices": [2],
        "action_type": raw["type"], "action_raw": raw,
        "purpose": f"Checkpoint {index}", **fields,
    }


def response(reply="YES: editor ready"):
    return SimpleNamespace(
        usage=SimpleNamespace(input_tokens=11, output_tokens=7),
        output=[SimpleNamespace(type="text", text=reply)],
    )


def context(task="Create a project using the default name"):
    return ExecutionContext(
        task=task, optimized_task="1. Launch.\n2. Create a project.",
        max_iterations=10, max_retries=1, mode="test", team_id="team-test",
    )


class RecordingPromptTests(unittest.TestCase):
    # These assert prompt construction, not a model's semantic compliance.
    def test_default_names_are_incidental_only_when_user_task_allows_them(self):
        task = "Create a console project using its default name and location."
        prompt = step_verify_prompt(
            "Click Create", "Open ConsoleApp5", "ConsoleApp5 editor is ready", task,
        )
        self.assertIn(f"Original user task (requirements, not evidence):\n{task}\n", prompt)
        self.assertIn("Required observable outcome: ConsoleApp5 editor is ready", prompt)
        self.assertIn("If the original task allows default project names", prompt)
        self.assertIn("ConsoleApp6 instead of historical ConsoleApp5 is NOT a failure", prompt)
        self.assertIn("CURRENT screenshot", prompt)
        self.assertIn("They are NOT evidence of success", prompt)

    def test_explicit_constraints_are_not_rewritten_or_relaxed(self):
        constraints = [
            "Name the project ExactlyThis", r"Use path C:\Work\ExactProject",
            'Insert code Console.WriteLine("Exact value");',
            'Search literal "a.b[0]"', r"Search regex ^item\d+$",
            "Enable Match case and Whole word", "Require exactly two results",
        ]
        task = "\n".join(constraints)
        prompt = step_verify_prompt("Click Create", "Open ConsoleApp5", "Editor ready", task)
        self.assertIn(f"Original user task (requirements, not evidence):\n{task}\n\n", prompt)
        for constraint in constraints:
            with self.subTest(constraint=constraint):
                self.assertIn(constraint, prompt)
        self.assertIn("preserve exact names/paths explicitly required by the user", prompt)
        self.assertIn("never relax requested code, literal search text, regex, options or result semantics", prompt)

    def test_missing_task_context_does_not_authorize_default_value_relaxation(self):
        prompt = step_verify_prompt("Click Create", expected_outcome="ConsoleApp5 ready")
        self.assertNotIn("Original user task (requirements, not evidence):", prompt)
        self.assertIn("Without task context, do not assume a value is incidental", prompt)


class RecordingMetadataTests(unittest.TestCase):
    def test_only_attempted_unverified_receipts_are_unresolved(self):
        entries = [
            {"actions": [{"status": "succeeded"}], "execution_status": "succeeded",
             "verification_status": status}
            for status in ("passed", "skipped", "pending", "failed", "not_run", None)
        ]
        entries.append({"actions": [], "verification_status": "pending"})
        self.assertEqual(unresolved_executions(entries), entries[2:6])
        self.assertFalse(can_save_recording(recording_metadata(entries)))
        self.assertTrue(can_save_recording(recording_metadata(entries[:2])))
        self.assertTrue(can_save_recording(recording_metadata([])))

    def test_save_decision_requires_metadata_and_rechecks_receipts(self):
        receipt = {"actions": [{"status": "succeeded"}], "verification_status": "failed"}
        for metadata in (None, {}, {"save_eligible": False}, {"save_eligible": 1},
                         {"save_eligible": True, "execution_log": [{
                             "actions": [{"status": "succeeded"}], "verification_status": "passed",
                         }]},
                         {"save_eligible": True, "execution_log": [receipt]}):
            with self.subTest(metadata=metadata):
                self.assertFalse(can_save_recording(metadata))


class ReplayRecordingIntegrityTests(unittest.IsolatedAsyncioTestCase):
    async def recovered_context(self, *, verdict="PASS", absorbed_wait=False):
        replay = self.make_replay()
        ctx = context()
        self.create.side_effect = [response(), response("NO: editor still loading")]
        steps = [
            step(purpose="Open creation dialog"),
            step(2, purpose="Create project", expected_outcome="Editor is ready"),
        ]
        if absorbed_wait:
            steps.append(step(3, raw={"type": "wait"}, expected_outcome="Editor is ready"))
        steps.append(step(4, purpose="UNATTEMPTED_SENTINEL"))
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            await self.run_cache(replay, ctx, steps)
        ctx.successful_steps.append({
            "step_index": 2, "action_type": "keypress",
            "action_raw": {"type": "keypress", "keys": ["ESC"]},
            "purpose": "Dismiss startup popup", "expected_outcome": "Editor is ready",
            "source_call_id": "recovery-call",
        })
        ctx.live_execution_log.append({
            "execution_status": "returned", "reported_call_result": {"success": True},
            "actions": [{"status": "succeeded", "action_raw": {"type": "keypress", "keys": ["ESC"]}}],
        })
        ctx.final_verdict = verdict
        ctx.last_verbal_output = {"text": "PASS: Editor is ready", "reasoning": []}
        return ctx

    async def test_successful_recovery_keeps_complete_actions_and_verifies_only_final_state(self):
        ctx = await self.recovered_context(absorbed_wait=True)
        before = deepcopy(ctx.replay_execution_log)
        finalize_recovered_recording(ctx)
        saved = coalesce_replay_steps(ctx.successful_steps, ctx.optimized_task)
        self.assertEqual(len(saved), 2)
        recovery = saved[1]
        self.assertEqual(recovery["action_raw"]["actions"], [
            {"type": "click", "x": 2, "y": 20},
            {"type": "wait", "ms": 5000},
            {"type": "keypress", "keys": ["ESC"]},
        ])
        self.assertEqual(len(recovery["recovery_steps"]), 3)
        self.assertEqual(recovery["recovery_steps"][-1]["source_call_id"], "recovery-call")
        self.assertNotIn("source_call_id", recovery)
        self.assertNotIn("UNATTEMPTED_SENTINEL", json.dumps(saved))
        self.assertEqual(coalesce_replay_steps(saved, ctx.optimized_task), saved)
        self.assertEqual(ctx.replay_execution_log[-1]["verification_status"], "failed")
        self.assertEqual(ctx.replay_execution_log[-1]["actions"], before[-1]["actions"])
        metadata = recording_metadata(ctx.replay_execution_log, live_execution_log=ctx.live_execution_log)
        self.assertTrue(can_save_recording(metadata))
        self.assertEqual(metadata["reason"], "")
        # A claimed recovery without the original action must still be rejected.
        metadata["execution_log"][-1]["recovery_checkpoint"]["action_raw"]["actions"].pop(0)
        self.assertFalse(can_save_recording(metadata))

        replay = self.make_replay()
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            result = await replay.replay_steps(saved, task_description=ctx.task)
        self.assertTrue(result["ok"])
        self.assertEqual(self.execute.await_count, 4)
        self.assertEqual(self.create.await_count, 2)
        final_prompt = self.create.await_args_list[-1].kwargs["input"][0]["content"][0]["text"]
        self.assertIn("Required observable outcome: Editor is ready", final_prompt)
        self.assertTrue(can_save_recording(result["replay_recording"]))

    async def test_unsuccessful_or_incomplete_recovery_does_not_change_recording(self):
        for scenario in ("FAIL", "BLOCKED", None, "partial_replay", "failed_live", "uncertain_live"):
            with self.subTest(scenario=scenario):
                ctx = await self.recovered_context(verdict=scenario if scenario in {"FAIL", "BLOCKED", None} else "PASS")
                if scenario == "partial_replay":
                    ctx.replay_execution_log[-1]["execution_status"] = "failed"
                    ctx.replay_execution_log[-1]["actions"][-1]["status"] = "failed"
                elif scenario == "failed_live":
                    ctx.live_execution_log[-1]["reported_call_result"]["success"] = False
                elif scenario == "uncertain_live":
                    ctx.live_execution_log[-1]["actions"][-1]["status"] = "uncertain"
                before = deepcopy(ctx.successful_steps)
                finalize_recovered_recording(ctx)
                self.assertEqual(ctx.successful_steps, before)
                metadata = recording_metadata(ctx.replay_execution_log, live_execution_log=ctx.live_execution_log)
                self.assertFalse(can_save_recording(metadata))

    async def test_recovery_without_further_actions_keeps_original_attempt(self):
        ctx = await self.recovered_context(verdict="COMPLETE")
        ctx.successful_steps.pop()
        ctx.live_execution_log.clear()
        finalize_recovered_recording(ctx)
        self.assertEqual(ctx.successful_steps[-1]["action_raw"]["actions"], [
            {"type": "click", "x": 2, "y": 20},
        ])
        self.assertTrue(can_save_recording(recording_metadata(ctx.replay_execution_log)))

    async def test_forced_cancellation_preserves_paid_replay_cost_before_replay_returns(self):
        replay = self.make_replay()
        tracker = CostTracker()

        async def interrupt(message_type, data):
            if message_type == "usage_update":
                raise asyncio.CancelledError()

        self.notify.side_effect = interrupt
        replay.try_replay_cached = AsyncMock(return_value=[step(), step(2)])
        with self.assertRaises(asyncio.CancelledError):
            await run_cache_phase(context(), self.notify, replay, tracker)
        self.assertEqual(tracker.replay_input_tokens, 11)
        self.assertEqual(tracker.replay_output_tokens, 7)
        self.assertAlmostEqual(tracker.total_cost_usd, 0.000043)
        self.assertEqual(tracker.cost_details["totals"]["input_tokens"], 11)
        self.create.assert_awaited_once()

    def make_replay(self):
        self.cancelled = False
        self.create = AsyncMock(return_value=response())
        self.execute = AsyncMock(side_effect=lambda action: {
            "success": True, "action_type": action.type, "detail": "Action performed",
        })
        self.capture = AsyncMock(return_value="mock-current-screen")
        self.notify = AsyncMock()
        return ReplayEngine(
            client=SimpleNamespace(responses=SimpleNamespace(create=self.create)),
            model="mock-model", cost_input_per_m=2, cost_output_per_m=3,
            executor=SimpleNamespace(execute=self.execute), notify_fn=self.notify,
            is_cancelled_fn=lambda: self.cancelled, capture_screenshot=self.capture,
            verification_attempts=1, verification_delay_seconds=0,
        )

    async def run_cache(self, replay, ctx, steps):
        tracker = CostTracker()
        with patch("backend.agent.replay.find_matching_task", return_value={
            "task_description": "Historical cached task, NOT the current user request",
            "steps": steps, "match_score": 1.0, "match_by": "id",
        }) as lookup:
            result = await run_cache_phase(ctx, self.notify, replay, tracker)
        lookup.assert_called_once_with(ctx.task, ctx.team_id, ctx.test_case_id)
        return result, tracker

    def assert_ineligible(self, log):
        metadata = recording_metadata(log)
        self.assertFalse(metadata["save_eligible"])
        self.assertTrue(metadata["reason"])
        self.assertEqual(metadata["execution_log"], log)
        self.assertFalse(can_save_recording(metadata))

    async def test_raw_user_task_reaches_actual_cache_replay_verification_prompt(self):
        replay = self.make_replay()
        ctx = context('  Name the project ExactName.\nSearch literal "a.b[0]"; keep case.  ')
        cached = step(purpose="Open ConsoleApp5", expected_outcome="ConsoleApp5 editor ready",
                      observed_outcome="HISTORICAL_SUCCESS_SENTINEL")
        (early_exit, result), _ = await self.run_cache(replay, ctx, [cached])
        self.assertTrue(early_exit)
        self.assertTrue(result["success"])
        self.execute.assert_awaited_once()
        self.create.assert_awaited_once()
        content = self.create.await_args.kwargs["input"][0]["content"]
        prompt = content[0]["text"]
        self.assertIn(f"Original user task (requirements, not evidence):\n{ctx.task}\n\n", prompt)
        self.assertNotIn(ctx.optimized_task, prompt)
        self.assertNotIn("Historical cached task", prompt)
        self.assertNotIn("HISTORICAL_SUCCESS_SENTINEL", prompt)
        self.assertIn("Required observable outcome: ConsoleApp5 editor ready", prompt)
        self.assertEqual(content[1]["image_url"], "data:image/png;base64,mock-current-screen")
        self.assertEqual(len(ctx.replay_execution_log), 1)
        self.assertEqual(ctx.replay_execution_log[0]["verification_status"], "passed")

    async def test_verification_failure_retains_execution_but_not_completed_step(self):
        replay = self.make_replay()
        replay.verification_attempts = 2
        self.create.return_value = response("NO: editor not ready")
        steps = [step(), step(2)]
        before = deepcopy(steps)
        log = []
        result = await replay.replay_steps(steps, execution_log=log)
        self.assertFalse(result["ok"])
        self.assertEqual(result["failed_at"], 0)
        self.assertEqual(result["completed_steps"], [])
        self.assertEqual(len(log), 1)
        self.assertEqual(log[0]["execution_status"], "succeeded")
        self.assertEqual(log[0]["actions"][0]["status"], "succeeded")
        self.assertEqual(log[0]["verification_status"], "failed")
        self.assertEqual(log[0]["verification_attempts"], 2)
        self.assertEqual(log[0]["verification_reply"], "NO: editor not ready")
        self.execute.assert_awaited_once()
        self.assertEqual(self.create.await_count, 2)
        self.assertEqual(result["replay_recording"], recording_metadata(log))
        self.assert_ineligible(log)
        self.assertEqual(steps, before)

    async def test_partial_batch_failure_records_only_attempted_prefix(self):
        replay = self.make_replay()
        actions = [{"type": "click", "x": x, "y": 20} for x in (10, 30, 50)]
        self.execute.side_effect = [
            {"success": True, "action_type": "click", "detail": "Opened"},
            {"success": False, "action_type": "click", "detail": "Failed"},
        ]
        log = []
        result = await replay.replay_steps(
            [step(raw={"type": "batch", "actions": actions}), step(2)], execution_log=log,
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["completed_steps"], [])
        self.assertEqual(len(log), 1)
        self.assertEqual(log[0]["actions"], [
            {"action_index": 1, "action_raw": actions[0], "status": "succeeded"},
            {"action_index": 2, "action_raw": actions[1], "status": "failed"},
        ])
        self.assertEqual([vars(call.args[0]) for call in self.execute.await_args_list], actions[:2])
        self.assertEqual(log[0]["execution_status"], "failed")
        self.assertEqual(log[0]["verification_status"], "not_run")
        self.create.assert_not_awaited()
        self.assert_ineligible(log)
        actions[0]["x"] = 999
        self.assertEqual(log[0]["actions"][0]["action_raw"]["x"], 10)

    async def test_executor_exception_retains_receipt_written_before_await(self):
        await self.check_interrupted_execution(RuntimeError("executor disconnected"))

    async def test_forced_cancelled_error_retains_receipt_written_before_await(self):
        await self.check_interrupted_execution(asyncio.CancelledError())

    async def check_interrupted_execution(self, error):
        replay = self.make_replay()
        ctx = context()
        actions = [{"type": "click", "x": x, "y": 20} for x in (10, 30, 50)]

        async def execute(action):
            receipt = ctx.replay_execution_log[0]["actions"][-1]
            self.assertEqual(receipt["status"], "attempted")
            self.assertEqual(receipt["action_raw"], vars(action))
            if action.x == 30:
                raise error
            return {"success": True, "action_type": "click", "detail": "Opened"}

        self.execute.side_effect = execute
        with self.assertRaises(type(error)):
            await self.run_cache(replay, ctx, [step(raw={"type": "batch", "actions": actions})])
        self.assertEqual(len(ctx.replay_execution_log), 1)
        entry = ctx.replay_execution_log[0]
        self.assertEqual([r["action_raw"] for r in entry["actions"]], actions[:2])
        self.assertEqual([r["status"] for r in entry["actions"]], ["succeeded", "uncertain"])
        self.assertEqual(entry["execution_status"], "interrupted")
        self.assertEqual(entry["verification_status"], "pending")
        self.assertEqual(ctx.successful_steps, [])
        self.assertEqual(self.execute.await_count, 2)
        self.create.assert_not_awaited()
        self.assert_ineligible(ctx.replay_execution_log)

    async def test_cancellation_after_paid_verification_accounts_and_marks_result(self):
        for passed in (True, False):
            with self.subTest(passed=passed):
                replay = self.make_replay()

                async def paid_response(**kwargs):
                    self.cancelled = True
                    return response("YES: ready" if passed else "NO: not ready")

                self.create.side_effect = paid_response
                steps = [step(), step(2)]
                log = []
                result = await replay.replay_steps(steps, execution_log=log)
                self.assertFalse(result["ok"])
                self.assertTrue(result["cancelled"])
                self.assertEqual(result["failed_at"], 0)
                self.assertEqual(result["total_input_tokens"], 11)
                self.assertEqual(result["total_output_tokens"], 7)
                self.assertAlmostEqual(result["total_cost_usd"], 0.000043)
                self.assertEqual(result["completed_steps"], steps[:1] if passed else [])
                self.assertEqual(len(log), 1)
                self.assertEqual(log[0]["verification_status"], "passed" if passed else "failed")
                self.assertEqual(log[0]["verification_attempts"], 1)
                self.assertEqual(can_save_recording(result["replay_recording"]), passed)
                self.execute.assert_awaited_once()
                self.create.assert_awaited_once()

    async def test_paid_verification_cancellation_exits_cache_without_recovery(self):
        replay = self.make_replay()
        ctx = context()

        async def paid_response(**kwargs):
            self.cancelled = True
            return response("NO: still loading")

        self.create.side_effect = paid_response
        (early_exit, result), tracker = await self.run_cache(replay, ctx, [step(), step(2)])
        self.assertTrue(early_exit)
        self.assertFalse(result["success"])
        self.assertEqual(result["message"], "Task cancelled")
        self.assertEqual(result["steps"], [])
        self.assertEqual(tracker.replay_input_tokens, 11)
        self.assertEqual(tracker.replay_output_tokens, 7)
        self.assertAlmostEqual(tracker.replay_cost_usd, 0.000043)
        statuses = [c.args[1]["status"] for c in self.notify.await_args_list if c.args[0] == "status"]
        self.assertIn("cancelled", statuses)
        self.assertNotIn("replay_failed_fallback", statuses)
        self.assert_ineligible(ctx.replay_execution_log)

    async def test_cancellation_during_final_legacy_wait_is_not_cache_success(self):
        replay = self.make_replay()
        ctx = context()

        async def execute(action):
            self.cancelled = True
            return {"success": True, "action_type": action.type, "detail": "Wait finished"}

        self.execute.side_effect = execute
        steps = [step(raw={"type": "wait"})]
        (early_exit, result), _ = await self.run_cache(replay, ctx, steps)
        self.assertTrue(early_exit)
        self.assertFalse(result["success"])
        self.assertEqual(result["message"], "Task cancelled")
        self.assertEqual(ctx.replay_execution_log[0]["verification_status"], "skipped")
        self.assertEqual(ctx.replay_execution_log[0]["actions"][0]["status"], "succeeded")
        self.create.assert_not_awaited()

    async def test_verified_action_and_legacy_wait_remain_eligible(self):
        replay = self.make_replay()
        steps = [step(), step(2, raw={"type": "wait"})]
        log = []
        with patch("backend.agent.replay.asyncio.sleep", new=AsyncMock()):
            result = await replay.replay_steps(steps, execution_log=log)
        self.assertTrue(result["ok"])
        self.assertFalse(result["cancelled"])
        self.assertIsNone(result["failed_at"])
        self.assertEqual(result["completed_steps"], steps)
        self.assertEqual([entry["verification_status"] for entry in log], ["passed"])
        self.assertEqual(log[0]["absorbed_wait"]["execution_status"], "succeeded")
        self.assertEqual(log[0]["absorbed_wait"]["duration_seconds"], 5.0)
        self.assertEqual(log[0]["absorbed_wait"]["replay_index"], 2)
        self.assertEqual(unresolved_executions(log), [])
        self.assertTrue(can_save_recording(result["replay_recording"]))
        self.assertEqual(result["replay_recording"]["reason"], "")
        self.create.assert_awaited_once()
        self.execute.assert_awaited_once()

    async def test_recovery_context_includes_receipts_not_whole_test_completion(self):
        replay = self.make_replay()
        ctx = context("Create ExactlyThis; search literal café.")
        self.create.side_effect = [response(), response("NO: project editor missing")]
        steps = [
            step(purpose="Open creation dialog"),
            step(2, raw={"type": "type", "text": "café"}, purpose="Create project",
                 expected_outcome="Project editor is visible"),
            step(3, purpose="UNATTEMPTED_SENTINEL"),
        ]
        (early_exit, result), _ = await self.run_cache(replay, ctx, steps)
        self.assertFalse(early_exit)
        self.assertIsNone(result)
        self.assertEqual(ctx.successful_steps, steps[:1])
        self.assertEqual(ctx.resume_completed_steps, steps[:1])
        self.assertEqual(ctx.iteration_offset, 1)
        self.assertEqual(ctx.resume_failed_step, steps[1])
        self.assertEqual(ctx.resume_screenshot_b64, "mock-current-screen")
        prompt, logs = build_task_context(ctx)
        self.assertIn(f"Original user requirements: {ctx.task}", prompt)
        self.assertIn("accepted (NOT whole test steps)", prompt)
        self.assertIn("Replay checkpoint 1 (part of test step(s) [2])", prompt)
        self.assertIn("required observable outcome: Project editor is visible", prompt)
        receipts = prompt.split("(runtime receipts):\n", 1)[1].split("\n", 1)[0]
        self.assertEqual(json.loads(receipts), [ctx.replay_execution_log[1]])
        self.assertIn("café", receipts)
        self.assertNotIn("UNATTEMPTED_SENTINEL", prompt)
        self.assertIn("Actions absent from these receipts were not attempted", prompt)
        self.assertIn("A failed or uncertain attempt may also have changed the screen", prompt)
        self.assertIn("Do not blindly repeat state-changing actions", prompt)
        self.assertIn("Do not skip prerequisites", prompt)
        self.assertIn("Repair missing prerequisites", prompt)
        self.assertNotRegex(prompt.lower(), r"(?:all |the )?previous test steps (?:are |were )?(?:complete|completed)")
        self.assertIn("Unverified/uncertain execution checkpoints: 1", "\n".join(logs))
        self.assert_ineligible(ctx.replay_execution_log)


if __name__ == "__main__":
    unittest.main()