"""VIP 歌曲本地缓存：一次抓多首(一个或多个 HAR) → 批量入库 → 点歌命中本地 SILK(零等待, 不碰网络)。

为什么做这个：酷狗在线取流(/v5/url)对服务器 IP 有 20028 风控, 纯 Python 拿不到新直链。
但抓包抓下来的 CDN 直链能下载, 下完存本地 SILK 后, 以后点这些歌直接读本地, 不需要 token/在线。

用法:
  python3 vipcache.py /path/a.har /path/b.har      # 批量入库(下载+转SILK+建索引)
  python3 vipcache.py --scan                       # 自动扫 /storage/emulated/0/包/*.har
  python3 vipcache.py --list                        # 列出已入库歌
  代码内: import vipcache; vipcache.hit(歌名, 歌手, kugou_hash) -> silk bytes (b"" 未命中)
"""
import os, re, json, time, glob, base64, sys, tempfile, shutil, subprocess, urllib.request, urllib.parse, urllib.error

BOT = os.environ.get("QQ_BOT_DIR", "/tmp/qq_bot")
VIP = os.path.join(BOT, "vip_songs")
INDEX = os.path.join(VIP, "index.json")
FFMPEG = "/usr/bin/ffmpeg"
SILKENC = os.path.join(BOT, "bin", "silkenc_tencent")
HAR_DIR = "/storage/emulated/0/包"

KG_HEADERS = {"User-Agent": "1070-11630-P2P-ActP-wifi-PXY(W)",
              "KG-FAKE": "2424105226", "KG-RC": "1", "KG-RF": "FF9E62A595A3DE18"}


def _idx():
    os.makedirs(VIP, exist_ok=True)
    return json.load(open(INDEX)) if os.path.exists(INDEX) else {}


def _save(d):
    json.dump(d, open(INDEX, "w"), ensure_ascii=False, indent=2)


def _decode_body(raw):
    try:
        return raw.encode("utf-8").decode("unicode_escape", errors="ignore")
    except Exception:
        return raw


def extract(har_path):
    """解析一个 HAR, 返回 {key: {name, artist, hash, url, ext, pa}}"""
    txt = open(har_path, encoding="utf-8", errors="ignore").read()
    print(f"\n### {os.path.basename(har_path)} ({len(txt)//1048576}MB)")

    # 1) 收集带时间位置的"歌名定位事件"(audio_climax 最贴近播放/下载, 与 CDN 成对交替出现)
    climax = []  # [(offset_in_txt, 歌名)]
    for m in re.finditer(r'\\"?audio_id\\?"\s*:\s*\\"?(\d+)\\"?[^}]*?\\"?audio_name\\?"\s*:\s*\\"?([^"\\,]+)', txt):
        if m.group(2):
            climax.append((m.start(), m.group(2)))
    # 搜索结果全量歌名(去重, 作单首兜底)
    all_names = [n for _, n in climax]
    for m in re.finditer(r'\\"?SongName\\?"\s*:\s*\\"?([^"\\,]+)\\"?', txt):
        if m.group(1) and m.group(1) not in all_names:
            all_names.append(m.group(1))

    # 2) CDN 直链: 按时间配"前面最近"的歌名定位(连播时 climax→CDN 交替, 各配各的)
    out = {}
    uniq_names = list(dict.fromkeys(all_names))
    for m in re.finditer(r'"url"\s*:\s*"(http[^"]*(?:fs\.youthandroid|qujx\.|quku\.|/yp/full/)[^"]*)"', txt):
        u = m.group(1)
        off = m.start()
        pa = re.search(r"pa(\d+)_", u)
        pa = pa.group(1) if pa else ""
        ext = (u.rsplit(".", 1)[-1] if "." in u.rsplit("/", 1)[-1] else "flac").lower()
        # 前面最近的 climax 歌名
        name, best = "", -1
        for noff, nname in climax:
            if noff < off and noff > best:
                best, name = noff, nname
        # 没配到且整个 HAR 只有一首歌名 → 落到它(单首场景)
        if not name and len(uniq_names) == 1:
            name = uniq_names[0]
        rec = {"name": name, "artist": name.split(" - ")[1] if " - " in name else "",
               "url": u, "pa": pa, "ext": ext}
        out[pa or u[-18:]] = rec
    print(f"  CDN 直链 {len(out)} 条, climax 定位 {len(climax)} 条, 歌名池 {len(uniq_names)}")
    return out


def download(url, dest):
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=KG_HEADERS), timeout=180)
        data = r.read()
        open(dest, "wb").write(data)
        return r.status, len(data)
    except urllib.error.HTTPError as e:
        return e.code, 0
    except Exception as e:
        print(f"    下载失败 {type(e).__name__} {str(e)[:100]}")
        return None, 0


