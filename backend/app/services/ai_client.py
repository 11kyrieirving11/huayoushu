"""调用「OpenAI 兼容」的文本模型（DeepSeek、Qwen、Moonshot 等都能用）。

约束（都写在这里，调用方不用重复操心）：
- 密钥只从服务端环境变量读；**任何日志、异常、响应里都不出现 Authorization 头或密钥**。
- base_url 的拼接只在 `config.text_ai_endpoint()` 里做一次。
- 只调用一次，不自动重试（避免重复计费）；超时、限流、服务端错误都翻译成固定错误码。
- 上游的原始报错文本不直接给用户看，只给一句中文说明 + 错误码。
- 输入按 `AI_MAX_INPUT_CHARS` 截断，输出按 `AI_MAX_OUTPUT_TOKENS` 限制。
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from .. import config

# 错误码 → 给用户看的一句话。绝不把上游原文塞进来。
ERROR_MESSAGES: dict[str, str] = {
    "not_configured": "还没有配置文本模型服务（TEXT_AI_* 三项），现在只能看规则建议。",
    "network": "连不上模型服务，可能是网络或接口地址不对。稍后再试一次。",
    "timeout": "模型服务超时了。可以稍后再试，或者先看规则建议。",
    "auth": "模型服务的密钥不对或没有权限，请让管理员检查 .env 配置。",
    "rate_limit": "模型服务现在限流了，等一会儿再试。",
    "server": "模型服务那边出错了，这次没有生成成功。",
    "bad_request": "模型服务不接受这次请求，可能是模型名称不对。",
    "bad_json": "模型返回的内容不是预期的 JSON，这次的结果没有采用。",
    "empty": "模型这次没有返回内容，再试一次看看。",
    "refused": "模型拒绝回答这次请求。",
    "too_long": "这次要发送的内容太长，已经超过上限。",
}

_JSON_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


class AIClientError(RuntimeError):
    def __init__(self, code: str, *, status: int = 0, detail: str = ""):
        self.code = code
        self.status = status
        self.detail = detail  # 仅内部排查用，不返回给前端
        super().__init__(ERROR_MESSAGES.get(code, "模型调用失败。"))


def is_configured() -> bool:
    return config.text_ai_configured()


def status() -> dict[str, Any]:
    """给前端看的连接状态：不含密钥，只说明配没配、用什么模型。"""
    configured = is_configured()
    return {
        "configured": configured,
        "model": config.TEXT_AI_MODEL if configured else "",
        "endpoint_ready": bool(config.text_ai_endpoint()),
        "timeout_seconds": config.TEXT_AI_TIMEOUT,
        "status_text": "已配置文本模型" if configured else "未配置模型服务",
    }


def _clip(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _strip_fence(text: str) -> str:
    cleaned = (text or "").strip()
    cleaned = _JSON_FENCE.sub("", cleaned).strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        cleaned = cleaned.rsplit("```", 1)[0]
    return cleaned.strip()


def _parse_json(text: str) -> dict[str, Any]:
    cleaned = _strip_fence(text)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        # 有些模型会在 JSON 前后加一句解释：只取最外层的一对花括号再试一次。
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            raise AIClientError("bad_json")
        try:
            data = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise AIClientError("bad_json", detail=str(exc)[:200]) from exc
    if not isinstance(data, dict):
        raise AIClientError("bad_json")
    return data


def _post_chat(
    endpoint: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float | None = None,
) -> Any:
    """真正发 HTTP 的那一步，单独拎出来。

    测试里必须把它替换掉（或替换 call_json），这样任何用例都不可能连到真实模型。
    `timeout` 留空时用文本模型的超时；图片识别会显式传 VISION_AI_TIMEOUT。
    """
    with httpx.Client(
        timeout=config.TEXT_AI_TIMEOUT if timeout is None else timeout,
        follow_redirects=False,
    ) as client:
        return client.post(endpoint, headers=headers, json=payload)


def call_json(
    *,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int | None = None,
    temperature: float = 0.4,
) -> dict[str, Any]:
    """发一次请求，返回 {data, text, tokens_in, tokens_out, latency_ms, model}。

    只在真的调用时才会抛错；错误码见 ERROR_MESSAGES。
    """
    if not is_configured():
        raise AIClientError("not_configured")

    endpoint = config.text_ai_endpoint()
    if not endpoint:
        raise AIClientError("not_configured")

    clipped_user = _clip(user_prompt, config.AI_MAX_INPUT_CHARS)
    if len(clipped_user) >= config.AI_MAX_INPUT_CHARS and user_prompt:
        clipped_user += "\n（内容过长，已截断）"

    payload = {
        "model": config.TEXT_AI_MODEL,
        "messages": [
            {"role": "system", "content": _clip(system_prompt, 4000)},
            {"role": "user", "content": clipped_user},
        ],
        "temperature": temperature,
        "max_tokens": int(max_tokens or config.AI_MAX_OUTPUT_TOKENS),
        "stream": False,
    }
    headers = {
        "Authorization": f"Bearer {config.TEXT_AI_API_KEY}",
        "Content-Type": "application/json",
    }

    started = time.perf_counter()
    try:
        resp = _post_chat(endpoint, headers, payload)
    except httpx.TimeoutException as exc:
        raise AIClientError("timeout", detail=type(exc).__name__) from exc
    except httpx.HTTPError as exc:
        raise AIClientError("network", detail=type(exc).__name__) from exc

    latency_ms = int((time.perf_counter() - started) * 1000)

    if resp.status_code in (401, 403):
        raise AIClientError("auth", status=resp.status_code)
    if resp.status_code == 429:
        raise AIClientError("rate_limit", status=resp.status_code)
    if resp.status_code >= 500:
        raise AIClientError("server", status=resp.status_code)
    if resp.status_code >= 400:
        raise AIClientError("bad_request", status=resp.status_code)

    try:
        body = resp.json()
    except ValueError as exc:
        raise AIClientError("bad_json", status=resp.status_code, detail="response not json") from exc

    choices = body.get("choices") or []
    if not choices:
        raise AIClientError("empty", status=resp.status_code)
    message = (choices[0] or {}).get("message") or {}
    content = (message.get("content") or "").strip()
    refusal = (message.get("refusal") or "").strip()
    if refusal and not content:
        raise AIClientError("refused", status=resp.status_code)
    if not content:
        raise AIClientError("empty", status=resp.status_code)

    data = _parse_json(content)

    usage = body.get("usage") or {}
    return {
        "data": data,
        "text": content,
        "tokens_in": int(usage.get("prompt_tokens") or 0),
        "tokens_out": int(usage.get("completion_tokens") or 0),
        "latency_ms": latency_ms,
        "model": body.get("model") or config.TEXT_AI_MODEL,
    }
