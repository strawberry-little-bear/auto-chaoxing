import os
import json
import re
from typing import Any

import httpx

from .database import log

class AnswerAssistantError(RuntimeError):
    pass


def _ai_config() -> dict[str, str]:
    from .database import get_settings

    settings = get_settings()
    provider = str(settings.get("ai_provider") or "openai-compatible").strip().lower()
    api_key = str(settings.get("ai_api_key") or "").strip()
    if not api_key:
        api_key = os.environ.get("OPENAI_API_KEY" if provider != "anthropic" else "ANTHROPIC_API_KEY", "").strip()
    return {
        "provider": provider,
        "base_url": str(settings.get("ai_base_url") or "http://127.0.0.1:8317/v1").strip().rstrip("/"),
        "api_key": api_key,
        "model": str(settings.get("ai_model") or "gpt-4o-mini").strip(),
    }


def _prompt(text: str, title: str) -> tuple[str, str]:
    return (
        "你是学习作业答案整理助手。根据用户提供的题目逐题独立作答，能从题目中确定答案时必须直接给出答案，不要因为谨慎而写“需核对”。"
        "计算题要实际完成计算并给出结果；基础算术示例：题目“5+5”，答案是“10”。"
        "只有题干或必要条件缺失、题意存在无法消除的歧义、条件互相矛盾，或确实无法可靠判断时，才将该题答案写为“需核对”；不要编造事实。"
        "必须只输出 JSON，不要输出 Markdown 或解释。JSON 格式必须是 {\"answers\": {\"1\": \"答案\", \"2\": \"答案\"}}。"
        "单选题填写选项字母；多选题填写按选项顺序排列的字母，例如 ABC；判断题填写正确或错误；"
        "填空题填写答案；简答、名词解释、论述、计算等主观题填写完整答案。每道题都必须有对应编号。",
        f"作业：{title}\n\n题目内容：\n{text}",
    )


def _content_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_content_text(item.get("text", "") if isinstance(item, dict) else item) for item in value)
    if isinstance(value, dict):
        return _content_text(value.get("text") or value.get("content") or "")
    return str(value or "")


def _generate_openai_compatible(text: str, title: str, config: dict[str, str]) -> str:
    url = config["base_url"]
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    system, user = _prompt(text, title)
    headers = {"Content-Type": "application/json"}
    if config["api_key"]:
        headers["Authorization"] = f"Bearer {config['api_key']}"
    try:
        response = httpx.post(
            url, headers=headers,
            json={"model": config["model"], "temperature": 0.2,
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
            timeout=90,
        )
        response.raise_for_status()
        payload = response.json()
    except httpx.HTTPStatusError as exc:
        raise AnswerAssistantError(f"AI 接口请求失败（HTTP {exc.response.status_code}）：{exc.response.text[:300]}") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise AnswerAssistantError(f"无法连接 AI 接口：{exc}") from exc
    choices = payload.get("choices") or []
    answer = _content_text(choices[0].get("message", {}).get("content")) if choices else ""
    if not answer:
        raise AnswerAssistantError("AI 接口返回了空答案")
    return answer


def _generate_anthropic(text: str, title: str, config: dict[str, str]) -> str:
    try:
        import anthropic
    except ImportError as exc:
        raise AnswerAssistantError("未安装 Anthropic SDK，请切换到 OpenAI 兼容接口") from exc
    try:
        client = anthropic.Anthropic(api_key=config["api_key"], timeout=90, max_retries=1)
        system, user = _prompt(text, title)
        response = client.messages.create(model=config["model"], max_tokens=4096, system=system, messages=[{"role": "user", "content": user}])
        answer = _content_text([getattr(block, "text", "") for block in response.content]).strip()
    except anthropic.AuthenticationError as exc:
        raise AnswerAssistantError("Anthropic API Key 无效") from exc
    except anthropic.APIConnectionError as exc:
        raise AnswerAssistantError("无法连接 Anthropic API") from exc
    except anthropic.APIStatusError as exc:
        raise AnswerAssistantError(f"Anthropic API 请求失败（HTTP {exc.status_code}）") from exc
    if not answer:
        raise AnswerAssistantError("Anthropic 返回了空答案")
    return answer


def generate_answer_draft(text: str, title: str = "作业") -> str:
    if not text.strip():
        raise AnswerAssistantError("没有读取到题目内容")
    config = _ai_config()
    if config["provider"] == "anthropic":
        if not config["api_key"]:
            raise AnswerAssistantError("尚未配置 Anthropic API Key")
        answer = _generate_anthropic(text, title, config)
    else:
        answer = _generate_openai_compatible(text, title, config)
    log("INFO", f"已使用 {config['provider']} / {config['model']} 为《{title}》生成 AI 答案草稿")
    return answer


def parse_answer_lines(answer: str) -> dict[str, str]:
    cleaned = answer.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        payload = json.loads(cleaned)
        if isinstance(payload, dict):
            values = payload.get("answers", payload)
            if isinstance(values, dict):
                result = {str(key).strip(): str(value).strip() for key, value in values.items() if str(key).strip() and str(value).strip()}
                if result:
                    return result
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    result = {}
    for line in answer.splitlines():
        match = re.match(r"^\s*(\d+)\s*(?:=|＝|\.|、|:|：)\s*(.+?)\s*$", line)
        if match:
            key, value = match.groups()
            if key.strip() and value.strip():
                result[key.strip()] = value.strip()
    if not result:
        raise AnswerAssistantError("AI 输出无法解析为答案草稿")
    return result
