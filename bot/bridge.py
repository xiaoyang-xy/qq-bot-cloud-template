"""App <-> Bot 共享桥接（bot 侧）。

App 与 bot 无法互访私有目录，但都能读写 App 的外部私有目录：
  /storage/emulated/0/Android/data/com.woyaochibao.botmanager/files/
（App 无需权限即可读写该目录；bot 通过挂载的 /sdcard 访问。）

  bridge.json         App 写 -> bot 读（配置/开关/命令）
  bridge_status.json  bot 写 -> App 读（在线状态/当前appid/开关）

每 3 秒检查一次桥接文件。开关变更写回 config.json（Config 热重载生效）；
AppID/Secret 变更写入 config.json 并置 .bot_restart_request（需重启重连）。
"""
import json
import os
import threading
import time
import sys as _sys
from pathlib import Path

APP_PRIVATE = Path("/storage/emulated/0/Android/data/com.woyaochibao.botmanager/files")
SHARED_DIR = Path("/storage/emulated/0/qq-bot-manager")
BRIDGE_IN = SHARED_DIR / "bot_bridge.json"
BRIDGE_OUT = SHARED_DIR / "bot_bridge_status.json"
RESTART_FLAG = SHARED_DIR / ".bot_restart_request"

bot_dir = Path(__file__).resolve().parent
RESTART_EPOCH = int(time.time())  # 本进程启动时刻，用于判断重启请求是否针对自己

FEATURE_KEYS = [
    "ai_chat", "draw", "music", "persona", "camera", "bili_video",
    "link_parser", "group_admin", "stickers", "keywords", "access_control",
]


