"""GRPO group-relative advantage (architecture doc section 8.2): environment-failure episodes are excluded
from group statistics, and any group with fewer than G/2 valid episodes left is dropped entirely.

verl's advantage estimator only receives rewards, response_mask, and group indices, so environment failures
are identified by an all-zero response_mask (enforced by `to_sample` in reflexarc/rl/verl_policy.py).
Matches verl's `compute_grpo_outcome_advantage` signature and is registered as "grpo_drop_env" in
reflexarc/rl/verl_agent_loop.py.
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
