"""语音模块：文字 → KK真人TTS(MP3,带声调语气) → ffmpeg→PCM(24k) → silkenc_tencent→SILK(QQ标准 \x02#!SILK_V3) → 上传file_type=3 → 发语音msg_type=7"""
import os, json, base64, shutil, subprocess, tempfile, urllib.request, urllib.parse, re
from core.logger import logger

FFMPEG = os.environ.get("QQBOT_FFMPEG", "/usr/bin/ffmpeg")
def _find_silkenc():
    _here = os.path.dirname(os.path.abspath(__file__))
    for c in [os.path.join(_here, "bin", "silkenc_tencent"), "/tmp/qq_bot/bin/silkenc_tencent"]:
        if os.path.exists(c):
            return c
    return "/tmp/qq_bot/bin/silkenc_tencent"
SILKENC = _find_silkenc()

def _silk_encode(pcm_path, silk_path, rate=24000):
    """编码 PCM→SILK：优先用 silkenc_tencent；不存在时用 pilk（云端）。"""
    if os.path.exists(SILKENC):
        c2 = [SILKENC, pcm_path, silk_path, "-Fs_API", str(rate),
              "-packetlength", "20", "-rate", "25000", "-tencent", "-quiet"]
        p2 = subprocess.run(c2, capture_output=True, timeout=60)
        if p2.returncode != 0:
            return "silkenc:" + p2.stderr.decode("utf-8", "ignore")[-150:]
        return ""
    try:
        import pilk
        pilk.encode(pcm_path, silk_path, pcm_rate=rate, tencent=True)
        return ""
    except Exception as e:
        return f"pilk:{type(e).__name__}:{e}"
KK_API = "https://api-v2.yuafeng.cn/API/kktts.php"

KK_VOICES = {
    "温柔女友": "94515b46345cc63b379bc046f5f88dd6",
    "苹果香":   "94b8f3ec59b18723224b7ac5e3fa3a07",
    "网恋音":   "6240a7ed1f462fdf1b143b3b406ec379",
    "夹子音":   "ded710805a714c2a4523b84a8ed96388",
    "青瘦音":   "5ba65879589987546208ed81ade54ca1",
    "甜御音":   "504f0c1ad23cb7200c1ebf6b39465f78",
}
DEFAULT_VOICE = "温柔女友"
MAX_SEC = 40

_EMOJI_RE = re.compile("[\U00010000-\U0001FFFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u2190-\u21FF]+")
_MD_RE = re.compile(r"[*_`#>\[\]()]")


def _resolve_voice(voice):
    if not voice:
        voice = DEFAULT_VOICE
    if voice in KK_VOICES:
        return KK_VOICES[voice]
    if len(voice) >= 16 and all(c in "0123456789abcdefABCDEF" for c in voice):
        return voice
    return KK_VOICES[DEFAULT_VOICE]


def spokenify(text):
    t = (text or "").strip()
    if not t:
        return ""
    t = _EMOJI_RE.sub("", t)
    t = _MD_RE.sub("", t)
    t = t.replace("|", "，")
    t = re.sub(r"\s+", " ", t).strip()
    return t


