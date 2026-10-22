"""
Cost accumulation and reporting across all execution phases.

Centralises the cost formula (inp * rate / 1_000_000) so that pricing
changes only need to be made in one place, and provides a single
`emit_grand_total` method for the summary banner.
"""

import logging
from copy import deepcopy
from typing import Callable, Awaitable

logger = logging.getLogger(__name__)


class CostTracker:
    def __init__(self):
        # Replay phase
        self.replay_input_tokens: int = 0
        self.replay_output_tokens: int = 0
        self.replay_cached_input_tokens: int = 0
        self.replay_cost_usd: float = 0.0

        # Analysis phase
        self.analysis_input_tokens: int = 0
        self.analysis_output_tokens: int = 0
        self.analysis_cached_input_tokens: int = 0
        self.analysis_cost_usd: float = 0.0
        self.analysis_usage_record: dict | None = None

        # Main execution loop
        self.ai_total_input_tokens: int = 0
        self.ai_total_output_tokens: int = 0
        self.ai_total_cached_input_tokens: int = 0
        self.ai_total_cost_usd: float = 0.0
        self.execution_usage_records: list[dict] = []

    # ── Populate from phase results ──────────────────────────

    def add_replay(self, replay_result: dict) -> None:
        self.replay_input_tokens = replay_result.get("total_input_tokens", 0)
        self.replay_output_tokens = replay_result.get("total_output_tokens", 0)
        self.replay_cached_input_tokens = replay_result.get("total_cached_input_tokens", 0)
        self.replay_cost_usd = replay_result.get("total_cost_usd", 0.0)

    def add_analysis(self, analysis_result: dict) -> None:
        self.analysis_input_tokens = analysis_result.get("input_tokens", 0)
        self.analysis_output_tokens = analysis_result.get("output_tokens", 0)
        self.analysis_cached_input_tokens = analysis_result.get("cached_input_tokens", 0)
        self.analysis_cost_usd = analysis_result.get("cost_usd", 0.0)
        self.analysis_usage_record = deepcopy(analysis_result.get("usage_record"))

    # ── Single formula — all cost calculations must use this ────────

    @staticmethod
    def extract_cached_input_tokens(usage: object) -> int:
        if isinstance(usage, dict):
            inp = usage.get("input_tokens", 0) or 0
            details = usage.get("input_tokens_details")
        else:
            inp = getattr(usage, "input_tokens", 0) or 0
            details = getattr(usage, "input_tokens_details", None)
        cached = (details.get("cached_tokens", 0) if isinstance(details, dict)
                  else getattr(details, "cached_tokens", 0)) or 0
        return max(0, min(cached, inp))

    @staticmethod
    def compute_cost(inp: int, out: int, input_rate: float, output_rate: float) -> float:
        """Compute USD cost from token counts and per-million rates."""
        return inp * input_rate / 1_000_000 + out * output_rate / 1_000_000

    def add_execution_tokens(
        self,
        inp: int,
        out: int,
        cost_input_per_m: float,
        cost_output_per_m: float,
        cached_input_tokens: int = 0,
        cache_write_tokens: int = 0,
        cost_cached_input_per_m: float | None = None,
        cost_cache_write_per_m: float | None = None,
        raw_usage: dict | None = None,
        model: str | None = None,
    ) -> str:
        """
        Accumulate execution-loop token usage and return a formatted usage string
        suitable for embedding in log lines.
        """
        cached_input_tokens = max(0, min(cached_input_tokens, inp))
        cache_write_tokens = max(0, min(cache_write_tokens, inp - cached_input_tokens))
        regular_input_tokens = inp - cached_input_tokens - cache_write_tokens
        cached_rate = cost_input_per_m if cost_cached_input_per_m is None else cost_cached_input_per_m
        cache_write_rate = cost_input_per_m if cost_cache_write_per_m is None else cost_cache_write_per_m
        cost_regular_in = CostTracker.compute_cost(regular_input_tokens, 0, cost_input_per_m, 0)
        cost_cached_in = CostTracker.compute_cost(cached_input_tokens, 0, cached_rate, 0)
        cost_cache_write = CostTracker.compute_cost(cache_write_tokens, 0, cache_write_rate, 0)
        cost_in = cost_regular_in + cost_cached_in + cost_cache_write
        cost_out = CostTracker.compute_cost(0, out, 0, cost_output_per_m)
        cost_total = cost_in + cost_out
        self.ai_total_input_tokens += inp
        self.ai_total_output_tokens += out
        self.ai_total_cached_input_tokens += cached_input_tokens
        self.ai_total_cost_usd += cost_total
        self.execution_usage_records.append({
            "model": model,
            "raw_usage": deepcopy(raw_usage) if raw_usage is not None else None,
            "normalized_usage": {
                "input_tokens": inp,
                "regular_input_tokens": regular_input_tokens,
                "cached_input_tokens": cached_input_tokens,
                "cache_write_tokens": cache_write_tokens,
                "output_tokens": out,
            },
            "pricing_usd_per_million": {
                "input": cost_input_per_m,
                "cached_input": cached_rate,
                "cache_write": cache_write_rate,
                "output": cost_output_per_m,
            },
            "estimated_cost_usd": cost_total,
        })
        cache_detail = ""
        if cached_input_tokens or cache_write_tokens:
            cache_detail = (
                f" [regular={regular_input_tokens}, cached={cached_input_tokens}, "
                f"cache_write={cache_write_tokens}]"
            )
        return (
            f"  |  tokens: input={inp} (${cost_in:.6f}){cache_detail} "
            f"output={out} (${cost_out:.6f}) "
            f"total={inp + out} (${cost_total:.6f}) "
            f"[running total: ${self.total_cost_usd:.6f}]"
        )

    # ── Derived totals ───────────────────────────────────────

    @property
    def total_cost_usd(self) -> float:
        return self.replay_cost_usd + self.analysis_cost_usd + self.ai_total_cost_usd

    @property
    def total_cached_input_tokens(self) -> int:
        return self.replay_cached_input_tokens + self.analysis_cached_input_tokens + self.ai_total_cached_input_tokens

    @property
    def cost_details(self) -> dict:
        """Return the auditable inputs used for the estimated cost summary."""
        return {
            "currency": "USD",
            "is_estimate": True,
            "analysis_usage_record": deepcopy(self.analysis_usage_record),
            "execution_usage_records": deepcopy(self.execution_usage_records),
            "totals": {
                "input_tokens": (
                    self.replay_input_tokens
                    + self.analysis_input_tokens
                    + self.ai_total_input_tokens
                ),
                "output_tokens": (
                    self.replay_output_tokens
                    + self.analysis_output_tokens
                    + self.ai_total_output_tokens
                ),
                "estimated_cost_usd": self.total_cost_usd,
                "cached_input_tokens": self.total_cached_input_tokens,
            },
        }

    # ── Frontend reporting ───────────────────────────────────

    async def emit_current_cost(self, notify_fn: Callable, **context) -> None:
        """Emit the task's cumulative estimated cost after a billable phase."""
        await notify_fn("usage_update", {
            "current_cost_usd": self.total_cost_usd,
            "input_tokens": self.replay_input_tokens + self.analysis_input_tokens + self.ai_total_input_tokens,
            "output_tokens": self.replay_output_tokens + self.analysis_output_tokens + self.ai_total_output_tokens,
            "cached_input_tokens": self.total_cached_input_tokens,
            **context,
        })

    async def emit_grand_total(self, notify_fn: Callable) -> None:
        """Emit the grand-total cost banner to the frontend log."""
        ai_combined_in = self.analysis_input_tokens + self.ai_total_input_tokens
        ai_combined_out = self.analysis_output_tokens + self.ai_total_output_tokens
        ai_combined_cost = self.analysis_cost_usd + self.ai_total_cost_usd
        grand_in = self.replay_input_tokens + ai_combined_in
        grand_out = self.replay_output_tokens + ai_combined_out
        grand_cost = self.replay_cost_usd + ai_combined_cost

        lines = ["━━━━━━━━━━ 💰 Grand Total Cost Summary ━━━━━━━━━━"]
        if self.replay_cost_usd > 0:
            lines.append(
                f"  Replay verification : in={self.replay_input_tokens} "
                f"out={self.replay_output_tokens} cost=${self.replay_cost_usd:.6f}"
            )
        if ai_combined_cost > 0:
            lines.append(
                f"  AI execution        : in={ai_combined_in} "
                f"out={ai_combined_out} cost=${ai_combined_cost:.6f}"
            )
        lines.append("  ─────────────────────────────────────────────")
        lines.append(
            f"  TOTAL               : in={grand_in} out={grand_out} "
            f"cost=${grand_cost:.6f} USD"
        )
        lines.append("━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━")
        await notify_fn("ai_message", {"messages": lines})
        logger.info(
            f"[Cost Grand Total] replay=${self.replay_cost_usd:.6f} + "
            f"AI(analysis+exec)=${ai_combined_cost:.6f} "
            f"= TOTAL=${grand_cost:.6f} USD"
        )
