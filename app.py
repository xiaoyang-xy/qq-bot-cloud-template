# -*- coding: utf-8 -*-
"""
纯 QQ 机器人云端服务（用户自助部署版）
只运行 QQ 机器人（botpy），不含任何聊天室代码。
- POST /api/config : 上传机器人配置（X-Admin-Secret 鉴权）
- GET  /api/status : 机器人在线状态
- GET  /           : 健康检查（保活）
环境变量：PORT, ADMIN_SECRET, BOT_TOKEN(可选)
"""
import asyncio, base64, hashlib, hmac, json, os, time, traceback
from pathlib import Path
from aiohttp import web

BASE = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", str(BASE / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)
PORT = int(os.environ.get("PORT", "10000"))
ADMIN_SECRET = os.environ.get("ADMIN_SECRET", "")
CONTROL_SECRET = os.environ.get("CONTROL_SECRET", "")
CONFIG_FILE = DATA_DIR / "config.json"
BOT_DIR = BASE / "bot"

# Bootstrap config from env (for hosts with no upload/manage UI on free tier)
if not CONFIG_FILE.exists():
    _b64 = os.environ.get("BOT_CONFIG_B64", "").strip()
    if _b64:
        try:
            import base64 as _b64mod
            _raw = _b64mod.b64decode(_b64)
            json.loads(_raw.decode("utf-8"))  # validate
            CONFIG_FILE.write_bytes(_raw)
            print("[CFG] config.json bootstrapped from BOT_CONFIG_B64", flush=True)
        except Exception as _e:
            print(f"[CFG] BOT_CONFIG_B64 bootstrap failed: {_e}", flush=True)

_bot_state = {"online": False, "appid": "", "message": "", "bots": [], "count": 0}
_bot_restart_flag = asyncio.Event()
_active_bots = []


def _check_admin(request):
    if not ADMIN_SECRET:
        return True
    h = request.headers.get("X-Admin-Secret", "")
    return bool(h and hmac.compare_digest(h, ADMIN_SECRET))


async def health(request):
    return web.Response(text="OK", content_type="text/plain")


async def api_status(request):
    return web.json_response({
        "ok": True, "bot_online": _bot_state.get("online", False),
        "appid": _bot_state.get("appid", ""), "message": _bot_state.get("message", ""),
        "count": _bot_state.get("count", 0), "bots": _bot_state.get("bots", []),
        "ts": int(time.time()),
    })



async def api_command(request):
    """云端反向控制：点歌 / 指令 / 主动推送 / 状态查询"""
    if not CONTROL_SECRET:
        return web.json_response({"ok": False, "error": "CONTROL_SECRET 未配置"}, status=503)
    h = request.headers.get("X-Control-Secret", "")
    if not hmac.compare_digest(h, CONTROL_SECRET):
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "bad json"}, status=400)
    try:
        import sys
        sys.path.insert(0, str(BOT_DIR))
        import control
        result = await control.dispatch(_active_bots, payload, CONTROL_SECRET)
        return web.json_response(result)
    except Exception as e:
        return web.json_response({"ok": False, "error": f"{type(e).__name__}: {e}"}, status=500)


async def api_config(request):
    raw = await request.read()
    if not _check_admin(request):
        return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
    try:
        cfg = json.loads(raw.decode("utf-8"))
    except Exception:
        return web.json_response({"ok": False, "error": "bad json"}, status=400)
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    n = len(cfg.get("bots", [])) if isinstance(cfg, dict) else 0
    print(f"[CFG] 收到配置（{n} 个机器人），重启机器人...", flush=True)
    _bot_restart_flag.set()
    return web.json_response({"ok": True, "message": "配置已接收，机器人重启中"})


async def run_bot():
    """启动多个 botpy QQBot；配置变更时全部重启。"""
    import sys
    os.environ["QQBOT_CLOUD"] = "1"
    sys.path.insert(0, str(BOT_DIR))
    try:
        import cloud_compat
        cloud_compat.apply()
    except Exception as e:
        print(f"[COMPAT] {e}", flush=True)

    while True:
        _active_bots.clear()
        _bot_restart_flag.clear()
        try:
            cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            print("[BOT] 等待配置上传...", flush=True)
            _bot_state.update({"online": False, "message": "等待配置", "bots": [], "count": 0})
            await _bot_restart_flag.wait()
            continue

        bots = cfg.get("bots") if isinstance(cfg, dict) else None
        if not isinstance(bots, list):
            bots = [cfg] if isinstance(cfg, dict) and cfg.get("appid") else []

        valid = []
        for b in bots:
            if not isinstance(b, dict):
                continue
            appid = str(b.get("appid") or "").strip()
            secret = str(b.get("secret") or "").strip()
            if appid and secret:
                valid.append((appid, secret, b))

        if not valid:
            print("[BOT] 无有效机器人配置，等待配置", flush=True)
            _bot_state.update({"online": False, "message": "等待配置", "bots": [], "count": 0})
            await _bot_restart_flag.wait()
            continue

        bot_files = []
        for appid, secret, b in valid:
            safe = "".join(c for c in appid if c.isalnum() or c in "-_")[:40]
            bf = DATA_DIR / f"bot_{safe}.json"
            bf.write_text(json.dumps(b, ensure_ascii=False, indent=2), encoding="utf-8")
            bot_files.append((appid, secret, bf))

        status_bots = [{"appid": a, "secret": (sec[:4] + "***") if sec else ""} for a, sec, _ in valid]
        _bot_state.update({"online": True, "count": len(valid), "bots": status_bots,
                           "appid": valid[0][0], "message": f"运行中 {len(valid)} 个机器人"})

        _active_bots[:] = [b for _, _, b in [(a, s, bf) for a, s, bf in bot_files]] if False else _active_bots
        try:
            from core.config import Config
            from core.bot import QQBot
            for appid, secret, bf in bot_files:
                try:
                    config = Config(bf)
                    bot = QQBot(config)
                    print(f"[BOT] 启动 AppID={appid}", flush=True)
                    tasks.append(asyncio.create_task(bot.start(appid, secret)))
                    # ACTIVE_BOTS_REGISTER
                    _active_bots.append(bot)
                except Exception as e:
                    print(f"[BOT] AppID={appid} 启动失败: {e}", flush=True)
            await _bot_restart_flag.wait()
            print("[BOT] 收到新配置，全部重启", flush=True)
        except Exception as e:
            print(f"[BOT] 启动异常: {e}", flush=True)
            traceback.print_exc()
            _bot_state.update({"online": False, "message": f"启动失败: {str(e)[:80]}"})
            await asyncio.sleep(10)
        finally:
            for t in tasks:
                if not t.done():
                    t.cancel()
                    try:
                        await t
                    except Exception:
                        pass
            _bot_state["online"] = False


async def main():
    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/api/status", api_status)
    app.router.add_post("/api/config", api_config)
    app.router.add_post("/api/command", api_command)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    print(f"[SERVER] QQ机器人云端服务 listening on {PORT}", flush=True)
    asyncio.create_task(run_bot())
    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
