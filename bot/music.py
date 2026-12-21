"""点歌（酷狗概念版）：搜索 → 带大肥鱼的菜单卡片(每页7首·带时长·按钮回填不发) → 选歌 → 语音条+封面卡片。

流程（复刻 skills-music-request-v2 搜索算法 + 菜单卡片技术文档的 keyboard 结构）：
  1. 用户发「点歌 歌名 [歌手]」→ 酷狗搜索(免登录) → 打分排序 → 发第1页菜单卡片
  2. 菜单卡片：顶部大肥鱼(kiriyuki 公网 GIF，markdown 图片语法) + 每页 7 首(带时长)
     按钮 action.enter=False → 点了文字回填进输入框、不自动发出（用户确认后自己发）
  3. 用户回数字(1..N) → 选对应歌 → 发语音条("给你点了《x》") + 封面图 + 歌曲卡片(酷狗链接)
  4. 用户回 '>' 或点「下一页」→ 翻到下一页菜单

每页 7 首，页数 = ceil(搜索条数 / 7)。
"""
import os, re, json, base64, html, threading, time, random, urllib.request, urllib.parse, subprocess, tempfile, shutil
from core.logger import logger

KUGOU_SEARCH = "https://songsearch.kugou.com/song_search_v2"
UA = "Mozilla/5.0 (qq-bot-music/1.0)"
COVER_DIR = "/tmp/qq_bot/music/covers"
COVER_MAX = 8 * 1024 * 1024
PAGE_SIZE = 7
BTN_PER_ROW = 4  # 数字按钮每行个数（调大更紧凑，省空间）

# 菜单顶部随机表情包池：大肥鱼和GPT娘 36张 + 大肥鱼 1张（内置，不依赖 /tmp json）
_EMOJI_POOL = ["🐟🎵", "🎧✨", "🎶🐾", "🔥💃", "🕺🎤", "🌟🎼", "🐱🎵", "💫🎧", "🌈🎶", "😸🎶", "🎹🌙", "🐰🎵"]
_GIF_POOL = [
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT01_%E5%96%9D%E8%8D%AF.gif?h=222876e49285",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT02_%E6%83%85%E4%BE%A3%E6%9D%AF.gif?h=e59859dcf055",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT03_%E5%AE%A0%E6%BA%BA.gif?h=83f9f6179294",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT04_%E7%81%B5%E9%AD%82%E5%90%B8%E5%8F%96.gif?h=e691a619b63f",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT05_%E5%8F%91%E5%B8%83%E4%BC%9A.gif?h=5d60031667e6",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT06_%E5%90%88%E5%BD%B1.gif?h=a73c60a71dd6",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT07_%E8%9B%90%E8%9B%90.gif?h=6ce8a58b6dde",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT08_%E5%8D%88%E4%BC%91.gif?h=bfeedc83641d",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT09_%E7%9C%8B%E5%A5%BD%E4%B9%A6.gif?h=db403c92a1c1",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT10_%E6%8A%BF%E8%BA%AB%E4%BD%BF%E8%80%85.gif?h=4fc1f497543e",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT11_%E5%8E%8B%E5%8A%9B.gif?h=a9bf310e1167",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/2TT12_monkey_game.gif?h=3a66f823a71a",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT01_%E8%BF%98%E4%B8%8D%E8%83%BD%E4%BC%91%E6%81%AF%E5%93%A6.gif?h=1eef947ff898",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT02_%E6%89%93%E5%8C%85.gif?h=b2ef55f4e3d6",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT03_%E9%9D%9E%E5%B8%B8%E5%9D%8F.gif?h=de61cd972113",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT04_smoker.gif?h=4d1231f7f25f",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT05_%E4%BD%A0%E9%86%92%E5%95%A6.gif?h=6d10a58c5833",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT06_%E5%BD%93%E5%9C%BA%E6%8A%93%E8%8E%B7.gif?h=9e33e3053140",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT07_%E6%8D%A2%E5%98%B4.gif?h=3eb8d1cf8edb",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT08_%E6%89%93%E4%BC%9E.gif?h=94deeda5756e",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT09_%E9%AC%BC%E8%84%B8.gif?h=9b8a1c3469af",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT10_%E6%8B%8D%E6%8C%89%E9%92%AE.gif?h=a231d136cb36",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT11_%E6%B4%97%E5%A4%B4.gif?h=bc0a0be9354a",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/3TT12_%E8%BA%B2%E7%8C%AB%E7%8C%AB.gif?h=70982f8361ff",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT01_%E9%92%BB%E6%88%92%E6%B1%82%E5%A9%9A.gif?h=e7c406d98e7a",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT02_%E6%AF%94%E5%BF%83.gif?h=f17235c510b9",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT03_%E4%B8%BE%E7%81%AB%E6%8A%8A.gif?h=9efc3c7a99c3",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT04_%E6%89%B1%E5%80%92.gif?h=1cd91703007e",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT05_%E8%88%8C%E5%90%BB.gif?h=c2417789623e",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT06_%E4%BB%99%E5%A5%B3%E6%A3%92.gif?h=f4149ae82b0b",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT07_%E5%B9%B2%E6%9D%AF.gif?h=48f85d7bc8f4",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT08_%E7%9B%96%E5%B8%BD.gif?h=43472adc003c",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT09_%E6%91%B8%E4%B8%8B%E5%B7%B4.gif?h=b34ec05e88a2",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT10_%E8%88%94%E7%8C%AB.gif?h=1ff2f5a375ce",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT11_%E4%BA%A4%E4%B8%AA%E6%9C%8B%E5%8F%8B.gif?h=ced329347985",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC%E5%92%8CGPT%E5%A8%98/TT12_%E5%A5%BD%E4%BA%BA.gif?h=27dd602bb581",
    "https://kiriyuki.com/media/gif/%E5%A4%A7%E8%82%A5%E9%B1%BC/10N01_%E7%8C%AB%E7%8C%AB%E6%90%93%E6%89%8B.gif?h=4a44767ab58b",
]


