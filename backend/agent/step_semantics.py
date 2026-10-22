"""Extract public, per-call intent and screenshot observations, not free-form plans."""

import re


def _field(text: str, name: str) -> str:
    """Read a single-line protocol field, accepting optional Markdown bold."""
    match = re.search(
        rf"(?im)^[ \t]*(?:\*\*)?{re.escape(name)}(?:\*\*)?[ \t]*:[ \t]*(?:\*\*)?([^\r\n]*)",
        text,
    )
    return match.group(1).strip() if match else ""


def _section(text: str, name: str) -> str:
    match = re.search(
        rf"(?ims)^\s*\[{re.escape(name)}\]\s*(.*?)"
        r"(?=^\s*\[[A-Za-z ]+\]|^\s*(?:\*\*)?[A-Z_]+(?:\*\*)?\s*:|\Z)",
        text,
    )
    return " ".join(match.group(1).split()) if match else ""


def extract_action_semantics(text: str) -> dict[str, str]:
    """Use explicit per-call fields; legacy Next Actions is a labelled fallback.

    Never turn broad Reasoning, a parent test step, or historical observations
    into an expected outcome. Missing criteria stay missing.
    """
    metadata = {}
    purpose = _field(text, "ACTION_PURPOSE")
    if purpose:
        metadata.update(purpose=purpose, purpose_source="model_explicit")
    else:
        purpose = _section(text, "Next Actions")
        if purpose:
            metadata.update(purpose=purpose, purpose_source="next_actions")
    expected = _field(text, "EXPECTED_OUTCOME")
    if expected:
        metadata["expected_outcome"] = expected
    return metadata


def attach_observation(step: dict, text: str, response_id: str) -> None:
    """Attach only the immediate screenshot reply to its pending computer call.

    An explicit mismatched call ID is rejected, even if the reply also contains
    legacy verification text. The caller consumes the pending record once, so
    later summaries cannot accidentally overwrite a different action's result.
    """
    call_id = _field(text, "OBSERVED_CALL_ID")
    if call_id and call_id != step.get("source_call_id"):
        return
    # The pending record already carries the actual API call ID. An echoed ID
    # is optional, but when present it must match; never let the model invent it.
    observation = _field(text, "OBSERVED_OUTCOME")
    source = "model_explicit"
    if not observation and not call_id:
        observation = _section(text, "Step Verification")
        source = "step_verification"
    if observation:
        step.update(
            observed_outcome=observation,
            observation_source=source,
            observation_response_id=response_id,
        )