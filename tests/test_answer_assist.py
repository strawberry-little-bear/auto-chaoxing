from unittest.mock import MagicMock, patch

import pytest

from app.answer_assist import AnswerAssistantError, generate_answer_draft, parse_answer_lines


def test_answer_lines_accept_fullwidth_equals():
    assert parse_answer_lines("1 ＝ A\n2 = 参考答案\n忽略这一行") == {"1": "A", "2": "参考答案"}


def test_answer_lines_reject_unparseable_output():
    with pytest.raises(AnswerAssistantError):
        parse_answer_lines("没有结构化答案")


@patch.dict("os.environ", {}, clear=True)
def test_missing_api_key_has_actionable_error():
    with pytest.raises(AnswerAssistantError, match="ANTHROPIC_API_KEY"):
        generate_answer_draft("题目", "作业")


@patch("app.answer_assist.log")
@patch("app.answer_assist.anthropic.Anthropic")
def test_generate_draft_uses_official_sdk(mock_client, mock_log):
    response = MagicMock()
    response.stop_reason = "end_turn"
    response.content = [MagicMock(type="text", text="1 = A")]
    instance = mock_client.return_value
    instance.beta.messages.create.return_value = response
    with patch.dict("os.environ", {"ANTHROPIC_API_KEY": "test-key"}):
        assert generate_answer_draft("1. 测试题", "作业") == "1 = A"
    kwargs = instance.beta.messages.create.call_args.kwargs
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["messages"][0]["role"] == "user"
