"""路由小模型基线（VER-05）：用页面特征和子目标文字预测快执行器能否完成，分数高于阈值就派给快执行器。

训练样本取“全程快执行器”配置的轨迹：第一回合的页面特征 + 任务指令 → 这条轨迹是否成功。
同一个任务的多条轨迹必须落在同一折，否则模型会背下任务本身；所以按任务分组做交叉拟合，
每个任务的分数都来自没见过它的那一折模型。
"""

import math
from dataclasses import dataclass

import numpy as np
from sklearn.feature_extraction.text import HashingVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import GroupKFold

from reflexarc.data.schema import Episode
from reflexarc.data.tasks import TaskSpec

FAST_EXECUTORS = {"dom", "jev"}
_text = HashingVectorizer(analyzer="char", ngram_range=(1, 2), n_features=256, alternate_sign=False, norm="l2")


@dataclass
class Sample:
    task_id: str
    instruction: str
    features: dict
    label: int


def samples_from(episodes: list[Episode], tasks: dict[str, TaskSpec]) -> list[Sample]:
    """只取第一回合派给快执行器、且记录了页面特征的轨迹。"""
    out = []
    for ep in episodes:
        if not ep.turns or ep.task_id not in tasks:
            continue
        first = ep.turns[0]
        call = first.exec_call
        if call is None or call.executor not in FAST_EXECUTORS or not first.features:
            continue
        if ep.failure and ep.failure.category == "env":
            continue
        out.append(Sample(ep.task_id, tasks[ep.task_id].instruction, first.features, int(ep.success)))
    return out


def featurize(features: list[dict], texts: list[str]) -> np.ndarray:
    page = np.array(
        [
            [
                float(bool(f.get("has_iframe"))),
                float(bool(f.get("has_canvas"))),
                float(f.get("shadow_root_count", 0) > 0),
                math.log1p(f.get("interactive_count", 0)),
            ]
            for f in features
        ]
    )
    return np.hstack([page, _text.transform(texts).toarray()])


def cross_fit(samples: list[Sample], folds: int = 5, seed: int = 0) -> tuple[dict[str, float], float]:
    """按任务分组交叉拟合：返回每个任务的快执行器成功概率（来自没见过它的模型）和整体 AUC。"""
    x = featurize([s.features for s in samples], [s.instruction for s in samples])
    y = np.array([s.label for s in samples])
    groups = np.array([s.task_id for s in samples])
    pred = np.zeros(len(samples))
    n_groups = len(set(groups))
    for train, test in GroupKFold(n_splits=min(folds, n_groups)).split(x, y, groups):
        if len(set(y[train])) < 2:
            pred[test] = y[train].mean()
            continue
        model = LogisticRegression(C=1.0, max_iter=1000, class_weight="balanced", random_state=seed)
        model.fit(x[train], y[train])
        pred[test] = model.predict_proba(x[test])[:, 1]
    by_task: dict[str, list[float]] = {}
    for s, p in zip(samples, pred, strict=True):
        by_task.setdefault(s.task_id, []).append(float(p))
    auc = roc_auc_score(y, pred) if len(set(y)) > 1 else float("nan")
    return {t: float(np.mean(v)) for t, v in by_task.items()}, float(auc)


def fit_predict(train: list[Sample], targets: list[Sample], seed: int = 0) -> dict[str, float]:
    """在 train 上拟合一个模型，给 targets 里每个任务打分；targets 的标签不参与训练。"""
    model = LogisticRegression(C=1.0, max_iter=1000, class_weight="balanced", random_state=seed)
    model.fit(featurize([s.features for s in train], [s.instruction for s in train]), [s.label for s in train])
    pred = model.predict_proba(featurize([s.features for s in targets], [s.instruction for s in targets]))[:, 1]
    by_task: dict[str, list[float]] = {}
    for s, p in zip(targets, pred, strict=True):
        by_task.setdefault(s.task_id, []).append(float(p))
    return {t: float(np.mean(v)) for t, v in by_task.items()}
