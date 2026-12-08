from unittest.mock import MagicMock, patch

import pytest

from app.answer_assist import AnswerAssistantError, generate_answer_draft, parse_answer_lines


def test_answer_lines_accept_fullwidth_equals():
    assert parse_answer_lines("1 ＝ A\n2 = 参考答案\n忽略这一行") == {"1": "A", "2": "参考答案"}


def test_answer_lines_reject_unparseable_output():
    with pytest.raises(AnswerAssistantError):
        parse_answer_lines("没有结构化答案")


def test_answer_lines_accept_json_payload():
    assert parse_answer_lines('{"answers": {"1": "A", "2": "错误"}}') == {"1": "A", "2": "错误"}


@patch.dict("os.environ", {}, clear=True)
def test_missing_anthropic_key_has_actionable_error():
    settings = {"ai_provider": "anthropic", "ai_api_key": "", "ai_base_url": "", "ai_model": "claude-opus-5-5"}
    with patch("app.database.get_settings", return_value=settings):
        with pytest.raises(AnswerAssistantError, match="Anthropic API Key"):
            generate_answer_draft("题目", "作业")


@patch("app.answer_assist.log")
@patch("app.database.get_settings")
@patch("app.answer_assist.httpx.post")
def test_generate_draft_uses_openai_compatible_endpoint(mock_post, mock_settings, mock_log):
    mock_settings.return_value = {
        "ai_provider": "openai-compatible",
        "ai_base_url": "http://127.0.0.1:8317/v1",
        "ai_api_key": "test-key",
        "ai_model": "gpt-4o-mini",
    }
    response = MagicMock()
    response.json.return_value = {"choices": [{"message": {"content": '{"answers": {"1": "A"}}'}}]}
    response.raise_for_status.return_value = None
    mock_post.return_value = response

    assert generate_answer_draft("1. 测试题", "作业") == '{"answers": {"1": "A"}}'

    url = mock_post.call_args.args[0]
    assert url == "http://127.0.0.1:8317/v1/chat/completions"
    payload = mock_post.call_args.kwargs["json"]
    assert payload["model"] == "gpt-4o-mini"
    assert payload["messages"][0]["role"] == "system"
