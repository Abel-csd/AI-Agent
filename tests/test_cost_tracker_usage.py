import asyncio
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

from backend.agent.cost_tracker import CostTracker
from backend.agent.phase_analysis import _call_analysis_api


class CostTrackerUsageTests(unittest.TestCase):
    def test_cached_usage_extraction_handles_objects_dicts_missing_and_bounds(self):
        for details, expected in [
            (SimpleNamespace(cached_tokens=60), 60),
            ({"cached_tokens": 60}, 60),
            (None, 0),
            ({"cached_tokens": 200}, 100),
            ({"cached_tokens": -1}, 0),
        ]:
            with self.subTest(details=details):
                for usage in [
                    SimpleNamespace(input_tokens=100, input_tokens_details=details),
                    {"input_tokens": 100, "input_tokens_details": details},
                ]:
                    self.assertEqual(CostTracker.extract_cached_input_tokens(usage), expected)

    def test_analysis_preserves_cached_tokens(self):
        client = SimpleNamespace(responses=SimpleNamespace(create=AsyncMock(return_value=SimpleNamespace(
            usage=SimpleNamespace(input_tokens=100, output_tokens=10,
                                  input_tokens_details=SimpleNamespace(cached_tokens=60)),
            output=[],
        ))))
        result = asyncio.run(_call_analysis_api(client, "Task", "model", 1, 2))
        self.assertEqual(result["cached_input_tokens"], 60)

    def test_preserves_raw_usage_pricing_and_normalized_cost(self):
        tracker = CostTracker()
        raw_usage = {
            "input_tokens": 100,
            "input_tokens_details": {
                "cached_tokens": 60,
                "cache_creation_tokens": 30,
            },
            "output_tokens": 10,
        }
        expected_raw_usage = deepcopy(raw_usage)

        tracker.add_execution_tokens(
            100,
            10,
            cost_input_per_m=10.0,
            cost_output_per_m=50.0,
            cached_input_tokens=60,
            cache_write_tokens=30,
            cost_cached_input_per_m=1.0,
            cost_cache_write_per_m=12.5,
            raw_usage=raw_usage,
            model="gpt-6-astra",
        )
        raw_usage["input_tokens"] = 999

        record = tracker.cost_details["execution_usage_records"][0]
        self.assertEqual(record["raw_usage"], expected_raw_usage)
        self.assertEqual(record["normalized_usage"]["regular_input_tokens"], 10)
        self.assertEqual(record["pricing_usd_per_million"]["cache_write"], 12.5)
        self.assertAlmostEqual(record["estimated_cost_usd"], 0.001035)
        self.assertEqual(tracker.cost_details["totals"]["input_tokens"], 100)
        self.assertEqual(tracker.cost_details["totals"]["cached_input_tokens"], 60)

    def test_grand_totals_include_analysis_usage(self):
        tracker = CostTracker()
        tracker.add_analysis({
            "input_tokens": 20,
            "output_tokens": 5,
            "cost_usd": 0.0001,
            "usage_record": {"raw_usage": {"input_tokens": 20}},
        })
        tracker.add_execution_tokens(100, 10, 1.0, 2.0)

        details = tracker.cost_details
        self.assertEqual(details["analysis_usage_record"]["raw_usage"]["input_tokens"], 20)
        self.assertEqual(details["totals"]["input_tokens"], 120)
        self.assertEqual(details["totals"]["output_tokens"], 15)
        self.assertAlmostEqual(details["totals"]["estimated_cost_usd"], 0.00022)

    def test_current_cost_event_reports_all_phases(self):
        tracker = CostTracker()
        tracker.add_replay({"total_cost_usd": 0.1, "total_input_tokens": 100, "total_output_tokens": 10, "total_cached_input_tokens": 60})
        tracker.add_analysis({"cost_usd": 0.2, "input_tokens": 200, "output_tokens": 20, "cached_input_tokens": 120})
        tracker.add_execution_tokens(1_000_000, 30, 0.3, 0, cached_input_tokens=500_000)
        events = []

        async def notify(message_type, data):
            events.append((message_type, data))

        asyncio.run(tracker.emit_current_cost(notify, phase="execution", action_index=2))

        self.assertEqual(events[0][0], "usage_update")
        self.assertAlmostEqual(events[0][1]["current_cost_usd"], 0.6)
        self.assertEqual(events[0][1]["action_index"], 2)
        self.assertEqual(events[0][1]["input_tokens"], 1_000_300)
        self.assertEqual(events[0][1]["output_tokens"], 60)
        self.assertEqual(events[0][1]["cached_input_tokens"], 500_180)


if __name__ == "__main__":
    unittest.main()