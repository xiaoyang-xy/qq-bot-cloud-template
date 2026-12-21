"""B站视频搜索 + 下载 + 发送（三级降级）

指令「发视频 关键词」→ B站WBI搜索 → 菜单卡片 → 选数字 → 下载ffmpeg合并 →
720p视频消息 → 540p视频消息 → 群文件(720p)
"""
import json, os, time, base64, hashlib, urllib.request, urllib.parse, subprocess, threading, ssl

_HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(_HERE, "bili_cache")
os.makedirs(CACHE_DIR, exist_ok=True)

PAGE_SIZE = 7
PENDING_TTL = 300
MAX_VIDEO_MB = 500
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
_HDRS = {"User-Agent": UA, "Referer": "https://search.bilibili.com/"}

_MIXIN_TAB = [46,47,18,2,53,8,23,32,15,50,10,31,58,3,41,13,19,48,5,61,25,20,44,39,33,12,1,26,35,6,28,38,16,21,40,9,57,11,14,42,34,27,49,17,0,60,22,36,4,24,52,7,59,37,45,62,56,51,55,54,30,63]
_wbi_key_cache = {"ts": 0, "mixin": ""}


def _http_get(url, cookie="", timeout=15):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    h = dict(_HDRS)
    if cookie:
        h["Cookie"] = cookie
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        return json.loads(r.read())


def _get_mixin_key(cookie=""):
    now = time.time()
    if _wbi_key_cache["mixin"] and now - _wbi_key_cache["ts"] < 3600:
        return _wbi_key_cache["mixin"]
    data = _http_get("https://api.bilibili.com/x/web-interface/nav", cookie)
    wbi = data.get("data", {}).get("wbi_img", {})
    img_key = wbi.get("img_url", "").split("/")[-1].split(".")[0]
    sub_key = wbi.get("sub_url", "").split("/")[-1].split(".")[0]
    orig = img_key + sub_key
    mixin = ""
    for i in _MIXIN_TAB:
        if i < len(orig):
            mixin += orig[i]
    _wbi_key_cache["mixin"] = mixin
    _wbi_key_cache["ts"] = now
    return mixin


def wbi_sign(params, cookie=""):
    mixin = _get_mixin_key(cookie)
    p = {}
    for k, v in params.items():
        sv = str(v)
        if len(sv) <= 32:
            p[k] = sv
    p["wts"] = str(int(time.time()))
    qs = urllib.parse.urlencode(sorted(p.items()))
    p["w_rid"] = hashlib.md5((qs + mixin).encode()).hexdigest()
    return p


def search_bilibili(keyword, cookie="", max_pages=1):
    """B站搜索：带限流重试。被风控(code非0/result空)时退避重试，避免误报「没搜到」。"""
    import time
    results = []
    for page in range(1, max_pages + 1):
        page_items = []
        for attempt in range(3):  # 最多3次
            try:
                params = wbi_sign({"search_type": "video", "keyword": keyword, "page": page}, cookie)
                url = "https://api.bilibili.com/x/web-interface/search/type?" + urllib.parse.urlencode(params)
                data = _http_get(url, cookie)
                code = data.get("code", -1)
                items = (data.get("data") or {}).get("result") or []
                if code == 0 and items:
                    page_items = items
                    break
                # code=-412/限流 或 空结果：退避重试
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
            except Exception:
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
        if not page_items:
            break
        for it in page_items:
            bvid = it.get("bvid", "")
            if not bvid:
                continue
            dur = it.get("duration", "0:00")
            parts = dur.split(":")
            dur_s = int(parts[0]) * 60 + int(parts[1]) if len(parts) == 2 else 0
            results.append({
                "bvid": bvid,
                "title": it.get("title", "").replace('<em class="keyword">', '').replace('</em>', ''),
                "author": it.get("author", ""),
                "duration": dur,
                "dur_s": dur_s,
                "play": it.get("play", 0),
                "like": it.get("like", 0),
            })
        if page < max_pages:
            time.sleep(0.8)  # 翻页间隔，降低风控概率
    return results


def get_cids(bvid, cookie=""):
    data = _http_get("https://api.bilibili.com/x/player/pagelist?bvid=" + bvid, cookie)
    pages = data.get("data", [])
    return [(p["cid"], p.get("part", "")) for p in pages]


def get_playurl(bvid, cid, qn=64, cookie=""):
    url = ("https://api.bilibili.com/x/player/playurl?bvid=%s&cid=%d"
           "&qn=%d&fnver=0&fnval=1&fourk=0&dolby=0&denoise=0") % (bvid, cid, qn)
    data = _http_get(url, cookie)
    d = data.get("data")
    if not d:
        return None
    if d.get("dash"):
        dash = d["dash"]
        vu, au = "", ""
        for v in (dash.get("video") or []):
            if v.get("id") == qn:
                vu = v.get("baseUrl", "")
                break
        if not vu and dash.get("video"):
            vu = dash["video"][0].get("baseUrl", "")
        if dash.get("audio"):
            au = dash["audio"][0].get("baseUrl", "")
        return (vu, au)
    if d.get("durl"):
        return (d["durl"][0].get("url", ""), None)
    return None


