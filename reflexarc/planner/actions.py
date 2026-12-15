"""Planner action space and parser: dispatch / finish / abort, with specific error reasons for invalid outputs."""

import json
import re
from dataclasses import dataclass

MAX_STEPS_LIMIT = 20


@dataclass(frozen=True)
class Dispatch:
    executor: str
    subgoal: str
    max_steps: int


@dataclass(frozen=True)
class Finish:
    answer: str = ""


@dataclass(frozen=True)
class Abort:
    reason: str


PlannerAction = Dispatch | Finish | Abort


class ActionParseError(ValueError):
    """Invalid output: treated as a no-op for this turn; reason is passed to the next observation with a penalty."""


_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.S)
_STRAY_FENCE = re.compile(r"^```(?:json)?|```$")


def parse_action(text: str, executors: set[str], default_max_steps: int = 6) -> PlannerAction:
    raw = text.strip()
    if m := _FENCE.match(raw):
        raw = m.group(1)
    else:
        # Teacher occasionally writes half a fence (trailing ```); strip stray fence markers before parsing
        raw = _STRAY_FENCE.sub("", raw).strip()
    if not raw:
        raise ActionParseError("Output is empty")
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ActionParseError(f"Not valid JSON: {e.msg}") from e
    if not isinstance(obj, dict):
        raise ActionParseError("Must output a JSON object")

    kind = obj.get("action")
    if kind == "dispatch":
        executor = obj.get("executor")
        if executor not in executors:
            raise ActionParseError(f"executor must be one of {sorted(executors)}, got {executor!r}")
        subgoal = obj.get("subgoal")
        if not isinstance(subgoal, str) or not subgoal.strip():
            raise ActionParseError("dispatch is missing subgoal")
        steps = obj.get("max_steps", default_max_steps)
        if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= MAX_STEPS_LIMIT:
            raise ActionParseError(f"max_steps must be an integer between 1 and {MAX_STEPS_LIMIT}")
        _no_extra(obj, {"action", "executor", "subgoal", "max_steps"})
        return Dispatch(executor=executor, subgoal=subgoal.strip(), max_steps=steps)
    if kind == "finish":
        answer = obj.get("answer", "")
        if not isinstance(answer, str | int | float) or isinstance(answer, bool):
            raise ActionParseError("answer must be a string or number")
        _no_extra(obj, {"action", "answer"})
        return Finish(answer=str(answer))
    if kind == "abort":
        reason = obj.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ActionParseError("abort is missing reason")
        _no_extra(obj, {"action", "reason"})
        return Abort(reason=reason.strip())
    raise ActionParseError(f"action must be dispatch, finish, or abort, got {kind!r}")


def _no_extra(obj: dict, allowed: set[str]) -> None:
    extra = set(obj) - allowed
    if extra:
        raise ActionParseError(f"Unexpected fields: {sorted(extra)}")
