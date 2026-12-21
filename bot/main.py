"""QQ 机器人框架 - 主入口"""
import asyncio
import json
import signal
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from core.bot import QQBot
from core.config import Config


async def main():
    if len(sys.argv) > 1:
        config_path = Path(sys.argv[1])
    else:
        config_path = BASE_DIR / "config.json"

    if not config_path.exists():
        print("=" * 50)
        print("首次运行 - 生成默认配置...")
        print("=" * 50)
        Config.create_default(config_path)
        print(f"\n请编辑 {config_path} 填入真实的 AppID 和 AppSecret，然后重新运行。")
        sys.exit(1)

    config = Config(config_path)
    appid = config.get("appid", "")
    secret = config.get("secret", "")

    if not appid or appid in ("你的AppID", "", "0"):
        print(f"[ERROR] AppID 未配置。请编辑 {config_path}")
        sys.exit(1)
    if not secret or secret in ("你的AppSecret", "", "0"):
        print(f"[ERROR] AppSecret 未配置。请编辑 {config_path}")
        sys.exit(1)

    bot = QQBot(config)

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def on_term(sig, frame):
        try:
            sig_name = signal.Signals(sig).name
        except (ValueError, AttributeError):
            sig_name = str(sig)
        print(f"\n[STOP] 收到信号 {sig_name}，准备退出...")
        loop.call_soon_threadsafe(stop_event.set)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, on_term)
        except Exception:
            pass

    print(f"[START] QQ Bot 启动中... AppID={appid}")
    start_task = asyncio.create_task(bot.start(appid, secret))
    stop_task = asyncio.create_task(stop_event.wait())

    done, pending = await asyncio.wait(
        {start_task, stop_task},
        return_when=asyncio.FIRST_COMPLETED
    )

    if stop_task in done:
        print("[STOP] 开始优雅退出...")
        bot.shutdown()
        if not start_task.done():
            start_task.cancel()
            try:
                await start_task
            except asyncio.CancelledError:
                pass
    else:
        stop_task.cancel()
        try:
            await start_task
        except Exception as e:
            print(f"[ERROR] 网关异常: {e}")

    print("[EXIT] 机器人已停止")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[EXIT] 手动中断")