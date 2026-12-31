"""Read-only interoperability test on Windows, using two virtual descriptors.

Run with python -B windows/interop.py after building LabUSB.exe. No real USB
device is queried, attached, or detached. Only loopback TCP 3240 is opened.
"""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "mac"), str(HERE.parent / "tests")]
from labusb.server import Exporter, bus_id
from test_server import Backend, DEVICES

HOST = "127.0.0.1"


async def output(exe, *args):
    process = await asyncio.create_subprocess_exec(
        str(exe), *args, cwd=str(exe.parent),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        data, error = await asyncio.wait_for(process.communicate(), timeout=10)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        raise
    if process.returncode:
        raise RuntimeError(f"{exe.name} failed with {process.returncode}: {error!r}")
    return data.decode("utf-8")


async def main():
    backend = Backend()
    devices = [DEVICES[0], replace(DEVICES[1], name="复合设备 Beta")]
    exporter = Exporter(backend, devices, HOST)
    exporter.aliases[devices[0].key] = "左侧示波器"
    server = await asyncio.start_server(exporter.accept, HOST, 3240)
    try:
        async with server:
            probe = await output(HERE / "LabUSB.exe", "--probe", HOST)
            expected = [
                dict(busid=bus_id(i, exporter.share_id), vid=f"{dev.vid:04X}", pid=f"{dev.pid:04X}",
                     name=exporter.aliases.get(dev.key, dev.name), speed=dev.speed, interfaces=len(dev.interfaces))
                for i, dev in enumerate(devices, 1)
            ]
            if json.loads(probe) != expected:
                raise AssertionError(probe)
            print("PASS LabUSB.exe --probe: 2 devices, UTF-8 names, IDs, speeds and interface counts")
            folder = os.environ.get("ProgramW6432") or os.environ["ProgramFiles"]
            cli = Path(folder) / "USBip" / "usbip.exe"
            if cli.is_file():
                listing = await output(cli, "list", "-r", HOST)
                for dev, entry in zip(devices, expected):
                    if (f"/labusb/v2/{exporter.share_id}/{entry['name']}" not in listing or
                            entry["busid"] not in listing or
                            f"({dev.vid:04x}:{dev.pid:04x})" not in listing.lower()):
                        raise AssertionError(listing)
                print("PASS usbip.exe list -r: same two devices")
            else:
                print("SKIP usbip-win2 CLI not installed")
    finally:
        await exporter.shutdown()
    if backend.handles:
        raise AssertionError("Read-only clients unexpectedly requested a device import")


if __name__ == "__main__":
    asyncio.run(main())
