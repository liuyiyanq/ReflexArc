"""Label construction for Verifier training samples (architecture doc section 7.2).

Each executor call produces one sample: task instruction, subgoal, before/after screenshots, and the executor's
self-reported status / message. Label sources by priority:
  1. task      The subgoal is the entire task and this is the final dispatch: use envd's final verdict.
  2. milestone Execution advanced a milestone: positive sample aligned to the newly reached milestone.
  3. teacher   Does not match a milestone: send before/after screenshots to a strong model offline, then spot-check.
Milestone-level labels come directly from envd's post-execution milestone results at zero labeling cost.
Cases where the executor reported claimed_done while the environment judged incomplete are marked as hard negatives
and upsampled during training.
"""

import base64
import json
import random
import re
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
    # 1 / 0; None means still awaiting teacher labeling
    label: int | None = None
    label_source: str = ""
    # Executor reported claimed_done while environment judged incomplete
    hard_negative: bool = False


def build_samples(episodes: Iterable[Episode], tasks: dict[str, TaskSpec]) -> list[VerifierSample]:
    out = []
    for ep in episodes:
        if ep.failure and ep.failure.category == "env":
            continue
        dispatch_idx = [i for i, t in enumerate(ep.turns) if t.exec_call]
        for i in dispatch_idx:
            t = ep.turns[i]
            # The post-execution screenshot is the next turn's observation; skip dispatches without a following turn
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


TEACHER_PROMPT = """You are checking whether a web automation executor completed a subgoal.
Task: {instruction}
Subgoal: {subgoal}
Executor self-report: {status}, {message}
The first image is the page before execution, and the second image is the page after execution. \
The executor's self-report is not necessarily reliable; judge solely from the two screenshots.
Has the subgoal been completed? Answer only "Yes" or "No"."""


def teacher_prompt(s: VerifierSample, shots_root: Path) -> list[dict]:
    def image(ref: str) -> dict:
        data = base64.b64encode(screenshot_path(shots_root, ref).read_bytes()).decode()
        return {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{data}"}}

    text = TEACHER_PROMPT.format(instruction=s.instruction, subgoal=s.subgoal, status=s.status, message=s.message[:200])
    return [{"role": "user", "content": [{"type": "text", "text": text}, image(s.before_ref), image(s.after_ref)]}]


def parse_teacher(text: str) -> int | None:
    m = re.match(r"^(yes|no)\b", text.strip().lower())
    if not m:
        return None
    return 1 if m.group(1) == "yes" else 0


async def teacher_label(samples: list[VerifierSample], gateway, shots_root: Path, role: str = "teacher") -> int:
    """Run offline teacher labeling on unlabeled samples and return the count labeled; unparseable answers stay None."""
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
    """Sample a fraction of teacher-labeled items for spot checks, taking at least `minimum` (or all if fewer)."""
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