def to_silk(src, dest, secs=300):
    tmp = tempfile.mkdtemp()
    try:
        pcm = os.path.join(tmp, "a.pcm")
        p = subprocess.run([FFMPEG, "-y", "-i", src, "-t", str(secs), "-f", "s16le", "-ar", "24000", "-ac", "1", pcm],
                           capture_output=True, timeout=150)
        if p.returncode != 0:
            return None
        p2 = subprocess.run([SILKENC, pcm, dest, "-Fs_API", "24000", "-packetlength", "20", "-rate", "32000", "-tencent", "-quiet"],
                            capture_output=True, timeout=90)
        return dest if os.path.exists(dest) and os.path.getsize(dest) > 1000 else None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def sync(paths):
    os.makedirs(VIP, exist_ok=True)
    idx = _idx()
    seen = set()
    for hp in paths:
        for key, rec in extract(hp).items():
            name = rec["name"] or f"song_{key}"
            safe = re.sub(r"[^a-zA-Z0-9_\u4e00-\u9fff]", "_", name)[:40] or key[:20]
            ext = rec.get("ext", "flac")
            fpath = os.path.join(VIP, f"{safe}.{ext}")
            spath = os.path.join(VIP, f"{safe}.silk")
            if not os.path.exists(fpath):
                st, n = download(rec["url"], fpath)
                if st not in (200, 206) or n == 0:
                    print(f"    跳过 {name} (HTTP {st})")
                    continue
                print(f"    下载 {name}.{ext} = {n//1024}KB")
            silk = None
            if ext in ("flac", "mp3", "m4a", "aac"):
                silk = to_silk(fpath, spath, 300)
                if silk:
                    print(f"      → SILK {os.path.getsize(spath)//1024}KB")
            idx[key] = {
                "name": name, "artist": rec.get("artist", ""), "pa": rec.get("pa", ""),
                "file": f"{safe}.{ext}", "silk": f"{safe}.silk" if silk else None,
                "url": rec["url"], "size": os.path.getsize(fpath) if os.path.exists(fpath) else 0,
                "ts": time.strftime("%Y-%m-%d %H:%M"),
            }
            seen.add(key)
    _save(idx)
    print(f"\n✅ 入库 {len(seen)} 条, 缓存库共 {len(idx)} 首")
    return idx


def _norm(s):
    return re.sub(r"\s+", "", str(s).lower())


def hit(name="", artist="", kugou_hash="", size_only=False):
    """点歌命中本地缓存。返回 silk bytes (b""=未命中)。先 hash, 再 pa, 再歌名+歌手模糊。"""
    idx = _idx()
    if not idx:
        return b""
    # 1) 按 hash
    if kugou_hash:
        h = _norm(kugou_hash)
        for v in idx.values():
            if v.get("pa") and h and (str(v["pa"]) in h or h in str(v.get("hash", ""))):
                pass
    # 2) 按歌名+歌手 (优先带 artist 命中, 再 name 前缀)
    qn, qa = _norm(name), _norm(artist)
    best, best_score = None, -1e9
    for k, v in idx.items():
        vn, va = _norm(v.get("name", "")), _norm(v.get("artist", ""))
        sc = 0
        if qn:
            if vn == qn:
                sc += 100
            elif vn.startswith(qn):
                sc += 60
            elif qn in vn:
                sc += 30
        if qa and (qa == va):
            sc += 40
        elif qa and qa in va:
            sc += 20
        if sc > best_score and sc > 0:
            best_score, best = sc, k
    target = best
    if not target:
        return b""
    v = idx[target]
    spath = os.path.join(VIP, v.get("silk") or "")
    if v.get("silk") and os.path.exists(spath):
        return open(spath, "rb").read()
    # 没 SILK 但有源文件, 现场转一次
    fpath = os.path.join(VIP, v.get("file", ""))
    if os.path.exists(fpath):
        spath = os.path.join(VIP, f"{os.path.basename(fpath)}.silk")
        if to_silk(fpath, spath, 300) and os.path.exists(spath):
            v["silk"] = os.path.basename(spath)
            _save(idx)
            return open(spath, "rb").read()
    return b""


def cmd_list():
    idx = _idx()
    if not idx:
        print("(VIP 缓存空) 抓一个 HAR 放 /storage/emulated/0/包 后跑 --scan")
        return
    print(f"VIP 缓存 {len(idx)} 首:")
    for k, v in idx.items():
        print(f"  🎵 {v.get('name', k):<24} {v.get('size',0)//1024:>6}KB silk={'有' if v.get('silk') else '无'} {v.get('ts','')}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(0)
    c = sys.argv[1]
    if c == "--list":
        cmd_list()
    elif c == "--scan":
        hs = sorted(glob.glob(os.path.join(HAR_DIR, "*.har")))
        print(f"扫到 {len(hs)} 个 HAR:")
        for h in hs:
            print("  ", h)
        sync(hs) if hs else print("  (没有 HAR)")
    elif c == "--hit":
        b = hit(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
        print("命中" if b else "未命中", len(b), "bytes")
    else:
        sync(sys.argv[1:])
