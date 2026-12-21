"""配置加载器"""
import json
import os
import time
from pathlib import Path
from typing import Any, Optional


class Config:
    """
    从 JSON 文件加载机器人配置。
    支持热重载：文件 mtime 变化时重新读取。
    """

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._data: dict = {}
        self._mtime: float = 0.0
        self._load()

    def _load(self):
        if not self.path.exists():
            return
        try:
            mtime = self.path.stat().st_mtime
            if mtime != self._mtime:
                with open(self.path, "r", encoding="utf-8") as f:
                    self._data = json.load(f)
                self._mtime = mtime
                print(f"[CFG] 配置已加载/更新: {self.path}")
        except json.JSONDecodeError as e:
            print(f"[CFG-ERR] 配置 JSON 解析失败: {e}")
            raise

    def reload_if_changed(self) -> bool:
        """文件变了就重新加载，返回是否发生了重载。"""
        try:
            mtime = self.path.stat().st_mtime
            if mtime != self._mtime:
                self._load()
                return True
        except OSError:
            pass
        return False

    def get(self, key: str, default: Any = None) -> Any:
        self.reload_if_changed()
        return self._data.get(key, default)

    def section(self, key: str, default: Optional[dict] = None) -> dict:
        """获取一个嵌套 section（dict），不存在则返回 default 或 {}。"""
        self.reload_if_changed()
        return self._data.get(key, default or {})

    def feature_enabled(self, key: str, default: bool = True) -> bool:
        """读取功能开关（features_enabled.<key>），缺省返回 default。支持热重载。"""
        feats = self.get("features_enabled", {}) or {}
        try:
            return bool(feats.get(key, default))
        except Exception:
            return default

    def global_enabled(self) -> bool:
        """机器人总开关（顶层 enabled），缺省 True。"""
        try:
            return bool(self.get("enabled", True))
        except Exception:
            return True

    @property
    def raw(self) -> dict:
        self.reload_if_changed()
        return self._data

    @staticmethod
    def create_default(path: Path | str) -> dict:
        """创建一份默认配置并写入文件。"""
        default = {
            "appid": "你的AppID",
            "secret": "你的AppSecret",
            "owner_openid": "",          # 机器人主人的 openid
            "ai": {
                "enabled": True,
                "api_base": "https://api.openai.com/v1",
                "api_key": "sk-xxx",
                "model": "gpt-4o-mini",
                "max_tokens": 512,
                "temperature": 0.7,
                "system_prompt": "你是一个友好的QQ群助手，用简短、自然的方式回答问题。",
                "context_turns": 10      # 带多少轮历史上下文
            },
            "rules": {
                "reply_non_at": False,   # 群里没@我也回复
                "group_whitelist": [],   # 群白名单 (group_openid)，空 = 所有群
                "user_blacklist": [],    # 用户黑名单 (openid)
                "keywords": [
                    {"trigger": "你好", "reply": "你好！有什么可以帮你？"},
                    {"trigger": "帮助", "reply": "发 /help 查看指令列表"}
                ]
            },
            "commands": {
                "help": True,
                "rules_manage": True,
                "plugin_list": True
            },
            "logging": {
                "level": "INFO",
                "chat_log": True
            }
        }
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            with open(p, "w", encoding="utf-8") as f:
                json.dump(default, f, ensure_ascii=False, indent=2)
            print(f"[CFG] 已创建默认配置: {p}")
        return default
