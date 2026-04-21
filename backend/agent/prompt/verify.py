"""
Step verification prompt used during cached-replay verification.
"""


def step_verify_prompt(action_detail: str, reason: str = "") -> str:
    """
    Build the user-turn prompt sent to the vision model to verify whether a
    single replayed action succeeded.

    Parameters
    ----------
    action_detail : concrete description of what was executed
                    (e.g. "Click (960, 540) [left button]")
    reason        : optional intent / context from the original AI reasoning
                    (e.g. "Click the OK button to confirm the dialog")

    Returns
    -------
    str  — ready-to-send prompt text
    """
    intent_line = f"\n- Purpose of this step: {reason}" if reason else ""
    return (
        f"A single UI action was just performed:\n"
        f"- Action type: {action_detail}{intent_line}\n\n"
        "Your job is to verify ONLY whether THIS specific action completed successfully.\n"
        "Do NOT evaluate whether the overall task or any future steps are done.\n\n"
        "Focus on the immediate, observable result of this action:\n"
        "  • keypress WIN / Ctrl / Alt etc. → did the expected system UI respond "
        "(e.g. Start menu opened, shortcut triggered)?\n"
        "  • keypress ENTER / letter / number → was it accepted by the focused element?\n"
        "  • click → did the target element react (highlight, menu open, dialog appear, state change)?\n"
        "  • type → is the typed text now visible in the focused field?\n"
        "  • drag → did the element or view change position?\n"
        "  • scroll → did the content shift in the scrolled direction?\n\n"
        "Reply with exactly 'YES' if this single action succeeded, or 'NO' if it clearly failed, "
        "followed by one sentence describing only what you see as the immediate result."
    )
