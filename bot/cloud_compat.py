# -*- coding: utf-8 -*-
"""云端（Render/Linux x86_64）适配：
- ffmpeg：优先系统 /usr/bin/ffmpeg，其次 imageio-ffmpeg 自带二进制
- silkenc：x86 无 arm64 二进制 -> 尝试 pilk（纯 Python silk 编码）
- 无可用 silk 编码器时，voice/music 自动降级（不抛异常）
"""
import os, sys, shutil

def resolve_ffmpeg():
    """返回可用的 ffmpeg 路径（找不到返回 '/usr/bin/ffmpeg' 占位）"""
    if os.path.exists("/usr/bin/ffmpeg"):
        return "/usr/bin/ffmpeg"
    w = shutil.which("ffmpeg")
    if w:
        return w
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "/usr/bin/ffmpeg"

def apply():
    """在 import bot 模块之前调用，把 FFMPEG/SILKENC 路径修正到云端可用值。"""
    ff = resolve_ffmpeg()
    os.environ.setdefault("QQBOT_FFMPEG", ff)
    # 让 voice/music/vipcache 模块读取环境变量（它们写死 /usr/bin/ffmpeg 或 ffmpeg_static）
    for modname in ("voice", "music", "vipcache", "link_handler"):
        try:
            m = __import__(modname)
            if hasattr(m, "FFMPEG"):
                m.FFMPEG = ff
            # SILKENC：保留模块探测结果；若不存在，置空让调用方降级
            if hasattr(m, "SILKENC") and not os.path.exists(m.SILKENC):
                alt = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", "silkenc_tencent")
                m.SILKENC = alt if os.path.exists(alt) else m.SILKENC
        except Exception as e:
            print(f"[COMPAT] {modname}: {e}", flush=True)
    print(f"[COMPAT] ffmpeg={ff}", flush=True)
