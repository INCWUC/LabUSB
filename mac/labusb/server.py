"""USB/IP 1.1.1, TCP 3240. See docs.kernel.org/usb/usbip_protocol.html."""
import asyncio
import logging
import secrets
import socket
import struct
from contextlib import suppress
from dataclasses import dataclass

from .model import Backend, Device, Handle, Reply, Request

LOG = logging.getLogger("labusb")
VERSION = 0x0111
LIST, IMPORT = 5, 3
SUBMIT, UNLINK, RET_SUBMIT, RET_UNLINK = 1, 2, 3, 4
OP = struct.Struct("!HHI")
DEVICE = struct.Struct("!256s32sIIIHHHBBBBBB")
COMMAND = struct.Struct("!IIIIIIiiii8s")
RESULT = struct.Struct("!II12xiiiii8x")
PACKET = struct.Struct("!IIIi")
CANCELLED = -104  # Linux -ECONNRESET, independent of the server OS
MAX_TRANSFER = 16 * 1024 * 1024
MAX_PENDING = 128
MAX_BYTES = 64 * 1024 * 1024
INLINE_LIMIT = 4096


class ProtocolError(Exception):
    pass


def clean_name(value: str) -> str:
    return "".join(c if c.isprintable() and c not in "/\\" else " " for c in value).strip()


def iso_layout(raw: bytes, length: int) -> tuple[tuple[int, int], ...]:
    """Wire offsets refer to the original buffer, even for a compact reply."""
    spans = []
    end = 0
    for offset, size, _, _ in PACKET.iter_unpack(raw):
        if offset < end or offset + size > length:
            raise ProtocolError("等时传输分包边界无效")
        end = offset + size
        spans.append((offset, size))
    return tuple(spans)


def encode_iso(spans, reply: Reply) -> tuple[Reply, bytes, int]:
    packets = reply.iso
    if (len(packets) != len(spans) or sum(n for n, _ in packets) != reply.actual
            or any(not 0 <= n <= size for (n, _), (_, size) in zip(packets, spans))):
        reply = Reply(reply.status or -5)
        packets = ((0, reply.status),) * len(spans)
    table = b"".join(PACKET.pack(offset, size, n, error)
                     for (offset, size), (n, error) in zip(spans, packets))
    return reply, table, sum(1 for _, error in packets if error)


def bus_id(slot: int, share_id: str) -> str:
    """Bind IMPORT to this export without changing the standard USB/IP packets.

    IMPORT carries no path, only a 32-byte bus ID. Six decimal components
    derived from the session leave room for 1-65535 and the trailing NUL.
    This guards against stale selections, not untrusted peers.
    """
    suffix = ".".join(f"{b:03d}" for b in bytes.fromhex(share_id[:12]))
    return f"1-{slot}.{suffix}"


def descriptor(slot: int, dev: Device, share_id: str, *, listing: bool, alias: str = "") -> bytes:
    # The path only affects the list label. Never modify USB descriptors.
    prefix = f"/labusb/v2/{share_id}/".encode("ascii")
    name = clean_name(alias or dev.name).encode("utf-8")[:255-len(prefix)].decode("utf-8", "ignore")
    result = DEVICE.pack(
        prefix + name.encode("utf-8"), bus_id(slot, share_id).encode("ascii"),
        1, slot, dev.speed, dev.vid, dev.pid, dev.bcd, dev.device_class, dev.subclass,
        dev.protocol, dev.config, dev.num_configs, len(dev.interfaces),
    )
    if listing:
        result += b"".join(struct.pack("!BBBx", *iface) for iface in dev.interfaces)
    return result


async def flush(writer: asyncio.StreamWriter) -> None:
    if writer.transport.get_write_buffer_size() >= 65536:
        await asyncio.wait_for(writer.drain(), 20)


@dataclass
class Traffic:
    """Counters only. Do not keep a handle or payload after disconnection."""
    read: int = 0
    written: int = 0
    errors: int = 0
    requests: int = 0
    connections: int = 0
    readRate: float = 0.0
    writeRate: float = 0.0

    def sample(self, elapsed: float, last_read: int, last_written: int) -> None:
        if elapsed > 0:
            self.readRate = (self.read - last_read) / elapsed
            self.writeRate = (self.written - last_written) / elapsed


