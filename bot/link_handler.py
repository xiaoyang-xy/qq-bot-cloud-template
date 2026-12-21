"""解析指令的媒体下载与发送：视频→群文件/视频消息，音乐→SILK语音条。"""
import os, ssl, time, urllib.request, subprocess, threading

_HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(_HERE, "link_cache")
os.makedirs(CACHE, exist_ok=True)
UA = "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36"


def _ctx():
    c = ssl.create_default_context()
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE
    return c


def download(url, ext="mp4", referer="", max_mb=200, compress=False):
    """下载到 link_cache，返回路径或 None。compress=True 时用 ffmpeg 压到 <=max_mb。"""
    tag = "%d.%s" % (int(time.time() * 1000), ext)
    raw = os.path.join(CACHE, "raw_" + tag)
    out = os.path.join(CACHE, "out_" + tag)
    try:
        h = {"User-Agent": UA}
        if referer:
            h["Referer"] = referer
        req = urllib.request.Request(url, headers=h)
        with urllib.request.urlopen(req, timeout=120, context=_ctx()) as r:
            total = int(r.headers.get("Content-Length") or 0)
            got = 0
            with open(raw, "wb") as f:
                while True:
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if total and got > max_mb * 1024 * 1024:
                        return None, "文件过大(>%dMB)" % max_mb
        size = os.path.getsize(raw)
        if size < 5000:
            return None, "下载内容过小"
        if compress:
            # 重编码压体积（视频）
            import os as _o; _ff = _o.environ.get("QQBOT_FFMPEG", "ffmpeg")
            cmd = [_ff, "-y", "-i", raw, "-c:v", "libx264", "-crf", "28",
                   "-preset", "veryfast", "-pix_fmt", "yuv420p",
                   "-vf", "scale='min(1280,iw)':-2", "-c:a", "aac", "-b:a", "96k",
                   "-movflags", "+faststart", out]
            r = subprocess.run(cmd, capture_output=True, timeout=300)
            if r.returncode != 0 or not os.path.exists(out):
                return None, "ffmpeg压缩失败: " + r.stderr.decode("utf-8", "ignore")[-80:]
            if os.path.getsize(out) > max_mb * 1024 * 1024:
                return None, "压缩后仍超%dMB" % max_mb
            os.remove(raw)
            return out, None
        # 不压缩，直接改名
        os.replace(raw, out)
        return out, None
    except Exception as e:
        for p in (raw, out):
            try:
                os.remove(p)
            except Exception:
                pass
        return None, str(e)[:100]


def audio_to_silk(audio_path, seconds=300, rate=32000):
    """本地音频文件 → SILK bytes。复用 music 的转码（读 bytes）。"""
    try:
        import music
        with open(audio_path, "rb") as f:
            data = f.read()
        return music._audio_to_silk(data, seconds, rate)
    except Exception:
        return b""


def cleanup(path):
    try:
        os.remove(path)
    except Exception:
        pass
