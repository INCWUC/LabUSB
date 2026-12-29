"""Run the compiled WPF discovery client against the actual macOS UDP protocol."""
import asyncio
import json
from pathlib import Path
import sys

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "mac"))
from labusb.discovery import Discovery


async def main():
    host = "127.0.0.1"
    service = Discovery(lambda ip: "waiting", bind=host, port=0)
    await service.enable()
    if not service.transport:
        raise RuntimeError(service.error)
    try:
        port = service.transport.get_extra_info("sockname")[1]
        exe = BASE / "windows" / "LabUSB.exe"
        p = await asyncio.create_subprocess_exec(
            str(exe), "--discover-loopback", str(port), stdout=asyncio.subprocess.PIPE)
        out, _ = await asyncio.wait_for(p.communicate(), 12)
        if p.returncode:
            raise RuntimeError("Discovery test client failed")
        result = json.loads(out)
        assert result["macs"] == [dict(address=host, code=service.code, state="waiting")], result
        assert service.snapshot()["peers"] == [dict(address=host, code=result["client"])]
        print("PASS Windows and Mac matched both temporary codes via UDP loopback")
    finally:
        service.close()


if __name__ == "__main__":
    asyncio.run(main())
