"""
Shared execution state passed between task phases.

All mutable state that flows through CachePhase → AnalysisPhase →
PlanningPhase → ExecutionPhase is held here, avoiding scattered local
variables and making each phase's inputs/outputs explicit.
"""

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ExecutionContext:
    # ── Inputs ──────────────────────────────────────────────
    task: str
    max_iterations: int
    max_retries: int
    mode: str
    team_id: str = "shared"

    # ── Set by AnalysisPhase ─────────────────────────────────
    optimized_task: str = ""
    step_source_map: dict[int, list[int]] = field(default_factory=dict)

    # ── Set by CachePhase on partial replay failure ──────────
    iteration_offset: int = 0                          # steps already done via replay
    resume_from_failed_at: Optional[int] = None        # 0-based index where replay failed
    resume_screenshot_b64: Optional[str] = None        # screen state at replay failure
    resume_failed_step: Optional[dict] = None          # step record that failed
    resume_completed_steps: list = field(default_factory=list)
    # Updated before every executor await, including partial/failed attempts.
    # Retain unverified receipts separately until successful recovery is finalized.
    replay_execution_log: list = field(default_factory=list)

    # ── Live continuation evidence (not a replacement replay recording) ──
    # Planning starts an independent response chain with exactly one image.
    response_chain_images: int = 1
    context_rollovers: int = 0
    live_execution_log: list = field(default_factory=list)

    # ── Accumulated by ExecutionPhase ────────────────────────
    successful_steps: list = field(default_factory=list)
    current_test_step: int = 1                         # optimized case step being executed
    last_verbal_output: Optional[dict] = None          # final AI text for verify step
    final_verdict: Optional[str] = None                # COMPLETE / FAIL / BLOCKED
    just_auto_replied: bool = False                    # True after injected "proceed" reply
    execution_type: str = "full_ai"
    test_case_id: str = ""
