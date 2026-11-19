import pytest

from reflexarc.verifier.counterfactual import parse_rewrite
from reflexarc.verifier.labels import VerifierSample


def sample(instruction: str, subgoal: str) -> VerifierSample:
    return VerifierSample("e:1", "e", 1, "t", instruction, subgoal, "jev", "claimed_done", "", "a", "b", label=1)


@pytest.mark.parametrize(
    ("instruction", "subgoal", "text", "want"),
    [
        (
            "把优先级改为低",
            "把优先级改为低",
            '{"instruction": "把优先级改为高", "subgoal": "把优先级改为高"}',
            "把优先级改为高",
        ),
        ("处理工单", "打开工单 T-1", '好的：{"instruction": "处理工单", "subgoal": "打开工单 T-2"}', "打开工单 T-2"),
        ("处理工单", "点击提交", "NONE", None),
        ("处理工单", "点击提交", '{"instruction": "处理工单", "subgoal": "NONE"}', None),
        ("处理工单", "打开工单 T-1", '{"instruction": "处理工单", "subgoal": "打开工单 T-1"}', None),
        ("处理工单", "打开工单 T-1", '{"subgoal": "打开工单 T-2"', None),
    ],
)
def test_parse_rewrite(instruction: str, subgoal: str, text: str, want: str | None) -> None:
    cf = parse_rewrite(text, sample(instruction, subgoal))
    if want is None:
        assert cf is None
        return
    assert cf.subgoal == want
    assert cf.sample_id == "e:1:cf"
    assert cf.label is None and not cf.hard_negative
    assert (cf.instruction == cf.subgoal) is (instruction == subgoal)


def test_parse_rewrite_keeps_whole_task_consistent() -> None:
    cf = parse_rewrite('{"instruction": "随便", "subgoal": "改为高"}', sample("改为低", "改为低"))
    assert cf.instruction == "改为高"
