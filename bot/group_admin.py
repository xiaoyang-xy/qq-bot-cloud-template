# -*- coding: utf-8 -*-
"""群管理（owner-only）：踢人 / 禁言 / 入群审批 / 拉黑 / 查询。
通过 QQ 官方 v2 群管理 API 直接调用（botpy 未封装这些接口）。

交互：主人发「管理」→ 弹菜单卡片（按钮回填输入框），再按格式发文字指令。
"""
import asyncio
import json
import logging
import os
import time
import urllib.error
import urllib.request

logger = logging.getLogger("qqbot.group_admin")

BASE = "https://api.sgroup.qq.com"
TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"

_token = {"value": "", "expire": 0}


def _cfg():
    p = os.path.join(os.path.dirname(__file__), "config.json")
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def get_token(force=False):
    """获取/缓存 access_token（提前 60s 刷新）。"""
    now = time.time()
    if not force and _token["value"] and _token["expire"] > now + 60:
        return _token["value"]
    cfg = _cfg()
    body = json.dumps({"appId": cfg["appid"], "clientSecret": cfg["secret"]}).encode()
    req = urllib.request.Request(
        TOKEN_URL, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        d = json.loads(r.read().decode())
    tok = d.get("access_token", "")
    if not tok:
        raise RuntimeError("获取 access_token 失败: %s" % str(d)[:200])
    _token["value"] = tok
    _token["expire"] = now + int(d.get("expires_in", 7200))
    return tok


def api_request(method, path, body=None, retry=True):
    """调用官方 v2 API，返回解析后的 json（失败抛异常）。"""
    url = BASE + path
    data = json.dumps(body).encode() if body is not None else None
    headers = {
        "Authorization": "QQBot %s" % get_token(),
        "Content-Type": "application/json",
    }
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        err = e.read().decode()
        if e.code in (401, 403) and retry:
            get_token(force=True)
            return api_request(method, path, body, retry=False)
        raise RuntimeError("HTTP %s: %s" % (e.code, err[:300]))


# 入群申请审批会话：短 key → {jid, mid, username, gid}，按钮 data 限 60 字符，长 join_id 不能直接塞
_join_sessions = {}
_join_seq = [0]


def save_apply(gid, mid, jid, username, verify=""):
    """保存一条入群申请，返回短 key（如 A1）。"""
    _join_seq[0] += 1
    key = "A%d" % _join_seq[0]
    _join_sessions[key] = {"gid": gid, "mid": mid, "jid": jid,
                           "username": username, "verify": verify}
    # 只保留最近 50 条，防内存泄漏
    if len(_join_sessions) > 50:
        for k in list(_join_sessions)[:-50]:
            _join_sessions.pop(k, None)
    return key


def get_apply(key):
    return _join_sessions.get(key.upper())


# ============ 菜单卡片 ============

def _button(label, data):
    return {
        "id": "",
        "render_data": {"label": label, "visited_label": label, "style": 1},
        "action": {
            "type": 2,
            "permission": {"type": 2},   # 所有人可点（真正权限在 bot 侧校验主人）
            "click_limit": 10,
            "data": data,
            "enter": False,              # 回填输入框，不自动发
            "at_bot_show_channel_list": False,
        },
    }


def build_menu():
    """返回 (markdown, keyboard) 管理菜单。"""
    md = (
        "# 🛠 群管理面板\n"
        "> 仅主人可用 · 点按钮回填指令，补上 openid 后发送\n\n"
        "**① 踢人**：`操作 踢 <成员openid>`（单次1个）\n"
        "**② 禁言**：`操作 禁 <openid> <分钟>`（最长30天）\n"
        "**③ 解禁**：`操作 解禁 <openid>`\n"
        "**④ 审批**：发 `操作 申请列表` 查看后点通知卡片的通过/拒绝按钮，或 `操作 审 通过|拒绝 A编号`\n"
        "**⑤ 申请列表**：`操作 申请列表`（需管理员）\n"
        "**⑥ 拉黑**：`操作 拉黑 <openid>`（需进黑名单白名单，且人不在群）\n"
        "**⑦ 移出黑名单**：`操作 移黑 <openid>`\n\n"
        "⚠️ 踢人需群主打开「移除群成员」开关；管理接口均需机器人为群管理员。"
    )
    rows = [
        [_button("① 踢人", "操作 踢 "), _button("② 禁言", "操作 禁 ")],
        [_button("③ 解禁", "操作 解禁 "), _button("④ 审批", "操作 审 ")],
        [_button("⑤ 申请列表", "操作 申请列表"), _button("⑥ 拉黑", "操作 拉黑 ")],
        [_button("⑦ 移出黑名单", "操作 移黑 ")],
    ]
    kb_rows, n = [], 0
    for row in rows:
        btns = []
        for b in row:
            n += 1
            b["id"] = str(n)
            btns.append(b)
        kb_rows.append({"buttons": btns})
    return md, {"content": {"rows": kb_rows}}


def fresh_api():
    """独立构造 BotAPI（绕开运行中 bot.api 可能被 patch 的状态），用于主动消息。"""
    from botpy.http import BotHttp
    from botpy import BotAPI
    cfg = _cfg()
    http = BotHttp(timeout=30, app_id=cfg["appid"], secret=cfg["secret"])
    return BotAPI(http=http)


async def send_proactive_card(gid, md, keyboard):
    """主动发卡片（用全新 API 实例），失败抛异常。"""
    api = fresh_api()
    return await api.post_group_message(
        group_openid=gid, msg_type=2,
        markdown={"content": md}, keyboard=keyboard)


def make_apply_buttons(fields):
    """fields: [(label, data), ...] → 标准 keyboard dict {'rows': [...]}。"""
    row = []
    for i, (label, data) in enumerate(fields):
        row.append({
            "id": str(i + 1),
            "render_data": {"label": label[:20], "visited_label": label[:20], "style": 1},
            "action": {"type": 2, "permission": {"type": 2}, "click_limit": 10,
                       "data": data[:60], "enter": False,
                       "at_bot_show_channel_list": False},
        })
    return {"content": {"rows": [{"buttons": row[:5]}]}}


async def send_apply_list_card(bot, gid):
    """拉取入群申请列表，生成带通过/拒绝按钮的通知卡片（主动消息）。"""
    r = await asyncio.to_thread(api_request, "GET",
                                "/v2/groups/%s/join_request_list" % gid)
    items = r.get("list") or []
    if not items:
        await bot.api.post_group_message(group_openid=gid, msg_type=0,
                                         content="📋 当前没有待审批的入群申请")
        return
    lines = ["# 📋 待审批入群申请（%d）" % len(items)]
    fields = []
    for it in items[:8]:
        jid = it.get("join_request_id", "")
        mid = it.get("member_openid", "")
        name = it.get("username", "未知")
        vm = (it.get("verify_info") or {}).get("verify_message", "") or ""
        key = save_apply(gid, mid, jid, name, vm)
        lines.append("**%s** `%s` 验证:%s 编号 %s"
                     % (name, mid[:12], vm[:16] or "无", key))
        fields.append(("✅ " + name[:4], "操作 审 通过 " + key))
        fields.append(("❌ " + name[:4], "操作 审 拒绝 " + key))
    lines.append("> 点按钮回填指令后发送即可审批（操作 审）")
    md = "\n".join(lines)
    kb = make_apply_buttons(fields)
    try:
        await send_proactive_card(gid, md, kb)
    except Exception as e:
        logger.error("[APPLY-LIST] 卡片失败: %s，降级文本", e)
        api = fresh_api()
        txt = "📋 待审批：\n" + "\n".join(lines[1:-1])
        await api.post_group_message(group_openid=gid, msg_type=0, content=txt)


async def send_menu(bot, message):
    """发管理菜单卡片（msg_type=2）。"""
    md, keyboard = build_menu()
    gid = getattr(message, "group_openid", None) or ""
    kw = {"msg_type": 2, "markdown": {"content": md}, "keyboard": keyboard}
    if not gid:
        # 私聊(C2C)：管理面板也可查看，用 c2c 接口发卡片
        try:
            await bot.api.post_c2c_message(openid=message.author.user_openid, **kw)
            return True
        except Exception as e:
            logger.error("[ADM-MENU] C2C卡片失败: %s", e)
            try:
                await bot.api.post_c2c_message(openid=message.author.user_openid, msg_type=0, content=md)
            except Exception as e2:
                logger.error("[ADM-MENU] C2C文本也失败: %s", e2)
            return False
    try:
        await bot.api.post_group_message(group_openid=gid, **kw)
        return True
    except Exception as e:
        logger.error("[ADM-MENU] 卡片发送失败: %s", e)
        try:
            await bot.api.post_group_message(group_openid=gid, msg_type=0, content=md)
        except Exception as e2:
            logger.error("[ADM-MENU] 降级文本也失败: %s", e2)
        return False


# ============ 指令执行 ============

async def handle_command(text, group_openid):
    """执行管理指令，返回给用户的结果文本。text 已 strip。"""
    parts = text.split()
    if not parts:
        return "空指令"
    op = parts[0]

    def need(n, usage):
        if len(parts) < n:
            raise ValueError("格式：%s" % usage)

    try:
        if op in ("踢", "踢人", "kick"):
            need(2, "踢 <成员openid>")
            oid = parts[1]
            r = await asyncio.to_thread(
                api_request, "POST",
                "/v2/groups/%s/batch_remove_members" % group_openid,
                {"member_openids": [oid]},
            )
            if r.get("remove_members_result") == "success":
                return "✅ 已踢出 %s" % oid[:12]
            return "⚠️ 结果：%s" % json.dumps(r, ensure_ascii=False)[:200]

        elif op in ("禁", "禁言", "mute"):
            need(3, "禁 <openid> <分钟>")
            oid, minutes = parts[1], int(parts[2])
            if minutes <= 0 or minutes > 30 * 24 * 60:
                return "❌ 分钟数需在 1 ~ 43200（30天）之间"
            from datetime import datetime, timedelta, timezone
            expire = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()
            await asyncio.to_thread(
                api_request, "POST",
                "/v2/groups/%s/restrict_chat_setting" % group_openid,
                {"members": [{"op": "add", "member_openid": oid, "mute_expire_at": expire}]},
            )
            return "✅ 已禁言 %s %d 分钟" % (oid[:12], minutes)

        elif op in ("解禁", "解除禁言", "unmute"):
            need(2, "解禁 <openid>")
            oid = parts[1]
            await asyncio.to_thread(
                api_request, "POST",
                "/v2/groups/%s/restrict_chat_setting" % group_openid,
                {"members": [{"op": "del", "member_openid": oid, "mute_expire_at": ""}]},
            )
            return "✅ 已解除 %s 的禁言" % oid[:12]

        if op in ("审", "sa"):
            need(3, "审 通过|拒绝 <A编号>")
            action, key = parts[1], parts[2]
            sess = get_apply(key)
            if not sess:
                return "❌ 编号 %s 已过期，发「操作 申请列表」重新查看" % key
            if action not in ("通过", "拒绝", "approve", "decline"):
                return "❌ 请写 通过 或 拒绝"
            ap = "approve" if action in ("通过", "approve") else "decline"
            body = {"op": ap, "join_request_id": sess["jid"]}
            if ap == "decline":
                body["reject_reason"] = "管理员拒绝"
                body["add_to_member_blacklist"] = False
            await asyncio.to_thread(
                api_request, "POST",
                "/v2/groups/%s/approval_join_request/%s" % (sess["gid"], sess["mid"]),
                body,
            )
            return "✅ 已%s %s(%s) 的入群申请" % (
                "通过" if ap == "approve" else "拒绝",
                sess["username"] or sess["mid"][:12], key)

        elif op in ("审批", "approve", "join"):
            need(4, "审批 通过|拒绝 <join_id> <openid>")
            action, jid, oid = parts[1], parts[2], parts[3]
            if action not in ("通过", "拒绝", "approve", "decline"):
                return "❌ 第二个参数只能是 通过 或 拒绝"
            ap = "approve" if action in ("通过", "approve") else "decline"
            body = {"op": ap, "join_request_id": jid}
            if ap == "decline":
                body["reject_reason"] = "管理员拒绝"
                body["add_to_member_blacklist"] = False
            await asyncio.to_thread(
                api_request, "POST",
                "/v2/groups/%s/approval_join_request/%s" % (group_openid, oid),
                body,
            )
            return "✅ 已%s %s 的入群申请" % ("通过" if ap == "approve" else "拒绝", oid[:12])

        elif op in ("申请列表", "requests", "reqs"):
            r = await asyncio.to_thread(
                api_request, "GET",
                "/v2/groups/%s/join_request_list" % group_openid,
            )
            items = r.get("list") or []
            if not items:
                return "📋 当前没有待审批的入群申请"
            lines = ["📋 待审批（%d）：" % len(items)]
            for it in items[:8]:
                lines.append(
                    "· %s (%s) 验证:%s\n  join_id=%s"
                    % (it.get("username", "?"), it.get("member_openid", "")[:12],
                       (it.get("verify_info") or {}).get("verify_message", "")[:20],
                       it.get("join_request_id", "")[:24])
                )
            return "\n".join(lines)

        elif op in ("拉黑", "blacklist", "bl"):
            need(2, "拉黑 <openid>")
            oid = parts[1]
            r = await asyncio.to_thread(
                api_request, "POST",
                "/v2/groups/%s/member_blacklist" % group_openid,
                {"op": "add", "member_openids": [oid]},
            )
            fails = r.get("fail_openids") or []
            return ("✅ 已拉黑 %s" % oid[:12]) if not fails else ("⚠️ 拉黑失败：%s" % ",".join(fails))

        elif op in ("移黑", "unblacklist", "ubl"):
            need(2, "移黑 <openid>")
            oid = parts[1]
            r = await asyncio.to_thread(
                api_request, "POST",
                "/v2/groups/%s/member_blacklist" % group_openid,
                {"op": "del", "member_openids": [oid]},
            )
            fails = r.get("fail_openids") or []
            return ("✅ 已移出黑名单 %s" % oid[:12]) if not fails else ("⚠️ 移除失败：%s" % ",".join(fails))

        elif op in ("黑名单", "bls"):
            r = await asyncio.to_thread(
                api_request, "GET",
                "/v2/groups/%s/member_blacklist" % group_openid,
            )
            items = r.get("member_openids") or r.get("list") or []
            return "📛 群黑名单：%s" % (", ".join(x[:12] for x in items) if items else "空")

        else:
            return "未知管理指令：%s（发「操作 管理」看菜单）" % op

    except ValueError as e:
        return "❌ %s" % e
    except Exception as e:
        msg = str(e)
        if "11253" in msg:
            return "❌ 无权限：该接口仅白名单机器人可用，需联系平台运营申请"
        if "40103011" in msg:
            return "❌ 机器人侧关闭了「移除群成员」开关，需到 Web 管理端打开"
        if "40103012" in msg:
            return "❌ 群主关闭了「移除群成员」权限，需群主打开"
        return "❌ 失败：%s" % msg[:160]


# 指令关键词（用于 events.py 判断）
COMMANDS = ("管理", "审", "sa", "踢", "踢人", "kick", "禁", "禁言", "mute", "解禁", "解除禁言", "unmute",
            "审批", "approve", "join", "申请列表", "requests", "reqs",
            "拉黑", "blacklist", "移黑", "unblacklist", "ubl", "黑名单", "bls")
