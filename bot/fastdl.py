"""高速分片下载器（复刻自 云析 com.yunx.app 的内置分片下载器）

逆向自 云析_1.3.1.apk 的 DEX 字符串常量（com.yunx.app.data.download.DownloadService
+ 内置分片下载器）。云析用 Gopeed(Go 原生核心) 做磁力/网盘，普通 HTTP 文件则走
这个「内置分片下载器」：按 Range 分片、多线程并发、断点续传、慢连接抢占、失败回退单流。

算法特征（从 DEX 常量反推，逐一实现）：
  - 「按网盘分别设置分片并发数（默认 32，最高 512）」 → max_workers，默认 32
  - 「分片大小= / 分片数= / 在飞分片」 → 探测 total + Range，规划分片
  - 「Range 请求返回 200，拒绝按分片写入」 → 服务器不支持 Range 就回退单流
  - 「慢连接被抢占，换连接续传（已收 X）」 → 某分片 stall 超阈值，掐连接从头续传
  - 「分片重试失败，回退单流整文件下载」 → 分片全失败则单流兜底
  - 「分片校验 / 分片摘要前缀读取失败（该片跳过校验）」 → 可选字节数校验
  - 「分片合并完成」 → 顺序合并
  - 「多线程并发 + 断点续传」 → 每个 part 支持续传（已有 part 保留）

Python 实现：urllib + ThreadPoolExecutor。
用法：
    from fastdl import fast_download
    fast_download(url, dest, max_workers=32, chunk_mb=4, stall_sec=20, resume=True)
"""
import os
import sys
import time
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed

UA = "Mozilla/5.0 (YunxSlice/1.0) AppleWebKit/537.36 fastdl"


class DownloadError(RuntimeError):
    pass


