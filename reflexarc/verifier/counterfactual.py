"""反事实负样本：拿执行器确实完成了的样本，把子目标里的一个具体值换掉，截图不变，标成未完成。

v1 / v2 会把“页面有成功提示、但字段和子目标不符”的调用判成完成，训练集里这类负样本太少。
这里用文本模型改写子目标，再让 teacher 看截图复核，只保留 teacher 也判未完成的。
"""

import dataclasses
import json
import re

from reflexarc.verifier.labels import VerifierSample

REWRITE_PROMPT = """下面是网页操作任务里的一个任务和一个子目标。
请只改动子目标里的一个具体值（名称、数量、选项、状态、标题、人名、编号等），让按原子目标操作完之后的页面不再满足新的子目标。
任务里出现的同一个值要一起改，其余文字保持不变。新值要像这个应用里真实存在的值。
如果子目标里没有可以改的具体值（比如只是点击某个通用按钮），只输出 NONE。
任务：{instruction}
子目标：{subgoal}
输出一行 JSON：{{"instruction": "改后的任务", "subgoal": "改后的子目标"}}"""


def rewrite_prompt(s: VerifierSample) -> list[dict]:
    return [{"role": "user", "content": REWRITE_PROMPT.format(instruction=s.instruction, subgoal=s.subgoal)}]


def parse_rewrite(text: str, s: VerifierSample) -> VerifierSample | None:
    """解析改写结果，生成未标注的反事实样本；没改动、格式不对或模型回答 NONE 时返回 None。"""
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
    # 整任务派发时子目标就是任务指令，改写后也要保持一致，否则“两者不一致”会成为可钻的空子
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
