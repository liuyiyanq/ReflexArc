import pytest

from reflexarc.verifier.counterfactual import parse_rewrite
from reflexarc.verifier.labels import VerifierSample


def sample(instruction: str, subgoal: str) -> VerifierSample:
    return VerifierSample("e:1", "e", 1, "t", instruction, subgoal, "jev", "claimed_done", "", "a", "b", label=1)


@pytest.mark.parametrize(
    ("instruction", "subgoal", "text", "want"),
    [
        (
            "Change priority to Low",
            "Change priority to Low",
            '{"instruction": "Change priority to High", "subgoal": "Change priority to High"}',
            "Change priority to High",
        ),
        (
            "Handle ticket",
            "Open ticket T-1",
            'Sure: {"instruction": "Handle ticket", "subgoal": "Open ticket T-2"}',
            "Open ticket T-2",
        ),
        ("Handle ticket", "Click Submit", "NONE", None),
        ("Handle ticket", "Click Submit", '{"instruction": "Handle ticket", "subgoal": "NONE"}', None),
        ("Handle ticket", "Open ticket T-1", '{"instruction": "Handle ticket", "subgoal": "Open ticket T-1"}', None),
        ("Handle ticket", "Open ticket T-1", '{"subgoal": "Open ticket T-2"', None),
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
    cf = parse_rewrite('{"instruction": "anything", "subgoal": "Set to High"}', sample("Set to Low", "Set to Low"))
    assert cf.instruction == "Set to High"
