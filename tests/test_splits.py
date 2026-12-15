from reflexarc.data.splits import Manifest, build, check, template_of
from reflexarc.data.tasks import TaskSpec, load_tasks


def spec(task_id: str, app: str) -> TaskSpec:
    return TaskSpec(id=task_id, app=app, fixture="tpl_x", instruction="i", max_turns=5)


def test_template_of() -> None:
    assert template_of("helpdesk.assign.single_003") == "helpdesk.assign.single"
    assert template_of("cms.tags.add_004") == "cms.tags.add"


def test_build_and_check(tmp_path) -> None:
    tasks = {t.id: t for t in [spec(f"a.t{i}.x_{j:03d}", "a") for i in range(10) for j in range(3)]}
    tasks.update({t.id: t for t in [spec("b.q.y_001", "b"), spec("b.q.y_002", "b")]})
    m = build(tasks, ["b"])
    assert len(m.splits["val"]) == 2 and len(m.splits["test"]) == 2 and m.splits["test_app"] == ["b.q.y"]
    assert check(m, tasks) == [] and build(tasks, ["b"]).splits == m.splits
    split_of = m.task_splits(tasks)
    assert len({split_of[f"a.t{i}.x_{j:03d}"] for i in range(10) for j in range(3) if i == 0}) == 1
    m.dump(tmp_path / "s.yaml")
    assert Manifest.load(tmp_path / "s.yaml").splits == {k: sorted(v) for k, v in m.splits.items()}

    m.splits["train"].append(m.splits["val"][0])
    tasks["a.new.z_001"] = spec("a.new.z_001", "a")
    errors = check(m, tasks)
    assert any("appears in both" in e for e in errors) and any("a.new.z is missing" in e for e in errors)
    m.splits["val"].append("b.q.y")
    assert any("should not be in val" in e or "appears in both" in e for e in check(m, tasks))


def test_repo_manifest_is_consistent() -> None:
    tasks = load_tasks()
    assert check(Manifest.load(), tasks) == []
    split_of = Manifest.load().task_splits(tasks)
    assert {s for t, s in split_of.items() if tasks[t].app == "portal"} == {"test_app"}
