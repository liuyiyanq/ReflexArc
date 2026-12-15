"""Counterfactual negative samples: take samples the executor truly completed, alter one concrete value in the
subgoal while keeping the screenshots unchanged, and label them incomplete.

v1 / v2 tend to misclassify calls where "the page shows a success toast, but the field does not match the
subgoal" because such negatives are rare in the training set. Here a text model rewrites the subgoal and the
teacher double-checks against the screenshots, keeping only rewrites the teacher also judges incomplete.
"""

import dataclasses
import json
import re

from reflexarc.verifier.labels import VerifierSample

REWRITE_PROMPT = """Below are a task and a subgoal from a web automation task.
Change only one concrete value in the subgoal (name, quantity, option, status, title, person, ID, etc.) \
so that the page resulting from completing the original subgoal no longer satisfies the new subgoal.
If the same value appears in the task, change it there as well while keeping all other wording unchanged. \
The new value should look realistic for this application.
If the subgoal has no concrete value to change (for example, simply clicking a generic button), output only NONE.
Task: {instruction}
Subgoal: {subgoal}
Output a single line of JSON: {{"instruction": "updated task", "subgoal": "updated subgoal"}}"""


def rewrite_prompt(s: VerifierSample) -> list[dict]:
    return [{"role": "user", "content": REWRITE_PROMPT.format(instruction=s.instruction, subgoal=s.subgoal)}]


def parse_rewrite(text: str, s: VerifierSample) -> VerifierSample | None:
    """Parse a rewrite response into an unlabeled counterfactual sample; returns None on no-op, bad JSON, or NONE."""
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    instruction, subgoal = str(obj.get("instruction", "")).strip(), str(obj.get("subgoal", "")).strip()
    if not instruction or not subgoal or subgoal == s.subgoal or "NONE" in subgoal:
        return None
    # For whole-task dispatches the subgoal equals the task instruction; keep them identical after rewriting
    # so a mismatch between the two cannot be exploited as a shortcut.
    if s.subgoal == s.instruction:
        instruction = subgoal
    return dataclasses.replace(
        s,
        sample_id=f"{s.sample_id}:cf",
        instruction=instruction,
        subgoal=subgoal,
        label=None,
        label_source="",
        hard_negative=False,
    )
