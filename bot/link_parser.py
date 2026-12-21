"""链接解析：快手 / B站 / 汽水音乐 → 统一媒体描述

指令「解析 <链接>」：
  快手视频/图文 → 视频(mp4) 或 图片
  B站视频       → 视频(mp4)
  汽水音乐      → 音乐(audio → SILK 语音条)

统一返回 dict：
  {"ok":True, "platform":"kuaishou|bilibili|qishui",
   "kind":"video|music|image",
   "title":..., "url":... 或 "urls":[...], "count":...,
   "bv":..., "cid":...}   # bili 用
失败：{"ok":False,"error":...}
"""
import re, ssl, html, urllib.request, urllib.parse, json

UA = "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36"
_HDR = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}

def _ctx():
    c = ssl.create_default_context()
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE
    return c

def _fetch(url, timeout=15, extra=None, follow=True):
    """返回 (final_url, text)。302 自动跟随。"""
    h = dict(_HDR)
    if extra:
        h.update(extra)
    req = urllib.request.Request(url, headers=h)
    op = urllib.request.urlopen(req, timeout=timeout, context=_ctx())
    data = op.read()
    # 猜编码
    txt = data.decode("utf-8", "ignore")
    return op.geturl(), txt

# ---------- 平台识别 ----------
def detect(text):
    """从一段文本里找出支持的链接，返回 (platform, url) 或 None。"""
    t = (text or "").strip()
    urls = re.findall(r"https?://[^\s，,。；;）)\]】\"']+", t)
    if not urls:
        # 兼容没有 http 前缀的 b23.tv / v.kuaishou.com
        urls = re.findall(r"(?:b23\.tv|v\.kuaishou\.com|qishui\.douyin\.com)/[^\s，,。；;）)\]】\"']+", t)
        urls = ["https://" + u for u in urls]
    for u in urls:
        u = u.rstrip(".,;，。；")
        low = u.lower()
        if "kuaishou.com" in low or "chenzhongtech.com" in low or "gifshow.com" in low or "v.kuaishou" in low:
            return "kuaishou", u
        if "bilibili.com" in low or "b23.tv" in low:
            return "bilibili", u
        if "qishui.douyin.com" in low or "qishui.com" in low:
            return "qishui", u
    return None

# ---------- 快手 ----------
def _unescape_url(u):
    u = html.unescape(u)
    u = u.replace("\\u002F", "/").replace("\\u002f", "/")
    u = u.replace("\\/", "/")
    return u

def parse_kuaishou(url):
    """快手作品：短链跳转 → 页面 HTML → 提取 mp4 直链 / 图片。"""
    try:
        final, body = _fetch(url)
    except Exception as e:
        return {"ok": False, "error": "快手链接打不开: %s" % str(e)[:60]}
    # 标题
    m = re.search(r'"caption"\s*:\s*"([^"]{1,120})"', body)
    title = m.group(1) if m else "快手作品"
    # 视频直链：页面里 .mp4?pkey=...
    body2 = _unescape_url(body)
    vids = re.findall(r'https?://[^\s"\'<>]+?\.mp4\?[^\s"\'<>]+', body2)
    # 去掉尾部可能混入的 JSON 符号
    clean = []
    for v in vids:
        v = v.split("\\")[0].rstrip("},]")
        if v.startswith("http") and v not in clean:
            clean.append(v)
    if clean:
        return {"ok": True, "platform": "kuaishou", "kind": "video",
                "title": title, "url": clean[0], "urls": clean[:4], "final": final}
    # 图集（HORIZONTAL_ATLAS / VERTICAL_ATLAS）：ext_params.atlas.list + cdn
    ai = body.find('"atlas":{', body.find('"ext_params"'))
    if ai >= 0:
        seg = body[ai:ai + 5000]
        ml = re.search(r'"list"\s*:\s*(\[[^\]]*\])', seg)
        mc = re.search(r'"cdn"\s*:\s*(\[[^\]]*\])', seg)
        if ml:
            try:
                paths = json.loads(ml.group(1))
                cdns = json.loads(mc.group(1)) if mc else ["p2.a.yximgs.com"]
                imgs = ["https://%s%s" % (cdns[0], p) for p in paths[:9]]
                if imgs:
                    return {"ok": True, "platform": "kuaishou", "kind": "image",
                            "title": title, "urls": imgs, "count": len(imgs), "final": final}
            except Exception:
                pass
    # 图文：页面里图片 URL
    imgs = re.findall(r'https?://[^\s"\'<>]+?\.(?:jpg|jpeg|png|webp)(?:\?[^\s"\'<>]*)?', body2)
    imgs = [_unescape_url(i).split("\\")[0].rstrip("},]") for i in imgs]
    imgs = [i for i in dict.fromkeys(imgs) if "kwaicdn" in i or "ksyb" in i][:9]
    if imgs:
        return {"ok": True, "platform": "kuaishou", "kind": "image",
                "title": title, "urls": imgs, "count": len(imgs), "final": final}
    return {"ok": False, "error": "快手链接里没找到视频或图片（可能是需要登录的内容）"}

