import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.agent.cost_tracker import CostTracker
from backend.agent.execution_context import ExecutionContext
from backend.agent.phase_analysis import _call_analysis_api
from backend.agent.phase_execution import run_execution_phase
from backend.agent.phase_planning import run_planning_phase
from backend.agent.replay import ReplayEngine
from backend.agent.step_progress import numbered_steps, step_source_map
from backend.agent.task_memory import coalesce_replay_steps
from backend.api.websocket import _report_log_entries


class StepProgressTests(unittest.IsolatedAsyncioTestCase):
    def test_original_numbering_accepts_no_space_and_preserves_continuations(self):
        self.assertEqual(numbered_steps('1.Open VS\nExpect: Ready\n2. Create a project'), {
            1: 'Open VS\nExpect: Ready', 2: 'Create a project',
        })
        self.assertEqual(step_source_map('Open VS', 'Open VS'), {1: [1]})

    def test_source_map_ignores_invalid_sources_and_keeps_exact_matches(self):
        original = '1. Open VS\n2. Create and verify project'
        optimized = '1. Open VS\n2. Create project\n3. Verify project'
        raw = '---STEP SOURCE MAP---\n{"1": [999], "2": [2], "3": [true], "99": [1]}\n---END STEP SOURCE MAP---'
        self.assertEqual(step_source_map(original, optimized, raw), {1: [1], 2: [2]})
        self.assertEqual(step_source_map(original, optimized, '---STEP SOURCE MAP---bad---END STEP SOURCE MAP---'), {1: [1]})

    async def test_analysis_keeps_source_map_outside_executable_steps(self):
        original = '1. Open and verify VS'
        optimized = '1. Open VS\n2. Verify VS'
        text = f'---OPTIMIZED TEST CASE---\n{optimized}\n---END---\n---STEP SOURCE MAP---\n{{"1": [1], "2": [1]}}\n---END STEP SOURCE MAP---'
        client = SimpleNamespace(responses=SimpleNamespace(create=AsyncMock(return_value=SimpleNamespace(
            output=[SimpleNamespace(type='text', text=text)], usage=None,
        ))))
        result = await _call_analysis_api(client, original, 'test', 0, 0)
        self.assertEqual(result['optimized_task'], optimized)
        self.assertEqual(result['step_source_map'], {1: [1], 2: [1]})

    async def test_progress_precedes_response_and_persists_original_indices(self):
        ctx = ExecutionContext(task='1. Open and verify VS', optimized_task='1. Open VS\n2. Verify VS',
                               step_source_map={1: [1], 2: [1]}, max_iterations=1, max_retries=1, mode='test')
        response = SimpleNamespace(id='response-1', status='completed', usage=None, output=[
            SimpleNamespace(type='text', text='CURRENT_STEP: 2\nFINAL_VERDICT: COMPLETE'),
        ])
        notify = AsyncMock()
        await run_execution_phase(ctx, notify, None, None, SimpleNamespace(), CostTracker(), response,
                                  lambda: False, AsyncMock())
        events = [call.args for call in notify.await_args_list]
        progress = next(data for kind, data in events if kind == 'test_step')
        self.assertEqual(progress['step_index'], 2)
        self.assertEqual(progress['step_description'], 'Verify VS')
        self.assertEqual(progress['original_step_indices'], [1])
        self.assertEqual(progress['iteration'], 1)
        self.assertLess(next(i for i, (kind, _) in enumerate(events) if kind == 'test_step'),
                        next(i for i, (kind, _) in enumerate(events) if kind == 'assistant_output'))
        entries = _report_log_entries({'type': 'test_step', 'data': progress})
        self.assertEqual(entries[0]['type'], 'test_step')
        self.assertEqual(entries[0]['original_step_indices'], [1])
        self.assertEqual(ctx.final_verdict, 'COMPLETE')

    async def test_initial_screenshot_is_under_the_resumed_test_step(self):
        ctx = ExecutionContext(task='1. Open\n2. Verify', optimized_task='1. Open\n5. Verify',
                               step_source_map={1: [1], 5: [2]}, max_iterations=1, max_retries=1, mode='test',
                               resume_failed_step={'test_step_indices': [5]})
        notify = AsyncMock()
        strategy = SimpleNamespace(client=None, model='test', mode_label='Test', tool_definitions=[],
                                   system_instructions='Test', reasoning_param={})
        with patch('backend.agent.phase_planning.create_response', new=AsyncMock(return_value=SimpleNamespace(id='test'))):
            await run_planning_phase(ctx, notify, strategy, AsyncMock(return_value='screenshot'))
        self.assertEqual(notify.await_args_list[0].args, ('test_step', {
            'step_index': 5, 'step_description': 'Verify', 'original_step_indices': [2], 'iteration': 1,
        }))
        self.assertEqual(notify.await_args_list[1].args[0], 'screenshot')

    async def test_replay_uses_test_number_not_checkpoint_number(self):
        notify = AsyncMock()
        engine = ReplayEngine(client=None, model='test', cost_input_per_m=0, cost_output_per_m=0,
                              executor=None, notify_fn=notify, is_cancelled_fn=lambda: True)
        await engine.replay_steps([{
            'replay_index': 12, 'test_step_indices': [3], 'test_step_description': 'Verify VS',
            'original_step_indices': [2], 'action_type': 'click',
            'action_raw': {'type': 'click', 'x': 1, 'y': 2},
        }])
        progress = next(call.args[1] for call in notify.await_args_list if call.args[0] == 'test_step')
        self.assertEqual(progress['step_index'], 3)
        self.assertEqual(progress['original_step_indices'], [2])

    def test_replay_normalization_retains_source_number_metadata(self):
        normalized = coalesce_replay_steps([{
            'step_index': 2, 'original_step_indices': [1], 'test_step_description': 'Verify VS',
            'action_type': 'click', 'action_raw': {'type': 'click', 'x': 1, 'y': 2},
        }])
        self.assertEqual(normalized[0]['original_step_indices'], [1])
        self.assertEqual(coalesce_replay_steps(normalized)[0]['original_step_indices'], [1])


if __name__ == '__main__':
    unittest.main()
