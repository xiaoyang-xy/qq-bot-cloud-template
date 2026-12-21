"""表情包模块：按 AI 回复情绪挑「大肥鱼」表情 → 下载 GIF → 上传 file_type=1 → msg_type=7 发图。
同时提供视觉识图：把用户发的图 base64 交给 agnes(多模态) 描述，喂回 AI 对话。

素材：大肥鱼 322 张（meta.json，带情绪/标签/适用场景），图片走 kiriyuki.com。
发图协议（复用语音验证过的 media 通道）：
  上传  POST /v2/users|groups/{id}/files  {file_type:1, file_name, file_data(base64)} → file_info
  发图  post_*_message(msg_type=7, content=" ", media={"file_info": info})
"""
import os, json, base64, random, threading, time, urllib.request, urllib.parse
from core.logger import logger

META = os.path.join(os.path.dirname(__file__), 'stickers', 'meta.json')
CACHE = os.path.join(os.path.dirname(__file__), 'stickers', 'cache')
SITE = "https://kiriyuki.com"
GIF_BASE = "/media/gif"
UA = "qq-bot-sticker/1.0"

EMOTIONS = ["开心","大笑","兴奋","卖萌","赞同","疑惑","思考","无语","难过","哭",
            "生气","疲惫","拒绝","安慰","嘲讽","打招呼","感谢","道歉","害羞","得意",
            "惊讶","害怕","搞怪","其他"]

_KW = {
    "开心": ["哈哈","棒","赞","666","太","真好","开心","乐"],
    "大笑": ["哈哈哈","笑死","笑翻","捂脸"],
    "赞同": ["对","是的","没错","同意","+1","正确","可以","没问题"],
    "疑惑": ["？","?","啥","为什么","怎么","不懂","困惑"],
    "无语": ["无语","离谱","服了","栓q","绝了","呵","裂开","醉了"],
    "疲惫": ["累","困","下班","摸鱼","睡","肝不动","倦","烦"],
    "兴奋": ["期待","好耶","冲","厉害","牛","强","刺激"],
    "卖萌": ["亲","爱你","么么","萌","抱抱","摸摸","乖"],
    "难过": ["难过","伤心","哭","心疼","可怜"],
    "安慰": ["加油","别难过","抱抱","辛苦了","会好的"],
    "感谢": ["谢谢","感谢","辛苦"],
    "打招呼": ["你好","嗨","哈喽","早上好","晚安","在吗"],
    "生气": ["气","生气","哼","讨厌"],
    "惊讶": ["哇","天","居然","竟然","不会吧"],
    "拒绝": ["不行","别","不要","算了"],
}

_lock = threading.Lock()
_recent = {}
_meta = None


def _load_meta():
    global _meta
    if _meta is None:
        with open(META, encoding="utf-8") as f:
            _meta = json.load(f)
    return _meta


def pick_emotion(text, llm=None):
    """判断该配什么情绪。先关键词；都不命中且给了 llm(同步闭包) 才调 AI。"""
    t = (text or "").lower()
    hits = [e for e, kws in _KW.items() if any(k in t for k in kws)]
    if hits:
        return random.choice(hits)
    if llm:
        try:
            emo = (llm(text) or "").strip()
            if emo in EMOTIONS:
                return emo
            for e in EMOTIONS:
                if e in emo:
                    return e
        except Exception:
            pass
    return "其他"


def pick_sticker(emotion, chat_key="", cooldown_min=30):
    """按情绪挑一张（同会话 cooldown 内不重复）。"""
    m = _load_meta()
    pool = [s for s in m["stickers"] if s.get("emotion") == emotion] or m["stickers"]
    with _lock:
        now = time.time()
        recent = _recent.get(chat_key, {})
        for sid in list(recent):
            if now - recent[sid] > cooldown_min * 60:
                recent.pop(sid)
        cands = [s for s in pool if s["id"] not in recent] or pool
        chosen = random.choice(cands)
        recent[chosen["id"]] = now
        _recent[chat_key] = recent
    return chosen


def _resolve_pack_file(sticker):
    """meta.json 的 sticker 没有 pack/file 字段，从 id(形如 大肥鱼/10N01_猫猫搓手) 拆出。"""
    full = sticker.get("id", "")
    if "/" in full:
        pack, stem = full.split("/", 1)
    else:
        pack, stem = "大肥鱼", full
    file = sticker.get("file") or (stem + ".gif")
    return pack, file


