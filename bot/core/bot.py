"""核心 Bot 类 - 继承 botpy Client"""
import asyncio
import time
from typing import Any, Dict, Optional

from botpy import Client, Intents
from botpy.message import GroupMessage, C2CMessage

from core.config import Config
from core.events import EventHandler
from core.plugins import PluginManager
from core.patches import apply_all_patches
from core.logger import logger

try:
    from bridge import BotBridge
except Exception as _e:
    BotBridge = None
    print(f"[BRIDGE] import failed: {_e}")


class QQBot(Client):
    """
    QQ 机器人主类。

    架构说明：
    - 继承 botpy.Client，复用其 WebSocket 长连接
    - 通过 EventHandler 处理各种事件（群消息、私聊、入群等）
    - PluginManager 加载用户自定义插件
    - 支持热重载配置

    事件回调（botpy 通过 on_<event> 方法名自动分发）：
      - on_ready                    连接建立
      - on_group_at_message_create  群内@机器人
      - on_c2c_message_create       私聊
      - on_group_message_create     群内普通消息（需补丁）
      - on_group_member_add         新成员入群（需补丁）
      - on_group_add_robot          机器人被拉入群
      - on_group_join_request       入群申请（需补丁）
    """

    def __init__(self, config: Config):
        # 先打补丁，补注册 botpy 缺失的事件解析器
        # 必须在 super().__init__() 之前调用！
        apply_all_patches()

        intents = Intents.default()
        # 额外开启群成员事件和互动事件
        intents.value = intents.value | (1 << 24)  # GROUP_MEMBER_EVENT
        intents.value = intents.value | (1 << 26)  # INTERACTION_EVENT

        # 超时设为 30s（botpy 默认 5s 太短，媒体上传会超时）
        super().__init__(intents=intents, timeout=30)
        self.config = config
        # 机器人自身在群 @ 标签里的 openid（配置 bot_openids / bot_openid）
        # 供 events.py 判定 content 里的 <@openid> 是否 @ 我
        _ids = config.get('bot_openids') or []
        _single = config.get('bot_openid') or ''
        self.bot_openids = [str(x) for x in (list(_ids) + ([_single] if _single else [])) if x]
        self.events = EventHandler(self, config)
        # App<->Bot 共享桥接（读 App 写入的配置/开关，写回状态供 App 显示）
        self.bridge = BotBridge(config, getattr(config, "path", "config.json")) if BotBridge else None
        if self.bridge:
            self.bridge.start()
        self.plugins = PluginManager(self, config)
        self._bg_tasks: list = []
        self._started = False

        # 注册事件处理器
        self._register_handlers()

    def _register_handlers(self):
        """把 EventHandler 的方法注册为 Client 的事件回调"""
        handler = self.events
        mappings = {
            "on_group_at_message_create": handler.on_group_message_at,
            "on_c2c_message_create": handler.on_c2c_message,
            "on_group_message_create": handler.on_group_message_plain,
            "on_group_member_add": handler.on_group_member_add,
            "on_group_add_robot": handler.on_group_add_robot,
            "on_group_join_request": handler.on_group_join_request,
        }
        for event_name, handler_fn in mappings.items():
            setattr(self, event_name, handler_fn)

    async def on_ready(self):
        """机器人就绪回调"""
        self._started = True
        try:
            bot_info = await self.api.me()
            logger.info(f"[ME-DUMP] bot_info keys={list(bot_info.keys()) if isinstance(bot_info,dict) else type(bot_info).__name__}, full={str(bot_info)[:500]}")
            bot_name = bot_info.get("bot_info", {}).get("nickname", "未知") if isinstance(bot_info, dict) else "未知"
            # 存 bot 自己的 user_openid，供 events.py 门禁逻辑排除"@自己"
            self.bot_user_openid = ""
            if isinstance(bot_info, dict):
                # 尝试多个 key 路径
                self.bot_user_openid = (
                    bot_info.get("user_info", {}).get("user_openid", "")
                    or bot_info.get("bot_info", {}).get("user_openid", "")
                    or bot_info.get("user_openid", "")
                    or bot_info.get("id", "")
                    or ""
                )
            logger.info(f"机器人 {bot_name} 已上线，AppID={self.config.get('appid')}, bot_user_openid={self.bot_user_openid}")
            # 启动后自动从 config 同步 bot_openids；若为空则打开群免@，避免刚部署时全静默
            if not getattr(self, 'bot_openids', None):
                try:
                    self.config.patch({"bot_openids": [], "rules": {"reply_non_at": True}})
                    logger.warning("[AUTO-SET] 未配置 bot_openids，已自动开启群免@模式，确保群聊可用")
                except Exception as e:
                    logger.warning(f"[AUTO-SET] 写入配置失败: {e}")
            print(f"[READY] 机器人 '{bot_name}' 已上线", flush=True)
        except Exception as e:
            logger.warning(f"获取 bot info 失败: {e}")

        await self.plugins.load_all()
        self._bg_tasks.append(asyncio.create_task(self._heartbeat_loop()))
        print("[START] 机器人已就绪，等待消息...", flush=True)

    # ========== 工具方法 ==========

    async def send_group(self, group_openid: str, content: str,
                         msg_id: str = None) -> dict:
        """发送群消息（带 msg_id = 被动回复，不带 = 主动推送）"""
        kwargs = {"group_openid": group_openid, "msg_type": "0", "content": content}
        if msg_id:
            kwargs["msg_id"] = msg_id
        return await self.api.post_group_message(**kwargs)

    async def send_c2c(self, openid: str, content: str) -> dict:
        """发送私聊消息"""
        return await self.api.post_c2c_message(
            openid=openid, msg_type=0, content=content
        )

    # ========== 后台任务 ==========

    async def _heartbeat_loop(self):
        """心跳：每 30 秒刷新心跳文件"""
        hb_path = self.config.path.parent / ".heartbeat"
        while True:
            try:
                hb_path.write_text(str(time.time()), encoding="utf-8")
            except Exception:
                pass
            await asyncio.sleep(30)

    def shutdown(self):
        """优雅关闭"""
        for t in self._bg_tasks:
            t.cancel()
        print("[SHUTDOWN] 后台任务已取消")