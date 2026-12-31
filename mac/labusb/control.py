"""Local control plane. Only explicitly selected devices enter the USB/IP list."""
import asyncio
import logging
import socket
import secrets
from dataclasses import asdict

from .discovery import Discovery, lan_address
from .server import Exporter, clean_name


def route_to(peer: str) -> str:
    # Ask the kernel which local interface routes to this PC. No packet is sent.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((peer, 3240))
        local = sock.getsockname()[0]
    if peer == local:
        raise ValueError("这里需要填写 Windows 地址，请勿填写 Mac 自己的地址")
    return local


class Control:
    def __init__(self, hardware, *, port=3240):
        self.hw = hardware
        self.port = port
        self.lock = asyncio.Lock()
        self.scan_lock = asyncio.Lock()
        self.scan_error = ""
        self.available = {}
        self.aliases: dict[str, str] = {}
        self.export = None
        self.listener = None
        self.address = ""
        self.version = 0
        self.discovery = Discovery(self.peer_status)

    def peer_status(self, address: str) -> str:
        if self.export is None:
            return "waiting"
        return "ready" if self.export.peer == address else "busy"

    async def scan(self) -> None:
        # Don't hold the control lock over slow native descriptor reads.
        async with self.scan_lock:
            found = await asyncio.to_thread(self.hw.scan)
            async with self.lock:
                self._publish(found)
                self.scan_error = ""

    async def monitor(self, interval=4.0) -> None:
        """Keep hotplug detection running even if the browser has been closed."""
        while True:
            await asyncio.sleep(interval)
            if self.export is None or self.scan_lock.locked():
                continue
            try:
                await self.scan()
            except Exception as exc:
                message = str(exc) or "请检查终端日志"
                if self.scan_error != message:
                    logging.warning("后台 USB 扫描失败，%s", message)
                self.scan_error = message

    def _publish(self, found) -> None:
        # A token names one physical attachment. A replug must never silently
        # inherit permission from another device with the same VID, PID or port.
        prior = {id(d): token for token, d in self.available.items()}
        devices = {prior.get(id(d)) or secrets.token_hex(8): d for d in found}
        if devices.keys() == self.available.keys():
            return
        self.available = devices
        self.aliases = {k: label for k, label in self.aliases.items() if k in devices}
        self.version += 1
        if self.export:
            live = {id(d) for d in devices.values()}
            kept = [d for d in self.export.slots.values() if id(d) in live]
            if len(kept) != len(self.export.slots):
                self.export.configure(kept, unplugged=True)
            self._sync_aliases()

    def _sync_aliases(self) -> None:
        if self.export:
            self.export.aliases = {self.available[k].key: label for k, label in self.aliases.items()}

    def rename(self, token, alias) -> None:
        if not isinstance(token, str) or token not in self.available:
            raise ValueError("设备已移除，请重新选择")
        if not isinstance(alias, str) or not alias.isprintable() or "/" in alias or "\\" in alias:
            raise ValueError("别名不能包含斜杠、反斜杠或控制字符")
        label = alias.strip(" ")
        if len(label) > 32:
            raise ValueError("别名最多 32 个字符")
        if self.aliases.get(token, "") == label:
            return
        if label:
            self.aliases[token] = label
        else:
            self.aliases.pop(token, None)
        self._sync_aliases()
        self.version += 1

    def state(self) -> dict:
        export = self.export
        rows = []
        slots = {id(d): n for n, d in export.slots.items()} if export else {}
        for token, dev in self.available.items():
            n = slots.get(id(dev))
            rows.append(dict(token=token, name=clean_name(dev.name) or "USB 设备",
                             alias=self.aliases.get(token, ""),
                             code=f"{dev.vid:04X}:{dev.pid:04X}", location=dev.key,
                             interfaces=len(dev.interfaces), speed=dev.speed,
                             classes=sorted({dev.device_class, *(c for c, _, _ in dev.interfaces)} - {0}),
                             bus=f"1-{n}" if n else "", connected=bool(n and n in export.active),
                             claimed=bool(export and dev.key in export.claimed),
                             traffic=asdict(export.traffic[n]) if n else None,
                             error=export.errors.get(n, "") if n else ""))
        return dict(devices=rows, version=self.version, address=self.address,
                    peer=export.peer if export else "", capture=self.hw.capture,
                    scanError=self.scan_error, discovery=self.discovery.snapshot())

    async def apply(self, peer, selected) -> None:
        peer = lan_address(peer)
        if not isinstance(selected, list) or not selected:
            raise ValueError("请至少选择一台 USB 设备")
        if not all(isinstance(k, str) and k in self.available for k in selected):
            raise ValueError("设备已变化，请刷新后再试")
        devices = [self.available[k] for k in selected]
        if self.export:
            if self.export.peer != peer:
                raise ValueError("请先停止共享，再更换 Windows 地址")
            self.export.configure(devices)
        else:
            address = route_to(peer)
            export = Exporter(self.hw, devices, peer)
            self.listener = await asyncio.start_server(export.accept, address, self.port)
            self.export, self.address = export, address
        self._sync_aliases()
        self.version += 1

    async def revoke(self, token) -> None:
        device = self.available.get(token) if isinstance(token, str) else None
        if not self.export or not any(d is device for d in self.export.slots.values()):
            raise ValueError("这台设备已停止共享，请刷新后再试")
        others = [d for d in self.export.slots.values() if d is not device]
        if not others:
            await self.stop()
            return
        # Withdraw the slot before disconnecting. A stale Windows import can
        # no longer reopen this device, even if its handle is still closing.
        self.export.configure(others, unplugged=True)
        self.version += 1

    async def stop(self) -> None:
        if self.listener:
            self.listener.close()
            await self.export.shutdown()
            await self.listener.wait_closed()
            self.export = self.listener = None
            self.address = ""
            self.version += 1

    async def handle(self, request: dict) -> dict:
        action = request.get("action")
        if action == "scan":
            await self.scan()
        async with self.lock:
            if action in ("apply", "stop", "revoke", "rename"):
                if request.get("version") != self.version:
                    raise ValueError("设备列表已变化，请刷新后再试")
                if action == "apply":
                    await self.apply(request.get("peer"), request.get("selected"))
                elif action == "revoke":
                    await self.revoke(request.get("token"))
                elif action == "rename":
                    self.rename(request.get("token"), request.get("alias"))
                else:
                    await self.stop()
            elif action == "discovery":
                if request.get("enabled") is True:
                    await self.discovery.enable()
                elif request.get("enabled") is False:
                    self.discovery.close()
                else:
                    raise ValueError("发现开关需为布尔值")
            elif action not in ("state", "scan"):
                raise ValueError("操作无效")
            return self.state()
