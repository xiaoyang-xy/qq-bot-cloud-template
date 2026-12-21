"""AI 对话桥接 - 对接 LLM API"""
import json
import time
import urllib.request
import urllib.error
from typing import Optional

from core.config import Config
from core.logger import logger


class AIBridge:
    """
    对接 OpenAI 兼容 API（OpenAI / DeepSeek / 智谱 / 本地 Ollama 等）。
    支持多轮上下文记忆。
    """

    def __init__(self, config: Config):
        self.config = config
        self._history: dict[str, list] = {}  # session_key -> [{role, content}]

    def _session_key(self, sender_openid: str, group_openid: str) -> str:
        return f"{group_openid}:{sender_openid}" if group_openid else sender_openid

    async def chat(
        self,
        user_text: str,
        sender_openid: str = "",
        group_openid: str = "",
        images: Optional[list] = None,
    ) -> Optional[str]:
        """发送消息给 AI，返回回复文本。失败返回 None。"""
        ai_cfg = self.config.get("ai", {})
        if not ai_cfg.get("enabled", True):
            return None

        api_base = ai_cfg.get("api_base", "https://api.openai.com/v1")
        api_key = ai_cfg.get("api_key", "")
        model = ai_cfg.get("model", "gpt-4o-mini")
        max_tokens = int(ai_cfg.get("max_tokens", 512))
        temperature = float(ai_cfg.get("temperature", 0.7))
        system_prompt = ai_cfg.get(
            "system_prompt",
            "你是一个友好的QQ群助手，用简短、自然的方式回答问题。"
        )
        # 注入当前激活人设（persona.py 持久化）：叠加在基础人设之上
        try:
            import persona
            _pp = persona.active_prompt()
            if _pp:
                system_prompt = system_prompt + "\n\n【当前人设】" + _pp
        except Exception:
            pass
        context_turns = int(ai_cfg.get("context_turns", 10))

        if not api_key or api_key == "sk-xxx":
            logger.warning("[AI] 未配置 api_key，跳过 AI 回复")
            return None

        # 构造对话历史
        key = self._session_key(sender_openid, group_openid)
        history = self._history.setdefault(key, [])
        history.append({"role": "user", "content": user_text})
        # 保留最近 N 轮
        history = history[-(context_turns * 2):]
        self._history[key] = history

        messages = [{"role": "system", "content": system_prompt}] + history

        try:
            response = await self._call_api(api_base, api_key, model, messages,
                                            max_tokens, temperature)
            if response:
                history.append({"role": "assistant", "content": response})
                self._history[key] = history
                return response
            return None
        except Exception as e:
            logger.error(f"[AI-ERR] {type(e).__name__}: {e}")
            # 失败时移除本轮 user 消息
            history.pop()
            return None

    async def _call_api(self, base_url, api_key, model, messages,
                        max_tokens, temperature) -> Optional[str]:
        """同步 HTTP 调用（用 asyncio.to_thread 包异步）"""
        import asyncio
        return await asyncio.to_thread(
            self._sync_call, base_url, api_key, model, messages,
            max_tokens, temperature
        )

    @staticmethod
    def _sync_call(base_url, api_key, model, messages,
                   max_tokens, temperature) -> Optional[str]:
        url = base_url.rstrip("/") + "/chat/completions"
        payload = json.dumps({
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }).encode("utf-8")

        req = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                choices = data.get("choices", [])
                if choices:
                    content = choices[0].get("message", {}).get("content", "").strip()
                    return content or None
                return None
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            logger.error(f"[AI] HTTP {e.code}: {body[:200]}")
            return None
        except urllib.error.URLError as e:
            logger.error(f"[AI] 网络错误: {e.reason}")
            return None

    def clear_session(self, sender_openid: str, group_openid: str = ""):
        """清除指定会话的上下文"""
        key = self._session_key(sender_openid, group_openid)
        self._history.pop(key, None)
        logger.info(f"[AI] 已清除会话 {key[:20]}")