# ---------- B站 ----------
def parse_bilibili(url):
    """B站链接 → 提取 BV 号（b23.tv 先跳转）。"""
    try:
        final, _ = _fetch(url, timeout=12) if "b23.tv" in url else (url, "")
    except Exception:
        final = url
    m = re.search(r"(BV[0-9A-Za-z]{10})", final) or re.search(r"(BV[0-9A-Za-z]{10})", url)
    if not m:
        # av 号
        ma = re.search(r"/av(\d+)", final) or re.search(r"/av(\d+)", url)
        if ma:
            return {"ok": False, "error": "这是 av 号视频，暂请改用 BV 号链接"}
        return {"ok": False, "error": "没从 B站链接里识别出 BV 号"}
    return {"ok": True, "platform": "bilibili", "kind": "video",
            "title": "", "bv": m.group(1), "final": final}

# ---------- 汽水音乐 ----------
def parse_qishui(url):
    """汽水音乐：短链 → 分享页 → 提取歌名/歌手（音频需签名，改用酷狗搜同名歌走语音条）。"""
    try:
        final, body = _fetch(url)
    except Exception as e:
        return {"ok": False, "error": "汽水链接打不开: %s" % str(e)[:60]}
    # 标题：<title>《歌名》@汽水音乐</title>
    title, artist = "", ""
    m = re.search(r"<title[^>]*>《([^》]+)》@汽水音乐</title>", body)
    if m:
        title = m.group(1)
    # name / artistName 字段
    if not title:
        mn = re.search(r'"name"\s*:\s*"([^"]{1,80})"', body)
        title = mn.group(1) if mn else ""
    ma = re.search(r'"artistName"\s*:\s*"([^"]{1,60})"', body)
    if ma:
        artist = ma.group(1)
    if not title:
        return {"ok": False, "error": "汽水分享页未识别出歌曲名，final=%s" % final[:80]}
    return {"ok": True, "platform": "qishui", "kind": "music",
            "title": title, "artist": artist, "query": (title + " " + artist).strip(),
            "final": final}

# ---------- 统一入口 ----------
def resolve(text):
    d = detect(text)
    if not d:
        return {"ok": False, "error": "没识别到支持的链接（快手 / B站 / 汽水音乐）"}
    platform, url = d
    if platform == "kuaishou":
        return parse_kuaishou(url)
    if platform == "bilibili":
        return parse_bilibili(url)
    if platform == "qishui":
        return parse_qishui(url)
    return {"ok": False, "error": "未知平台"}

if __name__ == "__main__":
    import sys
    print(resolve(sys.argv[1] if len(sys.argv) > 1 else "https://v.kuaishou.com/test"))
