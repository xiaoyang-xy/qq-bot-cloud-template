# -*- coding: utf-8 -*-
"""云端反向控制：让 App 通过 /api/command 直接驱动在线 QQ 机器人。
支持：点歌(music)、任意指令(command，如 切人设/操作 管理/AI 提问)、
群消息(group_send)、私聊(c2c_send)、状态查询(status)。
所有操作使用真实 botpy 连接，凭证由 X-Control-Secret 保护。
"""
import asyncio, json, time
from types import SimpleNamespace


class _FakeMessage:
    """伪装成 botpy GroupMessage / C2CMessage，直接复用 events.py 的业务逻辑。"""
    def __init__(self, group_openid="", user_openid="", content=""):
        self.group_openid = group_openid
        self.id = None
        self.content = content
        self.author = SimpleNamespace(
            user_openid=user_openid or "control_panel",
            member_openid=user_openid or "control_panel",
            nickname="小阳管家",
        )
        # 让 isinstance(message, GroupMessage) 判定为群消息
        try:
            from botpy.message import GroupMessage
            self.__class__ = GroupMessage
        except Exception:
            pass


async def dispatch(bots, payload: dict, ctrl_secret: str) -> dict:
    """执行一条控制指令。bots: list[QQBot]（已在线）。"""
    cmd = str(payload.get("command", "") or "").strip()
    arg = str(payload.get("arg", "") or "").strip()
    target = str(payload.get("target", "") or "").strip()  # 群 openid 或 用户 openid
    appid = str(payload.get("appid", "") or "").strip()

    if not bots:
        return {"ok": False, "error": "没有在线的机器人"}
    bot = next((b for b in bots if str(b.config.get("appid", "")) == appid), None) if appid else None
    if bot is None:
        bot = bots[0]
    if getattr(bot, "_started", False) is False and not getattr(bot, "_started", False):
        pass

    # 1) 查询在线机器人列表
    if cmd in ("status", "list"):
        return {"ok": True, "bots": [
            {"appid": str(b.config.get("appid", "")),
             "ready": bool(getattr(b, "_started", False))}
            for b in bots
        ]}

    # 2) 主动推送文本到群 / 私聊
    if cmd == "group_send":
        if not target or not arg:
            return {"ok": False, "error": "需要 target(群openid) 和 arg(内容)"}
        await bot.api.post_group_message(group_openid=target, msg_type=0, content=arg)
        return {"ok": True, "message": "已发送到群 " + target[:8]}

    if cmd == "c2c_send":
        if not target or not arg:
            return {"ok": False, "error": "需要 target(用户openid) 和 arg(内容)"}
        await bot.api.post_c2c_message(openid=target, msg_type=0, content=arg)
        return {"ok": True, "message": "已发送到私聊 " + target[:8]}

    # 3) 点歌 / 任意指令：走真实事件处理器
    if not target:
        return {"ok": False, "error": "请填写目标群 openid（target）"}
    text = ("点歌 " + arg) if cmd == "music" else (arg or cmd)
    if not text:
        return {"ok": False, "error": "指令内容为空"}

    msg = _FakeMessage(group_openid=target, content=text)
    handler = bot.events
    try:
        if cmd == "music":
            import music
            chat_key = "group:" + target
            mt = __import__("re").match(r"^\s*点\s*歌\s+(.+)$", text)
            kw = mt.group(1).strip() if mt else arg
            songs = await asyncio.to_thread(music.search_kugou_pages, kw, 7)
            if len(songs) < music.PAGE_SIZE:
                songs = await asyncio.to_thread(music.search_kugou, kw, 21)
            songs = music.rank_songs(songs, kw)
            if not songs:
                await bot.api.post_group_message(group_openid=target, msg_type=0,
                                                 content=f"没搜到《{kw}》，换个说法再试试～")
                return {"ok": True, "message": f"没搜到《{kw}》"}
            music.begin_session(chat_key, songs, kw, searched_pages=7)
            md, kb = music.build_menu(chat_key, songs, kw, 0)
            ok = await music._send_menu_card(bot, msg, md, kb)
            if not ok:
                lines = [f"{i+1}. {s['name']} - {s['artists']}" for i, s in enumerate(songs[:7])]
                await bot.api.post_group_message(group_openid=target, msg_type=0,
                                                 content="🎵《%s》可选（3分钟内回数字选歌）：\n%s" % (kw, "\n".join(lines)))
            return {"ok": True, "message": f"已发送《{kw}》点歌菜单（{len(songs)} 首）"}

        # 其他指令：复用完整事件处理器（AI/人设/群管/关键词/插件）
        await handler._handle_group_message(msg, is_at=True)
        return {"ok": True, "message": "已执行：" + text[:60]}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
