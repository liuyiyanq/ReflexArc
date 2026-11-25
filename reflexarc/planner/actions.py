"""Planner 的动作空间与解析：dispatch / finish / abort，非法输出给出具体原因。"""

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
    """输出不合法：本回合按无操作处理，原因放进下一回合的观测，并计格式惩罚。"""


_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.S)
_STRAY_FENCE = re.compile(r"^```(?:json)?|```$")


def parse_action(text: str, executors: set[str], default_max_steps: int = 6) -> PlannerAction:
    raw = text.strip()
    if m := _FENCE.match(raw):
        raw = m.group(1)
    else:
        # teacher 偶尔只写半个围栏（结尾多一个 ```），去掉落单的围栏符号再解析
        raw = _STRAY_FENCE.sub("", raw).strip()
    if not raw:
        raise ActionParseError("输出为空")
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ActionParseError(f"不是合法的 JSON：{e.msg}") from e
    if not isinstance(obj, dict):
        raise ActionParseError("须输出一个 JSON 对象")

    kind = obj.get("action")
    if kind == "dispatch":
        executor = obj.get("executor")
        if executor not in executors:
            raise ActionParseError(f"executor 须是 {sorted(executors)} 之一，收到 {executor!r}")
        subgoal = obj.get("subgoal")
        if not isinstance(subgoal, str) or not subgoal.strip():
            raise ActionParseError("dispatch 缺少 subgoal")
        steps = obj.get("max_steps", default_max_steps)
        if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= MAX_STEPS_LIMIT:
            raise ActionParseError(f"max_steps 须是 1 到 {MAX_STEPS_LIMIT} 的整数")
        _no_extra(obj, {"action", "executor", "subgoal", "max_steps"})
        return Dispatch(executor=executor, subgoal=subgoal.strip(), max_steps=steps)
    if kind == "finish":
        answer = obj.get("answer", "")
        if not isinstance(answer, str | int | float) or isinstance(answer, bool):
            raise ActionParseError("answer 须是字符串或数字")
        _no_extra(obj, {"action", "answer"})
        return Finish(answer=str(answer))
    if kind == "abort":
        reason = obj.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ActionParseError("abort 缺少 reason")
        _no_extra(obj, {"action", "reason"})
        return Abort(reason=reason.strip())
    raise ActionParseError(f"action 须是 dispatch、finish 或 abort，收到 {kind!r}")


def _no_extra(obj: dict, allowed: set[str]) -> None:
    extra = set(obj) - allowed
    if extra:
        raise ActionParseError(f"多余的字段：{sorted(extra)}")
