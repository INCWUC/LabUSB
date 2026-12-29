"""Private, line-delimited JSON transport for the native LabUSB application."""
import argparse
import asyncio
import ctypes
import json
import logging
from pathlib import Path
import sys

from labusb.control import Control

MAX_REQUEST = 32768


def hardware():
    if getattr(sys, "frozen", False):
        import usb1
        # Explicitly select the signed library in the bundle. Never depend on
        # the current directory, Homebrew or a system-wide Python environment.
        path = Path(sys._MEIPASS) / "libusb-1.0.dylib"
        usb1.loadLibrary(ctypes.CDLL(str(path)))
    from labusb.hardware import Hardware
    return Hardware()


async def exchange(control, data: bytes) -> bytes:
    try:
        request = json.loads(data)
        if not isinstance(request, dict):
            raise ValueError("操作格式无效")
        result = dict(ok=True, state=await control.handle(request))
    except (ValueError, OSError, RuntimeError) as exc:
        result = dict(ok=False, error=str(exc))
    except Exception as exc:
        logging.exception("USB 操作失败")
        result = dict(ok=False, error=f"USB 操作失败，{exc}")
    return json.dumps(result, ensure_ascii=True, separators=(",", ":")).encode() + b"\n"


async def serve(control, source, sink, discovery=True):
    if discovery:
        await control.discovery.enable()
    watch = asyncio.create_task(control.monitor())
    try:
        while True:
            # One command and one response at a time. Pipe EOF signals that
            # the GUI has exited and all USB claims must be released.
            data = await asyncio.to_thread(source.readline, MAX_REQUEST + 1)
            if not data:
                break
            if len(data) > MAX_REQUEST or not data.endswith(b"\n"):
                raise ValueError("无效的控制请求长度")
            reply = await exchange(control, data)
            sink.write(reply)
            sink.flush()
    finally:
        control.discovery.close()
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
        await control.stop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--no-discovery", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    hw = hardware()
    try:
        asyncio.run(serve(Control(hw), sys.stdin.buffer, sys.stdout.buffer, not args.no_discovery))
    finally:
        hw.close()


if __name__ == "__main__":
    main()
