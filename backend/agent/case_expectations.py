"""Prepare stored replay criteria without changing live execution observations."""


def promote_observation_expectations(steps: list[dict]) -> int:
    """Promote each recorded observation once, preserving the original expectation."""
    changed = 0
    for step in steps:
        observation = step.get("observed_outcome")
        if (
            "original_expected_outcome" not in step
            and isinstance(observation, str)
            and observation.strip()
        ):
            expected = step.get("expected_outcome", "")
            step["original_expected_outcome"] = expected if isinstance(expected, str) else ""
            if isinstance(step.get("expected_outcome_source"), str):
                step["original_expected_outcome_source"] = step["expected_outcome_source"]
            step["expected_outcome"] = observation
            step["expected_outcome_source"] = "original_observation"
            step["expected_outcome_basis"] = "original_observation"
            changed += 1
        recovery_steps = step.get("recovery_steps")
        if isinstance(recovery_steps, list):
            changed += promote_observation_expectations(recovery_steps)
    return changed