def gif_url(sticker):
    pack, file = _resolve_pack_file(sticker)
    base = f"{SITE}{GIF_BASE}/{urllib.parse.quote(pack)}/{urllib.parse.quote(file)}"
    if sticker.get("hash"):
        base += f"?h={sticker['hash']}"
    return base


def download_gif(sticker, timeout=30):
    """下载 GIF → 本地缓存路径。返回 (path, bytes)。"""
    os.makedirs(CACHE, exist_ok=True)
    safe = (sticker.get("hash") or sticker.get("code") or sticker["id"]).replace("/", "_")
    path = os.path.join(CACHE, safe + ".gif")
    if os.path.exists(path) and os.path.getsize(path) > 100:
        return path, open(path, "rb").read()
    url = gif_url(sticker)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://kiriyuki.com/"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    if not data or data[:4] not in (b"GIF8", b"\x89PNG"):
        raise RuntimeError("下载的不是有效 GIF: " + repr(data[:4]))
    with open(path, "wb") as f:
        f.write(data)
    return path, data


_seq = 0
_seqlock = None


def _next_seq():
    global _seq, _seqlock
    if _seqlock is None:
        _seqlock = threading.Lock()
    with _seqlock:
        _seq += 1
        return _seq


async def send_sticker(bot, message, sticker, part=0):
    """上传 GIF(file_type=1) 并发图片富媒体(msg_type=7)。"""
    from botpy.http import Route
    _, data = download_gif(sticker)
    b64 = base64.b64encode(data).decode("ascii")
    gid = getattr(message, "group_openid", None) or ""
    uid = ""
    try:
        uid = getattr(message.author, "user_openid", "") or ""
    except Exception:
        pass
    if not gid and not uid:
        raise RuntimeError("没有 group/user openid")
    http = bot.api._http
    old = getattr(http, "timeout", None)
    try:
        http.timeout = max(int(old or 5), 90)
        if gid:
            route = Route("POST", "/v2/groups/{group_openid}/files", group_openid=gid)
        else:
            route = Route("POST", "/v2/users/{openid}/files", openid=uid)
        up = await http.request(route, json={
            "file_type": 1, "file_name": f"sticker_{part}.gif", "file_data": b64,
        })
        info = (up or {}).get("file_info") if isinstance(up, dict) else None
        if not info:
            raise RuntimeError("上传图片无 file_info: " + str(up)[:140])
        kw = {"msg_type": 7, "content": " ", "media": {"file_info": info},
              "msg_seq": 2}  # 固定 2：主文字回复占 msg_seq=1，表情占 2，避免同 msg_id 去重冲突
        mid = getattr(message, "id", None)
        if mid:
            kw["msg_id"] = mid
        if gid:
            await bot.api.post_group_message(group_openid=gid, **kw)
        else:
            await bot.api.post_c2c_message(openid=uid, **kw)
    finally:
        if old is not None:
            http.timeout = old


def describe_image(config, image_bytes, question="", timeout=30):
    """用 config 里 AI 的多模态能力描述图片。返回文字；失败返回 None。"""
    ai = config.get("ai", {})
    if not ai.get("enabled", True):
        return None
    import urllib.error
    b64 = base64.b64encode(image_bytes).decode("ascii")
    payload = {
        "model": ai.get("model", "agnes-3.0-flash"),
        "max_tokens": 200,
        "temperature": 0.2,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": (question or "这张图的内容是什么？如果是表情包/梗图，请说明它想表达的情绪和含义。简短回答。")},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}},
            ],
        }],
    }
    req = urllib.request.Request(
        ai.get("api_base", "https://api.openai.com/v1").rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + ai.get("api_key", ""),
                 "Content-Type": "application/json", "User-Agent": "qq-bot/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
            return (d["choices"][0]["message"].get("content") or "").strip() or None
    except urllib.error.HTTPError as e:
        logger.error(f"[SEE-IMG] HTTP {e.code}: {e.read().decode('utf-8','ignore')[:200]}")
        return None
    except Exception as e:
        logger.error(f"[SEE-IMG] {type(e).__name__}: {e}")
        return None