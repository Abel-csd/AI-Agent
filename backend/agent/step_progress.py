"""Public test-step progress and validated links to original case numbering."""

import json
import re


def numbered_steps(task: str) -> dict[int, str]:
    matches = list(re.finditer(r"(?m)^[ \t]*(\d+)[.)][ \t]*(\S[^\r\n]*)", task))
    if not matches:
        return {1: task.strip()} if task.strip() else {}
    return {
        int(match.group(1)): task[match.start(2):matches[i + 1].start() if i + 1 < len(matches) else len(task)].strip()
        for i, match in enumerate(matches)
    }


def step_source_map(original: str, optimized: str, response_text: str = "") -> dict[int, list[int]]:
    original_steps = numbered_steps(original)
    optimized_steps = numbered_steps(optimized)
    if original == optimized:
        return {index: [index] for index in optimized_steps}
    result = {}
    for index, text in optimized_steps.items():
        exact = [source for source, source_text in original_steps.items() if source_text == text]
        if len(exact) == 1:
            result[index] = exact
    match = re.search(r"---STEP SOURCE MAP---\s*(.*?)\s*---END STEP SOURCE MAP---", response_text, re.S)
    if not match:
        return result
    try:
        mapping = json.loads(match.group(1))
    except (ValueError, TypeError):
        return result
    if not isinstance(mapping, dict):
        return result
    for key, sources in mapping.items():
        if not isinstance(key, str) or not key.isdigit() or int(key) not in optimized_steps:
            continue
        if not isinstance(sources, list) or not sources:
            continue
        if all(type(source) is int and source in original_steps for source in sources):
            result[int(key)] = sorted(set(sources))
    return result


async def notify_test_step(ctx, notify_fn, index: int, *, iteration: int | None = None) -> None:
    description = numbered_steps(ctx.optimized_task).get(index)
    if not description:
        return
    await notify_fn("test_step", {
        "step_index": index,
        "step_description": description,
        "original_step_indices": ctx.step_source_map.get(index, []),
        "iteration": iteration,
    })
