"""事件处理器 - 消息路由与业务逻辑

消息处理优先级（从高到低）：
  1. 去重检查
  2. 用户黑名单
  3. 插件指令 (/xxx)
  4. 关键词规则
  5. @状态门（非@消息 且 配置不允许 且 无图 → 跳过）
  6. AI 回复（兜底）
"""
import asyncio
import time
from typing import Any, Optional

from botpy.message import GroupMessage, C2CMessage

from core.config import Config
from core.logger import logger
from core.ai import AIBridge
from core.plugins import PluginCtx
from core.rules import RuleEngine
import voice
import stickers
import music
import persona
import bili_video


class EventHandler:
    def __init__(self, bot, config: Config):
        self.bot = bot
        self.config = config
        self.ai = AIBridge(config)
        self.rules = RuleEngine(config)
        self._dedup: dict = {}

    # ========== 群消息入口（由 bot.py 注册）==========

    def _content_mentions_bot(self, message) -> bool:
        """判断群里这条消息是否 @ 机器人自己：
        1) 事件名 group_at_message_create → is_at=True
        2) content 里首个 <@openid> 且在已知 bot_openids 中 → True
        3) 还没配置 bot_openids 时，只要 content 开头有 <@...> 就视为 @ 我
        """
        import re
        text = (getattr(message, 'content', None) or '')
        mentions = [x for x in re.findall(r'<@([^>]+)>', text) if x]
        if not mentions:
            return False
        ids = set(str(x) for x in (getattr(self.bot, 'bot_openids', None) or []))
        ids |= set(str(x) for x in self._bot_openids())
        try:
            ids |= set(str(x) for x in (self.config.get('bot_openids') or []))
        except Exception:
            pass
        if ids:
            return any(m in ids for m in mentions)
        # 未配置 bot_openids：开头@了人（且不是纯@别人闲聊）先当作@我，宁可多回不可全哑
        return bool(re.match(r"^\s*<@[^>]+>", text))

    async def on_group_message_at(self, message: GroupMessage):
        """群里 @ 机器人的消息"""
        await self._handle_group_message(message, is_at=True)

    async def on_group_message_plain(self, message: GroupMessage):
        """群里普通消息（非@；但 content 含 <@机器人openid> 时按 @ 处理）"""
        await self._handle_group_message(message, is_at=self._content_mentions_bot(message))

    async def on_c2c_message(self, message: C2CMessage):
        if not self.config.global_enabled():  # GATE-TOTAL-C2C
            return
        """私聊消息"""
        self.config.reload_if_changed()
        openid = message.author.user_openid or ""
        text = (message.content or "").strip()
        logger.info(f"[C2C] uid={openid[:8]}... text={text[:60]!r}")

        event_id = getattr(message, "event_id", None) or getattr(message, "id", None)
        if event_id and self._is_duplicate(event_id):
            return
        if self._is_blacklisted(openid):
            return

        # 插件指令
        if text.startswith("/"):
            args = text[1:].split(" ") if text else []
            ctx = PluginCtx(self.bot, message, "", openid, args=args, text=text)
            if await self.bot.plugins.dispatch(ctx):
                return

        # 关键词规则
        reply = self.rules.match(text) if self.config.feature_enabled("keywords") else None  # GATE-C2C-keywords
        if reply:
            await self._safe_reply(message, reply)
            return

        # 群管理面板：私聊发「操作 管理」也弹面板（C2C卡片），群操作指令仍需进群使用
        import re as _re_adm
        if _re_adm.match(r"^\s*操作\s+管理\s*$", text) and self.config.feature_enabled("group_admin"):
            if self._is_owner(openid):
                import group_admin
                await group_admin.send_menu(self.bot, message)
            return

        # 人设切换：「操作 切人设」/「切人设」/ 回数字选人设
        if self.config.feature_enabled("persona") and await self._try_persona(message, text, openid):  # GATE-C2C-persona
            return

        # 点歌（酷狗概念版）：「点歌 歌名 [歌手]」
        if self.config.feature_enabled("music") and await self._try_music(message, text, openid):  # GATE-C2C-music
            return

        # 摄像头（现场抓图/录像）
        if self.config.feature_enabled("camera") and await self._try_camera(message, text, openid):  # GATE-C2C-camera
            return

        # B站视频：「发视频 关键词」
        if self.config.feature_enabled("bili_video") and await self._try_bili(message, text, openid):  # GATE-C2C-bili_video
            return

        # 链接解析：「解析 <链接>」
        if self.config.feature_enabled("link_parser") and await self._try_parse_link(message, text, openid):  # GATE-C2C-link_parser
            return

        # 画图：「画图 要求」
        if self.config.feature_enabled("draw") and await self._try_draw(message, text, openid):  # GATE-C2C-draw
            return

        # AI 回复
        ai_cfg = self.config.get("ai", {})
        if ai_cfg.get("enabled", True) and self.config.feature_enabled("ai_chat"):  # GATE-C2C-ai_chat
            # 识别用户发的图，拼进上下文
            c2c_images = self._extract_images(message)
            vision = await self._recognize_images(message, c2c_images)
            full_text = (text + "\n" + vision).strip() if vision else text
            response = await self.ai.chat(full_text, sender_openid=openid, group_openid="")
            if response:
                await self._safe_reply(message, response)
                # 跟一张表情包
                await self._stick(message, response, openid)
                # 跟一条语音（口语化）
                await self._speak(message, response)

    # ========== 群消息核心逻辑 ==========

    async def _bili_notify(self, message, text: str):
        """B站流程专用：主动推送(msg_seq)，避免同一msg_id多次被动回复被去重。"""
        import music as _m
        try:
            seq = _m._next_seq()
            if isinstance(message, GroupMessage):
                await self.bot.api.post_group_message(
                    group_openid=message.group_openid, msg_type=0, content=str(text), msg_seq=seq)
            else:
                await self.bot.api.post_c2c_message(
                    openid=message.author.user_openid, msg_type=0, content=str(text), msg_seq=seq)
            logger.info(f"[BILI-NOTIFY] {str(text)[:40]!r}")
        except Exception as e:
            logger.error(f"[BILI-NOTIFY-ERR] {type(e).__name__}: {e}")

    async def _handle_group_message(self, message: GroupMessage, is_at: bool):
        """群消息统一处理逻辑"""
        if not self.config.global_enabled():  # GATE-TOTAL-GROUP
            return
        self.config.reload_if_changed()

        group_openid = message.group_openid or ""
        member_openid = message.author.member_openid or ""
        text = (message.content or "").strip()
        # 管理员指令统一格式：「@机器人 操作 踢 @某人」→ 先去开头@标签，再剥「操作」前缀
        import re as _re
        _clean = _re.sub(r"^\s*<@[^>]+>\s*", "", text)  # 去掉开头的@机器人(openid标签)
        _clean = _re.sub(r"^\s*@[^\s]+\s+", "", _clean)  # 兼容@昵称文本
        _op = _re.match(r"^\s*操作\s+(.+)$", _clean, _re.I | _re.S)
        cmd_text = _op.group(1).strip() if _op else _clean
        images = self._extract_images(message)

        logger.info(
            f"[GROUP] gid={group_openid} uid={member_openid} "
            f"at={is_at} bot_ids={getattr(self.bot, 'bot_openids', [])} "
            f"text={text[:60]!r} images={len(images)}"
        )

        # ① 去重
        event_id = getattr(message, "event_id", None) or getattr(message, "id", None)
        if event_id and self._is_duplicate(event_id):
            logger.debug(f"[DEDUP] 重复消息跳过 id={event_id}")
            return

        # ② 黑名单
        if self._is_blacklisted(member_openid):
            logger.debug(f"[BLACKLIST] 用户 {member_openid[:8]} 在黑名单，跳过")
            return

        # ③ 插件指令（/xxx）
        if text.startswith("/"):
            args = text[1:].split(" ") if text else []
            ctx = PluginCtx(self.bot, message, group_openid, member_openid,
                            args=args, text=text)
            if await self.bot.plugins.dispatch(ctx):
                return

        # ③-b 群管理（仅主人）：「管理」弹菜单 / 管理指令执行 —— 放在其他功能之前
        if self.config.feature_enabled("group_admin") and await self._try_group_admin(message, cmd_text, group_openid, member_openid):  # GATE-GRP-group_admin
            return

        # ④ 关键词规则
        rules_cfg = self.config.get("rules", {})
        reply_non_at = rules_cfg.get("reply_non_at", False)

        # 点歌（酷狗概念版）—— 放在 NOAT 门之前：群里选歌回数字/翻页不带 @
        # 人设切换 —— 放在 NOAT 门之前：群里切人设/回数字选人设
        # 功能指令统一用 cmd_text（已剥掉开头@机器人标签 + 操作前缀），
        # 这样「@机器人5」「@机器人 点歌 晴天」和纯数字/纯指令效果一致
        if self.config.feature_enabled("persona") and await self._try_persona(message, cmd_text, group_openid):  # GATE-GRP-persona
            return

        if self.config.feature_enabled("music") and await self._try_music(message, cmd_text, group_openid):  # GATE-GRP-music
            return

        # 摄像头（现场抓图/录像）—— 放在 NOAT 门之前
        if self.config.feature_enabled("camera") and await self._try_camera(message, cmd_text, group_openid):  # GATE-GRP-camera
            return

        # 链接解析：「解析 <链接>」—— 放在各功能之前（关键词专属）
        if self.config.feature_enabled("link_parser") and await self._try_parse_link(message, cmd_text, group_openid):  # GATE-GRP-link_parser
            return

        # B站视频：「发视频 关键词」—— 放在 NOAT 门之前（群里回数字/翻页不带@）
        if self.config.feature_enabled("bili_video") and await self._try_bili(message, cmd_text, group_openid):  # GATE-GRP-bili_video
            return

        # 画图：「画图 要求」—— 放在 NOAT 门之前
        if self.config.feature_enabled("draw") and await self._try_draw(message, cmd_text, group_openid):  # GATE-GRP-draw
            return

        if is_at or reply_non_at:
            reply = self.rules.match(text) if self.config.feature_enabled("keywords") else None  # GATE-GRP-keywords
            if reply:
                await self._safe_reply(message, reply)
                return

        # ⑤ 主人门禁
        #  - 非主人 + 没@我 → 跳过
        #  - 主人 + 没@我 + @了别人 → 静默不抢话
        #  - 主人 + 没@我 + 没@任何人 → 强制回
        owner = self._is_owner(member_openid)
        has_owner = bool(self.config.get('owner_openids') or self.config.get('owner_openid'))
        if not is_at:
            if not has_owner:
                # 没有配置主人/好友：默认群里都可聊，避免全新部署后全员静默
                logger.info("[NO-OWNER] 未配置主人，默认允许群聊 uid=%s text=%r", member_openid[:8], text[:40])
            elif not owner:
                if not reply_non_at and not images:
                    logger.info("[NOAT] 非主人没@我，跳过 uid=%s text=%r", member_openid[:8], text[:40])
                    return
            else:
                import re
                at_ids = [x for x in re.findall(r"<@([^>]+)>", text or "") if x]
                bot_openids = set(str(x) for x in (getattr(self.bot, 'bot_openids', None) or []))
                bot_openids |= set(str(x) for x in self._bot_openids())
                others = [oid for oid in at_ids if oid != member_openid and oid not in bot_openids]
                if others:
                    logger.info("[OWNER-SILENT] 主人@了别人(%d人)，不抢话", len(others))
                    return
                logger.info("[OWNER-BYPASS] 主人未@他人，放行 uid=%s", member_openid[:8])
        # 继续走下面的流程（AI/规则等）

        # ⑥ AI 回复（兜底）
        ai_cfg = self.config.get("ai", {})
        if ai_cfg.get("enabled", True) and self.config.feature_enabled("ai_chat"):  # GATE-GRP-ai_chat
            # 先把用户发的图识别成文字，拼进上下文（让 AI 真看懂图）
            vision = await self._recognize_images(message, images)
            full_text = (text + "\n" + vision).strip() if vision else text
            response = await self.ai.chat(
                full_text,
                sender_openid=member_openid,
                group_openid=group_openid,
            )
            if response:
                await self._safe_reply(message, response)
                # 跟一张表情包
                await self._stick(message, response, group_openid)
                # 跟一条语音（口语化）
                await self._speak(message, response)
            else:
                await self._safe_reply(message, "我现在没法回答这个问题，请稍后再试。")
        else:
            logger.debug("[AI-OFF] AI 已关闭且无规则命中，不回复")

    # ========== 群成员事件 ==========

    async def on_group_member_add(self, event):
        """新成员入群"""
        gid = getattr(event, "group_openid", "") or ""
        mid = getattr(event, "member_openid", "") or ""
        logger.info(f"[MEMBER-ADD] gid={gid[:8]} uid={mid[:8]}")

    async def on_group_add_robot(self, event):
        """机器人被拉入群"""
        gid = getattr(event, "group_openid", "") or ""
        logger.info(f"[SELF-JOIN] 机器人被拉入群 gid={gid[:8]}")

    async def on_group_join_request(self, event):
        """入群申请：自动发卡片通知到群里（带通过/拒绝按钮，仅主人可点）。"""
        gid = getattr(event, "group_openid", "") or ""
        mid = getattr(event, "member_openid", "") or ""
        jid = getattr(event, "join_request_id", "") or ""
        username = getattr(event, "username", "") or ""
        verify = getattr(event, "verify_info", {}) or {}
        vm = verify.get("verify_message", "") or verify.get("method", "")
        source = getattr(event, "apply_source", "")
        risk = getattr(event, "risk_tips", "")
        auto = getattr(event, "auto_approved", {}) or {}
        logger.info(f"[JOIN-REQ] gid={gid[:8]} uid={mid[:8]} name={username!r} jid={jid[:16]} auto={bool(auto)}")

        if auto:
            return  # 自动审批通过的不用通知

        import group_admin
        key = group_admin.save_apply(gid, mid, jid, username, vm)
        src_cn = "被邀请" if source == "invited" else "主动申请"
        risk_line = ("\n> ⚠️ " + risk[:60]) if risk else ""
        md = (
            "# 🚨 有新的入群申请\n"
            f"**申请人**：{username or '未知'} `{mid[:12]}`\n"
            f"**来源**：{src_cn}\n"
            f"**验证消息**：{vm or '（无）'}{risk_line}\n\n"
            f"> 审批编号 **{key}** · 主人点按钮回填指令后发送（操作 审）"
        )
        # 按钮回填审批指令（enter=False 回填，主人确认后发送）
        btn_rows = []
        if jid and mid:
            btn_rows.append({"buttons": [
                {"id": "1", "render_data": {"label": "✅ 通过", "visited_label": "✅ 通过", "style": 1},
                 "action": {"type": 2, "permission": {"type": 2}, "click_limit": 10,
                            "data": f"操作 审 通过 {key}", "enter": False,
                            "at_bot_show_channel_list": False}},
                {"id": "2", "render_data": {"label": "❌ 拒绝", "visited_label": "❌ 拒绝", "style": 1},
                 "action": {"type": 2, "permission": {"type": 2}, "click_limit": 10,
                            "data": f"操作 审 拒绝 {key}", "enter": False,
                            "at_bot_show_channel_list": False}},
            ]})
        keyboard = {"content": {"rows": btn_rows}} if btn_rows else None
        kw = {"msg_type": 2, "markdown": {"content": md}}
        if keyboard:
            kw["keyboard"] = keyboard
        try:
            await group_admin.send_proactive_card(gid, md, keyboard)
            logger.info("[JOIN-REQ] 已发群通知 gid=%s", gid[:8])
        except Exception as e:
            logger.error("[JOIN-REQ] 发通知失败: %s", e)
            # 降级纯文本
            try:
                await self.bot.api.post_group_message(
                    group_openid=gid, msg_type=0,
                    content=f"🚨 入群申请：{username} ({mid[:12]}) 验证：{vm} — 发送「操作 申请列表」查看")
            except Exception as e2:
                logger.error("[JOIN-REQ] 降级也失败: %s", e2)

    # ========== 工具方法 ==========

    async def _try_group_admin(self, message, text: str, group_openid: str, member_openid: str) -> bool:
        """群管理指令（仅主人）。「管理」弹菜单，其余指令执行后回结果。
        支持 @机器人开头 + @目标成员：`@我要吃饱 踢 @不想说`（直接把 @ 的 openid 当目标）。"""
        import re
        import group_admin
        raw = (text or "").strip()

        # ① 拆出所有 <@openid>：bot 自己的丢弃，其余视为「目标成员」
        at_ids = [x for x in re.findall(r"<@([^>]+)>", raw) if x]
        bot_ids = set(self._bot_openids())
        targets = [oid for oid in at_ids if oid not in bot_ids and oid != member_openid]
        # ② 去掉所有 @ 标签，得到纯文字指令（开头 @机器人不再干扰）
        t = re.sub(r"<@[^>]+>", "", raw).strip()
        t = re.sub(r"\s+", " ", t)
        first = t.split()[0] if t else ""
        if first not in group_admin.COMMANDS:
            return False
        if not self._is_owner(member_openid):
            logger.debug("[ADM-DENY] 非主人 %s 尝试管理指令，静默", member_openid[:8])
            return True  # 静默吞掉，不交给 AI
        if first in ("申请列表", "requests", "reqs"):
            await group_admin.send_apply_list_card(self.bot, group_openid)
            return True
        if first == "管理":
            await group_admin.send_menu(self.bot, message)
            return True

        # ③ 把 @到的目标 openid 补进指令参数末尾（如「踢」→「踢 <openid>」）
        if targets and first not in ("管理", "申请列表", "requests", "reqs", "黑名单", "bls", "审", "sa"):
            parts = t.split()
            # 判断指令是否已带 openid（长度足够且第2项是 32 位 hex）
            has_id = any(re.fullmatch(r"[0-9A-Fa-f]{32}", p) for p in parts[1:])
            if not has_id:
                parts = t.split()
                if first in ("审批", "approve", "join"):
                    # 审批：openid 补末尾（审批 通过 <join_id> <openid>）
                    parts.append(targets[0])
                else:
                    # 踢/禁/解禁/拉黑：openid 插到功能名后面
                    parts.insert(1, targets[0])
                t = " ".join(parts)
                logger.info("[ADM] @目标补齐: %s", t[:80])

        result = await group_admin.handle_command(t, group_openid)
        await self._safe_reply(message, result)
        return True

    async def _try_music(self, message, text: str, chat_key: str) -> bool:
        """检测「点歌 歌名 [歌手]」触发酷狗点歌。命中返回 True（已处理，调用方应 return）。"""
        m_cfg = self.config.get("music", {})
        if not m_cfg.get("enabled", True):
            return False
        import re

        # ── 情况A：「点歌 歌名 [歌手]」→ 搜索 → 发带大肥鱼的菜单卡片 ──
        mt = re.match(r"^\s*点\s*歌\s+(.+)$", text, re.I)
        if mt:
            kw = mt.group(1).strip()
            if not kw:
                await self._safe_reply(message, "点歌要带歌名哦，比如「点歌 晴天」或「点歌 晴天 周杰伦」～")
                return True
            try:
                import asyncio
                # 多页搜索凑够 ≥7 页菜单(每页7首=49首起)，保证"最少7页"
                songs = await asyncio.to_thread(music.search_kugou_pages, kw, 7)
                if len(songs) < music.PAGE_SIZE:
                    # 冷僻词凑不够，退回单页
                    songs = await asyncio.to_thread(music.search_kugou, kw, 21)
                songs = music.rank_songs(songs, kw)
                if not songs:
                    await self._safe_reply(message, f"没搜到《{kw}》，换个说法再试试？比如「点歌 {kw} 歌手名」～")
                    return True
                music.begin_session(chat_key, songs, kw, searched_pages=7)
                md, kb = music.build_menu(chat_key, songs, kw, 0)
                ok = await music._send_menu_card(self.bot, message, md, kb)
                if not ok:
                    lines = [f"{i + 1}. {s['name']} - {s['artists']} · {music._fmt_dur(s['durationMs'])}"
                             for i, s in enumerate(songs[:7])]
                    await self._safe_reply(
                        message, f"🎵《{kw}》可选（回数字选歌，1-{len(songs)}）：\n" + "\n".join(lines))
                logger.info(f"[MUSIC] 点歌《{kw}》命中 {len(songs)} 首，发菜单第1页")
                return True
            except Exception as e:
                logger.error(f"[MUSIC-ERR] {type(e).__name__}: {e}")
                await self._safe_reply(message, "点歌出错了，稍后再试试～")
                return True

        # ── 情况B：有 pending 菜单时，回数字选歌 / next·prev 翻页 ──
        pend = music.peek(chat_key)
        if not pend:
            # 没有 pending（或 3 分钟过期被清除）：不再提示过期，纯数字也直接交给规则/AI 闲聊。
            return False  # 没有过期菜单也不是点歌相关，交给规则/AI
        kind, arg = music.parse_choice(chat_key, text)
        if kind == "none":
            return False  # 不是点歌相关，交给规则/AI

        import asyncio
        songs, kw2 = pend["songs"], pend["kw"]
        page = pend["page"]
        try:
            if kind == "next":
                # 懒加载：翻到最后一页(第7页)时, 把第7页后面的缓存搜索追加进来, 让用户能继续往后翻
                tp_now = music.total_pages(songs)
                if page + 1 >= tp_now - 1:
                    start_page = pend.get("searched_pages", 7) + 1
                    try:
                        new_songs, fetched_to = await asyncio.to_thread(
                            music.kugou_append, kw2, start_page, songs, 10)
                        if new_songs:
                            songs.extend(new_songs)
                            songs = music.rank_songs(songs, kw2)
                            pend["songs"] = songs
                            pend["searched_pages"] = fetched_to or start_page
                            logger.info(f"[MUSIC-LOAD] 懒加载第{start_page}页起追加 {len(new_songs)} 首, 现共 {len(songs)} 首")
                        else:
                            logger.info(f"[MUSIC-LOAD] 第{start_page}页起无更多结果, 到顶了")
                    except Exception as e:
                        logger.error(f"[MUSIC-LOAD] 懒加载失败: {type(e).__name__}: {str(e)[:80]}")
                page = page + 1 if page + 1 < music.total_pages(songs) else 0
                pend["page"] = page
                music.touch(chat_key)
                md, kb = music.build_menu(chat_key, songs, kw2, page)
                ok = await music._send_menu_card(self.bot, message, md, kb)
                if not ok:
                    st = page * music.PAGE_SIZE
                    lines = [f"{i + st + 1}. {s['name']} - {s['artists']} · {music._fmt_dur(s['durationMs'])}"
                             for i, s in enumerate(songs[st:st + music.PAGE_SIZE])]
                    await self._safe_reply(message, f"第 {page + 1}/{music.total_pages(songs)} 页（3分钟内有效）：\n" + "\n".join(lines))
                return True
            if kind == "prev":
                page = max(0, page - 1)
                pend["page"] = page
                music.touch(chat_key)
                md, kb = music.build_menu(chat_key, songs, kw2, page)
                ok = await music._send_menu_card(self.bot, message, md, kb)
                if not ok:
                    st = page * music.PAGE_SIZE
                    lines = [f"{i + st + 1}. {s['name']} - {s['artists']} · {music._fmt_dur(s['durationMs'])}"
                             for i, s in enumerate(songs[st:st + music.PAGE_SIZE])]
                    await self._safe_reply(message, f"第 {page + 1}/{music.total_pages(songs)} 页：\n" + "\n".join(lines))
                return True
            # 选歌
            song = music.song_by_index(songs, arg)
            if not song:
                await self._safe_reply(message, f"超出范围啦，这首菜单里 1-{len(songs)} 都行～")
                return True
            music.pop(chat_key)
            await music.deliver_song(self.bot, message, song, say_voice=True)
            logger.info(f"[MUSIC] 选中第 {arg} 首《{song['name']}》-{song['artists']}，发语音+封面+卡片")
            return True
        except Exception as e:
            logger.error(f"[MUSIC-ERR] {type(e).__name__}: {e}")
            await self._safe_reply(message, "选歌出错了，稍后再试试～")
            return True

    # ========== 人设切换 ==========
    async def _try_persona(self, message, text: str, chat_key: str) -> bool:
        """检测「操作 切人设」/「切人设」→ 弹菜单；或菜单 pending 时回数字/人设名 → 切换。
        命中返回 True（已处理，调用方 return）。"""
        import re
        t = (text or "").strip()
        # ── 情况A：「操作 切人设」/「切人设」→ 弹选择菜单卡片 ──
        if re.match(r"^(?:操作\s+)?切人设\s*$", t, re.I):
            try:
                ok = await persona.send_menu_card(self.bot, message, chat_key)
                if not ok:
                    # 卡片发送失败退化为纯文字
                    lines = [f"{k}. {persona.PERSONAS[k]['name']} · {persona.PERSONAS[k]['desc']}"
                             for k in persona._ORDER]
                    await self._safe_reply(
                        message, "🐾 切人设（回数字选，5分钟内有效）：\n" + "\n".join(lines))
                logger.info(f"[PERSONA] 发切人设菜单 (chat={chat_key[:16]})")
                return True
            except Exception as e:
                logger.error(f"[PERSONA-ERR] {type(e).__name__}: {e}")
                await self._safe_reply(message, "切人设菜单出错了，稍后再试～")
                return True

        # ── 情况B：菜单 pending 时，回数字/人设名 → 切换 ──
        if not persona.peek_menu(chat_key):
            return False  # 没在选人设，交给点歌/规则/AI
        key = persona.parse_choice(chat_key, t)
        if key == "none":
            return False  # 不是人设选择，交回其他处理器
        ok, name = persona.switch(key)
        persona.clear_menu(chat_key)
        if not ok:
            await self._safe_reply(message, f"没找到这个人设，发「切人设」看菜单～")
            return True
        # 清空该会话 AI 历史，让新人设立即生效（避免旧人设上下文残留）
        try:
            if getattr(message, "group_openid", None):
                # 群：清该群所有成员的历史会话
                for k in list(self.ai._history.keys()):
                    if k.startswith(chat_key + ":"):
                        self.ai._history.pop(k, None)
            else:
                self.ai.clear_session(chat_key, "")
        except Exception as e:
            logger.warning(f"[PERSONA] 清历史失败(不影响切换): {e}")
        logger.info(f"[PERSONA] 切换到「{name}」(chat={chat_key[:16]})")
        await self._safe_reply(message, f"🐾 已切到「{name}」，人设立即生效～")
        return True

    async def _stick(self, message, text: str, chat_key: str):
        """AI 回复后按情绪跟一张大肥鱼表情包。失败静默，不阻塞主回复。"""
        s_cfg = self.config.get("sticker", {})
        if not s_cfg.get("enabled", True):
            return
        if not s_cfg.get("after_ai_reply", True):
            return
        # 概率控制（默认 100%）
        chance = int(s_cfg.get("chance", 100))
        import random
        if random.randint(1, 100) > chance:
            return
        try:
            import asyncio
            # 判断情绪（关键词优先，不额外调 AI，保持轻量）
            if self.config.feature_enabled("stickers"):  # GATE-GRP-stickers
                emotion = stickers.pick_emotion(text)
                sticker = stickers.pick_sticker(emotion, chat_key)
                await stickers.send_sticker(self.bot, message, sticker)
            logger.info(f"[STICKER] 已发「{sticker.get('name', sticker['id'])}」(情绪={emotion})")
        except Exception as e:
            logger.error(f"[STICKER-ERR] {type(e).__name__}: {e}")

    async def _recognize_images(self, message, images: list) -> str:
        """把用户发的图片识别成文字描述，拼进 AI 上下文。无图/识别失败返回空串。"""
        if not images:
            return ""
        try:
            import asyncio
            # 一次最多看 2 张，控制成本
            urls = images[:2]
            descs = []
            for u in urls:
                data = await asyncio.to_thread(self._fetch_image, u)
                if not data:
                    continue
                desc = await asyncio.to_thread(
                    stickers.describe_image, self.config, data, "", 30
                )
                if desc:
                    descs.append(desc)
            if not descs:
                return ""
            joined = "；".join(descs)
            logger.info(f"[SEE-IMG] 识别 {len(urls)} 张图: {joined[:80]}")
            return f"\n[用户发了 {len(urls)} 张图，画面内容：{joined}]"
        except Exception as e:
            logger.error(f"[SEE-IMG-ERR] {type(e).__name__}: {e}")
            return ""

    @staticmethod
    def _fetch_image(url: str, timeout: int = 25) -> bytes:
        """下载图片字节（支持 http(s) 公网直链）。失败返回空。"""
        import urllib.request
        import urllib.parse
        if not url or not url.lower().startswith(("http://", "https://")):
            return b""
        req = urllib.request.Request(
            url, headers={"User-Agent": "qq-bot/1.0"}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            logger.error(f"[IMG-DL] {type(e).__name__}: {str(e)[:100]} url={url[:80]}")
            return b""

    async def _speak(self, message, text: str):
        """AI 回复后跟一条语音（口语化真人 TTS，带声调）。失败静默，不阻塞主回复。"""
        v_cfg = self.config.get("voice", {})
        if not v_cfg.get("enabled", True):
            return
        if not v_cfg.get("after_ai_reply", True):
            return
        try:
            import asyncio
            voice_name = v_cfg.get("voice", "温柔女友")
            # 生成 SILK 放线程池（ffmpeg+silkenc 是同步子进程）
            chunks = await asyncio.to_thread(voice.gen_silk, text, voice_name, True)
            if not chunks:
                return
            for i, silk in enumerate(chunks):
                await voice.send_voice(self.bot, message, silk, i)
            logger.info(f"[VOICE] 已发 {len(chunks)} 段语音 (音色={voice_name})")
        except Exception as e:
            logger.error(f"[VOICE-ERR] {type(e).__name__}: {e}")

    async def _safe_reply(self, message, text: str):
        """
        安全回复。
        不用 message.reply() —— 它会把 msg_type 传成字符串、且把 None 默认参数
        一并打包发给腾讯服务器，导致 40011007 协议错误。
        这里直接调 api.post_*，只传必需参数，msg_type 用整数 0。
        带 msg_id 走被动回复（不占配额），无 msg_id 走主动推送。
        """
        try:
            if isinstance(message, GroupMessage):
                gid = message.group_openid
                mid = getattr(message, "id", None)
                if mid:
                    await self.bot.api.post_group_message(
                        group_openid=gid, msg_type=0, content=str(text),
                        msg_id=mid,
                    )
                else:
                    await self.bot.api.post_group_message(
                        group_openid=gid, msg_type=0, content=str(text),
                    )
            elif isinstance(message, C2CMessage):
                uid = message.author.user_openid
                mid = getattr(message, "id", None)
                if mid:
                    await self.bot.api.post_c2c_message(
                        openid=uid, msg_type=0, content=str(text),
                        msg_id=mid,
                    )
                else:
                    await self.bot.api.post_c2c_message(
                        openid=uid, msg_type=0, content=str(text),
                    )
            else:
                # 未知消息类型，fallback
                await message.reply(msg_type=0, content=str(text))
            logger.info(f"[REPLY-OK] {str(text)[:50]!r}")
        except Exception as e:
            logger.error(f"[REPLY-ERR] {type(e).__name__}: {e}")

    # ========== 摄像头 ==========

    async def _try_draw(self, message, text: str, chat_key: str) -> bool:
        """画图：「画图 要求」→ 调用用户自配的文生图接口 → 发图片。"""
        import re as _re
        import asyncio
        t = (text or "").strip()
        m = _re.match(r'^(?:操作\s+)?(?:画图|画一?张|生成图片?|文生图)\s+(.+)$', t)
        if not m:
            return False
        prompt = m.group(1).strip()
        if not prompt:
            await self._safe_reply(message, '画图要带要求哦，比如「画一只橘猫」~')
            return True
        try:
            import draw as draw_mod
        except Exception as e:
            logger.error('[DRAW-ERR] 模块加载失败: %s' % e)
            await self._safe_reply(message, '画图模块暂时不可用：' + str(e)[:40])
            return True
        if not draw_mod.is_configured(self.config):
            await self._safe_reply(message, '画图还没配置好：请设置画图接口的地址和密钥（或对话 AI 的密钥）。')
            return True
        await self._safe_reply(message, '收到，正在画「' + prompt[:40] + '」，稍等～')
        try:
            img, model = await asyncio.wait_for(
                asyncio.to_thread(draw_mod.generate_image_sync, prompt, self.config),
                timeout=150)
        except asyncio.TimeoutError:
            await self._safe_reply(message, '画图画太久超时了，换个简单点的要求再试～')
            return True
        except Exception as e:
            logger.error('[DRAW-ERR] %s' % e)
            await self._safe_reply(message, '画图失败：' + str(e)[:60])
            return True
        try:
            import music as music_mod
            import time as _t
            fname = 'draw_%d.png' % int(_t.time())
            await music_mod._send_image(self.bot, message, img, fname)
            logger.info('[DRAW-OK] %s -> %s (%dKB, model=%s)' % (
                prompt[:30], fname, len(img) // 1024, model))
        except Exception as e:
            logger.error('[DRAW-SEND-ERR] %s' % e)
            await self._safe_reply(message, '图画好了但发送失败：' + str(e)[:40])
        return True

    async def _try_camera(self, message, text: str, chat_key: str) -> bool:
        """检测「操作 摄像头 地名 [时长]」或「摄像头 地名 [时长]」"""
        import re as _re
        t = text.strip()
        # 匹配: 操作 摄像头 XX / 摄像头 XX
        m = _re.match(r'^(?:操作\s+)?摄像头\s+(.+)$', t)
        if not m:
            return False
        place_arg = m.group(1).strip()
        if not place_arg:
            await self._safe_reply(message, '摄像头要带地名哦，比如「摄像头 纽约」~')
            return True
        # 检测时长
        dur_m = _re.search(r'(\d+)\s*(?:秒|分钟|min|分)', place_arg)
        seconds = 0
        if dur_m:
            val = int(dur_m.group(1))
            if '秒' in place_arg:
                seconds = val
            else:
                seconds = val * 60
        # 去掉时长部分
        place = _re.sub(r'\d+\s*(?:秒|分钟|min|分)', '', place_arg).strip()
        if not place:
            place = '随机'
        if seconds > 0:
            await self._do_cam_record(message, chat_key, place, seconds)
        else:
            await self._do_cam_show(message, chat_key, place)
        return True

    async def _do_cam_show(self, message, chat_key: str, place: str) -> bool:
        import os, _live_grab, _imgsize, music as music_mod
        try:
            path, cam_info = _live_grab.live_grab(place)
        except Exception as e:
            logger.error('[CAM-ERR] live_grab failed: %s' % e)
            await self._safe_reply(message, '摄像头匹配出了问题：' + str(e)[:40])
            return True
        if not path:
            await self._safe_reply(message,
                '\U0001F4F7「' + place + '」现在抓不到画面（CDN超时或被白名单挡）。\n'
                '换个机位试试，比如「摄像头 悉尼 海滩」或「摄像头 挪威 极光」~')
            return True
        try:
            data = open(path, 'rb').read()
            fname = 'camera_' + os.path.basename(path)
            desc = _live_grab.describe_cam(cam_info)
            w, h = _imgsize.image_size(path)
            res_str = '（画质 %dx%d）' % (w, h) if (w and h) else ''
            country_code = str(cam_info.get('country', '')).upper()
            from _region_alias import COUNTRY_CN
            country_cn = COUNTRY_CN.get(country_code, cam_info.get('country', '?'))
            await music_mod._send_image(self.bot, message, data, fname)
            await self._safe_reply(message,
                '\U0001F4F7 刚现场抓的「' + desc + res_str + '\n'
                + '（%d KB，现场直连 %s，抓取于 %s 北京时间）' % (
                    len(data)//1024, country_cn, _live_grab.now_beijing()))
            logger.info('[CAM-LIVE] %s -> %s (%dKB)' % (place, desc, len(data)//1024))
        except Exception as e:
            logger.error('[CAM-LIVE-IMG-ERR] %s' % e)
            await self._safe_reply(message, '图抓到了但发失败：' + str(e)[:40])
        _live_grab.cleanup_after_send(path)
        return True

    async def _do_cam_record(self, message, chat_key: str, place: str, seconds: int) -> bool:
        import asyncio, os, time, _live_grab, send_video
        gid = getattr(message, 'group_openid', None) or ''
        if not gid:
            await self._safe_reply(message, '摄像头视频只能存群文件，私聊发不了，去群里发～')
            return True
        dur_desc = ('%d分钟' % (seconds // 60)) if seconds >= 60 else ('%d秒' % seconds)
        job_id = 'cam_%d' % int(time.time())
        msg = '开始录「' + place + '」' + dur_desc + '…（现场抓帧中，稍等）'
        await self._safe_reply(message, msg)
        logger.info('[CAM-LIVE-REC] %s 录 %ds 机位=%s' % (job_id, seconds, place))
        try:
            out, info = await asyncio.wait_for(
                asyncio.to_thread(_live_grab.live_record, job_id, seconds, place),
                timeout=180)
        except asyncio.TimeoutError:
            _live_grab.cleanup_record(job_id)
            await self._safe_reply(message, '「' + place + '」录制超时了，换个机位再试～')
            return True
        if not out:
            _live_grab.cleanup_record(job_id)
            await self._safe_reply(message, '「' + place + '」没合成出来：' + str(info))
            return True
        n = int(info) if isinstance(info, int) else 0
        size_mb = os.path.getsize(out) / 1024 / 1024
        fname = 'cam_rec_%d.mp4' % int(time.time())
        try:
            await send_video.send_video_group_file(self.bot, message, out, fname)
            ok_msg = ('\U0001F44F「' + place + '」' + dur_desc + ' 已存群文件'
                      '（%.1fMB，%d帧，录制于 %s 北京时间）'
                      % (size_mb, n, _live_grab.now_beijing()))
            await self._safe_reply(message, ok_msg)
            logger.info('[CAM-LIVE-REC] %s 发群文件 OK (%.1fMB, %d帧)' % (job_id, size_mb, n))
        except Exception as e:
            logger.error('[CAM-ERR] %s 群文件失败: %s' % (job_id, e))
            fail_msg = '视频合成好了（%.1fMB），但发群文件失败：%s' % (size_mb, str(e)[:40])
            await self._safe_reply(message, fail_msg)
        _live_grab.cleanup_record(job_id)
        return True

    # ========== 链接解析（快手 / B站 / 汽水音乐）==========

    async def _try_parse_link(self, message, text: str, chat_key: str) -> bool:
        """「解析 <链接>」→ 识别平台，视频发视频，音乐发语音条。"""
        import re as _re
        import asyncio
        t = (text or "").strip()
        m = _re.match(r"^(?:操作\s+)?解析\s*(.+)$", t, _re.I | _re.S)
        if not m:
            return False
        arg = m.group(1).strip()
        await self._safe_reply(message, "🔍 正在解析链接，请稍候…")
        try:
            import link_parser, link_handler
            r = await asyncio.to_thread(link_parser.resolve, arg)
            if not r.get("ok"):
                await self._safe_reply(message, "❌ 解析失败：" + r.get("error", "未知错误")[:100])
                return True

            kind = r.get("kind")
            platform = r.get("platform", "")

            # ── B站视频：复用 bili_video 下载+发送 ──
            if platform == "bilibili":
                import bili_video
                cookie = (self.config.get("bili", {}) or {}).get("cookie", "")
                bv = r["bv"]
                cids = await asyncio.to_thread(bili_video.get_cids, bv, cookie)
                if not cids:
                    await self._safe_reply(message, "❌ 获取B站视频信息失败")
                    return True
                cid = cids[0][0]  # get_cids 返回 [(cid, part), ...]
                sent = False
                for q in bili_video.plan_quality(0):
                    path, mb, _ = await asyncio.to_thread(bili_video.download_video, bv, cid, q, cookie)
                    if path:
                        ok = await bili_video.send_video_group_file(
                            self.bot, message, path, "%s_%s.mp4" % (bv, q))
                        link_handler.cleanup(path)
                        if ok:
                            sent = True
                            break
                await self._safe_reply(message, "✅ 已发B站视频「%s」" % bv if sent else "❌ 视频下载/发送失败")
                return True

            # ── 快手视频 ──
            if kind == "video" and platform == "kuaishou":
                path, err = await asyncio.to_thread(
                    link_handler.download, r["url"], "mp4", "https://www.kuaishou.com/", 200, True)
                if not path:
                    await self._safe_reply(message, "❌ 快手视频下载失败：" + str(err)[:80])
                    return True
                import bili_video
                ok = await bili_video.send_video_group_file(
                    self.bot, message, path, "快手视频.mp4")
                link_handler.cleanup(path)
                await self._safe_reply(message, "✅ 已发快手视频" if ok else "❌ 视频发送失败")
                return True

            # ── 快手图文（多图）──
            if kind == "image":
                count = 0
                for u in r.get("urls", [])[:9]:
                    p, err = await asyncio.to_thread(link_handler.download, u, "jpg", "https://www.kuaishou.com/", 20)
                    if not p:
                        continue
                    try:
                        import base64
                        from botpy.http import Route
                        b64 = base64.b64encode(open(p, "rb").read()).decode("ascii")
                        http = self.bot.api._http
                        old = getattr(http, "timeout", None)
                        http.timeout = max(int(old or 5), 60)
                        gid = getattr(message, "group_openid", None) or ""
                        if gid:
                            route = Route("POST", "/v2/groups/{group_openid}/files", group_openid=gid)
                            up = await http.request(route, json={"file_type": 1, "file_name": "快手图片%d.jpg" % (count+1), "file_data": b64})
                        else:
                            uid = getattr(message.author, "user_openid", "")
                            route = Route("POST", "/v2/users/{openid}/files", openid=uid)
                            up = await http.request(route, json={"file_type": 1, "file_name": "快手图片%d.jpg" % (count+1), "file_data": b64})
                        info = (up or {}).get("file_info") if isinstance(up, dict) else None
                        if info:
                            kw = {"msg_type": 7, "content": " ", "media": {"file_info": info}}
                            if gid:
                                await self.bot.api.post_group_message(group_openid=gid, **kw)
                            else:
                                await self.bot.api.post_c2c_message(openid=uid, **kw)
                            count += 1
                        if old is not None:
                            http.timeout = old
                    except Exception as e:
                        logger.warning("[PARSE-IMG] %s", str(e)[:80])
                    finally:
                        link_handler.cleanup(p)
                await self._safe_reply(message, "✅ 已发 %d 张快手图片" % count if count else "❌ 图片发送失败")
                return True

            # ── 汽水音乐 → 提取歌名 → 酷狗搜同名 → SILK 语音条 ──
            if platform == "qishui" and kind == "music":
                import music
                q = r.get("query") or r.get("title", "")
                songs = await asyncio.to_thread(music.search_kugou, q, 10)
                if not songs:
                    await self._safe_reply(message, "❌ 酷狗没搜到「%s」" % q[:30])
                    return True
                want_title = r.get("title", "")
                song = None
                for s in songs:
                    sn = (music.display_title(s) or s.get("name", "") or "").strip()
                    if want_title and (want_title in sn or sn in want_title):
                        song = s
                        break
                if not song:
                    song = songs[0]
                silk = await asyncio.to_thread(music.make_kugou_silk, song, 300)
                if not silk:
                    await self._safe_reply(message, "❌「%s」转语音条失败" % r.get("title", "")[:30])
                    return True
                import voice
                ok = await voice.send_voice(self.bot, message, silk)
                disp = music.display_title(song) if hasattr(music, "display_title") else r.get("title", "汽水音乐")
                await self._safe_reply(message, "✅ 已发语音条「%s」" % disp[:40] if ok else "❌ 语音条发送失败")
                return True

            # ── 其他音乐（直链）→ SILK 语音条 ──
            if kind == "music":
                # 下载音频
                p, err = await asyncio.to_thread(link_handler.download, r["url"], "mp3", "", 60)
                if not p:
                    await self._safe_reply(message, "❌ 音频下载失败：" + str(err)[:80])
                    return True
                silk = await asyncio.to_thread(link_handler.audio_to_silk, p, 300, 32000)
                link_handler.cleanup(p)
                if not silk:
                    await self._safe_reply(message, "❌ 音频转语音条失败")
                    return True
                import voice
                ok = await voice.send_voice(self.bot, message, silk)
                await self._safe_reply(message, "✅ 已发语音条「%s」" % r.get("title", "汽水音乐") if ok else "❌ 语音条发送失败")
                return True

            await self._safe_reply(message, "⚠️ 该链接解析为「%s」，暂不支持发送" % kind)
            return True
        except Exception as e:
            logger.error("[PARSE-LINK] %s", e)
            await self._safe_reply(message, "❌ 解析出错：%s" % str(e)[:80])
            return True

    # ========== B站视频 ==========

    async def _try_bili(self, message, text: str, chat_key: str) -> bool:
        """检测「发视频 关键词」→ B站搜索+菜单；或菜单pending时回数字/翻页。"""
        import re as _re
        t = (text or "").strip()

        # ── 情况A：「发视频 关键词」→ 搜索 → 菜单卡片 ──
        m = _re.match(r"^(?:操作\s+)?发视频\s+(.+)$", t, _re.I)
        if m:
            kw = m.group(1).strip()
            if not kw:
                await self._safe_reply(message, "发视频要带关键词哦，比如「发视频 猫视频」～")
                return True
            try:
                import asyncio
                cookie = ""
                bili_cfg = self.config.get("bili", {})
                if bili_cfg.get("cookie"):
                    cookie = bili_cfg["cookie"]
                videos = await asyncio.to_thread(bili_video.search_bilibili, kw, cookie, 1)
                if not videos:
                    await self._safe_reply(message, f"B站没搜到「{kw}」的视频，换个关键词试试～")
                    return True
                bili_video.begin_session(chat_key, videos, kw)
                ok = await bili_video.send_menu_card(self.bot, message, chat_key, videos, kw, 0)
                if not ok:
                    lines = [f"{i+1}. {v['title'][:25]} - {v['author']} · {v['duration']}"
                             for i, v in enumerate(videos[:7])]
                    await self._safe_reply(message, f"📺「{kw}」可选（回数字1-{len(videos)}）：\n" + "\n".join(lines))
                logger.info(f"[BILI-V] 发视频「{kw}」命中 {len(videos)} 条，发菜单")
                return True
            except Exception as e:
                logger.error(f"[BILI-V-ERR] {type(e).__name__}: {e}")
                await self._safe_reply(message, "B站视频搜索出错了，稍后再试～")
                return True

        # ── 情况B：菜单pending时，回数字选/翻页 ──
        pend = bili_video.peek(chat_key)
        if not pend:
            return False  # 没有pending，交给其他处理器

        kind = bili_video.parse_choice(t)
        if kind == "none":
            return False  # 不是视频选择，交回

        videos, kw2 = pend["videos"], pend["kw"]
        import asyncio
        cookie = ""
        bili_cfg = self.config.get("bili", {})
        if bili_cfg.get("cookie"):
            cookie = bili_cfg["cookie"]
        page = 0  # 简化：只有第1页（2页搜索）
        total_pages = max(1, (len(videos) + bili_video.PAGE_SIZE - 1) // bili_video.PAGE_SIZE)

        if kind == "next":
            page = 1
            md, kb = bili_video.build_menu(chat_key, videos, kw2, page)
            ok = await bili_video.send_menu_card(self.bot, message, chat_key, videos, kw2, page)
            if ok:
                return True
            return True

        if kind == "prev":
            md, kb = bili_video.build_menu(chat_key, videos, kw2, 0)
            ok = await bili_video.send_menu_card(self.bot, message, chat_key, videos, kw2, 0)
            return True

        # 选视频
        if kind > len(videos):
            await self._safe_reply(message, f"超出范围啦，1-{len(videos)} 都行～")
            return True

        video = videos[kind - 1]
        bili_video.begin_session(chat_key, videos, kw2)  # 保持pending
        await self._bili_notify(message, f"📥 正在下载《{video['title'][:20]}》…（ffmpeg合并中，稍等）")
        logger.info(f"[BILI-V] 选中第{kind}条 bvid={video['bvid']} 《{video['title'][:20]}》")

        try:
            # 先获取 cid
            cids = await asyncio.to_thread(bili_video.get_cids, video["bvid"], cookie)
            if not cids:
                await self._bili_notify(message, f"《{video['title'][:20]}》获取cid失败，换个视频试试～")
                return True
            cid = cids[0][0]
            gid = getattr(message, "group_openid", None) or ""
            # 私聊也支持：send_video_group_file 已兼容 C2C（post_c2c_message）
            fname = f"bili_{video['bvid'][:8]}.mp4"

            # 判断模型：按时长选档位序列（高到低），逐档「下载压缩→上传」，
            # 任一步失败（体积不达标 / 压缩失败 / 上传失败）就降下一档重试。
            plan = bili_video.plan_quality(video.get("dur_s", 0))
            logger.info(f"[BILI-V] 判断模型：时长{video.get('dur_s',0)}s → 档位序列 {plan}")
            last_reason = ""
            sent = False
            for i, q in enumerate(plan):
                logger.info(f"[BILI-V] 档位 {q}（{i+1}/{len(plan)}）：下载+压缩…")
                out, mb, used = await asyncio.to_thread(
                    bili_video.download_video, video["bvid"], cid, q, cookie)
                if not out:
                    last_reason = str(mb)
                    logger.info(f"[BILI-V] {q} 压缩未达标/失败：{mb} → 降档")
                    continue
                logger.info(f"[BILI-V] {q} 压缩完成 {mb:.1f}MB，上传群文件…")
                ok = await bili_video.send_video_group_file(self.bot, message, out, fname)
                if ok:
                    sent = True
                    logger.info(f"[BILI-V] 上传成功 {q} 档 {mb:.1f}MB")
                    break
                # 富媒体视频消息发不出去 → 兜底：直接发文件
                logger.info(f"[BILI-V] {q} 档富媒体发送失败 → 尝试文件兜底")
                try:
                    ok2 = await bili_video.send_video_as_file(self.bot, message, out, fname)
                    if ok2:
                        sent = True
                        logger.info(f"[BILI-V] {q} 档文件兜底发送成功 {mb:.1f}MB")
                        break
                except Exception as e2:
                    logger.error(f"[BILI-V] 文件兜底异常: {type(e2).__name__}: {e2}")
                try:
                    os.remove(out)
                except Exception:
                    pass
            if sent:
                await self._bili_notify(message, f"✅《{video['title'][:20]}》已发送（{used} 档 {mb:.1f}MB）")
            else:
                bili_video.begin_session(chat_key, videos, kw2)
                await self._safe_reply(message, f"《{video['title'][:20]}》各档位都发不出（{last_reason[:30]}），换个短点的视频～")
        except Exception as e:
            logger.error(f"[BILI-V-ERR] {type(e).__name__}: {e}")
            bili_video.begin_session(chat_key, videos, kw2)
            await self._safe_reply(message, f"发视频出错了：{str(e)[:40]}，稍后再试～")
        return True

    def _is_duplicate(self, event_id: str, window: float = 60) -> bool:
        """基于 event_id 的简单去重（防网关重发）"""
        now = time.time()
        last = self._dedup.get(event_id)
        if last and (now - last) < window:
            return True
        self._dedup[event_id] = now
        if len(self._dedup) > 1000:
            cutoff = now - window
            self._dedup = {k: v for k, v in self._dedup.items() if v > cutoff}
        return False

    def _is_blacklisted(self, openid: str) -> bool:
        if not self.config.feature_enabled("access_control"):  # GATE-access_control
            return False
        blacklist = (self.config.get("rules", {}).get("user_blacklist") or [])
        return openid in blacklist

    def _bot_openids(self) -> list:
        """bot 自身的 openid 列表（config.bot_openids），用于门禁剔除「@我」。
        注意：api.me() 返回的是 uin，与群消息 content 里的 openid 不同，不能混用。"""
        ids = self.config.get("bot_openids") or []
        single = self.config.get("bot_openid") or ""
        out = [str(x) for x in ids if x]
        if single:
            out.append(str(single))
        return out

    def _is_owner(self, openid: str) -> bool:
        """主人门禁：openid 是否在 owner_openids（兼容单数 owner_openid）。"""
        owners = self.config.get("owner_openids") or []
        single = self.config.get("owner_openid") or ""
        if single:
            owners = list(owners) + [single]
        return openid in owners

    def _at_bot_only(self, message) -> bool:
        """主人这条消息 @ 的人里是否有机器人自己（atUserIds）。"""
        try:
            ids = getattr(message, "atUserIds", None) or []
        except Exception:
            ids = []
        my_id = str(getattr(self.bot, "user_id", "") or getattr(self.bot, "openid", "") or "")
        return bool(my_id) and my_id in [str(x) for x in ids]

    @staticmethod
    def _extract_images(message) -> list:
        """从消息附件中提取图片 URL"""
        images = []
        attachments = getattr(message, "attachments", None)
        if attachments:
            for att in attachments:
                url = getattr(att, "url", None)
                if url:
                    images.append(url)
        return images