def synth_kk(text, voice=DEFAULT_VOICE, timeout=60):
    url = (f"{KK_API}?action=voice&content={urllib.parse.quote(text)}"
           f"&voice_id={_resolve_voice(voice)}")
    req = urllib.request.Request(url, headers={"User-Agent": "qq-bot-voice/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode("utf-8"))
    if not d or d.get("code") != 0:
        raise RuntimeError(f"KK:{d}")
    mu = (d.get("data") or {}).get("url") or ""
    if not mu:
        raise RuntimeError("KK 未返回音频地址")
    with urllib.request.urlopen(mu, timeout=timeout) as a:
        mp3 = a.read()
    if len(mp3) < 100:
        raise RuntimeError("KK 返回的不是有效 MP3")
    return mp3


def _mp3_to_silk(mp3, start=0.0, limit=0):
    tmp = tempfile.mkdtemp(prefix="vv")
    try:
        mp3p = os.path.join(tmp, "in.mp3")
        pcm = os.path.join(tmp, "in.pcm")
        slk = os.path.join(tmp, "o.silk")
        with open(mp3p, "wb") as f:
            f.write(mp3)
        cmd = [FFMPEG, "-y"]
        if start:
            cmd += ["-ss", f"{float(start):.3f}"]
        cmd += ["-i", mp3p]
        if limit:
            cmd += ["-t", str(int(limit))]
        cmd += ["-f", "s16le", "-ar", "24000", "-ac", "1", pcm]
        p = subprocess.run(cmd, capture_output=True, timeout=120)
        if p.returncode != 0:
            return b"", 0.0, "ffmpeg:" + p.stderr.decode("utf-8", "ignore")[-150:]
        with open(pcm, "rb") as f:
            pb = f.read()
        dur = len(pb) / 48000.0
        if len(pb) < 24000:
            return b"", dur, "PCM 太短"
        err = _silk_encode(pcm, slk, 24000)
        if err:
            return b"", dur, err
        with open(slk, "rb") as f:
            sl = f.read()
        if not sl or sl[:1] != b"\x02":
            return b"", dur, "SILK 头不对"
        return sl, dur, ""
    except Exception as e:
        return b"", 0.0, f"{type(e).__name__}: {e}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def gen_silk(text, voice=DEFAULT_VOICE, spoken=True):
    raw = (text or "").strip()
    if not raw:
        return []
    if spoken:
        raw = spokenify(raw)
    if not raw:
        return []
    mp3 = synth_kk(raw, voice)
    total_dur = _mp3_to_silk(mp3, 0.0, 0)[1]
    chunks = []
    if total_dur <= MAX_SEC + 1:
        s, d, e = _mp3_to_silk(mp3, 0.0, 0)
        if s:
            chunks.append(s)
        else:
            logger.error(f"[VOICE] 编码失败: {e}")
    else:
        for off in range(0, int(total_dur), MAX_SEC):
            s, d, e = _mp3_to_silk(mp3, float(off), MAX_SEC)
            if s:
                chunks.append(s)
    return chunks


_seq = 0
_seqlock = None


def _next_seq():
    global _seq, _seqlock
    import threading
    if _seqlock is None:
        _seqlock = threading.Lock()
    with _seqlock:
        _seq += 1
        return _seq


async def send_voice(bot, message, silk, part=0):
    # 兼容两种 botpy: 官方 qq-botpy 的 Route 在 botpy.http, 旧版在 botpy.core.route
    try:
        from botpy.http import Route
    except Exception:
        from botpy.core.route import Route
    b64 = base64.b64encode(silk).decode("ascii")
    gid = getattr(message, "group_openid", None) or ""
    uid = ""
    try:
        uid = getattr(message.author, "user_openid", "") or ""
    except Exception:
        pass
    if not gid and not uid:
        raise RuntimeError("没有 group_openid 也没有 user_openid")
    http = bot.api._http
    old = getattr(http, "timeout", None)
    try:
        http.timeout = max(int(old or 5), 90)
        if gid:
            route = Route("POST", "/v2/groups/{group_openid}/files", group_openid=gid)
        else:
            route = Route("POST", "/v2/users/{openid}/files", openid=uid)
        up = await http.request(route, json={
            "file_type": 3, "file_name": f"voice_{part}.silk", "file_data": b64,
        })
        info = (up or {}).get("file_info") if isinstance(up, dict) else None
        if not info:
            raise RuntimeError("上传没拿到 file_info: " + str(up)[:140])
        kw = {"msg_type": 7, "content": " ", "media": {"file_info": info},
              "msg_seq": 3}  # 固定 3：文字1/表情2/语音3，避免同 msg_id 去重冲突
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


if __name__ == "__main__":
    import sys
    txt = sys.argv[1] if len(sys.argv) > 1 else "你好呀，我是你要吃饱"
    print("spokenify:", spokenify(txt))
    ch = gen_silk(txt, DEFAULT_VOICE)
    for i, c in enumerate(ch):
        print(f"段{i}: {len(c)}B head={c[:11]}")
    open("/tmp/qq_bot/_selfcheck.silk", "wb").write(ch[0] if ch else b"")
    print("OK 共", len(ch), "段")