def _dl(url, out, cookie=""):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    h = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
    if cookie:
        h["Cookie"] = cookie
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=120, context=ctx) as r:
        with open(out, "wb") as f:
            while True:
                c = r.read(65536)
                if not c:
                    break
                f.write(c)


# ============ 档位表（判断模型核心）============
# 每个档位：取流质量qn、ffmpeg目标分辨率、视频码率crf、音频码率、上传后原始体积上限MB
# 体积超限/上传失败 → 降下一档。720走视频消息小体积，360走群文件可放宽。
QUALITIES = {
    "720": {"qn": 64, "vf": "scale=1280:720:force_original_aspect_ratio=decrease",
            "crf": 26, "ar": "128k", "max_mb": 30},
    "480": {"qn": 32, "vf": "scale=854:480:force_original_aspect_ratio=decrease",
            "crf": 28, "ar": "96k", "max_mb": 2000},  # 480为最低档，不再因体积超限删文件；发不出去直接发文件
    "360": {"qn": 16, "vf": "scale=640:360:force_original_aspect_ratio=decrease",
            "crf": 30, "ar": "64k", "max_mb": 60},
    "240": {"qn": 16, "vf": "scale=426:240:force_original_aspect_ratio=decrease",
            "crf": 34, "ar": "48k", "max_mb": 100},
}


def plan_quality(dur_s=0):
    """判断模型：按时长给出要依次尝试的档位序列（高到低）。
    短视频尝试720，其余480；480发不出去直接发文件，不再降画质。"""
    # 最多降到480P；480P发不出去由上层直接发文件，不再降画质
    if dur_s <= 90:
        return ["720", "480"]
    return ["480"]


def download_video(bvid, cid, quality="480", cookie=""):
    """按档位压缩下载 → (mp4路径, MB, 档位名) 或 (None, 原因, 档位名)。
    体积超该档 max_mb 时返回失败，由上层降档。"""
    q = QUALITIES.get(quality, QUALITIES["480"])
    qn = q["qn"]
    urls = get_playurl(bvid, cid, qn, cookie)
    if not urls or not urls[0]:
        return None, "获取视频流失败", quality
    vu, au = urls
    tag = "%s_%s_%s" % (bvid, cid, quality)
    vp = os.path.join(CACHE_DIR, tag + ".v")
    ap = os.path.join(CACHE_DIR, tag + ".a")
    op = os.path.join(CACHE_DIR, tag + ".mp4")
    try:
        _dl(vu, vp, cookie)
        if au:
            _dl(au, ap, cookie)
        import music as _music
        cmd = [getattr(_music, "FFMPEG", "/opt/qqbot_bot/ffmpeg_static"), "-y"]
        cmd += ["-i", vp]
        if au:
            cmd += ["-i", ap]
        cmd += ["-c:v", "libx264", "-crf", str(q["crf"]), "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-vf", q["vf"]]
        if au:
            cmd += ["-c:a", "aac", "-b:a", q["ar"]]
        cmd += ["-movflags", "+faststart", "-f", "mp4", op]
        r = subprocess.run(cmd, capture_output=True, timeout=900)
        if r.returncode != 0 or not os.path.exists(op) or os.path.getsize(op) < 10000:
            return None, "ffmpeg压缩失败:" + r.stderr.decode()[:80], quality
        mb = os.path.getsize(op) / 1024 / 1024
        if mb > q["max_mb"]:
            # 超该档上限 → 交给上层降档（不是真失败，是体积不达标）
            try:
                os.remove(op)
            except Exception:
                pass
            return None, "该档%.0fMB>%dMB，需降档" % (mb, q["max_mb"]), quality
        if mb > MAX_VIDEO_MB:
            return None, "视频太大(%.0fMB>" % mb + str(MAX_VIDEO_MB) + "MB)", quality
        return op, mb, quality
    except Exception as e:
        return None, str(e)[:80], quality
    finally:
        for p in [vp, ap]:
            try:
                os.remove(p)
            except Exception:
                pass