class BotBridge:
    def __init__(self, config, config_path):
        self.config = config
        self.config_path = Path(config_path)
        if not self.config_path.is_absolute():
            self.config_path = bot_dir / self.config_path
        self._stop = threading.Event()
        self._thread = None
        self._last_mtime = 0.0
        self._status = {
            "online": True,
            "appid": str(config.get("appid", "")),
            "features": {k: bool((config.get("features_enabled", {}) or {}).get(k, True)) for k in FEATURE_KEYS},
            "needs_restart": False,
            "ts": 0,
            "message": "",
        }

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="app-bridge")
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as e:
                self._status["message"] = f"bridge error: {type(e).__name__}: {e}"
            finally:
                self._write_status()
                self._stop.wait(3)

    def _read_bridge(self):
        if not BRIDGE_IN.exists():
            return None
        try:
            mtime = BRIDGE_IN.stat().st_mtime
            if mtime == self._last_mtime:
                return None
            self._last_mtime = mtime
            return json.loads(BRIDGE_IN.read_text(encoding="utf-8"))
        except Exception:
            return None

    def _load_config(self):
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    def _tick(self):
        data = self._read_bridge()
        if not data:
            self._status["online"] = True
            self._status["ts"] = int(time.time())
            if str(self._status.get("message","")).startswith("bridge error"):
                self._status["message"] = ""
            return

        cmd = str(data.get("command", "")).lower()
        incoming_appid = str(data.get("appid", "")).strip()
        incoming_secret = str(data.get("secret", "")).strip()
        features = data.get("features_enabled")
        owner = data.get("owner_openids") or data.get("owner_openid")

        cur = self._load_config()
        changed = []

        # 功能开关：合并写回 config.json（热重载，无需重启）
        if isinstance(features, dict):
            feats = dict(cur.get("features_enabled", {}))
            for k in FEATURE_KEYS:
                if k in features:
                    nv = bool(features[k])
                    if feats.get(k, True) != nv:
                        changed.append(f"{k}:{feats.get(k, True)}->{nv}")
                    feats[k] = nv
            cur["features_enabled"] = feats
            if "ai_chat" in features:
                cur.setdefault("ai", {})["enabled"] = bool(features["ai_chat"])
            self._status["features"] = feats

        # 用户自配 AI（热重载，不重启）
        incoming_ai = data.get("ai")
        if isinstance(incoming_ai, dict):
            ai_cur = dict(cur.get("ai", {}))
            for k, v in incoming_ai.items():
                ai_cur[k] = v
            # ai.enabled 跟随 ai_chat 开关
            if "ai_chat" in features:
                ai_cur["enabled"] = bool(features["ai_chat"])
            cur["ai"] = ai_cur
            changed.append("ai配置")
            # 画图配置跟随对话接口：App 目前只下发 ai 配置，不下发 draw 配置。
            # 画图与对话通常是同一服务商，自动补全 draw 的 api_base/api_key；
            # model 仅在缺省时给一个默认文生图模型（用户可在 config 里覆盖）。
            draw_cur = dict(cur.get("draw", {}) or {})
            if not draw_cur.get("api_base"):
                draw_cur["api_base"] = ai_cur.get("api_base", "")
            if not draw_cur.get("api_key"):
                draw_cur["api_key"] = ai_cur.get("api_key", "")
            # model 缺省值：App 界面里用户配的画图模型就是 agnes-image-2.5-flash，
            # 但当前 App 不下发到 bridge；这里作为缺省（服务端默认 dall-e 不可用），
            # 用户在 config.json 的 draw.model 里配了其它值则优先用用户的。
            if not draw_cur.get("model"):
                draw_cur["model"] = "agnes-image-2.5-flash"
            draw_cur.setdefault("enabled", True)
            cur["draw"] = draw_cur

        # 用户自配 cookies（热重载）→ 映射到 bot 各模块实际读取的字段
        incoming_cookies = data.get("cookies")
        if isinstance(incoming_cookies, dict):
            c_cur = dict(cur.get("cookies", {}))
            c_cur.update(incoming_cookies)
            cur["cookies"] = c_cur
            # B站视频模块读 config["bili"]["cookie"]
            if "bilibili_cookie" in incoming_cookies:
                cur.setdefault("bili", {})["cookie"] = incoming_cookies["bilibili_cookie"]
            # 酷狗模块读 config["kugou"]["cookie"]（如有）
            if "kugou_cookie" in incoming_cookies:
                kc = incoming_cookies["kugou_cookie"]
                cur.setdefault("kugou", {})["cookie"] = kc
                # 关键：music.py 的 load_kugou_cookie() 读独立文件，必须同步写入
                try:
                    ck = bot_dir.parent.parent / "tmp" / "qq_bot" / "config" / "kugou_cookie.txt"
                    ck.parent.mkdir(parents=True, exist_ok=True)
                    ck.write_text(str(kc or ""), encoding="utf-8")
                except Exception as e:
                    print(f"[BRIDGE] 写酷狗cookie文件失败: {e}")
            changed.append("cookies")

        # 画图配置（用户自配）：App 可能下发 draw / image_gen / image section，
        # 或扁平 draw_api_base/draw_api_key/draw_model 字段。原样透传到 config.json，
        # 供 draw.py 读取（draw.py 另有回退到 ai 配置的逻辑）。
        for sec_name in ("draw", "image_gen", "image", "drawing"):
            incoming_sec = data.get(sec_name)
            if isinstance(incoming_sec, dict):
                csec = dict(cur.get(sec_name, {}))
                for k, v in incoming_sec.items():
                    if v not in (None, ""):
                        csec[k] = v
                    elif k in ("api_key", "key", "token"):
                        # 允许显式清空 key
                        csec[k] = v
                cur[sec_name] = csec
                changed.append(sec_name + "配置")
        # 扁平字段
        for flat in ("draw_api_base", "draw_api_key", "draw_model",
                     "image_api_base", "image_api_key", "image_model",
                     "draw_api", "draw_base"):
            if flat in data and data[flat] not in (None, ""):
                cur[flat] = data[flat]
                changed.append(flat)

        if "enabled" in data:
            cur["enabled"] = bool(data["enabled"])

        # AppID / Secret 变更：写配置 + 置重启标志
        cred_changed = bool(incoming_appid and incoming_appid != str(cur.get("appid", ""))) or \
                       bool(incoming_secret and incoming_secret != str(cur.get("secret", "")))
        if cred_changed:
            if incoming_appid:
                cur["appid"] = incoming_appid
            if incoming_secret:
                cur["secret"] = incoming_secret
            if owner:
                cur["owner_openids"] = owner if isinstance(owner, list) else [owner]
            try:
                RESTART_FLAG.write_text(str(int(time.time())), encoding="utf-8")
            except Exception:
                pass
            self._status["needs_restart"] = True
            self._status["message"] = "凭证已更新，需重启机器人以连接新 AppID"
        elif cmd == "restart":
            try:
                RESTART_FLAG.write_text(str(int(time.time())), encoding="utf-8")
            except Exception:
                pass
            self._status["needs_restart"] = True
            self._status["message"] = "已请求重启"
        else:
            self._status["needs_restart"] = RESTART_FLAG.exists()

        self.config_path.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        if changed and not cred_changed:
            self._status["message"] = "开关已更新: " + ", ".join(changed[:6])

        self._status["online"] = True
        self._status["appid"] = incoming_appid or str(cur.get("appid", ""))
        self._status["ts"] = int(time.time())

        # ---- 自重启：检测到新于本进程的重启请求就 exec 自己 ----
        try:
            if RESTART_FLAG.exists():
                ts = int(float(RESTART_FLAG.read_text(encoding="utf-8").strip() or 0))
                if ts > RESTART_EPOCH:
                    try: RESTART_FLAG.unlink()
                    except Exception: pass
                    print("[BRIDGE] 收到重启请求，正在重启机器人...", flush=True)
                    import subprocess
                    subprocess.Popen(
                        [_sys.executable, "-u", "main.py", str(self.config_path)],
                        cwd=str(bot_dir), start_new_session=True,
                        stdout=open(str(bot_dir / "bot_stdout.log"), "a"),
                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    )
                    os._exit(0)
        except Exception as e:
            if "execv" not in str(type(e).__name__):
                pass

        # 清空 command，避免重复执行
        try:
            data["command"] = ""
            BRIDGE_IN.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                os.chmod(BRIDGE_IN, 0o666)
            except Exception:
                pass
        except Exception:
            pass

    def _write_status(self):
        try:
            self._status["ts"] = int(time.time())
            SHARED_DIR.mkdir(parents=True, exist_ok=True)
            tmp = BRIDGE_OUT.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._status, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o666)
            os.replace(tmp, BRIDGE_OUT)
            os.chmod(BRIDGE_OUT, 0o666)
        except Exception:
            pass