class Session:
    """One TCP stream owns one USB handle, including all composite interfaces."""

    def __init__(self, slot: int, handle: Handle, writer: asyncio.StreamWriter, traffic: Traffic):
        self.slot = slot
        self.handle = handle
        self.writer = writer
        self.pending: dict[int, asyncio.Task] = {}
        self.tasks: set[asyncio.Task] = set()
        self.reserved = 0
        self.traffic = traffic
        self.traffic.connections += 1

    def _tick(self) -> None:
        # One timer per active device instead of a clock read per transfer.
        loop = asyncio.get_running_loop()
        now = loop.time()
        if self._baseline is not None:
            start, read, written = self._baseline
            self.traffic.sample(now - start, read, written)
        self._baseline = (now, self.traffic.read, self.traffic.written)
        self._timer = loop.call_later(1.0, self._tick)

    async def run(self, reader: asyncio.StreamReader) -> None:
        self._baseline = None
        self._tick()
        try:
            while not self.writer.is_closing():
                raw = await reader.readexactly(COMMAND.size)
                cmd, seq, devid, direction, ep, arg, length, frame, packets, _, setup = COMMAND.unpack(raw)
                if devid != (1 << 16) | self.slot or seq in self.pending:
                    raise ProtocolError("设备地址或请求序号错误")
                if cmd == UNLINK:
                    await self._unlink(seq, arg)
                    continue
                if cmd != SUBMIT or direction > 1 or ep > 15:
                    raise ProtocolError("USB 请求头无效")
                if not -1 <= packets <= 1024 or (packets > 0 and ep == 0):
                    raise ProtocolError("等时传输分包数量无效")
                if not 0 <= length <= MAX_TRANSFER:
                    raise ProtocolError("单次传输长度超出范围")
                if len(self.tasks) >= MAX_PENDING or self.reserved + length > MAX_BYTES:
                    # Buffered TCP bursts can otherwise starve ready completions.
                    await asyncio.wait(self.tasks.copy(), timeout=0.01,
                                       return_when=asyncio.FIRST_COMPLETED)
                if ep == 0:
                    size = int.from_bytes(setup[6:], "little")
                    if size > length or (size and setup[0] >> 7 != direction):
                        raise ProtocolError("控制传输的长度或方向无效")
                data = b""
                if not direction and length:
                    data = await asyncio.wait_for(reader.readexactly(length), 30)
                spans = ()
                if packets > 0:
                    table = await asyncio.wait_for(reader.readexactly(packets * PACKET.size), 10)
                    spans = iso_layout(table, length)
                    if data:
                        data = b"".join(data[o:o+n] for o, n in spans)
                req = Request(seq, ep, bool(direction), arg, length, setup, data,
                              tuple(size for _, size in spans))
                # An idle session may wait for the next header indefinitely.
                # Only the in-flight task should own the previous OUT buffer.
                del data
                if self.writer.is_closing():
                    break
                if len(self.tasks) >= MAX_PENDING or self.reserved + length > MAX_BYTES:
                    # Reject just this request. The next frame may be an UNLINK
                    # for an outstanding read, so don't block awaiting that read.
                    await self._respond(req, spans, frame, Reply(-12))
                    del req
                    continue
                task = asyncio.create_task(self._transfer(req, spans, frame))
                del req
                self.pending[seq] = task
                self.tasks.add(task)
                self.reserved += length
                task.add_done_callback(lambda t, n=length: self._done(t, n))
                if len(self.tasks) % 16 == 0:
                    await asyncio.sleep(0)
        finally:
            self._timer.cancel()
            self.traffic.readRate = self.traffic.writeRate = 0.0
            tasks = list(self.tasks)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.pending.clear()
            LOG.info("1-%d 断开，共享期间累计读取 %d B，写入 %d B，传输错误 %d 次",
                     self.slot, self.traffic.read, self.traffic.written, self.traffic.errors)

    def _done(self, task: asyncio.Task, length: int) -> None:
        self.tasks.discard(task)
        self.reserved -= length
        if not task.cancelled() and (error := task.exception()):
            LOG.warning("1-%d 传输结束 %s", self.slot, error)
            self.writer.close()

    async def _unlink(self, seq: int, target: int) -> None:
        # Exactly one completion: either RET_SUBMIT was already queued, or the
        # driver gets a successful RET_UNLINK instead of a late RET_SUBMIT.
        task = self.pending.pop(target, None)
        if task:
            task.cancel()
        status = CANCELLED if task else 0
        self.writer.write(RESULT.pack(RET_UNLINK, seq, status, 0, 0, 0, 0))
        await flush(self.writer)

    async def _transfer(self, req: Request, spans, frame: int) -> None:
        try:
            result = await self.handle.submit(req)
        except Exception:
            LOG.exception("1-%d USB 请求失败", self.slot)
            result = Reply(-5)  # Linux -EIO
        if self.pending.get(req.seq) is not asyncio.current_task():
            return
        del self.pending[req.seq]
        await self._respond(req, spans, frame, result)

    async def _respond(self, req: Request, spans, frame: int, result: Reply) -> None:
        if not 0 <= result.actual <= req.length or (
            req.incoming and len(result.data) != result.actual
        ):
            result = Reply(-5)
        table, errors = b"", 0
        if spans:
            result, table, errors = encode_iso(spans, result)
        self.traffic.requests += 1
        if result.status or errors:
            self.traffic.errors += 1
            LOG.debug("1-%d endpoint %d status %d", self.slot, req.endpoint, result.status)
        if req.incoming:
            self.traffic.read += result.actual
        else:
            self.traffic.written += result.actual
        # Coalesce short control/interrupt replies into a single write. Keep
        # bulk buffers separate to avoid copying the whole payload. Never
        # yield between fragments of a frame, even across endpoints.
        header = RESULT.pack(RET_SUBMIT, req.seq, result.status, result.actual,
                             frame if spans else 0, len(spans) or -1, errors)
        payload = result.data if req.incoming else b""
        if len(payload) + len(table) <= INLINE_LIMIT:
            self.writer.write(b"".join((header, payload, table)) if payload or table else header)
        else:
            self.writer.write(header)
            if payload:
                self.writer.write(payload)
            if table:
                self.writer.write(table)
        await flush(self.writer)
        if result.status == -19:  # Linux -ENODEV
            LOG.warning("1-%d 设备已移除，请刷新并重新选择设备", self.slot)
            self.writer.close()


