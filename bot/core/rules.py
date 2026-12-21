"""关键词规则引擎"""
from core.config import Config
from core.logger import logger


class RuleEngine:
    """
    关键词匹配规则。
    配置格式:
      "keywords": [
        {"trigger": "你好", "reply": "你好！有什么可以帮你？"},
        ...
      ]
    支持精确匹配和包含匹配（trigger 带 * 通配符）
    """

    def __init__(self, config: Config):
        self.config = config

    def match(self, text: str) -> str | None:
        """
        在消息文本中匹配关键词规则，返回回复文本或 None。
        规则按配置顺序遍历，第一个命中就返回。
        """
        rules_cfg = self.config.get("rules", {})
        keywords = rules_cfg.get("keywords", [])

        for rule in keywords:
            trigger = rule.get("trigger", "")
            reply = rule.get("reply", "")
            if not trigger or not reply:
                continue

            # 支持 * 通配符
            if "*" in trigger:
                import re
                pattern = re.escape(trigger).replace(r"\*", ".*")
                if re.search(pattern, text):
                    logger.debug(f"[RULE] 通配命中: {trigger!r}")
                    return reply
            else:
                if trigger in text:
                    logger.debug(f"[RULE] 关键词命中: {trigger!r}")
                    return reply

        return None