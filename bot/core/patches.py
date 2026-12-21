"""botpy 事件解析器补丁 - 补注册缺失的事件解析器

botpy 原生缺少以下事件解析器，需要手动注册：
- parse_group_message_create  → 群里非@的普通消息
- parse_group_member_add     → 新成员入群
- parse_group_join_request   → 入群申请
"""
import typing
from botpy.connection import ConnectionState
from botpy.message import GroupMessage, C2CMessage


def ensure_group_message_parser():
    """注册群普通消息解析器（botpy 原生没有）"""
    if hasattr(ConnectionState, "parse_group_message_create"):
        return  # 已经有了

    def build_parser(event_name: str, message_cls):
        def parse_message(self, payload: typing.Dict):
            d = payload.get("d", {}) or {}
            msg = message_cls(self.api, payload.get("id", None), d)
            self._dispatch(event_name, msg)
        return parse_message

    specs = {
        "group_message_create": ("group_message_create", GroupMessage),
        "c2c_message_create": ("c2c_message_create", C2CMessage),
        "group_at_message_create": ("group_at_message_create", GroupMessage),
    }
    for parser_name, (event_name, cls) in specs.items():
        if not hasattr(ConnectionState, f"parse_{parser_name}"):
            setattr(ConnectionState, f"parse_{parser_name}",
                    build_parser(event_name, cls))
    print(f"[PATCH] 事件解析器已注册: {list(specs.keys())}", flush=True)


def ensure_group_member_parser():
    """注册群成员加入事件解析器（botpy 原生没有）"""
    if hasattr(ConnectionState, "parse_group_member_add"):
        return

    class GroupMemberAddEvent:
        __slots__ = ("group_openid", "member_openid", "timestamp")
        def __init__(self, data: dict):
            self.group_openid = data.get("group_openid", "")
            self.member_openid = data.get("member_openid", "")
            self.timestamp = data.get("timestamp", "")

    def parse_group_member_add(self, payload: typing.Dict):
        d = payload.get("d", {}) or {}
        event = GroupMemberAddEvent(d)
        self._dispatch("group_member_add", event)

    ConnectionState.parse_group_member_add = parse_group_member_add
    print("[PATCH] 群成员加入事件解析器已注册", flush=True)


def ensure_group_join_request_parser():
    """注册入群申请事件解析器"""
    if hasattr(ConnectionState, "parse_group_join_request"):
        return

    class GroupJoinRequestEvent:
        __slots__ = ("group_openid", "member_openid", "message", "timestamp",
                     "join_request_id", "username", "verify_info", "apply_source",
                     "invited_by", "risk_tips", "bot", "auto_approved")
        def __init__(self, data: dict):
            self.group_openid = data.get("group_openid", "")
            self.member_openid = data.get("member_openid", "")
            self.message = data.get("message", "")
            self.timestamp = data.get("apply_at", "") or data.get("timestamp", "")
            self.join_request_id = data.get("join_request_id", "")
            self.username = data.get("username", "")
            self.verify_info = data.get("verify_info", {}) or {}
            self.apply_source = data.get("apply_source", "")
            self.invited_by = data.get("invited_by", "")
            self.risk_tips = data.get("risk_tips", "")
            self.bot = data.get("bot", False)
            self.auto_approved = data.get("auto_approved") or {}

    def parse_group_join_request(self, payload: typing.Dict):
        d = payload.get("d", {}) or {}
        event = GroupJoinRequestEvent(d)
        self._dispatch("group_join_request", event)

    ConnectionState.parse_group_join_request = parse_group_join_request
    print("[PATCH] 入群申请事件解析器已注册", flush=True)


def ensure_interaction_parser():
    """注册互动事件解析器（按钮点击等）"""
    if hasattr(ConnectionState, "parse_interaction_create"):
        return  # botpy 原生有

    def parse_interaction_create(self, payload: typing.Dict):
        d = payload.get("d", {}) or {}
        self._dispatch("interaction_create", d)

    ConnectionState.parse_interaction_create = parse_interaction_create
    print("[PATCH] 互动事件解析器已注册", flush=True)


def apply_all_patches():
    """一键注册所有补丁，必须在 botpy Client 实例化之前调用"""
    ensure_group_message_parser()
    ensure_group_member_parser()
    ensure_group_join_request_parser()
    ensure_interaction_parser()