async def send_video_as_file(bot, message, video_path, fname):
    """富媒体视频消息发不出去时的兜底：直接发文件消息（file_type=2）。"""
    gid = getattr(message, "group_openid", None) or ""
    uid = ""
    try:
        uid = getattr(message.author, "user_openid", "") or ""
    except Exception:
        pass
    b64 = base64.b64encode(open(video_path, "rb").read()).decode("ascii")
    http = bot.api._http
    old = getattr(http, "timeout", None)
    try:
        http.timeout = max(int(old or 5), 300)
        from botpy.http import Route
        if gid:
            route = Route("POST", "/v2/groups/{group_openid}/files", group_openid=gid)
        else:
            route = Route("POST", "/v2/users/{openid}/files", openid=uid)
        up = await http.request(route, json={"file_type": 2, "file_name": fname, "file_data": b64})
        info = (up or {}).get("file_info") if isinstance(up, dict) else None
        if not info:
            raise RuntimeError("上传无file_info:" + str(up)[:100])
        # 纯文件消息：msg_type=7 但不带 content 富媒体位，仅 file_info，等效直接发文件
        kw = {"msg_type": 7, "content": "", "media": {"file_info": info}, "msg_seq": _next_seq()}
        if gid:
            await bot.api.post_group_message(group_openid=gid, **kw)
        else:
            await bot.api.post_c2c_message(openid=uid, **kw)
        return True
    except Exception as e:
        logger.error("[BILI-FILE-FB] 文件兜底失败: %s", e)
        return False
    finally:
        if old is not None:
            http.timeout = old


def _next_seq():
    import music
    return music._next_seq()


async def send_video_group_file(bot, message, video_path, fname):
    gid = getattr(message, "group_openid", None) or ""
    uid = ""
    try:
        uid = getattr(message.author, "user_openid", "") or ""
    except Exception:
        pass
    b64 = base64.b64encode(open(video_path, "rb").read()).decode("ascii")
    http = bot.api._http
    old = getattr(http, "timeout", None)
    try:
        http.timeout = max(int(old or 5), 300)
        from botpy.http import Route
        if gid:
            route = Route("POST", "/v2/groups/{group_openid}/files", group_openid=gid)
        else:
            route = Route("POST", "/v2/users/{openid}/files", openid=uid)
        up = await http.request(route, json={"file_type": 2, "file_name": fname, "file_data": b64})
        info = (up or {}).get("file_info") if isinstance(up, dict) else None
        if not info:
            raise RuntimeError("上传无file_info:" + str(up)[:100])
        kw = {"msg_type": 7, "content": " ", "media": {"file_info": info}, "msg_seq": _next_seq()}
        if gid:
            await bot.api.post_group_message(group_openid=gid, **kw)
        else:
            await bot.api.post_c2c_message(openid=uid, **kw)
        return True
    except Exception:
        return False
    finally:
        if old is not None:
            http.timeout = old


_lock = threading.Lock()
_pending = {}


def begin_session(chat_key, videos, keyword):
    with _lock:
        _pending[chat_key] = {"videos": videos, "kw": keyword, "ts": time.time()}
        for k in [k for k, v in _pending.items() if time.time() - v["ts"] > PENDING_TTL and k != chat_key]:
            _pending.pop(k, None)


def peek(chat_key):
    with _lock:
        v = _pending.get(chat_key)
        if v and time.time() - v["ts"] > PENDING_TTL:
            _pending.pop(chat_key, None)
            return None
        return v


def parse_choice(text):
    t = (text or "").strip()
    if t.lower() in ("next", "下一页"):
        return "next"
    if t.lower() in ("prev", "上一页"):
        return "prev"
    if t.isdigit():
        return int(t)
    return "none"


def build_menu(chat_key, videos, keyword, page=0):
    start = page * PAGE_SIZE
    end = start + PAGE_SIZE
    items = videos[start:end]
    tp = max(1, (len(videos) + PAGE_SIZE - 1) // PAGE_SIZE)
    lines = ["# 发视频「%s」— 第%d/%d页" % (keyword, page + 1, tp), "", "> 回数字选择（5分钟内有效）", ""]
    for i, v in enumerate(items):
        idx = start + i + 1
        p = "%d万" % (v["play"] // 10000) if v["play"] >= 10000 else str(v["play"])
        lk = "%d万" % (v["like"] // 10000) if v["like"] >= 10000 else str(v["like"])
        lines.append("**%d. %s**" % (idx, v["title"][:30]))
        lines.append("   %s · %s · ▶%s 👍%s" % (v["author"], v["duration"], p, lk))
    md = "\n".join(lines)
    kb_rows = []
    for i in range(0, len(items), 2):
        chunk = items[i:i + 2]
        kb_rows.append([("%d %s" % (start + i + j + 1, v["title"][:12]), str(start + i + j + 1), False)
                        for j, v in enumerate(chunk)])
    pb = []
    if page > 0:
        pb.append(("◀ 上一页", "prev", False))
    if page + 1 < tp:
        pb.append(("▶ 下一页", "next", True))
    if pb:
        kb_rows.append(pb)
    from verify_menu import build_keyboard
    kb = build_keyboard(kb_rows)
    return md, kb


async def send_menu_card(bot, message, chat_key, videos, keyword, page=0):
    md, kb = build_menu(chat_key, videos, keyword, page)
    import music
    return await music._send_menu_card(bot, message, md, kb)
