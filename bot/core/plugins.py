"""插件系统 - 用户自定义指令"""
import asyncio
import importlib
import importlib.util
import sys
import traceback
from pathlib import Path
from typing import Any, Optional
from botpy.message import GroupMessage, C2CMessage
from core.logger import logger


class PluginCtx:
    """传给插件的上下文"""
    __slots__ = ("bot", "message", "group_id", "sender", "args", "text", "_cmd_name")

    def __init__(self, bot, message, group_id: str, sender: str,
                 args: list = None, text: str = ""):
        self.bot = bot
        self.message = message
        self.group_id = group_id
        self.sender = sender
        self.args = args or []
        self.text = text
        self._cmd_name = ""

    async def reply(self, text: str):
        """被动回复（不占配额），复用 events._safe_reply"""
        await self.bot.events._safe_reply(self.message, str(text))

    async def send(self, text: str):
        """主动发消息（占配额）"""
        if self.group_id:
            await self.bot.api.post_group_message(
                group_openid=self.group_id, msg_type=0, content=str(text)
            )
        else:
            await self.bot.api.post_c2c_message(
                openid=self.sender, msg_type=0, content=str(text)
            )


class PluginManager:
    """
    插件加载与管理。

    插件放在 qq_bot/plugins/ 目录下，每个 .py 文件是一个插件。
    插件模块里定义：
        COMMANDS = {
            "/指令名": handler_function,   # 可以是 async def 或 def
        }

    handler 签名：
        async def handler(ctx: PluginCtx):
            await ctx.reply("Hello!")
    """

    def __init__(self, bot, config):
        self.bot = bot
        self.config = config
        self._plugins: dict[str, dict] = {}
        self._plugin_dir: Path = Path(__file__).resolve().parent.parent / "plugins"
        self._last_sig: float = 0.0

    async def load_all(self):
        """加载/重载所有插件"""
        self._plugin_dir.mkdir(parents=True, exist_ok=True)
        self._plugins = {}

        for f in sorted(self._plugin_dir.glob("*.py")):
            if f.name.startswith("_"):
                continue
            name = f.stem
            mod_name = f"qqbot_plugin_{name}"

            # 移除旧模块
            sys.modules.pop(mod_name, None)

            try:
                spec = importlib.util.spec_from_file_location(mod_name, str(f))
                if spec is None or spec.loader is None:
                    logger.warning(f"[PLUGIN] {name}: 无法创建 spec")
                    continue
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = mod
                spec.loader.exec_module(mod)

                cmds = getattr(mod, "COMMANDS", {})
                if not isinstance(cmds, dict):
                    logger.warning(f"[PLUGIN] {name}: COMMANDS 不是 dict，跳过")
                    continue

                self._plugins[name] = {"cmds": cmds, "mod": mod}
                logger.info(f"[PLUGIN] 加载 {name}: {list(cmds.keys())}")

            except Exception as e:
                logger.error(f"[PLUGIN-ERR] {name}: {e}")
                traceback.print_exc()

        self._last_sig = self._plugin_sig()

    def _plugin_sig(self) -> float:
        """返回插件目录的最大 mtime，用于检测文件变化"""
        if not self._plugin_dir.exists():
            return 0.0
        max_t = 0.0
        for f in self._plugin_dir.glob("*.py"):
            try:
                max_t = max(max_t, f.stat().st_mtime)
            except OSError:
                pass
        return max_t

    async def dispatch(self, ctx: PluginCtx) -> bool:
        """
        尝试将消息分发到插件指令。
        返回 True 表示已处理（有插件匹配），False 表示没有插件匹配。
        """
        # 检测插件文件变化
        sig = self._plugin_sig()
        if sig != self._last_sig:
            logger.info("[PLUGIN] 检测到插件文件变化，重载...")
            await self.load_all()

        text = (ctx.text or "").strip()
        if not text or not text.startswith("/"):
            return False

        parts = text.split(" ", 1)
        cmd = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""
        ctx.args = [cmd] + ([rest] if rest else [])

        for name, data in self._plugins.items():
            handler = data["cmds"].get(cmd)
            if handler is None:
                continue

            try:
                if asyncio.iscoroutinefunction(handler):
                    await handler(ctx)
                else:
                    handler(ctx)
            except Exception as e:
                logger.error(f"[PLUGIN-ERR] {name}.{cmd}: {e}")
                traceback.print_exc()
                try:
                    await ctx.reply(f"[插件错误] {cmd}: {str(e)[:100]}")
                except Exception:
                    pass
            return True

        return False