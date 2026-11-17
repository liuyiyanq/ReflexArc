"""Verifier 训练样本的标签构建（架构文档 7.2）。

每次执行器调用生成一条样本：任务指令、子目标、执行前后两张截图、执行器自报的 status / message。
标签来源按优先级：
  1. task      子目标就是整个任务、且是最后一次派发：用 envd 的最终判定
  2. milestone 执行后推进了里程碑：正样本，对齐到新达成的里程碑
  3. teacher   对不上里程碑：交给强模型看前后截图离线判断，再按比例人工抽检
里程碑级标签直接取执行后的 envd 里程碑结果，零人工成本。
“执行器报 claimed_done 而环境判定未完成”是重点负样本，单独标记，训练时上采样。
"""

import base64
import json
import random
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from reflexarc.data.schema import Episode
from reflexarc.data.tasks import TaskSpec
from reflexarc.data.writer import screenshot_path


@dataclass
class VerifierSample:
    sample_id: str
    episode_id: str
    turn: int
    task_id: str
    instruction: str
    subgoal: str
    executor: str
    status: str
    message: str
    before_ref: str
    after_ref: str
    milestones_after: dict[str, bool] = field(default_factory=dict)
    # 1 / 0；None 表示还要等 teacher 标注
    label: int | None = None
    label_source: str = ""
    # 执行器报完成但环境判定未完成
    hard_negative: bool = False


def build_samples(episodes: Iterable[Episode], tasks: dict[str, TaskSpec]) -> list[VerifierSample]:
    out = []
    for ep in episodes:
        if ep.failure and ep.failure.category == "env":
            continue
        dispatch_idx = [i for i, t in enumerate(ep.turns) if t.exec_call]
        for i in dispatch_idx:
            t = ep.turns[i]
            # 执行后的截图是下一回合的观测；没有下一回合（回合用完）就缺少“执行后”，不进样本
            if i + 1 >= len(ep.turns):
                continue
            c = t.exec_call
            task = tasks.get(ep.task_id)
            s = VerifierSample(
                sample_id=f"{ep.episode_id}:{i}",
                episode_id=ep.episode_id,
                turn=i,
                task_id=ep.task_id,
                instruction=task.instruction if task else "",
                subgoal=c.subgoal,
                executor=c.executor,
                status=c.status,
                message=c.message,
                before_ref=t.observation_ref,
                after_ref=ep.turns[i + 1].observation_ref,
                milestones_after=dict(t.milestones_after),
            )
            newly = [k for k, v in t.milestones_after.items() if v and not t.milestones_before.get(k, False)]
            if task and c.subgoal.strip() == task.instruction.strip() and i == dispatch_idx[-1]:
                s.label, s.label_source = int(ep.success), "task"
            elif newly:
                s.label, s.label_source = 1, "milestone"
            s.hard_negative = c.status == "claimed_done" and s.label == 0
            out.append(s)
    return out


TEACHER_PROMPT = """你在检查一个网页自动化执行器是否完成了子目标。
任务：{instruction}
子目标：{subgoal}
执行器自报：{status}，{message}
第一张图是执行前的页面，第二张图是执行后的页面。执行器的自报不一定可信，请只根据两张截图判断。
子目标是否已经完成？只回答“是”或“否”。"""


def teacher_prompt(s: VerifierSample, shots_root: Path) -> list[dict]:
    def image(ref: str) -> dict:
        data = base64.b64encode(screenshot_path(shots_root, ref).read_bytes()).decode()
        return {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}

    text = TEACHER_PROMPT.format(instruction=s.instruction, subgoal=s.subgoal, status=s.status, message=s.message[:200])
    return [{"role": "user", "content": [{"type": "text", "text": text}, image(s.before_ref), image(s.after_ref)]}]


def parse_teacher(text: str) -> int | None:
    t = text.strip()
    if t.startswith("是"):
        return 1
    if t.startswith("否"):
        return 0
    return None


async def teacher_label(samples: list[VerifierSample], gateway, shots_root: Path, role: str = "teacher") -> int:
    """给没有标签的样本做 teacher 离线标注，返回标注数量；无法解析的回答保持未标注。"""
    n = 0
    for s in samples:
        if s.label is not None:
            continue
        r = await gateway.chat(role, teacher_prompt(s, shots_root), max_tokens=5)
        label = parse_teacher(r.text)
        if label is not None:
            s.label, s.label_source = label, "teacher"
            s.hard_negative = s.status == "claimed_done" and label == 0
            n += 1
    return n


def spot_check_sample(
    samples: list[VerifierSample], ratio: float = 0.05, minimum: int = 30, seed: int = 0
) -> list[VerifierSample]:
    """按比例抽 teacher 标注的样本供人工抽检，至少 minimum 条（不足时全取）。"""
    taught = [s for s in samples if s.label_source == "teacher"]
    k = min(len(taught), max(minimum, round(len(taught) * ratio)))
    return random.Random(seed).sample(taught, k)


def write_jsonl(samples: list[VerifierSample], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for s in samples:
            f.write(json.dumps(asdict(s), ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[VerifierSample]:
    return [
        VerifierSample(**json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
