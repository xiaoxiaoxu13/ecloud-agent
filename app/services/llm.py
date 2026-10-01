"""LLM 调用封装（A 维护）。

对外两个入口：
- `chat(messages, ...) -> str`               给 B/C 用的简单字符串接口
- `chat_ex(messages, ...) -> LLMResult`      带 model / token 用量 / 耗时 / mock 标记
                                              agent 用它把 LLM 元信息写进 trace

工程要点（P0-6）：
- 超时从 settings 读；失败重试（指数退避）；重试耗尽抛 LLMError 而不是裸 httpx 异常
- mock 模式返回**短且确定性**的文本（不再把整段 prompt 当答案回吐）
- 支持 JSON 模式（NL2SQL 生成 SQL 时用 response_format=json_object 更稳）
"""

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings
from app.core.logging_setup import get_logger

logger = get_logger(__name__)


class LLMError(Exception):
    """LLM 调用失败（超时/HTTP 错误/返回结构异常）。"""


@dataclass
class LLMResult:
    text: str
    model: str = ""
    usage: Dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0
    attempts: int = 1
    mock: bool = False
    error: Optional[str] = None

    @property
    def total_tokens(self) -> int:
        try:
            return int(self.usage.get("total_tokens") or 0)
        except Exception:
            return 0


def _mock_text(messages: List[Dict[str, str]]) -> str:
    """mock 模式：短、确定、可识别。绝不回吐整段 prompt。"""
    last = ""
    for m in reversed(messages):
        if m.get("role") == "user":
            last = str(m.get("content", ""))
            break
    snippet = last.strip().replace("\n", " ")[:60]
    return f"[MOCK] 未配置 LLM_API_KEY，这是占位回答。收到的问题：{snippet}"


async def chat_ex(
    messages: List[Dict[str, str]],
    temperature: float = 0.2,
    json_mode: bool = False,
    timeout: Optional[int] = None,
) -> LLMResult:
    started = time.time()

    if settings.is_mock_llm:
        text = _mock_text(messages)
        return LLMResult(
            text=text,
            model="mock",
            latency_ms=int((time.time() - started) * 1000),
            mock=True,
        )

    url = f"{settings.llm_base_url.rstrip('/')}/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }
    payload: Dict[str, Any] = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": temperature,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    real_timeout = timeout or settings.llm_timeout or settings.request_timeout
    last_error: Optional[str] = None
    attempts = max(1, settings.llm_max_retries + 1)

    for attempt in range(1, attempts + 1):
        try:
            async with httpx.AsyncClient(timeout=real_timeout) as client:
                resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code >= 400:
                    raise LLMError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                data = resp.json()
                text = data["choices"][0]["message"]["content"]
                return LLMResult(
                    text=text,
                    model=data.get("model", settings.llm_model),
                    usage=data.get("usage") or {},
                    latency_ms=int((time.time() - started) * 1000),
                    attempts=attempt,
                    mock=False,
                )
        except Exception as e:
            last_error = f"{type(e).__name__}: {e}"
            logger.warning("LLM 调用失败(第 %d/%d 次): %s", attempt, attempts, last_error)
            if attempt < attempts:
                await asyncio.sleep(0.5 * (2 ** (attempt - 1)))  # 0.5s, 1s, 2s...

    raise LLMError(f"LLM 调用在 {attempts} 次尝试后仍失败：{last_error}")


async def chat(
    messages: List[Dict[str, str]],
    temperature: float = 0.2,
    json_mode: bool = False,
) -> str:
    """B/C 的简单入口：返回纯文本。失败会抛 LLMError，请在自己的模块里兜住。"""
    result = await chat_ex(messages, temperature=temperature, json_mode=json_mode)
    return result.text


__all__ = ["chat", "chat_ex", "LLMResult", "LLMError"]