def pick_gif_url():
    """随机一个大肥鱼 GIF URL。"""
    return random.choice(_GIF_POOL) if _GIF_POOL else None


def _download_gif(url, timeout=12):
    """下载大肥鱼 GIF → bytes。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://kiriyuki.com/"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    if data[:4] not in (b"GIF8", b"\x89PNG"):
        raise RuntimeError("无效的 GIF 数据: " + repr(data[:4]))
    return data


async def send_menu_sticker(bot, message):
    """随机发一张大肥鱼表情包（单独图片消息, 走 media 通道, 放在菜单卡片上方）。失败静默不阻塞。"""
    import asyncio
    url = pick_gif_url()
    if not url:
        return False
    try:
        data = await asyncio.to_thread(_download_gif, url)
        fname = "kf_" + os.path.basename(url).split("?")[0][:30]
        await _send_image(bot, message, data, fname, use_msg_id=False)
        logger.info(f"[MENU-STICKER] 已发大肥鱼表情包: {fname}")
        return True
    except Exception as e:
        logger.error(f"[MENU-STICKER] 大肥鱼表情发送失败: {type(e).__name__}: {str(e)[:80]}")
        return False

# 翻唱/搬运版识别（选原唱用）
COVER_RE = re.compile(
    r"翻唱|cover|翻自|深情版|烟嗓版|女声版|男声版|童声|dj|慢摇|钢琴版|吉他版"
    r"|伴奏|纯音乐|karaoke|remix|加速版|慢速版|片段|试听|live|现场|阿Bo", re.I
)


def _norm(s):
    return re.sub(r"\s+", "", str(s or "")).lower()


def _unescape(s):
    return html.unescape(str(s or ""))


def _fmt_dur(ms):
    s = int(ms or 0) // 1000
    return f"{s // 60:02d}:{s % 60:02d}"


def display_title(song):
    """完整版本歌名（含翻唱/改编/DJ/Live 等标签）。
    优先取 fileName 里"歌手 - "之后的部分，这样「与天齐 (三角洲版)」就不会和原唱「与天齐」混成一条。"""
    fn = song.get("fileName", "") or ""
    nm = song.get("name", "") or ""
    if " - " in fn:
        tail = fn.rsplit(" - ", 1)[1].strip()
        if tail:
            return tail
    return nm


def _kugou_raw(kw, page, size, timeout=15):
    """拉酷狗搜索单页 raw lists。"""
    url = (f"{KUGOU_SEARCH}?keyword={urllib.parse.quote(kw)}"
           f"&page={page}&pagesize={size}&format=json&special=1")
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Referer": "https://www.kugou.com/"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    return (d.get("data") or {}).get("lists") or []


def _to_songs(lists):
    """raw lists → song dict 列表（带热度/版本名）。"""
    out = []
    for x in lists:
        h = str(x.get("FileHash") or "")
        mix = str(x.get("EMixSongID") or "")
        cover = str(x.get("Image") or "").replace("{size}", "400")
        link = (f"https://www.kugou.com/mixsong/{mix}.html" if mix
                else (f"https://www.kugou.com/song/#hash={h}" if h
                      else "https://www.kugou.com/"))
        out.append({
            "platform": "kugou", "id": h or mix,
            "kugou_hash": h,
            "album_id": str(x.get("AlbumID") or x.get("album_id") or ""),
            "mid": str(x.get("Mid") or ""),
            "name": _unescape(x.get("SongName")),
            "artists": _unescape(x.get("SingerName")) or "未知歌手",
            "album": _unescape(x.get("AlbumName")),
            "cover": cover, "link": link,
            "durationMs": (int(x.get("Duration") or 0)) * 1000,
            "heat": int(x.get("HeatLevel") or 0),
            "owner": int(x.get("OwnerCount") or 0),
            "fileName": _unescape(x.get("FileName")) or f"{_unescape(x.get('SingerName'))} - {_unescape(x.get('SongName'))}",
        })
    return out


def search_kugou(kw, limit=21, timeout=15):
    """酷狗搜索（单页），返回 song dict 列表。"""
    lists = _kugou_raw(kw, 1, max(7, limit), timeout)
    return _to_songs(lists)[:limit]


def search_kugou_pages(kw, pages=5, size=10, timeout=15):
    """酷狗搜索多页，合并去重 → 凑够 ≥7 页菜单。返回 song dict 列表。"""
    seen, songs = set(), []
    for p in range(1, pages + 1):
        try:
            lists = _kugou_raw(kw, p, size, timeout)
        except Exception as e:
            logger.error(f"[KUGOU] 多页搜索 page={p} 失败: {type(e).__name__}: {str(e)[:80]}")
            break
        if not lists:
            break
        for s in _to_songs(lists):
            h = s.get("kugou_hash") or s.get("id")
            if h in seen:
                continue
            seen.add(h)
            songs.append(s)
        time.sleep(0.4)
    return songs


def kugou_append(kw, start_page, existing, size=10, timeout=15):
    """懒加载：拉第 start_page 页起的新结果，去重后追加。返回 (new_songs, fetched_to_page)。"""
    seen = _existing_hashes(existing)
    new, last = [], start_page - 1
    for p in range(start_page, start_page + 3):
        try:
            lists = _kugou_raw(kw, p, size, timeout)
        except Exception as e:
            logger.error(f"[KUGOU-APPEND] page={p} 失败: {type(e).__name__}")
            break
        if not lists:
            break
        last = p
        for s in _to_songs(lists):
            h = s.get("kugou_hash") or s.get("id")
            if h in seen:
                continue
            seen.add(h)
            new.append(s)
        if len(lists) < size:
            break
        time.sleep(0.4)
    return new, last


def _score(x, kw, q, first, tokens):
    name, artist = _norm(x["name"]), _norm(x["artists"])
    blob_n = _norm(f'{x["name"]} {x.get("album","")} {x.get("fileName","")}')
    sc = 0
    if name == q:
        sc += 120
    if first:
        if name == first:
            sc += 80
        elif name.startswith(first):
            sc += 50
        elif first in name:
            sc += 30
    for t in tokens[1:]:
        if t in artist:
            sc += 60
        elif t in name:
            sc += 25
    if len(tokens) > 1 and q in artist:
        sc += 40
    # 翻唱/改编版不再降权——用户要"都显示 + 按热度排"，相关度只当次级排序用
    if COVER_RE.search(blob_n):
        sc += 0
    elif len(tokens) > 1:
        sc += 20
    return sc


def rank_songs(songs, kw):
    """按热度排序：把所有版本（原唱/翻唱/改编/DJ/Live…）都列出来，听的人多的排前面。
    主键 = 收听人数(owner) 降序；带歌手搜索时，歌手匹配的版本强加分置顶；tie-break = 热度等级(heat)。"""
    q = _norm(kw)
    tokens = [t for t in (_norm(x) for x in str(kw).split()) if t]

    def sort_key(x):
        owner = int(x.get("owner", 0) or 0)
        heat = int(x.get("heat", 0) or 0)
        # 带歌手搜索：歌手匹配的版本强置顶（加成远大于 owner 区间）
        bonus = 0
        if len(tokens) > 1:
            artist = _norm(x.get("artists", ""))
            if any(t in artist for t in tokens[1:]):
                bonus = 1_000_000
        return (owner + bonus, heat)

    return sorted(songs, key=sort_key, reverse=True)


# ============ 酷狗 VIP 直链（登录态 cookie 驱动）============
# 登录态放在这个文件里（一行 cookie 文本），你给后我写入即可实测 VIP 歌
KUGOU_COOKIE_FILE = "/tmp/qq_bot/config/kugou_cookie.txt"
KUGOU_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def load_kugou_cookie():
    """读酷狗登录态 cookie。没有返回空串。"""
    try:
        with open(KUGOU_COOKIE_FILE, encoding="utf-8") as f:
            return f.read().strip()
    except Exception:
        return ""


def kugou_has_cookie():
    return bool(load_kugou_cookie())


def kugou_play_url(hash, album_id="", mid="", cookie="", timeout=20):
    """用登录态拿酷狗音频直链。返回 (url, note)。无 url 时 url 为空。
    多接口尝试：getPlayInfo(vip) → songinfo → m.kugouURL4。"""
    if not cookie:
        return "", "no-cookie"
    hdrs = {"User-Agent": KUGOU_UA, "Cookie": cookie,
            "Referer": "https://www.kugou.com/", "Origin": "https://www.kugou.com"}
    # ① getPlayInfo（VIP 常用，POST）
    try:
        form = urllib.parse.urlencode({
            "albumId": album_id, "hash": hash, "mid": mid,
            "platform": "www", "vip_ver": "1", "vipver": "1"})
        req = urllib.request.Request(
            "https://wwwapi.kugou.com/yy/www/getPlayInfo",
            data=form.encode("utf-8"),
            headers={**hdrs, "Content-Type": "application/x-www-form-urlencoded",
                     "X-Forwarded-For": "1.1.1.1", "X-Real-Ip": "1.1.1.1"})
        j = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore"))
        u = ((j.get("data") or {}).get("url")) or ((j.get("data") or {}).get("play_url")) or ""
        if u:
            return u, "getPlayInfo"
    except Exception:
        pass
    # ② songinfo（老接口）
    try:
        req = urllib.request.Request(
            "https://wwwapi.kugou.com/yy/detail/songinfo?hash=" + hash,
            headers=hdrs)
        j = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore"))
        u = (j.get("data") or {}).get("play_url") or ""
        if u:
            return u, "songinfo"
    except Exception:
        pass
    # ③ m.kugouURL4（移动端，免 pid 时随机）
    try:
        import random
        pid = random.randint(10000, 99999)
        req = urllib.request.Request(
            f"https://m.kugou.com/app/i/kSongURL4?ver=1&clientver=1&platform=android"
            f"&showtype=5&hash={hash}&mid={mid}&albumid={album_id}&pid={pid}",
            headers={"User-Agent": KUGOU_UA, "Cookie": cookie})
        j = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore"))
        u = j.get("url") or ""
        if u:
            return u, "kSongURL4"
    except Exception:
        pass
    return "", "all-failed"


ME2_KUGOU = "https://api.moeyao.cn/meting?server=kugou&type=url&id="


def moe2_kugou_audio(h, timeout=30):
    """第三方 moe2 接口取酷狗整首音频（免 cookie、不受服务器 IP 风控）。返回 bytes，失败 b""。"""
    if not h:
        return b""
    try:
        req = urllib.request.Request(ME2_KUGOU + h, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        if len(data) > 10000:
            logger.info(f"[M2-KG] moe2 取到 {len(data)//1024}KB ({h[:12]}…)")
            return data
        logger.error(f"[M2-KG] 音频太短 {len(data)}B (可能只有试听)")
        return b""
    except Exception as e:
        logger.error(f"[M2-KG] moe2 失败: {type(e).__name__}: {str(e)[:120]}")
        return b""


def _audio_to_silk(audio_bytes, seconds, rate, start=0):
    """音频 bytes → 从 start 秒起截 seconds 秒 → SILK bytes。失败 b""。"""
    tmp = tempfile.mkdtemp(prefix="ktr")
    try:
        mp3p = os.path.join(tmp, "in.mp3")
        pcm = os.path.join(tmp, "in.pcm")
        slk = os.path.join(tmp, "o.silk")
        with open(mp3p, "wb") as f:
            f.write(audio_bytes)
        sec = max(1, min(int(seconds), 300))
        c1 = [FFMPEG, "-y", "-i", mp3p, "-ss", str(max(0, int(start))), "-t", str(sec), "-f", "s16le", "-ar", "24000", "-ac", "1", pcm]
        p = subprocess.run(c1, capture_output=True, timeout=180)
        if p.returncode != 0 or not os.path.exists(pcm):
            logger.error("[KUGOU-VIP] ffmpeg 失败: " + p.stderr.decode("utf-8", "ignore")[-150:])
            return b""
        p2 = _silk_run(pcm, slk, rate)
        if p2.returncode != 0 or not os.path.exists(slk):
            logger.error("[KUGOU-VIP] silkenc 失败: " + p2.stderr.decode("utf-8", "ignore")[-150:])
            return b""
        with open(slk, "rb") as f:
            sl = f.read()
        if not sl or sl[:1] != b"\x02":
            return b""
        return sl
    except Exception as e:
        logger.error(f"[KUGOU-VIP] 转码失败: {type(e).__name__}: {str(e)[:150]}")
        return b""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def make_kugou_audio(song, timeout=180):
    """酷狗歌曲 → 原始音频 bytes（mp3）。优先级: ①本地vipcache(已是SILK,返回b"") ②moe2 ③cookie直链。
    供 deliver_song 分段转 SILK 用。"""
    h = song.get("kugou_hash") or song.get("id") or ""
    # ② 第三方 moe2 (免 cookie, 整首 mp3)
    if h:
        audio = moe2_kugou_audio(h, timeout=min(timeout, 40))
        if audio:
            return audio
    # ③ cookie 在线直链
    cookie = load_kugou_cookie()
    if cookie and h:
        url, via = kugou_play_url(h, song.get("album_id", ""), song.get("mid", ""), cookie, timeout=30)
        if url:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": KUGOU_UA, "Cookie": cookie,
                                                           "Referer": "https://www.kugou.com/"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data = r.read()
                if len(data) > 10000:
                    return data
            except Exception as e:
                logger.error(f"[KUGOU-VIP] 直链下载失败 {type(e).__name__}: {str(e)[:120]}")
    return b""


def make_kugou_silk(song, seconds=300, timeout=180, rate=32000):
    """酷狗歌曲 → 截前 seconds 秒 → SILK 语音条。成功返回 silk bytes，失败 b""。
    优先级: ①本地 vipcache(零网络) → ②moe2 kugou 第三方(免cookie整首) → ③cookie 在线直链(VIP无损) → ④失败"""
    h = song.get("kugou_hash") or song.get("id") or ""

    # ① 本地缓存: 抓包入库过的歌直接读本地 SILK
    try:
        import vipcache
        cached = vipcache.hit(song.get("name", ""), song.get("artists", ""), h)
        if cached:
            logger.info(f"[KUGOU-VIP] 本地缓存命中 《{song.get('name')}》 {len(cached)//1024}KB")
            return cached
    except Exception:
        pass

    audio = make_kugou_audio(song, timeout)
    if audio:
        silk = _audio_to_silk(audio, seconds, rate)
        if silk:
            logger.info(f"[KUGOU-VIP] 取流成功 {len(silk)}B")
            return silk
    logger.error(f"[KUGOU-VIP] 全路径失败 hash={h[:16]} (回落网易云)")
    return b""


# ============ 歌曲试听（网易云搜id + moe2 直链 + ffmpeg 截断 + silk）============
# ffmpeg：优先静态版(零依赖)，兼容旧路径
import os as _os
_here = _os.path.dirname(_os.path.abspath(__file__))
FFMPEG = _os.environ.get('QQBOT_FFMPEG') or (_os.path.join(_here, 'ffmpeg_static') if _os.path.exists(_os.path.join(_here, 'ffmpeg_static')) else '/usr/bin/ffmpeg')
def _find_silkenc():
    _here = os.path.dirname(os.path.abspath(__file__))
    for c in [os.path.join(_here, "bin", "silkenc_tencent"), "/tmp/qq_bot/bin/silkenc_tencent"]:
        if os.path.exists(c):
            return c
    return "/tmp/qq_bot/bin/silkenc_tencent"
SILKENC = _find_silkenc()

def _silk_run(pcm_path, silk_path, rate=32000):
    """编码 PCM→SILK：silkenc_tencent 优先，否则 pilk。返回像 subprocess 的结果对象。"""
    class _R:
        returncode = 0
        stderr = b""
    if _os.path.exists(SILKENC):
        c2 = [SILKENC, pcm_path, silk_path, "-Fs_API", "24000", "-packetlength", "20", "-rate", str(rate), "-tencent", "-quiet"]
        return subprocess.run(c2, capture_output=True, timeout=120)
    try:
        import pilk
        pilk.encode(pcm_path, silk_path, pcm_rate=24000, tencent=True)
        return _R()
    except Exception as e:
        r=_R(); r.returncode=1; r.stderr=str(e).encode(); return r

NETEASE_SEARCH = "https://music.163.com/api/search/get/web"
ME2_AUDIO = "https://api.moeyao.cn/meting?server=netease&type=url&id="


def netease_song_id(name, artists="", limit=10, timeout=20):
    """网易云 web 搜索拿 song id（供 moe2 出音频用）。返回最佳匹配 id，匹配太弱返回 None。"""
    try:
        u = (f"{NETEASE_SEARCH}?csrf_token=&limit={limit}&type=1&"
             f"s={urllib.parse.quote(name)}")
        req = urllib.request.Request(
            u, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"})
        j = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode())
        songs = ((j.get("result") or {}).get("songs")) or []
        if not songs:
            return None
        q = _norm(name)
        want_artist = _norm(artists)
        best_id, best_sc = None, -1e9
        for s in songs:
            sn = _norm(s.get("name"))
            sa = _norm("/".join(a.get("name", "") for a in (s.get("artists") or [])))
            sc = 0
            if sn == q:
                sc += 100
            elif sn.startswith(q):
                sc += 50
            elif q in sn:
                sc += 30
            if want_artist and want_artist in sa:
                sc += 40
            if sc > best_sc:
                best_sc, best_id = sc, s.get("id")
        return best_id if best_sc >= 50 else None
    except Exception as e:
        logger.error(f"[MUSIC-NET] 网易云搜索失败: {type(e).__name__}: {str(e)[:120]}")
        return None


def make_preview_silk(name, artists="", seconds=300, timeout=120, rate=32000):
    """把歌曲本身截成试听 SILK 语音条（QQ 语音格式，最长 5 分钟/300s）。
    网易云搜id → moe2 下载完整MP3 → ffmpeg 截前 seconds 秒 → silkenc(rate) 编码。
    rate 音乐建议 32000+（比语音清晰）。成功返回 silk bytes，失败返回 b""（调用方退化为口播）。"""
    nid = netease_song_id(name, artists, timeout=min(timeout, 20))
    if not nid:
        logger.error(f"[MUSIC-TRAIL] 没找到《{name}》的网易云id，无试听")
        return b""
    # 云端无 silkenc 时由 _silk_run 走 pilk，不提前返回
    # 截断不超过 300s（QQ 语音条上限 5 分钟）
    seconds = max(1, min(int(seconds), 300))
    tmp = tempfile.mkdtemp(prefix="tr")
    try:
        mp3p = os.path.join(tmp, "in.mp3")
        pcm = os.path.join(tmp, "in.pcm")
        slk = os.path.join(tmp, "o.silk")
        req = urllib.request.Request(ME2_AUDIO + str(nid), headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            mp3 = r.read()
        if len(mp3) < 10000:
            logger.error(f"[MUSIC-TRAIL] 音频太短 {len(mp3)} bytes")
            return b""
        with open(mp3p, "wb") as f:
            f.write(mp3)
        c1 = [FFMPEG, "-y", "-i", mp3p, "-t", str(int(seconds)),
              "-f", "s16le", "-ar", "24000", "-ac", "1", pcm]
        p = subprocess.run(c1, capture_output=True, timeout=180)
        if p.returncode != 0 or not os.path.exists(pcm):
            logger.error("[MUSIC-TRAIL] ffmpeg 截断失败: " + p.stderr.decode("utf-8", "ignore")[-150:])
            return b""
        p2 = _silk_run(pcm, slk, rate)
        if p2.returncode != 0 or not os.path.exists(slk):
            logger.error("[MUSIC-TRAIL] silkenc 失败: " + p2.stderr.decode("utf-8", "ignore")[-150:])
            return b""
        with open(slk, "rb") as f:
            sl = f.read()
        if not sl or sl[:1] != b"\x02":
            logger.error("[MUSIC-TRAIL] SILK 头不对")
            return b""
        logger.info(f"[MUSIC-TRAIL] 试听编码成功 {len(sl)} bytes (rate={rate}, ≤{seconds}s)")
        return sl
    except Exception as e:
        logger.error(f"[MUSIC-TRAIL] 生成失败: {type(e).__name__}: {str(e)[:150]}")
        return b""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ============ 待选状态（每个会话存一份）============
_pending = {}   # chat_key -> {songs, page, kw, ts}
_plk = threading.Lock()
PENDING_TTL = 180  # 选歌有效期 3 分钟（秒）


def begin_session(chat_key, songs, kw, searched_pages=5):
    with _plk:
        _pending[chat_key] = {"songs": songs, "page": 0, "kw": kw, "ts": time.time(),
                              "searched_pages": searched_pages}
        # 清理 3 分钟前过期的会话
        now = time.time()
        for k in [k for k, v in _pending.items() if now - v["ts"] > PENDING_TTL and k != chat_key]:
            _pending.pop(k, None)


def _existing_hashes(songs):
    """已加载歌的 hash 集合（供懒加载去重）。"""
    out = set()
    for s in songs:
        h = s.get("kugou_hash") or s.get("id")
        if h:
            out.add(h)
    return out


def peek(chat_key):
    """取待选会话；超过 3 分钟视为过期，自动清除并返回 None。"""
    with _plk:
        v = _pending.get(chat_key)
        if v is None:
            return None
        if time.time() - v["ts"] > PENDING_TTL:
            _pending.pop(chat_key, None)
            return None
        # 翻页/选歌时刷新时间戳由调用方更新
        return v


def pop(chat_key):
    with _plk:
        return _pending.pop(chat_key, None)


def touch(chat_key):
    """翻页时刷新有效期（仍 3 分钟窗口）。"""
    with _plk:
        v = _pending.get(chat_key)
        if v is not None:
            v["ts"] = time.time()


def total_pages(songs):
    return max(1, (len(songs) + PAGE_SIZE - 1) // PAGE_SIZE)


# ============ 菜单卡片（markdown + keyboard）============
def _button(label, data, enter):
    return {
        "id": "",   # 后面按行统一编
        "render_data": {"label": label[:20], "visited_label": label[:20], "style": 1},
        "action": {
            "type": 2,                    # 指令按钮
            "permission": {"type": 2},    # 所有人可点
            "click_limit": 10,
            "data": str(data)[:60],
            "enter": bool(enter),         # False=点了回填输入框不自动发
            "at_bot_show_channel_list": False,
        },
    }


def build_menu(chat_key, songs, kw, page):
    """生成一页菜单卡片：(markdown, keyboard)。
    歌曲内容(序号·歌名·歌手·时长)放正文上面，按钮只放纯数字(每行4个更紧凑)，翻页按钮在底部。
    顶部随机一个表情包(每次发都不一样)。
    """
    tp = total_pages(songs)
    start = page * PAGE_SIZE
    end = min(start + PAGE_SIZE, len(songs))
    page_songs = songs[start:end]

    # ── 顶部随机大肥鱼, 嵌在卡片 markdown 里(QQ 客户端拉 URL 渲染)。
#    alt 留空: 图拉不动时不残留文字; 渲染成功则显示 GIF ──
    gif = pick_gif_url() or ""
    body_lines = [f"{start + j + 1}. {display_title(s)} - {s['artists']} · {_fmt_dur(s['durationMs'])}"
                  for j, s in enumerate(page_songs)]
    md_parts = []
    if gif:
        md_parts.append(f"![]({gif})")
    md_parts += [
        f"# 点歌《{kw.strip()}》",
        f"> 共 {len(songs)} 首 · 第 {page + 1}/{tp} 页 · **3分钟内**回数字有效",
        "\n".join(body_lines),
        "回数字选歌，或点下面数字按钮（回填不自动发）",
    ]
    md = "\n\n".join(md_parts)

    # ── 按钮：只放纯数字（1..N），每行 BTN_PER_ROW 个（更紧凑省空间）──
    btn_rows = []
    for i in range(0, len(page_songs), BTN_PER_ROW):
        row = []
        for j in range(i, min(i + BTN_PER_ROW, len(page_songs))):
            num = start + j + 1  # 全局序号
            row.append(_button(str(num), str(num), enter=True))
        if row:
            btn_rows.append(row)

    # 翻页按钮（enter=True 自动发出，翻页流畅）
    nav_row = []
    if page > 0:
        nav_row.append(_button("◀ 上一页", "prev", enter=True))
    if page < tp - 1:
        nav_row.append(_button("下一页 ▶", "next", enter=True))
    if nav_row:
        btn_rows.append(nav_row)

    # 统一编 button id（每条消息内唯一）
    kb_rows = []
    n = 0
    for row in btn_rows:
        btns = []
        for b in row:
            n += 1
            b["id"] = str(n)
            btns.append(b)
        kb_rows.append({"buttons": btns[:5]})
    keyboard = {"content": {"rows": kb_rows}}
    return md, keyboard


# ============ 选歌解析 ============
def parse_choice(chat_key, user_text):
    """解析用户回复：'next'/'>'→翻页；'prev'/'<'→上页；纯数字→选歌(全局序号)。
    返回 (kind, arg)：kind ∈ {'select','next','prev','none'}。"""
    t = user_text.strip().lower()
    if not t:
        return "none", 0
    if t in ("next", ">", "下", "翻页"):
        return "next", 0
    if t in ("prev", "<", "上", "上一页"):
        return "prev", 0
    m = re.fullmatch(r"\d+", t)
    if m:
        return "select", int(m.group())
    return "none", 0


def song_by_index(songs, idx):
    """按全局 1-based 序号取歌。"""
    if 1 <= idx <= len(songs):
        return songs[idx - 1]
    return None


# ============ 发歌（语音条 + 封面卡片）============
def download_cover(cover_url, timeout=15):
    """下载封面字节（带缓存）。失败返回空。"""
    if not cover_url:
        return b""
    os.makedirs(COVER_DIR, exist_ok=True)
    import hashlib
    key = hashlib.md5(cover_url.encode("utf-8")).hexdigest()
    for ext in (".jpg", ".png", ".webp"):
        p = os.path.join(COVER_DIR, key + ext)
        if os.path.exists(p) and os.path.getsize(p) > 512:
            return open(p, "rb").read()
    req = urllib.request.Request(
        cover_url, headers={"User-Agent": UA, "Referer": "https://www.kugou.com/"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    if not data or len(data) > COVER_MAX:
        return b""
    ct = (r.headers.get("content-type") or "").lower()
    ext = ".png" if "png" in ct else (".webp" if "webp" in ct else ".jpg")
    with open(os.path.join(COVER_DIR, key + ext), "wb") as f:
        f.write(data)
    return data


_seq = 0
_seqlock = None


def _next_seq():
    global _seq, _seqlock
    if _seqlock is None:
        _seqlock = threading.Lock()
    with _seqlock:
        _seq += 1
        return _seq


def _song_card_text(song):
    return (f"🎵《{display_title(song)}》—— {song['artists']}\n"
            f"📀 {song.get('album') or '未知专辑'} · {_fmt_dur(song.get('durationMs'))}")


async def _send_image(bot, message, data, fname, use_msg_id=False):
    """上传本地图片(file_type=1) 发富媒体图(msg_type=7)。
    use_msg_id=False(默认)走主动推送 msg_seq；同一轮里多条连发时只有第一条能用 msg_id，
    否则后发那条会被腾讯去重挡掉（报 消息被去重 请检查msgseq）。"""
    from botpy.http import Route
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
        route = (Route("POST", "/v2/groups/{group_openid}/files", group_openid=gid)
                 if gid else Route("POST", "/v2/users/{openid}/files", openid=uid))
        up = await http.request(route, json={
            "file_type": 1, "file_name": fname, "file_data": b64})
        info = (up or {}).get("file_info") if isinstance(up, dict) else None
        if not info:
            raise RuntimeError("上传图片无 file_info: " + str(up)[:140])
        kw = {"msg_type": 7, "content": " ", "media": {"file_info": info}}
        mid = getattr(message, "id", None)
        if use_msg_id and mid:
            kw["msg_id"] = mid
        else:
            kw["msg_seq"] = _next_seq()
        if gid:
            await bot.api.post_group_message(group_openid=gid, **kw)
        else:
            await bot.api.post_c2c_message(openid=uid, **kw)
    finally:
        if old is not None:
            http.timeout = old


async def _send_text(bot, message, text, use_msg_id=False):
    """发纯文字(msg_type=0)。use_msg_id=True 才作为被动回复(带 msg_id，省配额)；
    多条连发时后续必须用主动推送(False)，否则同一 msg_id 会被去重。"""
    gid = getattr(message, "group_openid", None) or ""
    uid = ""
    try:
        uid = getattr(message.author, "user_openid", "") or ""
    except Exception:
        pass
    mid = getattr(message, "id", None)
    if gid:
        kw = {"group_openid": gid, "msg_type": 0, "content": text}
        if use_msg_id and mid:
            kw["msg_id"] = mid
        else:
            kw["msg_seq"] = _next_seq()
        await bot.api.post_group_message(**kw)
    else:
        kw = {"openid": uid, "msg_type": 0, "content": text}
        if use_msg_id and mid:
            kw["msg_id"] = mid
        else:
            kw["msg_seq"] = _next_seq()
        await bot.api.post_c2c_message(**kw)


async def _send_menu_card(bot, message, md, keyboard):
    """发菜单卡片(msg_type=2 markdown+keyboard)，失败降级纯文本。"""
    gid = getattr(message, "group_openid", None) or ""
    uid = ""
    try:
        uid = getattr(message.author, "user_openid", "") or ""
    except Exception:
        pass
    mid = getattr(message, "id", None)
    kw = {"msg_type": 2, "markdown": {"content": md}, "keyboard": keyboard}
    if mid:
        kw["msg_id"] = mid
        kw["msg_seq"] = _next_seq()
    try:
        if gid:
            await bot.api.post_group_message(group_openid=gid, **kw)
        else:
            await bot.api.post_c2c_message(openid=uid, **kw)
        return True
    except Exception as e:
        logger.error(f"[MENU-FAIL] {type(e).__name__}: {str(e)[:150]}")
        return False


async def deliver_song(bot, message, song, say_voice=True, with_sticker=True):
    """选中一首后：大肥鱼表情 + 语音条 + 封面图 + 歌曲卡片。
    多条连发只有第一条(语音)用 msg_id 省配额，其余走主动推送 msg_seq，避免同一 msg_id 被去重。"""
    import asyncio
    gid = getattr(message, "group_openid", None) or ""
    uid = ""
    try:
        uid = getattr(message.author, "user_openid", "") or ""
    except Exception:
        pass

    # ① 大肥鱼表情（按需求关闭, 不再发图案）
    # if with_sticker:
    #     try:
    #         import stickers
    #         st = stickers.pick_sticker("开心", gid or uid)
    #         await stickers.send_sticker(bot, message, st)
    #     except Exception as e:
    #         logger.error(f"[MUSIC-STICKER] {type(e).__name__}: {e}")

    # ② 语音条：优先「酷狗VIP登录态」直链截 5 分钟；无 cookie/失败再回落「网易云 moe2」；再失败退口播
    if say_voice:
        try:
            import voice
            # 语音条按每段 ≤300 秒(QQ语音条上限)拆分：第一条发满5分钟，超出部分再发下一条
            sent = 0
            # ① 酷狗原始音频（moe2 免cookie / cookie直链）
            audio = await asyncio.to_thread(make_kugou_audio, song, 180)
            if audio:
                for part, st in enumerate((0, 300)):
                    seg = await asyncio.to_thread(_audio_to_silk, audio, 300, 32000, st)
                    if seg:
                        await voice.send_voice(bot, message, seg, part)
                        sent += 1
                if sent:
                    logger.info(f"[MUSIC-TRAIL] 已发酷狗试听 {sent} 段 (选歌 {song['name']})")
            # ② 酷狗全失败 → 回落网易云（也拆两段）
            if not sent:
                nid = await asyncio.to_thread(netease_song_id, song["name"], song.get("artists", ""), 20)
                if nid:
                    try:
                        req = urllib.request.Request(ME2_AUDIO + str(nid), headers={"User-Agent": "Mozilla/5.0"})
                        with urllib.request.urlopen(req, timeout=120) as r:
                            mp3 = r.read()
                        if len(mp3) > 10000:
                            for part, st in enumerate((0, 300)):
                                seg = await asyncio.to_thread(_audio_to_silk, mp3, 300, 32000, st)
                                if seg:
                                    await voice.send_voice(bot, message, seg, part)
                                    sent += 1
                    except Exception as e:
                        logger.error(f"[MUSIC-NET2] 网易云两段失败 {type(e).__name__}: {e}")
            # ③ 全拿不到 → 口播
            if not sent:
                line = f"来啦，给你点了《{song['name']}》，{song.get('artists','')}唱的，"
                line += f"时长{_fmt_dur(song.get('durationMs'))}，试听没拿到，点卡片里链接听～"
                chunks = await asyncio.to_thread(voice.gen_silk, line, "温柔女友", True)
                if chunks:
                    for i, s in enumerate(chunks):
                        await voice.send_voice(bot, message, s, i)
                logger.info(f"[MUSIC-VOICE] 试听拿不到，退口播(选歌 {song['name']})")
        except Exception as e:
            logger.error(f"[MUSIC-VOICE-ERR] {type(e).__name__}: {e}")

    # ③ 封面图（按需求关闭, 不再发图案）
    # try:
    #     cover = await asyncio.to_thread(download_cover, song.get("cover", ""))
    #     if cover:
    #         await _send_image(bot, message, cover, f"music_{song.get('id', '')[:12]}.jpg", use_msg_id=False)
    # except Exception as e:
    #     logger.error(f"[MUSIC-COVER] {e}")

    # ④ 歌曲卡片文字（主动推送，避免去重）
    await _send_text(bot, message, _song_card_text(song), use_msg_id=False)


# 供 deliver_song 内部用的别名（避免模块内直接引用自身名冲突）
def music_fmt_dur(ms):
    return _fmt_dur(ms)


if __name__ == "__main__":
    kw = " ".join(__import__("sys").argv[1:]) or "晴天"
    songs = rank_songs(search_kugou(kw, 21), kw)
    print(f"搜索《{kw}》命中 {len(songs)} 首，页数 {total_pages(songs)}")
    for i, s in enumerate(songs[:7], 1):
        print(f"  {i}. {s['name']} - {s['artists']} · {_fmt_dur(s['durationMs'])}")