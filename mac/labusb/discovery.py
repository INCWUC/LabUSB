"""LabUSB LAN discovery. A probe never grants access or lists USB devices."""
import asyncio
import ipaddress
import re
import secrets
import socket
import time
from typing import Callable

PORT = 3241
PROBE = re.compile(rb"LabUSB/1 find ([0-9a-f]{32}) ([0-9A-F]{6})")
NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12",
                                          "192.168.0.0/16", "169.254.0.0/16")))
MAX_PEERS = 32
LIFETIME = 18.0


def lan_address(value: str) -> str:
    try:
        address = ipaddress.IPv4Address(value.strip())
        if any(address in r and address not in (r.network_address, r.broadcast_address)
               for r in NETWORKS):
            return str(address)
    except (ValueError, AttributeError):
        pass
    raise ValueError("请输入 Windows 的局域网 IPv4 地址，例如 192.168.1.25")


class Receiver(asyncio.DatagramProtocol):
    def __init__(self, owner):
        self.owner = owner

    def datagram_received(self, data, addr):
        self.owner.receive(data, addr)


class Discovery:
    def __init__(self, status: Callable[[str], str], *, bind="0.0.0.0", port=PORT):
        self.status = status
        self.bind, self.port = bind, port
        self.code = secrets.token_hex(3).upper()
        self.peers: dict[str, tuple[str, float]] = {}
        self.transport = None
        self.error = ""

    async def enable(self):
        if self.transport:
            return
        try:
            loop = asyncio.get_running_loop()
            self.transport, _ = await loop.create_datagram_endpoint(
                lambda: Receiver(self), local_addr=(self.bind, self.port),
                family=socket.AF_INET)
            self.error = ""
        except OSError as exc:
            self.error = f"无法启用局域网发现（UDP {self.port}），可手动输入地址。{exc}"

    def close(self):
        if self.transport:
            self.transport.close()
            self.transport = None
        self.peers.clear()
        self.error = ""

    def _expire(self, now):
        for address, (_, seen) in list(self.peers.items()):
            if now - seen >= LIFETIME:
                del self.peers[address]

    def receive(self, data, addr):
        if not self.transport or len(data) > 80 or addr[1] < 1024:
            return
        match = PROBE.fullmatch(data)
        if not match:
            return
        address = addr[0]
        # Loopback is used only by a test receiver bound to loopback.
        if not (address == self.bind == "127.0.0.1"):
            try:
                lan_address(address)
            except ValueError:
                return
        now = time.monotonic()
        self._expire(now)
        if address in self.peers:
            if now - self.peers[address][1] < 0.25:
                return
        elif len(self.peers) >= MAX_PEERS:
            return
        nonce, sender = (value.decode("ascii") for value in match.groups())
        self.peers[address] = (sender, now)
        state = self.status(address)
        reply = f"LabUSB/1 here {nonce} {self.code} {state}"
        self.transport.sendto(reply.encode("ascii"), addr)

    def snapshot(self):
        self._expire(time.monotonic())
        peers = [dict(address=address, code=code)
                 for address, (code, _) in self.peers.items()]
        return dict(code=self.code, enabled=self.transport is not None,
                    error=self.error, peers=peers)
