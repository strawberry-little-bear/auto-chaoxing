import json
import os

import anthropic

from .database import log

MODEL = "claude-opus-5-5"


class AnswerAssistantError(RuntimeError):
    pass


def generate_answer_draft(text: str, title: str = "作业") -> str:
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise AnswerAssistantError("尚未配置 ANTHROPIC_API_KEY，无法调用 AI 答题")
    if not text.strip():
        raise AnswerAssistantError("没有读取到题目内容")
    client = anthropic.Anthropic(api_key=api_key, timeout=90, max_retries=1)
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=4096,
            thinking={"type": "adaptive"},
            output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=(
                "你是学习作业答案整理助手。根据用户提供的题目独立作答，"
                "无法确定时明确写“需核对”，不要编造事实。"
                "只输出答案草稿，每行格式为“题目编号 = 答案”，不要输出解释、Markdown 或代码块。"
            ),
            messages=[{"role": "user", "content": f"作业：{title}\n\n题目内容：\n{text}"}],
        )
    except anthropic.AuthenticationError as exc:
        raise AnswerAssistantError("Claude API 密钥无效，请检查 ANTHROPIC_API_KEY") from exc
    except anthropic.APIConnectionError as exc:
        raise AnswerAssistantError("无法连接 Claude API，请检查网络") from exc
    except anthropic.APIStatusError as exc:
        raise AnswerAssistantError(f"Claude API 请求失败（HTTP {exc.status_code}）") from exc
    if response.stop_reason == "refusal":
        raise AnswerAssistantError("Claude 未生成答案，请人工完成")
    if response.stop_reason == "max_tokens":
        raise AnswerAssistantError("答案过长被截断，请缩小题目范围后重试")
    answer = "\n".join(block.text for block in response.content if block.type == "text").strip()
    if not answer:
        raise AnswerAssistantError("Claude 返回了空答案")
    log("INFO", f"已为《{title}》生成 AI 答案草稿")
    return answer


def parse_answer_lines(answer: str) -> dict[str, str]:
    result = {}
    for line in answer.splitlines():
        if "=" in line or "＝" in line:
            key, value = line.replace("＝", "=").split("=", 1)
            if key.strip() and value.strip():
                result[key.strip()] = value.strip()
    if not result:
        raise AnswerAssistantError("AI 输出无法解析为答案草稿")
    return result