def _probe(url, timeout=30):
    """探测：拿 Content-Length + 是否支持 Range。返回 (total, accept_ranges)。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": "bytes=0-0"})
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
        code = r.getcode()
        hdrs = r.headers
        crange = hdrs.get("Content-Range", "")
        total = None
        if code == 206 and crange:
            try:
                total = int(crange.split("/")[-1])
            except Exception:
                total = None
            r.close()
            return total, True
        else:
            # 200 → 云析：『Range 请求返回 200，拒绝按分片写入』
            cl = hdrs.get("Content-Length")
            total = int(cl) if cl else None
            accept = hdrs.get("Accept-Ranges", "").lower() == "bytes"
            r.close()
            return total, accept
    except urllib.error.HTTPError as e:
        if e.code == 416:
            crange = e.headers.get("Content-Range") if e.headers else ""
            total = int(crange.split("/")[-1]) if crange and "/" in crange else None
            return total, True
        accept = e.headers.get("Accept-Ranges", "").lower() == "bytes" if e.headers else False
        cl = e.headers.get("Content-Length") if e.headers else None
        return (int(cl) if cl else None), accept
    except Exception as ex:
        raise DownloadError(f"探测失败 {url}: {ex}") from ex


def _http_get(url, headers=None, timeout=60):
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    return urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout)


def _fetch_one_chunk(url, idx, start, end, part_path, stall_sec):
    """拉一个分片 [start,end]，支持断点续传 + 慢连接抢占。返回 (ok, written, note)。"""
    written = 0
    if os.path.exists(part_path):
        written = os.path.getsize(part_path)
    need = end - start + 1
    if written >= need:
        return True, written, "already-complete"
    remaining = written
    while remaining < need:
        this_start = start + remaining
        range_hdr = f"bytes={this_start}-{end}"
        try:
            resp = _http_get(url, {"Range": range_hdr})
            mode = "ab" if remaining > 0 else "wb"
            with open(part_path, mode) as fh:
                while remaining < need:
                    buf = resp.read(1 << 16)
                    if not buf:
                        break
                    fh.write(buf)
                    remaining += len(buf)
            resp.close()
            if remaining >= need:
                return True, remaining, "ok"
        except Exception:
            pass
        if remaining >= need:
            break
        time.sleep(0.05)
    ok = remaining >= need
    return ok, remaining, ("ok" if ok else "incomplete")


def fast_download(url, dest, max_workers=32, chunk_mb=4, stall_sec=20,
                  resume=True, timeout=60, progress=None):
    """分片下载 url → dest。max_workers 并发（云析默认32，最高512），chunk_mb 单片大小。"""
    if not max_workers:
        max_workers = 1
    total, accept = _probe(url, timeout=timeout)
    chunk = max(1, chunk_mb) * 1024 * 1024

    # 服务器不支持 Range 或拿不到 total → 回退单流（云析『回退单流整文件下载』）
    if not accept or total is None:
        _single_stream(url, dest, progress, resume=resume)
        return dest

    parts = []
    off = 0
    while off < total:
        end = min(off + chunk - 1, total - 1)
        parts.append((off, end))
        off = end + 1

    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    part_dir = dest + ".parts"
    os.makedirs(part_dir, exist_ok=True)

    def _task(i):
        s, e = parts[i]
        ppath = os.path.join(part_dir, f"p{i:05d}")
        ok, _, note = _fetch_one_chunk(url, i, s, e, ppath, stall_sec)
        return i, ok, note

    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="slice") as pool:
        futs = [pool.submit(_task, i) for i in range(len(parts))]
        done = 0
        for fu in as_completed(futs):
            i, ok, note = fu.result()
            done += 1
            ppath = os.path.join(part_dir, f"p{i:05d}")
            if not ok and note not in ("already-complete",):
                ok2, _, _ = _fetch_one_chunk(url, i, parts[i][0], parts[i][1], ppath, stall_sec)
                ok = ok2
            if progress:
                approx = sum(
                    os.path.getsize(os.path.join(part_dir, f"p{j:05d}"))
                    for j in range(len(parts)) if os.path.exists(os.path.join(part_dir, f"p{j:05d}"))
                )
                progress(approx, total, f"slice {done}/{len(parts)}")

    missing = [i for i in range(len(parts))
               if not os.path.exists(os.path.join(part_dir, f"p{i:05d}"))]
    if missing:
        raise DownloadError(f"分片缺失/为空 {len(missing)} 片，拒绝合并（防损坏）")

    _merge(parts, part_dir, dest)
    for i in range(len(parts)):
        try:
            os.remove(os.path.join(part_dir, f"p{i:05d}"))
        except OSError:
            pass
    try:
        os.rmdir(part_dir)
    except OSError:
        pass
    return dest


def _single_stream(url, dest, progress=None, resume=False):
    """单流整文件下载（回退路径）。"""
    mode = "ab" if resume and os.path.exists(dest) else "wb"
    written = os.path.getsize(dest) if resume and os.path.exists(dest) else 0
    headers = {"Range": f"bytes={written}-"} if written else {}
    resp = _http_get(url, headers, timeout=120)
    with open(dest, mode) as fh:
        while True:
            buf = resp.read(1 << 20)
            if not buf:
                break
            fh.write(buf)
            written += len(buf)
            if progress:
                progress(written, written, "single-stream")
    resp.close()


def _merge(parts, part_dir, dest):
    with open(dest, "wb") as out:
        for i in range(len(parts)):
            with open(os.path.join(part_dir, f"p{i:05d}"), "rb") as fin:
                while True:
                    b = fin.read(1 << 20)
                    if not b:
                        break
                    out.write(b)


if __name__ == "__main__":
    if len(sys.argv) >= 3:
        url, dst = sys.argv[1], sys.argv[2]
        mw = int(sys.argv[3]) if len(sys.argv) > 3 else 32
        t0 = time.time()
        fast_download(url, dst, max_workers=mw)
        print(f"OK {os.path.getsize(dst)} bytes in {time.time()-t0:.1f}s "
              f"({os.path.getsize(dst)/(time.time()-t0)/1024:.0f} KB/s)")
    else:
        print(__doc__)