class Exporter:
    def __init__(self, backend: Backend, devices: list[Device], peer: str):
        if not devices or len(devices) > 127 or len({d.key for d in devices}) != len(devices):
            raise ValueError("请选择 1 至 127 台不同的设备")
        self.backend, self.peer = backend, peer
        self.share_id = secrets.token_hex(8)
        self.slots = dict(enumerate(devices, 1))
        self.aliases: dict[str, str] = {}
        self._bus_ids = self._index()
        self.traffic = {slot: Traffic() for slot in self.slots}
        self.next_slot = len(devices) + 1
        self.streams: dict[int, asyncio.StreamWriter] = {}
        self.errors: dict[int, str] = {}
        self.busy: set[int] = set()
        self.active: set[int] = set()
        self.claimed: set[str] = set()
        self.clients: dict[asyncio.Task, asyncio.StreamWriter] = {}
        self.stopping = False

    def _index(self) -> dict[bytes, int]:
        return {bus_id(n, self.share_id).encode("ascii"): n for n in self.slots}

    def _descriptor(self, slot: int, *, listing: bool) -> bytes:
        dev = self.slots[slot]
        return descriptor(slot, dev, self.share_id, listing=listing,
                          alias=self.aliases.get(dev.key, ""))

    def configure(self, devices: list[Device], *, unplugged: bool = False) -> None:
        """Change exports without renumbering or dropping unaffected streams."""
        if len(devices) > 127 or len({d.key for d in devices}) != len(devices):
            raise ValueError("最多可以选择 127 台不同的设备")
        keep = {id(d) for d in devices}
        slots = {n: d for n, d in self.slots.items() if id(d) in keep}
        removed = self.busy.intersection(self.slots).difference(slots)
        if removed and not unplugged:
            raise ValueError("请先在 Windows 断开要停止共享的设备")
        for n in removed:
            # Dropping one unreachable peer must not wait for its send queue.
            self.streams[n].transport.abort()
        current = {id(d) for d in slots.values()}
        for d in devices:
            if id(d) not in current:
                if self.next_slot > 65535:
                    raise ValueError("请重新启动共享")
                slots[self.next_slot] = d
                self.next_slot += 1
        self.slots = slots
        self._bus_ids = self._index()
        self.traffic = {n: self.traffic.get(n) or Traffic() for n in slots}
        self.errors = {n: s for n, s in self.errors.items() if n in slots}

    def accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        source = writer.get_extra_info("peername")[0]
        if self.stopping or source != self.peer or len(self.clients) >= len(self.slots) + 8:
            LOG.warning("拒绝来自 %s 的连接", source)
            writer.close()
            return
        task = asyncio.create_task(self._client(reader, writer))
        self.clients[task] = writer
        task.add_done_callback(self.clients.pop)

    async def shutdown(self) -> None:
        self.stopping = True
        for writer in self.clients.values():
            writer.transport.abort()
        await asyncio.gather(*self.clients, return_exceptions=True)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            version, code, status = OP.unpack(await asyncio.wait_for(reader.readexactly(8), 8))
            if version != VERSION or status:
                raise ProtocolError("只支持 USB/IP 1.1.1")
            if code == 0x8000 | LIST:
                writer.write(OP.pack(VERSION, LIST, 0) + struct.pack("!I", len(self.slots)))
                for n in self.slots:
                    writer.write(self._descriptor(n, listing=True))
            elif code == 0x8000 | IMPORT:
                raw = await asyncio.wait_for(reader.readexactly(32), 8)
                if self.stopping or writer.is_closing():
                    return
                busid = raw.partition(b"\0")[0]
                slot = self._bus_ids.get(busid)
                if slot is None or self.slots[slot].key in self.claimed:
                    writer.write(OP.pack(VERSION, IMPORT, 4 if slot is None else 2))
                else:
                    await self._import(slot, reader, writer)
            else:
                raise ProtocolError("未知 USB/IP 操作")
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except (ProtocolError, asyncio.TimeoutError) as exc:
            LOG.warning("连接已关闭，%s", exc or "读取超时")
        except Exception:
            LOG.exception("USB/IP 连接异常")
        finally:
            writer.close()
            with suppress(OSError, asyncio.TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), 3)

    async def _import(self, slot, reader, writer) -> None:
        self.busy.add(slot)  # reserve before opening the physical device
        self.streams[slot] = writer
        self.errors.pop(slot, None)
        dev = self.slots[slot]
        self.claimed.add(dev.key)
        try:
            try:
                handle = await self.backend.open(dev)
            except Exception as exc:
                LOG.error("1-%d 打开失败，%s", slot, exc)
                if slot in self.slots and not writer.is_closing():
                    self.errors[slot] = str(exc)
                    writer.write(OP.pack(VERSION, IMPORT, 3))
                return
            try:
                if self.stopping or slot not in self.slots or writer.is_closing() or reader.at_eof():
                    return
                sock = writer.get_extra_info("socket")
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                for name, value in (("TCP_KEEPIDLE", 30), ("TCP_KEEPALIVE", 30),
                                    ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 3)):
                    if hasattr(socket, name):
                        with suppress(OSError):
                            sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)
                writer.write(OP.pack(VERSION, IMPORT, 0) + self._descriptor(slot, listing=False))
                LOG.info("1-%d %s 已连接 %s", slot, clean_name(dev.name), self.peer)
                self.active.add(slot)
                await Session(slot, handle, writer, self.traffic[slot]).run(reader)
            finally:
                self.active.discard(slot)
                await handle.close()
        finally:
            self.claimed.remove(dev.key)
            self.busy.remove(slot)
            del self.streams[slot]
