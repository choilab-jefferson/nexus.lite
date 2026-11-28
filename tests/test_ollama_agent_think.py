import importlib.util
import pathlib

import pytest

_p = pathlib.Path(__file__).resolve().parents[1] / "examples" / "ollama_agent.py"
_spec = importlib.util.spec_from_file_location("ollama_agent", _p)
oa = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(oa)


def test_think_false_by_default():
    assert oa.build_body("m", "p", "", 600)["think"] is False
    assert oa.build_body("m", "p", "", 600, think=True)["think"] is True


def test_thinking_only_response_is_not_empty():
    assert oa.extract_answer({"response": "", "thinking": "step by step"}) == "step by step"


def test_answer_preferred_and_think_tags_stripped():
    assert oa.extract_answer({"response": "<think>x</think> hi", "thinking": "t"}) == "hi"


def test_fully_empty_raises():
    with pytest.raises(ValueError):
        oa.extract_answer({"response": "", "thinking": ""})
