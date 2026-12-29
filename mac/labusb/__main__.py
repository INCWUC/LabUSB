import argparse
import asyncio
import logging
import os
import signal
import sys
import webbrowser

from .control import Control
from .panel import Panel


async def serve(hw, args):
    control = Control(hw)
    panel = Panel(control)
    if not args.no_discovery:
        await control.discovery.enable()
    panel.start()
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    if sys.platform == "darwin":
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            loop.add_signal_handler(sig, stopped.set)
    try:
        print(f"\nLabUSB · Mac 共享端\n在本机浏览器打开 {panel.url}\n"
              "使用期间请保留此终端。按 Control+C 停止所有共享并退出。\n", flush=True)
        if not args.no_browser and not (hasattr(os, "geteuid") and os.geteuid() == 0):
            await asyncio.to_thread(webbrowser.open, panel.url)
        await stopped.wait()
    finally:
        control.discovery.close()
        await panel.close()


def main():
    parser = argparse.ArgumentParser(description="LabUSB · 局域网 USB 共享")
    parser.add_argument("--list", action="store_true", help="仅列出设备，不启动服务")
    parser.add_argument("--no-browser", action="store_true", help="只在终端打印控制台链接")
    parser.add_argument("--no-discovery", action="store_true", help="关闭局域网自动发现")
    parser.add_argument("--capture", action="store_true", help="连接时尝试临时分离 Mac 正占用的系统驱动")
    parser.add_argument("--verbose", action="store_true", help="输出详细日志")
    args = parser.parse_args()
    logging.basicConfig(format="%(asctime)s  %(message)s", datefmt="%H:%M:%S",
                        level=logging.DEBUG if args.verbose else logging.INFO)
    try:
        from .hardware import Hardware
        hw = Hardware(capture=args.capture)
        try:
            if args.list:
                for d in hw.scan():
                    print(f"{d.key:18}  {d.vid:04x}:{d.pid:04x}  {d.name}  ({len(d.interfaces)} 个接口)")
            else:
                asyncio.run(serve(hw, args))
        finally:
            hw.close()
    except KeyboardInterrupt:
        pass
    except (ImportError, OSError, RuntimeError) as error:
        sys.exit(f"无法启动 LabUSB，{error}。请检查 Python、libusb 和 libusb1 安装。")


if __name__ == "__main__":
    main()
