"""任务集划分（架构文档 10 节）：按任务模板划分 train / val / test，另留整个应用作为 test_app 测泛化。

模板是任务 id 去掉末尾序号（`_NNN`）的部分，同一模板的任务只是参数不同。划分清单 apps/splits.yaml 入库，
每个模板只出现在一个集合里；新增任务的模板不在清单里时，check 会报错，需要重新生成清单。
"""

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from reflexarc.data.tasks import ROOT, TaskSpec

SPLITS = ("train", "val", "test", "test_app")
MANIFEST = ROOT / "apps" / "splits.yaml"
HEADER = """\
# 任务集划分清单，由 scripts/splits.py build 生成，check 校验（make tasks-check 会跑）。
# 模板 = 任务 id 去掉末尾的 _NNN；同一模板只出现在一个集合里。
# held_out_apps 里的应用整体放进 test_app，训练和调参都不使用；其余应用按应用分层，
# 各取约 val_ratio、test_ratio 比例的模板（按模板名哈希排序后切分，结果确定）。
"""


def template_of(task_id: str) -> str:
    return re.sub(r"_\d+$", "", task_id)


@dataclass
class Manifest:
    held_out_apps: list[str]
    val_ratio: float
    test_ratio: float
    splits: dict[str, list[str]] = field(default_factory=dict)

    def split_of_template(self) -> dict[str, str]:
        return {tpl: s for s in SPLITS for tpl in self.splits.get(s, [])}

    def task_splits(self, tasks: dict[str, TaskSpec]) -> dict[str, str]:
        by_tpl = self.split_of_template()
        return {tid: by_tpl[template_of(tid)] for tid in tasks if template_of(tid) in by_tpl}

    def dump(self, path: Path = MANIFEST) -> None:
        body = {
            "held_out_apps": self.held_out_apps,
            "val_ratio": self.val_ratio,
            "test_ratio": self.test_ratio,
            "splits": {s: sorted(self.splits.get(s, [])) for s in SPLITS},
        }
        path.write_text(HEADER + yaml.safe_dump(body, allow_unicode=True, sort_keys=False))

    @classmethod
    def load(cls, path: Path = MANIFEST) -> "Manifest":
        d = yaml.safe_load(path.read_text())
        return cls(d["held_out_apps"], d["val_ratio"], d["test_ratio"], {s: d["splits"].get(s) or [] for s in SPLITS})


def build(
    tasks: dict[str, TaskSpec], held_out_apps: list[str], val_ratio: float = 0.15, test_ratio: float = 0.15
) -> Manifest:
    by_app: dict[str, set[str]] = defaultdict(set)
    for t in tasks.values():
        by_app[t.app].add(template_of(t.id))
    splits: dict[str, list[str]] = {s: [] for s in SPLITS}
    for app, tpls in sorted(by_app.items()):
        if app in held_out_apps:
            splits["test_app"] += sorted(tpls)
            continue
        ordered = sorted(tpls, key=lambda t: hashlib.sha256(t.encode()).hexdigest())
        n_val = max(1, round(len(ordered) * val_ratio))
        n_test = max(1, round(len(ordered) * test_ratio))
        splits["val"] += ordered[:n_val]
        splits["test"] += ordered[n_val : n_val + n_test]
        splits["train"] += ordered[n_val + n_test :]
    return Manifest(held_out_apps, val_ratio, test_ratio, splits)


def check(manifest: Manifest, tasks: dict[str, TaskSpec]) -> list[str]:
    """返回所有问题；空列表表示清单与任务集一致。"""
    errors = []
    seen: dict[str, str] = {}
    for s in SPLITS:
        for tpl in manifest.splits.get(s, []):
            if tpl in seen:
                errors.append(f"模板 {tpl} 同时出现在 {seen[tpl]} 和 {s}")
            seen[tpl] = s
    templates = {template_of(tid): t.app for tid, t in tasks.items()}
    for tpl, app in sorted(templates.items()):
        s = seen.get(tpl)
        if s is None:
            errors.append(f"模板 {tpl} 不在划分清单里")
        elif (app in manifest.held_out_apps) != (s == "test_app"):
            errors.append(f"模板 {tpl}（应用 {app}）不该在 {s}")
    errors += [f"清单里的模板 {tpl} 没有对应任务" for tpl in sorted(set(seen) - set(templates))]
    return errors
