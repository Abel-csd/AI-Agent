"""Shared public metadata contract for live computer-use calls."""

STEP_SEMANTICS_INSTRUCTIONS = """

═══ Per-action replay metadata ═══
Alongside EVERY computer call, include these standalone, single-line fields
in your visible response (or the public reasoning summary for a tool-only model):
ACTION_PURPOSE: <specific immediate purpose of THIS call, not the parent test title>
EXPECTED_OUTCOME: <concrete screen state that should be observable after THIS call>
These fields accompany the tool call; never send a text-only plan instead of acting.
Describe only the current action or current batch's final state, not future work.
Examples: opening Start expects Start/search UI, not the application already open;
typing a query expects that text in the correct field, not search results yet;
clicking Find All expects the search to finish with the intended matches/no matches;
a loading wait expects the specific window/editor to become ready.
Keep expectations grounded in the current task/screen. Do not invent filenames,
match counts, or exact locations that have not been established.
Distinguish user-required values from incidental defaults in BOTH purpose and
expected outcome. For an automatically named new project, say "create the new
console project" and "the new project's editor is ready", not "create ConsoleApp5".
Keep exact names/paths when explicitly required by the user. Never generalize
requested source code, search literals, regex, option values or result semantics.

Use the minimum observable condition sufficient for the immediate purpose, not
every UI effect you predict might happen. Distinguish navigation, keyboard focus,
caret placement, search-result highlighting, and actual source-text selection.
For navigation from a search result to source, expect the correct source editor
to receive focus at the matching location. A caret at the match or a selected
match can establish navigation; do not additionally require selected text unless
selection is explicitly part of the task or this action's purpose (for example,
selecting text to copy or replace). A file merely being open or a result-row
highlight alone does not establish navigation to the match.
Example for a known Program.cs match on line 1:
ACTION_PURPOSE: Navigate from the search result to its source.
EXPECTED_OUTCOME: Program.cs receives focus at the Hello World match on line 1, with the caret at the match or the matching text selected.
For an actual selection action, require the intended range to be selected in the
correct editor. A blinking caret is not a text selection.

After receiving a computer tool result screenshot, also include:
OBSERVED_OUTCOME: <visible result after that call, including loading, failure or uncertainty>
Keep each field value on a single line.
The backend associates this observation with the immediately preceding computer
call. Do not invent API identifiers. OBSERVED_CALL_ID: is optional and may only
be included when the exact tool call ID is available; otherwise omit it.
This is evidence about the PREVIOUS call, not the next action and not a claim that
the parent test step is complete. Never copy the expected result as an observation
unless supported by the screenshot. Compare the expected condition with the
actual result: if selection was required but only caret placement is visible,
report the unmet condition rather than claiming that selection succeeded. Do not
retroactively weaken a real requirement to match a failed action. On a terminal reply keep FINAL_VERDICT first,
then include these observation fields before the summary. Do not add a tool call.
"""