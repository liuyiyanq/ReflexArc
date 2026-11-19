"""GRPO 组内优势（架构文档 8.2）：环境异常的轨迹不参与组内统计，剩下不足 G/2 条时整组丢弃。

verl 的优势估计器只拿得到奖励、response_mask 和分组 id，所以环境异常靠“response_mask 全 0”识别，
这一约定由 reflexarc/rl/verl_policy.py 的 to_sample 保证。签名与 verl 的 compute_grpo_outcome_advantage 一致，
在 reflexarc/rl/verl_agent_loop.py 里注册为 "grpo_drop_env"。
"""

from collections import defaultdict

import numpy as np
import torch


def grpo_drop_env_advantage(
    token_level_rewards: torch.Tensor,
    response_mask: torch.Tensor,
    index: np.ndarray,
    epsilon: float = 1e-6,
    norm_adv_by_std_in_grpo: bool = True,
    config=None,
    **_,
) -> tuple[torch.Tensor, torch.Tensor]:
    scores = token_level_rewards.sum(dim=-1)
    valid = response_mask.sum(dim=-1) > 0
    adv = torch.zeros_like(scores)
    groups: dict = defaultdict(list)
    for i, idx in enumerate(index):
        groups[idx].append(i)
    with torch.no_grad():
        for members in groups.values():
            kept = [i for i in members if valid[i]]
            if len(kept) < 2 or len(kept) < len(members) / 2:
                continue
            s = scores[kept]
            centered = s - s.mean()
            adv[kept] = centered / (s.std() + epsilon) if norm_adv_by_std_in_grpo else centered
    adv = adv.unsqueeze(-1) * response_mask
    return adv, adv
